"""
EluInstnt — FimaOP native render harness (iOS simulator)
=========================================================
The renderer that makes React Native screens VERIFIABLE: it builds the generated
RN app once, boots an iOS simulator, renders one screen at a time full-bleed via a
tiny Storybook-per-screen harness, screenshots the simulator, and pixel-diffs the
shot against the Stage-1 Figma render. That score replaces the honest-but-blocked
"unverified (no native renderer)" state — but ONLY when the machine actually has
the toolchain. If it doesn't, the caller keeps the unverified behavior; we never
fake an HTML score for a native target.

PREREQUISITES (macOS only; checked at runtime, not assumed):
  - Xcode + Command Line Tools, and at least one iOS Simulator runtime.
  - CocoaPods (`pod`), Watchman, Node. Sanity: `xcrun simctl list devices`,
    `pod --version`.
  - The pixel diff runs in Node with pixelmatch + pngjs (installed --no-save into
    the project during build); it falls back to a Pillow diff (no diff image) if
    those aren't resolvable.

Everything here shells out (this is the one FimaOP stage that must), so every call
is wrapped, timed out, and returns a log on failure so the build log can be
surfaced as the blocker instead of silently passing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
from pathlib import Path

log = logging.getLogger("eluinstnt.fima_op_native")

DEFAULT_DEVICE = "iPhone 15"          # 393x852pt — matches a typical mobile frame
BOOT_TIMEOUT = 240.0
INSTALL_TIMEOUT = 1200.0
BUILD_TIMEOUT = 2400.0
SCREENSHOT_TIMEOUT = 60.0
READY_TIMEOUT = 25.0                  # poll the sim log for the harness ready marker
SETTLE_FALLBACK_S = 4.0               # if the ready marker never shows, settle then shoot
# iOS status bar occupies roughly the top ~5.5% of the screen; strip it so the
# clock/battery don't register as a permanent diff against the Figma frame.
STATUS_BAR_FRAC = 0.055


# =========================================================================== #
# Subprocess helper
# =========================================================================== #
async def _run(cmd: list[str], *, cwd: str | None = None, timeout: float = 120.0,
               env: dict | None = None) -> tuple[int, str]:
    """Run a command, return (returncode, combined_output). rc 124 on timeout, 127
    if the binary is missing. Never raises."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            cwd=cwd, env=env or os.environ.copy(),
        )
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return 124, f"timed out after {int(timeout)}s"
    return proc.returncode, (out or b"").decode("utf-8", "ignore")


def is_macos() -> bool:
    return sys.platform == "darwin"


def tooling_present() -> bool:
    """Cheap, synchronous probe (for UI copy / report wording): are we on macOS
    with the core CLIs on PATH? The real gate is the async ``available()``."""
    if os.getenv("FIMAOP_NATIVE_RENDERER", "").strip():
        return True
    return is_macos() and bool(shutil.which("xcrun") and shutil.which("node"))


async def available() -> bool:
    """The real gate: macOS + node + a working simctl with at least one device."""
    if not is_macos():
        return False
    if not (shutil.which("xcrun") and shutil.which("node")):
        return False
    rc, _ = await _run(["xcrun", "simctl", "list", "devices"], timeout=40)
    return rc == 0


# =========================================================================== #
# Device + boot
# =========================================================================== #
async def pick_device(preferred: str = DEFAULT_DEVICE) -> tuple[str, str] | None:
    """Return (name, udid) of an available simulator, preferring ``preferred``,
    else the first available iPhone. None if none are available."""
    rc, out = await _run(["xcrun", "simctl", "list", "devices", "available", "-j"], timeout=40)
    if rc != 0:
        return None
    try:
        data = json.loads(out)
    except Exception:  # noqa: BLE001
        return None
    candidates: list[tuple[str, str]] = []
    for _runtime, devices in (data.get("devices") or {}).items():
        for d in devices:
            if not d.get("isAvailable", True):
                continue
            name, udid = d.get("name") or "", d.get("udid") or ""
            if not udid:
                continue
            candidates.append((name, udid))
    if not candidates:
        return None
    for name, udid in candidates:
        if preferred.lower() in name.lower():
            return name, udid
    for name, udid in candidates:
        if "iphone" in name.lower():
            return name, udid
    return candidates[0]


