"""
AutoPP — content generation (ported from autoPP/content.py).

Produces one helpful, well-formatted, client-attracting post per run using
rotating copywriting frameworks (PAS/Contrarian/Listicle/Story/BAB/How-to/Myth),
a strong hook, mobile-first formatting, and a soft CTA + question + 3 hashtags.

The bespoke ``_gen_ollama/_gen_claude/_gen_gemini`` callers from the standalone
project are GONE — text generation now flows through the shared
``workers.llm_client`` under the ``autopp_writer`` task, so cost is tracked, the
monthly budget is honoured, and provider routing (Claude/Ollama) is shared with
the rest of the app.
"""

from __future__ import annotations

import logging
import re

from workers import llm_client
from workers.autopp import profile, research

log = logging.getLogger("eluinstnt.autopp.content")


# --------------------------------------------------------------------------- #
# Rotation helpers
# --------------------------------------------------------------------------- #
def _pick_pillar(day_index: int) -> str:
    pillars = profile.CONTENT_PILLARS
    return pillars[day_index % len(pillars)]


def _pick_format(day_index: int):
    fmts = profile.POST_FORMATS
    return fmts[day_index % len(fmts)]


def _pick_hook(day_index: int, variant: int = 0) -> str:
    h = profile.HOOK_STYLES
    return h[(day_index + variant) % len(h)]


def _pick_proof(day_index: int, variant: int = 0) -> str:
    p = profile.PROOF_BANK
    return p[(day_index * 2 + variant) % len(p)]


def _pick_series(day_index: int):
    s = profile.CONTENT_SERIES
    return s[day_index % len(s)]


def _examples_block(day_index: int, variant: int) -> str:
    """Show the model 2 gold-standard posts to mimic (few-shot 'training')."""
    ex = profile.GOLD_EXAMPLES
    if not ex:
        return ""
    i = (day_index + variant) % len(ex)
    j = (i + 1) % len(ex)
    return (
        "Here are two examples of the EXACT quality, voice, and structure we want. "
        "Study their hooks, white space, human tone, and questions — then write a "
        "NEW post (do not copy them):\n\n"
        f"--- EXAMPLE 1 ---\n{ex[i]}\n\n--- EXAMPLE 2 ---\n{ex[j]}\n\n--- END EXAMPLES ---\n\n"
    )


def _build_prompt(pillar: str, fmt, hook: str, proof: str, series,
                  day_index: int = 0, variant: int = 0) -> str:
    b = profile.BUSINESS
    name, framework = fmt
    s_name, s_desc = series
    return (
        f"You are the social-media voice of {b['name']}, a software & product "
        f"engineering studio.\n"
        f"What we do: {b['one_liner']}\n"
        f"Industries: {', '.join(b['industries'][:8])}.\n"
        f"Who must want to hire us after reading: {profile.AUDIENCE}\n\n"
        f"{_examples_block(day_index, variant)}"
        f"SERIES: this post belongs to our recurring '{s_name}' series — {s_desc}. "
        f"Match that identity and tone.\n"
        f"TOPIC: {pillar}\n"
        f"FRAMEWORK ({name}): {framework}\n"
        f"HOOK STYLE for line 1: {hook}\n"
        f"REAL PROOF you may reference for credibility (do not exaggerate it): {proof}\n\n"
        f"{profile.POST_RULES}\n\n"
        f"Soft CTA to weave in near the end: {b['cta']}"
    )


# --------------------------------------------------------------------------- #
# LLM call — routed through the shared client (cost-tracked, budget-aware)
# --------------------------------------------------------------------------- #
async def _engine(prompt: str, *, temperature: float = 0.8, max_tokens: int = 1024) -> str:
    text = await llm_client.generate(
        task_name=profile.WRITER_TASK,
        prompt=prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=240.0,
    )
    return (text or "").strip()


# --------------------------------------------------------------------------- #
# Cleanup
# --------------------------------------------------------------------------- #
def _clean(text: str) -> str:
    """Remove wrapping quotes / stray markdown the model sometimes adds."""
    t = text.strip()
    if len(t) >= 2 and t[0] in "\"'“”" and t[-1] in "\"'“”":
        t = t[1:-1].strip()
    first_nl = t.split("\n", 1)
    head = first_nl[0].strip().lower()
    if (head.endswith(":") and len(head) <= 45 and
            any(w in head for w in ("post", "version", "here", "improved", "rewrite", "output"))):
        t = first_nl[1].strip() if len(first_nl) > 1 else ""
    for junk in ("Post:", "POST:", "**", "Here is", "Here's"):
        if t.startswith(junk):
            t = t[len(junk):].lstrip(" :*\n")
    labels = ("before", "after", "bridge", "problem", "agitate", "solution",
              "attention", "interest", "desire", "action", "hook", "cta")
    out = []
    for line in t.splitlines():
        s = line.strip()
        low = s.lower().rstrip(":")
        if low in labels:               # a label sitting alone on its own line
            continue
        for lab in labels:              # an inline "Label: real text" prefix
            if low.startswith(lab + ":") or s.lower().startswith(lab + ": "):
                s = s[len(lab) + 1:].lstrip(" :")
                break
        out.append(s)
    t = "\n".join(out)
    # drop sentences with invented money figures ($ amounts are hallucinations).
    kept = []
    for line in t.splitlines():
        parts = re.split(r'(?<=[.!?])\s+', line)
        parts = [p for p in parts if not re.search(r'\$\s?\d', p)]
        kept.append(" ".join(parts))
    t = "\n".join(kept)
    while "\n\n\n" in t:
        t = t.replace("\n\n\n", "\n\n")
    return t.strip()


