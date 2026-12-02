"""
EluInstnt — FIMA optional Figma MCP enrichment (via the local `claude` CLI)
===========================================================================
The Figma Dev-Mode / remote MCP server is NOT a pixel-perfect code generator (that
stays FimaOP's transpiler + pixel-diff loop). What it adds over the raw Figma REST
node tree is higher-quality SEMANTIC context:

  * get_variable_defs   -> real design tokens (named colours/spacing/type)
  * get_code_connect_map-> Figma node -> your actual codebase component

Feeding those into the codegen prompt makes the generated code use real tokens and
reuse real components, instead of re-deriving hardcoded values. This is a code-QUALITY
win, not a pixel-accuracy one.

How it runs: FimaOP already drives the local `claude` CLI (Claude Code), which is an
approved Figma MCP "catalog client". We register the Figma REMOTE server via an inline
``--mcp-config`` (locked with ``--strict-mcp-config``), whitelist just the read tools,
and ask for a schema-shaped ``{tokens, components}`` back. The remote server is
link-based: we paste the Figma node URL and it extracts the node.

Requirements (surfaced to the user, NOT enforced here): a paid Figma Dev/Full seat and
a ONE-TIME interactive ``claude mcp login figma`` (OAuth can't run headless; the token
then persists and is reused). Everything here is BEST-EFFORT: any failure returns None
and FimaOP silently falls back to its REST path — zero regression.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil

log = logging.getLogger("eluinstnt.fima_figma_mcp")

CLAUDE_BIN = os.getenv("CLAUDE_BIN", "claude")
FIGMA_MCP_URL = "https://mcp.figma.com/mcp"
# We register the server under the name "figma", so its tools are mcp__figma__<tool>.
_MCP_CONFIG = json.dumps({"mcpServers": {"figma": {"type": "http", "url": FIGMA_MCP_URL}}})
_TOOLS = [
    "mcp__figma__get_variable_defs",
    "mcp__figma__get_code_connect_map",
    "mcp__figma__get_metadata",
]
_TIMEOUT = 120.0

# Same auth-stripping as the other CLI drivers, so `claude` uses the subscription
# (Keychain/OAuth) rather than the .env API key. The Figma MCP OAuth is separate and
# unaffected by this.
_AUTH_ENV_TO_STRIP = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
)

ENRICH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["tokens", "components"],
    "properties": {
        "tokens": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "value"],
                "properties": {
                    "name": {"type": "string"},
                    "value": {"type": "string"},
                    "type": {"type": "string"},  # color | spacing | typography | radius | ...
                },
            },
        },
        "components": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name"],
                "properties": {
                    "name": {"type": "string"},   # code component name
                    "node": {"type": "string"},   # Figma node id/name it maps to
                    "source": {"type": "string"}, # file path / import of the component
                },
            },
        },
    },
}


def _sub_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _AUTH_ENV_TO_STRIP}


def is_available() -> bool:
    """True if the ``claude`` CLI is installed (the MCP still needs OAuth + a seat)."""
    return shutil.which(CLAUDE_BIN) is not None


def _parse_status(mcp_list_output: str) -> dict:
    """Read ``claude mcp list`` text: is a Figma remote server registered + connected?"""
    connected = False
    registered = False
    for line in (mcp_list_output or "").splitlines():
        low = line.lower()
        if "mcp.figma.com" in low or "figma:" in low:
            registered = True
            if "connected" in low or "✔" in line or "✓" in line:
                connected = True
    return {"registered": registered, "connected": connected}


async def status() -> dict:
    """{available, registered, connected} for the Settings UI. Never raises."""
    if not is_available():
        return {"available": False, "registered": False, "connected": False}
    try:
        proc = await asyncio.create_subprocess_exec(
            CLAUDE_BIN, "mcp", "list",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_sub_env(),
        )
        out, _err = await asyncio.wait_for(proc.communicate(), timeout=30)
        st = _parse_status(out.decode("utf-8", "ignore"))
        return {"available": True, **st}
    except Exception as e:  # noqa: BLE001
        log.info("[fima_figma_mcp] status check failed: %s", e)
        return {"available": True, "registered": False, "connected": False}


def format_enrichment(data: dict | None) -> str:
    """Compact prompt block from an enrichment dict, or '' when there's nothing.
    Injected into the plan/build prompts so codegen uses real tokens + components."""
    if not isinstance(data, dict):
        return ""
    tokens = [t for t in (data.get("tokens") or []) if isinstance(t, dict) and t.get("name")]
    comps = [c for c in (data.get("components") or []) if isinstance(c, dict) and c.get("name")]
    if not tokens and not comps:
        return ""
    lines = ["=== FIGMA MCP ENRICHMENT (use these real tokens/components, do not re-derive) ==="]
    if tokens:
        lines.append(f"DESIGN TOKENS ({len(tokens)}) — name = value:")
        for t in tokens[:60]:
            typ = f" [{t['type']}]" if t.get("type") else ""
            lines.append(f"  - {t['name']}: {t.get('value', '')}{typ}")
    if comps:
        lines.append(f"CODE-CONNECTED COMPONENTS ({len(comps)}) — reuse these instead of re-drawing markup:")
        for c in comps[:40]:
            src = f" (from {c['source']})" if c.get("source") else ""
            node = f" ← Figma '{c['node']}'" if c.get("node") else ""
            lines.append(f"  - {c['name']}{src}{node}")
    return "\n".join(lines)


async def enrich(figma_url: str, node_id: str = "") -> dict | None:
    """Pull design tokens + Code-Connect component mappings for a Figma node via the
    Figma MCP, as ``{tokens, components}``. None on ANY failure (unavailable, not
    OAuth'd, no seat, timeout) so the caller falls back to the REST path."""
    if not is_available() or not (figma_url or "").strip():
        return None
    prompt = (
        "Use the Figma MCP tools to read the design at the Figma URL below and return "
        "its reusable semantics. Call get_variable_defs for the design tokens "
        "(colours, spacing, typography, radii) and get_code_connect_map for any code-"
        "connected components. Return ONLY the structured tokens + components; do not "
        "write any UI code.\n\n"
        f"Figma URL: {figma_url}\n"
    )
    args = [
        CLAUDE_BIN, "-p",
        "--output-format", "json",
        "--model", "opus",
        "--mcp-config", _MCP_CONFIG,
        "--strict-mcp-config",           # ONLY the Figma server, ignore repo/user MCP config
        "--allowedTools", *_TOOLS,       # variadic: consumes the tool names, stops at the next flag
        "--permission-mode", "bypassPermissions",
        "--json-schema", json.dumps(ENRICH_SCHEMA),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_sub_env(),
        )
    except FileNotFoundError:
        return None
    try:
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        log.info("[fima_figma_mcp] enrich timed out")
        return None
    raw = out.decode("utf-8", "ignore").strip()
    try:
        env = json.loads(raw)
    except json.JSONDecodeError:
        log.info("[fima_figma_mcp] enrich: no JSON (%s)", (err.decode('utf-8', 'ignore') or raw)[:160])
        return None
    if env.get("is_error") or proc.returncode not in (0, None):
        log.info("[fima_figma_mcp] enrich reported an error: %s", (env.get("result") or "")[:160])
        return None
    data = env.get("structured_output")
    if isinstance(data, dict) and (data.get("tokens") or data.get("components")):
        return data
    return None
