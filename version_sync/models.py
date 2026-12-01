"""Data models for VersionSync Agent."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class PlatformType(str, Enum):
    BACKEND = "backend"
    AI_SERVICE = "ai_service"
    FRONTEND_WEB = "frontend_web"
    MOBILE = "mobile"
    ADMIN = "admin"
    DATABASE = "database"
    UNKNOWN = "unknown"


class RepoTopology(str, Enum):
    MONOREPO = "monorepo"
    MULTI_REPO = "multi_repo"
    SINGLE_REPO = "single_repo"


class ChangeCategory(str, Enum):
    BUG_FIX = "bug"
    UI_UX = "ui"
    FEATURE = "feature"
    API = "api"
    DATABASE = "db"
    REFACTOR = "refactor"
    CONFIG = "config"


class SyncStatus(str, Enum):
    OPEN = "OPEN"
    PENDING = "PENDING"
    PORTED = "PORTED"
    VERIFIED = "VERIFIED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    CONFLICT = "CONFLICT"


class SyncStrategy(str, Enum):
    CHERRY_PICK = "cherry_pick"
    SEMANTIC_PORT = "semantic_port"
    MANUAL_REVIEW = "manual_review"
    SKIP = "skip"


class WorktreeInfo(BaseModel):
    path: str
    branch: str
    commit: str
    is_bare: bool = False
    is_dirty: bool = False
    modified_files: list[str] = Field(default_factory=list)
    untracked_files: list[str] = Field(default_factory=list)
    has_graphify: bool = False
    graphify_commit: str | None = None


class ProjectInfo(BaseModel):
    name: str
    root_path: str
    platform: PlatformType
    tech_stack: list[str] = Field(default_factory=list)
    is_git_repo: bool = False
    default_branch: str | None = None
    worktrees: dict[str, WorktreeInfo] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    has_migrations: bool = False
    migration_paths: list[str] = Field(default_factory=list)


class EcosystemMap(BaseModel):
    workspace_root: str
    topology: RepoTopology
    projects: dict[str, ProjectInfo] = Field(default_factory=dict)
    dependency_edges: list[tuple[str, str, str]] = Field(default_factory=list)
    discovered_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class SymbolChange(BaseModel):
    name: str
    kind: str  # function, class, route, model, component, hook, schema, endpoint, migration
    file_path: str
    action: str  # added, modified, removed
    signature: str = ""
    api_path: str | None = None


class FileChange(BaseModel):
    path: str
    status: str  # A, M, D, R
    old_path: str | None = None
    additions: int = 0
    deletions: int = 0
    categories: list[ChangeCategory] = Field(default_factory=list)
    symbols: list[SymbolChange] = Field(default_factory=list)


class TargetMatch(BaseModel):
    source_file: str
    target_file: str | None = None
    confidence: float = 0.0
    match_reason: str = ""
    source_symbols: list[str] = Field(default_factory=list)
    target_symbols: list[str] = Field(default_factory=list)
    target_dependents: list[str] = Field(default_factory=list)


class CrossPlatformImpact(BaseModel):
    source_project: str
    target_project: str
    target_platform: PlatformType
    reason: str
    severity: str = "medium"  # low, medium, high
    matched_references: list[str] = Field(default_factory=list)
    affected_files: list[str] = Field(default_factory=list)
    recommendation: str = ""


class ChangeRecord(BaseModel):
    change_id: str
    project: str
    platform: PlatformType
    source_version: str
    target_version: str
    source_commits: list[str] = Field(default_factory=list)
    category: ChangeCategory
    title: str
    summary: str = ""
    files: list[FileChange] = Field(default_factory=list)
    target_matches: list[TargetMatch] = Field(default_factory=list)
    strategy: SyncStrategy = SyncStrategy.SEMANTIC_PORT
    strategy_reason: str = ""
    status: SyncStatus = SyncStatus.OPEN
    risks: list[str] = Field(default_factory=list)
    cross_platform_impacts: list[CrossPlatformImpact] = Field(default_factory=list)
    target_constraints: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SyncPlan(BaseModel):
    project: str
    platform: PlatformType
    source_version: str
    target_version: str
    source_path: str
    target_path: str
    category_filter: str = "all"
    dry_run: bool = True
    source_commit: str = ""
    target_commit: str = ""
    target_dirty_warnings: list[str] = Field(default_factory=list)
    changes: list[ChangeRecord] = Field(default_factory=list)
    cross_platform_impacts: list[CrossPlatformImpact] = Field(default_factory=list)
    safety_blocked: bool = False
    safety_reasons: list[str] = Field(default_factory=list)
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class SyncExecutionResult(BaseModel):
    change_id: str
    strategy: SyncStrategy
    applied: bool = False
    new_status: SyncStatus = SyncStatus.PENDING
    message: str = ""
    commands_suggested: list[str] = Field(default_factory=list)
    test_commands: list[str] = Field(default_factory=list)
