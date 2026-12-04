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
import io
import logging
import sys
import wave
from array import array

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db.connection import execute, fetch_all, fetch_one
from workers import ai_core, ai_modules, gemini_client
from workers.ai_core import AIError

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


_ACCENT_GUIDE = {
    "American": (
        "General American: rhotic (every written r is pronounced), flapped t between "
        "vowels (water sounds like WAH-der), the a in bath/dance as in cat."
    ),
    "British": (
        "Standard Southern British (RP): non-rhotic (no r sound before a consonant or at "
        "the end of a word: car sounds like KAH), crisp t between vowels, the a in "
        "bath/dance as in father."
    ),
}


def _build_prompt(target: str, accent: str) -> str:
    return (
        f"The learner was asked to say this in {accent} English:\n"
        f'TARGET: "{target}"\n\n'
        f"Reference accent: {_ACCENT_GUIDE[accent]}\n\n"
        "Listen to the attached recording. Judge ONLY how the target was pronounced, "
        "against the reference accent above. Ignore background noise and microphone "
        "quality. Be accurate and encouraging, like the world's best, kindest accent coach.\n\n"
        "Work in this order and fill every field of the JSON schema:\n"
        "- heard: a plain respelling of exactly what they ACTUALLY said, syllable by "
        "syllable, as if you had not been told the target. Do not autocorrect toward the "
        "target: extra, missing or changed syllables and sounds must show up here.\n"
        "- syllables_heard: how many syllables they actually said.\n"
        "- speech_detected: true whenever you could make out any spoken words; false only "
        "for silence or pure noise.\n"
        "- is_correct: true only if a native speaker of this accent would clearly understand it.\n"
        "- score: 0-100 overall accuracy for this accent (0 if no speech).\n"
        "- verdict: one short line, e.g. Very close!\n"
        "- errors: only real, audible problems (empty list if none). Each has the sound that "
        "was off, the problem in simple words, and a concrete mouth/tongue fix.\n"
        "- correct_phonetic: how the target SHOULD sound in this accent, as a plain "
        "respelling with the stressed syllable in CAPITALS (e.g. KUMF-tuh-bul).\n"
        "- ipa: the same in IPA for this accent, between slashes.\n"
        "- stress: which syllable carries the main stress, in a few words.\n"
        "- accent_note: one sentence on how American and British pronunciations of this "
        "target differ, or that they are the same. Leave it empty if you are not sure.\n"
        "- tip: one friendly next-step coaching sentence.\n"
        "Keep every string short and simple: the learner is not a linguist. If there is no "
        "clear speech, set speech_detected=false, is_correct=false, score=0 and verdict "
        "to: Could not hear you clearly. Try again closer to the mic."
    )


_SYSTEM = (
    "You are an elite English pronunciation and accent coach. You are precise, "
    "warm, and concrete. You never invent errors that are not audible, and you "
    "explain everything in plain words a beginner can act on immediately."
)

# Gemini structured-output schema (OpenAPI subset): the answer must match it.
_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "speech_detected": {"type": "BOOLEAN"},
        "heard": {"type": "STRING"},
        "syllables_heard": {"type": "INTEGER"},
        "is_correct": {"type": "BOOLEAN"},
        "score": {"type": "INTEGER"},
        "verdict": {"type": "STRING"},
        "errors": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "sound": {"type": "STRING"},
                    "problem": {"type": "STRING"},
                    "fix": {"type": "STRING"},
                },
                "required": ["sound", "problem", "fix"],
            },
        },
        "correct_phonetic": {"type": "STRING"},
        "ipa": {"type": "STRING"},
        "stress": {"type": "STRING"},
        "accent_note": {"type": "STRING"},
        "tip": {"type": "STRING"},
    },
    "required": ["speech_detected", "heard", "syllables_heard", "is_correct", "score", "verdict",
                 "errors", "correct_phonetic", "ipa", "stress", "accent_note", "tip"],
    # Listen → transcribe → find errors → score → only then the model answer.
    "propertyOrdering": ["heard", "syllables_heard", "speech_detected", "errors", "score",
                         "is_correct", "verdict", "correct_phonetic", "ipa", "stress",
                         "accent_note", "tip"],
}

_MIN_SECONDS = 0.3
_MAX_SECONDS = 30.0


def _inspect_audio(raw: bytes, mime: str) -> dict:
    """Validate the recording before spending quota on it. Raises AIError
    (invalid_audio) with a message the learner can act on."""
    info: dict = {"bytes": len(raw)}
    if mime not in ("audio/wav", "audio/x-wav", "audio/wave"):
        return info  # other formats: Gemini validates them
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise AIError("invalid_audio", "The recording isn't a valid WAV file. Record again.",
                      provider="gemini", local=True)
    try:
        with wave.open(io.BytesIO(raw)) as w:
            channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            pcm = w.readframes(frames)
    except (wave.Error, EOFError) as e:
        raise AIError("invalid_audio", "The WAV recording is damaged. Record again.",
                      provider="gemini", detail=str(e), local=True) from e
    if not rate or not frames:
        raise AIError("invalid_audio", "The recording is empty. Record again.", provider="gemini", local=True)
    seconds = frames / float(rate)
    info.update({"seconds": round(seconds, 2), "rate": rate, "channels": channels})
    if seconds < _MIN_SECONDS:
        raise AIError("invalid_audio", "That recording was too short. Hold the button while you speak.",
                      provider="gemini", local=True)
    if seconds > _MAX_SECONDS:
        raise AIError("invalid_audio", f"That recording is {seconds:.0f}s long. Keep it under {int(_MAX_SECONDS)}s.",
                      provider="gemini", local=True)
    if width == 2 and pcm:
        samples = array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if sys.byteorder == "big":
            samples.byteswap()
        peak = max((abs(x) for x in samples), default=0) / 32768.0
        info["peak"] = round(peak, 4)
        if peak < 0.01:
            raise AIError(
                "invalid_audio",
                "We couldn't hear anything: the recording is silent. Check that the right "
                "microphone is selected and not muted, then try again.",
                provider="gemini", local=True,
            )
    return info


