"""Git diff extraction and lightweight static repo route indexing."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .schemas import DiffMetadata

SQL_KEYWORDS_RE = re.compile(
    r"\b(CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE|SELECT\s+.+\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET)\b",
    re.IGNORECASE,
)
FASTAPI_ROUTE_RE = re.compile(
    r'@app\.(get|post|put|patch|delete)\(\s*["\']([^"\']+)["\']\s*\)',
    re.IGNORECASE,
)
REACT_ROUTE_RE = re.compile(r'<Route\s+[^>]*path=["\']([^"\']+)["\']')
FETCH_CALL_RE = re.compile(r'fetch\(\s*[`"\'](/api[^`"\']*)[`"\']')
TESTID_RE = re.compile(r'data-testid=["\']([^"\']+)["\']')
DIFF_FILE_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$", re.MULTILINE)


@dataclass
class RepoContext:
    backend_endpoints: list[dict[str, str]] = field(default_factory=list)
    schema_files: dict[str, str] = field(default_factory=dict)
    frontend_routes: list[str] = field(default_factory=list)
    frontend_api_calls: list[str] = field(default_factory=list)
    frontend_testids: list[str] = field(default_factory=list)
    key_files_summary: dict[str, str] = field(default_factory=dict)

    def to_prompt_text(self) -> str:
        sections: list[str] = []

        if self.backend_endpoints:
            lines = [
                f"- {ep['method']} {ep['path']} ({ep['file']})"
                for ep in self.backend_endpoints
            ]
            sections.append("## Backend API Endpoints\n" + "\n".join(lines))

        if self.schema_files:
            parts = [
                f"### {path}\n```sql\n{content.strip()}\n```"
                for path, content in self.schema_files.items()
            ]
            sections.append("## SQL Schema Files\n" + "\n\n".join(parts))

        if self.frontend_routes:
            sections.append(
                "## Frontend Routes\n"
                + "\n".join(f"- {route}" for route in self.frontend_routes)
            )

        if self.frontend_api_calls:
            sections.append(
                "## Frontend API Calls\n"
                + "\n".join(f"- {call}" for call in self.frontend_api_calls)
            )

        if self.frontend_testids:
            sections.append(
                "## Frontend data-testid Selectors\n"
                + "\n".join(f"- [data-testid='{tid}']" for tid in self.frontend_testids)
            )

        if self.key_files_summary:
            snippets = [
                f"### {path}\n```\n{snippet.strip()}\n```"
                for path, snippet in self.key_files_summary.items()
            ]
            sections.append("## Key Source Files\n" + "\n\n".join(snippets))

        return "\n\n".join(sections)


def parse_diff_metadata(diff_text: str, changed_files: list[str] | None = None) -> DiffMetadata:
    """Build DiffMetadata from raw unified diff text."""
    files = list(changed_files) if changed_files is not None else []
    if not files and diff_text:
        seen: set[str] = set()
        for match in DIFF_FILE_HEADER_RE.finditer(diff_text):
            path = match.group(2)
            if path not in seen:
                seen.add(path)
                files.append(path)

    sql_detected = any(f.lower().endswith(".sql") for f in files) or bool(
        SQL_KEYWORDS_RE.search(diff_text)
    )
    return DiffMetadata(
        changed_files=files,
        diff_text=diff_text,
        sql_changes_detected=sql_detected,
    )


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def get_git_diff(
    base_ref: str,
    head_ref: str = "HEAD",
    repo_dir: str | Path = ".",
    diff_file: str | Path | None = None,
) -> DiffMetadata:
    """Extract unified diff and changed files from git refs or a patch file."""
    if diff_file is not None:
        raw = Path(diff_file).read_text(encoding="utf-8")
        return parse_diff_metadata(raw)

    cwd = Path(repo_dir).resolve()

    if base_ref.upper() == "WORKTREE":
        diff_proc = _run_git(["diff", "HEAD"], cwd)
        names_proc = _run_git(["diff", "--name-only", "HEAD"], cwd)
        files = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]
        return parse_diff_metadata(diff_proc.stdout, changed_files=files)

    # Prefer three-dot PR diff; fall back to two-dot diff if no merge-base exists.
    diff_proc = _run_git(["diff", f"{base_ref}...{head_ref}"], cwd)
    names_proc = _run_git(["diff", "--name-only", f"{base_ref}...{head_ref}"], cwd)
    if diff_proc.returncode != 0:
        diff_proc = _run_git(["diff", base_ref, head_ref], cwd)
        names_proc = _run_git(["diff", "--name-only", base_ref, head_ref], cwd)
        if diff_proc.returncode != 0:
            raise RuntimeError(
                f"git diff failed for {base_ref}..{head_ref}: {diff_proc.stderr.strip()}"
            )

    files = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]
    return parse_diff_metadata(diff_proc.stdout, changed_files=files)


def build_repo_context(repo_dir: str | Path = ".") -> RepoContext:
    """Index FastAPI routes, SQL schemas, and React routes/consumers across the repo."""
    root = Path(repo_dir).resolve()
    ctx = RepoContext()

    ignore_dirs = {
        "node_modules",
        ".git",
        ".venv",
        "venv",
        "dist",
        "build",
        ".next",
        "__pycache__",
        ".blackboard",
        "artifacts",
        "tests",
        "benchmarks",
    }
    # If indexing this monorepo itself, skip the swarm/app harness internals so repo context stays focused on the app.
    is_monorepo = (root / "sample-app").is_dir() and (root / "swarm").is_dir()

    def _iter_files(suffixes: tuple[str, ...]) -> list[Path]:
        found: list[Path] = []
        for path in root.rglob("*"):
            if any(part in ignore_dirs for part in path.parts):
                continue
            if path.is_file() and path.suffix.lower() in suffixes:
                rel = path.relative_to(root).as_posix()
                if is_monorepo and rel.startswith(("swarm/", "app/")):
                    continue
                found.append(path)
        return sorted(found)

    # 1. Backend Python files (FastAPI/Flask routes + DB helpers)
    for py_file in _iter_files((".py",)):
        rel = py_file.relative_to(root).as_posix()
        text = py_file.read_text(encoding="utf-8", errors="replace")
        for method, route in FASTAPI_ROUTE_RE.findall(text):
            ctx.backend_endpoints.append(
                {"method": method.upper(), "path": route, "file": rel}
            )
        if len(ctx.key_files_summary) < 6 and rel.endswith(("main.py", "app.py", "routes.py", "db.py")):
            ctx.key_files_summary[rel] = text[:4500]

    # 2. SQL schema files
    for sql_file in _iter_files((".sql",)):
        rel = sql_file.relative_to(root).as_posix()
        ctx.schema_files[rel] = sql_file.read_text(encoding="utf-8", errors="replace")[:3000]

    # 3. Frontend source files (React / Vite / Next.js / JS / TS)
    routes_seen: set[str] = set()
    calls_seen: set[str] = set()
    testids_seen: set[str] = set()
    for fe_file in _iter_files((".jsx", ".tsx", ".js", ".ts")):
        rel = fe_file.relative_to(root).as_posix()
        if rel.endswith((".config.js", ".config.ts", ".d.ts")):
            continue
        text = fe_file.read_text(encoding="utf-8", errors="replace")
        for route in REACT_ROUTE_RE.findall(text):
            if route not in routes_seen:
                routes_seen.add(route)
                ctx.frontend_routes.append(route)
        for call in FETCH_CALL_RE.findall(text):
            if call not in calls_seen:
                calls_seen.add(call)
                ctx.frontend_api_calls.append(call)
        for tid in TESTID_RE.findall(text):
            if "${" not in tid and tid not in testids_seen:
                testids_seen.add(tid)
                ctx.frontend_testids.append(tid)
        if len(ctx.key_files_summary) < 10 and rel.endswith(("App.jsx", "App.tsx", "page.tsx", "page.jsx")):
            ctx.key_files_summary[rel] = text[:5500]

        # Derive Next.js App Router page routes (.../app/foo/bar/page.tsx -> /foo/bar)
        if "/app/" in f"/{rel}" and rel.endswith(("page.tsx", "page.jsx", "page.js", "page.ts")):
            after_app = f"/{rel}".split("/app/", 1)[1]
            parts = [p for p in after_app.split("/")[:-1] if not (p.startswith("(") and p.endswith(")"))]
            next_route = "/" + "/".join(parts) if parts else "/"
            if next_route not in routes_seen:
                routes_seen.add(next_route)
                ctx.frontend_routes.append(next_route)

        # Derive Next.js App Router API routes (.../app/api/foo/route.ts -> /api/foo)
        if "/app/api/" in f"/{rel}" and rel.endswith(("route.ts", "route.js", "route.tsx", "route.jsx")):
            after_api = f"/{rel}".split("/app/api/", 1)[1]
            api_parts = after_api.split("/")[:-1]
            api_route = "/api/" + "/".join(api_parts) if api_parts else "/api"
            ctx.backend_endpoints.append({"method": "ANY", "path": api_route, "file": rel})

    return ctx
