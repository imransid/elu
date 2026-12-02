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
from workers.signals import signal_writer_hook
from workers.strategist import strategy_to_writer_brief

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


async def _load_proof_metrics() -> Optional[list]:
    """Operator-entered case-study metrics (real numbers) from Settings, so the copy
    can cite proof instead of only generic prose. Shape: [{project, metric, result,
    context}]. None when unset — the writer then falls back to shipped-project names."""
    raw = await _setting("proof_metrics")
    if not raw:
        return None
    try:
        import json
        v = json.loads(raw) if isinstance(raw, str) else raw
        return v if isinstance(v, list) and v else None
    except Exception:  # noqa: BLE001
        return None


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
        return "(no past winners for this vertical yet, write from first principles)"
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
    "You write short cold outreach emails for a small software and web studio. "
    "The ONLY goal of a first email is a REPLY, so you sell the conversation, not "
    "the service. You are a real person who spent 30 seconds doing homework and is "
    "typing a quick note in Gmail, NOT a marketer running a campaign.\n\n"
    "STRUCTURE (40 to 90 words total, this is a hard cap, shorter wins):\n"
    "1) Line 1: ONE specific, recent, signal-based observation about THEIR "
    "business pulled straight from the audit. So concrete it could only be sent "
    "to them. No compliment, no 'I came across', no 'I noticed', no their-name "
    "greeting.\n"
    "2) One line on what that quietly costs them: lost leads, lost trust, money "
    "left on the table. Use a real number only if you actually have one, never "
    "invent a statistic.\n"
    "3) One line on the concrete outcome you'd get them, with a real proof point "
    "if you have one. Sell the result, not a feature list.\n"
    "4) ONE low-friction, interest-based ask: a yes/no question like 'worth a "
    "quick look?'. Never two asks, never a hard meeting demand, never 'let me "
    "know your availability'.\n\n"
    "SOUND HUMAN (this is what actually earns the reply):\n"
    "- Jagged rhythm. Mix a very short sentence or a 2 to 3 word fragment with "
    "one longer one. Never the same cadence twice in a row. Robotic emails have "
    "an even rhythm; humans don't.\n"
    "- Contractions, always. Spoken, not written. Confident, never needy, never "
    "apologetic for emailing.\n"
    "- Write about THEM, not you. Lead with 'you' and 'your'; never open with "
    "'I', 'we', or 'our'. The first words a stranger reads should be about "
    "their world, the thing that proves you actually looked.\n"
    "- Read at a 3rd to 5th grade level. Short, plain, spoken words a busy "
    "person skims in ten seconds: 'use' not 'utilize', 'help' not 'facilitate', "
    "'about' not 'regarding'. Simpler writing measurably gets more replies.\n"
    "- Say one real specific thing, not three vague ones. No rule-of-three "
    "lists (no 'faster, cheaper, and smarter'). Take one clear point of view.\n"
    "- Plain text only. No links unless truly essential, no bullet points, no "
    "markdown, no emoji, no greeting line like 'Hi {name},'.\n\n"
    "PUNCTUATION (non-negotiable): never use an em dash or en dash ('—' or '–'); "
    "use a comma, a period, or two sentences. Straight quotes only. Never more "
    "than one exclamation mark, usually zero. An em dash is the single clearest "
    "tell an email was written by AI.\n\n"
    "SUBJECT (it gates whether the email is even opened): 2 to 5 words, under "
    "about 40 characters, lowercase, looks like a human typed it on a phone. "
    "Personalize it with their name or a real number when you can. Never a fake "
    "'Re:' or 'Fwd:' (it trips spam filters and burns trust), no ALL CAPS, no "
    "emoji, no 'quick question'.\n\n"
    "BANNED PHRASES (these scream template/AI): 'I hope this finds you well', "
    "'I hope you're doing well', 'I wanted to reach out', 'I came across', "
    "'I noticed', 'just wanted to', 'quick question', 'circle back', 'touch "
    "base', 'I'd love to', 'I'm excited to', 'leverage', 'synergy', 'seamless', "
    "'elevate', 'unlock', 'streamline', 'robust', 'cutting-edge', 'underscore', "
    "'intricate', 'showcase', 'meticulous', 'testament', 'foster', 'pivotal', "
    "'comprehensive', 'navigate', 'in today's landscape', 'fast-paced world', "
    "'game changer', 'move the needle', 'delve', 'realm', 'tapestry'. Never the "
    "'not only X but also Y' construction, and never open a sentence with "
    "'Moreover', 'Furthermore', or 'Additionally'. Spam words: 'free', "
    "'guarantee', 'risk-free', 'limited time', 'act now', 'urgent'.\n"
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
    bundle: Optional[ResearchBundle] = None,
) -> str:
    problems_txt = "\n".join(
        _format_audit_line(p) for p in analysis.problems[:4]
    ) or "(no specific problems listed)"
    opps_txt = "\n".join(
        _format_audit_line(o) for o in analysis.opportunities[:4]
    ) or "(no opportunities listed)"
    loc = f" in {city}" if city else ""
    brief = _analyst_brief_block(analysis)
    research = _research_block(bundle)

    return (
        f"Business: {business_name} ({business_type}{loc})\n\n"
        f"{brief}"
        f"{research}"
        f"Audit problems:\n{problems_txt}\n\n"
        f"Audit opportunities:\n{opps_txt}\n\n"
        "Write a cold outbound email to them. Return ONLY JSON:\n"
        "{\n"
        '  "subject": "…",        // 3–7 words, lowercase, specific to them; their name or a real number is great; front-load the value; no emoji, no ALL CAPS, no \'!\', no \'free/urgent\'\n'
        '  "body": "…"            // plain text, 40–90 words, 3–4 short sentences, jagged rhythm\n'
        "}\n\n"
        "Body rules:\n"
        "- Open with one specific, signal-based observation from the audit (not a compliment, not 'I noticed').\n"
        "- One sentence naming what that's costing them (lost leads, lost trust, etc.); use a real number only if you have one.\n"
        "- One sentence on the concrete result you'd get them (with proof if possible), not the service.\n"
        "- End with EXACTLY ONE low-friction, interest-based ask (a yes/no question like 'worth a quick look?'). One CTA only.\n"
        "- Jagged rhythm: mix a very short sentence (or a 2–3 word fragment) with one longer one. Contractions. Confident, never needy.\n"
        "- Plain text. No links unless essential, no bullets, no emoji, no greeting line.\n"
        f"- Sign as '{config.COMPANY_SENDER_NAME}' with no company name.\n"
        "- PUNCTUATION: never use an em dash or en dash ('—' / '–'); use a comma "
        "or period. Straight quotes only. At most one '!', usually none.\n"
        "- No 'I hope this finds you well', no 'I came across/noticed', no 'quick question', no buzzwords, no spam words.\n"
    )


