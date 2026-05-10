"""
EluInstnt — WhatsApp message generator
=======================================
For Bangladesh (and other WhatsApp-first markets), a phone number is
worth more than an email — research consistently shows 15-20% reply
rates on WhatsApp vs. ~2% on cold email.

This module generates a short, WhatsApp-appropriate outreach message
for a lead using whatever LLM the user has configured for the
``email_writer`` task in ``ai_task_config``. We deliberately use the
same router as the email writer so users who switch the writer to
Claude get Claude-quality WhatsApp messages too, without a separate
config row.

Why a separate module from writer.py?
* WhatsApp messages are *much* shorter than cold emails (≤300 chars
  typical) and have different conventions (no subject line, casual
  tone, emoji acceptable, no signature).
* The intent is different — WhatsApp is "wave hello and ask", email
  is "frame the value prop and ask".
* Keeping it isolated avoids polluting writer.py's prompts with
  if/else for channel.

Public surface
--------------
``generate_whatsapp_message(lead) -> dict``
    Returns ``{"text", "wa_url", "phone_clean", "ok", "error"}``.
"""

from __future__ import annotations

import logging
import re
from typing import Optional
from urllib.parse import quote

from workers import llm_client

log = logging.getLogger("eluinstnt.whatsapp")

# Bangladesh country code default — most BD numbers in the leads table
# come without the +880 prefix (e.g. "01749-571666"). When we build a
# wa.me URL we need the country code or WhatsApp won't open the chat.
# We don't auto-prefix for non-BD numbers; users in other markets can
# pass their own already-formatted number.
_BD_COUNTRY_CODE = "880"

# A reasonable hard cap for WhatsApp messages. Longer messages look
# spammy and many users won't read past the preview. The LLM is also
# instructed to stay under this, but we truncate as a safety net.
_MAX_CHARS = 320


def clean_phone_for_whatsapp(raw: str, default_country_code: str = _BD_COUNTRY_CODE) -> Optional[str]:
    """Strip a phone number to digits and prepend a country code if needed.

    Examples:
        "01749-571666"   → "8801749571666"   (BD local → +880 prefixed)
        "+880 1749 571666" → "8801749571666" (already international)
        "+44 20 7946 0958" → "442079460958"  (UK number untouched)
        ""               → None
        "abc"            → None

    The heuristic for "needs BD prefix" is: starts with 0 (Bangladeshi
    landlines/mobiles always start with 0 locally) AND has 10–11 digits
    after stripping non-digits. Numbers already starting with a country
    code (anything not 0) are left alone.
    """
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None

    # Strip a leading "00" international prefix if present — some BD
    # users type "00880…" which is the older E.164 dialling form.
    if digits.startswith("00"):
        digits = digits[2:]

    # Local BD format: starts with 0, 10–11 digits total → prepend 880.
    if digits.startswith("0") and 10 <= len(digits) <= 11:
        digits = default_country_code + digits[1:]

    # Sanity: WhatsApp numbers are 8–15 digits including country code.
    if len(digits) < 8 or len(digits) > 15:
        return None

    return digits


def _build_wa_url(phone_clean: str, message: str) -> str:
    """Build a wa.me deep link with URL-encoded message body."""
    # quote() with empty safe-chars matches WhatsApp's expected encoding
    # (spaces become %20, not +).
    return f"https://wa.me/{phone_clean}?text={quote(message, safe='')}"


# --------------------------------------------------------------------------- #
# LLM prompt
# --------------------------------------------------------------------------- #
_WHATSAPP_SYSTEM_PROMPT = """You write short, friendly WhatsApp business outreach messages.

Rules:
- Maximum 280 characters total. Shorter is better.
- Casual but professional tone — write like a real person, not a marketer.
- Open with a one-line, specific compliment about their work or business.
- One short value proposition line.
- End with ONE casual question to invite a reply.
- NO subject line, NO formal signature, NO marketing buzzwords.
- NO emojis unless the recipient's business style is playful.
- Do NOT mention "I noticed your website" or "I came across your business" — generic AI tells.
- Output ONLY the message text. No quotes, no preamble, no explanation."""


