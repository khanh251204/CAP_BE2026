"""Safe-by-default Git and Git Worktree operations."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from version_sync.models import WorktreeInfo


class GitError(RuntimeError):
    """Raised when a git command fails."""


def run_git(
    repo_path: str | Path,
    args: list[str],
    *,
    check: bool = True,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    """Run a read-only or explicitly approved git command safely without shell=True."""
    cmd = ["git", "-C", str(repo_path), *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise GitError(
            f"git {' '.join(args)} failed in {repo_path}: {proc.stderr.strip()}"
        )
    return proc


def is_git_repo(path: str | Path) -> bool:
    p = Path(path)
    if not p.exists():
        return False
    proc = run_git(p, ["rev-parse", "--is-inside-work-tree"], check=False)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def get_current_branch(repo_path: str | Path) -> str:
    proc = run_git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else "HEAD"


def get_head_commit(repo_path: str | Path, ref: str = "HEAD") -> str:
    proc = run_git(repo_path, ["rev-parse", "--short", ref], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def get_full_commit(repo_path: str | Path, ref: str = "HEAD") -> str:
    proc = run_git(repo_path, ["rev-parse", ref], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def list_branches(repo_path: str | Path) -> list[str]:
    proc = run_git(
        repo_path,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads/"],
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def get_working_tree_status(repo_path: str | Path) -> tuple[list[str], list[str]]:
    """Return (modified_or_staged_files, untracked_files) without mutating anything."""
    proc = run_git(repo_path, ["status", "--porcelain"], check=False)
    if proc.returncode != 0:
        return [], []
    modified: list[str] = []
    untracked: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        file_path = line[3:].strip()
        if " -> " in file_path:
            file_path = file_path.split(" -> ", 1)[1].strip()
        if code == "??":
            untracked.append(file_path)
        else:
            modified.append(file_path)
    return modified, untracked


def _read_graphify_commit(worktree_path: Path) -> tuple[bool, str | None]:
    graph_file = worktree_path / "graphify-out" / "graph.json"
    if not graph_file.exists():
        return False, None
    try:
        # Read only built_at_commit quickly if possible, fallback to json load
        with graph_file.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return True, data.get("built_at_commit")
    except Exception:
        return True, None


def list_worktrees(repo_path: str | Path) -> list[WorktreeInfo]:
    """Parse `git worktree list --porcelain` and enrich with dirty/graphify status."""
    proc = run_git(repo_path, ["worktree", "list", "--porcelain"], check=False)
    if proc.returncode != 0:
        return []

    worktrees: list[WorktreeInfo] = []
    current: dict[str, Any] = {}

    def _flush() -> None:
        if not current.get("path"):
            return
        wt_path = Path(current["path"])
        branch = current.get("branch", "detached")
        commit = current.get("commit", "")[:7]
        is_bare = bool(current.get("bare", False))
        modified, untracked = (
            ([], []) if is_bare or not wt_path.exists() else get_working_tree_status(wt_path)
        )
        has_graph, graph_commit = (
            _read_graphify_commit(wt_path) if wt_path.exists() else (False, None)
        )
        worktrees.append(
            WorktreeInfo(
                path=str(wt_path),
                branch=branch,
                commit=commit,
                is_bare=is_bare,
                is_dirty=bool(modified or untracked),
                modified_files=modified,
                untracked_files=untracked,
                has_graphify=has_graph,
                graphify_commit=graph_commit,
            )
        )

    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            _flush()
            current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[len("worktree ") :].strip()
        elif line.startswith("HEAD "):
            current["commit"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            current["branch"] = ref.removeprefix("refs/heads/")
        elif line == "bare":
            current["bare"] = True
        elif line == "detached":
            current["branch"] = "detached"
    _flush()
    return worktrees


def get_merge_base(repo_path: str | Path, ref_a: str, ref_b: str) -> str:
    proc = run_git(repo_path, ["merge-base", ref_a, ref_b], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def get_commits_between(
    repo_path: str | Path,
    target_ref: str,
    source_ref: str,
    max_count: int = 100,
) -> list[dict[str, str]]:
    """Return commits in source_ref that are not in target_ref (target_ref..source_ref)."""
    fmt = "%H%x1f%h%x1f%s%x1f%an%x1f%aI"
    proc = run_git(
        repo_path,
        [
            "log",
            f"--max-count={max_count}",
            f"--pretty=format:{fmt}",
            f"{target_ref}..{source_ref}",
        ],
        check=False,
    )
    if proc.returncode != 0:
        return []
    commits: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 5:
            commits.append(
                {
                    "hash": parts[0],
                    "short_hash": parts[1],
                    "subject": parts[2],
                    "author": parts[3],
                    "date": parts[4],
                }
            )
    return commits


def get_diff_name_status(
    repo_path: str | Path,
    target_ref: str,
    source_ref: str,
    use_merge_base: bool = True,
) -> list[dict[str, str]]:
    """Return file-level diff status between target_ref and source_ref."""
    spec = f"{target_ref}...{source_ref}" if use_merge_base else f"{target_ref}..{source_ref}"
    proc = run_git(repo_path, ["diff", "--name-status", spec], check=False)
    if proc.returncode != 0:
        return []
    entries: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if not parts:
            continue
        raw_status = parts[0].strip()
        if raw_status.startswith("R") and len(parts) >= 3:
            entries.append({"status": "R", "old_path": parts[1], "path": parts[2]})
        elif len(parts) >= 2:
            entries.append({"status": raw_status[0], "path": parts[1]})
    return entries


def get_diff_numstat(
    repo_path: str | Path,
    target_ref: str,
    source_ref: str,
    use_merge_base: bool = True,
) -> dict[str, tuple[int, int]]:
    spec = f"{target_ref}...{source_ref}" if use_merge_base else f"{target_ref}..{source_ref}"
    proc = run_git(repo_path, ["diff", "--numstat", spec], check=False)
    stats: dict[str, tuple[int, int]] = {}
    if proc.returncode != 0:
        return stats
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            add = int(parts[0]) if parts[0].isdigit() else 0
            rem = int(parts[1]) if parts[1].isdigit() else 0
            stats[parts[-1]] = (add, rem)
    return stats


def get_file_at_ref(repo_path: str | Path, ref: str, file_path: str) -> str | None:
    """Read file content at a specific git ref without touching the working tree."""
    norm_path = file_path.replace("\\", "/")
    proc = run_git(repo_path, ["show", f"{ref}:{norm_path}"], check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def get_commit_files(repo_path: str | Path, commit_hash: str) -> list[str]:
    proc = run_git(
        repo_path,
        ["diff-tree", "--no-commit-id", "--name-only", "-r", commit_hash],
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def simulate_patch_clean(
    source_repo_path: str | Path,
    target_repo_path: str | Path,
    target_ref: str,
    source_ref: str,
    file_paths: list[str],
) -> tuple[bool, str]:
    """Dry-run check whether a patch for specific files applies cleanly on target working tree."""
    if not file_paths:
        return False, "No files to test patch."
    diff_proc = run_git(
        source_repo_path,
        ["diff", f"{target_ref}...{source_ref}", "--", *file_paths],
        check=False,
    )
    if diff_proc.returncode != 0 or not diff_proc.stdout.strip():
        return False, "Empty or invalid diff."

    check_proc = subprocess.run(
        ["git", "-C", str(target_repo_path), "apply", "--check", "--3way"],
        input=diff_proc.stdout,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if check_proc.returncode == 0:
        return True, "Patch applies cleanly on target."
    # Fallback without --3way (works even on shallow/unindexed trees)
    check_plain = subprocess.run(
        ["git", "-C", str(target_repo_path), "apply", "--check"],
        input=diff_proc.stdout,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if check_plain.returncode == 0:
        return True, "Patch applies cleanly on target."
    err = (check_plain.stderr or check_proc.stderr).strip()
    return False, err or "Patch conflicts with target."


def get_ahead_behind(
    repo_path: str | Path, base_ref: str, head_ref: str
) -> tuple[int, int]:
    """Return (behind, ahead) commit counts between base_ref and head_ref."""
    proc = run_git(
        repo_path,
        ["rev-list", "--left-right", "--count", f"{base_ref}...{head_ref}"],
        check=False,
    )
    if proc.returncode != 0:
        return 0, 0
    parts = proc.stdout.strip().split()
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), int(parts[1])
    return 0, 0
