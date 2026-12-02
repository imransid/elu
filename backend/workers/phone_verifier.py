"""
EluInstnt — phone validation + normalization (libphonenumber)
=============================================================
The lead pipeline scrapes phone numbers from maps/websites but never validated
them — a length>=7 check let obvious junk through. This runs each number through
Google's libphonenumber (the ``phonenumbers`` port) to answer "is this a real,
dial-able number?" and to normalize it to E.164, which also feeds the lead
realness score and de-dupes numbers written in different formats.

Best-effort: if ``phonenumbers`` isn't installed, or the number can't be parsed,
it returns a ``valid=None`` ("unknown") result and never raises — a missing/odd
phone should never break enrichment.

Region matters: a scraped local number like "020 7946 0000" is meaningless
without a country. Pass ``default_region`` (an ISO-3166 alpha-2 like "GB", "US",
"BD") derived from where the lead was found; an E.164 number (starting "+") is
parsed without it.
"""

from __future__ import annotations

import logging

log = logging.getLogger("eluinstnt.phone_verifier")

try:
    import phonenumbers
    from phonenumbers import PhoneNumberType
    _OK = True
except ImportError:  # pragma: no cover - dep optional
    _OK = False

_TYPE_NAME = {}
if _OK:
    _TYPE_NAME = {
        PhoneNumberType.MOBILE: "mobile",
        PhoneNumberType.FIXED_LINE: "fixed_line",
        PhoneNumberType.FIXED_LINE_OR_MOBILE: "fixed_or_mobile",
        PhoneNumberType.TOLL_FREE: "toll_free",
        PhoneNumberType.VOIP: "voip",
        PhoneNumberType.PREMIUM_RATE: "premium_rate",
    }


def available() -> bool:
    return _OK


def verify_phone(raw: str | None, *, default_region: str | None = None) -> dict:
    """Validate + normalize one phone number.

    Returns a dict (never raises):
      {valid, e164, national, region, type, reason}
    ``valid`` is True/False when we can decide, or None when we can't (no lib,
    empty input) so the caller can treat it as "unknown" rather than "bad".
    """
    if not _OK or not raw or not str(raw).strip():
        return {"valid": None, "e164": None, "national": None, "region": None,
                "type": None, "reason": "phonenumbers unavailable or empty input"}
    region = (default_region or "").strip().upper() or None
    try:
        num = phonenumbers.parse(str(raw), region)
    except phonenumbers.NumberParseException as e:
        return {"valid": False, "e164": None, "national": None, "region": None,
                "type": None, "reason": f"could not parse ({e.error_type})"}
    valid = phonenumbers.is_valid_number(num)
    e164 = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164) if valid else None
    national = (phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.NATIONAL)
                if valid else None)
    reg = phonenumbers.region_code_for_number(num)
    ntype = _TYPE_NAME.get(phonenumbers.number_type(num), "unknown")
    reason = ("valid, dial-able number" if valid
              else ("right length but not a real number for the region"
                    if phonenumbers.is_possible_number(num) else "not a possible number"))
    return {"valid": bool(valid), "e164": e164, "national": national,
            "region": reg, "type": ntype, "reason": reason}
