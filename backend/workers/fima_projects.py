"""
EluInstnt — FIMA OUTPUT (real, runnable projects from a finished design)
=========================================================================
Once a design is done, the user picks an OUTPUT format and FIMA scaffolds a real
project in that format on disk, via the Claude Code CLI (Opus) with file-writing
tools. Formats:

  * ``html``       - static HTML/CSS/JS, opens straight in a browser.
  * ``nextjs``     - Next.js (App Router) + TS + Tailwind + shadcn/ui, frontend only.
  * ``pro_nest``   - Next.js + NestJS + Prisma + PostgreSQL + Swagger + AdminJS.
  * ``pro_django`` - Next.js + Django REST + PostgreSQL + drf-spectacular + Django Admin.
  * ``figma``      - deferred (needs the html.to.design service); reported, not built.

Generation runs the CLI agentically in a per-project working directory: it writes
every file itself (no installs, no servers - that's left to the README). The
finished design HTML is handed in as the visual source of truth so the build
matches the design. Pushing to GitHub is handled separately by ``fima_github``.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import zipfile
from pathlib import Path
from typing import Optional

from db.connection import fetch_all, fetch_one, execute

log = logging.getLogger("eluinstnt.fima_projects")

# A full-stack "Complete Pro" scaffold is a lot of files; give the CLI real
# headroom. The frontend's polling doesn't time out (it just watches status).
BUILD_TIMEOUT = 1800.0

# Complete Pro stacks are far larger than one CLI turn can emit, so they build
# iteratively: scaffold -> audit what's missing against the spec -> continue,
# looping until complete (or these formats stall / hit the pass cap).
MULTIPASS_FORMATS = {"pro_nest", "pro_django"}
MAX_BUILD_PASSES = 4

# Dirs we never store, walk, or zip (build artifacts / deps / vcs).
_IGNORE_DIRS = {"node_modules", ".git", ".next", "dist", "build", "__pycache__", ".venv", "venv", ".turbo"}

VALID_FORMATS = ("html", "nextjs", "pro_nest", "pro_django", "figma")

_RUNNING: set[int] = set()
_TASKS: set[asyncio.Task] = set()


# =========================================================================== #
# Format specs — label, run/admin/docs metadata, and the build instructions
# injected into the generation prompt.
# =========================================================================== #
FORMATS: dict[str, dict] = {
    "html": {
        "label": "HTML",
        "stack": "Static HTML/CSS/JS",
        "run_cmd": "open index.html in a browser",
        "admin_url": None,
        "api_docs_url": None,
        "spec": (
            "Produce a static, production-ready site.\n"
            "- index.html plus an /assets folder (css, js, inline SVG icons).\n"
            "- Semantic, accessible, responsive. Design tokens as CSS variables.\n"
            "- No framework, no build step, no external resources: it must work when\n"
            "  index.html is opened directly in a browser.\n"
            "- Carry over the finished design's layout, type, color, and content 1:1.\n"
            "- README.md: what it is and how to view it."
        ),
    },
    "nextjs": {
        "label": "Next.js",
        "stack": "Next.js (App Router) + TypeScript + Tailwind + shadcn/ui",
        "run_cmd": "npm install && npm run dev",
        "admin_url": None,
        "api_docs_url": None,
        "spec": (
            "Produce a Next.js App Router app in TypeScript, frontend only (no backend/db).\n"
            "- Tailwind CSS configured; shadcn/ui for primitives (button, input, card, etc.).\n"
            "- Componentized; match the finished design 1:1. Real states: loading, empty, error.\n"
            "- SEO + metadata (app/layout.tsx metadata, per-route metadata where sensible).\n"
            "- Files: package.json (pinned deps), tsconfig.json, next.config, tailwind config,\n"
            "  app/ routes + components/, globals.css with design tokens, .env.example, README.\n"
            "- Do NOT run installs; just write correct files with pinned versions."
        ),
    },
    "pro_nest": {
        "label": "Complete Pro - Nest",
        "stack": "Next.js + NestJS (CQRS/DDD) + Prisma + PostgreSQL + Swagger + AdminJS",
        "run_cmd": None,
        "docker_cmd": "docker compose up",
        "local_cmds": [
            "cd backend && yarn install",
            "yarn prisma migrate dev && yarn prisma db seed",
            "yarn start:dev",
            "cd ../frontend && yarn install && yarn dev",
        ],
        "admin_url": "http://localhost:4000/admin (backend port, NOT the :3000 site)",
        "api_docs_url": "http://localhost:4000/api/docs",
        "frontend_url": "http://localhost:3000",
        "admin_login": "admin@example.com / admin12345",
        "ci": "GitHub Actions: ci.yml (lint, format, typecheck, prisma generate, tests on a postgres service, build) + cd.yml (multi-stage image to GHCR, prisma migrate deploy, env-gated deploy)",
        "spec": (
            "Produce a full-stack monorepo: /frontend and /backend, plus root docker-compose.yml,\n"
            "README.md, and .github/workflows. UNIVERSAL PRO PROMISE: nothing is hardcoded - every\n"
            "piece of content/config is a DB record, fully CRUD from the admin, and any model added\n"
            "later appears in the admin automatically.\n\n"
            "BACKEND - NestJS with CQRS (official @nestjs/cqrs) + clean/DDD layering. Per feature module:\n"
            "  domain/         entities, value objects, domain events\n"
            "  application/    commands/ + command handlers, queries/ + query handlers, events/\n"
            "  infrastructure/ Prisma repositories, mappers, external adapters\n"
            "  presentation/   thin controllers: validate -> dispatch command/query -> return\n"
            "  Controllers NEVER touch Prisma directly: writes go through Commands, reads through\n"
            "  Queries, on the CQRS bus; domain events handled by event handlers/sagas.\n"
            "  - Prisma + PostgreSQL: schema, an initial migration, and a seed script that seeds an\n"
            "    admin user (email admin@example.com, password admin12345) plus sample content.\n"
            "    Put the `prisma` CLI in devDependencies and `@prisma/client` in dependencies (never\n"
            "    list `prisma` in both, or `prisma generate` will fail). Set prisma.seed in package.json.\n"
            "  - Swagger/OpenAPI via @nestjs/swagger at /api/docs, every DTO documented.\n"
            "  - Validation: class-validator + class-transformer, global ValidationPipe (whitelist).\n"
            "  - Auth: JWT access + refresh, role-based guards (admin/user).\n"
            "  - Health checks via @nestjs/terminus at /health (db + app). Centralized config with\n"
            "    env validation (zod or Joi) that fails fast on missing env.\n"
            "  - Structured logging + a global exception filter + a standard error response shape.\n"
            "DYNAMIC ADMIN (required): AdminJS mounted at /admin, pointed at the Prisma models - auto\n"
            "  CRUD, search, filters, validation, file upload, role-based access; new models surface\n"
            "  automatically.\n"
            "PORTS: backend listens on PORT (default 4000); frontend on 3000. The admin panel and API\n"
            "  docs live on the BACKEND port (http://localhost:4000/admin and /api/docs), NOT the :3000\n"
            "  site - make this explicit in the README and in main.ts startup logs so it's unmistakable.\n"
            "FRONTEND - Next.js App Router + TS + Tailwind + shadcn/ui, pixel-matches the design,\n"
            "  consumes the Nest REST API (nothing hardcoded). Real loading/empty/error states, SEO.\n"
            "DOCKER (present but OPTIONAL): a multi-stage backend Dockerfile (build stage installs all\n"
            "  deps and builds to dist/, slim node:alpine production stage with prod deps only, non-root\n"
            "  user, HEALTHCHECK, runs node dist/main); docker-compose.yml for api + postgres (+ redis\n"
            "  if used). `docker compose up` runs the whole stack. The project MUST ALSO run with NO\n"
            "  Docker locally: yarn install -> yarn prisma migrate dev && yarn prisma db seed -> yarn\n"
            "  start:dev. The README documents BOTH paths.\n"
            "CI/CD (GitHub Actions, must be correct):\n"
            "  - .github/workflows/ci.yml on push + PR: checkout, setup Node, cache yarn, install\n"
            "    --frozen-lockfile, eslint + prettier --check + tsc --noEmit, prisma generate, unit +\n"
            "    e2e tests against a postgres service container (run migrations first), yarn build.\n"
            "  - .github/workflows/cd.yml on push to main / tag: build the multi-stage Docker image,\n"
            "    tag with sha + semver, push to GHCR, then a deploy job running prisma migrate deploy,\n"
            "    behind an environment with a required-reviewer gate and a concurrency guard. Secrets via\n"
            "    Actions secrets/OIDC, never in the repo. Add status badges to the README.\n"
            "Each app has its own .env.example (placeholders only) and a complete .gitignore.\n"
            "Write every file; do NOT run installs or migrations - the README documents those."
        ),
    },
    "pro_django": {
        "label": "Complete Pro - Django",
        "stack": "Next.js + Django REST microservices + per-service PostgreSQL + API gateway + Celery + Swagger",
        "run_cmd": None,
        "docker_cmd": "docker compose up",
        "local_cmds": [
            "cd services/<service> && pip install -r requirements.txt",
            "python manage.py migrate && python manage.py loaddata seed",
            "python manage.py runserver",
        ],
        "admin_url": "/admin/ (per service)",
        "api_docs_url": "/api/schema/swagger-ui/ (per service)",
        "gateway_url": "http://localhost:8080",
        "admin_login": "admin@example.com / admin12345",
        "service_map": "gateway -> auth-service, core-service, notification-service (each its own DB)",
        "ci": "GitHub Actions: ci.yml (per-service matrix: lint ruff+black, mypy, pytest on a postgres service, makemigrations --check, build image) + cd.yml (push each image to GHCR, migrate per service, env-gated deploy, path filters)",
        "spec": (
            "Produce a microservices system: /frontend, /services/<svc> per service, an /gateway,\n"
            "root docker-compose.yml, README.md, and .github/workflows. UNIVERSAL PRO PROMISE: nothing\n"
            "is hardcoded - every piece of content/config is a DB record, fully CRUD from the admin,\n"
            "and any model added later appears in the admin automatically.\n\n"
            "ARCHITECTURE (microservices is the default shape): multiple independent Django + DRF\n"
            "  services split by business capability. Minimum set, scaled to the project:\n"
            "    auth-service      users, auth, JWT issuing\n"
            "    core-service(s)   the project's main domain entities\n"
            "    notification-svc  email/SMS + async jobs\n"
            "  - DEFAULT = REST everywhere; each service exposes a DRF REST API with OpenAPI/Swagger via\n"
            "    drf-spectacular at /api/schema/swagger-ui/.\n"
            "  - DATABASE PER SERVICE: each service owns its OWN PostgreSQL database and NEVER shares a\n"
            "    DB or reaches into another service's tables - communicate only via APIs.\n"
            "  - API GATEWAY as the single entry point (Nginx, or Kong/Traefik): routing, JWT auth,\n"
            "    rate limiting, CORS. Clients hit the gateway, not services directly.\n"
            "  - Inter-service comms: sync = authenticated REST/HTTP between services; async = a broker\n"
            "    (RabbitMQ or Redis) + Celery for events/background work.\n"
            "  - Auth: JWT (SimpleJWT) issued by auth-service, verified at the gateway / each service.\n"
            "  - Each service: settings split (base/dev/prod), env-driven config, structured logging,\n"
            "    a health endpoint, isolated requirements + Dockerfile, migrations, and a seed/fixtures\n"
            "    file. Seed an admin superuser (admin@example.com / admin12345) + sample content.\n"
            "DYNAMIC ADMIN (required): each service ships the built-in Django Admin with EVERY model\n"
            "  registered (list_display, search_fields, list_filter, inlines) so everything is editable\n"
            "  and new models appear automatically.\n"
            "FRONTEND - Next.js App Router + TS + Tailwind + shadcn/ui, pixel-matches the design, talks\n"
            "  ONLY to the gateway (nothing hardcoded). Real loading/empty/error states, SEO.\n"
            "DOCKER (required for the full system): each service has its own multi-stage Dockerfile\n"
            "  (build deps -> slim runtime, gunicorn, non-root, collectstatic, HEALTHCHECK). The root\n"
            "  docker-compose.yml orchestrates EVERYTHING: each service + its own postgres + the gateway\n"
            "  + the broker (+ redis) + celery workers, so `docker compose up` brings the whole mesh up\n"
            "  with migrations applied. Local fallback: any single service runs alone with pip install\n"
            "  -r requirements.txt -> manage.py migrate && loaddata seed -> manage.py runserver (postgres\n"
            "  /broker can run in Docker while the service runs locally). README documents BOTH paths.\n"
            "CI/CD (GitHub Actions, per-service matrix):\n"
            "  - .github/workflows/ci.yml on push + PR, matrix over services: checkout, setup Python,\n"
            "    cache pip, install, ruff + black --check + mypy, pytest + pytest-django against a\n"
            "    postgres service container (migrate first), makemigrations --check, build each changed\n"
            "    service image. Use path filters so only changed services run.\n"
            "  - .github/workflows/cd.yml on push to main / tag: build + push each service image to GHCR\n"
            "    (tagged sha + semver), run migrate per service on deploy, deploy behind environment\n"
            "    protection + required reviewer for prod, with path filters. Secrets via Actions\n"
            "    secrets/OIDC. Add per-service status badges to the README.\n"
            "Each app/service has its own .env.example (placeholders only) and a complete .gitignore.\n"
            "Write every file; do NOT run installs or migrations - the README documents those."
        ),
    },
    "figma": {
        "label": "Figma",
        "stack": "html.to.design (editable Figma)",
        "run_cmd": None,
        "admin_url": None,
        "api_docs_url": None,
        "spec": "",  # generated via the external html.to.design service (deferred)
    },
}


_BUILD_SYSTEM = (
    "You are a senior full-stack engineer scaffolding a REAL, runnable project from "
    "a finished UI design, using the Read/Write/Edit tools to create files in the "
    "current working directory. Rules:\n"
    "- Match the provided design 1:1: same layout, type, color, spacing, and content.\n"
    "- Create EVERY file the project needs, complete and correct. No placeholders or "
    "TODOs in real code (only .env.example holds placeholders).\n"
    "- Pin dependency versions, and place each in the correct section: runtime libraries in "
    "dependencies, and build/dev-only CLIs + tooling (e.g. prisma, typescript, eslint, prettier, "
    "@types/*, test runners) in devDependencies. Never list the same package in both. Clean, "
    "conventional structure for the stack; no dead code.\n"
    "- Do NOT run installs, migrations, dev servers, or any shell command. Only write files. "
    "Everything to run it goes in the README.\n"
    "- SECRET HYGIENE: .env is ALWAYS gitignored; provide .env.example with placeholder "
    "values only; never write a real key, token, or password into any file.\n"
    "- Include a complete .gitignore for the stack and a thorough README (what it is, the "
    "stack, prerequisites, setup, run, env vars, and - if there's an admin - the admin URL "
    "and seeded login, plus the API docs URL). In the README, list run steps in RUNNABLE ORDER: "
    "install dependencies FIRST, then any codegen/migrate/build step. Tell the reader to use the "
    "package.json scripts (e.g. `npm run prisma:generate`) rather than bare `npx prisma`, which "
    "fetches the newest major and can break a version-pinned schema; and to run the project "
    "outside any parent JS workspace (a plain `npm install` is safest).\n"
    "- Never use em dashes or en dashes anywhere.\n"
    "End your reply with a one-paragraph summary of what you built and how to run it."
)


# =========================================================================== #
# Disk store
# =========================================================================== #
def _root() -> Path:
    base = os.getenv("ELU_USERDATA_DIR", "").strip()
    root = (Path(base) / "fima_projects") if base else (Path(__file__).resolve().parent.parent / "data" / "fima_projects")
    root.mkdir(parents=True, exist_ok=True)
    return root


def project_dir(run_id: int, project_id: int) -> Path:
    d = _root() / str(run_id) / str(project_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def resolve_dir(rel_path: str) -> Optional[Path]:
    """Map a stored relative project path to an absolute dir, guarding traversal."""
    if not rel_path:
        return None
    root_p = _root().resolve()
    candidate = (root_p / rel_path).resolve()
    try:
        candidate.relative_to(root_p)
    except ValueError:
        log.warning("[fima_projects] rejected path traversal: %s", rel_path)
        return None
    return candidate if candidate.is_dir() else None


def list_tree(directory: Path, limit: int = 500) -> list[str]:
    """Relative posix file paths under ``directory`` (deps/build dirs excluded)."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if d not in _IGNORE_DIRS]
        for f in filenames:
            rel = Path(dirpath, f).relative_to(directory).as_posix()
            out.append(rel)
            if len(out) >= limit:
                return sorted(out)
    return sorted(out)


