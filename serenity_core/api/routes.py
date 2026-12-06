"""FastAPI application, API routes, WorkspaceQueue wiring, and server entrypoint."""

import asyncio
from contextlib import asynccontextmanager
import datetime
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
import httpx
from pydantic import BaseModel
import uvicorn

from serenity_core import state
from serenity_core.api.dashboard import router as dashboard_router
from serenity_core.hardware import (
    HardwareProfile,
    SystemMonitor,
    enable_fault_debugging,
    run_auto_detect,
)
from serenity_core.inference.formatting import (
    clean_fim_completion,
    clean_thought_and_whitespace,
    format_chat_prompt,
    format_fim_prompt,
    get_stop_tokens,
)
from serenity_core.inference.manager import (
    _llama_watchdog_loop,
    add_custom_model_dir,
    check_and_register_models,
    clear_compat_profiles,
    generate_completion,
    generate_completion_stream,
    generate_fim_completion,
    get_candidate_model_dirs,
    get_installed_models,
    get_model_info,
    inspect_gguf_metadata,
    query_nvidia_smi_sync,
    resolve_gguf_path,
    resolve_model,
    start_llama_server,
    unload_all_models,
    unload_fim_server,
    unload_llama_server,
)
from serenity_core.mcp.server import SSE_HEADERS, router as mcp_router
from serenity_core.orchestrator.autonomy import PERMISSION_LEVEL_SPECS, WORKFLOW_STAGES
from serenity_core.orchestrator.engine import (
    FimRequest,
    QueryRequest,
    StreamingThoughtFilter,
    fit_fim_context,
    list_available_skills,
    run_orchestration,
)
from serenity_core.orchestrator.queue import (
    WorkspaceQueueBusy,
    global_circuit_breaker,
    global_workspace_queue,
    trim_context_tool_pairs,
)
from serenity_core.tools.approval import global_approval_broker
from serenity_core.tools.checkpoints import CheckpointManager
from serenity_core.tools.diagnostics import global_diagnostics_store
from serenity_core.security.middleware import (
    ALLOWED_ORIGIN_REGEX,
    PQCEnforcementMiddleware,
    TokenRedactingAccessFilter,
)
from serenity_core.security.network_guard import is_offline_mode, set_offline_mode
from serenity_core.security.vault import LOCAL_API_KEY, SessionRotationManager, SessionRotationMiddleware

log_message = state.log_message
LongTermMemoryManager = state.LongTermMemoryManager

CONTENT_EVENT_TYPES = ("content", "response_delta")
THOUGHT_EVENT_TYPES = ("thought", "thought_delta")


async def autonomous_downtime_session_rotation_loop() -> None:
    while True:
        try:
            await asyncio.sleep(60)
            SessionRotationManager.check_downtime_and_rotate()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logging.error(f"[Downtime Rotation] Loop error: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    enable_fault_debugging()
    HardwareProfile.initialize_gpu_acceleration()
    state.load_server_config()
    installed = get_installed_models()
    state.set_attr("active_models_list", installed)
    state.set_attr("model_registry_initialized", True)
    log_message(f"[Startup] Model registry initialized: {len(installed)} local GGUF model(s)")
    if installed:
        log_message(f"[Startup] Registered models: {', '.join(installed)}")
    else:
        log_message("[Startup] No local GGUF models found. Check SERENITY_MODELS_PATH or models_dirs.json.")
    watchdog_task = asyncio.create_task(_llama_watchdog_loop())
    try:
        yield
    finally:
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass
        unload_all_models()


app = FastAPI(title="Serenity Orchestrator Core", lifespan=lifespan)
app.add_middleware(SessionRotationMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=ALLOWED_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "X-API-Key",
        "Bearer",
        "X-PQC-Sig-V2",
        "X-PQC-Key-ID",
        "X-PQC-Timestamp",
        "X-PQC-Nonce",
    ],
)
app.add_middleware(PQCEnforcementMiddleware, secret_key=LOCAL_API_KEY)
app.include_router(mcp_router)
app.include_router(dashboard_router)


@app.get("/api/models")
async def get_active_models(refresh: bool = False):
    """Returns the dynamically discovered local models with accurate context size and capabilities."""
    if refresh or not state.model_registry_initialized or not state.active_models_list:
        loop = asyncio.get_event_loop()
        installed = await loop.run_in_executor(None, get_installed_models)
        state.set_attr("active_models_list", installed)
        state.set_attr("model_registry_initialized", True)
    else:
        installed = state.active_models_list

    ctx_win = state.get_attr("CONTEXT_WINDOW", state.CONTEXT_WINDOW)
    sup_high = state.get_attr("SUPERVISOR_HIGH_MODEL", state.SUPERVISOR_HIGH_MODEL)
    sup_low = state.get_attr("SUPERVISOR_LOW_MODEL", state.SUPERVISOR_LOW_MODEL)
    orch_turbo = state.get_attr("ORCHESTRATOR_TURBO_MODEL", state.ORCHESTRATOR_TURBO_MODEL)
    cur_model = state.get_attr("CURRENT_MODEL", state.CURRENT_MODEL)
    sup_model = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
    w3_model = state.get_attr("W3_MODEL", state.W3_MODEL)

    def _build_model_entry(m_id: str, display_name: str, family: str, model_target: Optional[str] = None) -> dict:
        target = model_target or m_id
        _, _, native_ctx = get_model_info(target)
        gguf_meta = inspect_gguf_metadata(target)
        ctx = native_ctx if native_ctx is not None else ctx_win
        m_lower = target.lower()
        has_vision = any(tag in m_lower for tag in ("vision", "diffusion", "glimmer", "vl", "gemini"))
        has_tools = not any(tag in m_lower for tag in ("fim", "codegemma-2b"))
        return {
            "id": m_id,
            "name": display_name,
            "family": family,
            "version": "1.0.0",
            "maxInputTokens": ctx,
            "maxOutputTokens": 16384,
            "gguf_metadata": gguf_meta,
            "capabilities": {
                "toolCalling": has_tools,
                "imageInput": has_vision,
                "tools": has_tools,
                "vision": has_vision,
            },
        }

    models_to_report = [
        _build_model_entry("serenity-supervisor-high", f"Supervisor - High Mode ({sup_high})", "serenity-supervisor", sup_high),
        _build_model_entry("serenity-supervisor-low", f"Supervisor - Low Mode ({sup_low})", "serenity-supervisor", sup_low),
        _build_model_entry("serenity-supervisor", f"Orchestrator - Turbo Mode ({orch_turbo})", "serenity-supervisor", orch_turbo),
        _build_model_entry("custom-model", f"Active Custom Model ({cur_model})", "custom", cur_model),
        _build_model_entry("copilot-chat", f"Copilot Model ({cur_model})", "copilot", cur_model),
        _build_model_entry("gpt-4o", f"GPT-4o Alias ({sup_model})", "openai", sup_model),
        _build_model_entry("gpt-4", f"GPT-4 Alias ({sup_model})", "openai", sup_model),
        _build_model_entry("gpt-3.5-turbo", f"Fast Worker ({w3_model})", "openai", w3_model),
        _build_model_entry("claude-3-5-sonnet", f"Claude Sonnet Alias ({sup_model})", "anthropic", sup_model),
    ]

    for model_name in installed:
        models_to_report.append(
            _build_model_entry(model_name, f"{model_name} (Local GGUF)", model_name, model_name)
        )

    return {"models": models_to_report}


@app.get("/api/tags")
async def get_ollama_tags():
    models_resp = await get_active_models()
    ollama_models = []
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for m in models_resp.get("models", []):
        model_id = m.get("id", "serenity-supervisor")
        ollama_models.append(
            {
                "name": model_id,
                "model": model_id,
                "modified_at": now_iso,
                "size": 0,
                "digest": hashlib.sha256(model_id.encode("utf-8")).hexdigest(),
                "details": {
                    "parent_model": "",
                    "format": "gguf",
                    "family": m.get("family", "serenity"),
                    "families": [m.get("family", "serenity")],
                    "parameter_size": "7B",
                    "quantization_level": "Q4_K_M",
                },
            }
        )
    return {"models": ollama_models}


@app.get("/api/version")
async def get_ollama_version():
    return {"version": "0.1.30"}


@app.get("/v1/models")
@app.get("/models")
async def get_openai_v1_models():
    models_resp = await get_active_models()
    v1_models = []
    now = int(time.time())
    seen = set()
    for m in models_resp.get("models", []):
        m_id = m.get("id", "serenity-supervisor")
        if m_id not in seen:
            seen.add(m_id)
            v1_models.append(
                {
                    "id": m_id,
                    "object": "model",
                    "created": now,
                    "owned_by": "local",
                    "permission": [],
                    "root": m_id,
                    "parent": None,
                }
            )
    return {"object": "list", "data": v1_models}


@app.get("/v1/models/{model_id:path}")
@app.get("/models/{model_id:path}")
async def get_openai_v1_model_by_id(model_id: str):
    resolved = await resolve_model(model_id)
    return {
        "id": model_id,
        "object": "model",
        "created": int(time.time()),
        "owned_by": "local",
        "resolved_model": resolved,
    }


@app.get("/health")
@app.get("/v1/health")
async def health_check_probe():
    return {"status": "ok", "server": "SerenityOrchestrator"}


class OpenAIChatCompletionRequest(BaseModel):
    model: Optional[str] = None
    messages: List[Dict[str, Any]] = []
    stream: Optional[bool] = False
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None
    stop: Optional[Any] = None
    top_p: Optional[float] = None
    min_p: Optional[float] = None
    repeat_penalty: Optional[float] = None
    workspace_dir: Optional[str] = None


