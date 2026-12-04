"""
EluInstnt — FreeZoner "Convinea" engine (Claude Code CLI)
==========================================================
An alternative to the Anthropic-API path in :mod:`workers.freezoner`. Instead of
the metered ``ANTHROPIC_API_KEY``, this drives the locally-installed ``claude``
CLI (Claude Code), which authenticates with the user's Claude **subscription**
(macOS Keychain / OAuth) — no API key required.

Why a subprocess instead of the API SDK?
    The ``claude`` binary is already installed and logged in on the machine, so a
    headless ``claude -p`` call reuses that session for free. It also avoids
    adding the ``claude-agent-sdk`` dependency (which just wraps the same CLI).

How vision works here:
    The API path sends a base64 image inline. The CLI can't — it reads images via
    the built-in **Read tool**. So we write the uploaded screenshot to a temp file
    and tell Claude to read it; ``--tools Read`` + ``--permission-mode
    bypassPermissions`` lets it do exactly that and nothing else.

Determinism:
    ``--safe-mode`` strips CLAUDE.md, skills, plugins, hooks and auto-memory (but
    keeps Keychain auth + built-in tools), so the project's own agent config never
    leaks into a job analysis or a client proposal.

Both public functions return the SAME dict shapes as their freezoner.py twins, so
the router (main.py) is engine-agnostic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile

from workers import freezoner as fz

log = logging.getLogger("eluinstnt.freezoner_cc")

CLAUDE_BIN = "claude"
MODEL = "opus"  # the user wants Opus quality; subscription covers it

# Generous ceilings — an Opus turn that reads an image (and may run a few web
# searches) can take a while.
ANALYZE_TIMEOUT = 360.0
PROPOSAL_TIMEOUT = 180.0

_EXT_BY_MEDIA = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

# Auth env vars that would override the Keychain subscription. The app's `.env`
# sets ANTHROPIC_API_KEY (for the API engine + cost tracking), and the backend
# loads it into os.environ — which the `claude` subprocess would otherwise
# inherit and use, billing the API account instead of the subscription (and
# failing with "Credit balance is too low" when that API account is empty).
# Stripping these forces `claude` down to its subscription/Keychain login, which
# is the entire reason for the claude_code engine.
_AUTH_ENV_TO_STRIP = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)


def _subscription_env() -> dict:
    """A copy of the environment with API-key auth removed, so `claude` uses the
    user's subscription (Keychain / OAuth) rather than the .env API key."""
    env = {k: v for k, v in os.environ.items() if k not in _AUTH_ENV_TO_STRIP}
    env.pop("ELECTRON_RUN_AS_NODE", None)
    return env


def is_available() -> bool:
    """True if the ``claude`` CLI can be found — same detection as the Claude
    Code provider (Settings path → PATH → standard install locations), so a
    CLI that isn't on a GUI app's PATH is still found."""
    from workers import claude_code_client as ccc
    hit = ccc._resolve_cache.get("bin")
    if hit is not None:
        return hit[1] is not None
    if shutil.which(CLAUDE_BIN):
        return True
    return any(p.is_file() for p in ccc._standard_locations())


def _model_label(env: dict) -> str:
    """'claude-code/<model>' label for the audit column.

    A run can touch more than one model — the main turn (Opus) plus a tiny
    internal helper (Haiku for structured-output coercion). Pick the model that
    produced the most output tokens, i.e. the one that did the real work.
    """
    usage = env.get("modelUsage") or {}
    if not usage:
        return f"claude-code/{MODEL}"
    primary = max(usage.items(), key=lambda kv: (kv[1] or {}).get("outputTokens", 0))[0]
    return f"claude-code/{primary}"


# Errors worth retrying: a transient network / server hiccup, not a real failure.
_TRANSIENT_MARKERS = (
    "socket connection was closed", "socket hang up", "econnreset", "econnrefused",
    "etimedout", "fetch failed", "network error", "connection error", "connection reset",
    "overloaded", "rate limit", "rate_limit", "429", "502", "503", "529",
    "internal server error", "service unavailable", "stream error", "premature close",
)


def _is_transient(text: str) -> bool:
    t = (text or "").lower()
    return any(m in t for m in _TRANSIENT_MARKERS)


