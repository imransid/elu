"""
AutoPP — business profile & content strategy (ported from autoPP/config.py).

This holds the *content* knobs only — the brand voice, content pillars, hook
formulas, gold examples, and the posting/image secrets read from the
environment. Runtime, user-editable knobs (enabled, post time, post mode,
content mode) live in the shared ``settings`` table and are read by ``engine``
via ``db_settings`` — NOT here. Secrets come from ``.env`` via ``os.getenv``,
exactly like the rest of the backend.
"""

from __future__ import annotations

import os

# --------------------------------------------------------------------------- #
# 1. WHO WE ARE  (drives the tone + substance of every generated post)
# --------------------------------------------------------------------------- #
BUSINESS = {
    "name": "Bolt Fusion Tech",
    "tagline": "Ship dependable products faster.",
    "site": "https://boltfusiontech.com",
    "email": "hello@boltfusiontech.com",
    "offices": "UK · Malaysia · Bangladesh",
    "one_liner": (
        "A custom software & product engineering studio that turns roadmaps into "
        "shipped web and mobile products — senior engineers, predictable timelines, "
        "and clean handoff to your team."
    ),
    "industries": [
        "SaaS", "Fintech", "Healthtech", "E-commerce", "AI Products", "Proptech",
        "Creator Economy", "Manufacturing", "HR & Payroll", "Hospitality",
        "Marketplaces", "Sports Tech",
    ],
    "cta": "Tell us what you need to ship — book a 30-min intro call at boltfusiontech.com.",
}

# --------------------------------------------------------------------------- #
# 2. WHO WE WANT TO ATTRACT  (shapes the angle of every post)
# --------------------------------------------------------------------------- #
AUDIENCE = (
    "Founders, product leaders, and engineering teams (SaaS, fintech, healthtech, "
    "e-commerce, proptech, AI, manufacturing) who need delivery they can defend — "
    "predictable timelines, senior-engineer quality, and a clean handoff to their team."
)

# --------------------------------------------------------------------------- #
# 3. CONTENT STRATEGY  (1x/day — rotates so the feed never looks repetitive)
# --------------------------------------------------------------------------- #
# What to search the internet for (drives the trending-topic engine).
RESEARCH_QUERIES = [
    # Core engineering / architecture
    "system design", "software architecture", "distributed systems",
    "scalability", "microservices", "API design", "devops", "database",
    # AI / data
    "LLM", "RAG", "AI agents", "machine learning", "vector database",
    # Languages / automation
    "Python", "automation",
    # Hardware / robotics / IoT
    "robotics", "drones", "IoT", "embedded systems", "Raspberry Pi",
    # Fintech / markets / commerce
    "fintech", "trading systems", "payments", "blockchain",
    "e-commerce platform",
    # Apps / product
    "mobile app development", "startup engineering",
]

CONTENT_PILLARS = [
    "A practical engineering tip a non-technical founder can act on today",
    "A common mistake startups make building their first product (and the fix)",
    "Why 'predictable delivery' beats 'move fast and break things' for funded teams",
    "MVP scoping in 8–16 weeks: what to build first vs. what to cut",
    "Why senior-engineers-only (no junior hand-offs) changes outcomes",
    "Clean handoff & documentation: avoiding a weeks-long codebase archaeology project",
    "What good product discovery looks like before a single line of code",
    "A real-world build story (e.g. RAG search, IIoT smart-factory dashboard, fintech "
    "trading app) and the engineering judgment behind it",
    "How RAG / semantic search beats keyword search for domain-specific data",
    "Integrations done right: payments, CRMs, and compliance-sensitive flows",
    "Reliability that makes releases boring: monitoring, CI/CD, and runbooks",
    "A myth about offshore/outsourced engineering — debunked",
    "The real cost of cheap developers: rework, missed deadlines, and rebuilds",
    "How to tell if your software project is heading for a blown deadline (early signs)",
    "Build vs. buy vs. partner: how funded founders should actually decide",
    "Technical debt: when it's smart to take on, and when it sinks you",
    "What investors actually look for in your product's engineering before a raise",
    "Why your AI feature isn't shipping — and the boring infrastructure that fixes it",
    "Scaling from MVP to 100k users: what breaks first and how to prepare",
    "The one question to ask a dev agency before you sign (most founders skip it)",
    "Behind the scenes: how our team actually runs a delivery sprint",
    "An industry trend we're watching and what it means for product teams",
    "A debugging/architecture war story and the lesson it taught us",
]

