"""Git Diff + AST structural change analyzer (Python AST + TS/JS structural parser)."""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from version_sync.models import ChangeCategory, FileChange, SymbolChange

FASTAPI_ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "websocket", "api_route"}

TS_EXPORT_FUNC_RE = re.compile(
    r"export\s+(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)"
)
TS_EXPORT_CONST_RE = re.compile(
    r"export\s+(?:const|let)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+)?="
)
TS_INTERFACE_RE = re.compile(
    r"export\s+(?:interface|type|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
API_PATH_RE = re.compile(r"""["'`](/api/v\d+/[A-Za-z0-9_/{}/-]+)["'`]""")


def extract_python_symbols(source_code: str, file_path: str) -> dict[str, SymbolChange]:
    """Parse Python source with stdlib `ast` to extract classes, functions, and FastAPI routes."""
    symbols: dict[str, SymbolChange] = {}
    if not source_code.strip():
        return symbols
    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return symbols

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args]
            sig = f"{node.name}({', '.join(args)})"
            kind = "function"
            api_path = None
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
                    if dec.func.attr in FASTAPI_ROUTE_METHODS:
                        kind = "route"
                        if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                            api_path = dec.args[0].value
            symbols[f"{kind}:{node.name}"] = SymbolChange(
                name=node.name,
                kind=kind,
                file_path=file_path,
                action="modified",
                signature=sig,
                api_path=api_path,
            )
        elif isinstance(node, ast.ClassDef):
            bases = [ast.unparse(b) for b in node.bases] if hasattr(ast, "unparse") else []
            kind = "class"
            if any("Base" in b for b in bases) and "models" in file_path.replace("\\", "/"):
                kind = "model"
            elif any("BaseModel" in b for b in bases):
                kind = "schema"
            symbols[f"{kind}:{node.name}"] = SymbolChange(
                name=node.name,
                kind=kind,
                file_path=file_path,
                action="modified",
                signature=f"class {node.name}({', '.join(bases)})",
            )
    return symbols


def extract_ts_js_symbols(source_code: str, file_path: str) -> dict[str, SymbolChange]:
    """Extract exported functions, React components, hooks, types, and API paths from TS/JS."""
    symbols: dict[str, SymbolChange] = {}
    if not source_code.strip():
        return symbols

    for m in TS_EXPORT_FUNC_RE.finditer(source_code):
        name, params = m.group(1), m.group(2).strip()
        kind = "hook" if name.startswith("use") else ("component" if name[0].isupper() else "function")
        symbols[f"{kind}:{name}"] = SymbolChange(
            name=name,
            kind=kind,
            file_path=file_path,
            action="modified",
            signature=f"{name}({params[:80]})",
        )

    for m in TS_EXPORT_CONST_RE.finditer(source_code):
        name = m.group(1)
        kind = "hook" if name.startswith("use") else ("component" if name[0].isupper() else "constant")
        key = f"{kind}:{name}"
        if key not in symbols:
            symbols[key] = SymbolChange(
                name=name,
                kind=kind,
                file_path=file_path,
                action="modified",
                signature=f"const {name}",
            )

    for m in TS_INTERFACE_RE.finditer(source_code):
        name = m.group(1)
        symbols[f"type:{name}"] = SymbolChange(
            name=name,
            kind="schema",
            file_path=file_path,
            action="modified",
            signature=f"type {name}",
        )

    for api_match in API_PATH_RE.findall(source_code):
        symbols[f"endpoint:{api_match}"] = SymbolChange(
            name=api_match,
            kind="endpoint",
            file_path=file_path,
            action="modified",
            api_path=api_match,
        )

    return symbols


def extract_symbols(source_code: str | None, file_path: str) -> dict[str, SymbolChange]:
    if not source_code:
        return {}
    ext = Path(file_path).suffix.lower()
    if ext == ".py":
        return extract_python_symbols(source_code, file_path)
    if ext in {".ts", ".tsx", ".js", ".jsx"}:
        return extract_ts_js_symbols(source_code, file_path)
    return {}


