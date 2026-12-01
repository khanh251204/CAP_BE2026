# VersionSync Agent

**VersionSync Agent** is a modular, safety-first, multi-platform synchronization engine and Codex Agent Skill designed to analyze, plan, port, verify, and audit changes across multiple versions/branches (e.g., `v2.1 <-> v1.1`) of a software ecosystem.

## Architecture

```text
[Workspace: Monorepo or Multi-Repo + Git Worktrees]
   ├─ BE (v1.1) <-> BE-v2 (v2.1)            [Backend API + AI + Alembic DB]
   ├─ Admin (v1.1) <-> Admin-v2 (v2.1)      [Admin Dashboard - React/Vite]
   ├─ VoiceCashBook (v1.1) <-> VoiceCash-v2 [Mobile App - React Native/Expo]
   └─ speech-api                            [AI / Speech Microservice]
                        │
                        ▼
        [1. discovery.py] Auto-detects topology, platforms, worktrees, dependencies
                        │
                        ▼
        [2. git_ops.py + ast_analyzer.py] Git Diff + Python AST + TS/JS Symbol Diff
                        │
                        ▼
        [3. graphify_bridge.py] Per-version Graphify graphs + Semantic Component Matcher
                        │
                        ▼
        [4. impact_analyzer.py] Cross-Platform API/Schema/DB Blast-Radius Scanner
                        │
                        ▼
        [5. planner.py] Strategy Engine (CHERRY_PICK vs SEMANTIC_PORT vs MANUAL_REVIEW)
                        │
                        ▼
        [6. registry.py] SQLite + YAML Change Registry (per-version independent status)
```

## Directory Layout

```text
version_sync/
├── __init__.py          # Package metadata
├── __main__.py          # Entry point for `python -m version_sync`
├── models.py            # Pydantic models (EcosystemMap, ChangeRecord, SyncPlan, etc.)
├── discovery.py         # Monorepo & multi-repo + multi-platform auto-discovery
├── git_ops.py           # Safe-by-default Git & Git Worktree wrapper
├── ast_analyzer.py      # Python AST + TS/JS structural diff & change classification
├── graphify_bridge.py   # Per-version Graphify loader & semantic equivalent matching
├── impact_analyzer.py   # Cross-platform impact analysis (Backend -> Admin/Mobile/Web/AI)
├── registry.py          # SQLite + YAML Change Registry
├── planner.py           # 9-step sync pipeline, strategy selector & safety gate
├── cli.py               # Typer + Rich CLI (9 commands + helpers)
└── README.md            # This guide

.agents/skills/version-sync/
├── SKILL.md             # Codex Agent Skill instructions & safety workflow
└── references/
    └── commands.md      # Slash-command to CLI mapping

tests/version_sync/
└── test_version_sync.py # End-to-end unit & integration test suite
```

## Installation & Setup

No extra dependencies beyond the existing backend `.venv` (`typer`, `rich`, `pydantic`, `PyYAML`, `pytest`) are required.

```powershell
# Verify CLI works
.\.venv\Scripts\python.exe -m version_sync --help

# Optional: initialize version-specific preservation rules (.versionsync/rules.yaml)
.\.venv\Scripts\python.exe -m version_sync init-rules --path .
```

## Usage

### 1. Inspect Ecosystem & Worktrees (`/version-status`)
```powershell
.\.venv\Scripts\python.exe -m version_sync version-status --path .
```

### 2. Compare Two Versions (`/compare-version`)
```powershell
.\.venv\Scripts\python.exe -m version_sync compare-version --source v2.1 --target v1.1 --project BE
```

### 3. Plan Sync by Category (Dry-Run by Default)
```powershell
.\.venv\Scripts\python.exe -m version_sync sync-all --source v2.1 --target v1.1 --project BE
.\.venv\Scripts\python.exe -m version_sync sync-bug --source v2.1 --target v1.1 --project BE
.\.venv\Scripts\python.exe -m version_sync sync-ui --source v2.1 --target v1.1 --project Admin
.\.venv\Scripts\python.exe -m version_sync sync-feature --source v2.1 --target v1.1 --project VoiceCashBook
.\.venv\Scripts\python.exe -m version_sync sync-api --source v2.1 --target v1.1 --project BE
.\.venv\Scripts\python.exe -m version_sync sync-db --source v2.1 --target v1.1 --project BE
```

### 4. Apply Approved Safe Cherry-Pick (Optional, Never Auto-Commits)
```powershell
.\.venv\Scripts\python.exe -m version_sync sync-bug --source v2.1 --target v1.1 --project BE --apply --change-id CHG-BE-XXXXXXXX
```

### 5. Track & Audit Sync Registry (`/audit-sync`)
```powershell
.\.venv\Scripts\python.exe -m version_sync audit-sync --target v1.1
.\.venv\Scripts\python.exe -m version_sync mark-status CHG-BE-XXXXXXXX --target v1.1 --status VERIFIED --notes "Passed pytest"
```

## Safety Guarantees

- **Dry-run by default**: No files are modified unless `--apply` is explicitly passed.
- **No destructive git commands**: Never runs `git commit`, `git push`, `git merge`, `git reset`, or `git checkout --`.
- **Dirty working tree protection**: Automatically flags `CONFLICT` and blocks auto-apply if target has uncommitted edits on overlapping files.
- **Architectural preservation**: Enforces `.versionsync/rules.yaml` constraints and routes DB migrations, renamed components, and constrained paths to **Semantic Port**.

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/version_sync -v
```
