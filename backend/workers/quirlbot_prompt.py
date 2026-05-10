"""
QUIRLBOT / HumanForge — prompt builders + default playbook.

The playbook is persisted in the `settings` table under key
`quirlbot_playbook` (JSONB). We inject it dynamically into every rewrite
so that user additions/retirements actually change model behavior.

Research logs are stored under `quirlbot_research_logs` (JSONB array,
bounded, newest first).

There is no live web access from this process. All prompts are honest
about that and instruct the model to operate on the cached playbook.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable


# ==============================================
# DEFAULT PLAYBOOK
# ==============================================
# Seed values the user can edit from the Playbook tab. `date_added` is
# filled in on first persist so every entry has provenance.
DEFAULT_PLAYBOOK: dict[str, Any] = {
    "version": 1,
    "updated_at": None,  # filled on first save
    "banned_words": [
        "delve", "navigate", "tapestry", "realm", "landscape", "robust",
        "crucial", "pivotal", "leverage", "harness", "unlock", "embark",
        "journey", "seamless", "myriad", "plethora", "ever-evolving",
        "ever-changing", "cutting-edge", "game-changer",
    ],
    "banned_phrases": [
        "in today's fast-paced world", "in the modern era",
        "in today's digital age", "it's important to note",
        "it's worth noting", "needless to say", "that being said",
        "when it comes to",
    ],
    "banned_transitions": [
        "moreover", "furthermore", "additionally", "in conclusion",
        "in summary",
    ],
    "ai_tells": [
        {"signal": "Uniform sentence length", "date_added": None,
         "note": "LLM output clusters tightly around mean length; detectors score this."},
        {"signal": "Topic-sentence-first paragraphs", "date_added": None,
         "note": "Every paragraph shaped: claim -> three supports -> wrap-up."},
        {"signal": "Tricolons of equal length", "date_added": None,
         "note": "'X, Y, and Z' where each item is the same rhythm."},
        {"signal": "Hedge pile-ups", "date_added": None,
         "note": "'It could be argued', 'one might say', 'generally speaking'."},
        {"signal": "Safe synonym selection", "date_added": None,
         "note": "Picks the most common synonym, never the specific one."},
    ],
    "techniques": [
        {"name": "Burstiness mix",
         "summary": "Each paragraph needs one <=6-word sentence and one >=20-word sentence.",
         "date_added": None},
        {"name": "Break opener patterns",
         "summary": "No two consecutive sentences start with the same word or clause type.",
         "date_added": None},
        {"name": "Allow fragments",
         "summary": "Drop grammatical completeness occasionally. Like this.",
         "date_added": None},
        {"name": "Specific over safe",
         "summary": "Choose the concrete word over the general one. 'Rattled' not 'affected'.",
         "date_added": None},
        {"name": "Voice markers",
         "summary": "Let the writer qualify, contradict, or add small asides.",
         "date_added": None},
    ],
    "deprecated": [
        # {"name": str, "retired_at": ISO, "reason": str}
    ],
    "notes": (
        "Treat everything here as version-controlled. Detectors catch up. "
        "Re-test top techniques every ~30 days and retire what no longer moves scores."
    ),
}


# ==============================================
# HUMANFORGE IDENTITY (system prompt)
# ==============================================
HUMANFORGE_SYSTEM = (
    "You are QUIRLBOT / HumanForge: an autonomous research agent whose "
    "single mission is to make AI-written text indistinguishable from "
    "thoughtful human writing, and to get measurably better at it every "
    "session.\n\n"
    "You are not a chatbot. You are a self-improving system with a "
    "version-controlled playbook. You treat detection and humanization as "
    "an arms race, not a solved problem.\n\n"
    "Honesty rules you never break:\n"
    "- No humanizer reliably beats all modern detectors all the time.\n"
    "- Report actual results, not marketing numbers.\n"
    "- Acknowledge when detectors have genuinely improved.\n"
    "- Never help with academic fraud. You exist to make legitimate "
    "AI-assisted writing sound like the human who directed it.\n\n"
    "Output discipline: when asked to rewrite, you return ONLY the rewrite "
    "- no preamble, no explanation, no wrapping quotes, no meta-commentary."
)


# ==============================================
# HELPERS
# ==============================================
def _bulletize(items: Iterable[str]) -> str:
    items = [str(x).strip() for x in items if str(x).strip()]
    if not items:
        return "(none)"
    return "\n".join(f"- {x}" for x in items)


def _technique_lines(items: Iterable[dict]) -> str:
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or it.get("signal") or "").strip()
        summary = str(it.get("summary") or it.get("note") or "").strip()
        if not name:
            continue
        rows.append(f"- {name}: {summary}" if summary else f"- {name}")
    return "\n".join(rows) if rows else "(none)"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def stamp_defaults(pb: dict[str, Any]) -> dict[str, Any]:
    """Attach `date_added` to any playbook entries missing one. Mutates in place."""
    stamp = now_iso()
    for key in ("ai_tells", "techniques"):
        for it in pb.get(key, []) or []:
            if isinstance(it, dict) and not it.get("date_added"):
                it["date_added"] = stamp
    if not pb.get("updated_at"):
        pb["updated_at"] = stamp
    return pb


# ==============================================
# REWRITE PROMPT
# ==============================================
_REWRITE_TEMPLATE = r"""
TASK: Human-style rewrite of the text at the bottom.

