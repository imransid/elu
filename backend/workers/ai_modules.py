"""
EluInstnt — AI module registry
==============================
One place that lists every AI-powered feature, what it needs, and which
providers can actually serve it. Settings → AI modules is built from this,
and saving a module only ever writes that module's own keys — changing the
Email Writer can never move the Outreach Strategist.

Storage (all in ``settings``):
  routed modules   {id}_provider, {id}_{provider}_model, {id}_fallback_provider
  pronunciation    pronunciation_gemini_model           (Gemini only — audio)
  freezoner        freezoner_engine (api|claude_code), freezoner_claude_model
  fima             fima_engine (api|claude_code),      fima_claude_model
"""

from __future__ import annotations

from typing import Any, Optional

PROVIDERS: dict[str, dict[str, Any]] = {
    "gemini": {"label": "Google Gemini", "short": "Gemini"},
    "claude": {"label": "Anthropic API", "short": "Claude API"},
    "claude_code": {"label": "Claude Code CLI", "short": "Claude Code"},
    "ollama": {"label": "Ollama (local)", "short": "Ollama"},
}

_TEXT = ["claude_code", "claude", "gemini", "ollama"]

MODULES: list[dict[str, Any]] = [
    {"id": "email_writer", "label": "Email Writer", "group": "Outreach",
     "description": "Writes cold emails, follow-ups, reply drafts and WhatsApp messages.",
     "kind": "routed", "providers": _TEXT, "needs": "Text + JSON"},
    {"id": "outreach_strategist", "label": "Outreach Strategist", "group": "Outreach",
     "description": "Picks the angle and offer for each lead before the email is written.",
     "kind": "routed", "providers": _TEXT, "needs": "Text + JSON"},
    {"id": "reply_classifier", "label": "Reply Classifier", "group": "Outreach",
     "description": "Sorts incoming replies (interested, not now, unsubscribe…).",
     "kind": "routed", "providers": _TEXT, "needs": "Text + JSON"},
    {"id": "cover_letter", "label": "Cover Letters", "group": "Outreach",
     "description": "Writes job-application cover letters.",
     "kind": "routed", "providers": _TEXT, "needs": "Text + JSON"},
    {"id": "quirlbot_humanizer", "label": "Quirlbot · Rewrite", "group": "Writing tools",
     "description": "Rewrites drafts so they read like a person wrote them.",
     "kind": "routed", "providers": _TEXT, "needs": "Text"},
    {"id": "quirlbot_research", "label": "Quirlbot · Playbook research", "group": "Writing tools",
     "description": "Researches new AI-tell patterns for the Quirlbot playbook.",
     "kind": "routed", "providers": _TEXT, "needs": "Text"},
    {"id": "autopp_writer", "label": "AutoPP · Post writer", "group": "Writing tools",
     "description": "Writes the daily social posts.",
     "kind": "routed", "providers": _TEXT, "needs": "Text"},
    {"id": "sheet_mapper", "label": "CRM Sheet Mapping", "group": "Data",
     "description": "Maps your Google Sheet's columns to lead fields.",
     "kind": "routed", "providers": _TEXT, "needs": "Text + JSON"},
    {"id": "pronunciation", "label": "Pronunciation Coach", "group": "Learning",
     "description": "Listens to your recording and coaches the pronunciation.",
     "kind": "direct", "providers": ["gemini"], "needs": "Audio input",
     "note": "Needs a model that can hear audio — only Gemini can."},
    {"id": "freezoner", "label": "FreeZoner", "group": "Proposals",
     "description": "Reads Upwork job screenshots and writes proposals.",
     "kind": "engine", "providers": ["claude_code", "claude"], "needs": "Image input",
     "engine_key": "freezoner_engine",
     "note": "Reads screenshots — implemented for Claude only."},
    {"id": "fima", "label": "FIMA", "group": "Design",
     "description": "Turns designs and screenshots into working pages.",
     "kind": "engine", "providers": ["claude_code", "claude"], "needs": "Image input",
     "engine_key": "fima_engine",
     "note": "Reads screenshots — implemented for Claude only."},
]

MODULES_BY_ID = {m["id"]: m for m in MODULES}

# Defaults for modules the user hasn't configured. General text tasks default
# to Gemini (3.5 Flash Lite on the free tier — see gemini_client); an explicit
# choice saved in Settings always wins.
ROUTED_DEFAULTS: dict[str, dict[str, str]] = {
    "email_writer": {"provider": "gemini", "claude_model": "claude-sonnet-5", "claude_code_model": "opus"},
    "outreach_strategist": {"provider": "gemini", "claude_model": "claude-sonnet-5", "claude_code_model": "opus"},
    "reply_classifier": {"provider": "gemini", "claude_model": "claude-haiku-4-5-20251001", "claude_code_model": "haiku"},
    "cover_letter": {"provider": "gemini", "claude_model": "claude-sonnet-5", "claude_code_model": "sonnet"},
    "quirlbot_humanizer": {"provider": "gemini", "claude_model": "claude-haiku-4-5-20251001", "claude_code_model": "sonnet"},
    "quirlbot_research": {"provider": "gemini", "claude_model": "claude-haiku-4-5-20251001", "claude_code_model": "sonnet"},
    "autopp_writer": {"provider": "gemini", "claude_model": "claude-sonnet-5", "claude_code_model": "sonnet"},
    "sheet_mapper": {"provider": "gemini", "claude_model": "claude-haiku-4-5-20251001", "claude_code_model": "haiku"},
}

