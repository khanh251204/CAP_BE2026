"""Multi-platform and monorepo / multi-repo ecosystem discovery."""

from __future__ import annotations

import json
import re
from pathlib import Path

from version_sync import git_ops
from version_sync.models import EcosystemMap, PlatformType, ProjectInfo, RepoTopology

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    ".expo",
    "graphify-out",
    ".vscode",
    ".claude",
    ".gemini",
    ".agents",
    "data_lake",
    "test-results",
}


def _read_json_safe(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def detect_platform_and_stack(project_dir: Path) -> tuple[PlatformType, list[str], list[str]]:
    """Infer platform type, tech stack, and migration directories from manifests."""
    stack: list[str] = []
    migrations: list[str] = []
    name_lower = project_dir.name.lower()

    pkg_json = project_dir / "package.json"
    req_txt = project_dir / "requirements.txt"
    pyproject = project_dir / "pyproject.toml"
    alembic_ini = project_dir / "alembic.ini"
    alembic_dir = project_dir / "alembic" / "versions"
    prisma_dir = project_dir / "prisma" / "migrations"
    app_json = project_dir / "app.json"
    eas_json = project_dir / "eas.json"

    if alembic_ini.exists() or alembic_dir.exists():
        stack.append("Alembic")
        if alembic_dir.exists():
            migrations.append("alembic/versions")
    if prisma_dir.exists():
        stack.append("Prisma")
        migrations.append("prisma/migrations")

    # JavaScript / TypeScript projects
    if pkg_json.exists():
        pkg = _read_json_safe(pkg_json)
        deps = {
            **pkg.get("dependencies", {}),
            **pkg.get("devDependencies", {}),
        }
        dep_names = set(deps.keys())
        if "expo" in dep_names or "react-native" in dep_names or app_json.exists() or eas_json.exists():
            if "expo" in dep_names:
                stack.append("Expo")
            if "react-native" in dep_names:
                stack.append("React Native")
            if "typescript" in dep_names or (project_dir / "tsconfig.json").exists():
                stack.append("TypeScript")
            return PlatformType.MOBILE, stack, migrations

        if "react" in dep_names or "vue" in dep_names or "next" in dep_names or "vite" in dep_names:
            if "react" in dep_names:
                stack.append("React")
            if "vue" in dep_names:
                stack.append("Vue")
            if "next" in dep_names:
                stack.append("Next.js")
            if "vite" in dep_names:
                stack.append("Vite")
            if "typescript" in dep_names or (project_dir / "tsconfig.json").exists():
                stack.append("TypeScript")
            if "admin" in name_lower or "dashboard" in name_lower or "cms" in name_lower:
                return PlatformType.ADMIN, stack, migrations
            return PlatformType.FRONTEND_WEB, stack, migrations

        if "express" in dep_names or "@nestjs/core" in dep_names or "fastify" in dep_names:
            stack.append("Node.js")
            return PlatformType.BACKEND, stack, migrations

    # Python projects
    if req_txt.exists() or pyproject.exists():
        content = ""
        if req_txt.exists():
            content += req_txt.read_text(encoding="utf-8", errors="replace").lower()
        if pyproject.exists():
            content += pyproject.read_text(encoding="utf-8", errors="replace").lower()
        stack.append("Python")
        if "fastapi" in content:
            stack.append("FastAPI")
        if "django" in content:
            stack.append("Django")
        if "flask" in content:
            stack.append("Flask")
        if "sqlalchemy" in content:
            stack.append("SQLAlchemy")
        if "fastmcp" in content or "mcp" in content:
            stack.append("MCP")
        if "groq" in content or "whisper" in content or "openai" in content or "torch" in content:
            stack.append("AI/LLM")

        is_ai_only = (
            any(k in name_lower for k in ("speech", "ai", "ml", "llm", "ocr", "benchmark"))
            and not (alembic_ini.exists() or (project_dir / "app" / "models").exists())
        )
        if is_ai_only:
            return PlatformType.AI_SERVICE, stack, migrations
        return PlatformType.BACKEND, stack, migrations

    # Native mobile folders
    if (project_dir / "android").exists() or (project_dir / "ios").exists():
        stack.append("Native Mobile")
        return PlatformType.MOBILE, stack, migrations

    if migrations:
        return PlatformType.DATABASE, stack, migrations

    return PlatformType.UNKNOWN, stack, migrations


def _is_project_root(path: Path) -> bool:
    markers = (
        "package.json",
        "requirements.txt",
        "pyproject.toml",
        "alembic.ini",
        "Cargo.toml",
        "go.mod",
        "pom.xml",
    )
    return any((path / m).exists() for m in markers)


def _detect_monorepo_packages(root: Path) -> list[Path]:
    """Detect workspace sub-projects inside a monorepo."""
    subprojects: list[Path] = []
    pkg_json = root / "package.json"
    workspace_globs: list[str] = []
    if pkg_json.exists():
        pkg = _read_json_safe(pkg_json)
        ws = pkg.get("workspaces")
        if isinstance(ws, list):
            workspace_globs.extend(ws)
        elif isinstance(ws, dict) and isinstance(ws.get("packages"), list):
            workspace_globs.extend(ws["packages"])

    for pattern in workspace_globs:
        for candidate in root.glob(pattern):
            if candidate.is_dir() and _is_project_root(candidate):
                subprojects.append(candidate)

    for folder_name in ("apps", "packages", "services", "frontend", "backend", "mobile", "admin"):
        sub = root / folder_name
        if not sub.is_dir():
            continue
        if _is_project_root(sub) and sub not in subprojects:
            subprojects.append(sub)
        else:
            for child in sub.iterdir():
                if child.is_dir() and child.name not in SKIP_DIRS and _is_project_root(child):
                    if child not in subprojects:
                        subprojects.append(child)
    return subprojects


def _canonical_repo_key(repo_dir: Path) -> str:
    """Group sibling worktrees belonging to the same git repository."""
    if not git_ops.is_git_repo(repo_dir):
        return str(repo_dir.resolve())
    proc = git_ops.run_git(repo_dir, ["rev-parse", "--git-common-dir"], check=False)
    if proc.returncode != 0:
        return str(repo_dir.resolve())
    common = Path(proc.stdout.strip())
    if not common.is_absolute():
        common = (repo_dir / common).resolve()
    return str(common)


def _infer_cross_project_dependencies(
    projects: dict[str, ProjectInfo],
) -> list[tuple[str, str, str]]:
    """Infer cross-platform dependencies (e.g., Admin/Mobile -> Backend API, Backend -> AI Service)."""
    edges: list[tuple[str, str, str]] = []
    backends = [p for p in projects.values() if p.platform == PlatformType.BACKEND]
    ai_services = [p for p in projects.values() if p.platform == PlatformType.AI_SERVICE]
    clients = [
        p
        for p in projects.values()
        if p.platform in (PlatformType.ADMIN, PlatformType.FRONTEND_WEB, PlatformType.MOBILE)
    ]

    api_pattern = re.compile(r"/api/v\d+/|VITE_API|EXPO_PUBLIC_API|API_BASE_URL|BASE_URL")

    for client in clients:
        root = Path(client.root_path)
        has_api_ref = False
        for candidate in [
            root / ".env",
            root / ".env.example",
            root / "src" / "constants" / "endpoints.ts",
            root / "src" / "services",
        ]:
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8", errors="replace")
                if api_pattern.search(text):
                    has_api_ref = True
                    break
            elif candidate.is_dir():
                for f in list(candidate.glob("*.ts"))[:10] + list(candidate.glob("*.tsx"))[:10]:
                    text = f.read_text(encoding="utf-8", errors="replace")
                    if api_pattern.search(text):
                        has_api_ref = True
                        break
        for be in backends:
            reason = (
                "consumes Backend REST/WebSocket API"
                if has_api_ref
                else "client platform paired with Backend API"
            )
            if be.name not in client.depends_on:
                client.depends_on.append(be.name)
            edges.append((client.name, be.name, reason))

    for be in backends:
        for ai in ai_services:
            if ai.name not in be.depends_on:
                be.depends_on.append(ai.name)
            edges.append((be.name, ai.name, "optional AI/Speech microservice"))

    return edges


def discover_ecosystem(start_path: str | Path, scan_siblings: bool = True) -> EcosystemMap:
    """Auto-discover monorepo or multi-repo ecosystem and map all version worktrees."""
    start = Path(start_path).resolve()
    monorepo_subs = _detect_monorepo_packages(start)

    projects: dict[str, ProjectInfo] = {}

    if monorepo_subs:
        topology = RepoTopology.MONOREPO
        workspace_root = str(start)
        wt_list = git_ops.list_worktrees(start) if git_ops.is_git_repo(start) else []
        wt_map = {wt.branch: wt for wt in wt_list}
        for sub in monorepo_subs:
            platform, stack, migrations = detect_platform_and_stack(sub)
            projects[sub.name] = ProjectInfo(
                name=sub.name,
                root_path=str(sub),
                platform=platform,
                tech_stack=stack,
                is_git_repo=git_ops.is_git_repo(start),
                default_branch=git_ops.get_current_branch(start) if git_ops.is_git_repo(start) else None,
                worktrees=wt_map,
                has_migrations=bool(migrations),
                migration_paths=migrations,
            )
    else:
        # Check if parent folder holds sibling repositories (multi-repo + worktrees)
        candidates: list[Path] = [start]
        workspace_root = str(start)
        if scan_siblings and start.parent != start:
            siblings = [
                d
                for d in sorted(start.parent.iterdir())
                if d.is_dir()
                and d.name not in SKIP_DIRS
                and not d.name.startswith(".")
                and (_is_project_root(d) or git_ops.is_git_repo(d))
            ]
            if len(siblings) > 1:
                candidates = siblings
                workspace_root = str(start.parent)

        # Deduplicate git worktrees that belong to the same underlying repository
        grouped: dict[str, list[Path]] = {}
        for cand in candidates:
            key = _canonical_repo_key(cand)
            grouped.setdefault(key, []).append(cand)

        topology = RepoTopology.MULTI_REPO if len(grouped) > 1 else RepoTopology.SINGLE_REPO

        for _key, paths in grouped.items():
            # Prefer canonical name without version suffix (e.g., VoiceCashBook over VoiceCash-v2)
            primary = sorted(
                paths,
                key=lambda p: (
                    bool(re.search(r"[-_]v\d+$", p.name.lower())),
                    len(p.name),
                    p.name.lower(),
                ),
            )[0]
            platform, stack, migrations = detect_platform_and_stack(primary)
            is_repo = git_ops.is_git_repo(primary)
            wt_map = {}
            if is_repo:
                for wt in git_ops.list_worktrees(primary):
                    wt_map[wt.branch] = wt
            projects[primary.name] = ProjectInfo(
                name=primary.name,
                root_path=str(primary),
                platform=platform,
                tech_stack=stack,
                is_git_repo=is_repo,
                default_branch=git_ops.get_current_branch(primary) if is_repo else None,
                worktrees=wt_map,
                has_migrations=bool(migrations),
                migration_paths=migrations,
            )

    edges = _infer_cross_project_dependencies(projects)
    return EcosystemMap(
        workspace_root=workspace_root,
        topology=topology,
        projects=projects,
        dependency_edges=edges,
    )
