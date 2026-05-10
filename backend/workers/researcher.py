"""
EluInstnt — Per-lead research agent
====================================
Stage 2.5 of the pipeline (runs after the analyzer, before the writer).

For every lead the researcher builds a **Research Bundle**: a structured
JSON document containing everything the writer needs to write a
hand-researched email — recent projects, design style, tech mentions,
cultural values, a blog post title, and a rough team-size signal.

Design principles:

* **Reuse what the analyzer already crawled.** The analyzer fetches the
  homepage plus up to 2 linked pages; its combined text lives on
  ``website_analysis.raw_content``. We read that instead of re-crawling.
* **Crawl deeper, but cheaply.** Beyond the analyzer's output we fetch
  at most 3 extra pages that look like ``/about``, ``/services``,
  ``/portfolio``, ``/work``, ``/case-studies``, or ``/blog`` — whichever
  exist as real links on the homepage. We never brute-force URLs.
* **Heuristics first, LLM second.** Style, tech mentions, values, blog
  title, and team size are all extracted with regexes and tag-aware
  parsing. Only "recent_projects" goes through a single small LLM call
  (expensive part of the agent), and even that has a heuristic fallback.
* **Never raise.** A crashed researcher must never stop the pipeline.
  On any error we return an empty bundle and let the writer fall back
  to the non-RAG path.

Persistence:

We upsert one row per lead into ``research_bundles``. Re-running the
researcher on the same lead overwrites the bundle, which is the
behavior we want when the agency's site changes.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from db.connection import execute, fetch_one
from workers import ollama_client

log = logging.getLogger("eluinstnt.researcher")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Apple Silicon Mac OS X 14_0) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
FETCH_TIMEOUT = httpx.Timeout(8.0, connect=4.0)

# Max extra pages to fetch beyond what the analyzer already crawled.
_MAX_EXTRA_PAGES = 3
_MAX_HTML_BYTES = 400_000
_MAX_RAW_SIGNAL_CHARS = 10_000

# URL path fragments we explicitly want to visit. First match wins per
# category — we don't care about crawling every /about we find.
_CATEGORY_PATTERNS: dict[str, re.Pattern] = {
    "about": re.compile(r"/about\b|/who-we-are\b|/studio\b", re.IGNORECASE),
    "services": re.compile(
        r"/services?\b|/what-we-do\b|/capabilit(y|ies)\b", re.IGNORECASE
    ),
    "portfolio": re.compile(
        r"/portfolio\b|/work\b|/projects?\b|/case[-_ ]?stud(y|ies)\b|/clients?\b",
        re.IGNORECASE,
    ),
    "team": re.compile(r"/team\b|/people\b|/founders?\b", re.IGNORECASE),
    "blog": re.compile(
        r"/blog\b|/journal\b|/insights\b|/articles?\b|/writing\b", re.IGNORECASE
    ),
}

# Curated list of ~40 design-style adjectives used for the `design_style`
# heuristic. Each keyword is matched case-insensitively against the
# combined text of the homepage + extra pages.
_STYLE_KEYWORDS: tuple[str, ...] = (
    "minimalist", "minimal", "brutalist", "playful", "luxury", "luxe",
    "refined", "bold", "editorial", "modern", "timeless", "retro",
    "vintage", "monochrome", "colorful", "vibrant", "muted", "elegant",
    "high-contrast", "typographic", "type-driven", "illustrated",
    "hand-drawn", "clean", "geometric", "experimental", "maximalist",
    "sophisticated", "polished", "whimsical", "serene", "grounded",
    "craft-obsessed", "detail-oriented", "human-centered", "story-driven",
    "strategy-first", "research-led", "data-driven", "systems-thinking",
    "accessible", "responsive",
)

# Tech/tool mentions worth extracting — if the agency explicitly calls
# out one of these, the writer can tailor the pitch (e.g. "if you're
# already on Webflow, we handle the stuff Webflow can't do").
_TECH_KEYWORDS: tuple[str, ...] = (
    "Webflow", "Framer", "Figma", "Shopify", "WordPress", "Wix",
    "Squarespace", "Sanity", "Contentful", "Storyblok", "Notion",
    "Cargo", "Readymag", "Next.js", "React", "Vue", "Svelte", "Astro",
    "Tailwind", "Three.js", "WebGL", "GSAP", "After Effects",
    "Sketch", "Adobe XD", "Illustrator", "Photoshop", "InDesign",
    "Blender", "Cinema 4D", "Lottie", "Rive",
)

# Signals that imply a SOLO founder (first-person singular language).
_SOLO_PATTERNS = (
    re.compile(r"\bi['’]m a\b", re.IGNORECASE),
    re.compile(r"\bi am a\b", re.IGNORECASE),
    re.compile(r"\bmy name is\b", re.IGNORECASE),
    re.compile(r"\bsolo\b", re.IGNORECASE),
    re.compile(r"\bfreelance\b", re.IGNORECASE),
    re.compile(r"\bone[- ]person\b", re.IGNORECASE),
    re.compile(r"\bindependent designer\b", re.IGNORECASE),
)

# Signals that imply a LARGER agency (20+ people).
_BIG_PATTERNS = (
    re.compile(r"\b(\d{2,})\s+(people|team members|designers|engineers|employees)\b",
               re.IGNORECASE),
    re.compile(r"\boffices? in\b", re.IGNORECASE),
    re.compile(r"\bglobal team\b", re.IGNORECASE),
    re.compile(r"\bmulti-disciplinary\b", re.IGNORECASE),
)


# --------------------------------------------------------------------------- #
# Data shape
# --------------------------------------------------------------------------- #
@dataclass
class ResearchBundle:
    recent_projects: list[dict] = field(default_factory=list)    # [{name, type}]
    design_style: list[str] = field(default_factory=list)
    tech_mentions: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)
    recent_post_title: Optional[str] = None
    team_size_signal: str = "unknown"  # 'solo' | 'small' | 'medium' | '20+' | 'unknown'
    extra_pages_crawled: list[str] = field(default_factory=list)
    source: str = "hybrid"             # 'heuristic' | 'llm' | 'hybrid' | 'empty'

    def to_json(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- #
# HTTP / HTML helpers
# --------------------------------------------------------------------------- #
def _same_origin(a: str, b: str) -> bool:
    try:
        return urlparse(a).netloc.lower() == urlparse(b).netloc.lower()
    except Exception:  # noqa: BLE001
        return False


async def _fetch_html(client: httpx.AsyncClient, url: str) -> Optional[str]:
    try:
        resp = await client.get(url, headers={"User-Agent": USER_AGENT})
        if resp.status_code >= 400:
            return None
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype and "text" not in ctype:
            return None
        text = resp.text
        return text[:_MAX_HTML_BYTES]
    except Exception:  # noqa: BLE001
        return None


def _visible_text(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text)


def _collect_category_urls(
    html: str, base_url: str
) -> dict[str, str]:
    """Find the first homepage link that matches each category pattern."""
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001
        return {}
    picks: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(base_url, href)
        if not _same_origin(base_url, absolute):
            continue
        for category, pattern in _CATEGORY_PATTERNS.items():
            if category in picks:
                continue
            if pattern.search(absolute):
                picks[category] = absolute
        if len(picks) == len(_CATEGORY_PATTERNS):
            break
    return picks


# --------------------------------------------------------------------------- #
# Heuristic extractors (no LLM needed)
# --------------------------------------------------------------------------- #
def _extract_design_style(text: str) -> list[str]:
    if not text:
        return []
    lower = text.lower()
    found: list[str] = []
    for kw in _STYLE_KEYWORDS:
        if re.search(rf"\b{re.escape(kw.lower())}\b", lower):
            found.append(kw)
        if len(found) >= 6:
            break
    # De-duplicate while preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for kw in found:
        if kw not in seen:
            seen.add(kw)
            out.append(kw)
    return out


def _extract_tech_mentions(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for kw in _TECH_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", text, re.IGNORECASE) and kw not in seen:
            seen.add(kw)
            found.append(kw)
        if len(found) >= 8:
            break
    return found


def _extract_values(html: Optional[str]) -> list[str]:
    """Pull short phrases from the <h1>, <h2>, and first <p> of the about page."""
    if not html:
        return []
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001
        return []
    bits: list[str] = []
    for selector in ("h1", "h2"):
        for el in soup.find_all(selector, limit=4):
            text = (el.get_text() or "").strip()
            text = re.sub(r"\s+", " ", text)
            if 3 <= len(text) <= 140:
                bits.append(text)
    first_p = soup.find("p")
    if first_p:
        text = re.sub(r"\s+", " ", (first_p.get_text() or "").strip())
        if 20 <= len(text) <= 300:
            bits.append(text)
    # De-duplicate + cap.
    seen: set[str] = set()
    out: list[str] = []
    for b in bits:
        k = b.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(b)
    return out[:5]


def _extract_recent_post_title(html: Optional[str]) -> Optional[str]:
    if not html:
        return None
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001
        return None
    # An <article> block's first heading is almost always the most recent
    # post title on a typical blog index.
    article = soup.find("article")
    if article:
        heading = article.find(["h1", "h2", "h3"])
        if heading:
            text = re.sub(r"\s+", " ", (heading.get_text() or "").strip())
            if 3 <= len(text) <= 200:
                return text
    # Fallbacks: first <h2>, or the <title> tag.
    h2 = soup.find("h2")
    if h2:
        text = re.sub(r"\s+", " ", (h2.get_text() or "").strip())
        if 3 <= len(text) <= 200:
            return text
    if soup.title and soup.title.string:
        text = soup.title.string.strip()
        if 3 <= len(text) <= 200:
            return text
    return None


def _team_size_signal(team_html: Optional[str], combined_text: str) -> str:
    """Return one of: 'solo', 'small', 'medium', '20+', 'unknown'."""
    if team_html:
        try:
            soup = BeautifulSoup(team_html, "lxml")
            # Count elements that look like team-member cards — images
            # wrapping a name heading is the most reliable heuristic.
            members = soup.select("[class*='team'] img, [class*='member'] img")
            if members:
                n = len(members)
                if n >= 20:
                    return "20+"
                if n >= 8:
                    return "medium"
                if n >= 2:
                    return "small"
        except Exception:  # noqa: BLE001
            pass
    # Free-text signals (apply to combined text from all pages).
    if any(p.search(combined_text) for p in _SOLO_PATTERNS):
        return "solo"
    for p in _BIG_PATTERNS:
        m = p.search(combined_text)
        if m:
            if p.pattern.startswith(r"\b(\d{2,})"):
                try:
                    if int(m.group(1)) >= 20:
                        return "20+"
                except Exception:  # noqa: BLE001
                    return "20+"
            else:
                return "20+"
    if re.search(r"\b(we['’]re a|our team of|we are a)\b", combined_text, re.IGNORECASE):
        # "we're a small studio" / "our team of 5"
        m = re.search(r"our team of (\d+)", combined_text, re.IGNORECASE)
        if m:
            n = int(m.group(1))
            if n >= 20:
                return "20+"
            if n >= 8:
                return "medium"
            if n >= 2:
                return "small"
        return "small"
    return "unknown"


# --------------------------------------------------------------------------- #
# LLM extractor (for recent_projects only)
# --------------------------------------------------------------------------- #
_PROJECTS_SYSTEM = (
    "You extract structured data from agency/studio websites. You never "
    "invent names. You return ONLY valid JSON in the schema the user "
    "requests. If no information is available, you return an empty list."
)

_PROJECT_HEADING_RE = re.compile(
    r"(?:^|\s)([A-Z][\w&'’\- ]{2,40})\s*(?:—|-|:|•)",
)


def _heuristic_projects(portfolio_html: Optional[str]) -> list[dict]:
    """Cheap fallback — scrape project-like headings straight out of HTML."""
    if not portfolio_html:
        return []
    try:
        soup = BeautifulSoup(portfolio_html, "lxml")
    except Exception:  # noqa: BLE001
        return []
    candidates: list[str] = []
    for tag in soup.find_all(["h2", "h3", "h4"], limit=30):
        text = re.sub(r"\s+", " ", (tag.get_text() or "").strip())
        if 2 <= len(text) <= 80 and not text.lower().startswith(
            ("about", "services", "blog", "contact")
        ):
            candidates.append(text)
    # De-duplicate (case-insensitive) preserving order, take top 3.
    seen: set[str] = set()
    out: list[dict] = []
    for c in candidates:
        k = c.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append({"name": c, "type": ""})
        if len(out) >= 3:
            break
    return out


async def _llm_recent_projects(
    business_name: str,
    portfolio_text: str,
    model: str,
) -> Optional[list[dict]]:
    """Ask the LLM for the last 3 projects by name. Best-effort."""
    if not portfolio_text:
        return None
    prompt = (
        f"Agency: {business_name}\n\n"
        f"Portfolio / case-studies / work page text:\n---\n"
        f"{portfolio_text[:4000]}\n---\n\n"
        "List the LAST 3 projects mentioned by name. Use ONLY names that "
        "appear verbatim in the text — do not invent. For each, guess the "
        "project type (one of: web, mobile, brand, campaign, ecommerce, "
        "product, other). Return ONLY JSON:\n"
        '{"projects": [{"name": "...", "type": "..."}]}\n'
        "If no specific project names are mentioned, return "
        '{"projects": []}.'
    )
    data = await ollama_client.generate_json(
        prompt,
        system=_PROJECTS_SYSTEM,
        model=model,
        temperature=0.2,
        timeout=45.0,
    )
    if not data:
        return None
    raw = data.get("projects")
    if not isinstance(raw, list):
        return None
    out: list[dict] = []
    for item in raw[:3]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        ptype = str(item.get("type") or "").strip().lower()
        if name:
            out.append({"name": name[:120], "type": ptype[:40]})
    return out


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def _load_existing_raw_content(lead_id: int) -> tuple[str, list[str]]:
    row = await fetch_one(
        """
        SELECT raw_content, pages_crawled
        FROM website_analysis
        WHERE lead_id = $1
        ORDER BY analyzed_at DESC
        LIMIT 1
        """,
        lead_id,
    )
    if not row:
        return "", []
    raw = row.get("raw_content") or ""
    pages = row.get("pages_crawled") or []
    if not isinstance(pages, list):
        pages = []
    return raw, pages


async def _pick_extra_urls(website: str) -> tuple[dict[str, str], Optional[str]]:
    """Return {category: url} + the homepage HTML we fetched (may be None)."""
    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT, follow_redirects=True
    ) as client:
        homepage_html = await _fetch_html(client, website)
    if not homepage_html:
        return {}, None
    return _collect_category_urls(homepage_html, website), homepage_html


async def _fetch_many(urls: Iterable[str]) -> dict[str, str]:
    """Fetch a small batch of URLs concurrently. Returns {url: html}."""
    urls = list(urls)
    if not urls:
        return {}
    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT, follow_redirects=True
    ) as client:
        results = await asyncio.gather(
            *(_fetch_html(client, u) for u in urls), return_exceptions=True
        )
    out: dict[str, str] = {}
    for url, html in zip(urls, results):
        if isinstance(html, str) and html:
            out[url] = html
    return out


async def research_lead(
    lead_id: int,
    business_name: str,
    website: Optional[str],
    *,
    model: Optional[str] = None,
) -> ResearchBundle:
    """Produce a ResearchBundle for a single lead and persist it.

    The bundle is upserted into ``research_bundles``; callers don't need
    to do anything with the return value, but it's provided so the
    pipeline can pass it straight to the writer without an extra read.
    """
    bundle = ResearchBundle()
    if not website:
        bundle.source = "empty"
        await _upsert(lead_id, bundle)
        return bundle

    try:
        if not website.startswith(("http://", "https://")):
            website = "https://" + website

        # 1. Reuse the analyzer's raw_content as a baseline signal.
        raw_text, analyzer_pages = await _load_existing_raw_content(lead_id)

        # 2. Pick up to `_MAX_EXTRA_PAGES` deeper pages we haven't seen yet.
        category_urls, homepage_html = await _pick_extra_urls(website)
        wanted = [
            url for url in category_urls.values()
            if url not in set(analyzer_pages)
        ][:_MAX_EXTRA_PAGES]
        extra_htmls = await _fetch_many(wanted)
        bundle.extra_pages_crawled = list(extra_htmls.keys())

        # 3. Build a combined text blob used by most heuristics.
        combined_parts: list[str] = []
        if raw_text:
            combined_parts.append(raw_text)
        for html in extra_htmls.values():
            try:
                combined_parts.append(_visible_text(BeautifulSoup(html, "lxml")))
            except Exception:  # noqa: BLE001
                continue
        combined_text = " ".join(combined_parts)[:_MAX_RAW_SIGNAL_CHARS]

        # 4. Heuristic extractions.
        bundle.design_style = _extract_design_style(combined_text)
        bundle.tech_mentions = _extract_tech_mentions(combined_text)

        # Map each category URL back to the fetched HTML so we can use
        # the right page for each extractor.
        per_category_html: dict[str, str] = {}
        for cat, url in category_urls.items():
            if url in extra_htmls:
                per_category_html[cat] = extra_htmls[url]

        bundle.values = _extract_values(
            per_category_html.get("about") or homepage_html
        )
        bundle.recent_post_title = _extract_recent_post_title(
            per_category_html.get("blog")
        )
        bundle.team_size_signal = _team_size_signal(
            per_category_html.get("team"), combined_text
        )

        # 5. Single LLM call for recent_projects (best-effort).
        portfolio_html = (
            per_category_html.get("portfolio")
            or per_category_html.get("services")
            or homepage_html
        )
        portfolio_text = ""
        if portfolio_html:
            try:
                portfolio_text = _visible_text(
                    BeautifulSoup(portfolio_html, "lxml")
                )
            except Exception:  # noqa: BLE001
                portfolio_text = ""

        llm_projects: Optional[list[dict]] = None
        resolved_model = model or (await ollama_client.resolve_model(None))
        if await ollama_client.is_available() and portfolio_text:
            llm_projects = await _llm_recent_projects(
                business_name, portfolio_text, resolved_model
            )

        if llm_projects:
            bundle.recent_projects = llm_projects
            bundle.source = "hybrid"
        else:
            bundle.recent_projects = _heuristic_projects(portfolio_html)
            bundle.source = "heuristic"
    except Exception as e:  # noqa: BLE001
        log.warning("[researcher] failed for lead %s: %s", lead_id, e)
        bundle.source = "empty"

    await _upsert(lead_id, bundle)
    return bundle


async def _upsert(lead_id: int, bundle: ResearchBundle) -> None:
    """Save (or replace) the bundle for this lead."""
    try:
        await execute(
            """
            INSERT INTO research_bundles (lead_id, bundle, pages_crawled, source, updated_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (lead_id) DO UPDATE SET
                bundle        = EXCLUDED.bundle,
                pages_crawled = EXCLUDED.pages_crawled,
                source        = EXCLUDED.source,
                updated_at    = NOW()
            """,
            lead_id,
            bundle.to_json(),
            bundle.extra_pages_crawled,
            bundle.source,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[researcher] upsert failed for lead %s: %s", lead_id, e)


async def get_or_build(
    lead_id: int,
    business_name: str,
    website: Optional[str],
    *,
    force_refresh: bool = False,
    model: Optional[str] = None,
) -> ResearchBundle:
    """Return the existing research bundle, or build a new one if missing."""
    if not force_refresh:
        row = await fetch_one(
            "SELECT bundle, pages_crawled, source FROM research_bundles WHERE lead_id = $1",
            lead_id,
        )
        if row and isinstance(row["bundle"], dict):
            data = row["bundle"]
            b = ResearchBundle(
                recent_projects=list(data.get("recent_projects") or []),
                design_style=list(data.get("design_style") or []),
                tech_mentions=list(data.get("tech_mentions") or []),
                values=list(data.get("values") or []),
                recent_post_title=data.get("recent_post_title"),
                team_size_signal=data.get("team_size_signal") or "unknown",
                extra_pages_crawled=list(row.get("pages_crawled") or []),
                source=row.get("source") or "hybrid",
            )
            return b
    return await research_lead(lead_id, business_name, website, model=model)