# Recurring SERIES give people a reason to follow.
CONTENT_SERIES = [
    ("Build Notes", "a short, practical engineering lesson from real product work"),
    ("Founder's Playbook", "straight advice for non-technical founders shipping software"),
    ("Hard Truths", "a contrarian, honest take on how software really gets built"),
    ("Shipped", "a short story from a real Bolt Fusion build and what it taught us"),
]

# Proven copywriting frameworks (rotated so the feed stays fresh).
POST_FORMATS = [
    ("PAS", "Use Problem-Agitate-Solution: name a real pain the reader feels, "
            "agitate the cost of leaving it unsolved, then show the path out."),
    ("Contrarian", "Open by challenging a belief most founders hold ('Everyone "
            "says X. They're wrong.'), then justify your contrarian take with reasoning."),
    ("Listicle", "Give an odd-numbered list (3 or 5) of concrete, specific tips or "
            "mistakes. Each item on its own line, scannable, genuinely useful (save-worthy)."),
    ("Story", "Tell a short real-style build story (a team had a problem → what we "
            "did → the result/lesson). Specific, human, no fluff."),
    ("BAB", "Use Before-After-Bridge: paint the painful 'before', the better "
            "'after', then the bridge (how to get there)."),
    ("How-to", "Give a quick actionable how-to: a few numbered steps the reader can "
            "apply today. Practical, no theory."),
    ("Myth-bust", "State a common myth, then dismantle it with a clear, credible counter-point."),
]

# Proven hook formulas. The engine rotates these for the first line.
HOOK_STYLES = [
    "Contrarian: challenge a belief most founders hold (e.g. 'Hiring more "
    "developers won't make you ship faster.').",
    "Shocking stat/observation: a pointed claim that implies a widespread problem "
    "(use only TRUE, defensible claims — no invented statistics).",
    "Outcome-led: lead with a concrete result and timeframe drawn from real facts "
    "(e.g. 'We shipped a production MVP in 11 weeks — here's how.').",
    "Pain-point confession: name the exact frustration the reader feels right now.",
    "Numbered system: 'The 3 things that decide whether your MVP ships on time.'",
    "Unexpected comparison: make an abstract idea concrete with a vivid analogy.",
]

# Real proof — drawn from the 2026 profile. Do NOT invent metrics.
PROOF_BANK = [
    "FanLock: an automated DMCA takedown SaaS that monitors Telegram, Google and "
    "social channels with a one-click approval dashboard.",
    "i-Niddle: an Industry-4.0 smart-factory platform with real-time machine "
    "monitoring, OEE tracking and downtime visibility.",
    "Balanzify: an AI finance & HR platform automating payroll, accounting, tax and "
    "bank reconciliation for small businesses.",
    "Bazzile: a Switzerland/France real-estate marketplace with swipe-based "
    "discovery, algorithmic matching and a realtor CRM back-office.",
    "InstaTrade: a forex/CFD mobile trading app with real-time quotes, MT4/MT5 "
    "access and nine timeframes.",
    "Mukti Mart: a bilingual (Bangla/English) e-commerce marketplace with "
    "prescription upload, order tracking and an affiliate program.",
    "East West University: a CMS/DMS handling versioned document workflows and "
    "role-based access for a major university.",
    "Generic facts: senior engineers only, MVPs in 8–16 weeks, 19 products shipped, "
    "clean documentation and handoff, working software every cycle.",
]

