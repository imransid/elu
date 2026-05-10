"""
EluInstnt — Safe email verifier
================================
Validates email addresses *without* the SMTP probing that gets
self-hosted setups blacklisted on Spamhaus. We deliberately stay on
the cautious side of the trade-off:

* What we DO check:
    1. Format / syntax (regex + length limits)
    2. Domain part is well-formed
    3. Domain is NOT a disposable inbox (mailinator.com, etc.)
    4. Domain is NOT a known role-spam dump (no-reply@, abuse@, etc.)
    5. Domain has a valid MX record (DNS, no SMTP handshake)

* What we deliberately DO NOT check:
    - SMTP RCPT TO probe — the canonical "does this mailbox exist"
      handshake. It's the gold standard for verification, but it
      also looks like address harvesting to mail servers, and they
      throttle, greylist, or blacklist source IPs that do it. From
      a residential / home Mac IP this kills your personal Gmail
      delivery within days. Commercial verifiers solve this with
      rotating IP pools. We can't replicate that, so we don't try.

The goal is to drop the *obvious* garbage (typos, fake-domain
patterns, dead domains, disposables) before they hit the writer
and the bulk sender. We accept that ~10-15% of "valid" addresses
will still bounce; that's acceptable when the alternative is
having your sender domain torched.

Public surface
--------------
``verify_email(email) -> VerificationResult``
    The main entry point. Run synchronously OR awaited from async
    code (DNS resolution is async).
``looks_valid_format(email) -> bool``
    Cheap regex-only check with no DNS. Useful when you only want
    to filter obvious junk without making network calls.
``is_disposable(domain) -> bool``
    Disposable-domain check using a baked-in list. No network call.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("eluinstnt.email_verifier")

# RFC 5321 length limits: local-part ≤ 64, domain ≤ 255, total ≤ 254.
# We're a touch stricter on local-part (most real addresses are <30).
_LOCAL_MAX = 64
_DOMAIN_MAX = 255
_TOTAL_MAX = 254

# Same regex the rest of the codebase uses, for consistency. This is a
# practical regex, not RFC-perfect — the perfect one is 6,000+ chars
# and rejects valid edge cases people never use.
_EMAIL_RE = re.compile(
    r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)+$"
)

# Common typo TLDs we should reject — these are the bottom-of-the-funnel
# noise that pattern-matching email finders generate.
_BAD_TLDS: frozenset[str] = frozenset({
    "con",     # typo of .com
    "cmo",     # typo of .com
    "coom",    # typo of .com
    "comm",    # typo of .com
    "ney",     # typo of .net
    "nett",    # typo of .net
    "ogr",     # typo of .org
    "orgg",    # typo of .org
    "test",
    "example",
    "invalid",
    "localhost",
    "local",
})

# Role-based addresses we deprioritise (don't reject — many small
# businesses legitimately use info@). This list is shorter than the
# enricher's ``_SKIP_PREFIXES`` because here we're doing post-hoc
# verification, not extraction. We just flag them as low-confidence.
_ROLE_PREFIXES: frozenset[str] = frozenset({
    "no-reply", "noreply", "donotreply", "do-not-reply",
    "abuse", "postmaster", "mailer-daemon",
})

# Disposable domain list. Pulled from the canonical
# disposable-email-domains list at the time of writing — we ship a
# subset (the most common) baked in, with a comment pointing at the
# upstream for users who want to refresh it. Keeping the list in code
# avoids a runtime dependency on either the package OR a network fetch.
#
# Source: https://github.com/disposable-email-domains/disposable-email-domains
# Last sync: 2026-05 (top ~150 by volume; full list is 4500+).
_DISPOSABLE_DOMAINS: frozenset[str] = frozenset({
    "mailinator.com", "guerrillamail.com", "guerrillamail.net",
    "guerrillamail.org", "guerrillamailblock.com", "sharklasers.com",
    "10minutemail.com", "10minutemail.net", "20minutemail.com",
    "tempmail.com", "tempmail.net", "tempmailo.com",
    "temp-mail.org", "temp-mail.io", "temp-mail.com",
    "throwawaymail.com", "throwaway.email",
    "trashmail.com", "trashmail.net", "trashmail.io", "trashmail.org",
    "yopmail.com", "yopmail.fr", "yopmail.net",
    "maildrop.cc", "fakeinbox.com", "spam4.me", "spamgourmet.com",
    "getnada.com", "getairmail.com", "armyspy.com",
    "mohmal.com", "mvrht.net", "mvrht.com",
    "burnermail.io", "anonbox.net", "anonymbox.com",
    "discard.email", "discardmail.com", "discardmail.de",
    "dispostable.com", "dropmail.me",
    "emailondeck.com", "emltmp.com",
    "fake-mail.net", "fakemail.fr", "fakemail.net",
    "33mail.com", "rootfest.net", "spambog.com", "spambog.de",
    "incognitomail.com", "mailcatch.com", "mailnesia.com",
    "mintemail.com", "mytemp.email", "mt2015.com", "mytrashmail.com",
    "rcpt.at", "secretemail.de", "selfdestructingmail.com",
    "sneakmail.de", "spamavert.com", "spambox.us", "spamfree24.org",
    "spamhole.com", "spaml.com", "tempinbox.com", "tempmail2.com",
    "tempmailaddress.com", "trashemail.de", "wegwerfemail.de",
    "yepmail.net", "zetmail.com", "zoemail.org",
    "moakt.com", "moakt.cc", "moakt.ws",
    "mailsac.com", "tafmail.com", "talkinator.com",
    "armyspy.com", "cuvox.de", "dayrep.com", "einrot.com",
    "fleckens.hu", "gustr.com", "jourrapide.com", "rhyta.com",
    "superrito.com", "teleworm.us",
    "0-mail.com", "0wnd.net", "0wnd.org",
    "10minutemailbox.com", "11163.com", "1secmail.com", "1secmail.net",
    "1secmail.org", "23ozhc.com", "2anom.com", "30minutemail.com",
    "33mail.com", "4tb.host", "4warding.com", "4warding.net",
    "4warding.org", "deadaddress.com", "iozak.com", "kasmail.com",
    "kurzepost.de", "mailblocks.com", "mailmoat.com", "mt2014.com",
    "owlpic.com", "pjjkp.com", "spambooger.com", "spamcero.com",
    "spamday.com", "spamdecoy.net", "spamfighter.cf", "spamfighter.ga",
    "spamhereplease.com", "spaminator.de", "spammotel.com",
    "spamoff.de", "spamslicer.com", "speed.1s.fr", "tagyourself.com",
    "thanksnospam.info", "thankyou2010.com", "thecloudindex.com",
    "uggsrock.com", "wegwerf-email.de",
})


@dataclass(slots=True)
class VerificationResult:
    """Outcome of a single ``verify_email`` call.

    The ``status`` field uses the same vocabulary as commercial verifiers
    (Hunter, ZeroBounce) so users moving on/off our verifier can reason
    about results consistently:

      * ``valid``   — passed all checks, safe to send.
      * ``risky``   — looks legit but has a yellow flag (role address,
                      catch-all domain). Send if you want, expect lower
                      reply quality.
      * ``invalid`` — definitively bad: format, dead domain, disposable.
                      Do NOT send.
      * ``unknown`` — DNS lookup failed for transient reasons (timeout,
                      flaky network). Caller should retry later.
    """
    email: str
    status: str                                 # 'valid' | 'risky' | 'invalid' | 'unknown'
    reason: str = ""                            # human-readable explanation
    confidence: int = 0                         # 0-100, rough quality score
    is_disposable: bool = False
    is_role_address: bool = False
    has_mx: bool = False
    domain: Optional[str] = None
    flags: list[str] = field(default_factory=list)  # list of low-level signals


# --------------------------------------------------------------------------- #
# Helpers — pure, no IO
# --------------------------------------------------------------------------- #
def looks_valid_format(email: str) -> bool:
    """Cheap syntax-only check. No DNS, no allocations beyond the regex.

    Useful for filtering an entire scraped list down to "plausibly emails"
    before running the more expensive ``verify_email``.
    """
    if not email or not isinstance(email, str):
        return False
    e = email.strip()
    if len(e) > _TOTAL_MAX:
        return False
    if "@" not in e:
        return False
    local, _, domain = e.rpartition("@")
    if not local or not domain:
        return False
    if len(local) > _LOCAL_MAX or len(domain) > _DOMAIN_MAX:
        return False
    if ".." in e:
        return False
    return _EMAIL_RE.match(e) is not None


def is_disposable(domain: str) -> bool:
    """Check the baked-in disposable-domain set.

    Case-insensitive — we lowercase before lookup. Returns False for
    empty input rather than raising; callers shouldn't crash on a
    typo-empty domain.
    """
    if not domain:
        return False
    return domain.strip().lower() in _DISPOSABLE_DOMAINS


def _is_role_local(local: str) -> bool:
    """True if the local-part is one of the well-known role addresses."""
    return local.lower() in _ROLE_PREFIXES


def _looks_like_typo_tld(domain: str) -> bool:
    """Reject obvious TLD typos (.con, .cmo, .test, etc.)."""
    parts = domain.lower().rsplit(".", 1)
    if len(parts) != 2:
        return False
    return parts[1] in _BAD_TLDS


# --------------------------------------------------------------------------- #
# DNS MX check — uses dnspython if available, else a no-op fallback
# --------------------------------------------------------------------------- #
async def _check_mx_record(domain: str, *, timeout: float = 4.0) -> tuple[bool, str]:
    """Return ``(has_mx, status)`` for the domain.

    Status is one of:
      * ``"ok"``      — MX record exists
      * ``"no_mx"``   — domain has no MX records (mail won't deliver)
      * ``"nxdomain"`` — domain doesn't exist at all
      * ``"timeout"`` — DNS query timed out (caller should treat as unknown)
      * ``"error"``   — other resolver error (treat as unknown)
      * ``"skipped"`` — dnspython not installed; we couldn't check

    Why dnspython and not stdlib: Python's stdlib has ``socket.getaddrinfo``
    for A/AAAA lookups but no native MX query. ``dnspython`` is the
    standard third-party DNS library and is already a transitive dep
    of many web frameworks. If it's not installed, we degrade to
    "skipped" rather than failing the whole verification.
    """
    try:
        import dns.asyncresolver
        import dns.exception
        import dns.resolver
    except ImportError:
        log.debug("[verifier] dnspython not installed — skipping MX check")
        return False, "skipped"

    try:
        resolver = dns.asyncresolver.Resolver()
        resolver.lifetime = timeout
        resolver.timeout = timeout
        try:
            answers = await resolver.resolve(domain, "MX")
        except dns.resolver.NoAnswer:
            return False, "no_mx"
        except dns.resolver.NXDOMAIN:
            return False, "nxdomain"
        except dns.exception.Timeout:
            return False, "timeout"
        # Some domains return an empty answer list rather than raising.
        if not answers or not list(answers):
            return False, "no_mx"
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        log.debug("[verifier] DNS resolver error for %s: %s", domain, e)
        return False, "error"


# --------------------------------------------------------------------------- #
# Public verify entrypoint
# --------------------------------------------------------------------------- #
async def verify_email(
    email: str,
    *,
    skip_mx: bool = False,
    timeout: float = 4.0,
) -> VerificationResult:
    """Run the full layered verification on one email address.

    Args:
        email: The address to verify.
        skip_mx: If True, only do format / disposable / role checks. Use
            for a fast first pass over a large list when you'll do MX
            checks separately in a batch.
        timeout: DNS query timeout in seconds.

    Returns:
        ``VerificationResult`` — status field is the headline answer.

    Notes:
        * Never raises. Failure modes return status="unknown" or
          status="invalid" with a populated ``reason`` field.
        * Confidence score is approximate. 90+ = trust it, 60-89 =
          probably fine, <60 = risky.
    """
    raw = (email or "").strip().lower()

    # 1. Format check.
    if not looks_valid_format(raw):
        return VerificationResult(
            email=raw, status="invalid", confidence=0,
            reason="Address failed format check (regex / length).",
        )

    local, _, domain = raw.rpartition("@")
    flags: list[str] = []

    # 2. Disposable domain.
    disposable = is_disposable(domain)
    if disposable:
        return VerificationResult(
            email=raw, status="invalid", confidence=0, domain=domain,
            is_disposable=True,
            reason=f"Domain {domain!r} is a known disposable email provider.",
            flags=["disposable"],
        )

    # 3. Obvious TLD typo.
    if _looks_like_typo_tld(domain):
        return VerificationResult(
            email=raw, status="invalid", confidence=0, domain=domain,
            reason=f"Domain {domain!r} uses a non-existent TLD (likely typo).",
            flags=["bad_tld"],
        )

    # 4. Role address — flag, don't reject.
    role = _is_role_local(local)
    if role:
        flags.append("role_address")

    # 5. MX record check (optional).
    has_mx = False
    mx_status = "skipped"
    if not skip_mx:
        has_mx, mx_status = await _check_mx_record(domain, timeout=timeout)
        if mx_status in ("nxdomain", "no_mx"):
            return VerificationResult(
                email=raw, status="invalid", confidence=5, domain=domain,
                has_mx=False, is_role_address=role,
                reason=(
                    f"Domain {domain!r} has no MX records — "
                    f"mail cannot be delivered ({mx_status})."
                ),
                flags=flags + [mx_status],
            )
        if mx_status in ("timeout", "error"):
            # We don't know — let the caller decide. Most callers should
            # treat unknown as "send anyway" since false-negatives here
            # are common (slow DNS, residential resolver hiccups).
            return VerificationResult(
                email=raw, status="unknown", confidence=50, domain=domain,
                is_role_address=role, has_mx=False,
                reason=f"DNS lookup did not complete ({mx_status}). Treat as unverified.",
                flags=flags + [mx_status],
            )

    # 6. Score the survivors.
    confidence = 90
    status = "valid"
    if role:
        confidence -= 25
        status = "risky"
    if mx_status == "skipped":
        confidence -= 15  # we just skipped the strongest signal
        if status == "valid":
            status = "risky"

    reason = (
        f"Format OK · domain {domain!r} not disposable"
        + (" · MX record verified" if has_mx else "")
        + (" · role address (lower confidence)" if role else "")
        + "."
    )

    return VerificationResult(
        email=raw,
        status=status,
        confidence=max(0, min(100, confidence)),
        reason=reason,
        is_disposable=False,
        is_role_address=role,
        has_mx=has_mx,
        domain=domain,
        flags=flags,
    )


async def verify_many(
    emails: list[str],
    *,
    concurrency: int = 8,
    timeout: float = 4.0,
) -> list[VerificationResult]:
    """Verify a list of addresses concurrently.

    Caps in-flight DNS queries at ``concurrency`` to avoid hammering
    the user's local resolver. 8 is a sensible default — enough to
    keep the pipeline brisk on a 60-lead batch (~10 seconds total)
    without setting off rate-limits on consumer DNS providers.
    """
    if not emails:
        return []
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _one(addr: str) -> VerificationResult:
        async with sem:
            return await verify_email(addr, timeout=timeout)

    return await asyncio.gather(*(_one(e) for e in emails))