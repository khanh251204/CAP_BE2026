"""Core VersionSync planner, strategy selector, and safety-gated executor."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from version_sync import ast_analyzer, git_ops
from version_sync.discovery import discover_ecosystem
from version_sync.graphify_bridge import VersionGraph, find_semantic_equivalent
from version_sync.impact_analyzer import analyze_cross_platform_impact
from version_sync.models import (
    ChangeCategory,
    ChangeRecord,
    EcosystemMap,
    FileChange,
    PlatformType,
    ProjectInfo,
    SyncExecutionResult,
    SyncPlan,
    SyncStatus,
    SyncStrategy,
)
from version_sync.registry import ChangeRegistry

CATEGORY_MAP: dict[str, ChangeCategory | None] = {
    "all": None,
    "bug": ChangeCategory.BUG_FIX,
    "ui": ChangeCategory.UI_UX,
    "feature": ChangeCategory.FEATURE,
    "api": ChangeCategory.API,
    "db": ChangeCategory.DATABASE,
    "refactor": ChangeCategory.REFACTOR,
    "config": ChangeCategory.CONFIG,
}

DEFAULT_TEST_COMMANDS: dict[PlatformType, list[str]] = {
    PlatformType.BACKEND: ["pytest -q"],
    PlatformType.AI_SERVICE: ["pytest -q"],
    PlatformType.ADMIN: ["npm run build", "npm run lint"],
    PlatformType.FRONTEND_WEB: ["npm run build", "npm run lint"],
    PlatformType.MOBILE: ["npx tsc --noEmit"],
    PlatformType.DATABASE: ["alembic check"],
    PlatformType.UNKNOWN: [],
}


def load_version_rules(storage_dir: Path) -> dict[str, Any]:
    rules_file = storage_dir / "rules.yaml"
    if not rules_file.exists():
        return {}
    try:
        return yaml.safe_load(rules_file.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _resolve_project(ecosystem: EcosystemMap, project_name: str | None, start_path: Path) -> ProjectInfo:
    if project_name:
        if project_name in ecosystem.projects:
            return ecosystem.projects[project_name]
        # Case-insensitive fallback
        for name, proj in ecosystem.projects.items():
            if name.lower() == project_name.lower():
                return proj
        raise ValueError(
            f"Project '{project_name}' not found. Available: {list(ecosystem.projects.keys())}"
        )
    # Default to project matching start_path
    resolved = str(start_path.resolve())
    for proj in ecosystem.projects.values():
        if str(Path(proj.root_path).resolve()) == resolved:
            return proj
        for wt in proj.worktrees.values():
            if str(Path(wt.path).resolve()) == resolved:
                return proj
    if ecosystem.projects:
        return next(iter(ecosystem.projects.values()))
    raise ValueError(f"No project discovered at {start_path}")


def _resolve_version_path(project: ProjectInfo, version_ref: str) -> str:
    if version_ref in project.worktrees:
        return project.worktrees[version_ref].path
    return project.root_path


def _check_target_constraints(
    rules: dict[str, Any],
    project_name: str,
    target_version: str,
    file_paths: list[str],
) -> list[str]:
    """Check version-specific business rules / protected paths from `.versionsync/rules.yaml`."""
    constraints: list[str] = []
    version_rules = rules.get("version_constraints", {}).get(target_version, {})
    if isinstance(version_rules, dict):
        for note in version_rules.get("notes", []):
            constraints.append(str(note))
        for protected in version_rules.get("protected_paths", []):
            if any(protected in fp.replace("\\", "/") for fp in file_paths):
                constraints.append(
                    f"Protected path matched (`{protected}`) on `{target_version}` — semantic port required to preserve target behavior."
                )
    proj_rules = rules.get("project_constraints", {}).get(project_name, {}).get(target_version, {})
    if isinstance(proj_rules, dict):
        for note in proj_rules.get("notes", []):
            constraints.append(str(note))
    return constraints


def build_sync_plan(
    *,
    start_path: str | Path,
    source_version: str,
    target_version: str,
    project_name: str | None = None,
    category_filter: str = "all",
    max_commits: int = 30,
    dry_run: bool = True,
    storage_dir: str | Path | None = None,
    save_to_registry: bool = True,
) -> SyncPlan:
    """Execute the 9-step VersionSync analysis pipeline safely without mutating any code."""
    start = Path(start_path).resolve()
    ecosystem = discover_ecosystem(start)
    project = _resolve_project(ecosystem, project_name, start)

    source_path = _resolve_version_path(project, source_version)
    target_path = _resolve_version_path(project, target_version)

    reg_dir = Path(storage_dir) if storage_dir else (Path(project.root_path) / ".versionsync")
    rules = load_version_rules(reg_dir)

    # Step 1: Inspect branch, commit, and dirty working tree state
    source_commit = git_ops.get_head_commit(source_path, source_version)
    target_commit = git_ops.get_head_commit(target_path, target_version)
    target_mod, target_untracked = git_ops.get_working_tree_status(target_path)
    target_dirty_set = {p.replace("\\", "/") for p in (*target_mod, *target_untracked)}

    target_dirty_warnings: list[str] = []
    if target_dirty_set:
        target_dirty_warnings.append(
            f"Target worktree `{target_path}` ({target_version}) has {len(target_dirty_set)} uncommitted file(s). "
            "VersionSync will NEVER overwrite or reset uncommitted target edits."
        )

    # Step 2: Load Graphify graphs separately for source and target versions
    source_graph = VersionGraph.load(source_path)
    target_graph = VersionGraph.load(target_path)

    # Step 3: Git Diff + AST analysis between target_version and source_version
    commits = git_ops.get_commits_between(
        source_path, target_version, source_version, max_count=max_commits
    )
    name_status = git_ops.get_diff_name_status(source_path, target_version, source_version)
    numstat = git_ops.get_diff_numstat(source_path, target_version, source_version)

    # Pre-fetch commit file lists so we only AST-diff files in the inspected commit window
    commit_file_map: dict[str, list[str]] = {}
    relevant_paths: set[str] | None = None
    if commits:
        relevant_paths = set()
        for c in commits:
            cfiles = git_ops.get_commit_files(source_path, c["hash"])
            commit_file_map[c["hash"]] = cfiles
            relevant_paths.update(cfiles)

    file_changes_map: dict[str, FileChange] = {}
    for entry in name_status:
        fpath = entry["path"]
        # Skip generated graphify / lock noise and files outside the inspected commit window
        if fpath.startswith("graphify-out/"):
            continue
        if relevant_paths is not None and fpath not in relevant_paths:
            continue
        src_code = git_ops.get_file_at_ref(source_path, source_version, fpath)
        tgt_code = git_ops.get_file_at_ref(source_path, target_version, fpath)
        syms = ast_analyzer.diff_symbols(tgt_code, src_code, fpath)
        cats = ast_analyzer.classify_file(fpath, syms)
        adds, dels = numstat.get(fpath, (0, 0))
        file_changes_map[fpath] = FileChange(
            path=fpath,
            status=entry["status"],
            old_path=entry.get("old_path"),
            additions=adds,
            deletions=dels,
            categories=cats,
            symbols=syms,
        )

    # Step 4: Group changes by commit (or single diff bundle if no commit history) and classify
    wanted_cat = CATEGORY_MAP.get(category_filter.lower())
    change_records: list[ChangeRecord] = []
    safety_blocked = False
    safety_reasons: list[str] = []

    if commits:
        grouped_items: list[tuple[list[str], str, list[FileChange]]] = []
        for c in commits:
            c_files = [
                file_changes_map[f]
                for f in commit_file_map.get(c["hash"], [])
                if f in file_changes_map
            ]
            if not c_files:
                continue
            grouped_items.append(([c["short_hash"]], c["subject"], c_files))
    elif file_changes_map:
        grouped_items = [
            (
                [source_commit or source_version],
                f"Diff {source_version} -> {target_version}",
                list(file_changes_map.values()),
            )
        ]
    else:
        grouped_items = []

    for commit_hashes, title, fchanges in grouped_items:
        primary_cat = ast_analyzer.classify_commit_subject(title, fchanges)
        all_cats = {primary_cat}
        for fc in fchanges:
            all_cats.update(fc.categories)

        if wanted_cat is not None and wanted_cat not in all_cats:
            continue

        seed = f"{','.join(commit_hashes)}:{title}"
        change_id = ast_analyzer.generate_change_id(project.name, source_version, seed)

        # Step 5: Match target equivalents and blast-radius dependents via Graphify
        matches = [
            find_semantic_equivalent(fc.path, source_graph, target_graph, target_path)
            for fc in fchanges
        ]

        # Step 6 & 7: Choose Cherry-pick vs Semantic Port vs Manual Review + preserve target rules
        fpaths = [fc.path for fc in fchanges]
        overlapping_dirty = sorted(
            {p.replace("\\", "/") for p in fpaths} & target_dirty_set
        )
        constraints = _check_target_constraints(rules, project.name, target_version, fpaths)

        risks: list[str] = []
        if overlapping_dirty:
            risks.append(
                f"Target has uncommitted edits in overlapping file(s): {', '.join(overlapping_dirty)}"
            )
        if primary_cat == ChangeCategory.DATABASE or ChangeCategory.DATABASE in all_cats:
            risks.append(
                "Database schema/migration change detected — verify Alembic/Prisma revision chain and data safety."
            )
        if primary_cat == ChangeCategory.API or ChangeCategory.API in all_cats:
            risks.append(
                "API/Schema contract change — check Web, Mobile, and Admin compatibility."
            )

        all_exact = all(m.target_file == m.source_file for m in matches)
        has_renamed_or_missing = any(m.target_file != m.source_file for m in matches)

        if overlapping_dirty:
            strategy = SyncStrategy.MANUAL_REVIEW
            strategy_reason = (
                "Target working tree has uncommitted edits on overlapping files; stopped for user confirmation."
            )
            status = SyncStatus.CONFLICT
            safety_blocked = True
            safety_reasons.append(
                f"{change_id}: overlapping dirty files in target ({', '.join(overlapping_dirty)})"
            )
        elif constraints:
            strategy = SyncStrategy.SEMANTIC_PORT
            strategy_reason = "Version-specific constraints/rules apply to target; use Semantic Port."
            status = SyncStatus.PENDING
        elif primary_cat == ChangeCategory.DATABASE:
            strategy = SyncStrategy.SEMANTIC_PORT
            strategy_reason = (
                "Database migrations/models require semantic porting to avoid revision chain conflicts."
            )
            status = SyncStatus.PENDING
        elif has_renamed_or_missing:
            strategy = SyncStrategy.SEMANTIC_PORT
            strategy_reason = (
                "One or more files differ in path or are new in source; Semantic Port recommended."
            )
            status = SyncStatus.OPEN
        elif all_exact:
            clean, reason = git_ops.simulate_patch_clean(
                source_path, target_path, target_version, source_version, fpaths
            )
            if clean:
                strategy = SyncStrategy.CHERRY_PICK
                strategy_reason = f"Exact file structure match & dry-run patch clean: {reason}"
                status = SyncStatus.OPEN
            else:
                strategy = SyncStrategy.SEMANTIC_PORT
                strategy_reason = f"Dry-run patch conflict ({reason[:140]}); use Semantic Port."
                status = SyncStatus.CONFLICT
        else:
            strategy = SyncStrategy.SEMANTIC_PORT
            strategy_reason = "Architectural divergence detected; Semantic Port recommended."
            status = SyncStatus.OPEN

        record = ChangeRecord(
            change_id=change_id,
            project=project.name,
            platform=project.platform,
            source_version=source_version,
            target_version=target_version,
            source_commits=commit_hashes,
            category=primary_cat,
            title=title,
            summary=f"{len(fchanges)} file(s), {sum(len(f.symbols) for f in fchanges)} AST symbol change(s)",
            files=fchanges,
            target_matches=matches,
            strategy=strategy,
            strategy_reason=strategy_reason,
            status=status,
            risks=risks,
            target_constraints=constraints,
            metadata={
                "source_graph_loaded": source_graph.loaded,
                "target_graph_loaded": target_graph.loaded,
                "recommended_tests": DEFAULT_TEST_COMMANDS.get(project.platform, []),
            },
        )
        change_records.append(record)

    # Step 8: Cross-platform impact analysis across Web, Mobile, Admin, AI Service
    impacts = analyze_cross_platform_impact(
        ecosystem, project.name, target_version, change_records
    )
    for rec in change_records:
        if rec.category in {ChangeCategory.API, ChangeCategory.DATABASE, ChangeCategory.FEATURE}:
            rec.cross_platform_impacts = impacts

    # Step 9: Update Change Registry
    if save_to_registry:
        registry = ChangeRegistry(reg_dir)
        for rec in change_records:
            registry.upsert_change(rec)
        registry.record_run(
            command=f"sync-{category_filter}",
            project=project.name,
            source_version=source_version,
            target_version=target_version,
            dry_run=dry_run,
            total_changes=len(change_records),
            summary=f"Analyzed {len(change_records)} change(s); safety_blocked={safety_blocked}",
        )

    return SyncPlan(
        project=project.name,
        platform=project.platform,
        source_version=source_version,
        target_version=target_version,
        source_path=source_path,
        target_path=target_path,
        category_filter=category_filter,
        dry_run=dry_run,
        source_commit=source_commit,
        target_commit=target_commit,
        target_dirty_warnings=target_dirty_warnings,
        changes=change_records,
        cross_platform_impacts=impacts,
        safety_blocked=safety_blocked,
        safety_reasons=safety_reasons,
    )


def apply_safe_changes(
    plan: SyncPlan,
    *,
    change_ids: list[str] | None = None,
    storage_dir: str | Path | None = None,
) -> list[SyncExecutionResult]:
    """
    Apply ONLY clean CHERRY_PICK changes via `git apply` (never commit, push, merge, or reset).
    SEMANTIC_PORT and MANUAL_REVIEW items are never overwritten automatically.
    """
    reg_dir = Path(storage_dir) if storage_dir else (Path(plan.target_path) / ".versionsync")
    registry = ChangeRegistry(reg_dir)
    results: list[SyncExecutionResult] = []
    test_cmds = DEFAULT_TEST_COMMANDS.get(plan.platform, [])

    selected = [
        ch
        for ch in plan.changes
        if not change_ids or ch.change_id in change_ids
    ]

    for ch in selected:
        if ch.strategy != SyncStrategy.CHERRY_PICK:
            results.append(
                SyncExecutionResult(
                    change_id=ch.change_id,
                    strategy=ch.strategy,
                    applied=False,
                    new_status=ch.status,
                    message=(
                        f"Skipped auto-apply: strategy is `{ch.strategy.value}`. "
                        "Use Semantic Port workflow via Agent/Developer and run verification tests."
                    ),
                    test_commands=test_cmds,
                )
            )
            continue

        fpaths = [f.path for f in ch.files]
        diff_proc = git_ops.run_git(
            plan.source_path,
            ["diff", f"{plan.target_version}...{plan.source_version}", "--", *fpaths],
            check=False,
        )
        if diff_proc.returncode != 0 or not diff_proc.stdout.strip():
            results.append(
                SyncExecutionResult(
                    change_id=ch.change_id,
                    strategy=ch.strategy,
                    applied=False,
                    new_status=SyncStatus.CONFLICT,
                    message="Failed to generate patch diff from source.",
                )
            )
            continue

        # Double-check patch cleanly applies before writing anything
        check_proc = subprocess.run(
            ["git", "-C", plan.target_path, "apply", "--check"],
            input=diff_proc.stdout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if check_proc.returncode != 0:
            registry.set_status(
                ch.change_id,
                plan.target_version,
                SyncStatus.CONFLICT,
                notes=f"Auto-apply blocked: {check_proc.stderr.strip()[:200]}",
            )
            results.append(
                SyncExecutionResult(
                    change_id=ch.change_id,
                    strategy=ch.strategy,
                    applied=False,
                    new_status=SyncStatus.CONFLICT,
                    message=f"Blocked by conflict check: {check_proc.stderr.strip()}",
                )
            )
            continue

        apply_proc = subprocess.run(
            ["git", "-C", plan.target_path, "apply"],
            input=diff_proc.stdout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if apply_proc.returncode == 0:
            registry.set_status(
                ch.change_id,
                plan.target_version,
                SyncStatus.PORTED,
                notes="Applied cleanly via safe git apply (uncommitted for review).",
            )
            results.append(
                SyncExecutionResult(
                    change_id=ch.change_id,
                    strategy=ch.strategy,
                    applied=True,
                    new_status=SyncStatus.PORTED,
                    message="Patch applied to target working tree (NOT committed). Run tests and review diff.",
                    test_commands=test_cmds,
                )
            )
        else:
            registry.set_status(
                ch.change_id,
                plan.target_version,
                SyncStatus.CONFLICT,
                notes=f"Apply error: {apply_proc.stderr.strip()[:200]}",
            )
            results.append(
                SyncExecutionResult(
                    change_id=ch.change_id,
                    strategy=ch.strategy,
                    applied=False,
                    new_status=SyncStatus.CONFLICT,
                    message=f"git apply failed: {apply_proc.stderr.strip()}",
                )
            )

    return results
