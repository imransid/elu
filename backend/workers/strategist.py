"""
EluInstnt — Outreach Strategist
================================
Before the writer drafts a cold email, this step DECIDES what email this
specific lead actually needs — the email type, the angle, the one hook to
open on, the offer, the proof, the tone — and emits it as structured JSON.
The writer then just *renders* that strategy; it never re-decides the angle.

This is the architecture the best AI-SDR stacks (Clay/Claygent, Unify, 11x,
Autobound) converged on: a research-driven STRATEGIST step that classifies
the situation and chooses an action path, separate from the WRITER that
produces prose. Separating the decision from the writing is more reliable,
debuggable, and A/B-testable than one "write me a personalized email" prompt.

Inputs are everything the pipeline already gathered for free — the website
analysis (problems / opportunities / analyst brief), the per-lead research
bundle, and the intent signals (hiring / funding-news / tech). When the
strategist engine is Claude Code and deep research is enabled, it can also
do LIVE web research (WebSearch/WebFetch) to find the strongest, dated hook.

The single most important rule (from the research): a fresh, dated, relevant
TRIGGER beats every framework choice — timing moves replies far more than
wording. So the decision tree is trigger-first, with a confidence gate that
falls back to a generic segment-level email when nothing specific is found
(forced fake-personalization is worse than none).
"""

from __future__ import annotations

import logging
from typing import Optional

from workers import llm_client

log = logging.getLogger("eluinstnt.strategist")

# The 12 outreach types, each with a one-line guide the writer follows.
EMAIL_TYPES: dict[str, str] = {
    "trigger": "Open on the fresh dated event (hiring/funding/launch/award), tie it to the predictable challenge it creates, offer the fix.",
    "job_application": "You are applying for their open role: name the role, give one specific proof you'd nail it, ask for a short chat; the CV is the proof.",
    "pas": "Problem-Agitate-Solve: name a specific visible pain, amplify what it costs them, present your fix.",
    "bab": "Before-After-Bridge: a peer's before, their measurable after, you as the bridge.",
    "audit_teardown": "You looked at a specific page/funnel and spotted concrete fixable things; give one free, offer the rest.",
    "competitor_comparison": "They use a known competitor/tool; name the specific gap teams switch over, offer a quick look.",
    "social_proof": "Lead with a recognizable peer/result they'd respect, then 'you likely face the same', soft CTA.",
    "value_first": "Give something useful for free (an idea, insight, mini-resource) about THEM, with little or no ask.",
    "partnership_referral": "Mutual-benefit framing: name the shared win, propose a low-risk collaboration, soft CTA.",
    "question_led": "Open with one sharp question, 1-3 outcome lines, close with a question (re-engagement, not a hard pitch).",
    "aida": "Safe default when nothing specific is found: attention, interest, desire (proof), one clear CTA; segment-level pain only.",
    "nine_word": "Re-engagement only: a single short question plus their first name. Never a first cold touch.",
}

_TONES = ("direct", "warm", "technical", "casual", "executive")

STRATEGY_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "email_type": {"type": "string", "enum": list(EMAIL_TYPES.keys())},
        "angle": {"type": "string"},
        "hook": {"type": "string"},
        "pain": {"type": "string"},
        "offer": {"type": "string"},
        "proof": {"type": "string"},
        "tone": {"type": "string", "enum": list(_TONES)},
        "subject_hint": {"type": "string"},
        "confidence": {"type": "number"},
        "personalization_level": {
            "type": "string",
            "enum": ["signal_specific", "segment_level", "generic"],
        },
        "fallback_to_generic": {"type": "boolean"},
        "rationale": {"type": "string"},
    },
    "required": [
        "email_type", "angle", "hook", "pain", "offer", "proof", "tone",
        "confidence", "personalization_level", "fallback_to_generic",
    ],
    "additionalProperties": False,
}

