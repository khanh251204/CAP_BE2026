---
name: version-sync
description: Multi-platform VersionSync Agent workflow for synchronizing bug fixes, UI/UX, features, Backend/API, Database/schema, refactoring, and configuration changes across project versions/branches (e.g., v2.1 <-> v1.1) using Git Worktrees, Graphify, AST diff, Cross-Platform Impact Analysis, and Change Registry.
---

# VersionSync Agent Skill

Use this skill whenever the user invokes or asks for:
- `/version-status` — Inspect ecosystem topology, platforms, worktrees, branches, dirty state, and Graphify status.
- `/compare-version` — Compare two versions (e.g., `v2.1` vs `v1.1`) across Git Diff, AST, Graphify, and cross-platform dependencies.
- `/sync-all`, `/sync-bug`, `/sync-ui`, `/sync-feature`, `/sync-api`, `/sync-db` — Analyze and synchronize changes between versions.
- `/audit-sync` — Inspect unsynced (`OPEN`, `PENDING`, `CONFLICT`) changes in the Change Registry.

## 1. Strict Safety Rules (MANDATORY)

1. **Analysis First (Dry-Run Default)**: Always run the CLI in dry-run mode (without `--apply`) first and present the sync plan, risks, and cross-platform impacts to the user before editing any target files.
2. **Never Overwrite Target-Specific Edits**: If the target worktree has uncommitted edits on overlapping files, STOP and ask the user for confirmation.
3. **Never Auto-Commit, Auto-Push, Auto-Merge, or Reset**: Even after applying approved patches or performing a Semantic Port, leave changes unstaged in the target worktree so the user can review and commit explicitly.
4. **No Blind Cherry-Pick**: Use `cherry_pick` ONLY when exact paths match, dry-run `git apply --check` is clean, and no version-specific business rules or DB revision chains diverge. Otherwise use **Semantic Port**.
5. **Preserve Target Business Rules**: Check `.versionsync/rules.yaml` (e.g., `v1.1` Capstone 1 keeps max 7 core AI intents while `v2.1` has extended intents).
6. **Cross-Platform Verification**: Whenever Backend API, WebSocket, or DB schema changes are synced, inspect dependent platforms (Admin Dashboard, Mobile App, Frontend Web, AI Service) reported under `cross_platform_impacts`.

## 2. Standard 9-Step Sync Workflow

1. **Discover & Check Status**:
   ```powershell
   .\.venv\Scripts\python.exe -m version_sync version-status --path .
   ```
2. **Analyze & Generate Sync Plan (Dry-Run)**:
   ```powershell
   .\.venv\Scripts\python.exe -m version_sync sync-all --source v2.1 --target v1.1 --project BE --json
   ```
   *(Replace `sync-all` with `sync-bug`, `sync-ui`, `sync-feature`, `sync-api`, or `sync-db` as requested.)*
3. **Review Graphify & Semantic Matches**:
   - Inspect `target_matches` in the plan JSON to see exact matches vs Graphify semantic equivalents (when paths/filenames differ) and `target_dependents` (blast radius).
   - If `graphify` CLI is installed and a worktree's graph is stale, update it with `graphify update .` (AST-only, zero API cost).
4. **Review Cross-Platform Impacts**:
   - Check `cross_platform_impacts` to see whether `Admin`, `VoiceCashBook` (Mobile), Frontend Web, or `speech-api` reference changed endpoints, schemas, or models.
5. **Present Plan & Ask Confirmation**:
   - Summarize each `Change ID`, `category`, `strategy` (`cherry_pick` / `semantic_port` / `manual_review`), `risks`, and `cross_platform_impacts`.
   - Wait for user approval before modifying target files.
6. **Apply Approved Changes**:
   - For clean `cherry_pick` items: run with `--apply --change-id <CHANGE_ID>`.
   - For `semantic_port` items: read both source and target files, adapt the change to the target version's architecture/rules (preserving target-only features), and edit target files directly.
7. **Verify (Test / Build / Typecheck)**:
   - Backend / AI: `pytest -q`
   - Admin / Web: `npm run build` and `npm run lint`
   - Mobile (Expo/RN): `npx tsc --noEmit`
   - Database: verify Alembic revision chain (`alembic heads`, `alembic check`)
8. **Update Change Registry**:
   ```powershell
   .\.venv\Scripts\python.exe -m version_sync mark-status <CHANGE_ID> --target v1.1 --status VERIFIED --notes "Ported and verified with pytest"
   ```
9. **Audit Remaining Work**:
   ```powershell
   .\.venv\Scripts\python.exe -m version_sync audit-sync --target v1.1
   ```

## 3. Change Status Lifecycle

Each Change ID tracks status independently per target version:
- `OPEN`: Newly discovered in source, not yet synced to target.
- `PENDING`: Planned / queued for Semantic Port or user review.
- `PORTED`: Applied to target working tree, awaiting tests/verification.
- `VERIFIED`: Applied and passed tests/build/UI checks.
- `NOT_APPLICABLE`: Intentionally excluded from target version (e.g., Capstone 2-only feature not applicable to v1.1).
- `CONFLICT`: Overlapping dirty files, patch conflict, or breaking contract requiring manual resolution.

See [references/commands.md](references/commands.md) for full CLI flags and examples.