async def _run(
    *,
    prompt: str,
    system: str,
    tools: str,
    timeout: float,
    json_schema: dict | None = None,
    add_dir: str | None = None,
    cwd: str | None = None,
    bypass: bool = False,
) -> dict:
    """Run one headless ``claude -p`` call and return the parsed JSON envelope.

    Raises RuntimeError with an actionable message on any failure so the caller
    can surface it directly in the UI.
    """
    from workers import claude_code_client as ccc
    bin_path, how = await ccc.resolve_binary()
    if not bin_path:
        raise RuntimeError(
            "Convinea isn't available: the `claude` CLI wasn't found "
            f"({how}). Install it, set its path in Settings → Claude Code, "
            "or switch the engine to 'API key'."
        )
    auth = await ccc.auth_status(bin_path)
    if auth.get("logged_in") is False:
        raise RuntimeError(
            "Convinea isn't signed in. Run `claude` once in a terminal and sign in "
            "with your Claude account, or switch the engine to 'API key'."
        )
    # System prompt via a temp file: no quoting / length limits on any OS.
    fd, sys_file = tempfile.mkstemp(prefix="elu-fz-sys-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(system or "")
    args = ccc._exec_prefix(bin_path) + [
        "-p",
        "--output-format", "json",
        "--model", MODEL,
        "--safe-mode",
        "--no-session-persistence",
        "--system-prompt-file", sys_file,
        "--tools", tools,  # "" disables all tools; "Read" allows only Read
    ]
    if json_schema is not None:
        args += ["--json-schema", json.dumps(json_schema)]
    if add_dir:
        # Reading the screenshot we just wrote needs the dir allowed.
        args += ["--add-dir", add_dir]
    if add_dir or bypass:
        # No interactive prompts: needed to read a staged file and/or to let the
        # whitelisted web tools run headlessly.
        args += ["--permission-mode", "bypassPermissions"]

    # A long Opus turn over the network can hit a transient drop (socket closed,
    # overloaded, 5xx). Retry those a couple of times with backoff; a timeout is
    # NOT retried (it already waited the full budget, retrying would just double it).
    try:
        return await _run_attempts(args, prompt=prompt, timeout=timeout, cwd=cwd)
    finally:
        try:
            os.unlink(sys_file)
        except OSError:
            pass


async def _run_attempts(args: list, *, prompt: str, timeout: float, cwd: str | None) -> dict:
    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=_subscription_env(),  # force subscription auth, not the .env API key
            )
        except FileNotFoundError:
            raise RuntimeError(
                "Convinea isn't available: the `claude` CLI was not found. Install it, "
                "or switch the FreeZoner engine to 'API key'."
            )

        try:
            out, err = await asyncio.wait_for(
                proc.communicate(prompt.encode("utf-8")), timeout=timeout
            )
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            raise RuntimeError(
                f"Convinea timed out after {int(timeout)}s. The design may be too "
                "large or complex to reproduce in one pass; try a simpler change or a "
                "smaller screenshot."
            )

        raw = out.decode("utf-8", "ignore").strip()
        # Parse the envelope FIRST — on an API/usage error claude still exits non-zero
        # but emits a JSON result with a clean message; surfacing that beats dumping
        # the whole blob.
        env = None
        try:
            env = json.loads(raw)
        except json.JSONDecodeError:
            env = None

        if env is None:
            detail = (err.decode("utf-8", "ignore") or raw).strip()
            if _is_transient(detail) and attempt < attempts:
                log.warning("[freezoner_cc] transient failure (attempt %d), retrying: %s", attempt, detail[:120])
                await asyncio.sleep(2 * attempt)
                continue
            raise RuntimeError(
                f"`claude` failed (exit {proc.returncode}). "
                f"{detail[:300] or 'No output.'} "
                "(If this says 'not logged in', run `claude` once in a terminal to "
                "sign in with your subscription.)"
            )

        if env.get("is_error") or proc.returncode != 0:
            msg = (env.get("result") or "").strip() or "Convinea reported an error."
            low = msg.lower()
            if _is_transient(msg) and attempt < attempts:
                log.warning("[freezoner_cc] transient API error (attempt %d), retrying: %s", attempt, msg[:120])
                await asyncio.sleep(2 * attempt)
                continue
            if "credit balance" in low or "too low" in low:
                msg = (
                    f"{msg} — this is an Anthropic API billing error, which means "
                    "`claude` used an API key instead of your subscription. The app "
                    "now strips ANTHROPIC_API_KEY before calling it; if you still see "
                    "this, run `claude` in a terminal to confirm you're signed in with "
                    "your Pro/Max plan, or switch the engine to 'API key' once that "
                    "account has credit."
                )
            elif "not logged in" in low or "unauthorized" in low or "401" in low:
                msg = f"{msg} — run `claude` once in a terminal to sign in."
            elif _is_transient(msg):
                msg = (
                    "The connection to Claude dropped mid-generation (likely because "
                    "the design is large and the response was long). Try again, or make "
                    "a smaller/more targeted change."
                )
            raise RuntimeError(msg)

        return env


