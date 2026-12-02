"""
Pronunciation coach — API router (prefix ``/api/pronunciation``).

The browser records the user saying a target word/phrase and POSTs the audio
(16-bit PCM WAV, base64) here. We hand the *audio itself* to Gemini — which can
natively hear speech, unlike Claude — and ask it to act as a world-class accent
coach: transcribe phonetically what it actually heard, compare to the target,
score it, and return specific, encouraging corrections.

Why Gemini and not Claude? Pronunciation feedback requires *hearing* the audio.
A plain speech-to-text transcript would silently "autocorrect" the user's
mistakes to the nearest real word, hiding exactly the errors we want to coach.
Gemini's multimodal audio input lets the model judge the sounds directly.
"""

from __future__ import annotations

import base64
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db.connection import execute, fetch_all, fetch_one
from workers import gemini_client

log = logging.getLogger("eluinstnt.routers.pronunciation")

router = APIRouter(prefix="/api/pronunciation", tags=["pronunciation"])

# Hard cap on uploaded audio. A few seconds of 16kHz mono 16-bit PCM is well
# under this; the limit just stops a runaway/garbage upload.
_MAX_AUDIO_BYTES = 6 * 1024 * 1024  # ~6 MB

# A small, leveled English starter set. The UI also accepts a custom word, so
# this is just "something to practice right now" — not an exhaustive curriculum.
_STARTER_WORDS: list[dict] = [
    {"text": "comfortable", "hint": "KUMF-ter-bul (3 beats, the 'or' is silent)"},
    {"text": "Wednesday", "hint": "WENZ-day (the first 'd' is silent)"},
    {"text": "schedule", "hint": "SKEJ-ool (US) or SHED-yool (UK)"},
    {"text": "entrepreneur", "hint": "on-truh-pruh-NUR"},
    {"text": "specifically", "hint": "spuh-SIF-ik-lee"},
    {"text": "thorough", "hint": "THUR-oh (not 'through')"},
    {"text": "world", "hint": "one syllable: 'werld' — roll the r into the l"},
    {"text": "clothes", "hint": "sounds almost like 'close'"},
    {"text": "vegetable", "hint": "VEJ-tuh-bul (3 beats)"},
    {"text": "available", "hint": "uh-VAY-luh-bul"},
    {"text": "Could you please send me the details?", "hint": "a full sentence — keep it smooth"},
    {"text": "I would like to schedule a meeting.", "hint": "link the words, don't stop between each"},
]


class CheckRequest(BaseModel):
    target: str                 # the word/phrase the user was asked to say
    audio_base64: str           # raw base64 (no "data:" prefix)
    mime_type: str = "audio/wav"
    accent: str = "American"    # reference accent for the coaching ("American"/"British")


def _build_prompt(target: str, accent: str) -> str:
    return (
        f"The learner was asked to say this in {accent} English:\n"
        f'TARGET: "{target}"\n\n'
        "Listen to the attached audio of them saying it. Judge ONLY the "
        "pronunciation of the target — ignore background noise and recording "
        "quality. Be accurate but encouraging, like the world's best, kindest "
        "accent coach.\n\n"
        "Return ONLY this JSON object:\n"
        "{\n"
        '  "heard": "a plain phonetic spelling of what they ACTUALLY said, '
        'e.g. \\"KUMF-ter-bull\\"",\n'
        '  "is_correct": true/false,   // true only if a native speaker would '
        "clearly understand it\n"
        '  "score": 0-100,             // overall intelligibility/accuracy\n'
        '  "verdict": "one short line, e.g. \\"Very close!\\" or \\"Good!\\"",\n'
        '  "errors": [                 // [] if none; only real, audible issues\n'
        '    {"sound": "the syllable/sound that was off, e.g. \\"or\\"", '
        '"problem": "what was wrong in simple words", '
        '"fix": "a concrete mouth/tongue tip to fix it"}\n'
        "  ],\n"
        '  "correct_phonetic": "how the target SHOULD sound, plain phonetics",\n'
        '  "tip": "one friendly next-step coaching sentence"\n'
        "}\n\n"
        "Rules: keep every string short and simple (the learner is not a "
        "linguist). No IPA symbols — use plain readable spellings like "
        '"KUMF-ter-bul". If you genuinely cannot hear clear speech, set '
        'is_correct=false, score=0, and put "Could not hear you clearly — '
        'try again closer to the mic." in verdict.'
    )


_SYSTEM = (
    "You are an elite English pronunciation and accent coach. You are precise, "
    "warm, and concrete. You never invent errors that are not audible, and you "
    "never use IPA or jargon — only plain, encouraging guidance a beginner can "
    "act on immediately."
)


@router.get("/words")
async def starter_words() -> dict:
    """A small leveled list the UI can offer for quick practice."""
    return {"words": _STARTER_WORDS}