def _clean_errors(items) -> list[dict]:
    out = []
    for e in items if isinstance(items, list) else []:
        if not isinstance(e, dict):
            continue
        row = {k: str(e.get(k) or "").strip()[:200] for k in ("sound", "problem", "fix")}
        if any(row.values()):
            out.append(row)
    return out[:6]


@router.get("/words")
async def starter_words() -> dict:
    """A small leveled list the UI can offer for quick practice."""
    return {"words": _STARTER_WORDS}


@router.get("/status")
async def coach_status() -> dict:
    """Whether the audio coach is ready (a Gemini key, an allowed model, not paused)."""
    cfg = await ai_modules.get_module_config("pronunciation")
    model = cfg["model"]
    if not await gemini_client.has_api_key():
        return {"ready": False, "engine": model, "code": "missing_key",
                "detail": "Add a Google Gemini API key in Settings > AI configuration to enable voice coaching."}
    blocked = await gemini_client.model_allowed(model)
    if blocked:
        return {"ready": False, "engine": model, "code": blocked.kind, "detail": blocked.message}
    paused = ai_core.check_circuit("gemini", model)
    if paused:
        return {"ready": False, "engine": model, "code": paused.kind, "detail": paused.message,
                "retry_after": paused.retry_after}
    caps = await gemini_client._setting("gemini_audio_capability", {}) or {}
    return {"ready": True, "engine": model, "audio_verified": (caps.get(model) or {}).get("ok"),
            "detail": "Ready."}


@router.post("/check")
async def check_pronunciation(req: CheckRequest) -> dict:
    target = (req.target or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="No target word/phrase provided.")
    if len(target) > 200:
        raise HTTPException(status_code=400, detail="Keep the practice text under 200 characters.")
    if not req.audio_base64:
        raise AIError("invalid_audio", "No audio was received. Record again.", provider="gemini", local=True)

    try:
        raw = base64.b64decode(req.audio_base64, validate=True)
    except Exception:
        raise AIError("invalid_audio", "The audio upload was corrupted (bad base64). Record again.",
                      provider="gemini", local=True) from None
    if not raw:
        raise AIError("invalid_audio", "The recording was empty. Record again.", provider="gemini", local=True)
    if len(raw) > _MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Recording too long. Keep it under a few seconds.")

    mime = (req.mime_type or "audio/wav").split(";")[0].strip().lower()
    accent = "British" if (req.accent or "").lower().startswith("brit") else "American"
    cfg = await ai_modules.get_module_config("pronunciation")
    model = cfg["model"]

    with ai_core.module_context("pronunciation"):
        try:
            audio_info = _inspect_audio(raw, mime)
        except AIError as e:
            e.model = model
            await ai_core.record_call(module="pronunciation", provider="gemini", model=model,
                                      status="skipped", error=e)
            raise
        log.info("[pronunciation] checking %.2fs clip with %s (%s)", audio_info.get("seconds") or 0, model, accent)
        result = await gemini_client.generate_json_with_audio(
            _build_prompt(target, accent),
            audio_b64=req.audio_base64,
            mime_type=mime,
            system=_SYSTEM,
            model=model,
            temperature=0,
            max_tokens=3072,
            response_schema=_RESPONSE_SCHEMA,
            thinking_budget=1024,
            timeout=45,
        )

    # Normalize/guard the shape so the UI can rely on it.
    try:
        score = int(round(float(result.get("score", 0))))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))
    speech = result.get("speech_detected")
    speech = True if speech is None else bool(speech)
    if not speech:
        score = 0
    heard = str(result.get("heard") or "").strip()[:200]
    is_correct = bool(result.get("is_correct")) and speech
    verdict = str(result.get("verdict") or "").strip()[:160]
    if not verdict:
        raise AIError("invalid_response", "The coach's answer was incomplete. Try again.",
                      provider="gemini", model=model)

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
        "accent": accent,
        "model": model,
        "speech_detected": speech,
        "heard": heard,
        "is_correct": is_correct,
        "score": score,
        "verdict": verdict,
        "errors": _clean_errors(result.get("errors")),
        "syllables_heard": result.get("syllables_heard") if isinstance(result.get("syllables_heard"), int) else None,
        "correct_phonetic": str(result.get("correct_phonetic") or "").strip()[:120],
        "ipa": str(result.get("ipa") or "").strip()[:120],
        "stress": str(result.get("stress") or "").strip()[:160],
        "accent_note": str(result.get("accent_note") or "").strip()[:240],
        "tip": str(result.get("tip") or "").strip()[:240],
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