# GOLD EXAMPLES — the few-shot "training" set. Show the model 2 each run.
GOLD_EXAMPLES = [
    "Hiring more developers won't make you ship faster.\n\n"
    "I know that's not what you want to hear when a deadline is slipping.\n\n"
    "But throwing bodies at a late project usually makes it later — more "
    "coordination, more onboarding, more ways for the codebase to drift.\n\n"
    "What actually moves the date:\n"
    "• Cut scope, not corners — decide what v1 truly needs.\n"
    "• Put your most senior engineer on the riskiest unknown first.\n"
    "• Integrate early (auth, data, deploys) so surprises show up cheap.\n\n"
    "We ship MVPs in 8–16 weeks not by staffing up, but by staffing right.\n\n"
    "Speed is a focus problem before it's a headcount problem.\n\n"
    "When did adding people actually slow your project down?\n\n"
    "#ProductEngineering #StartupTech #SoftwareDevelopment",

    "Most MVPs fail before a single line of code is written.\n\n"
    "Not because the idea is bad — because 'the plan' was a wish, not a scope.\n\n"
    "The 4 questions we ask founders before we build anything:\n\n"
    "1. What's the ONE job this product must do on day one?\n"
    "2. What can you fake or do manually for the first 100 users?\n"
    "3. What breaks if this works? (auth, payments, data)\n"
    "4. What does 'done' look like — and who signs off?\n\n"
    "If you can't answer these in plain language, you're not ready to build. "
    "You're ready to discover.\n\n"
    "That clarity is the difference between shipping in 12 weeks and rebuilding "
    "in 12 months.\n\n"
    "Which of the four is hardest for your team to answer right now?\n\n"
    "#MVP #Founders #ProductEngineering",

    "A factory was losing hours a day — and nobody knew why.\n\n"
    "Machines stopped. People noticed late. The 'tracking' was a whiteboard guess.\n\n"
    "When we built i-Niddle, a smart-factory platform, the goal wasn't pretty "
    "dashboards. It was one question answered in real time: what's down, and for "
    "how long?\n\n"
    "What made it work:\n"
    "• Get the truth flowing first — sensor data before charts.\n"
    "• Surface downtime the moment it happens, not in a monthly report.\n"
    "• Show the shop floor, not just the boardroom.\n\n"
    "The lesson we carry into every IIoT build: visibility beats prediction. You "
    "can't fix what you can't see.\n\n"
    "If you run operations — how do you find out something stopped today?\n\n"
    "#IIoT #SmartFactory #SoftwareDevelopment",

    "Keyword search is quietly costing you customers.\n\n"
    "If your product searches domain-specific data and still matches keywords, "
    "users get 'no results' for things you actually have.\n\n"
    "The fix isn't more keywords. It's understanding meaning.\n\n"
    "What we reach for now:\n"
    "• Semantic search — match intent, not exact words.\n"
    "• RAG — pull the right context before answering.\n"
    "• Entity recognition — teach the system your domain's nouns.\n\n"
    "It's the difference between a user thinking 'this is broken' and 'this just "
    "gets me.'\n\n"
    "You don't need a bigger search box. You need a smarter one.\n\n"
    "Where does your product's search frustrate users most?\n\n"
    "#AIproducts #RAG #SoftwareDevelopment",
]