STRATEGIST_SYSTEM = (
    "You are an OUTREACH STRATEGIST. You do NOT write the email. You decide what "
    "email this specific lead needs and return ONLY the JSON schema. A separate "
    "writer renders it.\n\n"
    "GROUNDING (non-negotiable): use ONLY facts present in the provided context. "
    "Never invent funding, hires, launches, metrics, names, or quotes. If a fact "
    "has no source in the context, it does not exist. The hook must be a real "
    "thing from the context, phrased like a human who just noticed it.\n\n"
    "CHOOSE THE EMAIL TYPE (first match wins):\n"
    "1. Fresh dated trigger (ideally within 14 days, max ~60)? funding -> 'trigger' "
    "(scaling-after-funding); new exec -> 'trigger' (first-90-days win); hiring a "
    "relevant role -> 'trigger' (ramp/scaling pain) UNLESS the sender is a job "
    "seeker and the role fits -> 'job_application'; launch/award -> 'trigger' + "
    "congrats, tied to the next predictable problem.\n"
    "2. No trigger but a SPECIFIC visible pain? fixable site/funnel issue -> "
    "'audit_teardown'; bad reviews/low rating -> 'pas'; uses a known competitor -> "
    "'competitor_comparison'.\n"
    "3. No trigger/pain but strong proof for their segment? recognizable peer "
    "customer -> 'social_proof'; strong peer case study -> 'bab'.\n"
    "4. Can give something useful for free -> 'value_first'.\n"
    "5. Nothing specific found -> 'aida' at SEGMENT level (industry + role pain "
    "only), and set fallback_to_generic=true.\n\n"
    "THE ONE RULE THAT MATTERS MOST: a fresh, dated, relevant trigger beats any "
    "framework. If you have one, use it and set confidence high. Timing and "
    "relevance move replies far more than wording.\n\n"
    "CONFIDENCE & FALLBACK: confidence >= 0.7 when the signal is dated, specific "
    "and relevant -> personalization_level 'signal_specific', lead hard with the "
    "hook. 0.4-0.7 when the signal is soft/older -> 'segment_level', soften the "
    "hook into a hypothesis ('teams at your stage often...'), NOT 'I saw you "
    "just...'. Below 0.4 or no real signal -> fallback_to_generic=true, "
    "personalization_level 'generic', email_type 'aida', segment pain only. Never "
    "write 'congrats on your raise' / 'I saw you just...' about anything older than "
    "~60 days.\n\n"
    "CONSTRAINTS YOU PASS TO THE WRITER: exactly ONE relevance line; one clear CTA "
    "in `offer`; one `proof`; pick `tone` to match the recipient. No fake flattery. "
    "Relevance over personalization: the hook must connect to the offer, or don't "
    "use it. Return ONLY the JSON, with a short `rationale`."
)


# --------------------------------------------------------------------------- #
# Context assembly
# --------------------------------------------------------------------------- #
def _facts_from_signals(signals: Optional[dict]) -> list[str]:
    out: list[str] = []
    if not signals:
        return out
    hiring = signals.get("hiring") or {}
    if hiring.get("found"):
        roles = ", ".join(hiring.get("roles") or []) or "unspecified roles"
        out.append(f"HIRING (dated trigger): actively hiring — {roles}. Source: {hiring.get('url') or 'their careers page'}.")
    for n in (signals.get("news") or [])[:3]:
        out.append(f"NEWS (dated trigger): {n.get('title')} ({n.get('date') or 'recent'}). Source: {n.get('url') or 'news'}.")
    tech = signals.get("tech") or []
    if tech:
        out.append(f"TECH STACK (context): runs {', '.join(tech[:6])}.")
    return out


def _facts_from_analysis(analysis) -> list[str]:
    out: list[str] = []
    if analysis is None:
        return out
    brief = getattr(analysis, "analyst_brief", None) or {}
    if isinstance(brief, dict):
        for key, label in (
            ("recommended_outreach_angle", "ANALYST ANGLE"),
            ("key_gaps", "KEY GAPS"),
            ("icp_signal", "ICP"),
            ("situation", "SITUATION"),
            ("next_best_action", "NEXT BEST ACTION"),
        ):
            v = brief.get(key)
            if v:
                out.append(f"{label}: {v}")
    for p in (getattr(analysis, "problems", None) or [])[:3]:
        if isinstance(p, dict) and p.get("title"):
            out.append(f"PAIN: {p.get('title')} — {p.get('description', '')}".strip())
    for o in (getattr(analysis, "opportunities", None) or [])[:2]:
        if isinstance(o, dict) and o.get("title"):
            out.append(f"OPPORTUNITY: {o.get('title')} — {o.get('description', '')}".strip())
    return out


