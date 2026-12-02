"""
EluInstnt — FIMA ZIP import (safe extraction + detection)
===========================================================
ZIPs are an attack surface, so extraction is hardened FIRST and nothing is ever
executed - FIMA only reads files. Guards (all enforced before any content is read
downstream):

  * size caps      - reject an oversized archive or oversized total/per-file
                     UNCOMPRESSED output (never trust the declared size; we read
                     each entry through a hard cap so a zip bomb can't expand).
  * zip-slip       - every entry path is resolved and confirmed to stay INSIDE the
                     sandbox; ".." / absolute paths / escaping symlinks are blocked.
  * symlinks       - dropped (never written or followed).
  * type allowlist - only web/design/source files are kept; everything else is
                     dropped (and reported), junk dirs are skipped entirely.

``extract_zip`` returns the kept + dropped files or a plain-language error; on any
hard violation it aborts WITHOUT a partial import. ``classify`` then inspects the
sanitized tree to decide how to route it into the import pipeline.
"""

from __future__ import annotations

import io
import logging
import os
import stat
import zipfile
from pathlib import Path

log = logging.getLogger("eluinstnt.fima_zip")

# Limits.
MAX_ZIP_BYTES = 60 * 1024 * 1024            # compressed archive
MAX_TOTAL_UNCOMPRESSED = 250 * 1024 * 1024  # everything extracted
MAX_FILE_UNCOMPRESSED = 40 * 1024 * 1024    # any single entry
MAX_ENTRIES = 8000

# Keep only web/design/source files; drop the rest (reported to the user).
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".svg"}
FONT_EXTS = {".woff", ".woff2", ".ttf", ".otf", ".eot"}
CODE_EXTS = {
    ".html", ".htm", ".css", ".scss", ".less", ".js", ".jsx", ".ts", ".tsx",
    ".mjs", ".cjs", ".json", ".md", ".txt", ".vue", ".astro",
}
DOC_EXTS = {".pdf"}
ALLOWED_EXTS = IMAGE_EXTS | FONT_EXTS | CODE_EXTS | DOC_EXTS
HTML_EXTS = {".html", ".htm"}

# Directories and junk files we never extract.
SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", "dist", "build", ".next", ".cache",
    "coverage", ".turbo", "vendor", ".idea", ".vscode", ".svn", "venv", ".venv",
}
JUNK_NAMES = {".ds_store", "thumbs.db"}


class ZipImportError(RuntimeError):
    """A safety violation that aborts the whole import (plain-language message)."""


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _bad_path(name: str) -> bool:
    n = name.replace("\\", "/")
    if n.startswith("/") or ".." in n.split("/"):
        return True
    # Windows drive / UNC absolute paths.
    if len(n) >= 2 and n[1] == ":":
        return True
    return False


def extract_zip(data: bytes, dest: Path) -> dict:
    """Safely extract ``data`` into ``dest``. Returns
    ``{ok, files, dropped, error}``. ``files``/``dropped`` are relative posix paths.
    On a hard violation, ``ok=False`` and ``error`` explains it (and nothing usable
    is left for import)."""
    if len(data) > MAX_ZIP_BYTES:
        return {"ok": False, "error": "This zip is too large to import safely.", "files": [], "dropped": []}

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return {"ok": False, "error": "That file isn't a valid .zip archive.", "files": [], "dropped": []}

    dest = dest.resolve()
    kept: list[str] = []
    dropped: list[str] = []
    total = 0
    try:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            return {"ok": False, "error": "This archive has too many files to import safely.", "files": [], "dropped": []}

        for info in infos:
            name = info.filename
            if not name or name.endswith("/"):
                continue  # directory entry
            # Zip-slip: reject ".."/absolute paths and confirm the resolved target
            # stays inside the sandbox.
            if _bad_path(name):
                return {"ok": False, "error": "This archive has unsafe file paths and was blocked.", "files": [], "dropped": []}
            target = (dest / name).resolve()
            try:
                target.relative_to(dest)
            except ValueError:
                return {"ok": False, "error": "This archive tries to write outside its folder and was blocked.", "files": [], "dropped": []}

            # Symlinks: never write or follow.
            if _is_symlink(info):
                dropped.append(name)
                continue

            parts = {p.lower() for p in Path(name).parts}
            if parts & SKIP_DIRS or Path(name).name.lower() in JUNK_NAMES:
                dropped.append(name)
                continue

            ext = os.path.splitext(name)[1].lower()
            if ext not in ALLOWED_EXTS:
                dropped.append(name)
                continue

            # Read through a hard cap so a tiny entry can't expand into a bomb
            # (never trust info.file_size). f.read(N) yields at most N decompressed bytes.
            try:
                with zf.open(info) as f:
                    chunk = f.read(MAX_FILE_UNCOMPRESSED + 1)
            except Exception:  # noqa: BLE001 — corrupt entry
                dropped.append(name)
                continue
            if len(chunk) > MAX_FILE_UNCOMPRESSED:
                return {"ok": False, "error": "This zip expands too large to import safely.", "files": [], "dropped": []}
            total += len(chunk)
            if total > MAX_TOTAL_UNCOMPRESSED:
                return {"ok": False, "error": "This zip expands too large to import safely.", "files": [], "dropped": []}

            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(chunk)
            kept.append(Path(name).as_posix())
    finally:
        zf.close()

    if not kept:
        return {"ok": False, "error": "Nothing importable was found in that zip (no web, design, or source files).", "files": [], "dropped": dropped}
    return {"ok": True, "error": None, "files": sorted(kept), "dropped": sorted(dropped)}


# =========================================================================== #
# Classification
# =========================================================================== #
def _pick_entry_html(htmls: list[str]) -> str | None:
    """Prefer a root index.html, then the shallowest index.html, then the
    shallowest html overall."""
    if not htmls:
        return None
    roots = [h for h in htmls if h.lower() == "index.html"]
    if roots:
        return roots[0]
    indexes = sorted([h for h in htmls if h.lower().endswith("/index.html")], key=lambda p: p.count("/"))
    if indexes:
        return indexes[0]
    return sorted(htmls, key=lambda p: (p.count("/"), len(p)))[0]


def classify(files: list[str]) -> dict:
    """Decide what the (sanitized) tree is and how to route it.

    Returns a dict with ``kind`` plus one of ``entry`` (html), ``images``, or
    ``source_files``, and ``pages`` (all html) for the multi-page note.
    """
    lower = [f.lower() for f in files]
    htmls = [f for f in files if os.path.splitext(f)[1].lower() in HTML_EXTS]
    images = [f for f in files if os.path.splitext(f)[1].lower() in IMAGE_EXTS]
    has_pkg = any(os.path.basename(l) == "package.json" for l in lower)

    if htmls:
        kind = "frontend_static" if has_pkg else "static_site"
        human = "frontend project (static entry)" if has_pkg else "static site"
        return {"kind": kind, "human": human, "entry": _pick_entry_html(htmls), "pages": htmls}
    if has_pkg:
        src = [f for f in files if os.path.splitext(f)[1].lower() in CODE_EXTS]
        return {"kind": "frontend_project", "human": "frontend project (source)", "source_files": src, "pages": []}
    if images:
        # Mostly assets/design export: the importer picks the largest image as the
        # reference and rebuilds from it.
        return {"kind": "design_export", "human": "design export", "images": images, "pages": []}
    # Mixed/unknown: fall back to source text reconstruction.
    src = [f for f in files if os.path.splitext(f)[1].lower() in CODE_EXTS]
    return {"kind": "unknown", "human": "files", "source_files": src, "pages": []}
