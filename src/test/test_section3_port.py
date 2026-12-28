"""Comprehensive unit & integration tests for Section 3 (Environment M port) & FIM templates."""

import json
import os
import socket
import struct
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import serenitydevserver as srv  # noqa: E402
from serenity_core import state  # noqa: E402
from serenity_core.hardware import HardwareProfile, SystemMonitor, patch_gguf_architecture, run_auto_detect  # noqa: E402
from serenity_core.inference.formatting import clean_fim_completion, detect_fim_family, format_fim_prompt  # noqa: E402
from serenity_core.orchestrator.autonomy import OrchestrationManager, get_autonomy_spec  # noqa: E402
from serenity_core.orchestrator.dynamic_params import DynamicParamRegistry  # noqa: E402
from serenity_core.orchestrator.engine import StreamingThoughtFilter  # noqa: E402
from serenity_core.orchestrator.kv_manager import KVManager, TriAttentionScorer, TurboQuantCache  # noqa: E402
from serenity_core.security.network_guard import disable_offline_mode, enable_offline_mode, is_offline_mode  # noqa: E402
from serenity_core.tools.executor import dispatch_tool_call, validate_tool_schema  # noqa: E402
from serenity_core.tools.semantic_vault import SemanticVault, TurboVecIndex  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "SERENITY_CONFIG_PATH", str(tmp_path / "serenity_config.json"))
    monkeypatch.setattr(srv, "SERENITY_CONFIG_PATH", str(tmp_path / "serenity_config.json"), raising=False)
    monkeypatch.setattr(state, "MEMORY_STORE_PATH", str(tmp_path / "long_term_memory.json"))
    monkeypatch.setattr(srv, "MEMORY_STORE_PATH", str(tmp_path / "long_term_memory.json"), raising=False)
    monkeypatch.setattr(state, "SEMANTIC_VAULT_PATH", str(tmp_path / "semantic_vault.db"))
    monkeypatch.setattr(state, "autonomy_level", 3)
    monkeypatch.setattr(srv, "autonomy_level", 3, raising=False)
    monkeypatch.setattr(state, "permission_level", "ask_command")
    monkeypatch.setattr(srv, "permission_level", "ask_command", raising=False)
    monkeypatch.setattr(state, "offline_mode", False)
    monkeypatch.setattr(srv, "offline_mode", False, raising=False)
    disable_offline_mode()
    yield
    disable_offline_mode()


def test_fim_model_family_templates_and_endpoint():
    assert detect_fim_family("codegemma-2b-f16") == "codegemma"
    assert detect_fim_family("qwen2.5-coder-7b") == "qwen_coder"
    assert detect_fim_family("starcoder2-3b") == "starcoder"
    assert detect_fim_family("deepseek-coder-6.7b") == "deepseek_coder"
    assert detect_fim_family("codellama-7b") == "codellama"

    p_cg, s_cg = format_fim_prompt("codegemma-2b", "def add(a, ", "):")
    assert p_cg == "<|fim_prefix|>def add(a, <|fim_suffix|>):<|fim_middle|>"
    assert "<|file_separator|>" in s_cg

    p_qw, _ = format_fim_prompt("qwen2.5-coder", "x = ", "\n")
    assert p_qw.startswith("<|fim_prefix|>") and p_qw.endswith("<|fim_middle|>")

    p_sc, _ = format_fim_prompt("starcoder2", "a", "b")
    assert p_sc == "<fim_prefix>a<fim_suffix>b<fim_middle>"

    p_ds, _ = format_fim_prompt("deepseek-coder", "a", "b")
    assert p_ds.startswith("<｜fim▁begin｜>") and p_ds.endswith("<｜fim▁end｜>")

    p_cl, _ = format_fim_prompt("codellama-7b", "a", "b")
    assert p_cl == "<PRE> a <SUF>b <MID>"

    assert clean_fim_completion("    return a + b<|file_separator|>extra", s_cg) == "    return a + b"

    client = TestClient(srv.app, base_url="http://localhost")
    with patch.object(srv, "resolve_model", new=AsyncMock(return_value="codegemma-2b-f16")), patch.object(
        srv, "generate_completion", new=AsyncMock(return_value={"response": "b):<|file_separator|>"})
    ) as mock_gen:
        resp = client.post("/fim", json={"prefix": "def add(a, ", "suffix": "\n    pass"})
        assert resp.status_code == 200
        assert resp.json()["completion"] == "b):"
        assert "<|fim_prefix|>" in mock_gen.call_args.kwargs["prompt"]