async def boot(udid: str) -> tuple[bool, str]:
    """Boot the simulator and wait until it's fully booted. Idempotent (an already
    booted device returns ok)."""
    await _run(["open", "-a", "Simulator"], timeout=30)
    rc, out = await _run(["xcrun", "simctl", "boot", udid], timeout=60)
    if rc != 0 and "current state: Booted" not in out and "Unable to boot" not in out:
        # A second boot of an already-booted device errors harmlessly; only bail
        # on a genuine failure.
        if "booted" not in out.lower():
            log.warning("[fima_op_native] boot rc=%s: %s", rc, out[:200])
    rc2, out2 = await _run(["xcrun", "simctl", "bootstatus", udid, "-b"], timeout=BOOT_TIMEOUT)
    ok = rc2 == 0 or "Booted" in out2
    if ok:
        await set_status_bar(udid)
    return ok, (out2 or out)


async def set_status_bar(udid: str) -> None:
    """Pin a deterministic status bar (9:41, full wifi/battery) — the canonical
    fix so the clock/battery never register as a permanent pixel diff. Visual
    only; doesn't affect app logic. Best-effort."""
    await _run([
        "xcrun", "simctl", "status_bar", udid, "override",
        "--time", "9:41",
        "--dataNetwork", "wifi", "--wifiMode", "active", "--wifiBars", "3",
        "--cellularMode", "notSupported",
        "--batteryState", "charged", "--batteryLevel", "100",
    ], timeout=30)


# =========================================================================== #
# Maestro (robust readiness + screenshot) — preferred over log-scraping when the
# `maestro` binary is installed; falls back to the log marker + simctl otherwise.
# =========================================================================== #
def maestro_available() -> bool:
    return shutil.which("maestro") is not None


async def resolve_app_id(udid: str) -> str | None:
    """The bundle id of the installed USER app (for Maestro's appId), parsed from
    `simctl listapps`. None if it can't be determined (caller falls back)."""
    rc, out = await _run(["xcrun", "simctl", "listapps", udid], timeout=40)
    if rc != 0:
        return None
    import re
    # Within an app's block, ApplicationType precedes CFBundleIdentifier; grab the
    # first User app's bundle id.
    m = re.search(r'ApplicationType\s*=\s*User;.*?CFBundleIdentifier\s*=\s*"([^"]+)"', out, re.S)
    if m:
        return m.group(1)
    ids = [i for i in re.findall(r'CFBundleIdentifier\s*=\s*"([^"]+)"', out) if not i.startswith("com.apple.")]
    return ids[0] if ids else None


async def _maestro_capture(udid: str, app_id: str, ready_testid: str, out_base: str) -> bool:
    """Run a tiny Maestro flow: wait for the ready testID to be visible, then
    screenshot. Maestro saves to ``<out_base>.png``. Returns True on success."""
    work = Path(out_base).parent
    work.mkdir(parents=True, exist_ok=True)
    flow = work / "fimaop_flow.yaml"
    flow.write_text(
        f"appId: {app_id}\n"
        "---\n"
        "- assertVisible:\n"
        f"    id: \"{ready_testid}\"\n"
        f"- takeScreenshot: {out_base}\n"
    )
    rc, out = await _run(["maestro", "--device", udid, "test", str(flow)], timeout=120)
    if rc != 0:
        log.info("[fima_op_native] maestro flow failed (falling back): %s", out[-200:])
        return False
    return Path(out_base + ".png").exists()


# =========================================================================== #
# Build once + Metro
# =========================================================================== #
async def install_deps(pdir: str) -> tuple[bool, str]:
    """Install JS deps + the diff tooling (pixelmatch + pngjs, --no-save). Uses
    yarn if a yarn.lock is present, else npm."""
    use_yarn = (Path(pdir) / "yarn.lock").exists() and shutil.which("yarn")
    if use_yarn:
        rc, out = await _run(["yarn", "install"], cwd=pdir, timeout=INSTALL_TIMEOUT)
    else:
        rc, out = await _run(["npm", "install"], cwd=pdir, timeout=INSTALL_TIMEOUT)
    if rc != 0:
        return False, out
    # Diff tooling: best-effort, never fatal (we fall back to a Pillow diff).
    await _run(["npm", "install", "--no-save", "pixelmatch", "pngjs"], cwd=pdir, timeout=300)
    return True, out