@router.get("/status")
async def coach_status() -> dict:
    """Whether the audio coach is ready (i.e. a Gemini key is configured)."""
    ready = await gemini_client.has_api_key()
    return {
        "ready": ready,
        "engine": "gemini-2.5-flash",
        "detail": (
            "Ready." if ready else
            "Add a Google Gemini API key in Settings to enable voice coaching."
        ),
    }


@router.post("/check")
async def check_pronunciation(req: CheckRequest) -> dict:
    target = (req.target or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="No target word/phrase provided.")
    if not req.audio_base64:
        raise HTTPException(status_code=400, detail="No audio received.")

    # Validate + size-check the audio without trusting the client.
    try:
        raw = base64.b64decode(req.audio_base64, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Audio was not valid base64.")
    if not raw:
        raise HTTPException(status_code=400, detail="Audio was empty.")
    if len(raw) > _MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Recording too long — keep it under a few seconds.")

    if not await gemini_client.has_api_key():
        raise HTTPException(
            status_code=400,
            detail="Voice coaching needs a Google Gemini API key. Add one in "
                   "Settings → AI provider, then try again.",
        )

    accent = "British" if (req.accent or "").lower().startswith("brit") else "American"
    result = await gemini_client.generate_json_with_audio(
        _build_prompt(target, accent),
        audio_b64=req.audio_base64,
        mime_type=req.mime_type or "audio/wav",
        system=_SYSTEM,
        temperature=0.3,
    )
    if not result:
        raise HTTPException(
            status_code=502,
            detail="The coach could not analyze that clip. Check your Gemini "
                   "key/quota and try again.",
        )

    # Normalize/guard the shape so the UI can rely on it.
    errors = result.get("errors")
    if not isinstance(errors, list):
        errors = []
    try:
        score = int(result.get("score", 0))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))
    heard = str(result.get("heard") or "").strip()
    is_correct = bool(result.get("is_correct"))

    # Record the attempt for the progress view. Best-effort — a logging
    # failure must never break the coaching response the user is waiting on.
    try:
        await execute(
            """
            INSERT INTO pronunciation_attempts (target, accent, score, is_correct, heard)
            VALUES ($1, $2, $3, $4, $5)
            """,
            target, accent, score, is_correct, heard,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[pronunciation] failed to log attempt: %s", e)

    return {
        "target": target,
        "heard": heard,
        "is_correct": is_correct,
        "score": score,
        "verdict": str(result.get("verdict") or "").strip(),
        "errors": errors[:6],
        "correct_phonetic": str(result.get("correct_phonetic") or "").strip(),
        "tip": str(result.get("tip") or "").strip(),
    }


@router.get("/history")
async def history() -> dict:
    """Recent attempts + progress stats for the Pronunciation screen.

    stats.trend compares the average of the last 10 attempts against the 10
    before that, so the learner can see whether they're improving.
    """
    recent = await fetch_all(
        """
        SELECT id, target, accent, score, is_correct, heard, created_at
        FROM pronunciation_attempts
        ORDER BY created_at DESC
        LIMIT 30
        """
    )

    agg = await fetch_one(
        """
        SELECT
            COUNT(*)::int AS total,
            COALESCE(ROUND(AVG(score))::int, 0) AS avg_score,
            COALESCE(MAX(score), 0) AS best_score,
            COUNT(*) FILTER (WHERE created_at::date = CURRENT_DATE)::int AS today
        FROM pronunciation_attempts
        """
    )

    # Improvement trend: avg of last 10 vs the 10 before that.
    trend_rows = await fetch_all(
        "SELECT score FROM pronunciation_attempts ORDER BY created_at DESC LIMIT 20"
    )
    scores = [int(r["score"]) for r in trend_rows]
    last10 = scores[:10]
    prev10 = scores[10:20]
    trend = 0
    if last10 and prev10:
        trend = round(sum(last10) / len(last10) - sum(prev10) / len(prev10))

    # Per-word best (the words they've practiced, ranked by best score).
    per_word = await fetch_all(
        """
        SELECT target,
               MAX(score)::int AS best,
               COUNT(*)::int   AS attempts
        FROM pronunciation_attempts
        GROUP BY target
        ORDER BY MAX(created_at) DESC
        LIMIT 12
        """
    )

    def _ser(rows):
        out = []
        for r in rows:
            d = dict(r)
            if d.get("created_at") is not None:
                d["created_at"] = d["created_at"].isoformat()
            out.append(d)
        return out

    return {
        "recent": _ser(recent),
        "per_word": _ser(per_word),
        "stats": {
            "total": (agg or {}).get("total", 0),
            "avg_score": (agg or {}).get("avg_score", 0),
            "best_score": (agg or {}).get("best_score", 0),
            "today": (agg or {}).get("today", 0),
            "trend": trend,
        },
    }