def diff_symbols(
    target_code: str | None,
    source_code: str | None,
    file_path: str,
) -> list[SymbolChange]:
    """Compare AST/structural symbols between target version and source version."""
    target_syms = extract_symbols(target_code, file_path)
    source_syms = extract_symbols(source_code, file_path)

    changes: list[SymbolChange] = []
    for key, sym in source_syms.items():
        if key not in target_syms:
            changes.append(sym.model_copy(update={"action": "added"}))
        elif target_syms[key].signature != sym.signature or target_syms[key].api_path != sym.api_path:
            changes.append(sym.model_copy(update={"action": "modified"}))

    for key, sym in target_syms.items():
        if key not in source_syms:
            changes.append(sym.model_copy(update={"action": "removed"}))

    return changes


def classify_file(file_path: str, symbols: list[SymbolChange] | None = None) -> list[ChangeCategory]:
    """Classify a changed file into one or more ChangeCategory values."""
    p = file_path.replace("\\", "/").lower()
    cats: list[ChangeCategory] = []

    if any(k in p for k in ("alembic/", "migrations/", "prisma/", "/models/", "_model.py", "schema.sql")):
        cats.append(ChangeCategory.DATABASE)
    if any(k in p for k in ("/routes/", "_route.py", "/schemas/", "_schema.py", "/api/", "endpoints.ts", "openapi")):
        cats.append(ChangeCategory.API)
    if any(k in p for k in ("/components/", "/pages/", "/screens/", ".css", ".scss", "theme", "layout", "modal", "sidebar", "navigation")):
        cats.append(ChangeCategory.UI_UX)
    if any(
        p.endswith(k)
        for k in (
            "package.json",
            "package-lock.json",
            "requirements.txt",
            "requirements-dev.txt",
            "pyproject.toml",
            "dockerfile",
            "docker-compose.yml",
            "alembic.ini",
            "tsconfig.json",
            "vite.config.ts",
            "app.json",
            "eas.json",
            ".env.example",
        )
    ):
        cats.append(ChangeCategory.CONFIG)

    if symbols:
        if any(s.kind in {"route", "endpoint", "schema"} for s in symbols) and ChangeCategory.API not in cats:
            cats.append(ChangeCategory.API)
        if any(s.kind == "model" for s in symbols) and ChangeCategory.DATABASE not in cats:
            cats.append(ChangeCategory.DATABASE)
        if any(s.kind == "component" for s in symbols) and ChangeCategory.UI_UX not in cats:
            cats.append(ChangeCategory.UI_UX)

    if not cats:
        cats.append(ChangeCategory.FEATURE)
    return cats


def classify_commit_subject(subject: str, file_changes: list[FileChange]) -> ChangeCategory:
    """Determine primary ChangeCategory from conventional commit prefix + changed files."""
    s = subject.strip().lower()
    if s.startswith(("fix", "bugfix", "hotfix")) or "fix " in s or "sửa lỗi" in s:
        return ChangeCategory.BUG_FIX
    if s.startswith("refactor"):
        return ChangeCategory.REFACTOR
    if s.startswith(("chore", "build", "ci", "deps")):
        return ChangeCategory.CONFIG

    # Aggregate file categories
    counts: dict[ChangeCategory, int] = {}
    for fc in file_changes:
        for cat in fc.categories:
            counts[cat] = counts.get(cat, 0) + 1

    if ChangeCategory.DATABASE in counts:
        return ChangeCategory.DATABASE
    if ChangeCategory.API in counts and s.startswith(("feat(api)", "feat(admin)", "api")):
        return ChangeCategory.API
    if ChangeCategory.UI_UX in counts and counts[ChangeCategory.UI_UX] >= max(counts.values(), default=0):
        return ChangeCategory.UI_UX
    if ChangeCategory.API in counts:
        return ChangeCategory.API
    if ChangeCategory.CONFIG in counts and len(counts) == 1:
        return ChangeCategory.CONFIG
    return ChangeCategory.FEATURE


def generate_change_id(project: str, source_version: str, seed: str) -> str:
    """Create a deterministic, human-readable unique Change ID."""
    digest = hashlib.sha1(f"{project}:{source_version}:{seed}".encode("utf-8")).hexdigest()[:8].upper()
    clean_proj = re.sub(r"[^A-Z0-9]", "", project.upper())[:6] or "PROJ"
    return f"CHG-{clean_proj}-{digest}"