async def _refine(text: str) -> str:
    """Second pass: tighten the hook + formatting without changing the message."""
    prompt = (
        "Improve this LinkedIn/Facebook post for a software agency. Keep the same "
        "message and language. Make the FIRST line a sharper hook under 12 words. "
        "CRITICAL: delete any invented statistic, percentage, or fake metric (e.g. "
        "'up to 90%', '3x faster') unless it is an obviously real fact like "
        "'8-16 weeks' or '19 products' — replace vague invented numbers with an "
        "honest qualitative claim. Ensure short lines with blank lines between ideas, "
        "one genuine question near the end, and exactly 3 relevant hashtags on the "
        "last line. Remove surrounding quotes, emojis, and markdown. Return ONLY the "
        "improved post:\n\n" + text
    )
    try:
        refined = _clean(await _engine(prompt, temperature=0.6))
        return refined or text
    except Exception:  # noqa: BLE001
        return text


async def _judge(candidates: list[str], audience: str) -> str:
    """Pick the strongest candidate by a 2026-engagement rubric."""
    if len(candidates) == 1:
        return candidates[0]
    listed = "\n\n".join(f"=== POST {i+1} ===\n{c}" for i, c in enumerate(candidates))
    prompt = (
        f"You are a B2B LinkedIn growth expert. Audience: {audience}.\n"
        f"Pick the SINGLE best post to attract software-agency clients. Judge on: "
        f"hook strength (first line), specificity & credibility, usefulness "
        f"(save-worthy), clear point of view, mobile formatting, and a question that "
        f"earns comments. Reply with ONLY the number of the best post.\n\n{listed}"
    )
    try:
        ans = await _engine(prompt, temperature=0.0, max_tokens=8)
        for ch in ans:
            if ch.isdigit():
                idx = int(ch) - 1
                if 0 <= idx < len(candidates):
                    return candidates[idx]
    except Exception:  # noqa: BLE001
        pass
    # fallback: longest within the ideal range (proxy for substance)
    return max(candidates, key=lambda c: len(c) if len(c) <= 1700 else 0)


async def _resolve_topic(day_index: int, content_mode: str) -> tuple[str, str]:
    """Return (topic_for_prompt, topic_label). Uses live research when enabled."""
    if content_mode == "trending":
        t = await research.pick_topic(day_index)
        if t:
            log.info("[autopp] trending topic (%s pts, q=%r): %s",
                     t["points"], t["query"], t["title"])
            topic = (
                f"\"{t['title']}\"\n"
                f"CRITICAL: the ENTIRE post must be about THIS specific subject. "
                f"The first-line hook must clearly reference this topic. Give Bolt "
                f"Fusion Tech's original expert opinion on it — a real lesson, hot "
                f"take, or practical angle for founders/CTOs building software. Do "
                f"NOT drift into generic MVP/timeline talk, and do NOT summarize an "
                f"article. Stay on this exact topic and add genuine insight."
            )
            return topic, t["title"]
    pillar = _pick_pillar(day_index)
    return pillar, pillar


async def generate_post(day_index: int = 0, content_mode: str = "trending") -> tuple[str, str]:
    """Best-of-N: generate several candidates, judge, keep the strongest, refine."""
    pillar, label = await _resolve_topic(day_index, content_mode)
    series = _pick_series(day_index)                 # recurring identity (same all day)
    n = max(1, profile.POST_CANDIDATES)
    candidates: list[str] = []
    for v in range(n):
        fmt = _pick_format(day_index + v)            # vary framework per candidate
        hook = _pick_hook(day_index, v)              # vary hook style per candidate
        proof = _pick_proof(day_index, v)            # vary proof per candidate
        try:
            c = _clean(await _engine(_build_prompt(pillar, fmt, hook, proof, series,
                                                   day_index, v)))
            if c:
                candidates.append(c)
        except Exception as e:  # noqa: BLE001
            log.warning("[autopp] candidate %d failed: %s", v + 1, e)
    if not candidates:
        raise RuntimeError("No post candidates generated (LLM unavailable?).")
    best = await _judge(candidates, profile.AUDIENCE)
    if profile.REFINE:
        best = await _refine(best)
    best = _ensure_hashtags(best, label)
    return best, label


# default hashtag pool — used only if the model forgot them
_HASHTAG_POOL = ["#ProductEngineering", "#MVP", "#SoftwareDevelopment",
                 "#StartupTech", "#CTO", "#SaaS", "#Fintech", "#AIproducts"]


def _ensure_hashtags(text: str, pillar: str) -> str:
    """Guarantee the post ends with ~3 hashtags (the model occasionally drops them)."""
    if "#" in text:
        return text
    p = pillar.lower()
    if "rag" in p or "search" in p or "ai" in p:
        tags = ["#AIproducts", "#RAG", "#SoftwareDevelopment"]
    elif "mvp" in p or "scop" in p:
        tags = ["#MVP", "#StartupTech", "#ProductEngineering"]
    elif "fintech" in p or "trading" in p:
        tags = ["#Fintech", "#ProductEngineering", "#SoftwareDevelopment"]
    elif "integration" in p or "api" in p:
        tags = ["#APIs", "#SoftwareDevelopment", "#ProductEngineering"]
    else:
        tags = _HASHTAG_POOL[:3]
    return text.rstrip() + "\n\n" + " ".join(tags)
