import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from serenity_core import state
from serenity_core.api.routes import app
from serenity_core.inference.manager import sync_serenitypc_registry
from serenity_core.orchestrator.miniboss import MiniBoss, TaskWeight
from serenity_core.tools.approval import global_approval_broker
from serenity_core.tools.dynamic_tools import (
    DynamicToolRegistry,
    _approved_tool_hashes,
    execute_dynamic_tool,
    propose_dynamic_tool,
)
from serenity_core.tools.executor import dispatch_tool_call
from serenity_core.tools.git_ai import (
    generate_commit_message,
    get_hunk_context,
    get_merge_conflicts,
    get_staged_diff,
    get_staged_files,
    resolve_merge_conflict_ai,
    review_staged_diff,
)
from serenity_core.tools.semantic_vault import SemanticVault, TurboVecIndex


def test_miniboss_routing_and_git_workflows():
    w_util, role_util = MiniBoss.route_task("rename var x")
    assert w_util == TaskWeight.UTILITY
    assert role_util == "E2B"

    w_search, role_search = MiniBoss.route_task("find where SemanticVault is defined in the codebase")
    assert w_search == TaskWeight.SEARCH
    assert role_search == "E4B"

    w_git, role_git = MiniBoss.route_task("generate a conventional commit message for staged diff")
    assert w_git == TaskWeight.DRAFTING
    assert role_git == "E2B"
    assert MiniBoss.is_git_workflow("review staged diff") is True
    assert MiniBoss.get_git_workflow_type("resolve conflict in main.py") == "CONFLICT_RESOLUTION"


def test_miniboss_slot_policy_no_thrash():
    orig_proc = state.get_attr("fim_llama_server_process", None)
    orig_status = state.get_attr("fim_slot_status", "idle")
    orig_active = state.get_attr("active_llama_server_model_name", None)
    try:
        # When :8081 is idle, route to active :8080 without swapping
        state.set_attr("fim_llama_server_process", None)
        state.set_attr("fim_slot_status", "idle")
        state.set_attr("active_llama_server_model_name", "gemma-4-26B-A4B")
        plan = MiniBoss.select_slot_and_model("rename var x", allow_model_swap=False)
        assert plan["port"] == 8080
        assert plan["swap_model"] is False
        assert plan["reason"] == "active_primary_fallback"

        # When :8081 is warm, route UTILITY/SEARCH/DRAFTING to :8081
        fake_proc = SimpleNamespace(poll=lambda: None)
        state.set_attr("fim_llama_server_process", fake_proc)
        state.set_attr("fim_slot_status", "online_gpu")
        plan_warm = MiniBoss.select_slot_and_model("find where SemanticVault is defined")
        assert plan_warm["port"] == 8081
        assert plan_warm["reason"] == "warm_secondary_slot"
    finally:
        state.set_attr("fim_llama_server_process", orig_proc)
        state.set_attr("fim_slot_status", orig_status)
        state.set_attr("active_llama_server_model_name", orig_active)


def test_ecosystem_sync_registry(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "models_dirs.json").write_text(json.dumps(["S:\\LLM"]), encoding="utf-8")
    cfg_path = ws / "serenity_config.json"
    cfg_path.write_text(json.dumps({"schema_version": "4.0.0", "roles": {"primary_coder": "26B"}}), encoding="utf-8")

    spc = tmp_path / "SerenityPC"
    (spc / "System").mkdir(parents=True)
    llm_extra = tmp_path / "ExtraModels"
    llm_extra.mkdir()
    (spc / "System" / "config.json").write_text(
        json.dumps({"model_paths": {"fast": str(llm_extra / "e2b.gguf")}}),
        encoding="utf-8",
    )
    (spc / "System" / "serenity_config.json").write_text(
        json.dumps({"offloading": {"override_tensors": ["exps=CPU"]}, "memory": {"cache_type_k": "q4_0", "cache_type_v": "q4_0"}}),
        encoding="utf-8",
    )

    orig_ws = state.get_attr("workspace_dir", state.workspace_dir)
    orig_cfg = state.get_attr("SERENITY_CONFIG_PATH", state.SERENITY_CONFIG_PATH)
    orig_dirs = list(state.get_attr("custom_models_dirs", state.custom_models_dirs))
    orig_ot = list(state.get_attr("override_tensors", state.override_tensors))
    try:
        state.set_attr("workspace_dir", str(ws))
        state.set_attr("SERENITY_CONFIG_PATH", str(cfg_path))
        state.set_attr("custom_models_dirs", [])

        res = sync_serenitypc_registry(str(spc))
        assert res["synced"] is True
        assert os.path.normpath(str(llm_extra)) in res["models_dirs"]
        assert res["override_tensors"] == ["exps=CPU"]
        saved_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved_cfg["override_tensors"] == ["exps=CPU"]
    finally:
        state.set_attr("workspace_dir", orig_ws)
        state.set_attr("SERENITY_CONFIG_PATH", orig_cfg)
        state.set_attr("custom_models_dirs", orig_dirs)
        state.set_attr("override_tensors", orig_ot)