def _build_user_prompt(
    business_name: str,
    business_type: Optional[str],
    location: Optional[str],
    website: Optional[str],
    analysis_summary: Optional[str],
    sender_name: Optional[str],
    sender_pitch: Optional[str],
) -> str:
    """Compose the lead-specific context the LLM uses to write the message."""
    parts: list[str] = [
        f"Recipient business: {business_name}",
    ]
    if business_type:
        parts.append(f"Business type: {business_type}")
    if location:
        parts.append(f"Location: {location}")
    if website:
        parts.append(f"Website: {website}")
    if analysis_summary:
        # Cap the analysis summary so we don't blow out the context
        # window with a 5KB website analysis dump.
        parts.append(f"What we noticed about them: {analysis_summary[:600]}")
    if sender_name:
        parts.append(f"Your name: {sender_name}")
    if sender_pitch:
        parts.append(f"Your offer (one line): {sender_pitch}")
    parts.append(
        "\nWrite the WhatsApp message now. Output ONLY the message text."
    )
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
async def generate_whatsapp_message(
    *,
    business_name: str,
    phone: str,
    business_type: Optional[str] = None,
    location: Optional[str] = None,
    website: Optional[str] = None,
    analysis_summary: Optional[str] = None,
    sender_name: Optional[str] = None,
    sender_pitch: Optional[str] = None,
    lead_id: Optional[int] = None,
) -> dict:
    """Generate a personalised WhatsApp outreach message for one lead.

    Returns a dict::

        {
            "text": str | None,        # the message body, or None on failure
            "wa_url": str | None,      # full https://wa.me/... URL ready to open
            "phone_clean": str | None, # digits-only number used in the URL
            "ok": bool,
            "error": str | None,
        }

    Never raises — UI calls this from a button click and shouldn't have
    to wrap it in error handling. Failure cases just return ``ok=False``
    with a human-readable ``error`` the UI can show.
    """
    # Step 1: validate / normalise phone first. If the phone is unusable,
    # there's no point hitting the LLM — saves a Claude call.
    phone_clean = clean_phone_for_whatsapp(phone)
    if not phone_clean:
        return {
            "text": None, "wa_url": None, "phone_clean": None,
            "ok": False, "error": "Phone number could not be parsed.",
        }

    # Step 2: ask the configured email_writer LLM to write the message.
    # We use the email_writer task slot rather than a dedicated whatsapp
    # task because the user-facing setting "Email Writer LLM" already
    # captures their model preference — adding another task config row
    # for WhatsApp would be over-engineering for a feature most users
    # won't customise separately.
    try:
        result = await llm_client.generate(
            task_name="email_writer",
            prompt=_build_user_prompt(
                business_name=business_name,
                business_type=business_type,
                location=location,
                website=website,
                analysis_summary=analysis_summary,
                sender_name=sender_name,
                sender_pitch=sender_pitch,
            ),
            system=_WHATSAPP_SYSTEM_PROMPT,
            use_cache=True,           # system prompt is identical per call → cache hits
            lead_id=lead_id,
            max_tokens=200,           # plenty for a 280-char message
            temperature=0.8,          # slightly above writer default — chattier tone
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[whatsapp] LLM call failed for lead %s: %s", lead_id, e)
        return {
            "text": None, "wa_url": None, "phone_clean": phone_clean,
            "ok": False, "error": f"LLM error: {e}",
        }

    if not result.get("ok") or not result.get("text"):
        return {
            "text": None, "wa_url": None, "phone_clean": phone_clean,
            "ok": False, "error": result.get("error") or "Empty LLM response.",
        }

    text = result["text"].strip()

    # Strip any quotation marks the LLM wrapped the message in despite
    # the system prompt instructing not to. Some local Ollama models
    # struggle with that rule.
    if len(text) >= 2 and text[0] in ('"', "'") and text[-1] == text[0]:
        text = text[1:-1].strip()

    # Truncate as a safety net — LLM should already comply but just in case.
    if len(text) > _MAX_CHARS:
        text = text[: _MAX_CHARS - 1].rstrip() + "…"

    return {
        "text": text,
        "wa_url": _build_wa_url(phone_clean, text),
        "phone_clean": phone_clean,
        "ok": True,
        "error": None,
    }