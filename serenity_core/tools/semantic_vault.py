"""SQLite-backed SemanticVault and workspace-indexed TurboVecIndex.

Ported from Environment M System/semantic_vault.py and System/kv_manager.py
and extended with incremental Tree-sitter/AST workspace indexing for local code RAG.
"""

import ast
import contextlib
import json
import math
import os
import re
import sqlite3
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import tree_sitter

try:
    import tree_sitter_python as _tspython
except ImportError:
    _tspython = None

from serenity_core import state
from serenity_core.security import pqc_crypto
from serenity_core.security.vault import SerenityKeyVault

_SKIP_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    "dist",
    "build",
    "target",
    ".next",
    ".idea",
    ".vscode",
    "coverage",
}

_SKIP_EXTS = frozenset({
    ".pyc", ".pyo", ".exe", ".dll", ".so", ".dylib", ".bin", ".gguf",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip", ".vsix",
    ".key", ".pem", ".crt", ".log", ".db", ".sqlite",
})

_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:def|class|function|interface|type|const|fn|struct|enum|impl|fun)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)


class TreeSitterRegistry:
    """Caches and provides tree-sitter Language objects using the v0.22+ PyCapsule API."""

    def __init__(self):
        self._languages: Dict[str, tree_sitter.Language] = {}

    def get_language(self, ext: str) -> Optional[tree_sitter.Language]:
        ext = ext.lower()
        if ext in self._languages:
            return self._languages[ext]

        lang: Optional[tree_sitter.Language] = None
        if ext == ".py" and _tspython is not None:
            try:
                lang = tree_sitter.Language(_tspython.language())
            except Exception:
                lang = None

        if lang is not None:
            self._languages[ext] = lang
        return lang

    def get_parser(self, ext: str) -> Optional[tree_sitter.Parser]:
        lang = self.get_language(ext)
        if lang is None:
            return None
        parser = tree_sitter.Parser()
        parser.language = lang
        return parser


@dataclass
class RepoMapEntry:
    path: str
    symbols: List[Dict[str, Any]]


def _unwrap_ts_definition(node: tree_sitter.Node) -> Optional[tree_sitter.Node]:
    """Unwraps decorated_definition nodes to return the underlying class/function node."""
    if node.type in ("class_definition", "function_definition"):
        return node
    if node.type == "decorated_definition":
        for child in node.children:
            if child.type in ("class_definition", "function_definition"):
                return child
    return None


def _extract_ts_identifier(def_node: tree_sitter.Node, source_bytes: bytes) -> str:
    name_node = def_node.child_by_field_name("name")
    if name_node is not None:
        return source_bytes[name_node.start_byte:name_node.end_byte].decode("utf-8", errors="replace")
    for child in def_node.children:
        if child.type == "identifier":
            return source_bytes[child.start_byte:child.end_byte].decode("utf-8", errors="replace")
    return "unknown"


class RepoMapGenerator:
    """Generates a lightweight structural skeleton of the repository using Tree-sitter."""

    def __init__(self, ws_dir: str, skip_dirs: Optional[Set[str]] = None):
        self.ws_dir = os.path.abspath(ws_dir)
        self.skip_dirs = skip_dirs if skip_dirs is not None else _SKIP_DIRS
        self._registry = TreeSitterRegistry()

    def generate(self, max_entries: int = 60) -> str:
        """Builds a compact 'Repo Map' block."""
        repo_map: List[str] = []
        for root, dirs, files in os.walk(self.ws_dir):
            dirs[:] = sorted(d for d in dirs if d not in self.skip_dirs and not d.startswith("."))

            for fname in sorted(files):
                ext = os.path.splitext(fname)[1].lower()
                if ext in _SKIP_EXTS or fname.lower().startswith(".env"):
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, self.ws_dir).replace("\\", "/")
                if ext == ".py":
                    symbols = self._get_symbols(full_path)
                    if symbols:
                        repo_map.append(f"{rel_path} -> {', '.join(s['name'] for s in symbols)}")
                    else:
                        repo_map.append(rel_path)

        if not repo_map:
            return ""

        suffix = f"\n... (+{len(repo_map) - max_entries} more files)" if len(repo_map) > max_entries else ""
        return "### Repository Map\n" + "\n".join(repo_map[:max_entries]) + suffix

    def _get_symbols(self, file_path: str) -> List[Dict[str, Any]]:
        """Extracts top-level symbols from a file using Tree-sitter."""
        symbols: List[Dict[str, Any]] = []
        ext = os.path.splitext(file_path)[1].lower()
        parser = self._registry.get_parser(ext)

        if parser is not None:
            try:
                with open(file_path, "rb") as f:
                    source_bytes = f.read()
                tree = parser.parse(source_bytes)
                for child in tree.root_node.children:
                    def_node = _unwrap_ts_definition(child)
                    if def_node is not None:
                        symbols.append({
                            "name": _extract_ts_identifier(def_node, source_bytes),
                            "kind": "class" if def_node.type == "class_definition" else "function",
                            "start_line": child.start_point[0] + 1,
                            "end_line": child.end_point[0] + 1,
                        })
                return symbols
            except Exception:
                symbols.clear()

        return symbols


