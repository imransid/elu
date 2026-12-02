"""
EluInstnt — FIMA headless renderer
====================================
Renders FIMA's generated HTML in a headless Chromium and screenshots it, so the
agent can *see its own work* and critique it (the self-screenshot loop that makes
the chat behave like the Claude design tool: edit -> screenshot -> fix).

Safety: the HTML is model-generated, so the page runs fully offline. We abort
every network request (it should be self-contained anyway), give it no extra
permissions, and tear the browser down after each shot. Playwright + Chromium
are already installed for the scraper, so there's no new dependency.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

log = logging.getLogger("eluinstnt.fima_render")

# Viewport presets the UI can ask for. Desktop matches the Claude-design preview;
# mobile is for "check it responsive".
VIEWPORTS = {
    "desktop": (1280, 800),
    "tablet": (834, 1112),
    "mobile": (390, 844),
}

RENDER_TIMEOUT_MS = 15_000


async def screenshot_html(
    html: str,
    *,
    viewport: str = "desktop",
    full_page: bool = True,
    block_remote: bool = True,
    width: int | None = None,
    scale: int = 1,
) -> bytes:
    """Render ``html`` in headless Chromium and return a PNG screenshot.

    ``block_remote=True`` (default) aborts every network request - correct for
    FIMA's own self-contained output (the chat self-screenshot loop). Set it False
    when capturing a REFERENCE render of imported HTML, so the page's external
    CSS/fonts/images can load and the screenshot reflects the real design instead
    of a broken, asset-less render.

    Raises RuntimeError with an actionable message if Chromium can't launch or
    the render times out, so the agent can report it instead of crashing.
    """
    from playwright.async_api import async_playwright

    w, h = VIEWPORTS.get(viewport, VIEWPORTS["desktop"])
    if width:  # render at an exact width (e.g. the Figma frame width, for a fair diff)
        w = max(320, min(int(width), 2000))

    try:
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    "Couldn't launch the headless browser for screenshots. Run "
                    "`python -m playwright install chromium` in the backend venv."
                ) from e
            try:
                page = await browser.new_page(
                    viewport={"width": w, "height": h},
                    # Match the Figma export DPR (2x) for a fair pixel diff: rendering
                    # at 1x and upscaling to a 2x ground truth blurs every edge and
                    # depresses the score for a measurement reason, not a design one.
                    device_scale_factor=max(1, min(int(scale), 3)),
                )
                if block_remote:
                    # Self-contained pages need nothing external; block anything that
                    # tries to phone home (and keep renders fast / deterministic).
                    async def _block(route):
                        url = route.request.url
                        if url.startswith("data:") or url.startswith("about:"):
                            await route.continue_()
                        else:
                            await route.abort()

                    await page.route("**/*", _block)
                try:
                    await page.set_content(
                        html or "<!doctype html><html><body></body></html>",
                        wait_until="load",
                        timeout=RENDER_TIMEOUT_MS,
                    )
                except Exception:  # noqa: BLE001
                    # With remote assets allowed, a slow/hanging resource can keep
                    # the load event from firing. Screenshot what rendered anyway
                    # rather than failing the whole import.
                    if block_remote:
                        raise
                # Wait for web fonts to actually load before shooting — a substituted
                # fallback font has different metrics and reflows text, a large false
                # diff. document.fonts.ready resolves once all @font-face are ready.
                try:
                    await page.evaluate("document.fonts && document.fonts.ready")
                except Exception:  # noqa: BLE001 — best-effort; never block the shot
                    pass
                # Let fonts/layout (and any remote assets) settle.
                await page.wait_for_timeout(900 if not block_remote else 600)
                return await page.screenshot(full_page=full_page, type="png")
            finally:
                await browser.close()
    except RuntimeError:
        raise
    except asyncio.TimeoutError as e:
        raise RuntimeError("The design took too long to render for a screenshot.") from e
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Screenshot render failed: {e}") from e


async def screenshot_artboard(
    html: str,
    *,
    scale: int = 2,
    width: int = 1440,
    block_remote: bool = True,
) -> bytes:
    """Full-page PNG of an assembled artboard at ``scale`` device pixels (2 =
    retina). Reuses the same headless Chromium / network policy as the
    self-screenshot loop; only the device scale and page width differ. The
    artboard's own ``body`` background (#ECECEC) is captured as-is.
    """
    from playwright.async_api import async_playwright

    try:
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    "Couldn't launch the headless browser for the PNG export. Run "
                    "`python -m playwright install chromium` in the backend venv."
                ) from e
            try:
                page = await browser.new_page(
                    viewport={"width": width, "height": 900},
                    device_scale_factor=scale,
                )
                if block_remote:
                    async def _block(route):
                        url = route.request.url
                        if url.startswith("data:") or url.startswith("about:"):
                            await route.continue_()
                        else:
                            await route.abort()

                    await page.route("**/*", _block)
                await page.set_content(
                    html or "<!doctype html><html><body></body></html>",
                    wait_until="load",
                    timeout=RENDER_TIMEOUT_MS,
                )
                await page.wait_for_timeout(600)
                return await page.screenshot(full_page=True, type="png")
            finally:
                await browser.close()
    except RuntimeError:
        raise
    except asyncio.TimeoutError as e:
        raise RuntimeError("The design took too long to render for the PNG export.") from e
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"PNG export render failed: {e}") from e


async def screenshot_frames(
    html: str,
    *,
    scale: int = 2,
    width: int = 1440,
    block_remote: bool = True,
    frame_selector: str = ".frame",
) -> list[tuple[str, bytes]]:
    """Render the artboard once, then capture each ``.frame`` (one per screen) as
    its own PNG at ``scale`` device pixels. Returns ``[(name, png_bytes), ...]`` in
    document order, where ``name`` is the frame's ``<figcaption>`` text.

    Each frame is clipped to its device element (``.phone`` / ``.page``) so the
    crop is the screen itself, not the caption chrome; element screenshots also
    capture a frame taller than the viewport. A frame with zero size is skipped
    (per the export contract) so one bad screen never breaks the whole zip.
    """
    from playwright.async_api import async_playwright

    shots: list[tuple[str, bytes]] = []
    try:
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    "Couldn't launch the headless browser for the PNG export. Run "
                    "`python -m playwright install chromium` in the backend venv."
                ) from e
            try:
                page = await browser.new_page(
                    viewport={"width": width, "height": 1000},
                    device_scale_factor=scale,
                )
                if block_remote:
                    async def _block(route):
                        url = route.request.url
                        if url.startswith("data:") or url.startswith("about:"):
                            await route.continue_()
                        else:
                            await route.abort()

                    await page.route("**/*", _block)
                await page.set_content(
                    html or "<!doctype html><html><body></body></html>",
                    wait_until="load",
                    timeout=RENDER_TIMEOUT_MS,
                )
                await page.wait_for_timeout(600)

                frames = await page.query_selector_all(frame_selector)
                for idx, frame in enumerate(frames):
                    try:
                        cap = await frame.query_selector("figcaption")
                        name = (await cap.inner_text()).strip() if cap else ""
                        if not name:
                            name = f"screen-{idx + 1}"
                        # Clip to the device element for a clean crop; fall back to
                        # the whole frame if the assembly markup ever changes.
                        target = await frame.query_selector(".phone, .page") or frame
                        box = await target.bounding_box()
                        if not box or box["width"] < 1 or box["height"] < 1:
                            continue  # zero-size frame: skip and keep going
                        shots.append((name, await target.screenshot(type="png")))
                    except Exception as e:  # noqa: BLE001 — one bad frame must not kill the export
                        log.warning("[fima_render] frame %d export skipped: %s", idx, e)
                        continue
                return shots
            finally:
                await browser.close()
    except RuntimeError:
        raise
    except asyncio.TimeoutError as e:
        raise RuntimeError("The design took too long to render for the PNG export.") from e
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"PNG export render failed: {e}") from e


async def screenshot_file(
    file_path: str,
    *,
    viewport: str = "desktop",
    full_page: bool = True,
    timeout_ms: int = 20_000,
) -> tuple[bytes, str]:
    """Render a LOCAL html file (from an extracted zip sandbox) so its relative
    assets - css/js/images/fonts - load, and return ``(png, rendered_html)``.

    Only the file's own folder (file:// and data:) is allowed; every remote
    request is blocked, so an imported page can't phone home during the render.
    """
    from playwright.async_api import async_playwright

    w, h = VIEWPORTS.get(viewport, VIEWPORTS["desktop"])
    file_url = Path(file_path).resolve().as_uri()
    try:
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    "Couldn't launch the headless browser. Run "
                    "`python -m playwright install chromium` in the backend venv."
                ) from e
            try:
                page = await browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)

                async def _local_only(route):
                    u = route.request.url
                    if u.startswith("file:") or u.startswith("data:") or u.startswith("about:"):
                        await route.continue_()
                    else:
                        await route.abort()

                await page.route("**/*", _local_only)
                await page.goto(file_url, wait_until="load", timeout=timeout_ms)
                await page.wait_for_timeout(700)
                html = await page.content()
                png = await page.screenshot(full_page=full_page, type="png")
                return png, html
            finally:
                await browser.close()
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Couldn't render the page from the zip: {e}") from e


async def screenshot_url(
    url: str,
    *,
    viewport: str = "desktop",
    full_page: bool = True,
    timeout_ms: int = 30_000,
) -> tuple[bytes, str]:
    """Load a LIVE url in headless Chromium and return ``(png, rendered_html)``.

    Unlike :func:`screenshot_html`, this lets the page load its own resources
    (it's the user importing a real page), then captures the post-render DOM and
    a screenshot so the importer can rebuild from the rendered result. Raises
    RuntimeError with a friendly message on a bad URL or timeout.
    """
    from playwright.async_api import async_playwright

    if not (url.startswith("http://") or url.startswith("https://")):
        raise RuntimeError("Enter a full URL starting with http:// or https://")

    w, h = VIEWPORTS.get(viewport, VIEWPORTS["desktop"])
    try:
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(
                    "Couldn't launch the headless browser. Run "
                    "`python -m playwright install chromium` in the backend venv."
                ) from e
            try:
                page = await browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
                try:
                    await page.goto(url, wait_until="networkidle", timeout=timeout_ms)
                except Exception:  # noqa: BLE001 — networkidle can be flaky; fall back to DOM load
                    await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                await page.wait_for_timeout(900)
                html = await page.content()
                png = await page.screenshot(full_page=full_page, type="png")
                return png, html
            finally:
                await browser.close()
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Couldn't load that URL: {e}") from e
