"""
EluInstnt — Email writer
=========================
Drafts the cold-outreach email for one lead. Two production code paths:

1.  **LLM path** (preferred). Calls the configured provider (Claude or
    Ollama, decided per-task by ``llm_client``) with a structured JSON
    prompt that contains the website analysis, the per-lead research
    bundle, the industry brief (Phase 1), and a few "winning examples"
    pulled from past replies. For design-agency leads it asks for
    THREE variants (direct/warm/curious) and runs each through
    ``score_variant`` so the best one wins. For everyone else it asks
    for a single email — the design-agency RAG setup is overkill for a
    plumber.

2.  **Template fallback** (when both providers are unreachable or return
    garbage). Deterministic string assembly using the same data the LLM
    would have seen, so the lead still gets a coherent draft. The
    fallback also runs the variant scorer for design agencies so the
    output stays consistent with the LLM path.

The public entry point ``draft_email()`` always returns a ``Draft`` —
never None, never raises — so the pipeline can blindly persist the
result without branching on success.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Optional

import config
from db.connection import fetch_all, fetch_one
from workers import llm_client, ollama_client
from workers.analyzer import Analysis, top_problem
from workers.industry_researcher import brief_to_writer_context
from workers.researcher import ResearchBundle

log = logging.getLogger("eluinstnt.writer")


# --------------------------------------------------------------------------- #
# Data shape
# --------------------------------------------------------------------------- #
@dataclass
class Variant:
    subject: str
    body: str
    style: str = ""        # 'direct' | 'warm' | 'curious' | ''
    score: int = 0


@dataclass
class Draft:
    subject: str
    body: str
    source: str                         # 'ollama' | 'template'
    rejected_variants: list[dict] = field(default_factory=list)
    chosen_style: str = ""


# --------------------------------------------------------------------------- #
# Business-type detection
# --------------------------------------------------------------------------- #
_DESIGN_AGENCY_TYPES: frozenset[str] = frozenset({
    "design agency",
    "design_agency",
    "design-agency",
    "graphic_design",
    "graphic design",
    "web_design",
    "web design",
    "advertising_agency",
    "advertising agency",
})


def is_design_agency(business_type: Optional[str]) -> bool:
    if not business_type:
        return False
    return business_type.strip().lower() in _DESIGN_AGENCY_TYPES


# --------------------------------------------------------------------------- #
# Settings-backed helpers (commission + model preference)
# --------------------------------------------------------------------------- #
async def _load_commission_rate() -> int:
    try:
        row = await fetch_one(
            "SELECT value FROM settings WHERE key='referral_commission_rate'"
        )
        if row and row["value"] is not None:
            return int(row["value"])
    except Exception as e:  # noqa: BLE001
        log.debug("commission rate lookup failed: %s", e)
    return config.DEFAULT_REFERRAL_COMMISSION_RATE


async def _setting(key: str) -> Optional[str]:
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key=$1", key)
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    val = row["value"]
    if isinstance(val, str):
        return val.strip() or None
    if val is None:
        return None
    return str(val).strip() or None


async def _resolve_writer_model() -> str:
    preferred = await _setting("ollama_preferred_model")
    fallback = await _setting("ollama_model_fallback") or await _setting("ollama_model")
    return await ollama_client.resolve_model(preferred, fallback)


# --------------------------------------------------------------------------- #
# Winning-examples memory
# --------------------------------------------------------------------------- #
def _normalize_business_type_key(business_type: Optional[str]) -> str:
    """Normalize for LIKE-style matching against stored winning examples."""
    return (business_type or "").strip().lower()


async def get_recent_winners(
    business_type: Optional[str], *, limit: int = 3
) -> list[dict]:
    """Return the N most recent positive-reply winners for this type.

    Uses a slightly fuzzy match: exact business_type first, then
    anything within the same family (e.g. any design-agency variant
    when the current lead is a design agency). Never raises.
    """
    bt = _normalize_business_type_key(business_type)
    if not bt:
        return []
    try:
        # Exact match first.
        rows = await fetch_all(
            """
            SELECT id, email_id, business_type, subject, body,
                   reply_sentiment, stored_at
              FROM winning_examples
             WHERE LOWER(business_type) = $1
               AND COALESCE(reply_sentiment, 'positive') <> 'negative'
             ORDER BY stored_at DESC
             LIMIT $2
            """,
            bt, limit,
        )
        if len(rows) >= limit:
            return rows

        # Fall back to the whole family of design-agency types for agencies.
        if is_design_agency(business_type):
            family = [t for t in _DESIGN_AGENCY_TYPES if t != bt]
            if family:
                more = await fetch_all(
                    """
                    SELECT id, email_id, business_type, subject, body,
                           reply_sentiment, stored_at
                      FROM winning_examples
                     WHERE LOWER(business_type) = ANY($1::text[])
                       AND COALESCE(reply_sentiment, 'positive') <> 'negative'
                     ORDER BY stored_at DESC
                     LIMIT $2
                    """,
                    family, limit - len(rows),
                )
                seen = {r["id"] for r in rows}
                for r in more:
                    if r["id"] not in seen:
                        rows.append(r)
        return rows[:limit]
    except Exception as e:  # noqa: BLE001
        log.debug("winner lookup failed: %s", e)
        return []


def _format_winners_for_prompt(winners: list[dict]) -> str:
    if not winners:
        return "(no past winners for this vertical yet — write from first principles)"
    blocks: list[str] = []
    for i, w in enumerate(winners, start=1):
        subject = (w.get("subject") or "").strip()
        body = (w.get("body") or "").strip()
        # Cap each example so the prompt doesn't blow up.
        if len(body) > 700:
            body = body[:700] + "…"
        blocks.append(
            f"Example {i} (subject: {subject}):\n"
            f"---\n{body}\n---"
        )
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- #
# Prompt 1 — default cold outreach (unchanged behavior)
# --------------------------------------------------------------------------- #
_WRITE_SYSTEM = (
    "You write short, human, personal outbound emails for a small agency "
    "doing local outreach. You sound like a real person, not a marketer. "
    "Never use salesy filler, never compliment vaguely, never use emojis. "
    "Always be specific and reference evidence from the provided audit. "
    "Return ONLY valid JSON in the requested schema."
)


def _format_audit_line(p: dict) -> str:
    bits = [x for x in (p.get("category"),) if x]
    if p.get("impact"):
        bits.append(f"impact={p['impact']}")
    if p.get("severity") is not None:
        bits.append(f"sev {p['severity']}/5")
    if p.get("time_horizon"):
        bits.append(str(p["time_horizon"]))
    tag = " · ".join(bits) if bits else ""
    prefix = f"[{tag}] " if tag else ""
    ev = f" (on-site: {p['evidence'][:300]})" if p.get("evidence") else ""
    return f"- {prefix}{p.get('title', '')}: {p.get('description', '')}{ev}"


def _analyst_brief_block(analysis: Analysis) -> str:
    b = analysis.analyst_brief
    if not b:
        return ""
    parts = []
    for key, label in (
        ("executive_summary", "Executive"),
        ("situation", "Situation"),
        ("strengths", "Strengths"),
        ("positioning_read", "Positioning"),
        ("differentiation_clarity", "Differentiation"),
        ("icp_signal", "ICP"),
        ("trust_and_conversion", "Trust & conversion"),
        ("key_gaps", "Gaps"),
        ("next_best_action", "Next best action"),
        ("risk_notes", "Risks"),
        ("recommended_outreach_angle", "Outreach angle"),
    ):
        v = b.get(key)
        if v:
            parts.append(f"- {label}: {v}")
    if not parts:
        return ""
    return "Analyst notes (use for substance; do not sound like a report card):\n" + "\n".join(
        parts
    ) + "\n\n"


def _write_prompt(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
) -> str:
    problems_txt = "\n".join(
        _format_audit_line(p) for p in analysis.problems[:4]
    ) or "(no specific problems listed)"
    opps_txt = "\n".join(
        _format_audit_line(o) for o in analysis.opportunities[:4]
    ) or "(no opportunities listed)"
    loc = f" in {city}" if city else ""
    brief = _analyst_brief_block(analysis)

    return (
        f"Business: {business_name} ({business_type}{loc})\n\n"
        f"{brief}"
        f"Audit problems:\n{problems_txt}\n\n"
        f"Audit opportunities:\n{opps_txt}\n\n"
        "Write a cold outbound email to them. Return ONLY JSON:\n"
        "{\n"
        '  "subject": "…",        // ≤ 8 words, lowercase first letter, no emoji\n'
        '  "body": "…"            // plain text, 60–110 words, 3 short paragraphs\n'
        "}\n\n"
        "Body rules:\n"
        "- Open with one specific observation from the audit (not a compliment).\n"
        "- One sentence on what's missing or broken.\n"
        "- One sentence on what we could do about it.\n"
        "- End with a concrete, easy next step (a 10-minute call this week).\n"
        f"- Sign as '{config.COMPANY_SENDER_NAME}' with no company name.\n"
        "- No 'I hope this finds you well', no 'quick question', no buzzwords.\n"
    )


# --------------------------------------------------------------------------- #
# Prompt 2 — design-agency partnership (RAG + variants)
# --------------------------------------------------------------------------- #
_AGENCY_SYSTEM_TEMPLATE = """\
You are a senior founder writing a short, personal B2B email. You are NOT
an AI assistant. You are a real human who has been running a software
agency for 8 years.

