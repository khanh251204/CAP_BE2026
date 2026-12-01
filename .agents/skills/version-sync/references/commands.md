# VersionSync Command Reference

All commands run via:
```powershell
.\.venv\Scripts\python.exe -m version_sync <command> [options]
```

| Slash Command | CLI Command | Purpose |
|---|---|---|
| `/version-status` | `version-status --path .` | Discover monorepo/multi-repo topology, platforms, worktrees, dirty files, and Graphify status. |
| `/compare-version` | `compare-version -s v2.1 -t v1.1 --project BE` | Read-only comparison of two versions (commits, AST diff, Graphify matches, cross-platform impacts). |
| `/sync-all` | `sync-all -s v2.1 -t v1.1 --project BE` | Analyze and plan sync for all change categories (dry-run by default). |
| `/sync-bug` | `sync-bug -s v2.1 -t v1.1 --project BE` | Analyze and sync bug fixes (`fix:`, `hotfix:`, bugfix commits). |
| `/sync-ui` | `sync-ui -s v2.1 -t v1.1 --project Admin` | Analyze and sync UI/UX components, pages, screens, and styles. |
| `/sync-feature` | `sync-feature -s v2.1 -t v1.1 --project BE` | Analyze and sync new feature implementations. |
| `/sync-api` | `sync-api -s v2.1 -t v1.1 --project BE` | Analyze and sync Backend routes, schemas, endpoints, and WebSockets + client impact check. |
| `/sync-db` | `sync-db -s v2.1 -t v1.1 --project BE` | Analyze and sync SQLAlchemy/Prisma models and Alembic migrations (always Semantic Port). |
| `/audit-sync` | `audit-sync --target v1.1` | List unsynced (`OPEN`, `PENDING`, `CONFLICT`) entries from `.versionsync/registry.sqlite`. |

## Additional Helper Commands

- **Initialize Version Preservation Rules**:
  ```powershell
  .\.venv\Scripts\python.exe -m version_sync init-rules --path .
  ```
- **Update Change Status**:
  ```powershell
  .\.venv\Scripts\python.exe -m version_sync mark-status CHG-BE-1234ABCD -t v1.1 --status VERIFIED --notes "Tests passed"
  ```
- **Apply a Specific Safe Cherry-Pick Change** (only after user confirmation; never auto-commits):
  ```powershell
  .\.venv\Scripts\python.exe -m version_sync sync-bug -s v2.1 -t v1.1 --project BE --apply --change-id CHG-BE-1234ABCD
  ```
- **JSON Output** (for Agent/CI pipelines): add `--json` to any command.
