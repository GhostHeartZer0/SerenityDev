import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import serenitydevserver
from serenitydevserver import app


class TestOpenAIAndMCP(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, base_url="http://localhost")
        self.tmp_ws = tempfile.mkdtemp(prefix="serenity_mcp_root_")
        with open(os.path.join(self.tmp_ws, "root_marker.txt"), "w", encoding="utf-8") as f:
            f.write("ok")
        self.orig_roots = list(serenitydevserver.active_mcp_roots)
        self.orig_memory_path = serenitydevserver.MEMORY_STORE_PATH
        self.orig_autonomy = serenitydevserver.autonomy_level
        serenitydevserver.MEMORY_STORE_PATH = os.path.join(self.tmp_ws, "ltm.json")
        serenitydevserver.set_attr("autonomy_level", 3)
        serenitydevserver.sessions_history.clear()

    def tearDown(self):
        serenitydevserver.active_mcp_roots = self.orig_roots
        serenitydevserver.MEMORY_STORE_PATH = self.orig_memory_path
        serenitydevserver.set_attr("autonomy_level", self.orig_autonomy)
        serenitydevserver.sessions_history.clear()
        shutil.rmtree(self.tmp_ws, ignore_errors=True)

    def test_openai_non_streaming_no_double_turn_wrapping(self):
        seen_prompts = []

        async def fake_stream(model_name, prompt, temperature=0.2, num_ctx=16384, **kwargs):
            seen_prompts.append(prompt)
            yield "ok<channel|>Hello from Serenity."

        with patch.object(serenitydevserver, "generate_completion_stream", side_effect=fake_stream):
            res = self.client.post("/v1/chat/completions", json={
                "model": "gemma-4-E4B-it-Coder.Q4_K_M",
                "stream": False,
                "messages": [{"role": "user", "content": "Say hello"}]
            })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["choices"][0]["message"]["content"], "Hello from Serenity.")
        self.assertEqual(len(seen_prompts), 1)
        # Ensure user message was NOT double-wrapped with <|turn>user inside <|turn>user
        self.assertEqual(seen_prompts[0].count("<|turn>user"), 1)

    def test_openai_external_tools_sync_and_stream(self):
        async def fake_stream(model_name, prompt, temperature=0.2, num_ctx=16384, **kwargs):
            yield 'need tool<channel|>\n```json\n{"name": "get_weather", "arguments": {"city": "Austin"}}\n```'

        tools_payload = [{
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get weather",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
            }
        }]

        with patch.object(serenitydevserver, "generate_completion_stream", side_effect=fake_stream):
            res = self.client.post("/v1/chat/completions", json={
                "model": "gemma-4-E4B-it-Coder.Q4_K_M",
                "stream": False,
                "messages": [{"role": "user", "content": "Weather in Austin?"}],
                "tools": tools_payload
            })
        self.assertEqual(res.status_code, 200)
        choice = res.json()["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual(choice["message"]["tool_calls"][0]["function"]["name"], "get_weather")
        self.assertEqual(json.loads(choice["message"]["tool_calls"][0]["function"]["arguments"])["city"], "Austin")

    def test_ask_stream_stateless_with_tools_does_not_mutate_history(self):
        async def fake_stream(model_name, prompt, temperature=0.2, num_ctx=16384, **kwargs):
            yield 'call ext<channel|>\n```json\n{"name": "vscode_search", "arguments": {"q": "app"}}\n```'

        with patch.object(serenitydevserver, "generate_completion_stream", side_effect=fake_stream):
            res = self.client.post("/ask_stream", json={
                "prompt": "",
                "stateless": True,
                "session_id": "should_not_persist",
                "messages": [{"role": "user", "content": "Search app"}],
                "tools": [{"type": "function", "function": {"name": "vscode_search", "parameters": {}}}]
            })
        self.assertEqual(res.status_code, 200)
        self.assertIn('"type": "tool_call"', res.text)
        self.assertIn('"name": "vscode_search"', res.text)
        self.assertNotIn("should_not_persist", serenitydevserver.sessions_history)

    def test_mcp_roots_resolution_and_run_command_quoting(self):
        root_uri = Path(self.tmp_ws).as_uri()
        init_res = self.client.post("/mcp", json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "roots": [{"uri": root_uri, "name": "tmp_ws"}]
            }
        })
        self.assertEqual(init_res.status_code, 200)

        list_res = self.client.post("/mcp", json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "list_directory", "arguments": {"path": "."}}
        })
        self.assertEqual(list_res.status_code, 200)
        self.assertFalse(list_res.json()["result"]["isError"])
        self.assertIn("root_marker.txt", list_res.json()["result"]["content"][0]["text"])

        cmd_res = self.client.post("/mcp", json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "run_command", "arguments": {"command": 'echo "quote_$test_ok"'}}
        })
        self.assertEqual(cmd_res.status_code, 200)
        self.assertFalse(cmd_res.json()["result"]["isError"])
        self.assertIn("quote_", cmd_res.json()["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