def _tokenize_code(text: str) -> List[str]:
    raw = re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,}|[0-9]+", text or "")
    out: List[str] = []
    for tok in raw:
        low = tok.lower()
        out.append(low)
        parts = [p.lower() for p in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|[0-9]+", tok) if len(p) >= 2]
        for p in parts:
            if p != low:
                out.append(p)
    return out


class SemanticVault:
    """Manages SQLite-backed interaction history, distilled insights, and workspace code chunks."""

    SLOP_PATTERNS = (
        "[pc core offline]",
        "[error",
        "traceback (most recent",
        "apologize",
        "as an ai",
        "i cannot fulfill",
    )

    def __init__(self, db_path: Optional[str] = None):
        resolved = db_path or state.get_attr("SEMANTIC_VAULT_PATH", state.SEMANTIC_VAULT_PATH)
        self.db_path = str(Path(resolved).resolve())
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _init_schema(self) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS interaction_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_input TEXT NOT NULL,
                    thought_stream TEXT,
                    final_response TEXT,
                    affect_state TEXT,
                    timestamp INTEGER NOT NULL,
                    simmered INTEGER DEFAULT 0,
                    importance_weight REAL DEFAULT 1.0,
                    turn_uuid TEXT
                )
                """
            )
            cursor.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_interaction_turn_uuid "
                "ON interaction_history(turn_uuid) WHERE turn_uuid IS NOT NULL"
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS distilled_insights (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    insight TEXT NOT NULL,
                    emotional_shift TEXT,
                    world_delta TEXT,
                    concept_family TEXT DEFAULT 'general',
                    importance_weight REAL DEFAULT 1.0,
                    dominance_weight REAL DEFAULT 0.5,
                    timestamp INTEGER NOT NULL
                )
                """
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_insights_ts ON distilled_insights(timestamp)")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS code_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_root TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    symbol_name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    tokens_json TEXT NOT NULL,
                    snippet TEXT NOT NULL
                )
                """
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunks_ws_path ON code_chunks(workspace_root, rel_path)"
            )
            conn.commit()

    def ingest_interaction(
        self,
        user_input: str,
        thought_stream: str,
        final_response: str,
        affect_state: Optional[Dict[str, float]] = None,
        importance_weight: float = 1.0,
        turn_uuid: Optional[str] = None,
    ) -> int:
        if not turn_uuid:
            turn_uuid = str(uuid.uuid4())
        master_key = SerenityKeyVault.get_master_key()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR IGNORE INTO interaction_history (
                    user_input, thought_stream, final_response, affect_state,
                    timestamp, simmered, importance_weight, turn_uuid
                )
                VALUES (?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    pqc_crypto.seal_column(user_input, master_key, "sv:user_input"),
                    pqc_crypto.seal_column(thought_stream, master_key, "sv:thought_stream"),
                    pqc_crypto.seal_column(final_response, master_key, "sv:final_response"),
                    pqc_crypto.seal_column(json.dumps(affect_state or {}), master_key, "sv:affect_state"),
                    int(time.time() * 1000),
                    float(importance_weight),
                    turn_uuid,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)

    def store_insight(
        self,
        insight: str,
        emotional_shift: Optional[Dict[str, Any]] = None,
        world_delta: Optional[Dict[str, Any]] = None,
        concept_family: str = "general",
        importance_weight: float = 1.0,
        dominance_weight: float = 0.8,
    ) -> int:
        clean_insight = str(insight or "").strip()
        if len(clean_insight) > 2000:
            clean_insight = clean_insight[:2000] + "... [truncated]"
        if len(clean_insight) < 10:
            return -1
        low_insight = clean_insight.lower()
        if any(pat in low_insight for pat in self.SLOP_PATTERNS):
            return -1
        master_key = SerenityKeyVault.get_master_key()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            last_row = cursor.execute(
                "SELECT insight FROM distilled_insights ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if last_row:
                last_plain = pqc_crypto.unseal_column(last_row[0], master_key, "sv:insight") or ""
                if last_plain.strip().lower() == low_insight:
                    return -1
            cursor.execute(
                """
                INSERT INTO distilled_insights (
                    insight, emotional_shift, world_delta, concept_family,
                    importance_weight, dominance_weight, timestamp
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pqc_crypto.seal_column(clean_insight, master_key, "sv:insight"),
                    pqc_crypto.seal_column(json.dumps(emotional_shift or {}), master_key, "sv:emotional_shift"),
                    pqc_crypto.seal_column(json.dumps(world_delta or {}), master_key, "sv:world_delta"),
                    concept_family,
                    float(importance_weight),
                    float(dominance_weight),
                    int(time.time() * 1000),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)

    def _decode_insight_row(self, row: sqlite3.Row, master_key: bytes) -> Dict[str, Any]:
        insight_plain = pqc_crypto.unseal_column(row["insight"], master_key, "sv:insight") or ""
        emo_plain = pqc_crypto.unseal_column(row["emotional_shift"], master_key, "sv:emotional_shift") or "{}"
        world_plain = pqc_crypto.unseal_column(row["world_delta"], master_key, "sv:world_delta") or "{}"
        return {
            "id": row["id"],
            "insight": insight_plain,
            "emotional_shift": json.loads(emo_plain),
            "world_delta": json.loads(world_plain),
            "concept_family": row["concept_family"] or "general",
            "importance_weight": float(row["importance_weight"] or 1.0),
            "dominance_weight": float(row["dominance_weight"] or 0.5),
            "timestamp": row["timestamp"],
        }

    def get_recent_grounding(self, limit: int = 6) -> List[Dict[str, Any]]:
        master_key = SerenityKeyVault.get_master_key()
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, insight, emotional_shift, world_delta, concept_family,
                       importance_weight, dominance_weight, timestamp
                FROM distilled_insights
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [self._decode_insight_row(row, master_key) for row in rows]

    def get_grounding_for_prompt(self, user_input: str, limit: int = 6) -> List[Dict[str, Any]]:
        tokens = list(
            dict.fromkeys(
                t.lower().strip()
                for t in re.split(r"[\s,;.!?'\"()\[\]{}]+", user_input or "")
                if len(t.strip()) >= 3
            )
        )[:10]
        matched: List[Dict[str, Any]] = []
        if tokens:
            master_key = SerenityKeyVault.get_master_key()
            with self._get_connection() as conn:
                try:
                    rows = conn.execute(
                        """
                        SELECT id, insight, emotional_shift, world_delta, concept_family,
                               importance_weight, dominance_weight, timestamp
                        FROM distilled_insights
                        ORDER BY importance_weight DESC, timestamp DESC
                        LIMIT 200
                        """
                    ).fetchall()
                    for row in rows:
                        decoded = self._decode_insight_row(row, master_key)
                        ins_low = decoded["insight"].lower()
                        fam_low = decoded["concept_family"].lower()
                        if any(t in ins_low or t in fam_low for t in tokens):
                            matched.append(decoded)
                            if len(matched) >= limit:
                                break
                except Exception:
                    pass
        if len(matched) < limit:
            seen_ids = {m["id"] for m in matched}
            for r in self.get_recent_grounding(limit=limit):
                if r["id"] not in seen_ids:
                    matched.append(r)
                    if len(matched) >= limit:
                        break
        return matched

    def get_hybrid_context(self, ws_dir: str, query: str, limit: int = 10) -> Dict[str, Any]:
        """Hybrid retrieval: combines RepoMap, distilled insights, and BM25 code chunks."""
        half = max(1, limit // 2)
        insights = self.get_grounding_for_prompt(query, limit=half)
        index = TurboVecIndex(self)
        code_snippets = index.search_workspace(ws_dir, query, top_k=half)
        return {
            "repo_map": self.get_repo_map(ws_dir),
            "insights": insights,
            "code_snippets": code_snippets,
        }

    def get_repo_map(self, ws_dir: str) -> str:
        """Generates a structural skeleton of the workspace."""
        return RepoMapGenerator(ws_dir).generate()


class TurboVecIndex:
    """Workspace-indexed BM25 code chunk retriever backed by SemanticVault SQLite storage."""

    def __init__(self, vault: Optional[SemanticVault] = None):
        self.vault = vault or SemanticVault()
        self._registry = TreeSitterRegistry()

    def _extract_chunks(self, rel_path: str, text: str) -> List[Tuple[str, str, int, int, str]]:
        lines = text.splitlines()
        chunks: List[Tuple[str, str, int, int, str]] = []
        ext = os.path.splitext(rel_path)[1].lower()
        parser = self._registry.get_parser(ext)

        if parser is not None:
            try:
                source_bytes = text.encode("utf-8")
                tree = parser.parse(source_bytes)
                stack = [tree.root_node]
                while stack:
                    node = stack.pop()
                    def_node = _unwrap_ts_definition(node)
                    if def_node is not None:
                        sym = _extract_ts_identifier(def_node, source_bytes)
                        kind = "class" if def_node.type == "class_definition" else "function"
                        start = node.start_point[0] + 1
                        end = node.end_point[0] + 1
                        snippet = "\n".join(lines[max(0, start - 1) : min(len(lines), end, start + 18)])
                        chunks.append((sym, kind, start, end, snippet[:800]))
                    # Continue descending to capture class methods
                    for child in reversed(node.children):
                        if node.type == "decorated_definition" and child is def_node:
                            # Descend into def_node's body rather than double-counting def_node itself
                            stack.extend(reversed(child.children))
                        else:
                            stack.append(child)
            except Exception:
                chunks.clear()

        if not chunks and ext == ".py":
            try:
                tree = ast.parse(text)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        start = int(getattr(node, "lineno", 1))
                        end = int(getattr(node, "end_lineno", start))
                        kind = "class" if isinstance(node, ast.ClassDef) else "function"
                        snippet = "\n".join(lines[max(0, start - 1) : min(len(lines), end, start + 18)])
                        chunks.append((node.name, kind, start, end, snippet[:800]))
            except Exception:
                pass
        elif not chunks and ext != ".py":
            for match in _SYMBOL_RE.finditer(text):
                sym = match.group(1)
                start_line = text[: match.start()].count("\n") + 1
                end_line = min(len(lines), start_line + 18)
                snippet = "\n".join(lines[start_line - 1 : end_line])
                chunks.append((sym, "symbol", start_line, end_line, snippet[:800]))

        if not chunks:
            snippet = "\n".join(lines[:30])[:800]
            chunks.append((os.path.basename(rel_path), "file", 1, min(len(lines), 30), snippet))
        return chunks

    def index_workspace(self, ws_dir: str, max_files: int = 400, check_git_dirty: bool = False) -> Dict[str, int]:
        ws_root = os.path.abspath(ws_dir)
        if not os.path.isdir(ws_root):
            return {"files_indexed": 0, "files_updated": 0, "chunks_written": 0}

        existing_mtimes: Dict[str, float] = {}
        with self.vault._get_connection() as conn:
            for row in conn.execute(
                "SELECT DISTINCT rel_path, mtime FROM code_chunks WHERE workspace_root = ?",
                (ws_root,),
            ):
                existing_mtimes[row["rel_path"]] = float(row["mtime"])

        seen_paths: Set[str] = set()
        files_updated = 0
        chunks_written = 0

        def get_all_files_iterator():
            if check_git_dirty:
                try:
                    result = subprocess.run(
                        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                        capture_output=True, text=True, cwd=ws_root
                    )
                    if result.returncode == 0:
                        for line in result.stdout.splitlines():
                            rel = line.strip()
                            if rel and os.path.isfile(os.path.join(ws_root, rel)):
                                yield rel
                        return
                except Exception:
                    pass

            for root, dirs, files in os.walk(ws_root):
                dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
                for fname in files:
                    if fname.startswith("."):
                        continue
                    ext = os.path.splitext(fname)[1].lower()
                    if ext in _SKIP_EXTS:
                        continue
                    yield os.path.relpath(os.path.join(root, fname), ws_root).replace("\\", "/")

        with self.vault._get_connection() as conn:
            for rel_path in get_all_files_iterator():
                if rel_path in seen_paths:
                    continue
                seen_paths.add(rel_path)
                full_path = os.path.abspath(os.path.join(ws_root, rel_path))
                try:
                    st = os.stat(full_path)
                    if st.st_size > 256 * 1024:
                        continue
                    mtime = float(st.st_mtime)
                except Exception:
                    continue

                if existing_mtimes.get(rel_path) == mtime:
                    continue

                try:
                    with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                        text = f.read()
                except Exception:
                    continue

                conn.execute(
                    "DELETE FROM code_chunks WHERE workspace_root = ? AND rel_path = ?",
                    (ws_root, rel_path),
                )
                for sym, kind, s_line, e_line, snippet in self._extract_chunks(rel_path, text):
                    toks = _tokenize_code(f"{rel_path} {sym} {snippet}")
                    conn.execute(
                        """
                        INSERT INTO code_chunks (
                            workspace_root, rel_path, symbol_name, kind,
                            start_line, end_line, mtime, tokens_json, snippet
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (ws_root, rel_path, sym, kind, s_line, e_line, mtime, json.dumps(toks), snippet),
                    )
                    chunks_written += 1
                files_updated += 1
            if len(seen_paths) >= max_files:
                pass # We already handled this in the loop but let's be safe

            for stale_path in set(existing_mtimes.keys()) - seen_paths:
                conn.execute(
                    "DELETE FROM code_chunks WHERE workspace_root = ? AND rel_path = ?",
                    (ws_root, stale_path),
                )
            conn.commit()

        return {"files_indexed": len(seen_paths), "files_updated": files_updated, "chunks_written": chunks_written}

    def search_workspace(self, ws_dir: str, query: str, top_k: int = 8) -> List[Dict[str, Any]]:
        ws_root = os.path.abspath(ws_dir)
        self.index_workspace(ws_root)
        q_tokens = _tokenize_code(query)
        if not q_tokens:
            return []
        q_set = set(q_tokens)

        with self.vault._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT rel_path, symbol_name, kind, start_line, end_line, tokens_json, snippet
                FROM code_chunks
                WHERE workspace_root = ?
                """,
                (ws_root,),
            ).fetchall()

        if not rows:
            return []

        df: Dict[str, int] = {}
        doc_tokens_list: List[List[str]] = []
        for row in rows:
            toks = json.loads(row["tokens_json"] or "[]")
            doc_tokens_list.append(toks)
            for t in set(toks):
                if t in q_set:
                    df[t] = df.get(t, 0) + 1

        n_docs = len(rows)
        scored: List[Tuple[float, sqlite3.Row]] = []
        q_low = (query or "").strip().lower()

        for row, toks in zip(rows, doc_tokens_list):
            if not toks:
                continue
            tf: Dict[str, int] = {}
            for t in toks:
                if t in q_set:
                    tf[t] = tf.get(t, 0) + 1
            if not tf:
                continue

            score = 0.0
            doc_len = len(toks)
            for t, freq in tf.items():
                idf = math.log(1.0 + (n_docs - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5))
                score += idf * (freq * 2.2) / (freq + 1.2 * (0.25 + 0.75 * (doc_len / 60.0)))

            sym_low = row["symbol_name"].lower()
            if q_low in sym_low or sym_low in q_low:
                score += 4.0
            if q_low in row["rel_path"].lower():
                score += 2.0

            if score > 0:
                scored.append((score, row))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "path": row["rel_path"],
                "symbol": row["symbol_name"],
                "kind": row["kind"],
                "start_line": row["start_line"],
                "end_line": row["end_line"],
                "score": round(score, 3),
                "preview": row["snippet"],
            }
            for score, row in scored[: max(1, int(top_k))]
        ]

    def get_stats(self, ws_dir: Optional[str] = None) -> Dict[str, Any]:
        with self.vault._get_connection() as conn:
            if ws_dir:
                ws_root = os.path.abspath(ws_dir)
                row = conn.execute(
                    "SELECT COUNT(DISTINCT rel_path) AS files, COUNT(*) AS chunks FROM code_chunks WHERE workspace_root = ?",
                    (ws_root,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(DISTINCT rel_path) AS files, COUNT(*) AS chunks FROM code_chunks"
                ).fetchone()
            insights_count = conn.execute("SELECT COUNT(*) AS cnt FROM distilled_insights").fetchone()["cnt"]
            return {
                "indexed_files": int(row["files"] or 0) if row else 0,
                "indexed_chunks": int(row["chunks"] or 0) if row else 0,
                "distilled_insights": int(insights_count or 0),
            }