def start_metro(pdir: str):
    """Start the Metro bundler as a long-lived background process so file edits
    (the screen selector / agentic fixes) hot-reload between passes. Returns the
    Popen-like asyncio process, or None if it couldn't be spawned."""
    import subprocess
    try:
        return subprocess.Popen(
            ["npx", "react-native", "start"], cwd=pdir,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "RCT_NO_LAUNCH_PACKAGER": "1"},
        )
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op_native] could not start Metro: %s", e)
        return None


def stop_metro(proc) -> None:
    if not proc:
        return
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass


async def build_and_launch(pdir: str, device_name: str) -> tuple[bool, str]:
    """Build the RN app once and launch it on the booted simulator. This is the
    expensive native build; later passes hot-reload JS only. Returns (ok, log) so
    a failure can be surfaced as a blocker with the build log."""
    env = {**os.environ, "RCT_NO_LAUNCH_PACKAGER": "1"}  # Metro already running
    rc, out = await _run(
        ["npx", "react-native", "run-ios", "--simulator", device_name, "--no-packager"],
        cwd=pdir, timeout=BUILD_TIMEOUT, env=env,
    )
    return rc == 0, out


# =========================================================================== #
# Screen selection (Fast Refresh) + ready + screenshot
# =========================================================================== #
_SELECTOR_REL = "src/app/fimaop/selected.ts"


def ensure_harness(pdir: str) -> None:
    """Best-effort: make sure the screen-selector file the harness imports exists,
    so editing it triggers Fast Refresh even if the build forgot to create it.
    The harness component itself is produced by the build (see the RN spec)."""
    sel = Path(pdir) / _SELECTOR_REL
    try:
        sel.parent.mkdir(parents=True, exist_ok=True)
        if not sel.exists():
            sel.write_text('export const FIMAOP_SCREEN = "";\nexport const READY_TESTID = "fimaop-ready";\n')
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op_native] ensure_harness failed: %s", e)


def select_screen(pdir: str, screen_name: str) -> None:
    """Point the harness at one screen by rewriting the selector file. Metro is
    watching, so this hot-reloads the running app to that screen."""
    sel = Path(pdir) / _SELECTOR_REL
    sel.parent.mkdir(parents=True, exist_ok=True)
    safe = (screen_name or "").replace('"', '\\"')
    sel.write_text(f'export const FIMAOP_SCREEN = "{safe}";\nexport const READY_TESTID = "fimaop-ready";\n')


