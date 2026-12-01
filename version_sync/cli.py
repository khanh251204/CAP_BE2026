"""Typer + Rich CLI implementing all VersionSync Agent commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from version_sync import git_ops
from version_sync.discovery import discover_ecosystem
from version_sync.models import SyncPlan, SyncStatus
from version_sync.planner import apply_safe_changes, build_sync_plan
from version_sync.registry import ChangeRegistry

app = typer.Typer(
    name="versionsync",
    help="VersionSync Agent — Multi-platform, Graphify-aware version synchronization CLI.",
    no_args_is_help=True,
)
console = Console()


def _render_sync_plan(plan: SyncPlan, as_json: bool) -> None:
    if as_json:
        typer.echo(plan.model_dump_json(indent=2))
        return

    mode = "DRY-RUN (Analysis Only — No Files Modified)" if plan.dry_run else "APPLY MODE (Safe Patch Only — No Auto-Commit)"
    header = (
        f"[bold]Project:[/bold] {plan.project} ({plan.platform.value})\n"
        f"[bold]Direction:[/bold] {plan.source_version} ({plan.source_commit}) -> {plan.target_version} ({plan.target_commit})\n"
        f"[bold]Filter:[/bold] {plan.category_filter} | [bold]Mode:[/bold] {mode}\n"
        f"[bold]Source Path:[/bold] {plan.source_path}\n"
        f"[bold]Target Path:[/bold] {plan.target_path}"
    )
    console.print(Panel(header, title="VersionSync Plan", border_style="cyan"))

    for warn in plan.target_dirty_warnings:
        console.print(f"[yellow]WARNING:[/yellow] {warn}")

    if plan.safety_blocked:
        console.print("[bold red]SAFETY GATE TRIGGERED:[/bold red]")
        for reason in plan.safety_reasons:
            console.print(f"  - {reason}")

    if not plan.changes:
        console.print("[green]No unsynced changes matched this filter.[/green]")
    else:
        tbl = Table(title=f"Detected Changes ({len(plan.changes)})", show_lines=True)
        tbl.add_column("Change ID", style="cyan", no_wrap=True)
        tbl.add_column("Category", style="magenta")
        tbl.add_column("Strategy", style="yellow")
        tbl.add_column("Status", style="green")
        tbl.add_column("Title & Files")
        tbl.add_column("Target Match / Risks")

        for ch in plan.changes:
            files_preview = ", ".join(f.path for f in ch.files[:3])
            if len(ch.files) > 3:
                files_preview += f" (+{len(ch.files) - 3} more)"
            matches_preview = []
            for m in ch.target_matches[:2]:
                tgt = m.target_file or "<NEW>"
                matches_preview.append(f"{m.source_file} -> {tgt} ({m.confidence:.0%})")
            risks_text = "\n".join(f"! {r}" for r in ch.risks[:2])
            detail = "\n".join(matches_preview)
            if risks_text:
                detail = f"{detail}\n[red]{risks_text}[/red]" if detail else f"[red]{risks_text}[/red]"

            tbl.add_row(
                ch.change_id,
                ch.category.value,
                ch.strategy.value,
                ch.status.value,
                f"[bold]{ch.title}[/bold]\n[dim]{files_preview}[/dim]",
                detail,
            )
        console.print(tbl)

    if plan.cross_platform_impacts:
        imp_tbl = Table(title="Cross-Platform Impact Analysis", show_lines=True)
        imp_tbl.add_column("Target Project", style="cyan")
        imp_tbl.add_column("Platform", style="magenta")
        imp_tbl.add_column("Severity", style="red")
        imp_tbl.add_column("Reason & Matched References")
        imp_tbl.add_column("Recommendation")
        for imp in plan.cross_platform_impacts:
            refs = ", ".join(imp.matched_references[:5])
            files = ", ".join(imp.affected_files[:3])
            info = imp.reason
            if refs:
                info += f"\n[dim]Refs: {refs}[/dim]"
            if files:
                info += f"\n[dim]Files: {files}[/dim]"
            imp_tbl.add_row(
                imp.target_project,
                imp.target_platform.value,
                imp.severity.upper(),
                info,
                imp.recommendation,
            )
        console.print(imp_tbl)


@app.command("version-status")
def version_status(
    path: str = typer.Option(".", "--path", "-p", help="Workspace or repository path."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
) -> None:
    """[/version-status] Show discovered multi-platform ecosystem, worktrees, branches, dirty state, and Graphify status."""
    eco = discover_ecosystem(path)
    if as_json:
        typer.echo(eco.model_dump_json(indent=2))
        return

    console.print(
        Panel(
            f"[bold]Workspace Root:[/bold] {eco.workspace_root}\n"
            f"[bold]Topology:[/bold] {eco.topology.value}\n"
            f"[bold]Projects Discovered:[/bold] {len(eco.projects)}",
            title="VersionSync Ecosystem Status",
            border_style="blue",
        )
    )

    tbl = Table(title="Platforms & Version Worktrees", show_lines=True)
    tbl.add_column("Project", style="cyan")
    tbl.add_column("Platform", style="magenta")
    tbl.add_column("Stack")
    tbl.add_column("Worktrees / Versions")
    tbl.add_column("Dependencies")

    for proj in eco.projects.values():
        wt_lines = []
        if proj.worktrees:
            for branch, wt in proj.worktrees.items():
                dirty_str = (
                    f"[yellow]dirty ({len(wt.modified_files)}M/{len(wt.untracked_files)}U)[/yellow]"
                    if wt.is_dirty
                    else "[green]clean[/green]"
                )
                graph_str = (
                    f"[green]graph:{(wt.graphify_commit or 'ok')[:7]}[/green]"
                    if wt.has_graphify
                    else "[dim]no-graph[/dim]"
                )
                wt_lines.append(f"[bold]{branch}[/bold] ({wt.commit}) {dirty_str} {graph_str}\n  [dim]{wt.path}[/dim]")
        else:
            wt_lines.append(f"[dim]non-git ({proj.root_path})[/dim]")

        tbl.add_row(
            proj.name,
            proj.platform.value,
            ", ".join(proj.tech_stack) or "-",
            "\n".join(wt_lines),
            ", ".join(proj.depends_on) or "-",
        )
    console.print(tbl)


@app.command("compare-version")
def compare_version(
    source: str = typer.Option(..., "--source", "-s", help="Source version/branch (e.g. v2.1)."),
    target: str = typer.Option(..., "--target", "-t", help="Target version/branch (e.g. v1.1)."),
    project: Optional[str] = typer.Option(None, "--project", help="Project name (e.g. BE, Admin, VoiceCashBook)."),
    path: str = typer.Option(".", "--path", "-p", help="Workspace path."),
    max_commits: int = typer.Option(30, "--max-commits", help="Max commits to inspect."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
) -> None:
    """[/compare-version] Compare two versions with Git Diff, AST, Graphify, and Cross-Platform Impact (read-only)."""
    plan = build_sync_plan(
        start_path=path,
        source_version=source,
        target_version=target,
        project_name=project,
        category_filter="all",
        max_commits=max_commits,
        dry_run=True,
        save_to_registry=False,
    )
    if as_json:
        typer.echo(plan.model_dump_json(indent=2))
        return

    behind, ahead = git_ops.get_ahead_behind(plan.source_path, target, source)
    console.print(
        f"[bold]Commit Divergence:[/bold] `{source}` is [green]+{ahead}[/green] ahead / [yellow]-{behind}[/yellow] behind `{target}`."
    )
    _render_sync_plan(plan, as_json=False)


def _run_sync_command(
    category: str,
    source: str,
    target: str,
    project: Optional[str],
    path: str,
    apply: bool,
    change_id: Optional[str],
    max_commits: int,
    as_json: bool,
) -> None:
    plan = build_sync_plan(
        start_path=path,
        source_version=source,
        target_version=target,
        project_name=project,
        category_filter=category,
        max_commits=max_commits,
        dry_run=not apply,
        save_to_registry=True,
    )
    _render_sync_plan(plan, as_json=as_json)

    if apply:
        if plan.safety_blocked and not change_id:
            console.print(
                "[bold red]Apply aborted due to safety gate.[/bold red] "
                "Resolve target conflicts or specify a non-conflicting `--change-id`."
            )
            raise typer.Exit(code=2)
        ids = [change_id] if change_id else None
        results = apply_safe_changes(plan, change_ids=ids)
        if as_json:
            typer.echo(json.dumps([r.model_dump() for r in results], indent=2))
        else:
            for r in results:
                color = "green" if r.applied else "yellow"
                console.print(f"[{color}]{r.change_id}[/{color}] ({r.new_status.value}): {r.message}")


def _make_sync_cmd(cat: str, doc: str):
    def _cmd(
        source: str = typer.Option(..., "--source", "-s", help="Source version/branch."),
        target: str = typer.Option(..., "--target", "-t", help="Target version/branch."),
        project: Optional[str] = typer.Option(None, "--project", help="Project name."),
        path: str = typer.Option(".", "--path", "-p", help="Workspace path."),
        apply: bool = typer.Option(
            False,
            "--apply",
            help="Explicitly apply safe CHERRY_PICK patches (never commits/pushes/merges).",
        ),
        change_id: Optional[str] = typer.Option(None, "--change-id", help="Apply only a specific Change ID."),
        max_commits: int = typer.Option(30, "--max-commits", help="Max commits to analyze."),
        as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
    ) -> None:
        _run_sync_command(cat, source, target, project, path, apply, change_id, max_commits, as_json)

    _cmd.__doc__ = doc
    return _cmd


app.command("sync-all")(_make_sync_cmd("all", "[/sync-all] Analyze and sync all change categories."))
app.command("sync-bug")(_make_sync_cmd("bug", "[/sync-bug] Analyze and sync bug fixes."))
app.command("sync-ui")(_make_sync_cmd("ui", "[/sync-ui] Analyze and sync UI/UX changes."))
app.command("sync-feature")(_make_sync_cmd("feature", "[/sync-feature] Analyze and sync new features."))
app.command("sync-api")(_make_sync_cmd("api", "[/sync-api] Analyze and sync Backend/API changes."))
app.command("sync-db")(_make_sync_cmd("db", "[/sync-db] Analyze and sync Database/schema changes."))


@app.command("audit-sync")
def audit_sync(
    path: str = typer.Option(".", "--path", "-p", help="Repository path containing `.versionsync`."),
    project: Optional[str] = typer.Option(None, "--project", help="Filter by project."),
    target: Optional[str] = typer.Option(None, "--target", "-t", help="Filter by target version."),
    all_entries: bool = typer.Option(False, "--all", help="Show all entries including VERIFIED/NOT_APPLICABLE."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
) -> None:
    """[/audit-sync] Audit unsynced (OPEN, PENDING, CONFLICT) changes in the Change Registry."""
    reg_dir = Path(path).resolve() / ".versionsync"
    registry = ChangeRegistry(reg_dir)
    rows = registry.list_changes(
        project=project,
        target_version=target,
        only_unsynced=not all_entries,
    )
    if as_json:
        typer.echo(json.dumps(rows, indent=2, ensure_ascii=False))
        return

    if not rows:
        console.print("[green]Audit clean: no unsynced changes in registry.[/green]")
        return

    tbl = Table(title=f"Change Registry Audit ({len(rows)} entries)", show_lines=True)
    tbl.add_column("Change ID", style="cyan")
    tbl.add_column("Project")
    tbl.add_column("Source -> Target")
    tbl.add_column("Category", style="magenta")
    tbl.add_column("Status", style="yellow")
    tbl.add_column("Strategy")
    tbl.add_column("Title & Notes")

    for r in rows:
        title_notes = r["title"]
        if r.get("notes"):
            title_notes += f"\n[dim]{r['notes']}[/dim]"
        tbl.add_row(
            r["change_id"],
            r["project"],
            f"{r['source_version']} -> {r['target_version']}",
            r["category"],
            r["status"],
            r["strategy"],
            title_notes,
        )
    console.print(tbl)


@app.command("mark-status")
def mark_status(
    change_id: str = typer.Argument(..., help="Change ID (e.g. CHG-BE-1234ABCD)."),
    target: str = typer.Option(..., "--target", "-t", help="Target version (e.g. v1.1)."),
    status: SyncStatus = typer.Option(..., "--status", help="New status: OPEN|PENDING|PORTED|VERIFIED|NOT_APPLICABLE|CONFLICT."),
    notes: str = typer.Option("", "--notes", "-n", help="Optional audit notes."),
    path: str = typer.Option(".", "--path", "-p", help="Repository path containing `.versionsync`."),
) -> None:
    """Update a Change ID's independent status for a specific target version."""
    reg_dir = Path(path).resolve() / ".versionsync"
    registry = ChangeRegistry(reg_dir)
    ok = registry.set_status(change_id, target, status, notes=notes)
    if ok:
        console.print(f"[green]Updated {change_id} on {target} -> {status.value}[/green]")
    else:
        console.print(f"[red]Entry not found for {change_id} on {target}.[/red]")
        raise typer.Exit(code=1)


@app.command("init-rules")
def init_rules(
    path: str = typer.Option(".", "--path", "-p", help="Repository path."),
) -> None:
    """Scaffold `.versionsync/rules.yaml` with version-specific preservation rules."""
    reg_dir = Path(path).resolve() / ".versionsync"
    reg_dir.mkdir(parents=True, exist_ok=True)
    rules_file = reg_dir / "rules.yaml"
    if rules_file.exists():
        console.print(f"[yellow]{rules_file} already exists (not overwritten).[/yellow]")
        return

    template = {
        "version_constraints": {
            "v1.1": {
                "notes": [
                    "Preserve Capstone 1 scope: maximum 7 core AI intents.",
                    "Do not overwrite v1.1-specific business rules or uncommitted local changes.",
                ],
                "protected_paths": [
                    "app/ai/core/router.py",
                    "app/ai/prompts/",
                ],
            },
            "v2.1": {
                "notes": [
                    "Preserve Capstone 2 extended intents and BOM/OCR features.",
                ],
                "protected_paths": [],
            },
        }
    }
    rules_file.write_text(
        yaml.safe_dump(template, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    console.print(f"[green]Created {rules_file}[/green]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