def test_network_guard_blocks_external_and_allows_loopback():
    try:
        enable_offline_mode()
        assert is_offline_mode() is True
        with pytest.raises(PermissionError, match="OFFLINE MODE"):
            socket.getaddrinfo("example.com", 80)
        with pytest.raises(PermissionError, match="OFFLINE MODE"):
            socket.create_connection(("93.184.216.34", 80), timeout=1)

        # Loopback and TestClient must remain operational
        info = socket.getaddrinfo("127.0.0.1", 8002)
        assert len(info) > 0
        client = TestClient(srv.app, base_url="http://localhost")
        assert client.get("/health").status_code == 200
    finally:
        disable_offline_mode()
        assert is_offline_mode() is False


def _write_synthetic_gguf(path: Path, arch: str, prefix: str, tok_model: str) -> None:
    def _str_kv(key: str, val: str) -> bytes:
        kb = key.encode("utf-8")
        vb = val.encode("utf-8")
        return struct.pack("<Q", len(kb)) + kb + struct.pack("<I", 8) + struct.pack("<Q", len(vb)) + vb

    header = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", 3)
    body = (
        _str_kv("general.architecture", arch)
        + _str_kv("tokenizer.ggml.model", tok_model)
        + _str_kv(f"{prefix}.context_length", "8192")
    )
    path.write_bytes(header + body)


def test_patch_gguf_architecture_repairs_corrupted_gemma_and_preserves_valid(tmp_path):
    corrupt_gguf = tmp_path / "gemma-4-test.gguf"
    _write_synthetic_gguf(corrupt_gguf, arch="llama", prefix="llama", tok_model="gemma")
    assert patch_gguf_architecture(str(corrupt_gguf)) is True
    raw = corrupt_gguf.read_bytes()
    assert b"gemma" in raw

    valid_gguf = tmp_path / "gemma-4-clean.gguf"
    _write_synthetic_gguf(valid_gguf, arch="gemma4", prefix="gemma4", tok_model="gemma4")
    before = valid_gguf.read_bytes()
    assert patch_gguf_architecture(str(valid_gguf)) is False
    assert valid_gguf.read_bytes() == before

    corrupt_qwen4 = tmp_path / "qwen4-corrupt.gguf"
    _write_synthetic_gguf(corrupt_qwen4, arch="llama\x00\x00\x00", prefix="llama\x00\x00\x00", tok_model="gpt2")
    assert patch_gguf_architecture(str(corrupt_qwen4)) is True
    q4_raw = corrupt_qwen4.read_bytes()
    assert b"qwen4exp" in q4_raw
    assert patch_gguf_architecture(str(corrupt_qwen4)) is False

    unknown_gguf = tmp_path / "future-arch.gguf"
    _write_synthetic_gguf(unknown_gguf, arch="future_arch_v9", prefix="future_arch_v9", tok_model="gpt2")
    unk_before = unknown_gguf.read_bytes()
    assert patch_gguf_architecture(str(unknown_gguf)) is False
    assert unknown_gguf.read_bytes() == unk_before


def test_kv_manager_and_dynamic_params():
    assert TurboQuantCache.normalize_llama_server_type("turbo4_tcq") == "q4_0"
    assert TurboQuantCache.compression_ratio("q4_0", "q4_0") < 0.5

    scorer = TriAttentionScorer()
    msgs = [
        {"role": "system", "content": "sys"},
        *[{"role": "user", "content": "x" * 2000} for _ in range(12)],
        {"role": "user", "content": "latest question"},
    ]
    scores = scorer.score_messages(msgs)
    assert scores[0] > scores[2]

    kvm = KVManager(max_context_tokens=2048, prune_ratio=0.5)
    pruned = kvm.enforce_kv_budget(msgs)
    assert len(pruned) < len(msgs)
    assert pruned[0]["role"] == "system"
    assert pruned[-1]["content"] == "latest question"

    reg = DynamicParamRegistry()
    base = {"temperature": 0.4, "min_p": 0.05, "top_p": 0.95, "repeat_penalty": 1.05}
    tuned_code, dom_code = reg.adjust_params("def foo(): pass", base)
    assert dom_code == "Coding / Technical"
    assert tuned_code["temperature"] <= 0.30
    assert base["temperature"] == 0.4  # non-destructive

    tuned_fim, dom_fim = reg.adjust_params("", base, mode="fim")
    assert dom_fim == "FIM / Autocomplete"
    assert tuned_fim["temperature"] == 0.0