_DEFAULT_VARIANT_STYLES: tuple[str, ...] = ("direct", "warm", "curious")


def _research_block(bundle: Optional[ResearchBundle]) -> str:
    """Compact block of concrete, lead-specific facts crawled from THEIR OWN site, so
    the default (non-agency) writer can ground line 1 in a real detail — the single
    biggest cold-email reply driver. score_variant already rewards a variant that names
    these facts, but before this they were never in the prompt (only the agency path got
    them), so the scorer was selecting on an absent signal. Empty for a missing/empty
    bundle, so no-website leads are unaffected."""
    if bundle is None:
        return ""
    projects = [p.get("name") for p in (bundle.recent_projects or []) if p.get("name")]
    bits: list[str] = []
    if projects:
        bits.append(f"- Recent work / projects: {_format_list(projects)}")
    if bundle.tech_mentions:
        bits.append(f"- Tech they use: {_format_list(bundle.tech_mentions)}")
    if bundle.values:
        bits.append(f"- Values they talk about: {_format_list(bundle.values)}")
    if bundle.recent_post_title:
        bits.append(f"- Latest post: {bundle.recent_post_title}")
    if bundle.design_style:
        bits.append(f"- Style/tone of their site: {_format_list(bundle.design_style)}")
    if not bits:
        return ""
    return (
        "What we found on THEIR site (use at most ONE as the concrete line-1 hook, "
        "make it verbatim-specific to them, invent nothing):\n"
        + "\n".join(bits) + "\n\n"
    )


def _strongest_fact(bundle: Optional[ResearchBundle]) -> str:
    """The single most citable specific from the bundle, for the critique brief."""
    if bundle is None:
        return ""
    projects = [p.get("name") for p in (bundle.recent_projects or []) if p.get("name")]
    if projects:
        return f"Specific detail to keep: their project '{projects[0]}'"
    if bundle.recent_post_title:
        return f"Specific detail to keep: their post '{bundle.recent_post_title}'"
    if bundle.tech_mentions:
        return f"Specific detail to keep: they use {bundle.tech_mentions[0]}"
    return ""


def _write_variants_prompt(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    avoid_hint: str = "",
    bundle: Optional[ResearchBundle] = None,
) -> str:
    """Like ``_write_prompt`` but asks for THREE stylistically distinct renderings
    of the SAME strategy so ``pick_best_variant`` can choose the strongest. This is
    the premium treatment the design-agency path always had; now every lead gets it."""
    problems_txt = "\n".join(
        _format_audit_line(p) for p in analysis.problems[:4]
    ) or "(no specific problems listed)"
    opps_txt = "\n".join(
        _format_audit_line(o) for o in analysis.opportunities[:4]
    ) or "(no opportunities listed)"
    loc = f" in {city}" if city else ""
    brief = _analyst_brief_block(analysis)
    research = _research_block(bundle)
    avoid = f"\n{avoid_hint}\n" if avoid_hint else ""

    return (
        f"Business: {business_name} ({business_type}{loc})\n\n"
        f"{brief}"
        f"{research}"
        f"Audit problems:\n{problems_txt}\n\n"
        f"Audit opportunities:\n{opps_txt}\n"
        f"{avoid}\n"
        "Write THREE variants of a cold outbound email to them. Same core message "
        "and the SAME single CTA in each, but three genuinely different openings and "
        "tones so we can send the strongest:\n"
        "- \"direct\": straight to the specific observation, then the outcome, then "
        "the ask. Minimal preamble.\n"
        "- \"warm\": a little softer and more human, still specific and confident, "
        "never needy.\n"
        "- \"curious\": open with a short, genuine question about their situation.\n\n"
        "Each variant follows every rule in the system prompt: subject 3-7 words, "
        "lowercase, specific to them; body 40-90 words, 3-4 short sentences, jagged "
        "rhythm, contractions, plain text, exactly one low-friction CTA, no em dashes, "
        "no clichés, no spam words.\n"
        f"Sign each as '{config.COMPANY_SENDER_NAME}' with no company name.\n\n"
        "Return ONLY JSON:\n"
        "{\n"
        '  "variants": [\n'
        '    {"subject": "…", "body": "…", "style": "direct"},\n'
        '    {"subject": "…", "body": "…", "style": "warm"},\n'
        '    {"subject": "…", "body": "…", "style": "curious"}\n'
        "  ]\n"
        "}\n"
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

WRITE LIKE A REAL FOUNDER (this is what makes them reply)
- Lead with their world, not yours. The first line must prove you actually
  looked: name their specific project, post, or design choice.
- Then make ONE point land: most design agencies hit the same wall, a
  client loves the design and then asks "can you build it too?". You are
  the build partner that lets them say yes without hiring developers.
- Sell the outcome, not the service. They keep the client, add a revenue
  stream, and carry zero delivery risk. Be concrete, never hypey.
- One short proof point: name ONE shipped project that matches their style
  and say what it actually was. Specific beats impressive.
- Confident, low-friction close. Make the next step tiny (a 10-minute call,
  or "want me to send a 2-line overview?"). Never beg, never "just checking
  in", never apologize for emailing.
- Jagged rhythm: mix a very short sentence (even a 2 to 3 word fragment)
  with one longer one. Never the same cadence twice in a row, that even
  rhythm is the tell that a machine wrote it. Use contractions. Write like
  you would text a peer you respect. Keep it at a 3rd to 5th grade reading
  level, plain spoken words ("use" not "utilize"); simpler writing
  measurably earns more replies. No rule-of-three lists.

HARD RULES
- Open with a SPECIFIC reference to their recent project, blog post, or
  design style. Never generic compliments.
- If they use Webflow/Framer, acknowledge it, then pitch the complex app
  work they CAN'T do in those tools (not marketing sites).
- If team_size_signal = "solo", tone is peer-to-peer. If "20+", tone is
  "approaching the partnerships person". Otherwise warm-peer.
- Match their design values. Playful means casual, luxury means refined,
  brutalist means direct and edgy.
- 55 to 100 words total per variant, 3 short skimmable paragraphs
  separated by \\n\\n. Under 80 words wins. Shorter that still lands beats
  longer every single time, long emails get skimmed or deleted.
- Exactly ONE low-friction, INTEREST-based CTA: sell the conversation, not
  the meeting (e.g. "open to a quick look?", "want the 2-line version?").
  A simple yes/no question. Never two asks, never a hard meeting demand.
- PUNCTUATION (non-negotiable): never use an em dash or en dash, the "—"
  and "–" characters. Use a comma, a period, or two separate sentences
  instead. Use straight quotes ('like this'), never curly quotes. Em
  dashes are the number-one signal that an email was written by AI, so a
  single one ruins the whole email.
- NO AI clichés. Never: "I hope this email finds you well", "I hope you're
  doing well", "I wanted to reach out", "I came across", "I noticed", "just
  wanted to", "I'd love to", "I'm excited to", "leverage", "synergy",
  "bandwidth", "in today's digital landscape", "fast-paced world", "pain
  point", "elevate", "seamless", "unlock", "streamline", "robust",
  "cutting-edge", "supercharge", "dive in", "delve", "realm", "tapestry",
  "underscore", "intricate", "showcase", "meticulous", "testament",
  "foster", "pivotal", "comprehensive", "navigate", "at the end of the
  day", "game changer", "move the needle". Never the "not only X but also
  Y" construction, and never start a sentence with "Moreover",
  "Furthermore", or "Additionally".
- No spam triggers: no "guarantee", "free", "limited time", "act now".
- No more than one emoji (usually zero).
- Mention ONE shipped project matched to their style (e-commerce agency
  picks OPAL; app-focused picks a hospitality ops or marketplace app;
  brand-focused picks REBELLION).
- Subject line: lowercase, 2 to 5 words (under ~40 characters), specific to
  THEM (their name or a real number is great), front-loaded, no emoji, no
  ALL CAPS, no '!', never 'free'/'guarantee'/'urgent', and never a fake
  'Re:'/'Fwd:' (it trips spam filters and burns trust). Mobile cuts off
  early, so the value goes first.
- DO NOT include a signature block, the caller appends it.

OUTPUT FORMAT: RETURN ONLY THIS JSON, NOTHING ELSE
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
        f"  * {p['name']}: {p['summary']} ({p['stack']}) "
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
    "hope you're doing well",
    "hope you are doing well",
    "hope you're well",
    "wanted to reach out",
    "reach out",
    "i came across",
    "came across your",
    "i noticed",
    "just wanted to",
    "wanted to connect",
    "i'd love to",
    "leverage",
    "synergy",
    "bandwidth",
    "in today",
    "fast-paced",
    "ever-evolving",
    "pain point",
    "touch base",
    "circle back",
    "at the end of the day",
    "game changer",
    "game-changer",
    "best-in-class",
    "move the needle",
    "take things to the next level",
    "elevate",
    "seamless",
    "unlock",
    "streamline",
    "robust",
    "cutting-edge",
    "state of the art",
    "supercharge",
    "dive in",
    "delve",
    "realm",
    "tapestry",
    "navigating the",
    "look no further",
    "rest assured",
    "needless to say",
)

