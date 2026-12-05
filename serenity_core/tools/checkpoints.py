"""Lightweight multi-file Git/file checkpoints for one-click turn rollback."""

import json
import os
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional

from serenity_core import state


def _run_git(args: List[str], cwd: str) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=flags,
    )


class CheckpointManager:
    """Creates and restores pre-edit snapshots stored under .serenity_cache/checkpoints."""

    @staticmethod
    def _index_path() -> str:
        return os.path.join(state.cache_dir, "checkpoints", "index.json")

    @classmethod
    def _load_index(cls) -> Dict[str, Dict[str, Any]]:
        path = cls._index_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _save_index(cls, data: Dict[str, Dict[str, Any]]) -> None:
        path = cls._index_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Keep most recent 40 checkpoints
        if len(data) > 40:
            ordered = sorted(data.items(), key=lambda kv: kv[1].get("created_at", 0), reverse=True)[:40]
            data = dict(ordered)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    @classmethod
    def create_checkpoint(cls, workspace_dir: str, label: str = "") -> Dict[str, Any]:
        ws_abs = os.path.abspath(workspace_dir)
        cp_id = f"cp_{uuid.uuid4().hex[:10]}"
        entry: Dict[str, Any] = {
            "id": cp_id,
            "workspace_dir": ws_abs,
            "label": (label or "Pre-edit checkpoint")[:120],
            "created_at": time.time(),
            "kind": "non_git",
        }

        if os.path.isdir(ws_abs):
            try:
                is_git = _run_git(["rev-parse", "--is-inside-work-tree"], ws_abs)
                if is_git.returncode == 0 and is_git.stdout.strip() == "true":
                    head_res = _run_git(["rev-parse", "HEAD"], ws_abs)
                    stash_res = _run_git(["stash", "create"], ws_abs)
                    untracked_res = _run_git(["ls-files", "--others", "--exclude-standard"], ws_abs)
                    entry["kind"] = "git"
                    entry["head_oid"] = head_res.stdout.strip() if head_res.returncode == 0 else ""
                    entry["stash_oid"] = stash_res.stdout.strip() if stash_res.returncode == 0 else ""
                    entry["untracked_before"] = [
                        line.strip() for line in untracked_res.stdout.splitlines() if line.strip()
                    ]
            except Exception:
                pass

        idx = cls._load_index()
        idx[cp_id] = entry
        cls._save_index(idx)
        return entry

    @classmethod
    def restore_checkpoint(cls, checkpoint_id: str) -> Dict[str, Any]:
        idx = cls._load_index()
        entry = idx.get(checkpoint_id)
        if not entry:
            return {"ok": False, "error": f"Checkpoint '{checkpoint_id}' not found."}

        ws_abs = entry["workspace_dir"]
        if entry.get("kind") != "git":
            return {"ok": False, "error": "Non-git workspace checkpoint requires individual file backup revert."}

        target_oid = entry.get("stash_oid") or entry.get("head_oid")
        if not target_oid:
            return {"ok": False, "error": "Checkpoint has no valid Git OID."}

        res = _run_git(["checkout", target_oid, "--", "."], ws_abs)
        if res.returncode != 0:
            return {"ok": False, "error": res.stderr.strip() or "git checkout failed"}

        # Remove untracked files created after checkpoint
        before_set = set(entry.get("untracked_before") or [])
        now_res = _run_git(["ls-files", "--others", "--exclude-standard"], ws_abs)
        removed_files: List[str] = []
        if now_res.returncode == 0:
            for rel in now_res.stdout.splitlines():
                rel_clean = rel.strip()
                if rel_clean and rel_clean not in before_set:
                    abs_target = os.path.abspath(os.path.join(ws_abs, rel_clean))
                    if abs_target.startswith(ws_abs) and os.path.isfile(abs_target):
                        try:
                            os.remove(abs_target)
                            removed_files.append(rel_clean)
                        except Exception:
                            pass

        return {"ok": True, "checkpoint_id": checkpoint_id, "restored_oid": target_oid, "removed_untracked": removed_files}

    @classmethod
    def list_checkpoints(cls, workspace_dir: Optional[str] = None) -> List[Dict[str, Any]]:
        idx = cls._load_index()
        items = list(idx.values())
        if workspace_dir:
            ws_abs = os.path.abspath(workspace_dir)
            items = [it for it in items if it.get("workspace_dir") == ws_abs]
        items.sort(key=lambda it: it.get("created_at", 0), reverse=True)
        return items
