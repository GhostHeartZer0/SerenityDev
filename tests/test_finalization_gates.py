"""Finalization verification gates for streaming, Gemma-4 retry, FIM VRAM offload, and queue pruning."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.getcwd())

from serenity_core import state
import serenity_core.inference.manager as im_manager
from serenity_core.orchestrator.engine import run_orchestration
from serenity_core.orchestrator.queue import WorkspaceQueue


@pytest.mark.asyncio
async def test_real_time_streaming():
    """Verify generate_completion_stream yields SSE chunks incrementally."""

    class _FakeStreamResp:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for text in ("chunk 1 ", "chunk 2"):
                yield f"data: {json.dumps({'choices': [{'text': text}]})}"
            yield "data: [DONE]"

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, json=None):
            return _FakeStreamResp()

    fake_proc = SimpleNamespace(poll=lambda: None)
    orig_proc = state.get_attr("llama_server_process", None)
    orig_active = state.get_attr("active_llama_server_model_name", None)
    try:
        state.set_attr("llama_server_process", fake_proc)
        state.set_attr("active_llama_server_model_name", "test-model")
        with patch("serenity_core.inference.manager.httpx.AsyncClient", _FakeClient):
            chunks = []
            async for chunk in im_manager.generate_completion_stream("test-model", "prompt", 0.2, 4096):
                chunks.append(chunk)
        assert chunks == ["chunk 1 ", "chunk 2"]
    finally:
        state.set_attr("llama_server_process", orig_proc)
        state.set_attr("active_llama_server_model_name", orig_active)


@pytest.mark.asyncio
async def test_gemma4_empty_response_retry(tmp_path: Path):
    """Verify Gemma-4 empty-response triggers one retry with relaxed sampling headroom."""
    calls = []

    async def fake_stream(model_name, prompt, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            yield ""
            return
        yield "Recovered response."

    req = SimpleNamespace(
        session_id="finalization_retry_session",
        model="gemma-4",
        mode=None,
        prompt="hello",
        workspace_dir=str(tmp_path),
        messages=[],
        context="",
        stateless=True,
        tools=None,
    )
    http_req = MagicMock()
    http_req.is_disconnected = AsyncMock(return_value=False)

    orig_stream = state.get_attr("generate_completion_stream", None)
    try:
        state.set_attr("generate_completion_stream", fake_stream)
        with (
            patch("serenity_core.orchestrator.engine.resolve_model", AsyncMock(return_value="gemma-4")),
            patch("serenity_core.orchestrator.engine.resolve_gguf_path", return_value=str(tmp_path / "model.gguf")),
        ):
            events = [ev async for ev in run_orchestration(req, http_req)]
    finally:
        state.set_attr("generate_completion_stream", orig_stream)

    assert len(calls) == 2
    assert calls[1]["temperature"] >= 0.4
    assert calls[1]["min_p"] <= 0.02
    contents = "".join(ev.get("content", "") for ev in events if ev.get("type") == "content")
    assert "Recovered response." in contents


def test_fim_vram_saturation_offload():
    """Verify arbitrate_fim_vram transitions gpu -> cpu_fallback -> paused_vram."""
    model_bytes = 500 * 1024 * 1024
    with (
        patch("serenity_core.inference.manager.get_model_info", return_value=(None, model_bytes, None)),
        patch("serenity_core.inference.manager.calculate_dynamic_gpu_layers", return_value=(24, True)),
    ):
        with patch("serenity_core.inference.manager.get_vram_info", return_value={"free": 2000.0}):
            decision = im_manager.arbitrate_fim_vram("test_model", 4096)
            assert decision["mode"] == "gpu"

        with (
            patch("serenity_core.inference.manager.get_vram_info", return_value={"free": 100.0}),
            patch("serenity_core.inference.manager.HardwareProfile.get_total_ram_gb", return_value=16.0),
        ):
            decision = im_manager.arbitrate_fim_vram("test_model", 4096)
            assert decision["mode"] == "cpu_fallback"

        with (
            patch("serenity_core.inference.manager.get_vram_info", return_value={"free": 100.0}),
            patch("serenity_core.inference.manager.HardwareProfile.get_total_ram_gb", return_value=8.0),
        ):
            decision = im_manager.arbitrate_fim_vram("test_model", 4096)
            assert decision["mode"] == "paused_vram"


def test_workspace_queue_pruning():
    """Verify WorkspaceQueue.prune_stale evicts expired entries while keeping fresh ones."""
    queue = WorkspaceQueue()
    bucket = WorkspaceQueue.resolve_bucket(os.getcwd())
    with patch("serenity_core.orchestrator.queue.time.time", return_value=1000.0):
        queue.queues[bucket] = [
            {"id": "old-task", "text": "old", "kind": "user", "timestamp": 500.0},
            {"id": "new-task", "text": "new", "kind": "user", "timestamp": 900.0},
        ]
        removed = queue.prune_stale(bucket, max_age_sec=300.0)
        assert removed == 1
        assert [e["id"] for e in queue.queues[bucket]] == ["new-task"]