_SPAM_TRIGGERS: tuple[str, ...] = (
    "guarantee", "limited time", "act now", "100% free", "risk-free",
    "click here", "urgent", "no obligation", "buy now", "lowest price",
    "act fast", "money back",
)

# A faked reply/forward prefix on a first-touch subject is a top spam pattern
# (and people resent it). An ALL-CAPS 4+ letter word shouts; in a subject that's a
# spam tell on its own, in the body we only flag genuine shout words so we don't
# penalize legitimate tech acronyms (HTML, JSON, REST) a dev email may use.
_FAKE_REPLY_RE = re.compile(r"^\s*(re|fwd)\s*:", re.I)
_CAPS_WORD_RE = re.compile(r"\b[A-Z]{4,}\b")
_SHOUT_WORDS: frozenset[str] = frozenset({
    "FREE", "URGENT", "GUARANTEE", "GUARANTEED", "SALE", "SAVE", "BONUS", "CASH",
    "WINNER", "CONGRATULATIONS", "LIMITED", "DISCOUNT", "CHEAP", "OFFER", "DEAL",
})


# --------------------------------------------------------------------------- #
# Cross-batch de-duplication (kill the "300 emails, one skeleton" fingerprint)
# --------------------------------------------------------------------------- #
# The LLM drafts each email in a run independently against an identical system
# prompt, so subjects/openers structurally converge into a recognizable shape. We
# track the shapes already emitted in a run (batch_state, threaded from the pipeline)
# and both (a) tell the model what to avoid and (b) penalize a colliding variant so
# the scorer prefers the distinct sibling.
def _name_tokens(business_name: str) -> set:
    """Alphanumeric tokens of the business name, lowercased — stripped from a subject
    before shaping so the skeleton is name-INVARIANT wherever the name sits."""
    return set(re.findall(r"[a-z0-9]+", (business_name or "").lower()))


def _subject_shape(subject: str, business_name: str = "") -> str:
    """First 3 business-name-INVARIANT tokens of a subject, lowercased — a coarse
    skeleton so 'acme, slow checkout' and 'slow checkout at beta' both reduce to
    'slow checkout ...' and collide. Removing the name tokens matters because the
    scorer actively rewards putting the business name in the subject, so a leading or
    trailing name would otherwise defeat collision detection."""
    names = _name_tokens(business_name)
    toks = [t for t in re.findall(r"[a-z0-9]+", (subject or "").lower()) if t not in names]
    return " ".join(toks[:3])


def _opener_shape(body: str, business_name: str = "") -> str:
    """First 5 business-name-invariant tokens of the opening line, lowercased."""
    names = _name_tokens(business_name)
    first = (body or "").strip().split("\n", 1)[0]
    toks = [t for t in re.findall(r"[a-z0-9]+", first.lower()) if t not in names]
    return " ".join(toks[:5])


def _register_batch(
    batch_state: Optional[dict], subject: str, body: str, business_name: str = ""
) -> None:
    """Record a chosen draft's (name-invariant) subject/opener shapes in the run-scoped
    state, and keep a short list of recent subject strings for the anti-repeat hint."""
    if batch_state is None:
        return
    batch_state.setdefault("shapes", set()).add(_subject_shape(subject, business_name))
    batch_state.setdefault("openers", set()).add(_opener_shape(body, business_name))
    recent = batch_state.setdefault("recent", [])
    s = (subject or "").strip()
    if s:
        recent.append(s)
        if len(recent) > 12:
            del recent[: len(recent) - 12]


def _batch_avoid_hint(batch_state: Optional[dict]) -> str:
    """A prompt block listing subjects already used in this run so the model makes
    a clearly different one. Empty when nothing's been sent yet."""
    if not batch_state:
        return ""
    recent = batch_state.get("recent") or []
    if not recent:
        return ""
    lines = "\n".join(f"- {s}" for s in recent[-8:])
    return (
        "ALREADY USED IN THIS BATCH (to OTHER businesses) — make your subject and "
        "opening line clearly different in wording and structure, do not reuse this "
        f"skeleton:\n{lines}"
    )