POST_RULES = (
    "Write for busy founders, CTOs, and product leaders.\n"
    "HOOK: line 1 must be a scroll-stopping hook UNDER 12 words — make it "
    "contrarian, a specific number/result, a pain-point confession, or an "
    "unexpected comparison. Put a blank line after it.\n"
    "STRUCTURE (3-2-1): 1 hook, 2 concrete applicable insights, 1 soft call-to-action.\n"
    "FORMAT: short lines, a line break every 1-2 sentences, lots of white space "
    "(mobile-first). You may use a few '•' or '→' bullets for scannability.\n"
    "LENGTH: 900-1600 characters — substantial enough to be genuinely useful.\n"
    "VALUE: teach something genuinely useful and save-worthy. Give the insight away "
    "for free. Mention Bolt Fusion Tech at most ONCE, lightly — this is 90% help, "
    "10% pitch. People follow useful voices, not adverts.\n"
    "VOICE: write like a sharp, experienced human engineer talking to a peer — "
    "warm, direct, a little opinionated. NOT corporate, no buzzwords, no 'we are "
    "thrilled to', no 'in today's fast-paced world'.\n"
    "SPECIFIC: be concrete, not generic. Use real details, named scenarios, and "
    "first-person 'we' experience. NEVER invent statistics, client names, or fake "
    "results — only use the real proof/facts provided.\n"
    "POSITION: take a clear point of view a reader could disagree with — no fence-sitting.\n"
    "ENGAGE: the second-to-last line should ask ONE genuine, open question (that "
    "invites a 15+ word reply) to spark comments.\n"
    "END: last line = exactly 3 specific, relevant hashtags (no more).\n"
    "NO markdown headings, NO surrounding quotation marks, NO emojis. "
    "Return ONLY the post text."
)

# Brand palette (from the 2026 profile) — used for the branded image card.
BRAND = {
    "navy":  (13, 27, 42),
    "gold":  (192, 138, 45),
    "white": (245, 247, 250),
    "muted": (148, 163, 184),
}

# --------------------------------------------------------------------------- #
# 4. RUNTIME KNOBS & SECRETS  (from environment — never hard-coded)
# --------------------------------------------------------------------------- #
# How many candidate posts to generate, then judge & keep the strongest.
POST_CANDIDATES = int(os.getenv("POST_CANDIDATES", "2"))
# Set REFINE=0 to skip the second critique/rewrite pass (faster, fewer LLM calls).
REFINE = os.getenv("REFINE", "1") == "1"

# Default posting mode when the DB setting is absent. The DB
# (settings.autopp_post_mode) is the source of truth at runtime.
POST_MODE_DEFAULT = os.getenv("POST_MODE", "draft")
# Default content mode (settings.autopp_content_mode wins at runtime).
CONTENT_MODE_DEFAULT = os.getenv("CONTENT_MODE", "trending")
# Default generation source: 'auto' generates fresh posts via research/LLM,
# 'manual' serves pre-written posts from the autopp_library (settings wins).
GEN_MODE_DEFAULT = os.getenv("GEN_MODE", "auto")

# Visuals: "card" (branded hook-card), "pexels" (stock photo), or "none".
IMAGE_SOURCE = os.getenv("IMAGE_SOURCE", "card")
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY")

# Make.com webhook (free, no app review).
MAKE_WEBHOOK_URL = os.getenv("MAKE_WEBHOOK_URL")

# Official APIs — LinkedIn + Meta.
LI_TOKEN = os.getenv("LINKEDIN_ACCESS_TOKEN")
LI_ORG_ID = os.getenv("LINKEDIN_ORG_ID")
LI_VERSION = os.getenv("LINKEDIN_VERSION", "202605")
FB_PAGE_ID = os.getenv("FB_PAGE_ID")
FB_PAGE_TOKEN = os.getenv("FB_PAGE_TOKEN")
FB_VERSION = os.getenv("GRAPH_VERSION", "v25.0")

# Third-party (Ayrshare) — fastest fully-automatic path.
AYRSHARE_API_KEY = os.getenv("AYRSHARE_API_KEY")

# Where drafts/images are written. Resolved relative to the backend's cwd.
OUTPUT_DIR = os.getenv("AUTOPP_OUTPUT_DIR", os.path.join("output", "autopp"))

# LLM task name registered in ai_task_config — routes through llm_client.
WRITER_TASK = "autopp_writer"