def zip_project(directory: Path) -> bytes:
    """Zip the project (excluding deps/build dirs) for download."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(directory):
            dirnames[:] = [d for d in dirnames if d not in _IGNORE_DIRS]
            for f in filenames:
                full = Path(dirpath, f)
                zf.write(full, full.relative_to(directory).as_posix())
    return buf.getvalue()


# =========================================================================== #
# DB helpers
# =========================================================================== #
async def create_project(run_id: int, fmt: str, source_output: Optional[int]) -> dict:
    return await fetch_one(
        """
        INSERT INTO fima_projects (run_id, format, source_output, status, detail)
        VALUES ($1, $2, $3, 'pending', 'Queued')
        RETURNING *
        """,
        run_id, fmt, source_output,
    )


async def get_project(project_id: int) -> Optional[dict]:
    return await fetch_one("SELECT * FROM fima_projects WHERE id = $1", project_id)


async def list_projects(run_id: int) -> list:
    return await fetch_all(
        "SELECT * FROM fima_projects WHERE run_id = $1 ORDER BY id DESC", run_id
    )


async def _update(project_id: int, **fields) -> None:
    if not fields:
        return
    sets, params = [], []
    for i, (k, v) in enumerate(fields.items(), start=1):
        sets.append(f"{k} = ${i}")
        params.append(v)
    params.append(project_id)
    sets.append("updated_at = NOW()")
    await execute(
        f"UPDATE fima_projects SET {', '.join(sets)} WHERE id = ${len(params)}", *params
    )


# =========================================================================== #
# Generation
# =========================================================================== #
def _build_prompt(run: dict, fmt: str, design_html: str) -> str:
    spec = FORMATS[fmt]
    title = (run.get("title") or "Untitled design").strip()
    notes = (run.get("notes") or "").strip()
    parts = [
        f"Project name: {title}",
        f"Target format: {spec['label']} ({spec['stack']})",
        "",
        "=== BUILD SPEC FOR THIS FORMAT ===",
        spec["spec"],
        "",
        "=== FINISHED DESIGN (visual source of truth - match it) ===",
        "```html",
        design_html,
        "```",
    ]
    if notes:
        parts += ["", "=== PRODUCT NOTES / REQUIREMENTS ===", notes]
    parts += [
        "",
        "=== TASK ===",
        "Scaffold the entire project into the current working directory now. Create every "
        "file with the Write tool (it makes folders as needed). Do not run any commands.",
    ]
    return "\n".join(parts)


# --- Iterative completion (Complete Pro): audit -> continue ----------------- #
_AUDIT_SYSTEM = (
    "You are auditing whether a generated project is COMPLETE against its build "
    "spec. You're given the spec and the list of files that currently exist. Decide "
    "if every required piece is present (all services/modules, Dockerfiles, "
    "docker-compose, CI/CD workflows, admin, seed, migrations, README, env examples, "
    "etc.). List concretely what is still missing or only stubbed. Be strict, but do "
    "not invent requirements beyond the spec. Never use em dashes."
)
_AUDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "complete": {"type": "boolean"},
        "missing": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
    },
    "required": ["complete", "missing"],
}


async def _audit(fmt: str, files: list[str]) -> dict:
    """Reason over the spec + current file tree to find what's still missing.
    Best-effort: on any failure returns complete=True so the loop ends cleanly."""
    from workers import freezoner_cc
    prompt = (
        "=== BUILD SPEC (the target) ===\n" + FORMATS[fmt]["spec"]
        + f"\n\n=== FILES PRESENT ({len(files)}) ===\n" + "\n".join(files)
        + "\n\nIs the project complete against the spec? If not, list the missing or "
        "incomplete files/pieces (concrete paths or components)."
    )
    try:
        data = await freezoner_cc.run_json(
            prompt=prompt, system=_AUDIT_SYSTEM, schema=_AUDIT_SCHEMA, timeout=GEN_TIMEOUT_AUDIT
        )
        return data if isinstance(data, dict) else {"complete": True, "missing": []}
    except Exception as e:  # noqa: BLE001
        log.warning("[fima_projects] audit skipped (treating as complete): %s", e)
        return {"complete": True, "missing": []}


def _continue_prompt(fmt: str, files: list[str], missing: list[str]) -> str:
    return (
        "You are CONTINUING an existing scaffold in the current working directory - do "
        "NOT start over and do NOT rewrite files that are already correct.\n\n"
        f"=== FILES ALREADY PRESENT ({len(files)}) ===\n" + "\n".join(files[:400])
        + "\n\n=== STILL MISSING OR INCOMPLETE (against the spec) ===\n- "
        + "\n- ".join(missing[:25])
        + "\n\n=== BUILD SPEC (the target) ===\n" + FORMATS[fmt]["spec"]
        + "\n\n=== TASK ===\nCreate or complete ONLY the missing/incomplete files. Read "
        "existing files when you need to match conventions. Do not duplicate or rewrite "
        "files that are already correct, and do not run any commands."
    )


# Auditing only reasons over a file list, so it's quick; cap it tighter than a build.
GEN_TIMEOUT_AUDIT = 300.0


async def _design_html(run_id: int, source_output: Optional[int]) -> Optional[str]:
    if source_output is not None:
        row = await fetch_one(
            "SELECT content FROM fima_outputs WHERE id = $1 AND run_id = $2",
            source_output, run_id,
        )
    else:
        row = await fetch_one(
            "SELECT content FROM fima_outputs WHERE run_id = $1 ORDER BY version DESC LIMIT 1",
            run_id,
        )
    return (row or {}).get("content") if row else None


async def run_export(project_id: int) -> None:
    """Generate the project on disk for a fima_projects row (background task)."""
    _RUNNING.add(project_id)
    try:
        proj = await get_project(project_id)
        if not proj:
            return
        run = await fetch_one("SELECT * FROM fima_runs WHERE id = $1", proj["run_id"])
        fmt = proj["format"]

        if fmt == "figma":
            await _update(
                project_id, status="error",
                detail="Figma export needs the html.to.design service. Add an html.to.design API key to enable it.",
            )
            return

        design_html = await _design_html(proj["run_id"], proj.get("source_output"))
        if not design_html:
            await _update(project_id, status="error", detail="No finished design to export yet. Build one in the chat first.")
            return

        from workers import freezoner_cc
        if not freezoner_cc.is_available():
            await _update(
                project_id, status="error",
                detail="Project generation needs the `claude` CLI (Convinea). Install it or sign in, then retry.",
            )
            return

        await _update(project_id, status="generating", detail=f"Scaffolding the {FORMATS[fmt]['label']} project")
        pdir = project_dir(proj["run_id"], project_id)
        rel_path = f"{proj['run_id']}/{project_id}"

        try:
            await freezoner_cc.run_build(
                prompt=_build_prompt(run, fmt, design_html),
                system=_BUILD_SYSTEM,
                cwd=str(pdir),
                timeout=BUILD_TIMEOUT,
            )
        except RuntimeError as e:
            await _update(project_id, status="error", detail=str(e), path=rel_path)
            return

        files = list_tree(pdir)
        if not files:
            await _update(
                project_id, status="error", path=rel_path,
                detail="The generator did not produce any files. Try again.",
            )
            return

        # Complete Pro stacks are larger than one turn: audit what's missing and
        # keep building until complete (or it stalls / hits the pass cap).
        build_passes = 1
        complete = True
        if fmt in MULTIPASS_FORMATS:
            while build_passes < MAX_BUILD_PASSES:
                await _update(project_id, detail="Checking completeness", path=rel_path)
                audit = await _audit(fmt, files)
                missing = [m for m in (audit.get("missing") or []) if str(m).strip()]
                if audit.get("complete") or not missing:
                    complete = True
                    break
                complete = False
                preview = ", ".join(str(m).split("/")[-1] for m in missing[:4])
                await _update(project_id, detail=f"Completing missing pieces ({preview}…)", path=rel_path)
                prev_count = len(files)
                try:
                    await freezoner_cc.run_build(
                        prompt=_continue_prompt(fmt, files, missing),
                        system=_BUILD_SYSTEM, cwd=str(pdir), timeout=BUILD_TIMEOUT,
                    )
                except RuntimeError as e:
                    log.warning("[fima_projects] continue pass failed: %s", e)
                    break
                files = list_tree(pdir)
                build_passes += 1
                if len(files) <= prev_count:
                    break  # no progress this pass; stop rather than spin

        spec = FORMATS[fmt]
        summary = {
            "format": fmt,
            "label": spec["label"],
            "stack": spec["stack"],
            "run_cmd": spec.get("run_cmd"),
            "admin_url": spec.get("admin_url"),
            "api_docs_url": spec.get("api_docs_url"),
            "file_count": len(files),
            "local_path": str(pdir),
            "has_env_example": any(f.endswith(".env.example") or f == ".env.example" for f in files),
            "has_readme": any(f.lower() == "readme.md" or f.lower().endswith("/readme.md") for f in files),
            "has_ci": any(f.startswith(".github/workflows/") for f in files),
            "build_passes": build_passes,
            "complete": complete,
        }
        # Richer report fields (Complete Pro): Docker + local run, seeded login,
        # gateway + service map, CI/CD note. Only set when the format defines them.
        for key in ("docker_cmd", "local_cmds", "admin_login", "gateway_url", "service_map", "frontend_url", "ci"):
            if spec.get(key):
                summary[key] = spec[key]
        detail = f"{len(files)} files generated"
        if fmt in MULTIPASS_FORMATS:
            detail += f" over {build_passes} pass{'es' if build_passes != 1 else ''}"
            if not complete:
                detail += f" (audit still flagged gaps after {MAX_BUILD_PASSES} passes - largest stacks may be partial)"
        await _update(project_id, status="ready", detail=detail, path=rel_path, summary=summary)
    except Exception as e:  # noqa: BLE001
        log.exception("[fima_projects] export failed")
        try:
            await _update(project_id, status="error", detail=f"Export failed: {e}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        _RUNNING.discard(project_id)


def is_running(project_id: int) -> bool:
    return project_id in _RUNNING


def start_export(project_id: int) -> None:
    task = asyncio.create_task(run_export(project_id))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


# =========================================================================== #
# Push to GitHub (create+push first time, incremental PR after)
# =========================================================================== #
import re as _re  # noqa: E402


def _repo_name(title: str, fmt: str) -> str:
    slug = _re.sub(r"[^a-z0-9-]+", "-", (title or "fima-app").lower()).strip("-") or "fima-app"
    suffix = {"pro_nest": "-fullstack", "pro_django": "-fullstack", "nextjs": "-web", "html": "-site"}.get(fmt, "")
    return (slug[:80] + suffix)[:100]


async def run_push(project_id: int) -> None:
    """Push a generated project to GitHub: create+push the first time, then a
    feature branch + PR on later saves. Runs as a background task."""
    _RUNNING.add(project_id)
    try:
        proj = await get_project(project_id)
        if not proj:
            return
        if proj["status"] not in ("ready", "error") and not proj.get("repo_url"):
            # Only push something that's been generated.
            if not proj.get("path") or not resolve_dir(proj["path"]):
                await _update(project_id, detail="Generate the project before pushing.")
                return
        pdir = resolve_dir(proj.get("path") or "")
        if not pdir:
            await _update(project_id, status="error", detail="Project folder is missing; regenerate it.")
            return

        from workers import fima_github
        run = await fetch_one("SELECT title, notes FROM fima_runs WHERE id = $1", proj["run_id"])
        await _update(project_id, status="pushing", detail="Pushing to GitHub")

        try:
            if proj.get("repo_url"):
                res = await fima_github.save_again(directory=str(pdir))
                if res.get("no_changes"):
                    await _update(project_id, status="ready", detail="No changes since the last push.")
                    return
            else:
                res = await fima_github.create_and_push(
                    directory=str(pdir),
                    name=_repo_name((run or {}).get("title") or "fima-app", proj["format"]),
                    description=f"{FORMATS[proj['format']]['label']} project generated by FIMA",
                    private=True,
                )
        except RuntimeError as e:
            await _update(project_id, status="ready", detail=f"Push failed: {e}")
            return

        summary = dict(proj.get("summary") or {})
        summary.update({k: res.get(k) for k in ("repo_url", "branch", "last_commit", "tag", "pr_url") if res.get(k)})
        await _update(
            project_id, status="ready",
            detail=("Opened a pull request" if res.get("pr_url") else "Pushed to GitHub"),
            repo_url=res.get("repo_url") or proj.get("repo_url"),
            branch=res.get("branch"), last_commit=res.get("last_commit"), summary=summary,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("[fima_projects] push failed")
        try:
            await _update(project_id, status="ready", detail=f"Push failed: {e}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        _RUNNING.discard(project_id)


def start_push(project_id: int) -> None:
    task = asyncio.create_task(run_push(project_id))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
