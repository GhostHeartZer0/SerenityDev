"""Layer 1 LSP diagnostics store and post-edit verification gate."""

import ast
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

from serenity_core import state


class DiagnosticsStore:
    """In-memory workspace diagnostics synced from the IDE language servers."""

    def __init__(self) -> None:
        self._workspaces: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        self._updated_at: Dict[str, float] = {}

    @staticmethod
    def _norm_ws(ws: Optional[str]) -> str:
        return os.path.abspath(ws) if ws else os.path.abspath(state.workspace_dir)

    @staticmethod
    def _norm_rel(path_val: str, ws_abs: str) -> str:
        p = str(path_val or "").strip()
        if os.path.isabs(p):
            try:
                p = os.path.relpath(p, ws_abs)
            except ValueError:
                pass
        return p.replace("\\", "/")

    def update_workspace(self, workspace_dir: Optional[str], items: List[Dict[str, Any]]) -> int:
        ws_abs = self._norm_ws(workspace_dir)
        by_file: Dict[str, List[Dict[str, Any]]] = {}
        count = 0
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            rel = self._norm_rel(str(raw.get("path", "")), ws_abs)
            if not rel:
                continue
            entry = {
                "path": rel,
                "line": int(raw.get("line", 1)),
                "column": int(raw.get("column", 1)),
                "severity": str(raw.get("severity", "error")).lower(),
                "message": str(raw.get("message", "")).strip(),
                "source": str(raw.get("source", "lsp")),
            }
            by_file.setdefault(rel, []).append(entry)
            count += 1
        self._workspaces[ws_abs] = by_file
        self._updated_at[ws_abs] = time.time()
        return count

    def get_diagnostics(
        self,
        workspace_dir: Optional[str] = None,
        path: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        ws_abs = self._norm_ws(workspace_dir)
        by_file = self._workspaces.get(ws_abs, {})
        sev_filter = severity.lower().strip() if isinstance(severity, str) and severity.strip() else None
        rel_filter = self._norm_rel(path, ws_abs) if path else None

        results: List[Dict[str, Any]] = []
        for f_rel, entries in by_file.items():
            if rel_filter and f_rel != rel_filter and not f_rel.endswith(rel_filter):
                continue
            for item in entries:
                if sev_filter and item.get("severity") != sev_filter:
                    continue
                results.append(dict(item))
                if len(results) >= limit:
                    return results
        return results


global_diagnostics_store = DiagnosticsStore()


def run_post_edit_verification(file_path: str, workspace_dir: Optional[str] = None) -> Dict[str, Any]:
    """Run Stage A (syntax + LSP store) and Stage B (optional linter/cmd) on an edited file."""
    if not file_path or not os.path.isfile(file_path):
        return {"ok": True, "errors": []}

    errors: List[Dict[str, Any]] = []
    ext = os.path.splitext(file_path)[1].lower()

    # Stage A1: Built-in zero-dependency syntax checks
    try:
        content = open(file_path, "r", encoding="utf-8", errors="ignore").read()
        if ext == ".py":
            ast.parse(content, filename=file_path)
        elif ext == ".json":
            json.loads(content)
    except SyntaxError as se:
        errors.append({
            "stage": "syntax",
            "path": file_path,
            "line": se.lineno or 1,
            "column": se.offset or 1,
            "severity": "error",
            "message": f"SyntaxError: {se.msg}",
        })
    except json.JSONDecodeError as je:
        errors.append({
            "stage": "syntax",
            "path": file_path,
            "line": je.lineno,
            "column": je.colno,
            "severity": "error",
            "message": f"JSONDecodeError: {je.msg}",
        })
    except Exception:
        pass

    # Stage A2: Synced IDE LSP diagnostics for this file
    lsp_errs = global_diagnostics_store.get_diagnostics(workspace_dir, path=file_path, severity="error", limit=15)
    for le in lsp_errs:
        errors.append({"stage": "lsp", **le})

    # Stage B: Fast ruff check on .py if enabled and available
    if bool(state.get_attr("post_edit_verify", state.post_edit_verify)) and ext == ".py" and not errors:
        ruff_bin = shutil.which("ruff")
        if ruff_bin:
            try:
                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                res = subprocess.run(
                    [ruff_bin, "check", "--quiet", "--output-format=concise", file_path],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    creationflags=flags,
                )
                if res.returncode != 0 and res.stdout.strip():
                    for line in res.stdout.strip().splitlines()[:8]:
                        errors.append({
                            "stage": "ruff",
                            "path": file_path,
                            "line": 1,
                            "column": 1,
                            "severity": "error",
                            "message": line.strip(),
                        })
            except Exception:
                pass

    return {"ok": len(errors) == 0, "errors": errors}