# --------------------------------------------------------------------------- #
# Generic free-form text turn (reused by the Client-Conversations advisor)
# --------------------------------------------------------------------------- #
def _tool_list(image_dir: str | None, allow_web: bool) -> str:
    """Build the ``--tools`` whitelist: Read for staged screenshots, WebSearch /
    WebFetch when the caller opts into live web research."""
    tools: list[str] = []
    if image_dir:
        tools.append("Read")
    if allow_web:
        tools += ["WebSearch", "WebFetch"]
    return ",".join(tools)


async def run_chat(
    *,
    prompt: str,
    system: str,
    image_dir: str | None = None,
    timeout: float = PROPOSAL_TIMEOUT,
    allow_web: bool = False,
) -> str:
    """Run one headless ``claude -p`` turn and return its plain-text result.

    If ``image_dir`` is given, the Read tool is enabled and that directory is
    allowed, so a prompt can ask Claude to read screenshots stored on disk
    (``conversation_attachments`` live under the conversations image dir).
    ``allow_web=True`` whitelists WebSearch / WebFetch so the turn can research
    live references on the internet (used by FIMA's "research first" step).
    Raises RuntimeError with an actionable message on failure.
    """
    env = await _run(
        prompt=prompt,
        system=system,
        tools=_tool_list(image_dir, allow_web),
        add_dir=image_dir,
        cwd=image_dir,
        timeout=timeout,
        bypass=allow_web,
    )
    text = (env.get("result") or "").strip()
    if not text:
        raise RuntimeError("Convinea returned an empty response.")
    return text


async def run_json(
    *,
    prompt: str,
    system: str,
    schema: dict,
    image_dir: str | None = None,
    timeout: float = PROPOSAL_TIMEOUT,
    allow_web: bool = False,
) -> dict:
    """Run one ``claude -p`` turn constrained to ``schema`` and return the dict.

    Uses ``--json-schema`` so the result is guaranteed schema-shaped (with a
    prose-extraction fallback). Enables the Read tool when ``image_dir`` is set
    so the analysis can take screenshots into account; ``allow_web=True`` adds
    WebSearch / WebFetch for live research.
    """
    env = await _run(
        prompt=prompt,
        system=system,
        tools=_tool_list(image_dir, allow_web),
        json_schema=schema,
        add_dir=image_dir,
        cwd=image_dir,
        timeout=timeout,
        bypass=allow_web,
    )
    out = env.get("structured_output")
    if not isinstance(out, dict):
        out = fz._extract_json(env.get("result") or "")  # noqa: SLF001
    if not isinstance(out, dict):
        raise RuntimeError("Convinea did not return a structured analysis.")
    return out


async def run_build(
    *,
    prompt: str,
    system: str,
    cwd: str,
    timeout: float,
) -> str:
    """Run one headless, agentic ``claude -p`` turn that SCAFFOLDS a project into
    ``cwd`` using the Read / Write / Edit tools, and return its final text (a
    build summary). The generated files land on disk in ``cwd``.

    Bash is intentionally NOT enabled: the model creates files only (the Write
    tool makes parent dirs as needed), so it can't run installs, dev servers, or
    anything long-running. Dependency install + run is left to the README.
    """
    env = await _run(
        prompt=prompt,
        system=system,
        tools="Read,Write,Edit",
        add_dir=cwd,
        cwd=cwd,
        timeout=timeout,
        bypass=True,
    )
    return (env.get("result") or "").strip()


