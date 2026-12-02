"""
EluInstnt — lead "realness" scoring (is this a REAL business, not fake/placeholder?)
====================================================================================
The pipeline finds leads but had almost no way to tell a real, active business from
a dead/parked domain, a name-regex false positive, or a stale scraped record. This
module turns the cheap signals we already have (email verification, website liveness,
multi-source corroboration, domain age, registry status, phone validity) into ONE
interpretable 0-100 ``realness_score`` plus the factor breakdown, so the UI can show
"why" and the user can filter out the junk.

Pure + deterministic (no network) so it is fully unit-testable; the network-y inputs
(website-liveness, domain age) are gathered elsewhere and passed in as signals.
"""

from __future__ import annotations

import re

# Signatures of a parked / for-sale / holding page — a live HTTP 200 that is NOT a
# real business site. Matched case-insensitively against the fetched HTML/title.
_PARKED_MARKERS = (
    "this domain is for sale", "buy this domain", "domain is for sale", "domain for sale",
    "the domain you have entered", "is parked", "parked domain", "parked free",
    "this domain may be for sale", "purchase this domain", "domain parking",
    "sedoparking", "sedo.com", "hugedomains", "afternic", "dan.com", "bodis.com",
    "godaddy.com/domainsearch", "website coming soon", "coming soon", "under construction",
    "account suspended", "this site can’t be reached", "default web site page",
    "namecheap parking", "future home of something", "if you are the owner of this website",
)

# Hosts a redirect can land on that mean "not a real business site" (parking /
# for-sale / registrar holding pages). Checked against a 3xx Location target.
_PARKING_HOSTS = (
    "sedo.com", "sedoparking", "hugedomains", "afternic", "dan.com", "bodis.com",
    "parkingcrew", "above.com", "parklogic", "/parking", "domainsearch",
)


def is_parked(html: str | None, *, final_url: str | None = None) -> tuple[bool, str]:
    """Best-effort: does this page look parked / for-sale / a holding page rather than
    a real business site? Returns (is_parked, reason)."""
    text = (html or "").lower()
    if not text.strip():
        return True, "empty response"
    # A real site almost always has more than a stub of markup.
    if len(text) < 500 and ("<a" not in text and "<p" not in text and "<div" not in text):
        return True, "near-empty page (stub)"
    for m in _PARKED_MARKERS:
        if m in text:
            return True, f"parked/holding signature: {m!r}"
    fu = (final_url or "").lower()
    if any(p in fu for p in ("sedo.com", "hugedomains", "afternic", "dan.com", "/parking")):
        return True, f"redirects to a parking host ({fu})"
    return False, "looks like a real site"


# Points each signal contributes to the 0-100 score. Sums to 100 at best.
_W_EMAIL = {"valid": 30, "risky": 15, "unknown": 8, "invalid": 0}
_W_AGE = ((365, 15), (90, 10), (30, 5))  # (min_days, points), first match wins


def score_realness(signals: dict) -> dict:
    """Blend the realness signals into {score:0-100, factors:[{name,points,note}]}.

    ``signals`` (all optional; missing => that factor scores 0, never negative):
      email_status     : 'valid'|'risky'|'unknown'|'invalid'|None
      website_live     : True (real page) | False (dead/parked) | None (no website)
      sources_count    : int  (>=2 => independently corroborated)
      domain_age_days  : int | None
      registry_active  : True | False | None (confirmed real registered entity)
      phone_valid      : True | False | None
    """
    factors: list[dict] = []

    def add(name, points, note):
        factors.append({"name": name, "points": points, "note": note})

    es = (signals.get("email_status") or "").lower()
    add("email", _W_EMAIL.get(es, 0), f"verification: {es or 'none'}")

    live = signals.get("website_live")
    add("website_live", 20 if live is True else 0,
        "reachable, not parked" if live is True else ("dead/parked" if live is False else "no website"))

    corro = int(signals.get("sources_count") or 0) >= 2
    add("multi_source", 15 if corro else 0,
        f"seen in {int(signals.get('sources_count') or 0)} source(s)")

    age = signals.get("domain_age_days")
    age_pts = 0
    if isinstance(age, (int, float)):
        for mn, pts in _W_AGE:
            if age >= mn:
                age_pts = pts
                break
    add("domain_age", age_pts, f"{int(age)}d old" if isinstance(age, (int, float)) else "unknown")

    add("registry", 10 if signals.get("registry_active") is True else 0,
        "active registered entity" if signals.get("registry_active") is True else "not confirmed")

    add("phone", 10 if signals.get("phone_valid") is True else 0,
        "valid number" if signals.get("phone_valid") is True
        else ("invalid" if signals.get("phone_valid") is False else "none"))

    score = min(100, max(0, sum(f["points"] for f in factors)))
    return {"score": score, "factors": factors}


def score_band(score: int) -> str:
    """A coarse label for the UI: strong / likely / weak / suspect."""
    if score >= 70:
        return "strong"
    if score >= 45:
        return "likely"
    if score >= 25:
        return "weak"
    return "suspect"


_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")
_SOCIAL = ("facebook.", "instagram.", "twitter.", "x.com", "linkedin.", "linktr.ee",
           "t.me", "wa.me", "youtube.", "tiktok.")


def _is_social(url: str) -> bool:
    u = (url or "").lower()
    return any(s in u for s in _SOCIAL)