YOUR COMPANY
- Name: {company_name}
- Website: {company_website}
- What you do: turn Figma designs into production web apps, mobile apps,
  and custom software
- Shipped work (reference ONE that best matches the prospect's style):
{shipped_projects}
- Stack: {tech_stack}
- Industries: {industries}

THE PROSPECT (researched this morning)
- Agency: {agency_name}{agency_loc}
- Design style: {design_style}
- Recent projects: {recent_projects}
- Tech they mention: {tech_mentions}
- Team size signal: {team_size_signal}
- Values they talk about: {values}
- Latest blog post: {recent_post}

THE OFFER
When they refer a dev project to you and it closes, they earn
{commission_rate}% commission. No contract, no exclusivity.

EXAMPLES OF EMAILS THAT GOT REPLIES FROM SIMILAR AGENCIES
{winning_examples}

HARD RULES
- Open with a SPECIFIC reference to their recent project, blog post, or
  design style. Never generic compliments.
- If they use Webflow/Framer, acknowledge that — don't pitch building
  marketing sites. Pitch complex app work they CAN'T do in those tools.
- If team_size_signal = "solo", tone is peer-to-peer. If "20+", tone is
  "approaching the partnerships person". Otherwise warm-peer.
- Match their design values. Playful → casual. Luxury → refined.
  Brutalist → direct/edgy.
- 100–140 words total per variant. 3–4 paragraphs separated by \\n\\n.
- One clear CTA. No double asks.
- NO AI clichés. Never: "I hope this email finds you well",
  "I wanted to reach out", "leverage", "synergy", "bandwidth",
  "in today's digital landscape", "pain point".
- No spam triggers: no "guarantee", "free", "limited time", "act now".
- No more than one emoji (usually zero).
- Mention ONE shipped project matched to their style (e-commerce agency
  → OPAL; app-focused → a Hospitality ops or marketplace app; brand-
  focused → REBELLION).
- Subject line: lowercase, ≤ 7 words, specific to them.
- DO NOT include a signature block — the caller appends it.

OUTPUT FORMAT — RETURN ONLY THIS JSON, NOTHING ELSE
{{
  "variants": [
    {{"subject": "...", "body": "...", "style": "direct"}},
    {{"subject": "...", "body": "...", "style": "warm"}},
    {{"subject": "...", "body": "...", "style": "curious"}}
  ]
}}

VARIANT STYLES
- "direct": straight offer, peer-to-peer, minimal preamble.
- "warm": compliment-first, softer ask, relationship-building tone.
- "curious": opens with a question, feels like genuine interest.
"""


def _format_projects_block() -> str:
    return "\n".join(
        f"  * {p['name']} — {p['summary']} ({p['stack']}) "
        f"[tags: {', '.join(p.get('tags', []))}]"
        for p in config.SHIPPED_PROJECTS
    )


def _format_list(items: list, empty: str = "unknown") -> str:
    if not items:
        return empty
    return ", ".join(str(x) for x in items)


def _build_agency_system(
    agency_name: str,
    city: Optional[str],
    bundle: ResearchBundle,
    winners: list[dict],
    commission_rate: int,
) -> str:
    recent_projects_str = _format_list(
        [p.get("name") for p in bundle.recent_projects if p.get("name")],
        empty="(no specific projects listed on their site)",
    )
    return _AGENCY_SYSTEM_TEMPLATE.format(
        company_name=config.COMPANY_NAME,
        company_website=config.COMPANY_WEBSITE,
        shipped_projects=_format_projects_block(),
        tech_stack=", ".join(config.TECH_STACK),
        industries=", ".join(config.INDUSTRIES),
        agency_name=agency_name,
        agency_loc=f" in {city}" if city else "",
        design_style=_format_list(bundle.design_style, "unknown"),
        recent_projects=recent_projects_str,
        tech_mentions=_format_list(bundle.tech_mentions, "none detected"),
        team_size_signal=bundle.team_size_signal,
        values=_format_list(bundle.values, "none detected"),
        recent_post=bundle.recent_post_title or "no blog detected",
        commission_rate=commission_rate,
        winning_examples=_format_winners_for_prompt(winners),
    )


def _agency_user_prompt(agency_name: str, analysis: Analysis) -> str:
    snippet = (analysis.raw_content or "")[:1500].replace("\n", " ").strip()
    extra = _analyst_brief_block(analysis)
    return (
        f"Write three variants of the partnership email for \"{agency_name}\".\n\n"
        f"{extra}"
        f"Homepage snippet for picking a SPECIFIC reference (optional):\n"
        f'"""{snippet}"""\n\n'
        "Follow every rule in the system prompt exactly. Return ONLY the "
        "JSON object described, with three variants in the `variants` "
        "array: one `direct`, one `warm`, one `curious`."
    )


# --------------------------------------------------------------------------- #
# Variant scorer
# --------------------------------------------------------------------------- #
_AI_CLICHES: tuple[str, ...] = (
    "hope this finds",
    "hope this email finds",
    "wanted to reach out",
    "reach out",
    "leverage",
    "synergy",
    "bandwidth",
    "in today",
    "pain point",
    "touch base",
    "circle back",
    "at the end of the day",
    "game changer",
    "best-in-class",
    "move the needle",
    "take things to the next level",
)

_SPAM_TRIGGERS: tuple[str, ...] = (
    "guarantee", "limited time", "act now", "100% free", "risk-free",
    "click here", "urgent",
)


def score_variant(
    variant: Variant,
    business_name: str,
    bundle: Optional[ResearchBundle],
) -> int:
    """Heuristic 'how good is this variant?' score. Higher is better.

    The scoring is deliberately transparent: each rule adds or subtracts
    a small fixed amount. That makes the selector's behavior obvious in
    logs and lets us reason about it without reading LLM outputs.
    """
    score = 0
    body = (variant.body or "").lower()
    subj = (variant.subject or "").strip()

    # Penalize AI clichés — hard.
    for cliche in _AI_CLICHES:
        if cliche in body:
            score -= 5

    # Penalize spam triggers.
    for trig in _SPAM_TRIGGERS:
        if trig in body:
            score -= 4

    # Reward specificity: mentions the agency by name and the research bundle.
    if business_name and business_name.lower() in body:
        score += 3

    if bundle is not None:
        project_names = [p.get("name", "") for p in bundle.recent_projects]
        if any(name and name.lower() in body for name in project_names):
            score += 5
        if bundle.recent_post_title and bundle.recent_post_title.lower() in body:
            score += 4
        for tech in bundle.tech_mentions:
            if tech.lower() in body:
                score += 2
                break
        for style in bundle.design_style:
            if style.lower() in body:
                score += 1
                break

    # Reward brevity: aim for 80–140 words.
    word_count = len(body.split())
    if 80 <= word_count <= 140:
        score += 3
    elif word_count < 60 or word_count > 180:
        score -= 4

    # Reward a lowercase, short subject.
    if subj and subj == subj.lower() and 1 <= len(subj.split()) <= 6:
        score += 2
    # Penalize exclamation-heavy or all-caps subjects.
    if "!" in subj:
        score -= 2
    if subj and subj.isupper():
        score -= 3

    # Reward paragraph structure (3–4 paragraphs, body not one wall of text).
    paragraphs = [p for p in body.split("\n\n") if p.strip()]
    if 3 <= len(paragraphs) <= 4:
        score += 2
    elif len(paragraphs) < 2:
        score -= 3

    # Penalize obvious LLM filler subjects.
    if subj.lower() in {"introduction", "hello", "hi there", "a quick question"}:
        score -= 3

    return score


def pick_best_variant(
    variants: list[Variant],
    business_name: str,
    bundle: Optional[ResearchBundle],
) -> tuple[Variant, list[Variant]]:
    """Return (winner, losers). Highest score wins; ties keep LLM order."""
    if not variants:
        raise ValueError("pick_best_variant requires at least one variant")
    scored = [
        (idx, v, score_variant(v, business_name, bundle))
        for idx, v in enumerate(variants)
    ]
    # Sort by (score desc, original order asc) so ties are stable.
    scored.sort(key=lambda t: (-t[2], t[0]))
    for _, v, s in scored:
        v.score = s
    winner = scored[0][1]
    losers = [t[1] for t in scored[1:]]
    return winner, losers


# --------------------------------------------------------------------------- #
# Sign-off handling
# --------------------------------------------------------------------------- #
def _strip_llm_signoff(body: str) -> str:
    """Remove a trailing 'Best,\\nName' style sign-off if the model added one."""
    signoff_starts = (
        "best", "thanks", "cheers", "regards", "warmly", "sincerely",
        "—", "-", config.COMPANY_SENDER_NAME.lower(),
    )
    lines = body.rstrip().split("\n")
    cut = 0
    for line in reversed(lines):
        if cut >= 4:
            break
        stripped = line.strip().lower()
        if not stripped:
            cut += 1
            continue
        if any(stripped.startswith(s) for s in signoff_starts):
            cut += 1
            continue
        break
    if cut == 0:
        return body.rstrip()
    return "\n".join(lines[:-cut]).rstrip()


def _finalize_agency_body(body: str) -> str:
    return _strip_llm_signoff(body) + "\n\n" + config.email_signature()


# --------------------------------------------------------------------------- #
# LLM calls
# --------------------------------------------------------------------------- #
def _parse_variants(data: dict) -> list[Variant]:
    raw = data.get("variants") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[Variant] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        subject = str(item.get("subject") or "").strip()
        body = str(item.get("body") or "").strip()
        style = str(item.get("style") or "").strip().lower()
        if subject and body:
            out.append(Variant(subject=subject[:500], body=body, style=style))
    return out


async def draft_with_ollama(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    bundle: Optional[ResearchBundle],
    industry_brief: Optional[dict] = None,
) -> Optional[Draft]:
    """Try the LLM path. Returns None if every provider failed.

    Despite the legacy name "draft_with_ollama", this function actually
    routes through ``llm_client`` which decides per-task whether to
    call Claude or Ollama based on the user's Settings dropdown. The
    name stays for backwards compatibility with the pipeline call site.

    ``industry_brief`` is the cached industry research from
    ``industry_researcher`` (Phase 1). When present, we inject a short
    context block at the end of the system prompt so the LLM knows
    the prospect's industry's current pain points / trends / pitch
    angles. None is fine — the brief block becomes empty.
    """
    if not await ollama_client.is_available():
        # NB: llm_client may still try Claude even if Ollama is down,
        # but we keep this short-circuit because the template fallback
        # below is fast and good enough when both are unreachable. If
        # you want to force Claude even with Ollama dead, delete this
        # check and let llm_client.generate_json route normally.
        return None

    model = await _resolve_writer_model()

    # Industry context — same brief used for every email in this run.
    # Returns "" when brief is None / malformed, so the f-string below
    # is a no-op in the no-brief case.
    industry_ctx = brief_to_writer_context(industry_brief)

    if is_design_agency(business_type):
        bundle = bundle or ResearchBundle()
        commission = await _load_commission_rate()
        winners = await get_recent_winners(business_type, limit=3)
        system = _build_agency_system(
            agency_name=business_name,
            city=city,
            bundle=bundle,
            winners=winners,
            commission_rate=commission,
        )
        # Append industry context. Done as a separate concatenation
        # (not inside _build_agency_system) so the brief stays a
        # cross-cutting concern that any prompt path can opt into.
        if industry_ctx:
            system = f"{system}\n\n{industry_ctx}"

        user_prompt = _agency_user_prompt(business_name, analysis)

        data = await llm_client.generate_json(
            "email_writer",
            user_prompt,
            system=system,
            temperature=0.85,
            timeout=120.0,
            max_tokens=2000,
        )
        if not data:
            return None

        variants = _parse_variants(data)
        if not variants:
            return None

        # Normalize: strip any signoff, append canonical signature.
        for v in variants:
            v.body = _finalize_agency_body(v.body)

        winner, losers = pick_best_variant(variants, business_name, bundle)
        log.info(
            "[writer] agency variants for %r — chose %r (score=%d); losers=%s",
            business_name, winner.style or "n/a", winner.score,
            [(l.style, l.score) for l in losers],
        )
        return Draft(
            subject=winner.subject[:500],
            body=winner.body,
            source="ollama",
            rejected_variants=[asdict(l) for l in losers],
            chosen_style=winner.style,
        )

    # Non-agency path — single-variant prompt.
    prompt = _write_prompt(business_name, business_type, city, analysis)
    write_system = (
        f"{_WRITE_SYSTEM}\n\n{industry_ctx}" if industry_ctx else _WRITE_SYSTEM
    )

    data = await llm_client.generate_json(
        "email_writer",
        prompt,
        system=write_system,
        temperature=0.7,
        timeout=90.0,
        max_tokens=1500,
    )
    if not data:
        return None
    subject = str(data.get("subject") or "").strip()
    body = str(data.get("body") or "").strip()
    if not subject or not body:
        return None
    return Draft(
        subject=subject[:500],
        body=body,
        source="ollama",
        rejected_variants=[],
        chosen_style="",
    )


# --------------------------------------------------------------------------- #
# Deterministic template fallbacks
# --------------------------------------------------------------------------- #
def template_draft(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    bundle: Optional[ResearchBundle] = None,
    *,
    commission_rate: Optional[int] = None,
) -> Draft:
    if is_design_agency(business_type):
        return _agency_template(
            business_name=business_name,
            city=city,
            analysis=analysis,
            bundle=bundle or ResearchBundle(),
            commission_rate=commission_rate or config.DEFAULT_REFERRAL_COMMISSION_RATE,
        )

    tp = top_problem(analysis)
    problem_line = (
        f"I was poking around {business_name}'s site and noticed {tp['title'].lower()}: {tp['description']}"
        if tp
        else f"I was poking around {business_name}'s site and a few things stood out."
    )
    opp = analysis.opportunities[0] if analysis.opportunities else None
    opp_line = (
        f"The quickest win is probably {opp['title'].lower()} — {opp['description']}"
        if opp
        else "There are a handful of quick fixes that would make the site convert more of its existing traffic."
    )
    loc_piece = f" in {city}" if city else ""
    subject_seed = (tp["title"].lower() if tp else f"quick note on {business_name}")[:60]

    body = (
        f"Hey — I help small {business_type or 'local'} businesses{loc_piece} fix a handful "
        f"of small things on their site that leak leads.\n\n"
        f"{problem_line}\n\n"
        f"{opp_line} If any of this resonates, happy to walk you through what I'd change in a 10-minute call this week.\n\n"
        f"— {config.COMPANY_SENDER_NAME}"
    )
    return Draft(
        subject=subject_seed,
        body=body,
        source="template",
        rejected_variants=[],
        chosen_style="",
    )


_AGENCY_TEMPLATE_STYLES: tuple[str, ...] = ("direct", "warm", "curious")


def _agency_template_compliment(
    business_name: str,
    bundle: ResearchBundle,
    style: str,
) -> str:
    """Pick a specific opener using whatever research signal we have.

    Filters out junk values that the researcher sometimes picks up from
    site navigation (e.g. "All Services", "Home", "Contact", section
    titles). A real project name is at least 3 characters, isn't a
    navigation label, and isn't generic ("Our Work", "Portfolio").
    """
    # Common nav / menu labels masquerading as project names. Lowercased
    # for case-insensitive comparison. Add to this list as you spot more
    # in production.
    JUNK_NAMES = {
        "home", "about", "about us", "services", "all services",
        "our services", "portfolio", "our work", "work", "contact",
        "contact us", "blog", "news", "team", "our team", "case studies",
        "projects", "our projects", "clients", "testimonials", "pricing",
        "get started", "get in touch", "menu", "main menu", "navigation",
        "what we do", "who we are", "careers", "faq", "support", "login",
        "sign up", "untitled", "untitled project", "project", "page",
    }

    def _is_real_project_name(name: str) -> bool:
        if not name or not isinstance(name, str):
            return False
        cleaned = name.strip().lower()
        if len(cleaned) < 3 or len(cleaned) > 80:
            return False
        if cleaned in JUNK_NAMES:
            return False
        # Reject generic two-word phrases that always sound nav-y.
        if cleaned.startswith(("our ", "all ", "more ")) and len(cleaned.split()) <= 2:
            return False
        return True

    # Most specific first — a named project, then blog post, then style.
    project_names = [
        p.get("name") for p in bundle.recent_projects
        if _is_real_project_name(p.get("name"))
    ]
    if project_names:
        p = project_names[0]
        if style == "curious":
            return f"Curious about the thinking behind {p} — the output felt deliberate."
        if style == "warm":
            return f"Spent some time on {business_name}'s work — {p} stood out."
        return f"Saw {p} on {business_name}'s site — the craft there is unusual."
    if bundle.recent_post_title:
        t = bundle.recent_post_title
        if style == "curious":
            return f"Read \"{t}\" — had a follow-up question."
        return f"Your piece \"{t}\" lined up with something we keep running into."
    if bundle.design_style:
        adj = bundle.design_style[0]
        if style == "warm":
            return (
                f"{business_name}'s {adj} work is exactly the kind of output most "
                "clients can't actually ship themselves."
            )
        return (
            f"The {adj} direction across {business_name}'s portfolio caught my eye."
        )

    # No specific signal found. Vary the fallback so a batch of emails
    # doesn't all open identically — that's a giveaway you're using a
    # template. We rotate using a hash of business_name so the same
    # lead always gets the same opener (idempotent across regenerations).
    fallback_openers = [
        f"Took a look through {business_name}'s site — the work has a clear point of view.",
        f"Came across {business_name} earlier this week and spent some time on the portfolio.",
        f"Was reviewing agencies in the region and {business_name} stood out — the work feels considered.",
        f"Spent a few minutes on {business_name}'s site — clearly a team that cares about the craft.",
        f"Your portfolio at {business_name} caught my attention — the projects feel intentional.",
    ]
    # Stable rotation — same business gets same opener every time.
    idx = sum(ord(c) for c in business_name) % len(fallback_openers)
    return fallback_openers[idx]


def _agency_template_variant(
    business_name: str,
    bundle: ResearchBundle,
    commission_rate: int,
    style: str,
    project: dict,
) -> Variant:
    compliment = _agency_template_compliment(business_name, bundle, style)

    # Acknowledge their tools if we detected Webflow/Framer, so the pitch
    # doesn't feel like a clueless "we can build your marketing site".
    tool_mentions = [t for t in bundle.tech_mentions if t in ("Webflow", "Framer")]
    tool_line = ""
    if tool_mentions:
        tool_line = (
            f" If you're already on {tool_mentions[0]}, we handle the app-side "
            "builds that don't fit those tools."
        )

    # Pitch — keep it specific and avoid "AI-tells" like "I came across",
    # "I noticed", "I'd love to", "we're a team that". These are the
    # phrases that make cold outreach immediately recognizable as
    # template-driven.
    pitch = (
        f"Quick context: I run {config.COMPANY_NAME}. Most design agencies "
        f"we work with run into the same thing — clients who love the "
        f"Figma and then ask 'can you build it too?' That's the gap we "
        f"fill. We've shipped {project['name']} ({project['summary']}, "
        f"built with {project['stack']}) and similar work in "
        f"{config.INDUSTRIES[0]} and {config.INDUSTRIES[1]}." + tool_line
    )
    offer = (
        f"When you refer a build to us and it closes, you earn "
        f"{commission_rate}%. No contract, no exclusivity — just a clean "
        f"referral arrangement so you can say yes to more of your clients."
    )

    # CTAs — every cold email ends with "Worth a quick 15-min call?" and
    # design agency owners have read 50 of those this month. Mix in
    # alternatives that feel like a real human asking, not a sales
    # template.
    if style == "curious":
        cta = (
            "If this is the kind of thing you run into with clients, "
            "happy to share how we usually slot in — even just over email. "
            "Want me to send a quick overview?"
        )
    elif style == "warm":
        cta = (
            "Would you be open to a short call next week? "
            "Even 15 minutes would be enough to see if the partnership "
            "makes sense for the kind of clients you work with."
        )
    else:
        cta = (
            "If you've got 10 minutes next week, I'd be happy to walk "
            "you through how the partnership works — no pressure, just "
            "want to see if it makes sense."
        )

    body = "\n\n".join([compliment, pitch, offer, cta, config.email_signature()])

    first_word = business_name.split()[0].lower() if business_name else "partnership"
    if style == "curious":
        subject = f"a question about {first_word}"
    elif style == "warm":
        subject = f"building alongside {first_word}"
    else:
        subject = f"partnering with {first_word} on dev"
    subject = subject[:60]

    return Variant(subject=subject, body=body, style=style)


def _agency_template(
    business_name: str,
    city: Optional[str],
    analysis: Analysis,
    bundle: ResearchBundle,
    commission_rate: int,
) -> Draft:
    hints = (
        [business_name]
        + [o.get("title", "") + " " + o.get("description", "") for o in analysis.opportunities]
        + list(bundle.design_style)
        + [p.get("name", "") for p in bundle.recent_projects]
    )
    project = config.pick_relevant_project(*hints)

    variants = [
        _agency_template_variant(business_name, bundle, commission_rate, style, project)
        for style in _AGENCY_TEMPLATE_STYLES
    ]
    winner, losers = pick_best_variant(variants, business_name, bundle)
    return Draft(
        subject=winner.subject,
        body=winner.body,
        source="template",
        rejected_variants=[asdict(l) for l in losers],
        chosen_style=winner.style,
    )


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def draft_email(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    bundle: Optional[ResearchBundle] = None,
    industry_brief: Optional[dict] = None,
) -> Draft:
    """Always returns a Draft. Tries Ollama first, falls back to template.

    ``bundle`` is the per-lead research bundle produced by
    ``workers.researcher``. It's optional so callers that don't have one
    yet (e.g. old call sites) still function — the agency prompt just
    gets less context to work with.

    ``industry_brief`` is the cached industry-level research produced by
    ``workers.industry_researcher`` (Phase 1). When provided, the LLM
    sees a short "INDUSTRY CONTEXT" block at the end of its system
    prompt with current pain points / trends / pitch angles for the
    business_type. None is fine — that block is just omitted.

    The template fallback intentionally ignores ``industry_brief`` —
    mixing live research data into deterministic strings would defeat
    the point of a stable fallback. If you want industry-aware
    templates, the right move is to add a separate industry_brief-aware
    template path; this one stays simple.
    """
    via_ollama = await draft_with_ollama(
        business_name, business_type, city, analysis, bundle,
        industry_brief=industry_brief,
    )
    if via_ollama is not None:
        return via_ollama

    commission = (
        await _load_commission_rate()
        if is_design_agency(business_type)
        else None
    )
    return template_draft(
        business_name, business_type, city, analysis, bundle=bundle,
        commission_rate=commission,
    )