@app.post("/v1/chat/completions")
@app.post("/chat/completions")
async def openai_chat_completions(req: OpenAIChatCompletionRequest, http_request: Request):
    sup_model = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
    ctx_win = state.get_attr("CONTEXT_WINDOW", state.CONTEXT_WINDOW)
    target_model = req.model or sup_model
    resolved_model = await resolve_model(target_model)

    extra_stops = [req.stop] if isinstance(req.stop, str) else (list(req.stop) if isinstance(req.stop, list) else [])
    stop_tokens = get_stop_tokens(resolved_model, extra_stops)
    active_ext_tools = req.tools if (req.tools and req.tool_choice != "none") else None
    formatted_prompt, starts_in_thought = format_chat_prompt(resolved_model, req.messages, enable_thinking=True)

    req_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    created_ts = int(time.time())
    bucket = global_workspace_queue.resolve_bucket(req.workspace_dir, "openai_chat")

    if req.stream:
        if active_ext_tools:
            query_req = QueryRequest(
                prompt="",
                model=target_model,
                session_id="openai_chat_stream",
                workspace_dir=req.workspace_dir,
                stateless=True,
                messages=req.messages,
                tools=active_ext_tools,
            )

            async def openai_tool_stream():
                emitted_tool_call = False
                try:
                    async with global_workspace_queue.acquire(bucket, req_id, "openai_tool_stream"):
                        async for event in run_orchestration(query_req, http_request):
                            if await http_request.is_disconnected():
                                break
                            if not isinstance(event, dict):
                                continue
                            etype = event.get("type")
                            if etype in CONTENT_EVENT_TYPES and event.get("content"):
                                payload = {
                                    "id": req_id,
                                    "object": "chat.completion.chunk",
                                    "created": created_ts,
                                    "model": target_model,
                                    "choices": [{"index": 0, "delta": {"content": event["content"]}, "finish_reason": None}],
                                }
                                yield f"data: {json.dumps(payload)}\n\n"
                            elif etype == "tool_call":
                                emitted_tool_call = True
                                tc_delta = {
                                    "index": 0,
                                    "id": event.get("call_id") or f"call_{uuid.uuid4().hex[:12]}",
                                    "type": "function",
                                    "function": {
                                        "name": event.get("name", ""),
                                        "arguments": json.dumps(event.get("input") or {}),
                                    },
                                }
                                payload = {
                                    "id": req_id,
                                    "object": "chat.completion.chunk",
                                    "created": created_ts,
                                    "model": target_model,
                                    "choices": [
                                        {
                                            "index": 0,
                                            "delta": {"role": "assistant", "tool_calls": [tc_delta]},
                                            "finish_reason": None,
                                        }
                                    ],
                                }
                                yield f"data: {json.dumps(payload)}\n\n"
                        finish_reason = "tool_calls" if emitted_tool_call else "stop"
                        yield (
                            f"data: {json.dumps({'id': req_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': target_model, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish_reason}]})}\n\n"
                        )
                except asyncio.CancelledError:
                    return
                yield "data: [DONE]\n\n"

            return StreamingResponse(openai_tool_stream(), media_type="text/event-stream", headers=SSE_HEADERS)

        async def openai_direct_stream():
            thought_filter = StreamingThoughtFilter(start_in_thought=starts_in_thought)
            stream_fn = state.get_attr("generate_completion_stream", generate_completion_stream)
            try:
                async with global_workspace_queue.acquire(bucket, req_id, "openai_direct_stream"):
                    async for chunk in stream_fn(
                        resolved_model,
                        formatted_prompt,
                        temperature=req.temperature if req.temperature is not None else 0.2,
                        num_ctx=ctx_win,
                        max_tokens=req.max_tokens if req.max_tokens is not None else -1,
                        stop=stop_tokens,
                        min_p=req.min_p if req.min_p is not None else 0.05,
                        repeat_penalty=req.repeat_penalty if req.repeat_penalty is not None else 1.05,
                        top_p=req.top_p,
                    ):
                        if await http_request.is_disconnected():
                            log_message("[OpenAI Stream] Client disconnected.")
                            break

                        for item in thought_filter.feed(chunk):
                            if item.get("type") != "content":
                                continue
                            delta_text = item.get("content", "")
                            if delta_text:
                                payload = {
                                    "id": req_id,
                                    "object": "chat.completion.chunk",
                                    "created": created_ts,
                                    "model": target_model,
                                    "choices": [{"index": 0, "delta": {"content": delta_text}, "finish_reason": None}],
                                }
                                yield f"data: {json.dumps(payload)}\n\n"

                    for item in thought_filter.flush():
                        if item.get("type") != "content":
                            continue
                        delta_text = item.get("content", "")
                        if delta_text:
                            payload = {
                                "id": req_id,
                                "object": "chat.completion.chunk",
                                "created": created_ts,
                                "model": target_model,
                                "choices": [{"index": 0, "delta": {"content": delta_text}, "finish_reason": None}],
                            }
                            yield f"data: {json.dumps(payload)}\n\n"

                    rem_text = thought_filter.flush_remaining()
                    if rem_text:
                        payload = {
                            "id": req_id,
                            "object": "chat.completion.chunk",
                            "created": created_ts,
                            "model": target_model,
                            "choices": [{"index": 0, "delta": {"content": rem_text}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(payload)}\n\n"

                    yield (
                        f"data: {json.dumps({'id': req_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': target_model, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
                    )
            except asyncio.CancelledError:
                log_message("[OpenAI Stream] Client aborted request.")
                return
            yield "data: [DONE]\n\n"

        return StreamingResponse(openai_direct_stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    else:
        last_user_msg = ""
        for m in reversed(req.messages):
            if m.get("role") == "user":
                c = m.get("content", "")
                last_user_msg = c if isinstance(c, str) else str(c)
                break
        if not last_user_msg:
            last_user_msg = "Hello"

        query_req = QueryRequest(
            prompt=last_user_msg,
            model=target_model,
            session_id="openai_chat_sync",
            workspace_dir=req.workspace_dir,
            stateless=True,
            messages=req.messages or [{"role": "user", "content": last_user_msg}],
            tools=active_ext_tools,
        )
        answer_parts: List[str] = []
        tool_calls_out: List[Dict[str, Any]] = []
        try:
            async with global_workspace_queue.acquire(bucket, req_id, last_user_msg[:120]):
                async for event in run_orchestration(query_req, http_request):
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") in CONTENT_EVENT_TYPES:
                        answer_parts.append(event.get("content", ""))
                    elif event.get("type") == "tool_call":
                        tool_calls_out.append(
                            {
                                "id": event.get("call_id") or f"call_{uuid.uuid4().hex[:12]}",
                                "type": "function",
                                "function": {
                                    "name": event.get("name", ""),
                                    "arguments": json.dumps(event.get("input") or {}),
                                },
                            }
                        )
        except Exception as e:
            log_message(f"[OpenAI Chat Error] {e}")

        full_answer = "".join(answer_parts)
        if tool_calls_out:
            msg_obj: Dict[str, Any] = {
                "role": "assistant",
                "content": full_answer if full_answer else None,
                "tool_calls": tool_calls_out,
            }
            finish_reason = "tool_calls"
        else:
            msg_obj = {"role": "assistant", "content": full_answer}
            finish_reason = "stop"

        return {
            "id": req_id,
            "object": "chat.completion",
            "created": created_ts,
            "model": target_model,
            "choices": [{"index": 0, "message": msg_obj, "finish_reason": finish_reason}],
            "usage": {
                "prompt_tokens": max(1, len(formatted_prompt) // 4),
                "completion_tokens": max(1, len(full_answer) // 4),
                "total_tokens": max(2, (len(formatted_prompt) + len(full_answer)) // 4),
            },
        }


@app.post("/v1/responses")
@app.post("/responses")
async def openai_responses_endpoint(http_request: Request):
    """OpenAI Responses API compatibility adapter."""
    try:
        body = await http_request.json()
    except Exception:
        body = {}

    sup_model = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
    target_model = body.get("model") or sup_model
    stream = body.get("stream", False)

    prompt_text = ""
    input_val = body.get("input") or body.get("messages") or body.get("prompt") or body.get("instructions")

    if isinstance(input_val, str):
        prompt_text = input_val
    elif isinstance(input_val, list):
        parts = []
        for item in input_val:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                role = item.get("role", "user")
                content = item.get("content") or item.get("text") or item.get("value") or ""
                if isinstance(content, list):
                    content = " ".join(c.get("text", "") for c in content if isinstance(c, dict) and "text" in c)
                parts.append(f"{role.capitalize()}: {content}")
        prompt_text = "\n".join(parts)

    if not prompt_text:
        prompt_text = body.get("user_prompt") or "Hello"

    query_req = QueryRequest(
        prompt=prompt_text,
        model=target_model,
        session_id="responses_api_session",
        workspace_dir=body.get("workspace_dir"),
    )
    req_id = f"resp-{uuid.uuid4().hex[:12]}"
    created_ts = int(time.time())
    bucket = global_workspace_queue.resolve_bucket(body.get("workspace_dir"), "responses_api_session")

    if stream:
        async def responses_stream_generator():
            try:
                init_event = {
                    "type": "response.created",
                    "response": {
                        "id": req_id,
                        "object": "realtime.response",
                        "status": "in_progress",
                        "model": target_model,
                    },
                }
                yield f"data: {json.dumps(init_event)}\n\n"

                async with global_workspace_queue.acquire(bucket, req_id, prompt_text[:120]):
                    async for event in run_orchestration(query_req, http_request):
                        if isinstance(event, dict) and event.get("type") in CONTENT_EVENT_TYPES:
                            text_content = event.get("content", "")
                            delta_event = {"type": "response.text.delta", "response_id": req_id, "delta": text_content}
                            yield f"data: {json.dumps(delta_event)}\n\n"
                            chat_chunk = {
                                "id": req_id,
                                "object": "chat.completion.chunk",
                                "created": created_ts,
                                "model": target_model,
                                "choices": [{"index": 0, "delta": {"content": text_content}, "finish_reason": None}],
                            }
                            yield f"data: {json.dumps(chat_chunk)}\n\n"

                done_event = {"type": "response.done", "response": {"id": req_id, "status": "completed"}}
                yield f"data: {json.dumps(done_event)}\n\n"
                yield "data: [DONE]\n\n"
            except asyncio.CancelledError:
                log_message("[Responses Stream] Request cancelled by client disconnect.")
                return
            except Exception as e:
                log_message(f"[Responses Stream Error] {e}")
                yield "data: [DONE]\n\n"

        return StreamingResponse(responses_stream_generator(), media_type="text/event-stream", headers=SSE_HEADERS)

    answer_parts = []
    try:
        async with global_workspace_queue.acquire(bucket, req_id, prompt_text[:120]):
            async for event in run_orchestration(query_req, http_request):
                if isinstance(event, dict) and event.get("type") in CONTENT_EVENT_TYPES:
                    answer_parts.append(event.get("content", ""))
    except Exception as e:
        log_message(f"[Responses API Error] {e}")

    full_answer = "".join(answer_parts)
    return {
        "id": req_id,
        "object": "response",
        "created": created_ts,
        "model": target_model,
        "output": [{"type": "message", "role": "assistant", "content": [{"type": "text", "text": full_answer}]}],
        "choices": [{"index": 0, "message": {"role": "assistant", "content": full_answer}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": max(1, len(prompt_text) // 4),
            "completion_tokens": max(1, len(full_answer) // 4),
            "total_tokens": max(2, (len(prompt_text) + len(full_answer)) // 4),
        },
    }


@app.post("/v1/completions")
@app.post("/completions")
async def openai_text_completions(http_request: Request):
    """OpenAI standard legacy text completion endpoint compatibility adapter."""
    try:
        body = await http_request.json()
    except Exception:
        body = {}

    sup_model = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
    target_model = body.get("model") or sup_model
    stream = body.get("stream", False)
    prompt_text = body.get("prompt", "Hello")
    if isinstance(prompt_text, list):
        prompt_text = "\n".join(str(p) for p in prompt_text)

    query_req = QueryRequest(
        prompt=str(prompt_text),
        model=target_model,
        session_id="text_completion_session",
        workspace_dir=body.get("workspace_dir"),
    )
    req_id = f"cmpl-{uuid.uuid4().hex[:12]}"
    created_ts = int(time.time())
    bucket = global_workspace_queue.resolve_bucket(body.get("workspace_dir"), "text_completion_session")

    if stream:
        async def text_stream_generator():
            try:
                async with global_workspace_queue.acquire(bucket, req_id, str(prompt_text)[:120]):
                    async for event in run_orchestration(query_req, http_request):
                        if isinstance(event, dict) and event.get("type") in CONTENT_EVENT_TYPES:
                            chunk = {
                                "id": req_id,
                                "object": "text_completion",
                                "created": created_ts,
                                "model": target_model,
                                "choices": [
                                    {"text": event.get("content", ""), "index": 0, "logprobs": None, "finish_reason": None}
                                ],
                            }
                            yield f"data: {json.dumps(chunk)}\n\n"
            except asyncio.CancelledError:
                return
            except Exception as e:
                log_message(f"[Text Stream Error] {e}")
            yield (
                f"data: {json.dumps({'id': req_id, 'object': 'text_completion', 'created': created_ts, 'model': target_model, 'choices': [{'text': '', 'index': 0, 'finish_reason': 'stop'}]})}\n\n"
            )
            yield "data: [DONE]\n\n"

        return StreamingResponse(text_stream_generator(), media_type="text/event-stream", headers=SSE_HEADERS)

    answer_parts = []
    try:
        async with global_workspace_queue.acquire(bucket, req_id, str(prompt_text)[:120]):
            async for event in run_orchestration(query_req, http_request):
                if isinstance(event, dict) and event.get("type") in CONTENT_EVENT_TYPES:
                    answer_parts.append(event.get("content", ""))
    except Exception as e:
        log_message(f"[Text Completion Error] {e}")

    full_answer = "".join(answer_parts)
    return {
        "id": req_id,
        "object": "text_completion",
        "created": created_ts,
        "model": target_model,
        "choices": [{"text": full_answer, "index": 0, "logprobs": None, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": max(1, len(prompt_text) // 4),
            "completion_tokens": max(1, len(full_answer) // 4),
            "total_tokens": max(2, (len(prompt_text) + len(full_answer)) // 4),
        },
    }


@app.delete("/api/session/{session_id}")
async def delete_session(session_id: str):
    sessions_history = state.get_attr("sessions_history", state.sessions_history)
    if session_id == "clear":
        sessions_history.clear()
        log_message("[Session] Purged all ephemeral session memories.")
        return {"status": "cleared", "message": "All session memories purged."}
    if session_id in sessions_history:
        del sessions_history[session_id]
        return {"status": "success", "message": f"Session {session_id} deleted."}
    return {"status": "success", "message": f"Session {session_id} already empty."}


class SessionAnswerRequest(BaseModel):
    question_id: str
    answer: str = ""


@app.post("/api/session/{session_id}/cancel")
async def cancel_session_stream(session_id: str):
    ev = state.active_session_cancellations.get(session_id)
    if ev is not None:
        ev.set()
        log_message(f"[Session] Cancelled active stream for session '{session_id}'.")
        return {"status": "cancelled", "session_id": session_id, "active": True}
    return {"status": "idle", "session_id": session_id, "active": False}


@app.post("/api/session/{session_id}/answer")
async def answer_session_question(session_id: str, req: SessionAnswerRequest):
    entry = state.pending_session_questions.get(req.question_id)
    if not entry:
        raise HTTPException(status_code=404, detail=f"Question '{req.question_id}' not found or expired.")
    entry["answer"] = req.answer
    ev = entry.get("event")
    if isinstance(ev, asyncio.Event):
        ev.set()
    return {"status": "answered", "session_id": session_id, "question_id": req.question_id}


@app.post("/ask_stream")
async def ask_serenity_stream(request: QueryRequest, http_request: Request):
    if state.get_attr("server_paused", state.server_paused):
        raise HTTPException(status_code=503, detail="Server is paused.")
    global_approval_broker.mark_ide_active()

    bucket = global_workspace_queue.resolve_bucket(request.workspace_dir, request.session_id)
    prompt_id = f"ask-{uuid.uuid4().hex[:8]}"

    async def event_generator():
        async with global_workspace_queue.acquire(bucket, prompt_id, (request.prompt or "")[:120]):
            async for event in run_orchestration(request, http_request):
                yield f"data: {json.dumps(event)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.post("/ask")
async def ask_serenity(request: QueryRequest, http_request: Request):
    if state.get_attr("server_paused", state.server_paused):
        raise HTTPException(status_code=503, detail="Server is paused.")

    bucket = global_workspace_queue.resolve_bucket(request.workspace_dir, request.session_id)
    prompt_id = f"ask-{uuid.uuid4().hex[:8]}"
    answer_parts: List[str] = []
    thought_parts: List[str] = []
    routing_info: Dict[str, Any] = {}

    async with global_workspace_queue.acquire(bucket, prompt_id, (request.prompt or "")[:120]):
        async for event in run_orchestration(request, http_request):
            if event.get("type") in CONTENT_EVENT_TYPES:
                answer_parts.append(event.get("content", ""))
            elif event.get("type") in THOUGHT_EVENT_TYPES:
                thought_parts.append(event.get("content", ""))
            elif event.get("type") == "done":
                routing_info = event.get("routing", {})

    return {"answer": "".join(answer_parts), "thoughts": "".join(thought_parts), "routing": routing_info}


@app.post("/fim")
async def autocomplete_fim(request: FimRequest):
    """Decoupled Autoreplacer (FIM). High-speed autocomplete with VRAM & queue gating."""
    if state.get_attr("server_paused", state.server_paused):
        return {"completion": ""}
    if state.inference_lock.locked():
        return {"completion": ""}

    bucket = global_workspace_queue.resolve_bucket(request.workspace_dir, "fim_default")
    if global_workspace_queue.is_busy(bucket):
        return {"completion": ""}

    fim_model_cfg = state.get_attr("FIM_MODEL", state.FIM_MODEL)
    ctx_win = state.get_attr("CONTEXT_WINDOW", state.CONTEXT_WINDOW)
    resolve_fn = state.get_attr("resolve_model", resolve_model)
    resolved_fim_model = await resolve_fn(request.model or fim_model_cfg)

    dual_slot = bool(state.get_attr("dual_slot_enabled", state.dual_slot_enabled))
    custom_gen = state.get_attr("generate_completion", generate_completion)
    use_dual_slot = dual_slot and (custom_gen is generate_completion)

    active_model = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)
    proc = state.get_attr("llama_server_process", state.llama_server_process)
    allow_swap = bool(state.get_attr("allow_fim_model_swap", state.allow_fim_model_swap))
    if (
        not use_dual_slot
        and request.model is None
        and not allow_swap
        and proc is not None
        and proc.poll() is None
        and active_model
        and active_model != resolved_fim_model
    ):
        log_message(
            f"[FIM] Preserving active model '{active_model}' in VRAM; skipping single-slot swap to '{resolved_fim_model}'."
        )
        return {"completion": ""}

    state.independenttask_count += 1
    log_message(f"[FIM] Independent Request Started (Queue Depth: {state.independenttask_count})")
    completion = ""
    prompt_id = f"fim-{uuid.uuid4().hex[:8]}"

    try:
        async with global_workspace_queue.acquire(bucket, prompt_id, request.prefix[-64:], kind="fim"):
            if state.autoswap_timer_task and not state.autoswap_timer_task.done():
                state.autoswap_timer_task.cancel()

            prefix, suffix = fit_fim_context(request.prefix, request.suffix)
            fim_prompt, fim_stops = format_fim_prompt(resolved_fim_model, prefix, suffix)

            if use_dual_slot:
                fim_fn = state.get_attr("generate_fim_completion", generate_fim_completion)
                res = await fim_fn(
                    model_name=resolved_fim_model,
                    prompt=fim_prompt,
                    num_ctx=min(ctx_win, 4096),
                    max_tokens=128,
                    stop=fim_stops,
                )
            else:
                res = await custom_gen(
                    model_name=resolved_fim_model,
                    prompt=fim_prompt,
                    temperature=0.0,
                    num_ctx=ctx_win,
                    max_tokens=128,
                    stop=fim_stops,
                )
            completion_raw = res.get("response", "")
            completion = clean_fim_completion(completion_raw, fim_stops)
    except WorkspaceQueueBusy:
        completion = ""
    except Exception as e:
        log_message(f"[FIM Error] Autocomplete failed: {e}")
        completion = ""
    finally:
        state.independenttask_count -= 1
        log_message(f"[FIM] Independent Request Completed. Active count: {state.independenttask_count}")

    return {"completion": completion}


@app.post("/api/control/pause")
async def pause_server():
    state.set_attr("server_paused", True)
    log_message("[Control] SerenityDev Server PAUSED.")
    return {"status": "paused"}


@app.post("/api/control/resume")
async def resume_server():
    state.set_attr("server_paused", False)
    log_message("[Control] SerenityDev Server RESUMED.")
    return {"status": "online"}


@app.post("/api/control/unload")
@app.post("/api/unload")
async def unload_models_endpoint():
    log_message("[Control] Unload models command received. Clearing VRAM...")
    unload_all_models()
    return {"status": "unloaded", "message": "Active model offloaded. VRAM freed successfully."}


class ConfigUpdate(BaseModel):
    current_model: Optional[str] = None
    cache_type_k: Optional[str] = None
    cache_type_v: Optional[str] = None
    context_window: Optional[int] = None
    gpu_layers: Optional[int] = None
    auto_continue: Optional[bool] = None
    reasoning_strength: Optional[str] = None
    limit_tier: Optional[str] = None
    repeat_detection: Optional[str] = None
    autonomy_level: Optional[int] = None
    permission_level: Optional[str] = None
    workflow_enabled: Optional[bool] = None
    approved_command_patterns: Optional[List[str]] = None
    post_edit_verify: Optional[bool] = None
    post_edit_verify_cmd: Optional[str] = None
    dual_slot_enabled: Optional[bool] = None
    offline_mode: Optional[bool] = None
    dynamic_params: Optional[bool] = None
    persist_settings: Optional[bool] = None
    inject_agents_md: Optional[bool] = None
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    repeat_penalty: Optional[float] = None
    max_tokens: Optional[int] = None
    override_tensors: Optional[List[str]] = None
    model_profiles: Optional[Dict[str, Dict[str, Any]]] = None
    custom_models_dir: Optional[str] = None
    custom_models_dirs: Optional[List[str]] = None
    roles: Optional[Dict[str, str]] = None
    supervisor_low_model: Optional[str] = None
    supervisor_high_model: Optional[str] = None
    orchestrator_turbo_model: Optional[str] = None
    supervisor_model: Optional[str] = None
    w1_model: Optional[str] = None
    w2_model: Optional[str] = None
    w3_model: Optional[str] = None
    w4_model: Optional[str] = None
    fim_model: Optional[str] = None


def _build_config_payload(installed: List[str]) -> Dict[str, Any]:
    proc = state.get_attr("llama_server_process", state.llama_server_process)
    primary_loaded = proc is not None and proc.poll() is None
    fim_proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
    fim_loaded = fim_proc is not None and fim_proc.poll() is None
    loaded_model = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name) if primary_loaded else None
    return {
        "current_model": state.CURRENT_MODEL,
        "supervisor_model": state.SUPERVISOR_MODEL,
        "supervisor_low_model": state.SUPERVISOR_LOW_MODEL,
        "supervisor_high_model": state.SUPERVISOR_HIGH_MODEL,
        "orchestrator_turbo_model": state.ORCHESTRATOR_TURBO_MODEL,
        "w1_model": state.W1_MODEL,
        "w2_model": state.W2_MODEL,
        "w3_model": state.W3_MODEL,
        "w4_model": state.W4_MODEL,
        "fim_model": state.FIM_MODEL,
        "auto_continue": state.auto_continue_enabled,
        "reasoning_strength": state.reasoning_strength,
        "limit_tier": state.limit_tier,
        "repeat_detection": state.repeat_detection,
        "autonomy_level": state.get_attr("autonomy_level", state.autonomy_level),
        "permission_level": state.get_attr("permission_level", state.permission_level),
        "permission_levels": PERMISSION_LEVEL_SPECS,
        "workflow_enabled": bool(state.get_attr("workflow_enabled", state.workflow_enabled)),
        "workflow_stages": WORKFLOW_STAGES,
        "approved_command_patterns": list(state.get_attr("approved_command_patterns", state.approved_command_patterns) or []),
        "post_edit_verify": bool(state.get_attr("post_edit_verify", state.post_edit_verify)),
        "post_edit_verify_cmd": state.get_attr("post_edit_verify_cmd", state.post_edit_verify_cmd),
        "dual_slot_enabled": bool(state.get_attr("dual_slot_enabled", state.dual_slot_enabled)),
        "offline_mode": bool(state.get_attr("offline_mode", state.offline_mode) or is_offline_mode()),
        "dynamic_params": bool(state.get_attr("dynamic_params_enabled", state.dynamic_params_enabled)),
        "persist_settings": bool(state.get_attr("persist_settings", state.persist_settings)),
        "inject_agents_md": bool(state.get_attr("inject_agents_md", state.inject_agents_md)),
        "temperature": float(state.get_attr("temperature", state.temperature)),
        "top_p": float(state.get_attr("top_p", state.top_p)),
        "top_k": int(state.get_attr("top_k", state.top_k)),
        "min_p": float(state.get_attr("min_p", state.min_p)),
        "repeat_penalty": float(state.get_attr("repeat_penalty", state.repeat_penalty)),
        "max_tokens": int(state.get_attr("max_tokens", state.max_tokens)),
        "override_tensors": list(state.get_attr("override_tensors", state.override_tensors) or []),
        "model_profiles": dict(state.get_attr("model_profiles", state.model_profiles) or {}),
        "server_paused": bool(state.get_attr("server_paused", state.server_paused)),
        "primary_loaded": primary_loaded,
        "fim_loaded": fim_loaded,
        "loaded_model": loaded_model,
        "lock_active": state.inference_lock.locked(),
        "roles": {
            "supervisor_low": state.SUPERVISOR_LOW_MODEL,
            "supervisor_high": state.SUPERVISOR_HIGH_MODEL,
            "orchestrator_turbo": state.ORCHESTRATOR_TURBO_MODEL,
            "w1_reasoning": state.W1_MODEL,
            "w2_code": state.W2_MODEL,
            "w3_fast": state.W3_MODEL,
            "w4_specialized": state.W4_MODEL,
            "fim": state.FIM_MODEL,
        },
        "available_models": installed,
        "cache_type_k": state.cache_type_k,
        "cache_type_v": state.cache_type_v,
        "context_window": state.CONTEXT_WINDOW,
        "gpu_layers": state.gpu_layers_override,
        "custom_models_dirs": get_candidate_model_dirs(),
    }


@app.get("/api/config")
async def get_config():
    if state.model_registry_initialized:
        installed = list(state.active_models_list)
    else:
        loop = asyncio.get_event_loop()
        installed = await loop.run_in_executor(None, get_installed_models)
        state.set_attr("active_models_list", installed)
        state.set_attr("model_registry_initialized", True)
    return _build_config_payload(installed)


@app.post("/api/config")
async def update_config(config: ConfigUpdate, background_tasks: BackgroundTasks):
    persist_toggled = config.persist_settings is not None
    if config.persist_settings is not None:
        state.set_attr("persist_settings", bool(config.persist_settings))
    if config.inject_agents_md is not None:
        state.set_attr("inject_agents_md", bool(config.inject_agents_md))
    if config.temperature is not None:
        state.set_attr("temperature", max(0.0, min(2.0, float(config.temperature))))
    if config.top_p is not None:
        state.set_attr("top_p", max(0.0, min(1.0, float(config.top_p))))
    if config.top_k is not None:
        state.set_attr("top_k", max(0, int(config.top_k)))
    if config.min_p is not None:
        state.set_attr("min_p", max(0.0, min(1.0, float(config.min_p))))
    if config.repeat_penalty is not None:
        state.set_attr("repeat_penalty", max(0.5, min(2.5, float(config.repeat_penalty))))
    if config.max_tokens is not None:
        state.set_attr("max_tokens", max(64, int(config.max_tokens)))
    if config.override_tensors is not None:
        state.set_attr("override_tensors", [str(x).strip() for x in config.override_tensors if str(x).strip()])
    if config.model_profiles is not None:
        state.set_attr("model_profiles", {str(k): dict(v) for k, v in config.model_profiles.items() if isinstance(v, dict)})
    if config.custom_models_dir is not None:
        if add_custom_model_dir(config.custom_models_dir):
            log_message(f"[Config] Added custom model folder: {config.custom_models_dir}")
        else:
            log_message(f"[Config Error] Custom model folder not found: {config.custom_models_dir}")
    if config.custom_models_dirs is not None:
        for d in config.custom_models_dirs:
            add_custom_model_dir(d)
        log_message(f"[Config] Updated custom model folders: {config.custom_models_dirs}")
    if config.auto_continue is not None:
        state.set_attr("auto_continue_enabled", config.auto_continue)
        log_message(f"[Config] Auto-continue set to: {state.auto_continue_enabled}")
    if config.reasoning_strength is not None:
        rs = config.reasoning_strength.lower().strip()
        if rs in ("low", "medium", "high", "xhigh"):
            state.set_attr("reasoning_strength", rs)
            log_message(f"[Config] Reasoning strength set to: {state.reasoning_strength}")
    if config.limit_tier is not None:
        lt = config.limit_tier.lower().strip()
        if lt in ("default", "low", "medium", "high", "autonomy"):
            state.set_attr("limit_tier", lt)
            if lt == "autonomy":
                state.set_attr("auto_continue_enabled", True)
            log_message(f"[Config] Limit tier set to: {state.limit_tier} (auto_continue={state.auto_continue_enabled})")
    if config.repeat_detection is not None:
        rd = config.repeat_detection.lower().strip()
        if rd in ("hyper", "lazy", "off"):
            state.set_attr("repeat_detection", rd)
            log_message(f"[Config] Repeat detection mode set to: {state.repeat_detection}")
    if config.permission_level is not None or config.autonomy_level is not None:
        perm_arg = config.permission_level
        auto_arg = config.autonomy_level
        if perm_arg is not None and auto_arg is None:
            perm_id, lvl = state.sync_permission_autonomy(perm=perm_arg)
        elif auto_arg is not None and perm_arg is None:
            perm_id, lvl = state.sync_permission_autonomy(autonomy=auto_arg)
        else:
            perm_id, lvl = state.sync_permission_autonomy(perm=perm_arg, autonomy=auto_arg)
        state.set_attr("permission_level", perm_id)
        state.set_attr("autonomy_level", lvl)
        log_message(f"[Config] Permission level set to: {perm_id} (Autonomy L{lvl})")
    if config.workflow_enabled is not None:
        state.set_attr("workflow_enabled", bool(config.workflow_enabled))
    if config.approved_command_patterns is not None:
        state.set_attr("approved_command_patterns", [str(p).strip() for p in config.approved_command_patterns if str(p).strip()])
    if config.post_edit_verify is not None:
        state.set_attr("post_edit_verify", bool(config.post_edit_verify))
    if config.post_edit_verify_cmd is not None:
        state.set_attr("post_edit_verify_cmd", config.post_edit_verify_cmd.strip())
    if config.dual_slot_enabled is not None:
        state.set_attr("dual_slot_enabled", bool(config.dual_slot_enabled))
        if not config.dual_slot_enabled:
            unload_fim_server()
    if config.offline_mode is not None:
        enabled = bool(config.offline_mode)
        state.set_attr("offline_mode", enabled)
        set_offline_mode(enabled)
        log_message(f"[Config] Offline Air-Gap mode set to: {enabled}")
    if config.dynamic_params is not None:
        state.set_attr("dynamic_params_enabled", bool(config.dynamic_params))
        log_message(f"[Config] Dynamic parameter auto-adjustment: {state.dynamic_params_enabled}")
    if config.cache_type_k is not None:
        state.set_attr("cache_type_k", config.cache_type_k)
        log_message(f"[Config] Key cache type (K) set to: {state.cache_type_k}")
    if config.cache_type_v is not None:
        state.set_attr("cache_type_v", config.cache_type_v)
        log_message(f"[Config] Value cache type (V) set to: {state.cache_type_v}")
    if config.context_window is not None and config.context_window > 0:
        state.set_attr("CONTEXT_WINDOW", config.context_window)
        log_message(f"[Config] Context window set to: {state.CONTEXT_WINDOW}")
    if config.gpu_layers is not None:
        state.set_attr("gpu_layers_override", config.gpu_layers if config.gpu_layers >= 0 else None)
        log_message(f"[Config] GPU layers override set to: {state.gpu_layers_override}")

    if config.roles is not None:
        for role_k, model_v in config.roles.items():
            if not model_v:
                continue
            r_k = role_k.lower()
            if r_k in ("supervisor_low", "low"):
                state.set_attr("SUPERVISOR_LOW_MODEL", model_v)
            elif r_k in ("supervisor_high", "high"):
                state.set_attr("SUPERVISOR_HIGH_MODEL", model_v)
            elif r_k in ("orchestrator_turbo", "turbo", "orchestrator"):
                state.set_attr("ORCHESTRATOR_TURBO_MODEL", model_v)
            elif r_k in ("w1_reasoning", "w1", "reasoning"):
                state.set_attr("W1_MODEL", model_v)
            elif r_k in ("w2_code", "w2", "code"):
                state.set_attr("W2_MODEL", model_v)
            elif r_k in ("w3_fast", "w3", "fast"):
                state.set_attr("W3_MODEL", model_v)
            elif r_k in ("w4_specialized", "w4"):
                state.set_attr("W4_MODEL", model_v)
            elif r_k in ("fim", "autocomplete"):
                state.set_attr("FIM_MODEL", model_v)
        log_message(f"[Config] Updated roles mapping: {config.roles}")

    if config.supervisor_low_model is not None:
        state.set_attr("SUPERVISOR_LOW_MODEL", config.supervisor_low_model)
    if config.supervisor_high_model is not None:
        state.set_attr("SUPERVISOR_HIGH_MODEL", config.supervisor_high_model)
    if config.orchestrator_turbo_model is not None:
        state.set_attr("ORCHESTRATOR_TURBO_MODEL", config.orchestrator_turbo_model)
    if config.supervisor_model is not None:
        state.set_attr("SUPERVISOR_MODEL", config.supervisor_model)
    if config.w1_model is not None:
        state.set_attr("W1_MODEL", config.w1_model)
    if config.w2_model is not None:
        state.set_attr("W2_MODEL", config.w2_model)
    if config.w3_model is not None:
        state.set_attr("W3_MODEL", config.w3_model)
    if config.w4_model is not None:
        state.set_attr("W4_MODEL", config.w4_model)
    if config.fim_model is not None:
        state.set_attr("FIM_MODEL", config.fim_model)

    profiles = dict(state.get_attr("model_profiles", state.model_profiles) or {})
    prev_model = state.CURRENT_MODEL
    if config.current_model is not None:
        resolved = await resolve_model(config.current_model)
        if bool(state.get_attr("persist_settings", state.persist_settings)) and prev_model and prev_model != resolved:
            profiles[prev_model] = {
                "context_window": state.CONTEXT_WINDOW,
                "gpu_layers": state.gpu_layers_override,
                "cache_type_k": state.cache_type_k,
                "cache_type_v": state.cache_type_v,
                "temperature": state.temperature,
                "top_p": state.top_p,
                "top_k": state.top_k,
                "min_p": state.min_p,
                "repeat_penalty": state.repeat_penalty,
                "max_tokens": state.max_tokens,
            }
        state.set_attr("CURRENT_MODEL", resolved)
        state.set_attr("SUPERVISOR_MODEL", resolved)
        if bool(state.get_attr("persist_settings", state.persist_settings)) and resolved in profiles and prev_model != resolved:
            prof = profiles[resolved]
            if config.context_window is None and prof.get("context_window"):
                state.set_attr("CONTEXT_WINDOW", int(prof["context_window"]))
            if config.gpu_layers is None and "gpu_layers" in prof:
                state.set_attr("gpu_layers_override", prof["gpu_layers"])
            if config.cache_type_k is None and prof.get("cache_type_k"):
                state.set_attr("cache_type_k", str(prof["cache_type_k"]))
            if config.cache_type_v is None and prof.get("cache_type_v"):
                state.set_attr("cache_type_v", str(prof["cache_type_v"]))
            if config.temperature is None and prof.get("temperature") is not None:
                state.set_attr("temperature", float(prof["temperature"]))
            if config.top_p is None and prof.get("top_p") is not None:
                state.set_attr("top_p", float(prof["top_p"]))
            if config.top_k is None and prof.get("top_k") is not None:
                state.set_attr("top_k", int(prof["top_k"]))
            if config.min_p is None and prof.get("min_p") is not None:
                state.set_attr("min_p", float(prof["min_p"]))
            if config.repeat_penalty is None and prof.get("repeat_penalty") is not None:
                state.set_attr("repeat_penalty", float(prof["repeat_penalty"]))
            if config.max_tokens is None and prof.get("max_tokens") is not None:
                state.set_attr("max_tokens", int(prof["max_tokens"]))
        log_message(f"[Config] Current active model set to: {state.CURRENT_MODEL}")
    else:
        resolved = await resolve_model(state.CURRENT_MODEL)

    if bool(state.get_attr("persist_settings", state.persist_settings)) and state.CURRENT_MODEL:
        profiles[state.CURRENT_MODEL] = {
            "context_window": state.CONTEXT_WINDOW,
            "gpu_layers": state.gpu_layers_override,
            "cache_type_k": state.cache_type_k,
            "cache_type_v": state.cache_type_v,
            "temperature": state.temperature,
            "top_p": state.top_p,
            "top_k": state.top_k,
            "min_p": state.min_p,
            "repeat_penalty": state.repeat_penalty,
            "max_tokens": state.max_tokens,
        }
        state.set_attr("model_profiles", profiles)

    needs_reload = (
        config.current_model is not None
        or config.cache_type_k is not None
        or config.cache_type_v is not None
        or config.context_window is not None
        or config.gpu_layers is not None
    )
    if needs_reload:
        async def run_preload():
            async with state.inference_lock:
                log_message(
                    f"[Config] Warm-loading model '{resolved}' (ctx={state.CONTEXT_WINDOW}, "
                    f"gpu_layers={state.gpu_layers_override}, K={state.cache_type_k}, V={state.cache_type_v})..."
                )
                try:
                    proc = state.get_attr("llama_server_process", state.llama_server_process)
                    active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)
                    if proc is None or proc.poll() is not None or active_name != resolved or needs_reload:
                        await start_llama_server(resolved, state.CONTEXT_WINDOW, force_reload=needs_reload)
                    payload = {"model": resolved, "prompt": "", "stream": False, "keep_alive": -1}
                    async with httpx.AsyncClient(timeout=25) as client:
                        await client.post(state.get_attr("LLAMA_SERVER_URL", state.LLAMA_SERVER_URL), json=payload)
                    log_message(f"[Config] Successfully warm-loaded '{resolved}'.")
                except Exception as e:
                    log_message(f"[Config] Dynamic preload failed for '{resolved}': {e}")

        background_tasks.add_task(run_preload)

    state.save_server_config(force=persist_toggled)

    payload = _build_config_payload(list(state.active_models_list))
    payload["status"] = "success"
    return payload


class MemoryStoreRequest(BaseModel):
    key: str
    category: Optional[str] = "general"
    content: str


@app.get("/api/memory")
async def get_all_memories(category: Optional[str] = None):
    memories = LongTermMemoryManager.query("", category)
    return {"memories": memories, "count": len(memories)}


@app.post("/api/memory")
async def store_memory_endpoint(req: MemoryStoreRequest):
    entry = LongTermMemoryManager.store(req.key, req.category or "general", req.content, source="user")
    return {"status": "stored", "memory": entry}


@app.delete("/api/memory/{key}")
async def delete_memory_endpoint(key: str):
    success = LongTermMemoryManager.delete(key)
    return {"status": "deleted" if success else "not_found", "key": key}


@app.delete("/api/memory")
async def purge_all_memories_endpoint():
    count = LongTermMemoryManager.purge_all()
    return {"status": "purged", "purged_count": count}


@app.delete("/api/session/clear")
@app.post("/api/session/clear")
async def clear_all_sessions():
    sessions_history = state.get_attr("sessions_history", state.sessions_history)
    sessions_history.clear()
    log_message("[Session] Purged all ephemeral session memories.")
    return {"status": "cleared", "message": "All session memories purged."}


class RevertEditRequest(BaseModel):
    backup_id: str


@app.post("/api/edit/revert")
async def revert_file_edit(req: RevertEditRequest):
    if req.backup_id not in state.file_edit_backups:
        raise HTTPException(status_code=404, detail="Backup ID not found.")
    b = state.file_edit_backups.pop(req.backup_id)
    with open(b["file_path"], "w", encoding="utf-8") as f:
        f.write(b["content"])
    log_message(f"[Revert] File '{b['file_path']}' reverted successfully.")
    return {"status": "reverted", "backup_id": req.backup_id}


@app.post("/api/edit/keep")
async def keep_file_edit(req: RevertEditRequest):
    if req.backup_id in state.file_edit_backups:
        state.file_edit_backups.pop(req.backup_id)
    return {"status": "kept", "backup_id": req.backup_id}


@app.get("/api/queue/status")
async def get_queue_status():
    return global_workspace_queue.summary()


@app.get("/api/status")
async def get_status():
    global_approval_broker.mark_ide_active()
    if not state.model_registry_initialized or not state.active_models_list:
        loop = asyncio.get_event_loop()
        installed = await loop.run_in_executor(None, get_installed_models)
        state.set_attr("active_models_list", installed)
        state.set_attr("model_registry_initialized", True)
    else:
        installed = list(state.active_models_list)

    loaded_vram = []
    proc = state.get_attr("llama_server_process", state.llama_server_process)
    if proc is not None and proc.poll() is None:
        try:
            base_url = state.get_attr("LLAMA_SERVER_BASE", state.LLAMA_SERVER_BASE)
            async with httpx.AsyncClient(timeout=1.5) as client:
                res = await client.get(f"{base_url}/v1/models")
                if res.status_code == 200:
                    loaded_vram = [{"name": m["id"]} for m in res.json().get("data", [])]
        except Exception:
            pass

    gpu_memory = None
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=FutureWarning)
            import pynvml

            pynvml.nvmlInit()
            if pynvml.nvmlDeviceGetCount() > 0:
                handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                gpu_memory = {
                    "used": round(int(mem_info.used) / (1024.0 * 1024.0 * 1024.0), 2),
                    "total": round(int(mem_info.total) / (1024.0 * 1024.0 * 1024.0), 2),
                    "unit": "GiB",
                }
    except Exception:
        pass

    if gpu_memory is None:
        gpu_memory = state.cached_gpu_memory

    targets = [
        {"name": state.ORCHESTRATOR_TURBO_MODEL, "gguf": "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf", "dir": None},
        {"name": state.SUPERVISOR_HIGH_MODEL, "gguf": "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf", "dir": None},
        {"name": state.SUPERVISOR_LOW_MODEL, "gguf": "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf", "dir": None},
        {"name": state.W1_MODEL, "gguf": "Qwen3.8-27B-UD-Q4_K_XL.gguf", "dir": None},
        {"name": state.W2_MODEL, "gguf": "codegemma-7b-it-f16.gguf", "dir": None},
        {"name": state.W3_MODEL, "gguf": "gemma-4-E4B-it-Coder.Q4_K_M.gguf", "dir": None},
        {"name": state.W4_MODEL, "gguf": "gemma4-v2-Q4_K_M.gguf", "dir": None},
        {"name": state.FIM_MODEL, "gguf": "codegemma-2b-f16.gguf", "dir": None},
    ]

    registry_status = []
    for t in targets:
        name = t["name"]
        registered = any(m.startswith(name) or name.startswith(m) for m in installed)
        source_present = False
        source_type = "Missing"
        resolved_path = resolve_gguf_path(name)
        if resolved_path and os.path.exists(resolved_path):
            source_present = True
            source_type = "GGUF File"
        elif t["dir"] and os.path.exists(t["dir"]):
            source_present = True
            source_type = "Safetensors Dir"
        registry_status.append(
            {
                "name": name,
                "registered": registered,
                "source_present": source_present,
                "source_type": source_type,
            }
        )

    fim_proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
    fim_active = fim_proc is not None and fim_proc.poll() is None
    slots_info = {
        "primary": {
            "port": 8080,
            "online": proc is not None and proc.poll() is None,
            "model": state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name),
        },
        "fim": {
            "port": int(state.get_attr("LLAMA_FIM_PORT", state.LLAMA_FIM_PORT)),
            "online": fim_active,
            "status": state.get_attr("fim_slot_status", state.fim_slot_status),
            "model": state.get_attr("active_fim_model_name", state.active_fim_model_name) or state.FIM_MODEL,
        },
    }

    return {
        "status": "paused" if state.get_attr("server_paused", state.server_paused) else "online",
        "lock_active": state.inference_lock.locked(),
        "independenttask_count": state.independenttask_count,
        "loaded_vram": loaded_vram,
        "slots": slots_info,
        "registry": registry_status,
        "logs": state.orchestrator_logs[-50:],
        "gpu_memory": gpu_memory,
        "current_model": state.CURRENT_MODEL,
        "cache_type_k": state.cache_type_k,
        "cache_type_v": state.cache_type_v,
        "context_window": state.CONTEXT_WINDOW,
        "gpu_layers": state.gpu_layers_override,
        "auto_continue": state.auto_continue_enabled,
        "reasoning_strength": state.reasoning_strength,
        "limit_tier": state.limit_tier,
        "repeat_detection": state.repeat_detection,
        "autonomy_level": state.get_attr("autonomy_level", state.autonomy_level),
        "permission_level": state.get_attr("permission_level", state.permission_level),
        "permission_levels": PERMISSION_LEVEL_SPECS,
        "workflow_enabled": bool(state.get_attr("workflow_enabled", state.workflow_enabled)),
        "workflow_stages": WORKFLOW_STAGES,
        "approved_command_patterns": list(state.get_attr("approved_command_patterns", state.approved_command_patterns) or []),
        "post_edit_verify": bool(state.get_attr("post_edit_verify", state.post_edit_verify)),
        "post_edit_verify_cmd": state.get_attr("post_edit_verify_cmd", state.post_edit_verify_cmd),
        "dual_slot_enabled": bool(state.get_attr("dual_slot_enabled", state.dual_slot_enabled)),
        "offline_mode": bool(state.get_attr("offline_mode", state.offline_mode) or is_offline_mode()),
        "dynamic_params": bool(state.get_attr("dynamic_params_enabled", state.dynamic_params_enabled)),
        "persist_settings": bool(state.get_attr("persist_settings", state.persist_settings)),
        "inject_agents_md": bool(state.get_attr("inject_agents_md", state.inject_agents_md)),
        "temperature": float(state.get_attr("temperature", state.temperature)),
        "top_p": float(state.get_attr("top_p", state.top_p)),
        "top_k": int(state.get_attr("top_k", state.top_k)),
        "min_p": float(state.get_attr("min_p", state.min_p)),
        "repeat_penalty": float(state.get_attr("repeat_penalty", state.repeat_penalty)),
        "max_tokens": int(state.get_attr("max_tokens", state.max_tokens)),
        "telemetry": SystemMonitor.get_snapshot(),
        "inference_telemetry": dict(state.last_inference_telemetry),
        "memory_count": len(LongTermMemoryManager._load_data()),
        "workspace_queues": global_workspace_queue.summary(),
        "circuit_breaker": {
            "state": global_circuit_breaker.state,
            "failures": len(global_circuit_breaker.failures),
        },
        "pending_approvals": global_approval_broker.list_pending(),
    }


class AutoDetectRequest(BaseModel):
    model: Optional[str] = None
    context_window: Optional[int] = None
    apply: bool = False


@app.post("/api/hardware/auto_detect")
async def hardware_auto_detect(req: Optional[AutoDetectRequest] = None):
    target_model = req.model if req and req.model else None
    target_ctx = req.context_window if req and req.context_window else None
    report = run_auto_detect(model_name=target_model, ctx_size=target_ctx)
    if req and req.apply:
        state.set_attr("gpu_layers_override", report["gpu_layers"])
        state.set_attr("cache_type_k", report["cache_type_k"])
        state.set_attr("cache_type_v", report["cache_type_v"])
        state.set_attr("CONTEXT_WINDOW", report["recommended_ctx"])
        state.save_server_config()
        log_message(
            f"[Hardware Auto-Detect] Applied profile: layers={report['gpu_layers']}, "
            f"ctx={report['recommended_ctx']}, K/V={report['cache_type_k']}/{report['cache_type_v']}"
        )
    return {"status": "ok", "applied": bool(req and req.apply), "report": report}


class OfflineModeRequest(BaseModel):
    enabled: bool


@app.post("/api/security/offline")
async def toggle_offline_mode_endpoint(req: OfflineModeRequest):
    active = set_offline_mode(bool(req.enabled))
    state.set_attr("offline_mode", active)
    state.save_server_config()
    log_message(f"[Security] Offline Air-Gap Mode {'ENABLED' if active else 'DISABLED'}.")
    return {"status": "ok", "offline_mode": active}


class VaultSearchRequest(BaseModel):
    query: str
    top_k: int = 8
    workspace_dir: Optional[str] = None


@app.post("/api/vault/search")
async def vault_search_endpoint(req: VaultSearchRequest):
    from serenity_core.tools.executor import get_primary_workspace_dir
    from serenity_core.tools.semantic_vault import TurboVecIndex

    ws_target = get_primary_workspace_dir(req.workspace_dir)
    idx = TurboVecIndex()
    hits = idx.search_workspace(ws_target, req.query, top_k=req.top_k)
    return {"status": "ok", "workspace": ws_target, "hits": hits, "stats": idx.get_stats(ws_target)}


class EmbeddingsRequest(BaseModel):
    model: Optional[str] = None
    input: Any = ""


@app.post("/v1/embeddings")
@app.post("/embeddings")
async def openai_embeddings(req: EmbeddingsRequest):
    """OpenAI-compatible embeddings endpoint using :8081 slot when online or local deterministic hash."""
    texts = [req.input] if isinstance(req.input, str) else ([str(x) for x in req.input] if isinstance(req.input, list) else [str(req.input)])
    fim_proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
    if fim_proc is not None and fim_proc.poll() is None:
        try:
            fim_base = state.get_attr("LLAMA_FIM_BASE", state.LLAMA_FIM_BASE)
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.post(f"{fim_base}/v1/embeddings", json={"model": req.model or state.FIM_MODEL, "input": texts})
                if r.status_code == 200:
                    return r.json()
        except Exception:
            pass

    data = []
    for idx, text in enumerate(texts):
        vec = [0.0] * 64
        for tok in text.lower().split():
            h = int(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:8], 16)
            vec[h % 64] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        data.append({"object": "embedding", "index": idx, "embedding": [round(v / norm, 6) for v in vec]})
    return {
        "object": "list",
        "data": data,
        "model": req.model or "serenity-local-embed",
        "usage": {"prompt_tokens": sum(max(1, len(t) // 4) for t in texts), "total_tokens": sum(max(1, len(t) // 4) for t in texts)},
    }


@app.get("/api/edit/backup/{backup_id}")
async def get_edit_backup(backup_id: str):
    b = state.file_edit_backups.get(backup_id)
    if not b:
        raise HTTPException(status_code=404, detail="Backup ID not found.")
    return {"backup_id": backup_id, "file_path": b["file_path"], "content": b["content"]}


class DiagnosticsSyncRequest(BaseModel):
    workspace_dir: Optional[str] = None
    diagnostics: List[Dict[str, Any]] = []


@app.post("/api/diagnostics/sync")
async def sync_diagnostics_endpoint(req: DiagnosticsSyncRequest):
    global_approval_broker.mark_ide_active()
    count = global_diagnostics_store.update_workspace(req.workspace_dir, req.diagnostics)
    return {"status": "ok", "count": count}


@app.get("/api/diagnostics")
async def get_diagnostics_endpoint(workspace_dir: Optional[str] = None, path: Optional[str] = None, severity: Optional[str] = None):
    items = global_diagnostics_store.get_diagnostics(workspace_dir, path=path, severity=severity)
    return {"status": "ok", "count": len(items), "diagnostics": items}


@app.get("/api/approvals/pending")
async def list_pending_approvals():
    global_approval_broker.mark_ide_active()
    return {"pending": global_approval_broker.list_pending()}


class ApprovalResolveRequest(BaseModel):
    approval_id: str
    decision: str = "deny"
    pattern: Optional[str] = None


@app.post("/api/approvals/resolve")
async def resolve_approval_endpoint(req: ApprovalResolveRequest):
    ok = global_approval_broker.resolve_approval(req.approval_id, req.decision, req.pattern)
    if not ok:
        raise HTTPException(status_code=404, detail="Approval ID not found or already resolved.")
    return {"status": "ok", "approval_id": req.approval_id, "decision": req.decision}


class CheckpointCreateRequest(BaseModel):
    workspace_dir: str
    label: str = ""


class CheckpointRestoreRequest(BaseModel):
    checkpoint_id: str


@app.post("/api/checkpoints/create")
async def create_checkpoint_endpoint(req: CheckpointCreateRequest):
    cp = CheckpointManager.create_checkpoint(req.workspace_dir, req.label)
    return {"status": "ok", "checkpoint": cp}


@app.post("/api/checkpoints/restore")
async def restore_checkpoint_endpoint(req: CheckpointRestoreRequest):
    res = CheckpointManager.restore_checkpoint(req.checkpoint_id)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "Restore failed"))
    return {"status": "ok", **res}


@app.get("/api/checkpoints")
async def list_checkpoints_endpoint(workspace_dir: Optional[str] = None):
    return {"checkpoints": CheckpointManager.list_checkpoints(workspace_dir)}


@app.post("/api/session/{session_id}/compact")
async def compact_session_endpoint(session_id: str):
    sessions = state.get_attr("sessions_history", state.sessions_history)
    hist = sessions.get(session_id, [])
    if not hist:
        return {"status": "ok", "before": 0, "after": 0}
    msgs = []
    for h in hist:
        if h.get("prompt"):
            msgs.append({"role": "user", "content": h["prompt"]})
        if h.get("answer"):
            msgs.append({"role": "assistant", "content": h["answer"]})
    compacted = trim_context_tool_pairs(msgs, max_items=6, max_tokens=max(1024, state.CONTEXT_WINDOW // 3))
    new_hist = []
    idx = 0
    while idx < len(compacted):
        p = compacted[idx]["content"] if compacted[idx]["role"] == "user" else ""
        a = compacted[idx + 1]["content"] if (idx + 1 < len(compacted) and compacted[idx + 1]["role"] == "assistant") else ""
        new_hist.append({"prompt": p, "answer": a})
        idx += 2 if a else 1
    sessions[session_id] = new_hist
    return {"status": "ok", "before": len(hist), "after": len(new_hist)}


@app.post("/api/control/reset_breaker")
async def reset_circuit_breaker_endpoint():
    global_circuit_breaker.record_success()
    return {"status": "ok", "state": global_circuit_breaker.state, "failures": len(global_circuit_breaker.failures)}


class LoadModelRequest(BaseModel):
    model: Optional[str] = None


@app.post("/api/control/load")
async def load_model_endpoint(req: Optional[LoadModelRequest] = None):
    target = (req.model if req and req.model else None) or state.get_attr("CURRENT_MODEL", state.CURRENT_MODEL)
    resolved = await resolve_model(target)
    async with state.inference_lock:
        if req and req.model:
            state.set_attr("CURRENT_MODEL", resolved)
            state.set_attr("SUPERVISOR_MODEL", resolved)
            state.save_server_config()
        await start_llama_server(resolved, state.CONTEXT_WINDOW)
        try:
            payload = {"model": resolved, "prompt": "", "stream": False, "keep_alive": -1}
            async with httpx.AsyncClient(timeout=25) as client:
                await client.post(state.get_attr("LLAMA_SERVER_URL", state.LLAMA_SERVER_URL), json=payload)
        except Exception:
            pass
    log_message(f"[Control] Loaded primary model '{resolved}' into memory.")
    return {"status": "loaded", "model": resolved, "primary_loaded": True}


@app.post("/api/control/clear_compat")
async def clear_compat_endpoint():
    cleared = clear_compat_profiles()
    log_message(f"[Control] Cleared model compatibility fallback cache (cleared={cleared}).")
    return {"status": "ok", "cleared": cleared}


@app.get("/api/skills")
async def list_skills_endpoint(workspace_dir: Optional[str] = None):
    from serenity_core.tools.executor import get_primary_workspace_dir

    ws = get_primary_workspace_dir(workspace_dir or "")
    skills = list_available_skills(ws)
    return {
        "skills": [
            {"name": s["skill_name"], "description": s["description"], "source": s["source"]}
            for s in skills
        ],
        "inject_agents_md": bool(state.get_attr("inject_agents_md", state.inject_agents_md)),
    }


@app.post("/api/register")
async def trigger_registration(background_tasks: BackgroundTasks):
    background_tasks.add_task(check_and_register_models)
    return {"message": "Model scanning and registration loop started in background."}


@app.post("/api/preload/{model_name}")
async def trigger_preload(model_name: str, background_tasks: BackgroundTasks):
    resolved = await resolve_model(model_name)

    async def run_preload():
        async with state.inference_lock:
            log_message(f"[UI Control] Pre-loading model '{resolved}'...")
            try:
                proc = state.get_attr("llama_server_process", state.llama_server_process)
                active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)
                if proc is None or proc.poll() is not None or active_name != resolved:
                    await start_llama_server(resolved, state.CONTEXT_WINDOW)
                payload = {"model": resolved, "prompt": "", "stream": False, "keep_alive": -1}
                async with httpx.AsyncClient(timeout=25) as client:
                    await client.post(state.get_attr("LLAMA_SERVER_URL", state.LLAMA_SERVER_URL), json=payload)
                log_message(f"[UI Control] Loaded '{resolved}' successfully.")
            except Exception as e:
                log_message(f"[UI Control] Preload failed for '{resolved}': {e}")

    background_tasks.add_task(run_preload)
    return {"message": f"Preloading request for '{resolved}' queued."}


@app.post("/api/shutdown")
async def shutdown_server():
    log_message("[Server] Shutdown initiated via Web UI control panel.")
    unload_all_models()

    async def kill_process():
        await asyncio.sleep(0.5)
        os._exit(0)

    asyncio.create_task(kill_process())
    return {"message": "Shutdown command received. The server is shutting down..."}


def free_port(port: int = 8002) -> None:
    """Checks if the target port is occupied on Windows or Linux/macOS and terminates stale occupying processes."""
    _os = state.get_attr("os", os)
    _subprocess = state.get_attr("subprocess", subprocess)
    _signal = state.get_attr("signal", signal)

    print(f"[Port Initializer] Scanning port {port}...")

    if _os.name == "nt":
        try:
            flags = _subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            cmd = f"netstat -ano | findstr LISTENING | findstr :{port}"
            res = _subprocess.run(cmd, shell=True, capture_output=True, text=True, creationflags=flags)
            if res.returncode == 0 and res.stdout:
                lines = res.stdout.strip().split("\n")
                killed_any = False
                for line in lines:
                    parts = line.strip().split()
                    if len(parts) >= 5:
                        try:
                            pid = int(parts[-1])
                            if pid != _os.getpid() and pid > 0:
                                print(f"[Port Initializer] Port {port} is occupied by PID {pid}. Terminating stale process...")
                                _subprocess.run(f"taskkill /F /PID {pid}", shell=True, capture_output=True, creationflags=flags)
                                killed_any = True
                        except Exception:
                            pass
                if killed_any:
                    time.sleep(1.0)
        except Exception as e:
            print(f"[Port Initializer] Failed to free port on Windows: {e}")
    else:
        try:
            cmd = f"lsof -t -i:{port}"
            res = _subprocess.run(cmd, shell=True, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout:
                pids = res.stdout.strip().split("\n")
                for pid_str in pids:
                    try:
                        pid = int(pid_str.strip())
                        if pid != _os.getpid() and pid > 0:
                            print(f"[Port Initializer] Port {port} is occupied by PID {pid}. Terminating stale process...")
                            _os.kill(pid, _signal.SIGKILL)
                    except Exception:
                        pass
        except Exception as e:
            print(f"[Port Initializer] Failed to free port on Unix: {e}")


class RestartRequest(BaseModel):
    model: Optional[str] = None


@app.post("/api/restart")
async def restart_server(background_tasks: BackgroundTasks, request: Optional[RestartRequest] = None):
    log_message("[Server] Soft restart initiated. Clearing state...")
    state.orchestrator_logs.clear()
    state.independenttask_count = 0
    state.get_attr("sessions_history", state.sessions_history).clear()

    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, unload_all_models)

    if request and request.model is not None:
        resolved = await resolve_model(request.model)
        state.set_attr("CURRENT_MODEL", resolved)
        log_message(f"[Server] Active model changed to: {resolved}")
        if background_tasks:
            async def run_preload():
                async with state.inference_lock:
                    log_message(f"[Server Preload] Warm-loading model '{resolved}'...")
                    try:
                        proc = state.get_attr("llama_server_process", state.llama_server_process)
                        active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)
                        if proc is None or proc.poll() is not None or active_name != resolved:
                            await start_llama_server(resolved, state.CONTEXT_WINDOW)
                        payload = {"model": resolved, "prompt": "", "stream": False, "keep_alive": -1}
                        async with httpx.AsyncClient(timeout=25) as client:
                            await client.post(state.get_attr("LLAMA_SERVER_URL", state.LLAMA_SERVER_URL), json=payload)
                        log_message(f"[Server Preload] Successfully loaded '{resolved}' into memory.")
                    except Exception as e:
                        log_message(f"[Server Preload] Preload failed for '{resolved}': {e}")

            background_tasks.add_task(run_preload)

    log_message("[Server] State reset complete. Ready for new requests.")
    return {"status": "soft reset complete", "current_model": state.CURRENT_MODEL}


@app.post("/api/clear_logs")
async def clear_logs():
    log_message("[Server] Clearing activity logs...")
    log_count = len(state.orchestrator_logs)
    state.orchestrator_logs.clear()
    return {"status": "logs cleared", "cleared_count": log_count}


@app.post("/api/session/rotate")
async def trigger_session_rotate(store_and_resume: bool = True):
    res = SessionRotationManager.rotate(store_and_resume=store_and_resume)
    return JSONResponse(
        content={
            "status": "success",
            "message": "Session rotated successfully with state preserved",
            "details": res,
        }
    )


@app.get("/api/session/status")
async def get_session_status():
    return JSONResponse(content=SessionRotationManager.get_status())


class EcosystemSyncRequest(BaseModel):
    serenitypc_dir: Optional[str] = None


@app.post("/api/config/sync_ecosystem")
async def sync_ecosystem_endpoint(req: Optional[EcosystemSyncRequest] = None):
    from serenity_core.inference.manager import sync_serenitypc_registry

    result = sync_serenitypc_registry(req.serenitypc_dir if req else None)
    return {"status": "ok", **result}


class GitAiWorkspaceRequest(BaseModel):
    workspace_dir: Optional[str] = None
    file_path: Optional[str] = None


@app.post("/api/git/commit_message")
async def git_commit_message_endpoint(req: GitAiWorkspaceRequest):
    from serenity_core.tools.executor import get_primary_workspace_dir
    from serenity_core.tools.git_ai import generate_commit_message_ai

    ws = get_primary_workspace_dir(req.workspace_dir or "")
    msg = await generate_commit_message_ai(ws)
    return {"status": "ok", "message": msg}


@app.post("/api/git/review_diff")
async def git_review_diff_endpoint(req: GitAiWorkspaceRequest):
    from serenity_core.tools.executor import get_primary_workspace_dir
    from serenity_core.tools.git_ai import review_staged_diff_ai

    ws = get_primary_workspace_dir(req.workspace_dir or "")
    review = await review_staged_diff_ai(ws)
    return {"status": "ok", "review": review}


@app.post("/api/git/resolve_conflict")
async def git_resolve_conflict_endpoint(req: GitAiWorkspaceRequest):
    from serenity_core.tools.executor import get_primary_workspace_dir
    from serenity_core.tools.git_ai import get_merge_conflicts, resolve_merge_conflict_ai

    ws = get_primary_workspace_dir(req.workspace_dir or "")
    if not req.file_path:
        conflicts = get_merge_conflicts(ws)
        if not conflicts:
            return {"status": "ok", "has_conflicts": False, "conflicts": []}
        target = conflicts[0]["file"]
    else:
        target = req.file_path
    res = await resolve_merge_conflict_ai(target, ws)
    return {"status": "ok", **res}


class DynamicToolProposeRequest(BaseModel):
    name: str
    code: str
    workspace_dir: Optional[str] = None


class DynamicToolExecuteRequest(BaseModel):
    name: str
    args: Dict[str, Any] = {}
    workspace_dir: Optional[str] = None


@app.get("/api/dynamic_tools")
async def list_dynamic_tools_endpoint(workspace_dir: Optional[str] = None):
    from serenity_core.tools.dynamic_tools import DynamicToolRegistry
    from serenity_core.tools.executor import get_primary_workspace_dir

    ws = get_primary_workspace_dir(workspace_dir or "")
    reg = DynamicToolRegistry(workspace_dir=ws)
    return {"status": "ok", "tools": reg.list_tools()}


@app.post("/api/dynamic_tools/propose")
async def propose_dynamic_tool_endpoint(req: DynamicToolProposeRequest):
    from serenity_core.tools.dynamic_tools import propose_dynamic_tool
    from serenity_core.tools.executor import get_primary_workspace_dir

    ws = get_primary_workspace_dir(req.workspace_dir or "")
    ok, msg, fpath = await propose_dynamic_tool(req.name, req.code, workspace_dir=ws)
    return {"status": "ok" if ok else "denied", "ok": ok, "message": msg, "file_path": fpath}


@app.post("/api/dynamic_tools/execute")
async def execute_dynamic_tool_endpoint(req: DynamicToolExecuteRequest):
    from serenity_core.tools.dynamic_tools import execute_dynamic_tool
    from serenity_core.tools.executor import get_primary_workspace_dir

    ws = get_primary_workspace_dir(req.workspace_dir or "")
    res = await execute_dynamic_tool(req.name, req.args, workspace_dir=ws)
    return {
        "status": "ok" if res.success else "error",
        "success": res.success,
        "return_value": res.return_value,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "error": res.error,
    }


@app.get("/api/pqc/identity")
async def get_pqc_identity():
    """Returns the server's Hybrid IdentityPublicV2 and fp_v2 for client pinning."""
    from serenity_core.security.vault import get_server_public_identity_info

    return get_server_public_identity_info()


@app.post("/api/pqc/register-client")
async def register_pqc_client(request: Request):
    """Registers a trusted client's IdentityPublicV2 (loopback + Bearer/API key authenticated)."""
    import hmac
    from fastapi import HTTPException
    from serenity_core.security.middleware import _LOCAL_HOSTS, _extract_bearer_or_api_token
    from serenity_core.security.vault import (
        LOCAL_API_KEY,
        get_expected_mcp_token,
        raw_env_key,
        register_trusted_client,
    )

    client_host = getattr(request.client, "host", "") if request.client else ""
    if client_host not in _LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail="Client registration is restricted to loopback.")

    provided = _extract_bearer_or_api_token(request)
    expected_mcp = get_expected_mcp_token()
    valid_tokens = [tok for tok in (expected_mcp, LOCAL_API_KEY, raw_env_key) if tok]
    if valid_tokens and not (provided and any(hmac.compare_digest(provided, v) for v in valid_tokens)):
        raise HTTPException(status_code=401, detail="Unauthorized: Valid Bearer or API key required.")

    body = await request.json()
    pub_input = body.get("identity_public_v2") or body.get("pub")
    if not pub_input:
        raise HTTPException(status_code=400, detail="Missing 'identity_public_v2' or 'pub'.")
    label = str(body.get("label", "client"))
    try:
        res = register_trusted_client(pub_input, label=label)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid IdentityPublicV2: {e}")
    return {"status": "ok", **res}


@app.post("/api/shutdown")
@app.post("/shutdown")
async def shutdown(request: Request):
    from fastapi import HTTPException

    enforce = (
        os.environ.get("ENFORCE_PQC_AUTH", "false").lower() in ("true", "1", "yes")
        or os.environ.get("ENFORCE_MCP_AUTH", "false").lower() in ("true", "1", "yes")
    )
    if enforce and not getattr(request.state, "pqc_verified", False):
        raise HTTPException(status_code=401, detail="Unauthorized: X-PQC-Sig-V2 required for shutdown.")

    log_message("[Server] Shutdown command received. The server is shutting down gracefully...")

    async def kill_process():
        await asyncio.sleep(0.5)
        os.kill(os.getpid(), signal.SIGTERM)

    asyncio.create_task(kill_process())
    return {"message": "Shutdown command received. The server is shutting down..."}


def main() -> None:
    logging.getLogger("uvicorn.access").addFilter(TokenRedactingAccessFilter())
    state.load_server_config()
    port = int(os.environ.get("SERENITY_PORT", str(state.SERENITY_PORT)))
    state.set_attr("SERENITY_PORT", port)
    free_port(port)
    print(f"[DevServer] Starting SerenityDev on 127.0.0.1:{port}...")
    uvicorn.run(app, host="127.0.0.1", port=port, reload=False)
