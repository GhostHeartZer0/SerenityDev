"""Comprehensive tests for Phase 2 (Dual-Slot, Electron Sidecar, GGUF Inspector),
Phase 3 (Permissions, Approvals, Diagnostics, Checkpoints), and Context Ring-Buffer Addon.
"""

import asyncio
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import serenitydevserver as srv  # noqa: E402
from serenity_core import state  # noqa: E402
from serenity_core.context import (  # noqa: E402
    ContextRingBuffer,
    PinnedFrame,
    TieredScratchpad,
    ToolTurn,
    scale_tier_budgets,
)
from serenity_core.inference.manager import (  # noqa: E402
    _build_llama_server_cmd,
    arbitrate_fim_vram,
    inspect_gguf_metadata,
)
from serenity_core.orchestrator.autonomy import (  # noqa: E402
    format_workflow_guidance,
    get_permission_spec,
    normalize_permission_level,
)
from serenity_core.orchestrator.queue import global_circuit_breaker  # noqa: E402
from serenity_core.tools.approval import (  # noqa: E402
    global_approval_broker,
    is_command_catastrophic,
    is_command_preapproved,
)
from serenity_core.tools.checkpoints import CheckpointManager  # noqa: E402
from serenity_core.tools.diagnostics import (  # noqa: E402
    global_diagnostics_store,
    run_post_edit_verification,
)
from serenity_core.tools.executor import dispatch_tool_call  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_phase23(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "SERENITY_CONFIG_PATH", str(tmp_path / "serenity_config.json"))
    monkeypatch.setattr(srv, "SERENITY_CONFIG_PATH", str(tmp_path / "serenity_config.json"), raising=False)
    monkeypatch.setattr(state, "MEMORY_STORE_PATH", str(tmp_path / "long_term_memory.json"))
    monkeypatch.setattr(srv, "MEMORY_STORE_PATH", str(tmp_path / "long_term_memory.json"), raising=False)
    monkeypatch.setattr(state, "cache_dir", str(tmp_path / ".serenity_cache"))
    monkeypatch.setattr(state, "permission_level", "ask_command")
    monkeypatch.setattr(srv, "permission_level", "ask_command", raising=False)
    monkeypatch.setattr(state, "autonomy_level", 3)
    monkeypatch.setattr(srv, "autonomy_level", 3, raising=False)
    monkeypatch.setattr(state, "approved_command_patterns", [])
    monkeypatch.setattr(state, "workflow_enabled", False)
    yield


def _write_gguf(path: Path, arch: str = "gemma4", layers: int = 30, ctx: int = 32768, experts: int = 128, used: int = 8) -> None:
    def _str_kv(key: str, val: str) -> bytes:
        kb, vb = key.encode("utf-8"), val.encode("utf-8")
        return struct.pack("<Q", len(kb)) + kb + struct.pack("<I", 8) + struct.pack("<Q", len(vb)) + vb

    def _u32_kv(key: str, val: int) -> bytes:
        kb = key.encode("utf-8")
        return struct.pack("<Q", len(kb)) + kb + struct.pack("<I", 4) + struct.pack("<I", val)

    header = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", 5)
    body = (
        _str_kv("general.architecture", arch)
        + _u32_kv(f"{arch}.block_count", layers)
        + _u32_kv(f"{arch}.context_length", ctx)
        + _u32_kv(f"{arch}.expert_count", experts)
        + _u32_kv(f"{arch}.expert_used_count", used)
    )
    path.write_bytes(header + body)


