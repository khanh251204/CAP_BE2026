"""Cross-platform impact analyzer across Backend, AI Services, Web, Mobile, Admin, and DB."""

from __future__ import annotations

import re
from pathlib import Path

from version_sync.models import (
    ChangeCategory,
    ChangeRecord,
    CrossPlatformImpact,
    EcosystemMap,
    PlatformType,
)

CLIENT_SCAN_EXTS = {".ts", ".tsx", ".js", ".jsx", ".py"}
IGNORE_SCAN_DIRS = {
    "node_modules",
    ".git",
    "dist",
    "build",
    ".venv",
    "__pycache__",
    "graphify-out",
    ".expo",
    "android",
    "ios",
}


def _extract_contract_tokens(change: ChangeRecord) -> set[str]:
    """Extract API routes, WebSocket paths, schema names, and route stems from a change."""
    tokens: set[str] = set()
    for fc in change.files:
        for sym in fc.symbols:
            if sym.api_path:
                tokens.add(sym.api_path)
                # Also add normalized segment (e.g. /admin/email or /ws/admin)
                clean = re.sub(r"\{[^}]+\}", "", sym.api_path).rstrip("/")
                if len(clean) >= 4:
                    tokens.add(clean)
            if sym.kind in {"schema", "model", "route"} and len(sym.name) >= 5:
                tokens.add(sym.name)
        # Infer route/feature stem from route/service filenames
        stem = Path(fc.path).stem
        for suffix in ("_route", "_schema", "_model", "_service", "Service", "Screen"):
            if stem.endswith(suffix):
                base = stem[: -len(suffix)]
                if len(base) >= 4:
                    tokens.add(base.replace("_", "-"))
                    tokens.add(base)
    return tokens


def _scan_project_for_tokens(
    project_root: Path,
    tokens: set[str],
    max_files: int = 250,
) -> tuple[list[str], list[str]]:
    """Scan source files of a dependent platform for references to API/schema tokens."""
    if not tokens or not project_root.exists():
        return [], []

    matched_refs: set[str] = set()
    affected_files: list[str] = []

    search_roots = [project_root / "src", project_root / "app"]
    existing_roots = [r for r in search_roots if r.is_dir()]
    if not existing_roots:
        existing_roots = [project_root]

    scanned = 0
    for root in existing_roots:
        for path in root.rglob("*"):
            if scanned >= max_files:
                break
            if any(part in IGNORE_SCAN_DIRS for part in path.parts):
                continue
            if not path.is_file() or path.suffix.lower() not in CLIENT_SCAN_EXTS:
                continue
            scanned += 1
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            file_hits = [t for t in tokens if t in content]
            if file_hits:
                matched_refs.update(file_hits)
                try:
                    rel = str(path.relative_to(project_root)).replace("\\", "/")
                except ValueError:
                    rel = str(path)
                affected_files.append(rel)

    return sorted(matched_refs)[:15], affected_files[:15]


def analyze_cross_platform_impact(
    ecosystem: EcosystemMap,
    source_project_name: str,
    target_version: str,
    changes: list[ChangeRecord],
) -> list[CrossPlatformImpact]:
    """Check whether changes in source_project impact dependent platforms (Web, Mobile, Admin, AI)."""
    source_proj = ecosystem.projects.get(source_project_name)
    if not source_proj:
        return []

    impacts: list[CrossPlatformImpact] = []

    # Find all projects that depend on source_project (or are depended on by it)
    related_projects = [
        proj
        for proj in ecosystem.projects.values()
        if proj.name != source_project_name
        and (
            source_project_name in proj.depends_on
            or proj.name in source_proj.depends_on
        )
    ]

    if not related_projects:
        return []

    # Collect API, DB, and Feature contract tokens across changes
    relevant_changes = [
        c
        for c in changes
        if c.category in {ChangeCategory.API, ChangeCategory.DATABASE, ChangeCategory.FEATURE}
    ]
    if not relevant_changes:
        return []

    all_tokens: set[str] = set()
    has_db_change = False
    has_api_change = False
    for ch in relevant_changes:
        all_tokens.update(_extract_contract_tokens(ch))
        if ch.category == ChangeCategory.DATABASE:
            has_db_change = True
        if ch.category == ChangeCategory.API:
            has_api_change = True

    for rel_proj in related_projects:
        # Prefer target_version worktree if it exists for the related project
        scan_path = Path(rel_proj.root_path)
        if target_version in rel_proj.worktrees:
            scan_path = Path(rel_proj.worktrees[target_version].path)

        matched_refs, affected_files = _scan_project_for_tokens(scan_path, all_tokens)
        if matched_refs or (source_proj.platform == PlatformType.BACKEND and (has_api_change or has_db_change)):
            severity = "high" if (has_api_change and matched_refs) else ("medium" if matched_refs or has_api_change else "low")
            reason_parts = []
            if has_api_change:
                reason_parts.append("Backend API / schema / WebSocket contract changed")
            if has_db_change:
                reason_parts.append("Database model or migration changed")
            if matched_refs:
                reason_parts.append(f"{len(matched_refs)} matching reference(s) found in {rel_proj.name}")

            recommendation = (
                f"Verify API types, endpoints, and screens in `{rel_proj.name}` ({rel_proj.platform.value}) "
                f"for version `{target_version}` before finalizing sync."
            )
            impacts.append(
                CrossPlatformImpact(
                    source_project=source_project_name,
                    target_project=rel_proj.name,
                    target_platform=rel_proj.platform,
                    reason="; ".join(reason_parts) or "Related platform dependency",
                    severity=severity,
                    matched_references=matched_refs,
                    affected_files=affected_files,
                    recommendation=recommendation,
                )
            )

    return impacts