# --------------------------------------------------------------------------- #
# Stage 1 — analyze the screenshot (vision via the Read tool)
# --------------------------------------------------------------------------- #
async def analyze(*, images: list[bytes], profile: dict, cv_text: str) -> dict:
    """Same return shape as freezoner.analyze_screenshot, via the `claude` CLI.
    Accepts one or more screenshots (the post plus its application form)."""
    tmpdir = tempfile.mkdtemp(prefix="freezoner_")
    try:
        paths: list[str] = []
        for i, img in enumerate(images):
            media = fz._detect_media_type(img)  # noqa: SLF001 — shared helper
            ext = _EXT_BY_MEDIA.get(media, ".png")
            p = os.path.join(tmpdir, f"job{i + 1}{ext}")
            with open(p, "wb") as f:
                f.write(img)
            paths.append(p)

        if len(paths) == 1:
            image_clause = (
                f"Use the Read tool to open the Upwork job screenshot at "
                f"`{paths[0]}`, then read every visible field."
            )
        else:
            listing = "\n".join(f"- {p}" for p in paths)
            image_clause = (
                f"Use the Read tool to open EACH of these {len(paths)} screenshots "
                "(parts of ONE Upwork job posting and its application form), then read "
                "every visible field across all of them:\n" + listing
            )

        prompt = fz.build_analysis_prompt(
            profile=profile,
            cv_text=cv_text,
            image_clause=image_clause,
        )
        try:
            env = await _run(
                prompt=prompt,
                system=fz.ANALYZE_SYSTEM,
                # Read = open the screenshot; WebSearch/WebFetch = research the named
                # competitor app, market rate, or client domain (capped in the prompt).
                tools="Read,WebSearch,WebFetch",
                json_schema=fz.ANALYSIS_JSON_SCHEMA,
                add_dir=tmpdir,
                cwd=tmpdir,
                timeout=ANALYZE_TIMEOUT,
                bypass=True,
            )
        except RuntimeError as e:
            return {"ok": False, "error": str(e)}

        # --json-schema puts the validated object in structured_output; fall back
        # to parsing the prose result if a model build ever omits it.
        parsed = env.get("structured_output")
        if not isinstance(parsed, dict):
            parsed = fz._extract_json(env.get("result") or "")  # noqa: SLF001
        if not isinstance(parsed, dict):
            return {
                "ok": False,
                "error": "Convinea did not return a structured analysis.",
                "raw_response": (env.get("result") or "")[:400],
                "model_used": _model_label(env),
            }

        # Defensive normalisation — mirror the API path so the UI never crashes.
        fz._normalize_analysis(parsed)  # noqa: SLF001 — shared with the API engine
        parsed["ok"] = True
        parsed["model_used"] = _model_label(env)
        log.info("[freezoner_cc] analyze ok · cost=$%.4f", env.get("total_cost_usd") or 0.0)
        return parsed
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Stage 2 — generate the proposal (text only, no tools)
# --------------------------------------------------------------------------- #
async def generate_proposal(
    *,
    profile: dict,
    cv_text: str,
    parsed_job: dict,
    fit_reasons: list[str],
    strategy: dict | None = None,
    mirror_phrases: list[str] | None = None,
    bid_recommendation: dict | None = None,
    tone: str = "warm-direct",
    length: str = "auto",
) -> dict:
    """Same return shape as freezoner.generate_proposal, via the `claude` CLI.

    Two passes, mirroring the API engine: a draft from PROPOSAL_SYSTEM, then a
    graded critic pass (CRITIC_SYSTEM) that scores the draft and returns a corrected
    final. The second pass is best-effort, any failure falls back to the draft. The
    critic scores ride back to the UI under ``critique``. The draft is few-shot
    conditioned on the user's own past WINS (retrieve_won_exemplars)."""
    # Few-shot the user's own past wins that resemble this job (no-op below 2 wins).
    won_exemplars = await fz.retrieve_won_exemplars(profile.get("id"), parsed_job, k=2)
    prompt, word_target = fz.build_proposal_prompt(
        profile=profile,
        cv_text=cv_text,
        parsed_job=parsed_job,
        fit_reasons=fit_reasons,
        strategy=strategy,
        mirror_phrases=mirror_phrases,
        won_exemplars=won_exemplars,
        bid_recommendation=bid_recommendation,
        tone=tone,
        length=length,
    )
    # Pass 1 — draft.
    try:
        env = await _run(
            prompt=prompt,
            system=fz.PROPOSAL_SYSTEM,
            tools="",  # pure single-shot generation, no tools
            timeout=PROPOSAL_TIMEOUT,
        )
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}

    text = (env.get("result") or "").strip()
    if not text:
        return {"ok": False, "error": "Convinea returned an empty proposal."}

    draft = fz._strip_em_dashes(text)  # noqa: SLF001 — shared last-mile guard
    final = draft
    model_used = _model_label(env)
    critique = None

    # Pass 2 — critic: grade on the rubric and return a corrected final.
    proof_block = fz.retrieve_proof_block(
        profile, fz._proposal_proof_query(parsed_job, strategy, fit_reasons), k=6,  # noqa: SLF001
    )
    try:
        crit_env = await _run(
            prompt=fz.build_critic_prompt(
                draft=draft, parsed_job=parsed_job, strategy=strategy,
                mirror_phrases=mirror_phrases, proof_block=proof_block,
                word_target=word_target,
            ),
            system=fz.CRITIC_SYSTEM,
            tools="",
            json_schema=fz.CRITIC_JSON_SCHEMA,
            timeout=PROPOSAL_TIMEOUT,
        )
        crit = crit_env.get("structured_output")
        crit_raw = crit if isinstance(crit, dict) else fz._extract_json(crit_env.get("result") or "")  # noqa: SLF001
        if isinstance(crit_raw, dict):
            import json as _json
            final, critique = fz._apply_critique(_json.dumps(crit_raw), draft)  # noqa: SLF001
            model_used = _model_label(crit_env)
    except Exception as e:  # noqa: BLE001 — critic is best-effort, never fatal
        log.debug("[freezoner_cc] critic pass skipped: %s", e)

    log.info("[freezoner_cc] proposal ok · cost=$%.4f", env.get("total_cost_usd") or 0.0)
    out = {
        "ok": True,
        "proposal": final,
        "model_used": model_used,
        "length_words": len(final.split()),
        "won_exemplars_used": len(won_exemplars),
        "ai_check": fz.check_ai_tells(  # noqa: SLF001 — shared deterministic audit
            final, client_name=(parsed_job or {}).get("client_name", ""),
            required_skills=(parsed_job or {}).get("required_skills"),
            mirror_phrases=mirror_phrases,
        ),
    }
    if critique:
        out["critique"] = critique
    return out