async def wait_ready(screen_name: str, udid: str) -> bool:
    """Poll the simulator's unified log for the harness ready marker
    (`FIMAOP_READY:<screen>`, which the harness prints after layout + asset load).
    Falls back to a fixed settle if the marker never appears."""
    marker = f"FIMAOP_READY:{screen_name}"
    deadline_loops = max(1, int(READY_TIMEOUT // 3))
    for _ in range(deadline_loops):
        rc, out = await _run(
            ["xcrun", "simctl", "spawn", udid, "log", "show", "--last", "4s", "--style", "compact"],
            timeout=10,
        )
        if rc == 0 and marker in out:
            return True
        await asyncio.sleep(2)
    await asyncio.sleep(SETTLE_FALLBACK_S)
    return False


async def screenshot(out_path: str) -> tuple[bool, str]:
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    rc, out = await _run(
        ["xcrun", "simctl", "io", "booted", "screenshot", out_path], timeout=SCREENSHOT_TIMEOUT
    )
    return rc == 0 and Path(out_path).exists(), out


# =========================================================================== #
# Normalize + pixel diff
# =========================================================================== #
def _normalize(sim_path: str, figma_path: str, out_sim: str, out_figma: str,
               status_bar_frac: float = STATUS_BAR_FRAC) -> tuple[int, int] | None:
    """Crop the iOS status bar off the simulator shot and resize BOTH images to a
    common pixel box (the Figma frame size, minus the same status-bar strip) so
    pixelmatch compares like with like. Returns (w, h) or None on failure."""
    try:
        from PIL import Image
        sim = Image.open(sim_path).convert("RGB")
        fig = Image.open(figma_path).convert("RGB")
        # Strip the status bar from both (Figma frames usually mock one too).
        sim = sim.crop((0, int(sim.height * status_bar_frac), sim.width, sim.height))
        fig = fig.crop((0, int(fig.height * status_bar_frac), fig.width, fig.height))
        w, h = fig.size
        sim = sim.resize((w, h))
        fig.save(out_figma)
        sim.save(out_sim)
        return (w, h)
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_op_native] normalize failed: %s", e)
        return None


_DIFF_JS = r"""
const fs = require('fs');
const path = require('path');
const figmaP = process.argv[2], simP = process.argv[3], diffP = process.argv[4];
function load(p){ const {PNG} = require('pngjs'); return PNG.sync.read(fs.readFileSync(p)); }
try {
  const pixelmatch = require('pixelmatch');
  const { PNG } = require('pngjs');
  const a = load(figmaP), b = load(simP);
  const { width, height } = a;
  const diff = new PNG({ width, height });
  const n = pixelmatch(a.data, b.data, diff.data, width, height, { threshold: 0.1 });
  fs.writeFileSync(diffP, PNG.sync.write(diff));
  process.stdout.write(JSON.stringify({ mismatch: n, total: width * height }));
} catch (e) {
  process.stdout.write(JSON.stringify({ error: String(e && e.message || e) }));
}
"""


async def pixel_diff(pdir: str, figma_norm: str, sim_norm: str, diff_out: str) -> dict:
    """Run pixelmatch (Node) on the two equal-size normalized PNGs, writing a
    highlighted diff image. Returns {score, mismatch, total, diff_path} or
    {error}. Resolution of pixelmatch/pngjs is from the project's node_modules."""
    tmp_js = str(Path(pdir) / ".fimaop" / "diff.js")
    Path(tmp_js).parent.mkdir(parents=True, exist_ok=True)
    Path(tmp_js).write_text(_DIFF_JS)
    rc, out = await _run(["node", tmp_js, figma_norm, sim_norm, diff_out], cwd=pdir, timeout=120)
    if rc != 0:
        return {"error": out[:300] or f"node exited {rc}"}
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return {"error": (out or "no diff output")[:300]}
    if data.get("error"):
        return {"error": data["error"]}
    total = int(data.get("total") or 0)
    mismatch = int(data.get("mismatch") or 0)
    score = max(0, round(100 * (1 - (mismatch / total)))) if total else 0
    return {"score": score, "mismatch": mismatch, "total": total, "diff_path": diff_out}


async def render_and_diff(pdir: str, udid: str, screen_name: str, figma_path: str,
                          *, app_id: str | None = None) -> dict:
    """Select the screen (Fast Refresh) -> wait ready -> screenshot -> normalize ->
    pixel diff. Returns {ok, score, sim_png, diff_png, error?}.

    Readiness + capture use Maestro (assertVisible the ready testID, then
    takeScreenshot) when the binary + app id are available — the flake-free path;
    otherwise the log-marker wait + simctl screenshot. The pixelmatch differ
    (highlighted overlay) is preferred, with a Pillow score fallback.
    """
    work = Path(pdir) / ".fimaop"
    work.mkdir(parents=True, exist_ok=True)
    select_screen(pdir, screen_name)

    sim_raw = str(work / f"{_slug(screen_name)}.png")
    captured = False
    if app_id and maestro_available():
        base = str(work / f"{_slug(screen_name)}-shot")
        if await _maestro_capture(udid, app_id, "fimaop-ready", base):
            try:
                shutil.move(base + ".png", sim_raw)
            except Exception:  # noqa: BLE001
                sim_raw = base + ".png"
            captured = True
    if not captured:
        await wait_ready(screen_name, udid)
        ok, log_out = await screenshot(sim_raw)
        if not ok:
            return {"ok": False, "error": f"screenshot failed: {log_out[:200]}"}

    sim_norm = str(work / f"{_slug(screen_name)}-norm.png")
    fig_norm = str(work / f"{_slug(screen_name)}-figma.png")
    if _normalize(sim_raw, figma_path, sim_norm, fig_norm) is None:
        return {"ok": False, "error": "could not normalize images for diff"}

    diff_out = str(work / f"{_slug(screen_name)}-diff.png")
    pd = await pixel_diff(pdir, fig_norm, sim_norm, diff_out)
    if "error" in pd:
        # Fallback: objective Pillow diff (no highlighted diff image).
        try:
            from workers import fima_op
            score = fima_op.pixel_diff_score(Path(sim_norm).read_bytes(), Path(fig_norm).read_bytes())["score"]
            return {"ok": True, "score": score, "sim_png": sim_raw, "diff_png": None,
                    "note": "pixelmatch unavailable; used Pillow diff"}
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": pd["error"]}
    return {"ok": True, "score": pd["score"], "sim_png": sim_raw, "diff_png": diff_out}


def _slug(name: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", (name or "screen").lower()).strip("-") or "screen"
