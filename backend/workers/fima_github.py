"""
EluInstnt — FIMA GitHub (via the local `gh` CLI)
==================================================
"Save to repo" for FIMA's generated projects. This is a personal desktop app, so
instead of shipping an OAuth client we reuse the ``gh`` CLI that's already
installed and signed in on the machine (same idea as the Convinea engine reusing
the ``claude`` CLI). ``gh`` owns auth; we just drive repo creation, and ``git``
does the commits and push.

What it does
------------
- ``status()``            - is gh installed + signed in, and as who.
- ``create_and_push()``   - first export: git init, secret-scan, ordered atomic
                            commits, create the repo, push to main, tag v0.1.0.
- ``save_again()``        - later iterations: commit changes on a feature branch,
                            push, and open a PR so the change is reviewable.

Safety: a secret scan runs over the exact set of files git would commit (after
``git add``), and the push is aborted if a high-confidence secret is found. .env
is force-added to .gitignore so real environment files never get committed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Optional

log = logging.getLogger("eluinstnt.fima_github")

GH_BIN = "gh"
GIT_BIN = "git"
CMD_TIMEOUT = 120.0

# High-confidence secret patterns. Kept tight to avoid false positives on
# placeholder .env.example files (which use obvious dummy values).
_SECRET_PATTERNS = [
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("GitHub fine-grained PAT", re.compile(r"github_pat_[A-Za-z0-9_]{60,}")),
    ("OpenAI key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9-]{20,}")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Google API key", re.compile(r"AIza[0-9A-Za-z\-_]{35}")),
    ("Private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("Slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
]

_IGNORE_DIRS = {"node_modules", ".git", ".next", "dist", "build", "__pycache__", ".venv", "venv"}

# Ordered commit groups: each tracked file is assigned to the first matching
# category, and non-empty categories are committed in this order (conventional
# messages), so history reads config -> db -> backend -> frontend -> admin -> docs.
_COMMIT_ORDER = [
    ("config", "chore: project config and tooling"),
    ("db", "chore: add database schema, migrations, and seed"),
    ("backend", "feat: backend API"),
    ("frontend", "feat: frontend UI"),
    ("admin", "feat: dynamic admin panel"),
    ("docs", "docs: add README and project docs"),
    ("other", "feat: scaffold project files"),
]


def gh_available() -> bool:
    return shutil.which(GH_BIN) is not None


# =========================================================================== #
# Subprocess helpers
# =========================================================================== #
async def _run(bin_: str, args: list[str], cwd: Optional[str] = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        bin_, *args, cwd=cwd,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=os.environ.copy(),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=CMD_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise RuntimeError(f"`{bin_} {args[0] if args else ''}` timed out.")
    return proc.returncode, out.decode("utf-8", "ignore").strip(), err.decode("utf-8", "ignore").strip()


async def _git(args: list[str], cwd: str) -> tuple[int, str, str]:
    return await _run(GIT_BIN, args, cwd)


async def _gh(args: list[str], cwd: Optional[str] = None) -> tuple[int, str, str]:
    return await _run(GH_BIN, args, cwd)


# =========================================================================== #
# Status
# =========================================================================== #
async def status() -> dict:
    """Whether gh is installed and signed in, and the logged-in user."""
    if not gh_available():
        return {"gh_available": False, "connected": False, "user": None,
                "error": "The GitHub CLI (gh) isn't installed. Install it from cli.github.com."}
    try:
        rc, out, err = await _gh(["api", "user", "--jq", ".login"])
    except RuntimeError as e:
        return {"gh_available": True, "connected": False, "user": None, "error": str(e)}
    if rc == 0 and out:
        return {"gh_available": True, "connected": True, "user": out, "error": None}
    return {
        "gh_available": True, "connected": False, "user": None,
        "error": "gh is installed but not signed in. Run `gh auth login` in a terminal.",
    }


async def _identity() -> tuple[str, str]:
    """(name, email) for git authorship, from the signed-in gh user."""
    name, email = "FIMA", "fima@users.noreply.github.com"
    try:
        rc, out, _ = await _gh(["api", "user", "--jq", ".login"])
        if rc == 0 and out:
            name = out
            email = f"{out}@users.noreply.github.com"
        rc2, out2, _ = await _gh(["api", "user", "--jq", ".email // empty"])
        if rc2 == 0 and out2 and "@" in out2:
            email = out2
    except RuntimeError:
        pass
    return name, email


# =========================================================================== #
# Secret hygiene
# =========================================================================== #
def _ensure_env_ignored(directory: Path) -> None:
    """Guarantee .env (and common variants) are gitignored so real env files are
    never committed; create/append .gitignore as needed."""
    gi = directory / ".gitignore"
    needed = [".env", ".env.local", ".env.*.local", "*.key", "*.pem"]
    existing = gi.read_text(encoding="utf-8", errors="ignore") if gi.exists() else ""
    missing = [n for n in needed if n not in existing.splitlines()]
    if missing:
        block = ("\n" if existing and not existing.endswith("\n") else "") + \
                "\n# FIMA: never commit secrets\n" + "\n".join(missing) + "\n"
        gi.write_text(existing + block, encoding="utf-8")


def _scan_files_for_secrets(directory: Path, rel_files: list[str]) -> list[dict]:
    """Scan the given (to-be-committed) files for high-confidence secrets. Skips
    *.example files (placeholders are expected there)."""
    findings: list[dict] = []
    for rel in rel_files:
        if rel.endswith(".example") or rel.endswith(".env.example"):
            continue
        full = directory / rel
        try:
            if full.stat().st_size > 1_000_000:
                continue
            text = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pat in _SECRET_PATTERNS:
            if pat.search(text):
                findings.append({"file": rel, "type": label})
                break
    return findings


# =========================================================================== #
# Commit grouping
# =========================================================================== #
def _categorize(path: str) -> str:
    pl = path.lower()
    base = pl.rsplit("/", 1)[-1]
    if base.startswith("readme") or pl.startswith("docs/") or "/docs/" in pl:
        return "docs"
    if ("prisma/" in pl or pl.startswith("prisma") or "migrations/" in pl
            or base.endswith(".sql") or base == "models.py" or "fixtures" in pl
            or base.startswith("seed") or "/seed" in pl):
        return "db"
    if "admin" in pl:
        return "admin"
    config_names = {
        ".gitignore", ".dockerignore", ".env.example", "package.json",
        "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "tsconfig.json",
        "components.json", "docker-compose.yml", "docker-compose.yaml",
        "requirements.txt", "pyproject.toml", "manage.py", "dockerfile",
    }
    if (base in config_names or base.endswith(".env.example") or base == "dockerfile"
            or ".config." in base or "config" in base and base.endswith((".js", ".ts", ".mjs", ".cjs"))):
        return "config"
    if pl.startswith("backend/") or "/backend/" in pl or pl.startswith("server/") or pl.startswith("api/"):
        return "backend"
    if (pl.startswith(("frontend/", "app/", "src/", "components/", "pages/", "public/", "styles/"))
            or "/frontend/" in pl):
        return "frontend"
    return "other"


async def _commit_group(directory: str, files: list[str], message: str, name: str, email: str) -> bool:
    """Stage + commit a group of files with the given identity. Returns True if a
    commit was made."""
    if not files:
        return False
    # Add in chunks to stay well under arg limits on big projects.
    for i in range(0, len(files), 200):
        rc, _, err = await _git(["add", "--", *files[i:i + 200]], directory)
        if rc != 0:
            raise RuntimeError(f"git add failed: {err}")
    rc, _, err = await _git(
        ["-c", f"user.name={name}", "-c", f"user.email={email}",
         "commit", "-m", message], directory,
    )
    if rc != 0 and "nothing to commit" not in (err or "").lower():
        raise RuntimeError(f"git commit failed: {err}")
    return rc == 0


# =========================================================================== #
# First export: init -> ordered commits -> create repo -> push -> tag
# =========================================================================== #
async def create_and_push(*, directory: str, name: str, description: str = "", private: bool = True) -> dict:
    st = await status()
    if not st["connected"]:
        raise RuntimeError(st.get("error") or "GitHub (gh) is not connected.")

    d = Path(directory)
    if not d.is_dir():
        raise RuntimeError("Project folder is missing; generate the project first.")

    _ensure_env_ignored(d)
    user_name, user_email = await _identity()

    # init (idempotent)
    if not (d / ".git").is_dir():
        rc, _, err = await _git(["init", "-b", "main"], directory)
        if rc != 0:
            raise RuntimeError(f"git init failed: {err}")

    # Stage everything once to enumerate + secret-scan the exact commit set.
    rc, _, err = await _git(["add", "-A"], directory)
    if rc != 0:
        raise RuntimeError(f"git add failed: {err}")
    rc, staged, _ = await _git(["diff", "--cached", "--name-only"], directory)
    files = [f for f in staged.splitlines() if f.strip()]
    if not files:
        raise RuntimeError("There are no files to commit.")

    findings = _scan_files_for_secrets(d, files)
    if findings:
        await _git(["reset", "-q"], directory)
        detail = ", ".join(f"{x['type']} in {x['file']}" for x in findings[:5])
        raise RuntimeError(f"Refusing to push: possible secret(s) detected ({detail}). Move them to .env (gitignored) and retry.")

    # Re-stage in ordered groups for a clean, atomic history.
    await _git(["reset", "-q"], directory)
    groups: dict[str, list[str]] = {}
    for f in files:
        groups.setdefault(_categorize(f), []).append(f)
    made_any = False
    for cat, msg in _COMMIT_ORDER:
        if await _commit_group(directory, groups.get(cat, []), msg, user_name, user_email):
            made_any = True
    if not made_any:
        raise RuntimeError("Nothing was committed.")

    # Create the repo from this directory and push the branch we just built.
    args = ["repo", "create", name, "--source", ".", "--remote", "origin", "--push",
            "--private" if private else "--public"]
    if description:
        args += ["--description", description]
    rc, out, err = await _gh(args, cwd=directory)
    if rc != 0:
        raise RuntimeError(f"Creating the GitHub repo failed: {err or out}")

    # Resolve the repo URL + tag a baseline.
    rc, repo_url, _ = await _gh(["repo", "view", "--json", "url", "--jq", ".url"], cwd=directory)
    repo_url = repo_url if rc == 0 and repo_url else (out.splitlines()[0] if out else "")
    await _git(["tag", "v0.1.0"], directory)
    await _git(["push", "origin", "v0.1.0"], directory)
    rc, commit, _ = await _git(["rev-parse", "--short", "HEAD"], directory)

    return {
        "repo_url": repo_url.strip(),
        "branch": "main",
        "last_commit": commit.strip() if rc == 0 else None,
        "tag": "v0.1.0",
        "pr_url": None,
    }


# =========================================================================== #
# Later iterations: feature branch -> commit -> push -> open PR
# =========================================================================== #
async def save_again(*, directory: str, message: str = "chore: update from FIMA") -> dict:
    st = await status()
    if not st["connected"]:
        raise RuntimeError(st.get("error") or "GitHub (gh) is not connected.")
    d = Path(directory)
    if not (d / ".git").is_dir():
        raise RuntimeError("This project hasn't been pushed yet. Use Save to repo to create it first.")

    _ensure_env_ignored(d)
    user_name, user_email = await _identity()

    # Anything to commit?
    rc, st_out, _ = await _git(["status", "--porcelain"], directory)
    if rc == 0 and not st_out.strip():
        return {"repo_url": None, "branch": None, "last_commit": None, "pr_url": None, "no_changes": True}

    # Number the update branch by existing commit count for a stable, unique name.
    rc, count, _ = await _git(["rev-list", "--count", "HEAD"], directory)
    n = count.strip() if rc == 0 and count.strip().isdigit() else "1"
    branch = f"fima/update-{n}"
    await _git(["checkout", "-B", branch], directory)

    rc, _, err = await _git(["add", "-A"], directory)
    if rc != 0:
        raise RuntimeError(f"git add failed: {err}")
    rc, staged, _ = await _git(["diff", "--cached", "--name-only"], directory)
    files = [f for f in staged.splitlines() if f.strip()]
    findings = _scan_files_for_secrets(d, files)
    if findings:
        await _git(["reset", "-q"], directory)
        detail = ", ".join(f"{x['type']} in {x['file']}" for x in findings[:5])
        raise RuntimeError(f"Refusing to push: possible secret(s) detected ({detail}).")

    rc, _, err = await _git(
        ["-c", f"user.name={user_name}", "-c", f"user.email={user_email}", "commit", "-m", message],
        directory,
    )
    if rc != 0:
        raise RuntimeError(f"git commit failed: {err}")

    rc, _, err = await _git(["push", "-u", "origin", branch], directory)
    if rc != 0:
        raise RuntimeError(f"git push failed: {err}")

    pr_url = None
    rc, out, err = await _gh(["pr", "create", "--fill", "--base", "main", "--head", branch], cwd=directory)
    if rc == 0 and out:
        pr_url = out.splitlines()[-1].strip()

    rc, repo_url, _ = await _gh(["repo", "view", "--json", "url", "--jq", ".url"], cwd=directory)
    rc2, commit, _ = await _git(["rev-parse", "--short", "HEAD"], directory)
    return {
        "repo_url": repo_url.strip() if rc == 0 else None,
        "branch": branch,
        "last_commit": commit.strip() if rc2 == 0 else None,
        "pr_url": pr_url,
        "no_changes": False,
    }