# --------------------------------------------------------------------------- #
# Stage 3 — milestone plan (structured JSON via --json-schema)
# --------------------------------------------------------------------------- #
async def generate_milestones(
    *,
    profile: dict,
    cv_text: str,
    parsed_job: dict,
    fit_reasons: list[str],
    proposal: str = "",
) -> dict:
    """Same return shape as freezoner.generate_milestones, via the `claude` CLI."""
    prompt = fz.build_milestone_prompt(
        profile=profile, cv_text=cv_text, parsed_job=parsed_job,
        fit_reasons=fit_reasons, proposal=proposal,
    )
    try:
        env = await _run(
            prompt=prompt,
            system=fz.MILESTONE_SYSTEM,
            tools="",
            json_schema=fz.MILESTONE_JSON_SCHEMA,
            timeout=PROPOSAL_TIMEOUT,
        )
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}

    parsed = env.get("structured_output")
    if not isinstance(parsed, dict):
        parsed = fz._extract_json(env.get("result") or "")  # noqa: SLF001
    if not isinstance(parsed, dict) or not isinstance(parsed.get("milestones"), list):
        return {
            "ok": False,
            "error": "Convinea did not return a milestone plan.",
            "raw_response": (env.get("result") or "")[:400],
            "model_used": _model_label(env),
        }
    out = fz._normalize_milestones(parsed)  # noqa: SLF001
    out["ok"] = True
    out["model_used"] = _model_label(env)
    log.info("[freezoner_cc] milestones ok · cost=$%.4f", env.get("total_cost_usd") or 0.0)
    return out