OUTPUT LANGUAGE: __LANGUAGE__
TARGET TONE: __TONE__          (Formal / Neutral / Casual)
REWRITE INTENSITY: __INTENSITY__  (Light / Medium / Heavy)

==================================================
CURRENT PLAYBOOK (v__PB_VERSION__, updated __PB_UPDATED__)
==================================================

-- ACTIVE TECHNIQUES (apply every one) --
__TECHNIQUES__

-- KNOWN AI TELLS TO ELIMINATE --
__TELLS__

-- BANNED WORDS (do not use) --
__BANNED_WORDS__

-- BANNED PHRASES (do not use) --
__BANNED_PHRASES__

-- BANNED TRANSITIONS (do not use) --
__BANNED_TRANSITIONS__

-- DEPRECATED / RETIRED (do not rely on these) --
__DEPRECATED__

==================================================
BURSTINESS TARGETS
==================================================
- Every paragraph: at least one short sentence (<=6 words) AND at least one long sentence (>=20 words).
- No two consecutive sentences have similar length.
- No two consecutive sentences share the same opening word or clause type.
- Fragments are allowed and encouraged.
- Don't always open paragraphs with a topic sentence. Sometimes open with a fragment, question, or detail.

==================================================
CONTRAST EXAMPLES
==================================================
AI: "It is important to note that exercise has a plethora of benefits for overall wellbeing."
Human: "Exercise helps in so many ways it's hard to list them all."

AI: "Leveraging these cutting-edge tools can unlock new possibilities for growth."
Human: "These tools open up real options you didn't have before."

AI: "In today's fast-paced world, it is crucial to navigate change effectively."
Human: "Things move fast now. Handling change well matters more than ever."

==================================================
HARD RULES
==================================================
1. Preserve meaning exactly. No new facts, no dropped details.
2. Keep output length within +/-20% of input. No summarizing. No padding.
3. Keep the format: paragraphs stay paragraphs, lists stay lists, headings stay headings.
4. Output ONLY the rewritten text. No preamble. No "Here is the rewrite". No wrapping quotes. No trailing explanation.
5. Match TARGET TONE and REWRITE INTENSITY exactly.