CLAUDE_CODE_MODELS = [
    {"id": "opus", "display_name": "Opus (best)"},
    {"id": "sonnet", "display_name": "Sonnet (faster)"},
    {"id": "haiku", "display_name": "Haiku (fastest)"},
]

ENGINE_TO_PROVIDER = {"api": "claude", "claude_code": "claude_code"}
PROVIDER_TO_ENGINE = {v: k for k, v in ENGINE_TO_PROVIDER.items()}


def model_setting_key(module_id: str, provider: str) -> str:
    return f"{module_id}_{provider}_model"


async def _get(key: str) -> Any:
    from db.connection import fetch_one
    try:
        row = await fetch_one("SELECT value FROM settings WHERE key = $1", key)
    except Exception:  # noqa: BLE001
        return None
    return (row or {}).get("value") if row else None


async def _set(key: str, value: Any) -> None:
    from db.connection import execute
    await execute(
        "INSERT INTO settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = $2",
        key, value,
    )


def _s(v: Any) -> Optional[str]:
    return v.strip() if isinstance(v, str) and v.strip() else None


async def get_module_config(module_id: str) -> dict:
    """{provider, model, models: {provider: model}, fallback_provider}."""
    from workers import gemini_client
    mod = MODULES_BY_ID[module_id]
    if mod["kind"] == "direct":
        model = _s(await _get(model_setting_key(module_id, "gemini"))) or await gemini_client.resolve_default_model()
        return {"provider": "gemini", "model": model, "models": {"gemini": model}, "fallback_provider": "none"}
    if mod["kind"] == "engine":
        engine = _s(await _get(mod["engine_key"])) or "claude_code"
        provider = ENGINE_TO_PROVIDER.get(engine, "claude_code")
        api_model = _s(await _get(f"{module_id}_claude_model"))
        if not api_model:
            if module_id == "freezoner":
                from workers import freezoner
                api_model = freezoner.PRIMARY_VISION_MODEL
            else:
                from workers import fima
                api_model = fima.DEFAULT_API_MODEL
        models = {"claude": api_model, "claude_code": "opus"}
        return {"provider": provider, "model": models[provider], "models": models, "fallback_provider": "none"}

    # routed
    from workers import llm_client
    cfg = await llm_client.get_task_config(module_id)
    models = {
        "claude": cfg["claude_model"],
        "claude_code": cfg["claude_code_model"],
        "gemini": cfg["gemini_model"],
        "ollama": cfg["ollama_model"],
    }
    return {
        "provider": cfg["provider"],
        "model": models.get(cfg["provider"]),
        "models": models,
        "fallback_provider": cfg.get("fallback_provider", "none"),
    }


async def save_module_config(module_id: str, *, provider: Optional[str], model: Optional[str],
                             fallback_provider: Optional[str]) -> None:
    """Validate and store one module's choice. Raises ValueError on bad input."""
    mod = MODULES_BY_ID.get(module_id)
    if not mod:
        raise ValueError(f"Unknown module: {module_id}")
    allowed = mod["providers"]
    if provider is not None and provider not in allowed:
        raise ValueError(f"{mod['label']} can't use {PROVIDERS.get(provider, {}).get('label', provider)}. "
                         f"Compatible: {', '.join(PROVIDERS[p]['label'] for p in allowed)}.")
    if model is not None:
        model = model.strip()
        if not model or len(model) > 120 or any(c.isspace() for c in model):
            raise ValueError("Model name looks invalid.")

    if mod["kind"] == "direct":
        if model is not None:
            from workers import gemini_client
            blocked = await gemini_client.model_allowed(model)
            if blocked:
                raise ValueError(blocked.message)
            await _set(model_setting_key(module_id, "gemini"), model)
        return

    if mod["kind"] == "engine":
        cur = await get_module_config(module_id)
        prov = provider or cur["provider"]
        if provider is not None:
            await _set(mod["engine_key"], PROVIDER_TO_ENGINE[provider])
        if model is not None and prov == "claude":
            await _set(f"{module_id}_claude_model", model)
        return

    # routed
    cur = await get_module_config(module_id)
    prov = provider or cur["provider"]
    if provider is not None:
        await _set(f"{module_id}_provider", provider)
    if model is not None:
        if prov == "gemini":
            from workers import gemini_client
            blocked = await gemini_client.model_allowed(model)
            if blocked:
                raise ValueError(blocked.message)
        await _set(model_setting_key(module_id, prov), model)
    if fallback_provider is not None:
        if fallback_provider != "none" and fallback_provider not in allowed:
            raise ValueError("That fallback provider can't serve this module.")
        if fallback_provider == prov:
            raise ValueError("The fallback must be a different provider.")
        await _set(f"{module_id}_fallback_provider", fallback_provider)
    from workers import llm_client
    llm_client.invalidate_config_cache(module_id)
