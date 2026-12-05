import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import serenitydevserver
from serenitydevserver import (
    QueryRequest,
    ToolRepeatTracker,
    canonical_tool_fingerprint,
    global_circuit_breaker,
    run_orchestration,
    trim_context_tool_pairs,
    truncate_tool_output,
)


class _DummyRequest:
    async def is_disconnected(self) -> bool:
        return False


class TestLoopBreaker(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="serenity_loop_test_")
        with open(os.path.join(self.tmp_dir, "hello.txt"), "w", encoding="utf-8") as f:
            f.write("hello")
        self.orig_memory_path = serenitydevserver.MEMORY_STORE_PATH
        serenitydevserver.MEMORY_STORE_PATH = os.path.join(self.tmp_dir, "ltm.json")
        serenitydevserver.sessions_history.clear()
        global_circuit_breaker.record_success()

    def tearDown(self):
        serenitydevserver.MEMORY_STORE_PATH = self.orig_memory_path
        serenitydevserver.sessions_history.clear()
        global_circuit_breaker.record_success()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_repeat_tracker_modes(self):
        fp = canonical_tool_fingerprint("list_directory", {"path": "./"})
        self.assertEqual(fp[0], "mcp:filesystem:list_directory")
        self.assertIn('"path": "."', fp[1])

        # hyper: blocks on 2nd call even if 1st errored
        hyper = ToolRepeatTracker("hyper")
        self.assertFalse(hyper.check_before_call(fp))
        hyper.record_result(fp, is_error=True)
        self.assertTrue(hyper.check_before_call(fp))

        # lazy: allows 1 retry on error, blocks on 2nd after success
        lazy = ToolRepeatTracker("lazy")
        self.assertFalse(lazy.check_before_call(fp))
        lazy.record_result(fp, is_error=True)
        self.assertFalse(lazy.check_before_call(fp))
        lazy.record_result(fp, is_error=False)
        self.assertTrue(lazy.check_before_call(fp))

        # off: never blocks
        off = ToolRepeatTracker("off")
        off.record_result(fp, is_error=False)
        self.assertFalse(off.check_before_call(fp))

    def test_run_orchestration_intercepts_duplicate_list_directory(self):
        turn_outputs = [
            'thinking<channel|>\n```python\nlist_directory(".")\n```',
            'thinking again<channel|>\n```python\nlist_directory(".")\n```',
            'got directive<channel|>\nDirectory contains hello.txt.',
        ]
        call_idx = {"i": 0}
        dispatched = []
        orig_dispatch = serenitydevserver.dispatch_tool_call

        def spy_dispatch(target, payload_data, mode="agent", step_num=1, workspace_dir=None):
            dispatched.append(target)
            return orig_dispatch(target, payload_data, mode=mode, step_num=step_num, workspace_dir=workspace_dir)

        async def fake_stream(model_name, prompt, temperature=0.2, num_ctx=16384, **kwargs):
            idx = call_idx["i"]
            call_idx["i"] += 1
            out = turn_outputs[idx] if idx < len(turn_outputs) else "Done.<channel|>Done."
            if idx == 1:
                # Verify first tool response is present in prompt
                self.assertIn("hello.txt", prompt)
            if idx == 2:
                # Verify corrective directive was injected
                self.assertIn("[System Loop Guard]", prompt)
            yield out

        async def _run():
            req = QueryRequest(prompt="What files?", workspace_dir=self.tmp_dir, stateless=True)
            events = []
            with patch.object(serenitydevserver, "generate_completion_stream", side_effect=fake_stream), \
                 patch.object(serenitydevserver, "dispatch_tool_call", side_effect=spy_dispatch):
                async for ev in run_orchestration(req, _DummyRequest()):
                    events.append(ev)
            return events

        events = asyncio.run(_run())
        self.assertEqual(len(dispatched), 1)
        content = "".join(e.get("content", "") for e in events if e.get("type") == "content")
        self.assertIn("hello.txt", content)

    def test_circuit_breaker_trips_after_three_consecutive_errors(self):
        async def fake_stream(model_name, prompt, temperature=0.2, num_ctx=16384, **kwargs):
            if "[System Circuit Breaker]" in prompt:
                yield "stopping<channel|>Stopped due to repeated tool errors."
            else:
                yield 'try<channel|>\n```python\nread_file(path="missing_file_' + str(len(prompt)) + '.txt")\n```'

        async def _run():
            req = QueryRequest(prompt="Read missing", workspace_dir=self.tmp_dir, stateless=True)
            events = []
            with patch.object(serenitydevserver, "generate_completion_stream", side_effect=fake_stream):
                async for ev in run_orchestration(req, _DummyRequest()):
                    events.append(ev)
            return events

        events = asyncio.run(_run())
        done_events = [e for e in events if e.get("type") == "done"]
        self.assertEqual(len(done_events), 1)
        self.assertEqual(done_events[0]["routing"]["step_count"], 3)
        content = "".join(e.get("content", "") for e in events if e.get("type") == "content")
        self.assertIn("Stopped due to repeated tool errors", content)

    def test_trim_context_tool_pairs_and_truncation(self):
        big = "A" * 9000
        truncated = truncate_tool_output(big, max_chars=7000)
        self.assertIn("Truncated 2000 chars", truncated)

        msgs = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "Initial request"},
            {"role": "assistant", "content": "call 1"},
            {"role": "user", "content": "[System Tool Response]\n" + ("X" * 2000)},
            {"role": "assistant", "content": "call 2"},
            {"role": "user", "content": "[System Tool Response]\n" + ("Y" * 2000)},
        ]
        trimmed = trim_context_tool_pairs(msgs, max_items=10, max_tokens=700)
        self.assertEqual(trimmed[0]["role"], "system")
        self.assertEqual(trimmed[1]["content"], "Initial request")
        self.assertFalse("[System Tool Response]" in trimmed[2]["content"])


if __name__ == "__main__":
    unittest.main()