def test_dual_slot_cmd_cache_reuse_vram_arbitration_and_gguf_inspector(tmp_path, monkeypatch):
    gguf_file = tmp_path / "gemma-4-26B-A4B-Q4_K_XL.gguf"
    _write_gguf(gguf_file, arch="gemma4", layers=30, ctx=32768, experts=128, used=8)

    cmd_8080 = _build_llama_server_cmd("llama-server.exe", "gemma-4-26B-A4B", str(gguf_file), 16384, 24, True, port=8080)
    assert "--port" in cmd_8080 and "8080" in cmd_8080
    assert "--cache-reuse" in cmd_8080 and "256" in cmd_8080
    assert "-fa" in cmd_8080 and "on" in cmd_8080

    cmd_8081 = _build_llama_server_cmd("llama-server.exe", "codegemma-2b", str(gguf_file), 4096, 0, False, port=8081)
    assert "--port" in cmd_8081 and "8081" in cmd_8081
    assert "-fa" in cmd_8081 and "off" in cmd_8081

    with patch("serenity_core.inference.manager.resolve_gguf_path", return_value=str(gguf_file)):
        meta = inspect_gguf_metadata("gemma-4-26B-A4B-Q4_K_XL")
    assert meta["architecture"] == "gemma4"
    assert meta["quantization"] == "Q4_K_XL"
    assert meta["layers"] == 30
    assert meta["context_length"] == 32768
    assert meta["is_moe"] is True
    assert meta["expert_count"] == 128
    assert meta["expert_used_count"] == 8

    # VRAM arbitration: GPU vs 6GB saturated CPU fallback vs paused_vram
    with patch("serenity_core.inference.manager.get_model_info", return_value=(18, 1200 * 1024 * 1024, 8192)):
        with patch("serenity_core.inference.manager.get_vram_info", return_value={"free": 3500.0, "total": 6144.0, "available_target": 2500.0, "used": 2644.0, "self_used": 0.0, "headroom": 1000.0}):
            res_gpu = arbitrate_fim_vram("codegemma-2b")
            assert res_gpu["mode"] == "gpu"

        with patch("serenity_core.inference.manager.get_vram_info", return_value={"free": 400.0, "total": 6144.0, "available_target": 200.0, "used": 5744.0, "self_used": 0.0, "headroom": 1000.0}):
            with patch("serenity_core.hardware.HardwareProfile.get_total_ram_gb", return_value=32.0):
                res_cpu = arbitrate_fim_vram("codegemma-2b")
                assert res_cpu["mode"] == "cpu_fallback"
                assert res_cpu["gpu_layers"] == 0

            with patch("serenity_core.hardware.HardwareProfile.get_total_ram_gb", return_value=8.0):
                res_pause = arbitrate_fim_vram("codegemma-2b")
                assert res_pause["mode"] == "paused_vram"

    client = TestClient(srv.app, base_url="http://localhost")
    emb = client.post("/v1/embeddings", json={"input": ["hello world", "serenity ide"]})
    assert emb.status_code == 200
    assert len(emb.json()["data"]) == 2
    assert len(emb.json()["data"][0]["embedding"]) == 64

    st = client.get("/api/status").json()
    assert "slots" in st and "primary" in st["slots"] and "fim" in st["slots"]


def test_permission_levels_workflow_and_command_approval(tmp_path):
    assert normalize_permission_level(0) == "read_only"
    assert normalize_permission_level(2) == "edit"
    assert normalize_permission_level(3) == "ask_command"
    assert normalize_permission_level("full_auto") == "full_auto"
    assert get_permission_spec("edit")["allow_writes"] is True
    assert get_permission_spec("edit")["allow_commands"] is False

    wf = format_workflow_guidance(True)
    assert "Analyze & Plan" in wf and "Confirm Tests Pass & Document" in wf
    assert format_workflow_guidance(False) == ""

    ws = tmp_path / "ws"
    ws.mkdir()
    state.set_attr("permission_level", "edit")
    state.set_attr("autonomy_level", 2)
    w_ok = dispatch_tool_call("write_file", {"path": "ok.txt", "content": "hi"}, workspace_dir=str(ws))
    assert w_ok["is_error"] is False
    c_blk = dispatch_tool_call("run_command", {"command": "echo hi"}, workspace_dir=str(ws))
    assert c_blk["is_error"] is True

    assert is_command_catastrophic("rm -rf /") is True
    assert is_command_preapproved("git status") is True

    async def _approval_flow():
        item = global_approval_broker.create_pending("custom_tool --flag", str(ws))
        assert len(global_approval_broker.list_pending()) == 1
        assert global_approval_broker.resolve_approval(item.approval_id, "allow_pattern", r"^custom_tool\b") is True
        ok, reason = await global_approval_broker.wait_for_decision(item, timeout=2.0)
        assert ok is True and reason == "allow_pattern"
        assert is_command_preapproved("custom_tool --other") is True

    asyncio.run(_approval_flow())

    # Even with command_approved=True, catastrophic commands are blocked
    state.set_attr("permission_level", "ask_command")
    state.set_attr("autonomy_level", 3)
    bad = dispatch_tool_call("run_command", {"command": "rm -rf /"}, workspace_dir=str(ws), command_approved=True)
    assert bad["is_error"] is True


