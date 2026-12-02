"""
EluInstnt — Company identity & outreach config
===============================================
Single source of truth for the branding/identity values we surface in
outbound emails. Everything the email writer needs about "who we are"
lives here so the whole app can be rebranded by editing .env (plus the
shipped-projects list below) — no worker, prompt, or template has
hardcoded names or URLs.

Values come from environment variables, loaded once at import time via
`python-dotenv`. Every module that needs them just does:

    from config import COMPANY_NAME, COMPANY_WEBSITE, ...

Fallback defaults are provided for dev convenience (so unit tests and a
fresh checkout with no .env still produce coherent drafts) but in
production the .env values always win.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

# Load .env from the project root. Safe to call repeatedly — dotenv
# short-circuits if it's already been loaded.
load_dotenv()


# --------------------------------------------------------------------------- #
# Company identity — sourced from .env
# --------------------------------------------------------------------------- #
COMPANY_NAME: str = os.getenv("COMPANY_NAME", "Bolt Fusion Tech")
COMPANY_WEBSITE: str = os.getenv(
    "COMPANY_WEBSITE", "https://boltfusiontech.com"
)
COMPANY_TAGLINE: str = os.getenv("COMPANY_TAGLINE", "Figma → production code")
COMPANY_CONTACT_EMAIL: str = os.getenv(
    "COMPANY_CONTACT_EMAIL", "hello@boltfusiontech.com"
)
COMPANY_SENDER_NAME: str = os.getenv("COMPANY_SENDER_NAME", "Alex")

# Default referral commission (%). Can still be overridden at runtime via
# the settings table (key=referral_commission_rate) — the writer prefers
# the DB value if present.
try:
    DEFAULT_REFERRAL_COMMISSION_RATE: int = int(
        os.getenv("COMPANY_COMMISSION_RATE", "15")
    )
except ValueError:
    DEFAULT_REFERRAL_COMMISSION_RATE = 15


# --------------------------------------------------------------------------- #
# Portfolio — edit here when the shipped-projects list changes
# --------------------------------------------------------------------------- #
# Each entry describes one case study we can drop into an email as social
# proof. `tags` are used to match a project to the agency we're writing
# (e.g. a fashion-focused design agency gets the luxury e-com case study).
SHIPPED_PROJECTS: list[dict] = [
    {
        "name": "a hospitality operations suite",
        "stack": "React Native",
        "summary": "multi-property mobile ops tooling for a hospitality group",
        "tags": ["mobile", "hospitality", "saas", "operations"],
    },
    {
        "name": "OPAL",
        "stack": "Next.js",
        "summary": "a luxury fashion e-commerce storefront",
        "tags": ["ecommerce", "luxury", "fashion", "brand", "web"],
    },
    {
        "name": "Immidox",
        "stack": "Next.js",
        "summary": "an immigration services platform",
        "tags": ["saas", "services", "web", "legal"],
    },
    {
        "name": "an expert marketplace with booking",
        "stack": "React Native",
        "summary": "a two-sided marketplace with real-time booking",
        "tags": ["mobile", "marketplace", "booking", "saas"],
    },
    {
        "name": "GodConnect",
        "stack": "React Native",
        "summary": "a faith community mobile app",
        "tags": ["mobile", "community", "consumer", "social"],
    },
    {
        "name": "REBELLION",
        "stack": "Next.js",
        "summary": "a brand site for a creative agency",
        "tags": ["brand", "agency", "web", "creative", "portfolio"],
    },
]

INDUSTRIES: tuple[str, ...] = (
    "SaaS", "fintech", "healthtech", "e-commerce", "AI products",
)
TECH_STACK: tuple[str, ...] = (
    "TypeScript", "React", "Next.js", "Node.js", "React Native", "AWS",
)

# Live per-lead web research (Claude Code WebSearch/WebFetch) is the freshest,
# most specific "why now" hook but costs ~4 min/lead, so it can't run on a whole
# batch. Instead we spend it on the HOTTEST leads: those whose 0-100 intent-signal
# score clears this bar (a real hiring/funding trigger scores ~35-45), capped per
# run so the batch stays bounded. Tunable via env.
HOT_LEAD_SIGNAL_THRESHOLD: int = int(os.getenv("HOT_LEAD_SIGNAL_THRESHOLD", "40"))
MAX_DEEP_RESEARCH_PER_RUN: int = int(os.getenv("MAX_DEEP_RESEARCH_PER_RUN", "10"))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def email_signature() -> str:
    """Return the plain-text signature block used at the end of drafts.

    No leading em dash before the name: a "— Alex" sign-off is one of the
    clearest AI tells, and a human typing in Gmail just types their name.
    The company/tagline separator is only added when a tagline is set, so
    an empty tagline doesn't leave a dangling " ·".
    """
    company_line = (
        f"{COMPANY_NAME} · {COMPANY_TAGLINE}"
        if COMPANY_TAGLINE.strip()
        else COMPANY_NAME
    )
    return (
        f"{COMPANY_SENDER_NAME}\n"
        f"{company_line}\n"
        f"{COMPANY_WEBSITE}\n"
        f"{COMPANY_CONTACT_EMAIL}"
    )


def pick_relevant_project(*hints: str) -> dict:
    """Pick the shipped project whose tags best match the provided hints.

    `hints` is an arbitrary collection of free-text strings (agency name,
    analysis opportunity titles, a blurb from their homepage, etc.). We
    score each project by how many of its tags appear anywhere in the
    joined hints, and return the highest-scoring one. Ties and
    zero-score matches fall back to a sensible default (the brand-site
    case study, which is the most broadly applicable to design agencies).
    """
    haystack = " ".join(h or "" for h in hints).lower()
    best: dict | None = None
    best_score = -1
    for project in SHIPPED_PROJECTS:
        score = sum(1 for tag in project.get("tags", []) if tag in haystack)
        if score > best_score:
            best_score = score
            best = project
    if best is None or best_score <= 0:
        # Design-agency default: the brand-site case study is always
        # thematically on-point for them.
        return next(
            (p for p in SHIPPED_PROJECTS if "brand" in p.get("tags", [])),
            SHIPPED_PROJECTS[0],
        )
    return best

# =============================================================================
# PATCH FOR: backend/config.py
# =============================================================================
# Append everything below to the END of the existing config.py.
# These values are read at import time from .env and surface across the app.
# =============================================================================


# --------------------------------------------------------------------------- #
# Claude (Anthropic) — only used when a task is set to provider='claude'
# in ai_task_config. Absent / empty = Claude is unavailable; llm_client
# auto-falls back to Ollama. No paid call is ever made at startup.
# --------------------------------------------------------------------------- #
ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL: str = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6").strip()

try:
    CLAUDE_TIMEOUT_SEC: float = float(os.getenv("CLAUDE_TIMEOUT_SEC", "60"))
except ValueError:
    CLAUDE_TIMEOUT_SEC = 60.0

# Default monthly cap. Users can change this from Settings → AI Configuration;
# the .env value only seeds the initial DB setting. cost_tracker.py is the
# runtime source of truth (reads ``monthly_budget_usd`` from the settings table).
try:
    MONTHLY_BUDGET_USD: float = float(os.getenv("MONTHLY_BUDGET_USD", "25.0"))
except ValueError:
    MONTHLY_BUDGET_USD = 25.0


# --------------------------------------------------------------------------- #
# AutoPP — LinkedIn "one central app" credentials (Option B)
# --------------------------------------------------------------------------- #
# Register ONE LinkedIn app once (developer.linkedin.com), add "Sign In with
# LinkedIn using OpenID Connect" + "Share on LinkedIn" (both self-serve, no
# review for personal-profile posting), register the redirect URL shown in the
# AutoPP Connect panel, then put its Client ID + Primary Client Secret here.
# When both are set, AutoPP's LinkedIn connect becomes a one-click login popup
# with no per-user credential entry (workers/autopp/oauth.py reads these).
# A user login can NEVER produce these — they identify the registered app.
LINKEDIN_CLIENT_ID: str = os.getenv("LINKEDIN_CLIENT_ID", "").strip()
LINKEDIN_CLIENT_SECRET: str = os.getenv("LINKEDIN_CLIENT_SECRET", "").strip()


def claude_is_configured() -> bool:
    """Cheap check used by /health and the splash screen.

    Returns True iff the API key looks plausibly set. Doesn't make any
    network call, doesn't validate the key — that happens on first use.
    """
    return bool(ANTHROPIC_API_KEY) and ANTHROPIC_API_KEY.startswith("sk-")