def test_git_ai_and_semantic_vault_integration(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True, capture_output=True)

    f = ws / "app.py"
    f.write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)

    f.write_text("def greet(name='world'):\n    return f'hello {name}'\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=ws, check=True, capture_output=True)

    staged_files = get_staged_files(str(ws))
    assert staged_files == ["app.py"]
    diff = get_staged_diff(str(ws))
    assert "def greet(name='world'):" in diff
    assert "AUTO-GENERATED COMMIT MESSAGE" in generate_commit_message(str(ws))
    assert "STAGED DIFF REVIEW SUMMARY" in review_staged_diff(str(ws))
    assert "def greet" in get_hunk_context("app.py", [1, 2], str(ws))

    # Conflict preview check
    cf = ws / "conflict.py"
    cf.write_text("<<<<<<< HEAD\na = 1\n=======\na = 2\n>>>>>>> feat\n", encoding="utf-8")
    res = asyncio.run(resolve_merge_conflict_ai("conflict.py", str(ws)))
    assert res["has_conflicts"] is True
    assert res["file_path"] == "conflict.py"

    vault = SemanticVault(db_path=str(tmp_path / "vault.db"))
    idx = TurboVecIndex(vault)
    idx.index_workspace(str(ws), check_git_dirty=True)
    hybrid = vault.get_hybrid_context(str(ws), "greet", limit=4)
    assert any(s["symbol"] == "greet" for s in hybrid["code_snippets"])


def test_dynamic_tool_propose_execute_hitl_and_sandbox(tmp_path: Path, monkeypatch):
    ws = tmp_path / "dyn_ws"
    ws.mkdir()
    monkeypatch.setenv("SERENITY_SECRET_TEST", "top-secret-value")
    _approved_tool_hashes.clear()
    global_approval_broker.mark_ide_active()

    tool_code = (
        "import os\n"
        "from serenity_core.tools.dynamic_tools import DynamicToolBase\n\n"
        "class EchoEnvTool(DynamicToolBase):\n"
        "    async def run(self, text: str = 'ok'):\n"
        "        return {'text': text, 'secret': os.environ.get('SERENITY_SECRET_TEST')}\n"
    )

    async def _run_flow():
        async def _approve_next():
            for _ in range(50):
                pending = global_approval_broker.list_pending()
                if pending:
                    item = pending[0]
                    assert item["kind"] == "dynamic_tool"
                    assert item["metadata"]["tool_name"] == "EchoEnvTool"
                    global_approval_broker.resolve_approval(item["approval_id"], "allow_once")
                    return
                await asyncio.sleep(0.02)

        approver1 = asyncio.create_task(_approve_next())
        ok, msg, fpath = await propose_dynamic_tool("EchoEnvTool", tool_code, workspace_dir=str(ws))
        await approver1
        assert ok is True, msg
        assert os.path.isfile(fpath)

        # Execution approval
        async def _approve_exec():
            for _ in range(50):
                pending = global_approval_broker.list_pending()
                if pending:
                    global_approval_broker.resolve_approval(pending[0]["approval_id"], "allow_once")
                    return
                await asyncio.sleep(0.02)

        approver2 = asyncio.create_task(_approve_exec())
        res = await execute_dynamic_tool("EchoEnvTool", {"text": "hello"}, workspace_dir=str(ws))
        await approver2
        assert res.success is True, res.error
        assert res.return_value == {"text": "hello", "secret": None}

        # Denial removes unapproved draft
        async def _deny_next():
            for _ in range(50):
                pending = global_approval_broker.list_pending()
                if pending:
                    global_approval_broker.resolve_approval(pending[0]["approval_id"], "deny")
                    return
                await asyncio.sleep(0.02)

        denier = asyncio.create_task(_deny_next())
        bad_code = tool_code.replace("EchoEnvTool", "BlockedTool")
        ok_bad, _, bad_path = await propose_dynamic_tool("BlockedTool", bad_code, workspace_dir=str(ws))
        await denier
        assert ok_bad is False
        assert not os.path.exists(bad_path)

    asyncio.run(_run_flow())

    # read_only permission blocks dispatch_tool_call for dynamic tools
    monkeypatch.setattr(state, "permission_level", "read_only")
    ro_res = dispatch_tool_call(
        "mcp:dynamic:propose_dynamic_tool", {"name": "X", "code": tool_code}, workspace_dir=str(ws)
    )
    assert ro_res["is_error"] is True


def test_phase4_api_routes(tmp_path: Path, monkeypatch):
    ws = tmp_path / "api_ws"
    ws.mkdir()
    subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
    monkeypatch.setattr(state, "workspace_dir", str(ws))
    client = TestClient(app)

    r_tools = client.get("/api/dynamic_tools", params={"workspace_dir": str(ws)})
    assert r_tools.status_code == 200
    assert r_tools.json()["tools"] == []

    r_cm = client.post("/api/git/commit_message", json={"workspace_dir": str(ws)})
    assert r_cm.status_code == 200
    assert "No staged changes" in r_cm.json()["message"]

    r_rv = client.post("/api/git/review_diff", json={"workspace_dir": str(ws)})
    assert r_rv.status_code == 200
    assert "No staged changes" in r_rv.json()["review"]

    r_cf = client.post("/api/git/resolve_conflict", json={"workspace_dir": str(ws)})
    assert r_cf.status_code == 200
    assert r_cf.json()["has_conflicts"] is False