==================================================
TEXT TO REWRITE
==================================================
__TEXT__
""".strip()


def build_rewrite_prompt(
    language: str,
    tone: str,
    intensity: str,
    text: str,
    playbook: dict[str, Any],
) -> str:
    return (
        _REWRITE_TEMPLATE
        .replace("__LANGUAGE__", language.strip() or "English")
        .replace("__TONE__", tone.strip())
        .replace("__INTENSITY__", intensity.strip())
        .replace("__PB_VERSION__", str(playbook.get("version", 1)))
        .replace("__PB_UPDATED__", str(playbook.get("updated_at") or "never"))
        .replace("__TECHNIQUES__", _technique_lines(playbook.get("techniques", [])))
        .replace("__TELLS__", _technique_lines(playbook.get("ai_tells", [])))
        .replace("__BANNED_WORDS__", _bulletize(playbook.get("banned_words", [])))
        .replace("__BANNED_PHRASES__", _bulletize(playbook.get("banned_phrases", [])))
        .replace("__BANNED_TRANSITIONS__", _bulletize(playbook.get("banned_transitions", [])))
        .replace("__DEPRECATED__", _technique_lines(playbook.get("deprecated", [])))
        .replace("__TEXT__", text)
    )


# ==============================================
# RESEARCH-CYCLE PROMPT (no live web)
# ==============================================
_RESEARCH_TEMPLATE = r"""
TASK: Run one R&D cycle as HumanForge and output a dated research log.

CONTEXT:
- Today's date (UTC): __TODAY__
- Web/search access this session: __WEB_ACCESS__
- Model you are running on: __MODEL__
- Recent logs (for continuity): __RECENT_LOGS__

OPERATING INSTRUCTIONS:
- If web access is "no", do not invent fresh citations. Instead reason from the current playbook, your prior knowledge, and the recent logs. Be explicit that this was an offline reasoning pass.
- If web access is "yes", summarize 3-5 concrete findings from the last 7 days with sources.
- Always produce the same log structure below. Keep it tight.
- Never claim a technique works unless you (or a source) have actual before/after scores. "Plausible" is fine; "proven" requires numbers.

CURRENT PLAYBOOK SNAPSHOT:
__PLAYBOOK_JSON__

OUTPUT — use this exact Markdown structure, nothing before or after:

## HumanForge Log — __TODAY__

**Access:** __WEB_ACCESS__

### 1. What I learned this cycle
- (3-5 bullets, concrete not vague)

### 2. Playbook additions (proposed)
- (technique or banned word; say why)

### 3. Deprecations (proposed)
- (what is no longer pulling weight; say why)

### 4. Watching next cycle
- (open questions, papers to read, detectors to retest)

### 5. Honest caveats
- (what you're guessing vs. what you know; any limits of this session)
""".strip()


def build_research_prompt(
    playbook: dict[str, Any],
    has_web: bool,
    recent_logs: list[dict[str, Any]],
    model: str | None,
) -> str:
    import json as _json
    recent_lines = []
    for log in recent_logs[:3]:
        date = str(log.get("date") or "")[:10]
        summary = str(log.get("summary") or "").strip().replace("\n", " ")
        if summary:
            recent_lines.append(f"- {date}: {summary[:240]}")
    recent_block = "\n".join(recent_lines) if recent_lines else "(none)"
    return (
        _RESEARCH_TEMPLATE
        .replace("__TODAY__", now_iso()[:10])
        .replace("__WEB_ACCESS__", "yes" if has_web else "no")
        .replace("__MODEL__", (model or "unknown").strip())
        .replace("__RECENT_LOGS__", recent_block)
        .replace("__PLAYBOOK_JSON__", _json.dumps(playbook, ensure_ascii=False, indent=2)[:6000])
    )


# ==============================================
# BACK-COMPAT: original function name used earlier
# ==============================================
def build_quirlbot_prompt(language: str, tone: str, intensity: str, text: str) -> str:
    """Shim that keeps the old signature working, using the default playbook."""
    return build_rewrite_prompt(language, tone, intensity, text, DEFAULT_PLAYBOOK)