def test_semantic_vault_indexing_tool_and_mcp(tmp_path):
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "auth_service.py").write_text(
        "def verify_pqc_handshake(token: str) -> bool:\n    return token.startswith('pqc_v1:')\n",
        encoding="utf-8",
    )
    (ws / "math_helpers.py").write_text(
        "def fibonacci_fast(n: int) -> int:\n    return n if n < 2 else fibonacci_fast(n - 1) + fibonacci_fast(n - 2)\n",
        encoding="utf-8",
    )

    vault = SemanticVault(db_path=str(tmp_path / "vault.db"))
    assert vault.store_insight("PQC handshake uses pqc_v1 prefix tokens.", concept_family="security") > 0
    assert len(vault.get_grounding_for_prompt("pqc_v1 handshake")) >= 1

    idx = TurboVecIndex(vault)
    stats = idx.index_workspace(str(ws))
    assert stats["files_indexed"] == 2
    hits = idx.search_workspace(str(ws), "verify_pqc_handshake")
    assert hits and hits[0]["path"] == "auth_service.py"

    res = dispatch_tool_call("semantic_search", {"query": "fibonacci_fast"}, workspace_dir=str(ws))
    assert res["is_error"] is False
    assert "math_helpers.py" in res["tool_context"]

    assert validate_tool_schema("mcp:vault:semantic_search", {}) is not None

    client = TestClient(srv.app, base_url="http://localhost")
    r_tool = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "semantic_search", "arguments": {"query": "verify_pqc_handshake", "workspace_dir": str(ws)}},
        },
    )
    assert r_tool.status_code == 200
    assert "auth_service.py" in r_tool.json()["result"]["content"][0]["text"]

    r_res = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "workspace://semantic_vault", "workspace_dir": str(ws)}},
    )
    assert r_res.status_code == 200
    payload = json.loads(r_res.json()["result"]["contents"][0]["text"])
    assert payload["stats"]["indexed_files"] == 2


def test_autonomy_levels_and_hardware_endpoints(tmp_path, monkeypatch):
    assert get_autonomy_spec(0)["allow_writes"] is False
    assert get_autonomy_spec(7)["max_loops"] == 1000
    trace = OrchestrationManager.recommend_worker("architect a new security audit pipeline", autonomy_level=5)
    assert trace.recommended_worker in {"W1", "W4"}

    monkeypatch.setattr(state, "autonomy_level", 0)
    monkeypatch.setattr(srv, "autonomy_level", 0, raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()
    w_res = dispatch_tool_call("write_file", {"path": "a.txt", "content": "hi"}, workspace_dir=str(ws))
    assert w_res["is_error"] is True
    c_res = dispatch_tool_call("run_command", {"command": "echo hi"}, workspace_dir=str(ws))
    assert c_res["is_error"] is True

    client = TestClient(srv.app, base_url="http://localhost")
    snap = SystemMonitor.get_snapshot()
    assert "cpu_cores" in snap and HardwareProfile.get_optimal_threads() >= 1

    r_auto = client.post("/api/hardware/auto_detect", json={"apply": False})
    assert r_auto.status_code == 200
    assert "gpu_layers" in r_auto.json()["report"]

    r_off = client.post("/api/security/offline", json={"enabled": True})
    assert r_off.status_code == 200
    assert r_off.json()["offline_mode"] is True
    assert client.post("/api/security/offline", json={"enabled": False}).json()["offline_mode"] is False


def test_thought_channel_isolation():
    tf = StreamingThoughtFilter(start_in_thought=True)
    events = []
    for chunk in ["internal ", "reasoning<channel|>", "Visible answer"]:
        events.extend(tf.feed(chunk))
    events.extend(tf.flush())

    thought_text = "".join(e["content"] for e in events if e["type"] == "thought")
    content_text = "".join(e["content"] for e in events if e["type"] == "content")
    assert "internal reasoning" in thought_text
    assert "internal" not in content_text
    assert content_text == "Visible answer"


def test_serenity_themes_valid_and_registered():
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    themes = pkg["contributes"]["themes"]
    assert len(themes) == 9
    for entry in themes:
        theme_file = REPO_ROOT / entry["path"]
        assert theme_file.is_file(), f"Missing theme file: {theme_file}"
        parsed = json.loads(theme_file.read_text(encoding="utf-8"))
        assert parsed["type"] == "dark"
        assert "editor.background" in parsed["colors"]