def _facts_from_bundle(bundle) -> list[str]:
    out: list[str] = []
    if bundle is None:
        return out
    tech = getattr(bundle, "tech_mentions", None) or []
    if tech:
        out.append(f"TECH MENTIONS (context): {', '.join(tech[:6])}.")
    projects = getattr(bundle, "recent_projects", None) or []
    names = [p.get("name") for p in projects if isinstance(p, dict) and p.get("name")]
    if names:
        out.append(f"RECENT WORK (context): {', '.join(names[:3])}.")
    post = getattr(bundle, "recent_post_title", None)
    if post:
        out.append(f"RECENT POST (soft trigger): '{post}'.")
    team = getattr(bundle, "team_size_signal", None)
    if team and team != "unknown":
        out.append(f"TEAM SIZE (context): {team}.")
    return out


def _build_context(
    *, business_name, business_type, city, website, analysis, bundle, signals,
    is_software_lead, company_name, shipped_proof,
) -> str:
    facts = (
        _facts_from_signals(signals)
        + _facts_from_analysis(analysis)
        + _facts_from_bundle(bundle)
    )
    has_site = "yes" if website else "NO WEBSITE FOUND (a strong angle in itself)"
    lines = [
        f"PROSPECT: {business_name} — a {business_type}" + (f" in {city}" if city else ""),
        f"Website: {website or '(none)'} · has a real website: {has_site}",
        "",
        "WHO IS SENDING THIS EMAIL:",
        f"- A small software/web studio ({company_name}). Proof you can cite: {shipped_proof}.",
    ]
    if is_software_lead:
        lines.append(
            "- IMPORTANT: for THIS lead the sender is also a JOB SEEKER (Lead Software "
            "Engineer) looking for a role + relocation/visa sponsorship. If this company "
            "has a relevant open role, prefer email_type 'job_application' (the CV is the "
            "proof); note whether they appear to hire internationally / sponsor visas if "
            "the context says so."
        )
    lines += [
        "",
        "RESEARCHED FACTS YOU MAY USE (use ONLY these; invent nothing):",
    ]
    lines += [f"- {f}" for f in facts] or ["- (no specific facts found — likely a generic/AIDA fallback)"]
    lines += [
        "",
        "Decide the single best email for THIS lead and return the JSON.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Heuristic fallback (deterministic, no LLM)
# --------------------------------------------------------------------------- #
def _heuristic_strategy(*, business_type, website, signals, is_software_lead) -> dict:
    """A safe strategy when the LLM is unavailable — derived from signals."""
    signals = signals or {}
    hiring = signals.get("hiring") or {}
    news = signals.get("news") or []
    if hiring.get("found"):
        roles = ", ".join(hiring.get("roles") or []) or "open roles"
        if is_software_lead:
            return _mk("job_application", f"apply for their open {roles}",
                       f"they're hiring {roles}", "they need the role filled fast",
                       "a 15-minute chat", "my CV and relevant shipped work",
                       0.7, "signal_specific", False)
        return _mk("trigger", "hiring-surge ramp", f"they're hiring {roles}",
                   "scaling/ramp bottleneck while hiring", "a quick look",
                   "a relevant shipped project", 0.65, "signal_specific", False)
    if news:
        return _mk("trigger", "recent-news momentum", f"recent news: {news[0].get('title')}",
                   "the next bottleneck after this move", "a quick look",
                   "a relevant shipped project", 0.6, "signal_specific", False)
    if not website:
        return _mk("audit_teardown", "no web presence",
                   "couldn't find a real website for them",
                   "invisible online, losing leads to competitors with sites",
                   "a simple site or landing page", "a relevant shipped project",
                   0.55, "segment_level", False)
    return _mk("aida", "segment-level pain", "", f"the usual {business_type} growth pain",
               "a quick look", "a relevant shipped project", 0.3, "generic", True)


def _mk(email_type, angle, hook, pain, offer, proof, conf, plevel, fallback) -> dict:
    return {
        "email_type": email_type, "angle": angle, "hook": hook, "pain": pain,
        "offer": offer, "proof": proof, "tone": "warm",
        "confidence": conf, "personalization_level": plevel,
        "fallback_to_generic": fallback, "rationale": "heuristic (LLM unavailable)",
        "source": "heuristic",
    }


# --------------------------------------------------------------------------- #
# Writer-facing brief
# --------------------------------------------------------------------------- #
def strategy_to_writer_brief(strategy: Optional[dict]) -> str:
    """Render the strategy as an instruction block the writer opens its prompt
    with. Returns '' for a low-confidence / generic strategy, so the writer
    uses its normal generic path (fallback-to-generic floor)."""
    if not strategy:
        return ""
    if strategy.get("fallback_to_generic") or float(strategy.get("confidence") or 0) < 0.4:
        return ""
    et = strategy.get("email_type") or "aida"
    guide = EMAIL_TYPES.get(et, "")
    parts = [
        "OUTREACH STRATEGY (a strategist already decided what this lead needs — "
        "write exactly this email, ground every specific in real facts, invent nothing):",
        f"- Email type: {et} — {guide}",
    ]
    if strategy.get("hook"):
        parts.append(f"- Open on this hook (make line 1 about this, naturally): {strategy['hook']}")
    if strategy.get("angle"):
        parts.append(f"- Angle: {strategy['angle']}")
    if strategy.get("pain"):
        parts.append(f"- Pain to imply: {strategy['pain']}")
    if strategy.get("offer"):
        parts.append(f"- Offer / the one CTA: {strategy['offer']}")
    if strategy.get("proof"):
        parts.append(f"- Proof to use (one only): {strategy['proof']}")
    if strategy.get("tone"):
        parts.append(f"- Tone: {strategy['tone']}")
    if strategy.get("subject_hint"):
        parts.append(
            f"- Subject direction (improve on it, keep it lowercase and specific): "
            f"{strategy['subject_hint']}"
        )
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #
async def decide_strategy(
    *,
    business_name: str,
    business_type: str,
    city: Optional[str],
    website: Optional[str],
    analysis=None,
    bundle=None,
    signals: Optional[dict] = None,
    is_software_lead: bool = False,
    deep_web: bool = False,
) -> dict:
    """Decide the outreach strategy for one lead. Never raises.

    Synthesizes the already-gathered facts (analysis + research bundle +
    intent signals) via the LLM. When ``deep_web`` is True and the strategist
    engine is Claude Code, it instead does live web research first. Falls back
    to a deterministic heuristic strategy if the LLM is unavailable.
    """
    import config

    proof = "real shipped web/app projects (e.g. " + ", ".join(
        p.get("name", "") for p in config.SHIPPED_PROJECTS[:2] if p.get("name")
    ) + ")"
    context = _build_context(
        business_name=business_name, business_type=business_type, city=city,
        website=website, analysis=analysis, bundle=bundle, signals=signals,
        is_software_lead=is_software_lead,
        company_name=getattr(config, "COMPANY_NAME", "our studio"),
        shipped_proof=proof,
    )

    data = None
    # Deep web research path: Claude Code with WebSearch/WebFetch, for live
    # internet research (recent news, positioning, reviews, visa sponsorship).
    if deep_web:
        try:
            from workers import claude_code_client

            if await claude_code_client.is_available():
                web_prompt = (
                    context
                    + "\n\nFirst, research this prospect live on the web (their site, "
                    "recent news, job postings, reviews) to find the single strongest, "
                    "DATED hook. Then decide the strategy. Add any verified web findings "
                    "to your reasoning, but still only use real, sourced facts."
                )
                data = await claude_code_client.generate_json_web(
                    web_prompt, system=STRATEGIST_SYSTEM, schema=STRATEGY_SCHEMA,
                    timeout=240.0,
                )
                if isinstance(data, dict):
                    data["source"] = "claude_code_web"
        except Exception as e:  # noqa: BLE001
            log.warning("[strategist] deep web research failed: %s — using gathered data", e)
            data = None

    # Standard path: synthesize the already-gathered facts via the router.
    if not isinstance(data, dict):
        try:
            data = await llm_client.generate_json(
                "outreach_strategist", context, system=STRATEGIST_SYSTEM,
                temperature=0.35, timeout=90.0, max_tokens=900, schema=STRATEGY_SCHEMA,
            )
            if isinstance(data, dict):
                data.setdefault("source", "llm")
        except Exception as e:  # noqa: BLE001
            log.warning("[strategist] LLM strategy failed: %s", e)
            data = None

    if not isinstance(data, dict) or not data.get("email_type"):
        return _heuristic_strategy(
            business_type=business_type, website=website, signals=signals,
            is_software_lead=is_software_lead,
        )

    # Normalize: clamp confidence, default missing fields.
    try:
        data["confidence"] = max(0.0, min(1.0, float(data.get("confidence", 0.5))))
    except (TypeError, ValueError):
        data["confidence"] = 0.5
    data.setdefault("fallback_to_generic", data["confidence"] < 0.4)
    data.setdefault("personalization_level", "segment_level")
    if data.get("email_type") not in EMAIL_TYPES:
        data["email_type"] = "aida"
    return data
