"""Per-version Graphify integration and cross-version semantic component matcher."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from version_sync.models import TargetMatch


def _norm_path(p: str) -> str:
    return p.replace("\\", "/").lstrip("./")


def _path_tokens(p: str) -> set[str]:
    norm = _norm_path(p).lower()
    return {t for t in re.split(r"[/._\-]+", norm) if len(t) > 1}


@dataclass
class VersionGraph:
    """In-memory index over a version's `graphify-out/graph.json`."""

    repo_path: str
    graph_path: str
    loaded: bool = False
    built_at_commit: str | None = None
    nodes_by_id: dict[str, dict] = field(default_factory=dict)
    files_to_nodes: dict[str, list[dict]] = field(default_factory=dict)
    symbol_to_files: dict[str, set[str]] = field(default_factory=dict)
    outgoing_files: dict[str, set[str]] = field(default_factory=dict)
    incoming_files: dict[str, set[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, repo_path: str | Path) -> VersionGraph:
        root = Path(repo_path)
        gpath = root / "graphify-out" / "graph.json"
        vg = cls(repo_path=str(root), graph_path=str(gpath))
        if not gpath.exists():
            return vg
        try:
            data = json.loads(gpath.read_text(encoding="utf-8"))
        except Exception:
            return vg

        vg.loaded = True
        vg.built_at_commit = data.get("built_at_commit")

        for node in data.get("nodes", []):
            nid = node.get("id")
            if not nid:
                continue
            vg.nodes_by_id[nid] = node
            sf = node.get("source_file")
            if sf:
                nsf = _norm_path(sf)
                vg.files_to_nodes.setdefault(nsf, []).append(node)
                norm_label = (node.get("norm_label") or node.get("label") or "").lower().strip()
                if norm_label:
                    vg.symbol_to_files.setdefault(norm_label, set()).add(nsf)

        for link in data.get("links", []):
            src_node = vg.nodes_by_id.get(link.get("source", ""))
            tgt_node = vg.nodes_by_id.get(link.get("target", ""))
            src_file = _norm_path(src_node["source_file"]) if src_node and src_node.get("source_file") else None
            tgt_file = _norm_path(tgt_node["source_file"]) if tgt_node and tgt_node.get("source_file") else None
            if src_file and tgt_file and src_file != tgt_file:
                vg.outgoing_files.setdefault(src_file, set()).add(tgt_file)
                vg.incoming_files.setdefault(tgt_file, set()).add(src_file)

        return vg

    def get_file_symbols(self, file_path: str) -> list[str]:
        nf = _norm_path(file_path)
        nodes = self.files_to_nodes.get(nf, [])
        labels: list[str] = []
        for n in nodes:
            lbl = n.get("label")
            if lbl and lbl not in labels:
                labels.append(lbl)
        return labels

    def get_file_norm_symbols(self, file_path: str) -> set[str]:
        nf = _norm_path(file_path)
        return {
            (n.get("norm_label") or n.get("label") or "").lower().strip()
            for n in self.files_to_nodes.get(nf, [])
            if (n.get("norm_label") or n.get("label"))
        }

    def get_dependencies(self, file_path: str) -> list[str]:
        return sorted(self.outgoing_files.get(_norm_path(file_path), set()))

    def get_dependents(self, file_path: str) -> list[str]:
        return sorted(self.incoming_files.get(_norm_path(file_path), set()))

    def all_files(self) -> list[str]:
        return sorted(self.files_to_nodes.keys())


def refresh_graphify(repo_path: str | Path) -> tuple[bool, str]:
    """Run `graphify update .` if the CLI is installed (AST-only, zero API cost)."""
    exe = shutil.which("graphify")
    if not exe:
        return False, "graphify CLI not found in PATH; using existing graphify-out/graph.json."
    proc = subprocess.run(
        [exe, "update", "."],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode == 0:
        return True, proc.stdout.strip() or "Graphify updated."
    return False, proc.stderr.strip() or "Graphify update failed."


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def find_semantic_equivalent(
    source_file: str,
    source_graph: VersionGraph,
    target_graph: VersionGraph,
    target_repo_path: str | Path,
) -> TargetMatch:
    """Find the equivalent file/component in target version using exact path + Graphify semantics."""
    nf = _norm_path(source_file)
    src_syms = source_graph.get_file_symbols(nf)
    target_root = Path(target_repo_path)

    # 1. Exact path match on disk or in target graph
    if (target_root / nf).exists() or nf in target_graph.files_to_nodes:
        tgt_syms = target_graph.get_file_symbols(nf)
        dependents = target_graph.get_dependents(nf)
        return TargetMatch(
            source_file=nf,
            target_file=nf,
            confidence=1.0,
            match_reason="exact path match in target version",
            source_symbols=src_syms[:12],
            target_symbols=tgt_syms[:12],
            target_dependents=dependents[:10],
        )

    # 2. Semantic match via Graphify symbol + neighborhood + path token similarity
    src_norm_syms = source_graph.get_file_norm_symbols(nf)
    src_tokens = _path_tokens(nf)
    src_ext = Path(nf).suffix.lower()

    candidate_files: set[str] = set()
    for sym in src_norm_syms:
        candidate_files.update(target_graph.symbol_to_files.get(sym, set()))

    if not candidate_files and target_graph.loaded:
        # Fallback: scan files with same extension in target graph
        candidate_files = {
            f for f in target_graph.files_to_nodes if Path(f).suffix.lower() == src_ext
        }

    best_file: str | None = None
    best_score = 0.0
    best_reason = "no equivalent found (new file in source)"

    src_deps = set(source_graph.get_dependencies(nf))
    for cand in candidate_files:
        cand_syms = target_graph.get_file_norm_symbols(cand)
        sym_sim = _jaccard(src_norm_syms, cand_syms)
        tok_sim = _jaccard(src_tokens, _path_tokens(cand))
        dep_sim = _jaccard(
            {_path_tokens(d).pop() if _path_tokens(d) else d for d in src_deps},
            {_path_tokens(d).pop() if _path_tokens(d) else d for d in target_graph.get_dependencies(cand)},
        )
        score = 0.55 * sym_sim + 0.30 * tok_sim + 0.15 * dep_sim
        if score > best_score:
            best_score = score
            best_file = cand
            best_reason = (
                f"semantic graph match (symbol={sym_sim:.2f}, path={tok_sim:.2f}, dep={dep_sim:.2f})"
            )

    if best_file and best_score >= 0.25:
        return TargetMatch(
            source_file=nf,
            target_file=best_file,
            confidence=round(best_score, 3),
            match_reason=best_reason,
            source_symbols=src_syms[:12],
            target_symbols=target_graph.get_file_symbols(best_file)[:12],
            target_dependents=target_graph.get_dependents(best_file)[:10],
        )

    return TargetMatch(
        source_file=nf,
        target_file=None,
        confidence=0.0,
        match_reason="new component in source (no equivalent file in target)",
        source_symbols=src_syms[:12],
    )