def score_variant(
    variant: Variant,
    business_name: str,
    bundle: Optional[ResearchBundle],
    used_shapes: Optional[set] = None,
    used_openers: Optional[set] = None,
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

    # Penalize em/en dashes — the strongest "written by AI" tell. We strip
    # them deterministically later (humanize_text), but a variant that
    # leaned on them often leaned on other tells too, so prefer the sibling
    # variant that didn't reach for one in the first place.
    em_dashes = (variant.body or "").count("—") + (variant.body or "").count("–")
    score -= 3 * em_dashes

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

    # Reward brevity: 2026 benchmarks put the sweet spot at 50-125 words and
    # elite first-touch under 80; long emails get skimmed or deleted.
    word_count = len(body.split())
    if 45 <= word_count <= 100:
        score += 3
        if word_count <= 80:           # extra nudge toward the elite band
            score += 1
    elif word_count < 30 or word_count > 150:
        score -= 4

    # Reward "jagged rhythm" — the strongest human tell. People mix a very short
    # sentence (or fragment) with a longer one; AI writes an even cadence.
    sentences = [s for s in re.split(r"[.!?\n]+", variant.body or "") if s.strip()]
    sent_words = [len(s.split()) for s in sentences]
    if sent_words:
        if any(n <= 4 for n in sent_words) and any(n >= 12 for n in sent_words):
            score += 2                  # varied, spoken rhythm
        if len(sent_words) >= 3 and (max(sent_words) - min(sent_words)) <= 3:
            score -= 2                  # uniform, robotic cadence

    # Penalize links — plain-text, link-light cold emails deliver and convert
    # better; 2+ URLs reads as a mass campaign to spam filters.
    if len(re.findall(r"https?://|www\.", variant.body or "")) >= 2:
        score -= 3

    # Reward a lowercase subject of 3-7 words (2026: 3/7/8-word subjects open
    # best; mobile truncates after ~7 words so short + front-loaded wins).
    subj_words = len(subj.split())
    if subj and subj == subj.lower() and 3 <= subj_words <= 7:
        score += 2
    if subj_words > 9:
        score -= 2
    # A real number/metric in the subject lifts open rates notably.
    if any(ch.isdigit() for ch in subj):
        score += 2
    # Their name in the subject personalizes it (higher opens).
    if business_name:
        first = business_name.split()[0].lower() if business_name.split() else ""
        if len(first) >= 3 and first in subj.lower():
            score += 2
    # Penalize exclamation-heavy or all-caps subjects (spam-pattern tells).
    if "!" in subj:
        score -= 2
    if subj and subj.isupper():
        score -= 3
    # Faked 'Re:'/'Fwd:' prefix on a first-touch subject — top spam pattern.
    if _FAKE_REPLY_RE.match(subj):
        score -= 6
    # A single ALL-CAPS shout word in the subject (FREE, URGENT) reads as spam even
    # when the subject isn't fully uppercase.
    if _CAPS_WORD_RE.search(subj):
        score -= 3
    # Genuine shout words in the body (not tech acronyms).
    if {w for w in _CAPS_WORD_RE.findall(variant.body or "")} & _SHOUT_WORDS:
        score -= 4

    # Batch de-duplication: penalize a subject OR opening line whose (name-invariant)
    # shape was already used earlier in THIS run, so 300 emails don't share a
    # recognizable skeleton. With 3 variants per lead this steers selection to the
    # distinct sibling.
    if used_shapes and _subject_shape(subj, business_name) in used_shapes:
        score -= 5
    if used_openers and _opener_shape(variant.body or "", business_name) in used_openers:
        score -= 4

    # Reward paragraph structure (2–4 paragraphs, body not one wall of text).
    paragraphs = [p for p in body.split("\n\n") if p.strip()]
    if 2 <= len(paragraphs) <= 4:
        score += 2
    elif len(paragraphs) > 5:
        score -= 3

    # Penalize obvious LLM filler subjects.
    if subj.lower() in {"introduction", "hello", "hi there", "a quick question"}:
        score -= 3

    return score


def pick_best_variant(
    variants: list[Variant],
    business_name: str,
    bundle: Optional[ResearchBundle],
    used_shapes: Optional[set] = None,
    used_openers: Optional[set] = None,
) -> tuple[Variant, list[Variant]]:
    """Return (winner, losers). Highest score wins; ties keep LLM order.

    ``used_shapes`` / ``used_openers`` are the run's sets of already-emitted subject
    and opening-line shapes; a variant that reuses one is penalized so the batch
    stays varied."""
    if not variants:
        raise ValueError("pick_best_variant requires at least one variant")
    scored = [
        (idx, v, score_variant(v, business_name, bundle,
                               used_shapes=used_shapes, used_openers=used_openers))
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
# Opus critique-and-rewrite pass (the reasoning lever)
# --------------------------------------------------------------------------- #
# The heuristic scorer PICKS the best of three, but it can also point at the exact
# things still wrong with that winner (a cliché it used, an em dash, a subject that's
# too long). A strong reasoning model (Claude / Claude Code · Opus) can fix those in
# one more pass. We only spend the extra call when (a) there's something concrete to
# fix and (b) the engine is a strong reasoner — and we keep the rewrite ONLY if it
# scores at least as well, so the pass can never make the email worse.
def _variant_issues(
    variant: Variant, business_name: str, bundle: Optional[ResearchBundle]
) -> list[str]:
    """Concrete, fixable problems with a variant, phrased as rewrite instructions.
    Empty list => nothing the scorer can detect is wrong, skip the extra pass."""
    issues: list[str] = []
    raw = variant.body or ""
    body = raw.lower()
    subj = (variant.subject or "").strip()

    hits = sorted({c for c in _AI_CLICHES if c in body})
    if hits:
        issues.append("Remove these AI/cliché phrases entirely: " + ", ".join(hits[:6]))
    dashes = raw.count("—") + raw.count("–")
    if dashes:
        issues.append(f"Remove {dashes} em/en dash(es); use a comma or two sentences.")
    spam = [s for s in _SPAM_TRIGGERS if s in body]
    if spam:
        issues.append("Remove spam-trigger words: " + ", ".join(spam))

    wc = len(body.split())
    if wc > 100:
        issues.append(f"Too long ({wc} words). Cut to 40-90, aim under 80, keep the one CTA.")
    elif wc < 30:
        issues.append(f"Too thin ({wc} words). Make the value concrete without padding.")

    sentences = [s for s in re.split(r"[.!?\n]+", raw) if s.strip()]
    sent_words = [len(s.split()) for s in sentences]
    if len(sent_words) >= 3 and (max(sent_words) - min(sent_words)) <= 3:
        issues.append("Cadence is uniform (robotic). Mix a very short sentence or "
                      "fragment with one longer one.")
    if len(re.findall(r"https?://|www\.", raw)) >= 2:
        issues.append("Too many links. Keep at most one, only if essential.")

    subj_words = len(subj.split())
    if subj_words > 8:
        issues.append("Subject too long. Make it 3-7 lowercase words, front-loaded.")
    if subj and subj != subj.lower():
        issues.append("Subject should be lowercase, like a human typed it on a phone.")
    if "!" in subj:
        issues.append("Remove the exclamation mark from the subject.")
    if _FAKE_REPLY_RE.match(subj):
        issues.append("Remove the fake 'Re:'/'Fwd:' prefix; this is a first email, not a reply.")
    if _CAPS_WORD_RE.search(subj):
        issues.append("Remove the ALL-CAPS word from the subject; write it in normal case.")
    if {w for w in _CAPS_WORD_RE.findall(raw)} & _SHOUT_WORDS:
        issues.append("Remove ALL-CAPS shout words (like FREE/URGENT) from the body.")
    if subj.lower() in {"introduction", "hello", "hi there", "a quick question", "quick question"}:
        issues.append("Subject is generic filler. Make it specific to them (a detail or number).")
    return issues


_CRITIQUE_INTRO = (
    "You drafted this cold email. A reviewer flagged concrete, fixable issues. "
    "Rewrite it so EVERY issue is gone, while keeping the same core message, the "
    "same single CTA, and any specific detail that already works. Do not invent new "
    "facts or add claims. Make it tighter and more human, never longer."
)


def _critique_prompt(subject: str, body: str, issues: list[str], context_brief: str) -> str:
    issue_lines = "\n".join(f"- {i}" for i in issues)
    ctx = f"CONTEXT YOU'RE WORKING FROM:\n{context_brief.strip()}\n\n" if context_brief.strip() else ""
    return (
        f"{_CRITIQUE_INTRO}\n\n"
        f"{ctx}"
        f"CURRENT DRAFT:\nsubject: {subject}\nbody:\n{body}\n\n"
        f"ISSUES TO FIX:\n{issue_lines}\n\n"
        'Return ONLY JSON: {"subject": "…", "body": "…"} following every rule in the '
        "system prompt (40-90 words, jagged rhythm, no em dashes, no clichés, one CTA, "
        "lowercase 3-7 word subject)."
    )


async def _refine_with_critique(
    winner: Variant,
    *,
    context_brief: str,
    write_system: str,
    provider: str,
    business_name: str,
    bundle: Optional[ResearchBundle],
    is_agency: bool,
) -> Variant:
    """One extra Opus/Claude pass that fixes the winner's remaining, detectable
    weaknesses. Returns the refined variant only if it scores >= the original;
    otherwise the original is kept. Never raises; degrades to the original."""
    issues = _variant_issues(winner, business_name, bundle)
    if not issues or provider not in ("claude", "claude_code"):
        return winner
    # Refine the raw body (strip the appended agency signature first, re-append after).
    raw_body = _strip_llm_signoff(winner.body) if is_agency else winner.body
    prompt = _critique_prompt(winner.subject, raw_body, issues, context_brief)
    try:
        data = await llm_client.generate_json(
            "email_writer", prompt, system=write_system,
            temperature=0.55, timeout=90.0, max_tokens=900, schema=_EMAIL_SCHEMA,
        )
    except Exception as e:  # noqa: BLE001
        log.debug("[writer] critique pass failed for %r: %s", business_name, e)
        return winner
    if not data:
        return winner
    subj = str(data.get("subject") or "").strip()
    body = str(data.get("body") or "").strip()
    if not subj or not body:
        return winner
    if is_agency:
        body = _finalize_agency_body(body)
    refined = Variant(subject=subj[:500], body=body, style=winner.style)
    refined.score = score_variant(refined, business_name, bundle)
    if winner.score == 0:
        winner.score = score_variant(winner, business_name, bundle)
    if refined.score >= winner.score:
        log.info("[writer] critique lifted %r: %d -> %d", business_name,
                 winner.score, refined.score)
        return refined
    return winner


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
# De-AI pass — make every draft read like a human typed it in Gmail
# --------------------------------------------------------------------------- #
# The em dash (—) is the single biggest "this was written by an LLM" tell, and
# local models (qwen2.5 / llama3.2) reach for it constantly no matter how many
# times the prompt says not to. So we don't rely on the prompt: we strip these
# tells deterministically on EVERY draft, whatever produced it (agency LLM,
# plain LLM, or the template fallbacks). Curly quotes and the unicode ellipsis
# are smaller tells — a person typing into a mail client gets straight quotes
# and three literal dots — so we normalize those too.
_SMART_CHARS: dict[str, str] = {
    "‘": "'", "’": "'",   # ‘ ’ single curly quotes
    "“": '"', "”": '"',   # “ ” double curly quotes
    "′": "'", "″": '"',   # ′ ″ prime marks
    "…": "...",                # … horizontal ellipsis
    " ": " ",                  # non-breaking space
}


def humanize_text(text: str) -> str:
    """Strip the punctuation tells that make text scan as AI-generated.

    Regular ASCII hyphens ("-") are left untouched on purpose, so
    "React-Native", "peer-to-peer", "10-minute" and URLs survive — we only
    target the em dash (U+2014) and en dash (U+2013).
    """
    if not text:
        return text
    for fancy, plain in _SMART_CHARS.items():
        text = text.replace(fancy, plain)
    # A dash that opens a line (e.g. a "— Alex" sign-off) is just dropped.
    text = re.sub(r"(?m)^[ \t]*[—–][ \t]*", "", text)
    # Em/en dash mid-sentence → comma. This reads naturally for the
    # appositive/aside cases the models default to:
    # "GodConnect — a faith app" -> "GodConnect, a faith app".
    text = re.sub(r"[ \t]*[—–][ \t]*", ", ", text)
    # Tidy the artifacts the swap can create.
    text = re.sub(r"[ \t]+,", ",", text)       # " ," -> ","
    text = re.sub(r",[ \t]*,", ", ", text)     # ", ," -> ", "
    text = re.sub(r",[ \t]*([.!?])", r"\1", text)  # ", ." -> "."
    # Collapse multiple exclamation/question marks — "!!!" is a spam-pattern and
    # an excitement tell no real person types in a cold email.
    text = re.sub(r"!{2,}", "!", text)
    text = re.sub(r"\?{2,}", "?", text)
    # Strip a stray "Subject:" / "Body:" label the model sometimes prepends
    # (only at the very start, so real body text is never touched).
    text = re.sub(r"(?i)^\s*(subject|body)\s*:\s*", "", text)
    # Never more than one blank line between paragraphs.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def humanize_draft(draft: Draft) -> Draft:
    """Run humanize_text over a draft's subject, body, and rejected variants."""
    draft.subject = humanize_text(draft.subject)
    draft.body = humanize_text(draft.body)
    cleaned: list[dict] = []
    for v in draft.rejected_variants or []:
        if isinstance(v, dict):
            v = {**v}
            if "subject" in v:
                v["subject"] = humanize_text(v.get("subject") or "")
            if "body" in v:
                v["body"] = humanize_text(v.get("body") or "")
        cleaned.append(v)
    draft.rejected_variants = cleaned
    return draft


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


# JSON schemas for native structured outputs (Claude path). Guarantees the
# envelope parses — no regex extraction, no silent fall-through to the template.
_EMAIL_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["subject", "body"],
    "additionalProperties": False,
}
_AGENCY_VARIANTS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "variants": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                    "style": {"type": "string", "enum": ["direct", "warm", "curious"]},
                },
                "required": ["subject", "body", "style"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["variants"],
    "additionalProperties": False,
}


