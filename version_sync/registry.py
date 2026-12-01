"""Change Registry backed by SQLite with automatic human-readable YAML export."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from version_sync.models import ChangeRecord, SyncStatus, SyncStrategy

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS changes (
    change_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    platform TEXT NOT NULL,
    source_version TEXT NOT NULL,
    source_commits_json TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    files_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS version_states (
    change_id TEXT NOT NULL,
    target_version TEXT NOT NULL,
    status TEXT NOT NULL,
    strategy TEXT NOT NULL,
    strategy_reason TEXT NOT NULL,
    target_files_json TEXT NOT NULL,
    risks_json TEXT NOT NULL,
    notes TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (change_id, target_version),
    FOREIGN KEY (change_id) REFERENCES changes(change_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sync_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    project TEXT NOT NULL,
    source_version TEXT NOT NULL,
    target_version TEXT NOT NULL,
    dry_run INTEGER NOT NULL,
    total_changes INTEGER NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class ChangeRegistry:
    """Persistent registry tracking each Change ID's independent status per version."""

    def __init__(self, storage_dir: str | Path) -> None:
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.storage_dir / "registry.sqlite"
        self.yaml_path = self.storage_dir / "registry.yaml"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def upsert_change(self, record: ChangeRecord, notes: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        target_files = [
            m.target_file for m in record.target_matches if m.target_file
        ]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO changes (
                    change_id, project, platform, source_version,
                    source_commits_json, category, title, summary,
                    files_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(change_id) DO UPDATE SET
                    source_commits_json=excluded.source_commits_json,
                    category=excluded.category,
                    title=excluded.title,
                    summary=excluded.summary,
                    files_json=excluded.files_json,
                    updated_at=excluded.updated_at
                """,
                (
                    record.change_id,
                    record.project,
                    record.platform.value,
                    record.source_version,
                    json.dumps(record.source_commits),
                    record.category.value,
                    record.title,
                    record.summary,
                    json.dumps([f.path for f in record.files]),
                    now,
                    now,
                ),
            )

            existing = conn.execute(
                "SELECT status FROM version_states WHERE change_id = ? AND target_version = ?",
                (record.change_id, record.target_version),
            ).fetchone()

            # Preserve VERIFIED / PORTED / NOT_APPLICABLE states during re-analysis
            preserved_status = record.status.value
            if existing and existing["status"] in {
                SyncStatus.VERIFIED.value,
                SyncStatus.PORTED.value,
                SyncStatus.NOT_APPLICABLE.value,
            }:
                preserved_status = existing["status"]

            conn.execute(
                """
                INSERT INTO version_states (
                    change_id, target_version, status, strategy, strategy_reason,
                    target_files_json, risks_json, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(change_id, target_version) DO UPDATE SET
                    status=excluded.status,
                    strategy=excluded.strategy,
                    strategy_reason=excluded.strategy_reason,
                    target_files_json=excluded.target_files_json,
                    risks_json=excluded.risks_json,
                    notes=CASE WHEN excluded.notes != '' THEN excluded.notes ELSE version_states.notes END,
                    updated_at=excluded.updated_at
                """,
                (
                    record.change_id,
                    record.target_version,
                    preserved_status,
                    record.strategy.value,
                    record.strategy_reason,
                    json.dumps(target_files),
                    json.dumps(record.risks),
                    notes,
                    now,
                ),
            )
        self.export_yaml()

    def set_status(
        self,
        change_id: str,
        target_version: str,
        status: SyncStatus,
        notes: str = "",
    ) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE version_states
                SET status = ?, notes = CASE WHEN ? != '' THEN ? ELSE notes END, updated_at = ?
                WHERE change_id = ? AND target_version = ?
                """,
                (status.value, notes, notes, now, change_id, target_version),
            )
            updated = cur.rowcount > 0
        if updated:
            self.export_yaml()
        return updated

    def get_status(self, change_id: str, target_version: str) -> SyncStatus | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM version_states WHERE change_id = ? AND target_version = ?",
                (change_id, target_version),
            ).fetchone()
            return SyncStatus(row["status"]) if row else None

    def record_run(
        self,
        command: str,
        project: str,
        source_version: str,
        target_version: str,
        dry_run: bool,
        total_changes: int,
        summary: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_runs (
                    command, project, source_version, target_version,
                    dry_run, total_changes, summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    command,
                    project,
                    source_version,
                    target_version,
                    1 if dry_run else 0,
                    total_changes,
                    summary,
                    now,
                ),
            )

    def list_changes(
        self,
        *,
        project: str | None = None,
        target_version: str | None = None,
        status: SyncStatus | None = None,
        only_unsynced: bool = False,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT
                c.change_id, c.project, c.platform, c.source_version,
                c.source_commits_json, c.category, c.title, c.summary, c.files_json,
                v.target_version, v.status, v.strategy, v.strategy_reason,
                v.target_files_json, v.risks_json, v.notes, v.updated_at
            FROM changes c
            JOIN version_states v ON c.change_id = v.change_id
            WHERE 1=1
        """
        params: list[Any] = []
        if project:
            query += " AND c.project = ?"
            params.append(project)
        if target_version:
            query += " AND v.target_version = ?"
            params.append(target_version)
        if status:
            query += " AND v.status = ?"
            params.append(status.value)
        if only_unsynced:
            query += " AND v.status IN ('OPEN', 'PENDING', 'CONFLICT')"
        query += " ORDER BY v.updated_at DESC"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            results.append(
                {
                    "change_id": r["change_id"],
                    "project": r["project"],
                    "platform": r["platform"],
                    "source_version": r["source_version"],
                    "target_version": r["target_version"],
                    "source_commits": json.loads(r["source_commits_json"]),
                    "category": r["category"],
                    "title": r["title"],
                    "summary": r["summary"],
                    "files": json.loads(r["files_json"]),
                    "status": r["status"],
                    "strategy": r["strategy"],
                    "strategy_reason": r["strategy_reason"],
                    "target_files": json.loads(r["target_files_json"]),
                    "risks": json.loads(r["risks_json"]),
                    "notes": r["notes"],
                    "updated_at": r["updated_at"],
                }
            )
        return results

    def export_yaml(self) -> Path:
        rows = self.list_changes()
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_entries": len(rows),
            "changes": rows,
        }
        self.yaml_path.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return self.yaml_path
