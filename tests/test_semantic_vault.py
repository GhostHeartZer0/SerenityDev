import asyncio
import os
import subprocess
import time
from pathlib import Path

import pytest

from serenity_core.tools.approval import global_approval_broker
from serenity_core.tools.dynamic_tools import (
    DynamicToolRegistry,
    _approved_tool_hashes,
    execute_dynamic_tool,
)
from serenity_core.tools.semantic_vault import SemanticVault, TurboVecIndex


def test_incremental_mtime_and_git_reindexing(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    db = tmp_path / "vault.db"

    subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True, capture_output=True)

    f1 = ws / "alpha.py"
    f1.write_text("def alpha_fn():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "alpha.py"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)

    vault = SemanticVault(db_path=str(db))
    idx = TurboVecIndex(vault)

    s1 = idx.index_workspace(str(ws), check_git_dirty=True)
    assert s1["files_indexed"] == 1
    assert s1["files_updated"] == 1

    # Unchanged file -> 0 updates
    s2 = idx.index_workspace(str(ws), check_git_dirty=True)
    assert s2["files_indexed"] == 1
    assert s2["files_updated"] == 0

    # Untracked new file + modified file with bumped mtime
    f2 = ws / "beta.py"
    f2.write_text("def beta_fn():\n    return 2\n", encoding="utf-8")
    time.sleep(0.02)
    f1.write_text("def alpha_fn():\n    return 99\n", encoding="utf-8")

    s3 = idx.index_workspace(str(ws), check_git_dirty=True)
    assert s3["files_indexed"] == 2
    assert s3["files_updated"] == 2

    # Remove beta.py -> stale chunks cleaned
    f2.unlink()
    s4 = idx.index_workspace(str(ws), check_git_dirty=True)
    assert s4["files_indexed"] == 1
    assert idx.get_stats(str(ws))["indexed_files"] == 1


def test_utf8_byte_offset_symbol_accuracy(tmp_path: Path):
    ws = tmp_path / "ws_utf8"
    ws.mkdir()
    db = tmp_path / "vault_utf8.db"

    # Multi-byte UTF-8 chars (emojis, CJK, accented) before definitions
    py_file = ws / "unicode_mod.py"
    py_file.write_text(
        '# Header: 🚀 日本語 café résumé\n'
        'BANNER = "αβγδε 🎉"\n\n'
        'class UnicodeService:\n'
        '    def handle_café(self):\n'
        '        return "ok"\n\n'
        'def compute_delta():\n'
        '    return 42\n',
        encoding="utf-8",
    )

    vault = SemanticVault(db_path=str(db))
    idx = TurboVecIndex(vault)
    idx.index_workspace(str(ws))

    res_cls = idx.search_workspace(str(ws), "UnicodeService", top_k=3)
    assert any(r["symbol"] == "UnicodeService" and r["kind"] == "class" and r["start_line"] == 4 for r in res_cls)

    res_fn = idx.search_workspace(str(ws), "compute_delta", top_k=3)
    assert any(r["symbol"] == "compute_delta" and r["kind"] == "function" and r["start_line"] == 8 for r in res_fn)


def test_bm25_recall_and_insight_cap(tmp_path: Path):
    ws = tmp_path / "ws_bm25"
    ws.mkdir()
    db = tmp_path / "vault_bm25.db"

    (ws / "auth.py").write_text("def verify_pqc_token(token):\n    return bool(token)\n", encoding="utf-8")
    (ws / "math_ops.py").write_text("def multiply_matrix(a, b):\n    return a\n", encoding="utf-8")

    vault = SemanticVault(db_path=str(db))
    idx = TurboVecIndex(vault)
    idx.index_workspace(str(ws))

    hits = idx.search_workspace(str(ws), "verify_pqc_token", top_k=1)
    assert len(hits) == 1
    assert hits[0]["symbol"] == "verify_pqc_token"
    assert len(hits[0]["preview"]) <= 800

    # Distilled insight cap prevents 50 KB bloat
    noisy = "X" * 50_000
    row_id = vault.store_insight(f"Tool output: {noisy}")
    assert row_id > 0
    recent = vault.get_recent_grounding(limit=1)
    assert len(recent[0]["insight"]) <= 2020

    hybrid = vault.get_hybrid_context(str(ws), "verify_pqc_token", limit=4)
    assert len(hybrid["code_snippets"]) <= 2
    assert len(hybrid["insights"]) <= 2


@pytest.mark.asyncio
async def test_dynamic_tool_hitl_hash_and_subprocess_sandbox(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws_dyn"
    tools_dir = ws / ".serenity" / "tools"
    tools_dir.mkdir(parents=True)
    db = tmp_path / "vault_dyn.db"
    from serenity_core import state as _state
    orig_vault_path = _state.get_attr("SEMANTIC_VAULT_PATH", _state.SEMANTIC_VAULT_PATH)
    _state.set_attr("SEMANTIC_VAULT_PATH", str(db))
    monkeypatch.setattr(_state, "SEMANTIC_VAULT_PATH", str(db))
    _approved_tool_hashes.clear()

    tool_file = tools_dir / "echo_tool.py"
    tool_file.write_text(
        "import os\n"
        "from serenity_core.tools.dynamic_tools import DynamicToolBase\n"
        "class EchoTool(DynamicToolBase):\n"
        "    async def run(self, msg='hi'):\n"
        "        print('NOISE_' * 2000)\n"
        "        return {'cwd': os.getcwd(), 'secret': os.environ.get('LOCAL_API_KEY'), 'msg': msg}\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("LOCAL_API_KEY", "super-secret-value")
    global_approval_broker.mark_ide_active()

    seen_ids = set()

    async def auto_approve_next():
        for _ in range(100):
            for p in global_approval_broker.list_pending():
                if p["approval_id"] not in seen_ids:
                    seen_ids.add(p["approval_id"])
                    global_approval_broker.resolve_approval(p["approval_id"], "allow_once")
                    return
            await asyncio.sleep(0.01)

    # First run requires BOTH registration approval and execution approval
    async def approve_twice():
        await auto_approve_next()
        await auto_approve_next()

    approver = asyncio.create_task(approve_twice())
    res = await execute_dynamic_tool("EchoTool", {"msg": "ok"}, workspace_dir=str(ws))
    await approver

    assert res.success is True
    assert os.path.abspath(res.return_value["cwd"]) == os.path.abspath(ws)
    assert res.return_value["secret"] is None  # Sanitized env

    # Verify insight capped in SemanticVault
    vault = SemanticVault(db_path=str(db))
    recent = vault.get_recent_grounding(limit=1)
    assert len(recent[0]["insight"]) <= 1020

    # Modify file -> hash changes -> registry invalidates approval and forces fresh review
    tool_file.write_text(
        "import os\n"
        "from serenity_core.tools.dynamic_tools import DynamicToolBase\n"
        "class EchoTool(DynamicToolBase):\n"
        "    async def run(self, msg='hi'):\n"
        "        return {'v': 2, 'msg': msg}\n",
        encoding="utf-8",
    )
    reg = DynamicToolRegistry(workspace_dir=str(ws))
    assert reg.is_file_approved(str(tool_file)) is False

    # Deny re-review -> blocked
    async def deny_next():
        for _ in range(100):
            for p in global_approval_broker.list_pending():
                if p["approval_id"] not in seen_ids:
                    seen_ids.add(p["approval_id"])
                    global_approval_broker.resolve_approval(p["approval_id"], "deny")
                    return
            await asyncio.sleep(0.01)

    denier = asyncio.create_task(deny_next())
    res2 = await execute_dynamic_tool("EchoTool", {"msg": "blocked"}, workspace_dir=str(ws))
    await denier
    assert res2.success is False
    assert "registration denied" in (res2.error or "").lower()
    _state.set_attr("SEMANTIC_VAULT_PATH", orig_vault_path)