def test_diagnostics_checkpoints_session_compact_and_backup(tmp_path):
    ws = tmp_path / "repo"
    ws.mkdir()
    bad_py = ws / "broken.py"
    bad_py.write_text("def oops(:\n    pass\n", encoding="utf-8")
    v_res = run_post_edit_verification(str(bad_py), str(ws))
    assert v_res["ok"] is False
    assert any("SyntaxError" in e["message"] for e in v_res["errors"])

    client = TestClient(srv.app, base_url="http://localhost")
    sync_r = client.post("/api/diagnostics/sync", json={
        "workspace_dir": str(ws),
        "diagnostics": [{"path": "broken.py", "line": 1, "column": 9, "severity": "error", "message": "Syntax error", "source": "pyright"}],
    })
    assert sync_r.status_code == 200 and sync_r.json()["count"] == 1

    tool_d = dispatch_tool_call("get_diagnostics", {"path": "broken.py"}, workspace_dir=str(ws))
    assert tool_d["is_error"] is False and "Syntax error" in tool_d["tool_context"]

    mcp_d = client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {"uri": "workspace://diagnostics", "workspace_dir": str(ws)}})
    assert mcp_d.status_code == 200
    assert "Syntax error" in mcp_d.json()["result"]["contents"][0]["text"]

    # Git Checkpoint create + restore
    subprocess.run(["git", "init"], cwd=str(ws), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@serenity.local"], cwd=str(ws), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "SerenityTest"], cwd=str(ws), check=True, capture_output=True)
    tracked = ws / "app.txt"
    tracked.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.txt"], cwd=str(ws), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(ws), check=True, capture_output=True)

    cp_r = client.post("/api/checkpoints/create", json={"workspace_dir": str(ws), "label": "before edit"})
    assert cp_r.status_code == 200
    cp_id = cp_r.json()["checkpoint"]["id"]

    tracked.write_text("v2 mutated\n", encoding="utf-8")
    extra = ws / "new_untracked.txt"
    extra.write_text("temp\n", encoding="utf-8")

    rest_r = client.post("/api/checkpoints/restore", json={"checkpoint_id": cp_id})
    assert rest_r.status_code == 200
    assert tracked.read_text(encoding="utf-8") == "v1\n"
    assert not extra.exists()

    # Session compact & circuit breaker reset & edit backup
    state.sessions_history["s1"] = [{"prompt": f"p{i}", "answer": "a" * 2000} for i in range(10)]
    comp_r = client.post("/api/session/s1/compact")
    assert comp_r.status_code == 200 and comp_r.json()["after"] <= comp_r.json()["before"]

    state.file_edit_backups["bak_test"] = {"file_path": str(tracked), "content": "orig", "timestamp": 1.0}
    bak_r = client.get("/api/edit/backup/bak_test")
    assert bak_r.status_code == 200 and bak_r.json()["content"] == "orig"

    global_circuit_breaker.record_failure()
    cb_r = client.post("/api/control/reset_breaker")
    assert cb_r.status_code == 200 and cb_r.json()["failures"] == 0


def test_context_ring_buffer_addon():
    t0, t1, t2 = scale_tier_budgets(16384)
    assert t0 >= 512 and t1 >= 2048 and t2 >= 1024

    frame = PinnedFrame(system_prompt="sys", active_objective="fix bug", verified_signatures={"a.py": "def f():"})
    rendered = frame.render()
    assert "Active Objective" in rendered and "def f():" in rendered

    rb = ContextRingBuffer(max_raw_turns=2, max_tier1_tokens=100)
    rb.append_turn(ToolTurn(1, "read_file", {"path": "a.py"}, "line1", 20, "a.py", "ok"), workspace_rev=0)
    osc = rb.check_oscillation("read_file", {"path": "a.py"}, workspace_rev=0)
    assert osc is not None and "CIRCUIT BREAKER" in osc

    rb.append_turn(ToolTurn(2, "read_file", {"path": "b.py"}, "line2", 20, "b.py", "ok"), workspace_rev=1)
    rb.append_turn(ToolTurn(3, "read_file", {"path": "c.py"}, "line3", 20, "c.py", "ok"), workspace_rev=1)
    rb.append_turn(ToolTurn(4, "read_file", {"path": "d.py"}, "line4", 20, "d.py", "ok"), workspace_rev=1)
    assert len(rb.raw_turns) == 2
    assert len(rb.receipts) == 1
    assert "Historical Tool Receipts" in rb.render_tier1()

    sp = TieredScratchpad(max_tier2_tokens=500)
    sp.add_note("diff", "hunk")
    assert "hunk" in sp.render_tier2()
    sp.commit_step()
    assert sp.render_tier2() == "(empty)"


def test_electron_sidecar_syntax():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not on PATH")
    res = subprocess.run([node_bin, "--check", str(REPO_ROOT / "ide_build" / "serenity_main.mjs")], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