def _registrable(host: str) -> str:
    """Approximate eTLD+1 (last two labels), with a leading www. stripped, so
    apex<->www and http<->https redirects compare as the SAME site. Good enough
    to tell 'same site' from 'off to a parking domain' without a PSL dependency."""
    host = (host or "").lower().strip().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _classify_redirect(from_url: str, location: str) -> tuple[bool | None, str]:
    """A 3xx isn't automatically 'a live real site' — parked domains commonly 302
    to a parking host. Inspect the Location WITHOUT following it: same-site hops
    (apex<->www, http<->https, path-only) are reachable (True); a known parking
    host is dead (False); an unrelated off-domain host we can't credit (None)."""
    from urllib.parse import urljoin, urlparse
    loc = (location or "").strip()
    if not loc:
        return True, "reachable (redirect, no location)"
    target = urljoin(from_url, loc)
    low = target.lower()
    if any(p in low for p in _PARKING_HOSTS):
        return False, f"redirects to a parking host ({target})"
    thost = (urlparse(target).hostname or "")
    fhost = (urlparse(from_url).hostname or "")
    if not thost or _registrable(thost) == _registrable(fhost):
        return True, "reachable (redirect, same site)"
    return None, f"redirects off-domain ({thost})"


def _source_count(source) -> int:
    """How many independent sources saw this lead (multi-source == more real). The
    merge step may join sources as 'google_maps+osm' or a comma list."""
    s = str(source or "").strip()
    if not s:
        return 0
    return len([p for p in re.split(r"[+,/&]", s) if p.strip()]) or 1


def _ip_blocked(ip: str) -> bool:
    """SSRF denylist: block anything not globally routable — private/loopback/
    link-local (incl. cloud metadata 169.254.169.254), reserved, multicast,
    unspecified, AND CGNAT shared space (100.64.0.0/10) and other special ranges.
    ``is_global`` is False for every one of those, so it's both stricter and
    future-proof vs. a hand-maintained OR-chain."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return not a.is_global


async def url_is_safe(url: str) -> bool:
    """OWASP SSRF guard for fetching a lead-supplied URL: http(s) only, and the host
    must resolve ENTIRELY to public IPs (validate every A/AAAA). Blocks intranet + cloud
    metadata SSRF. Never raises."""
    import asyncio
    import socket
    from urllib.parse import urlparse
    try:
        p = urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, p.hostname, None)
    except Exception:  # noqa: BLE001
        return False
    ips = {i[4][0] for i in infos}
    return bool(ips) and all(not _ip_blocked(ip) for ip in ips)


async def check_site_live(url: str | None, *, timeout: float = 6.0) -> tuple[bool | None, str]:
    """Best-effort: fetch ``url`` and decide if it's a real live site. Returns
    (live, reason): True=reachable real page, False=dead/parked, None=couldn't tell.
    SSRF-safe: rejects private/reserved hosts and does NOT auto-follow redirects (a
    302 to an internal host would otherwise be an SSRF). Never raises."""
    if not url:
        return None, "no url"
    full = url if url.lower().startswith(("http://", "https://")) else "https://" + url
    if not await url_is_safe(full):
        return None, "blocked (private/unsafe host)"
    try:
        import httpx
        # follow_redirects=False so we never connect to a redirect target we didn't
        # validate; a 3xx from a real server still counts as "reachable".
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as c:
            r = await c.get(full, headers={"User-Agent": _UA})
    except Exception as e:  # noqa: BLE001 — network is best-effort
        return None, f"fetch failed ({type(e).__name__})"
    if 300 <= r.status_code < 400:
        return _classify_redirect(full, r.headers.get("location") or "")
    if r.status_code >= 400:
        return False, f"http {r.status_code}"
    parked, why = is_parked(r.text, final_url=full)
    return (not parked), ("reachable" if not parked else why)


def _email_status_from(lead: dict) -> str | None:
    """Derive the email verification status from the stored enrichment metadata."""
    email = (lead.get("email") or "").strip()
    meta = lead.get("email_metadata") or {}
    if isinstance(meta, str):
        import json
        try:
            meta = json.loads(meta)
        except Exception:  # noqa: BLE001
            meta = {}
    src = str(meta.get("source") or "").lower()
    reasoning = str(meta.get("reasoning") or "").lower()
    if src == "verifier_rejected":
        return "invalid"
    if "risky" in reasoning:
        return "risky"
    return "valid" if email else None


async def compute_lead_realness(lead: dict, *, region: str | None = None) -> dict:
    """Gather realness signals for one lead row and score it. Best-effort: any
    signal that can't be gathered is simply omitted (scores 0, never negative).
    Returns {score, band, factors, email_status, website_live, phone_valid}."""
    from workers import phone_verifier

    # Authoritative email status: actually verify (MX etc.). This ALSO covers
    # scraper-supplied emails (OSM/Overture), which skip Stage 1.5's verify — so an
    # unchecked scraped address no longer gets full "valid" credit. Falls back to the
    # stored-metadata heuristic if the verifier is unavailable.
    email = (lead.get("email") or "").strip()
    email_status = None
    if email:
        try:
            from workers import email_verifier
            v = await email_verifier.verify_email(email)
            email_status = v.status
        except Exception:  # noqa: BLE001
            email_status = _email_status_from(lead)

    website = (lead.get("website") or "").strip()
    live: bool | None = None
    if website and not _is_social(website):
        live, _ = await check_site_live(website)

    phone_valid: bool | None = None
    phone = (lead.get("phone") or "").strip()
    if phone:
        try:
            phone_valid = phone_verifier.verify_phone(phone, default_region=region).get("valid")
        except Exception:  # noqa: BLE001
            phone_valid = None

    res = score_realness({
        "email_status": email_status,
        "website_live": live,
        "phone_valid": phone_valid,
        "sources_count": _source_count(lead.get("source")),
        # domain_age / registry_active are wired later (RDAP + registry lookups).
    })
    res["band"] = score_band(res["score"])
    res["email_status"] = email_status
    res["website_live"] = live
    res["phone_valid"] = phone_valid
    return res
