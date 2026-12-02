"""
EluInstnt — FIMA input file store
===================================
FIMA inputs (screenshots, HTML/CSS, other files) live on disk and are
referenced by a relative path in ``fima_inputs.file_path`` — same "blobs on
disk, paths in the DB" split as the conversations store.

Where files live
-----------------
  1. ``ELU_USERDATA_DIR`` env (packaged builds) → ``<userData>/fima``; else
  2. ``backend/data/fima`` (dev).

Layout: ``<root>/<run_id>/<uuid>.<ext>``. The DB stores the path relative to
the root. Text-extractable files (html/css/js/json/md/txt/...) also get their
decoded text stored in ``fima_inputs.content`` for prompt assembly later.
"""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from typing import Optional

log = logging.getLogger("eluinstnt.fima_store")

IMAGE_MIMES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/heic": "heic",
}

# Extensions we treat as text and extract into `content` for the prompt.
TEXT_EXTS = {
    ".html", ".htm", ".css", ".scss", ".less", ".js", ".jsx", ".ts", ".tsx",
    ".json", ".md", ".txt", ".svg", ".vue", ".astro",
}

# Per-file ceilings. Images can be large; extracted text is capped so one huge
# file can't blow the prompt budget (the caller can still warn the user).
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_TEXT_CHARS = 60_000


def _root() -> Path:
    base = os.getenv("ELU_USERDATA_DIR", "").strip()
    root = (Path(base) / "fima") if base else (Path(__file__).resolve().parent.parent / "data" / "fima")
    root.mkdir(parents=True, exist_ok=True)
    return root


def root() -> str:
    """Absolute path of the FIMA file root (for ``claude --add-dir`` later)."""
    return str(_root())


def is_image(mime: Optional[str]) -> bool:
    return (mime or "").lower() in IMAGE_MIMES


def _ext_for(filename: str, mime: Optional[str]) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext:
        return ext.lstrip(".")
    return IMAGE_MIMES.get((mime or "").lower(), "bin")


def classify(filename: str, mime: Optional[str]) -> str:
    """Return 'image' | 'text' | 'file'."""
    if is_image(mime):
        return "image"
    if os.path.splitext(filename or "")[1].lower() in TEXT_EXTS:
        return "text"
    return "file"


def extract_text(data: bytes) -> Optional[str]:
    """Decode bytes as UTF-8 text (capped). Returns None if it isn't text."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "\n… (truncated)"
    return text


def save_file(run_id: int, data: bytes, filename: str, mime: str) -> tuple[str, int]:
    """Write a file under ``<root>/<run_id>/<uuid>.<ext>``.

    Returns ``(relative_path, byte_size)`` for ``fima_inputs.file_path``.
    """
    ext = _ext_for(filename, mime)
    rel_dir = str(run_id)
    abs_dir = _root() / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    (abs_dir / name).write_bytes(data)
    return f"{rel_dir}/{name}", len(data)


def resolve_path(relative_path: str) -> Optional[Path]:
    """Map a stored relative path to an absolute path, guarding against
    traversal. Returns None if it escapes the root or the file is missing."""
    if not relative_path:
        return None
    root_p = _root().resolve()
    candidate = (root_p / relative_path).resolve()
    try:
        candidate.relative_to(root_p)
    except ValueError:
        log.warning("[fima] rejected path traversal: %s", relative_path)
        return None
    return candidate if candidate.is_file() else None


def delete_file(relative_path: str) -> None:
    p = resolve_path(relative_path)
    if p:
        try:
            p.unlink()
        except OSError as e:  # noqa: BLE001
            log.debug("[fima] could not delete %s: %s", relative_path, e)
