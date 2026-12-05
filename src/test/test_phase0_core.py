"""Phase 0 regression tests: modular facade, out-of-process llama-server, security, and WorkspaceQueue."""

import asyncio
import hashlib
import logging
import os
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import serenitydevserver
from serenity_core import state
from serenity_core.api.routes import app
from serenity_core.inference.manager import _build_llama_server_cmd, start_llama_server
from serenity_core.orchestrator.queue import WorkspaceQueue, WorkspaceQueueBusy
from serenity_core.security.middleware import TokenRedactingAccessFilter
from serenity_core.security.vault import LOCAL_API_KEY


class TestPhase0Core(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_modular_facade_parity(self):
        self.assertIs(serenitydevserver.app, app)
        self.assertIs(serenitydevserver.start_llama_server, start_llama_server)

    def test_llama_server_cmd_fa_and_kv_gating(self):
        orig_k = state.cache_type_k
        orig_v = state.cache_type_v
        try:
            state.set_attr("cache_type_k", "turbo4_tcq")
            state.set_attr("cache_type_v", "q4_0")

            cmd_off = _build_llama_server_cmd("llama-server.exe", "gemma-4-26B", "model.gguf", 16384, 16, False)
            self.assertEqual(cmd_off[cmd_off.index("-fa") + 1], "off")
            self.assertIn("-nkvo", cmd_off)
            self.assertNotIn("--cache-type-k", cmd_off)
            self.assertNotIn("--cache-type-v", cmd_off)

            cmd_on = _build_llama_server_cmd("llama-server.exe", "gemma-4-26B", "model.gguf", 16384, 42, True)
            self.assertEqual(cmd_on[cmd_on.index("-fa") + 1], "on")
            self.assertNotIn("-nkvo", cmd_on)
            self.assertEqual(cmd_on[cmd_on.index("--cache-type-k") + 1], "q4_0")
            self.assertEqual(cmd_on[cmd_on.index("--cache-type-v") + 1], "q4_0")
        finally:
            state.set_attr("cache_type_k", orig_k)
            state.set_attr("cache_type_v", orig_v)

    def test_start_llama_server_fault_classifier_fallback(self):
        spawned_cmds = []

        async def fake_spawn(cmd):
            spawned_cmds.append(cmd)
            if len(spawned_cmds) == 1:
                return False, "GGML_ASSERT(n_inputs < GGML_SCHED_MAX_SPLIT_INPUTS) failed"
            return True, ""

        with tempfile.NamedTemporaryFile(suffix=".gguf") as tmp_gguf:
            with (
                patch("serenity_core.inference.manager.resolve_gguf_path", return_value=tmp_gguf.name),
                patch("serenity_core.inference.manager._load_compat_profile", return_value=None),
                patch("serenity_core.inference.manager._save_compat_profile"),
                patch("serenity_core.inference.manager.calculate_dynamic_gpu_layers", return_value=(24, True)),
                patch("serenity_core.inference.manager.resolve_llama_server_bin", return_value="llama-server.exe"),
                patch("serenity_core.inference.manager._spawn_and_wait_llama_server", side_effect=fake_spawn),
                patch("serenity_core.inference.manager.unload_llama_server"),
            ):
                asyncio.run(start_llama_server("gemma-4-test", 16384, force_reload=True))

        self.assertEqual(len(spawned_cmds), 2)
        self.assertEqual(spawned_cmds[0][spawned_cmds[0].index("-fa") + 1], "on")
        self.assertEqual(spawned_cmds[1][spawned_cmds[1].index("-fa") + 1], "off")
        self.assertEqual(spawned_cmds[1][spawned_cmds[1].index("-ngl") + 1], "12")
        self.assertIn("-nkvo", spawned_cmds[1])
        state.set_attr("active_llama_server_model_name", None)
        state.set_attr("llama_server_process", None)

    def test_cors_allows_local_and_vscode_webview_rejects_external(self):
        for origin in ("vscode-webview://12345", "http://localhost:3000", "http://127.0.0.1:8002"):
            res = self.client.options(
                "/health",
                headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
            )
            self.assertEqual(res.headers.get("access-control-allow-origin"), origin)

        res_evil = self.client.options(
            "/health",
            headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"},
        )
        self.assertIsNone(res_evil.headers.get("access-control-allow-origin"))

    def test_pqc_middleware_enforces_auth_on_non_localhost(self):
        remote_client = TestClient(app, client=("192.168.1.99", 50000))

        # Public health check still allowed
        self.assertEqual(remote_client.get("/health").status_code, 200)

        # Unauthenticated non-localhost blocked
        self.assertEqual(remote_client.get("/api/config").status_code, 401)
        self.assertEqual(remote_client.post("/ask", json={"prompt": "hi"}).status_code, 401)

        # Valid Bearer token accepted
        os.environ["SERENITY_MCP_TOKEN"] = "phase0_test_bearer_token"
        try:
            res_bearer = remote_client.get(
                "/api/config", headers={"Authorization": "Bearer phase0_test_bearer_token"}
            )
            self.assertEqual(res_bearer.status_code, 200)
        finally:
            os.environ.pop("SERENITY_MCP_TOKEN", None)

        # Valid PQC HMAC signature accepted
        ts = str(int(time.time()))
        mac_bytes = uuid.getnode().to_bytes(8, byteorder="big")
        sig = hashlib.sha3_512(
            mac_bytes + ts.encode("utf-8") + LOCAL_API_KEY.encode("utf-8")
        ).hexdigest()
        res_pqc = remote_client.get(
            "/api/config", headers={"X-PQC-Timestamp": ts, "X-PQC-Signature": sig}
        )
        self.assertEqual(res_pqc.status_code, 200)

    def test_token_redaction_in_access_and_app_logs(self):
        flt = TokenRedactingAccessFilter()
        rec = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:1234", "POST", "/mcp?token=super_secret_token_999", "1.1", 200),
            exc_info=None,
        )
        self.assertTrue(flt.filter(rec))
        formatted = rec.getMessage()
        self.assertNotIn("super_secret_token_999", formatted)
        self.assertIn("token=[REDACTED]", formatted)

        state.orchestrator_logs.clear()
        state.log_message("GET /mcp?token=another_secret_abc123")
        self.assertNotIn("another_secret_abc123", state.orchestrator_logs[-1])
        self.assertIn("token=[REDACTED]", state.orchestrator_logs[-1])

    def test_workspace_queue_and_fim_non_eviction(self):
        wq = WorkspaceQueue()
        wq.enqueue("ws:a", "f1", "old", kind="fim")
        wq.enqueue("ws:a", "f2", "new", kind="fim")
        self.assertEqual(len(wq.queues["ws:a"]), 1)
        self.assertEqual(wq.queues["ws:a"][0]["id"], "f2")

        async def _check_busy():
            async with wq.acquire("ws:a", "u1", "chat"):
                with self.assertRaises(WorkspaceQueueBusy):
                    async with wq.acquire("ws:a", "f3", "fim", kind="fim"):
                        pass

        asyncio.run(_check_busy())

        # /fim should skip swapping if another model is actively loaded in single-slot llama-server
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        orig_proc = state.llama_server_process
        orig_active = state.active_llama_server_model_name
        try:
            state.set_attr("llama_server_process", fake_proc)
            state.set_attr("active_llama_server_model_name", "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL")
            state.set_attr("dual_slot_enabled", False)
            res = self.client.post("/fim", json={"prefix": "def foo():\n    ", "suffix": ""})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["completion"], "")
            state.set_attr("dual_slot_enabled", True)
        finally:
            state.set_attr("llama_server_process", orig_proc)
            state.set_attr("active_llama_server_model_name", orig_active)


if __name__ == "__main__":
    unittest.main()