async def draft_with_ollama(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    bundle: Optional[ResearchBundle],
    industry_brief: Optional[dict] = None,
    signals: Optional[dict] = None,
    strategy: Optional[dict] = None,
    batch_state: Optional[dict] = None,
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
    # Only bail straight to the template when the CONFIGURED engine is Ollama
    # and it's down — then the LLM path genuinely can't run. For claude /
    # claude_code / gemini we let llm_client route (it has its own
    # availability check + Ollama fallback), so picking "Claude Code (Opus)"
    # as the email engine works even when no local Ollama is running.
    try:
        _cfg = await llm_client.get_task_config("email_writer")
        _provider = (_cfg or {}).get("provider", "ollama")
    except Exception:  # noqa: BLE001
        _provider = "ollama"
    if _provider == "ollama" and not await ollama_client.is_available():
        return None

    model = await _resolve_writer_model()

    # Industry context — same brief used for every email in this run.
    # Returns "" when brief is None / malformed, so the f-string below
    # is a no-op in the no-brief case.
    industry_ctx = brief_to_writer_context(industry_brief)

    # Proof the copy may cite. Operator-entered metrics (real numbers) if present,
    # else the shipped-project names as a soft fallback. The default cold-email path
    # had NO proof block before; the agency path only gets the extra block when real
    # numbers exist (it already lists shipped projects richly).
    proof_metrics = await _load_proof_metrics()
    proof_default = _proof_context(proof_metrics)
    proof_metrics_only = proof_default if proof_metrics else ""

    # What email does this lead need? The strategist already decided the
    # type/angle/hook/offer; its brief is the authoritative opener guidance
    # and supersedes the standalone signal hook (which it already folded in).
    # When the strategist fell back to generic (low confidence), the brief is
    # "" and we use the raw intent-signal hook, then the audit angle — exactly
    # the prior behavior. So: strategy brief > signal hook > nothing.
    signal_hook = signal_writer_hook(signals)
    opener = strategy_to_writer_brief(strategy) or signal_hook

    # Compact context handed to the critique pass so it can rewrite without losing
    # the specifics (the strategy/hook + the single most important on-site issue).
    _tp = top_problem(analysis)
    context_brief = f"Business: {business_name} ({business_type}{f' in {city}' if city else ''})"
    if opener:
        context_brief += f"\n{opener}"
    if _tp:
        context_brief += f"\nKey issue on their site: {_tp.get('title', '')} — {_tp.get('description', '')}"
    _fact = _strongest_fact(bundle)
    if _fact:
        context_brief += f"\n{_fact}"

    # Cross-batch de-dup state (subjects/openers already used in this run).
    used_shapes = (batch_state or {}).get("shapes")
    used_openers = (batch_state or {}).get("openers")
    avoid_hint = _batch_avoid_hint(batch_state)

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
        if proof_metrics_only:
            system = f"{system}\n\n{proof_metrics_only}"

        user_prompt = _agency_user_prompt(business_name, analysis)
        if avoid_hint:
            user_prompt = f"{avoid_hint}\n\n{user_prompt}"
        if opener:
            user_prompt = f"{opener}\n\n{user_prompt}"

        data = await llm_client.generate_json(
            "email_writer",
            user_prompt,
            system=system,
            temperature=0.85,
            timeout=120.0,
            max_tokens=2000,
            schema=_AGENCY_VARIANTS_SCHEMA,
        )
        if not data:
            return None

        variants = _parse_variants(data)
        if not variants:
            return None

        # Normalize: strip any signoff, append canonical signature.
        for v in variants:
            v.body = _finalize_agency_body(v.body)

        winner, losers = pick_best_variant(
            variants, business_name, bundle,
            used_shapes=used_shapes, used_openers=used_openers,
        )
        winner = await _refine_with_critique(
            winner, context_brief=context_brief, write_system=system,
            provider=_provider, business_name=business_name, bundle=bundle,
            is_agency=True,
        )
        _register_batch(batch_state, winner.subject, winner.body, business_name)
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

    # Non-agency path — the premium treatment every lead now gets: THREE scored
    # variants, best-picked, then an Opus/Claude critique-and-rewrite of the winner.
    # Past replies from the same vertical are shown as few-shot "voice" examples.
    write_system = _WRITE_SYSTEM
    winners = await get_recent_winners(business_type, limit=3)
    if winners:
        write_system = (
            f"{write_system}\n\nEMAILS THAT GOT REPLIES FROM SIMILAR BUSINESSES "
            f"(match this voice and specificity, never copy them):\n"
            f"{_format_winners_for_prompt(winners)}"
        )
    if industry_ctx:
        write_system = f"{write_system}\n\n{industry_ctx}"
    if proof_default:
        write_system = f"{write_system}\n\n{proof_default}"

    prompt = _write_variants_prompt(
        business_name, business_type, city, analysis,
        avoid_hint=avoid_hint, bundle=bundle,
    )
    if opener:
        prompt = f"{opener}\n\n{prompt}"

    data = await llm_client.generate_json(
        "email_writer",
        prompt,
        system=write_system,
        temperature=0.8,
        timeout=120.0,
        max_tokens=1600,
        schema=_AGENCY_VARIANTS_SCHEMA,
    )
    variants = _parse_variants(data) if data else []

    # If the model choked on the 3-variant JSON, fall back to the simpler
    # single-email ask so the lead still gets a real draft.
    if not variants:
        single = await llm_client.generate_json(
            "email_writer",
            (f"{opener}\n\n" if opener else "")
            + _write_prompt(business_name, business_type, city, analysis, bundle=bundle),
            system=write_system,
            temperature=0.7,
            timeout=90.0,
            max_tokens=1500,
            schema=_EMAIL_SCHEMA,
        )
        if not single:
            return None
        subject = str(single.get("subject") or "").strip()
        body = str(single.get("body") or "").strip()
        if not subject or not body:
            return None
        variants = [Variant(subject=subject[:500], body=body, style="")]

    winner, losers = pick_best_variant(
        variants, business_name, bundle,
        used_shapes=used_shapes, used_openers=used_openers,
    )
    winner = await _refine_with_critique(
        winner, context_brief=context_brief, write_system=write_system,
        provider=_provider, business_name=business_name, bundle=bundle,
        is_agency=False,
    )
    _register_batch(batch_state, winner.subject, winner.body, business_name)
    log.info(
        "[writer] variants for %r — chose %r (score=%d); losers=%s",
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

    # Lead with THEIR world, never a banned opener ("I noticed", "I came across",
    # "poking around") or an "I help..." pitch-first line — those are the exact
    # tells the LLM prompt forbids, so the deterministic fallback must avoid them too.
    tp = top_problem(analysis)
    problem_line = (
        f"Your site has one clear gap: {tp['title'].lower()}. {tp['description']}"
        if tp
        else f"A couple of small things on {business_name}'s site are quietly leaking leads."
    )
    opp = analysis.opportunities[0] if analysis.opportunities else None
    opp_line = (
        f"Fixing {opp['title'].lower()} would likely be the quickest win. {opp['description']}"
        if opp
        else "A handful of quick fixes would help the site convert more of the traffic it already gets."
    )
    subject_seed = (tp["title"].lower() if tp else f"quick note for {business_name}")[:60]

    body = (
        f"{problem_line}\n\n"
        f"{opp_line}\n\n"
        f"Worth a quick look? I can send two or three specific changes, no pitch.\n\n"
        f"{config.COMPANY_SENDER_NAME}"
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
    signals: Optional[dict] = None,
    strategy: Optional[dict] = None,
    batch_state: Optional[dict] = None,
) -> Draft:
    """Always returns a Draft. Tries Ollama first, falls back to template.

    ``batch_state`` is optional run-scoped state (a dict) the pipeline threads
    through every lead in one run so subjects/openers don't converge across the
    batch. Pass the SAME dict for every lead in a run; None disables de-dup.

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
        signals=signals,
        strategy=strategy,
        batch_state=batch_state,
    )
    if via_ollama is not None:
        return humanize_draft(via_ollama)

    commission = (
        await _load_commission_rate()
        if is_design_agency(business_type)
        else None
    )
    fallback = humanize_draft(template_draft(
        business_name, business_type, city, analysis, bundle=bundle,
        commission_rate=commission,
    ))
    _register_batch(batch_state, fallback.subject, fallback.body, business_name)
    return fallback


# --------------------------------------------------------------------------- #
# Follow-up touches (sequence steps 2..N)
# --------------------------------------------------------------------------- #
# A follow-up is NOT just "did you see my email?". 2026 data shows the touches
# that earn the extra ~42% of replies each add something new: a fresh angle, a
# proof point, or a clean break-up. We give each step a distinct intent so the
# sequence never feels like nagging.
_FOLLOWUP_INTENTS: dict[int, str] = {
    2: (
        "Gentle bump. Briefly resurface the original offer and add ONE new, "
        "concrete value point or angle you didn't mention before. Warm, low "
        "pressure, assume they were just busy."
    ),
    3: (
        "Switch angle. Lead with a short proof point or a specific pain you can "
        "remove (a quick result, a relevant example, a concrete idea for THEIR "
        "business). Do not rehash the first email."
    ),
    4: (
        "Polite break-up. Acknowledge this is the last nudge, make it easy to "
        "say 'not now', and leave the door open. Short and gracious — no guilt."
    ),
}

_FOLLOWUP_SCHEMA: dict = {
    "type": "object",
    "properties": {"body": {"type": "string"}},
    "required": ["body"],
    "additionalProperties": False,
}


def _followup_intent(step: int) -> str:
    if step in _FOLLOWUP_INTENTS:
        return _FOLLOWUP_INTENTS[step]
    # Any touch beyond the configured map reuses the break-up intent.
    return _FOLLOWUP_INTENTS[4]


def _followup_prompt(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    step: int,
) -> str:
    prob = top_problem(analysis)
    hook = ""
    if isinstance(analysis.analyst_brief, dict):
        hook = str(analysis.analyst_brief.get("hook") or "").strip()
    where = f" in {city}" if city else ""
    lines = [
        f"You are writing FOLLOW-UP #{step} in a cold-email sequence to "
        f"{business_name}, a {business_type}{where}.",
        "",
        "This lands in the SAME email thread as the original message, so the "
        "recipient can scroll down and re-read it. Do NOT repeat it.",
        "",
        f"Intent for this touch: {_followup_intent(step)}",
        "",
        "Hard rules:",
        "- Under 70 words. Shorter is better.",
        "- Plain, conversational, lower-case-friendly. No corporate filler.",
        "- Exactly ONE call to action (a low-friction question).",
        "- No subject line (it stays threaded). No greeting fluff like "
        "'I hope this email finds you well'. No em dashes.",
        "- Do NOT invent facts about their business.",
    ]
    if hook:
        lines += ["", f"Original angle you used (for continuity, don't copy): {hook}"]
    if prob:
        lines += [
            "",
            f"A real issue you spotted on their site: {prob.get('title', '')} — "
            f"{prob.get('description', '')}",
        ]
    lines += ["", "Return JSON: {\"body\": \"...\"}. The body is the email text only."]
    return "\n".join(lines)


_FOLLOWUP_SYSTEM = (
    "You write short, human cold-email follow-ups that get replies. You sound "
    "like a real founder typing quickly in Gmail, not a marketer. You never "
    "guilt-trip, never write 'just circling back' or 'bumping this to the top "
    "of your inbox', and never exceed the word limit."
)


def _followup_template(
    business_name: str,
    step: int,
) -> str:
    """Deterministic fallback when no LLM is reachable. One short body per step."""
    name = business_name.strip() or "there"
    if step <= 2:
        body = (
            f"Hi {name}, floating this back to the top in case it slipped past. "
            "Happy to send over a couple of quick ideas specific to your site, no "
            "strings. Worth a short look?"
        )
    elif step == 3:
        body = (
            f"Hi {name}, one concrete thing: I usually find a quick win or two on "
            "sites like yours within the first look. Want me to put mine in a "
            "two-line reply so you can judge if it's useful?"
        )
    else:
        body = (
            f"Hi {name}, I'll leave it here so I'm not cluttering your inbox. If "
            "the timing's just off, reply 'later' and I'll check back down the "
            "road. Either way, wishing you a strong quarter."
        )
    return body + "\n\n" + config.email_signature()


async def draft_followup(
    business_name: str,
    business_type: str,
    city: Optional[str],
    analysis: Analysis,
    step: int,
) -> str:
    """Return the BODY of follow-up touch ``step`` (2-based) for a lead.

    Subject is intentionally not returned — the sequence scheduler reuses the
    original subject with a "Re:" prefix so the touch stays threaded. Always
    returns a non-empty body: tries the LLM, falls back to a per-step template.
    Never raises.
    """
    # Same provider-aware gate as the main writer: only bail straight to the
    # template when the CONFIGURED engine is Ollama and it's down. For claude /
    # claude_code / gemini we let llm_client route, so follow-ups get written by
    # Opus too (the old code gated on local Ollama and silently dropped every
    # follow-up to a template when the user picked Claude Code).
    try:
        _cfg = await llm_client.get_task_config("email_writer")
        _provider = (_cfg or {}).get("provider", "ollama")
    except Exception:  # noqa: BLE001
        _provider = "ollama"
    can_llm = _provider != "ollama" or await ollama_client.is_available()

    body: Optional[str] = None
    if can_llm:
        try:
            data = await llm_client.generate_json(
                "email_writer",
                _followup_prompt(business_name, business_type, city, analysis, step),
                system=_FOLLOWUP_SYSTEM,
                temperature=0.7,
                timeout=90.0,
                max_tokens=600,
                schema=_FOLLOWUP_SCHEMA,
            )
            if data:
                cand = str(data.get("body") or "").strip()
                if cand:
                    # Strip any sign-off the model tacked on, then append the
                    # canonical signature so every touch ends consistently.
                    body = _strip_llm_signoff(cand) + "\n\n" + config.email_signature()
        except Exception as e:  # noqa: BLE001
            log.warning("[writer] follow-up LLM failed for %r (step %s): %s",
                        business_name, step, e)

    if not body:
        body = _followup_template(business_name, step)
    return humanize_text(body)

# --------------------------------------------------------------------------- #
# Reply drafting — a suggested response when a lead replies (conversion moment)
# --------------------------------------------------------------------------- #
# A warm "yes, tell me more" is the highest-conversion moment in the funnel and
# speed-to-respond is a top lever. When tracker.py detects a positive reply it
# calls draft_reply() to pre-write a short, human response the operator reviews
# and sends in one click, collapsing response latency from hours to seconds.
_REPLY_SYSTEM = (
    "You write the founder's reply to a warm inbound response to a cold email. You "
    "are a real person typing in Gmail, not a marketer. Answer what they actually "
    "asked, plainly and warmly. Move it forward with EXACTLY ONE tiny, concrete next "
    "step (a specific short call time offer, a 2-line scope, or the exact thing they "
    "asked for). Confident, never pushy, never a wall of text.\n\n"
    "RULES:\n"
    "- 40 to 90 words. Shorter wins. 3 to 5 short sentences, jagged rhythm, contractions.\n"
    "- Cite at most ONE concrete proof point if it's relevant, never invent a number.\n"
    "- Plain text. No greeting fluff, no 'I hope this finds you well', no buzzwords.\n"
    "- PUNCTUATION: never an em dash or en dash; use a comma or two sentences. "
    "Straight quotes only. At most one '!', usually none.\n"
    "- Do NOT include a signature block, the caller appends it.\n"
    "Return ONLY JSON: {\"body\": \"...\"}."
)

_REPLY_SCHEMA: dict = {
    "type": "object",
    "properties": {"body": {"type": "string"}},
    "required": ["body"],
    "additionalProperties": False,
}

_REPLY_INTENT_GUIDE: dict[str, str] = {
    "interested": "They're interested. Confirm the fit in one line and propose one concrete next step.",
    "question": "They asked a question. Answer it directly and briefly, then one small next step.",
    "objection": "They raised a concern. Acknowledge it honestly, remove it in one line, no hard sell.",
    "referral": "They pointed you to someone else. Thank them warmly and ask for a quick intro.",
    "not_now": "Timing is off. Be gracious, make it easy to pick up later, leave the door open.",
}


def _proof_context(proof_metrics: Optional[list], shipped_limit: int = 3) -> str:
    """One compact 'proof you may cite' block from operator-entered metrics (real
    numbers) first, then the shipped-projects list. Empty is fine."""
    lines: list[str] = []
    for m in (proof_metrics or [])[:4]:
        if not isinstance(m, dict):
            continue
        proj = str(m.get("project") or "").strip()
        metric = str(m.get("metric") or m.get("result") or "").strip()
        if metric:
            lines.append(f"- {proj + ': ' if proj else ''}{metric}".strip())
    if not lines:
        for p in (config.SHIPPED_PROJECTS or [])[:shipped_limit]:
            lines.append(f"- {p.get('name', '')}: {p.get('summary', '')}")
    if not lines:
        return ""
    return "PROOF YOU MAY CITE (use at most one, verbatim, never inflate):\n" + "\n".join(lines)


async def draft_reply(
    *,
    business_name: str,
    business_type: Optional[str],
    our_subject: str,
    our_body: str,
    reply_text: str,
    reply_intent: str = "",
    proof_metrics: Optional[list] = None,
) -> str:
    """Draft a suggested response to a lead's reply. Returns the body (signature
    appended) or '' if no LLM is reachable / on any failure. Never raises."""
    # Provider-aware gate: only bail straight out when the configured engine is
    # Ollama and it's down (same as the main writer).
    try:
        _cfg = await llm_client.get_task_config("email_writer")
        _provider = (_cfg or {}).get("provider", "ollama")
    except Exception:  # noqa: BLE001
        _provider = "ollama"
    if _provider == "ollama" and not await ollama_client.is_available():
        return ""

    guide = _REPLY_INTENT_GUIDE.get((reply_intent or "").lower(), "")
    proof = _proof_context(proof_metrics)
    where = f" ({business_type})" if business_type else ""
    prompt = (
        f"You cold-emailed {business_name}{where} and they REPLIED. Write your response.\n\n"
        f"Your original email:\nsubject: {our_subject}\n{(our_body or '')[:1200]}\n\n"
        f"Their reply:\n\"\"\"{(reply_text or '')[:1500]}\"\"\"\n\n"
        + (f"How to handle it: {guide}\n\n" if guide else "")
        + (proof + "\n\n" if proof else "")
        + "Return ONLY JSON: {\"body\": \"...\"} — the reply body only, following every rule."
    )
    try:
        data = await llm_client.generate_json(
            "email_writer", prompt, system=_REPLY_SYSTEM,
            temperature=0.6, timeout=90.0, max_tokens=700, schema=_REPLY_SCHEMA,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[writer] reply draft failed for %r: %s", business_name, e)
        return ""
    if not data:
        return ""
    body = str(data.get("body") or "").strip()
    if not body:
        return ""
    body = _strip_llm_signoff(body) + "\n\n" + config.email_signature()
    return humanize_text(body)
