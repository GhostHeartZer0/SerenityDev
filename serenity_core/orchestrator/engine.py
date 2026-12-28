"""Orchestration engine, workspace snapshot, FIM context fitting, and StreamingThoughtFilter."""

import asyncio
import json
import os
import re
import sys
import uuid
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx
from fastapi import Request
from pydantic import BaseModel

from serenity_core import state
from serenity_core.inference.formatting import (
    clean_thought_and_whitespace,
    format_chat_prompt,
    get_stop_tokens,
    strip_thought_blocks,
)
from serenity_core.inference.manager import (
    generate_completion_stream,
    resolve_gguf_path,
    resolve_model,
    start_llama_server,
)
from serenity_core.context import (
    ContextRingBuffer,
    PinnedFrame,
    TieredScratchpad,
    ToolTurn,
    scale_tier_budgets,
)
from serenity_core.orchestrator.autonomy import (
    OrchestrationManager,
    clamp_autonomy_level,
    format_workflow_guidance,
    get_autonomy_spec,
    get_permission_spec,
)
from serenity_core.orchestrator.dynamic_params import DynamicParamRegistry
from serenity_core.orchestrator.kv_manager import KVManager
from serenity_core.tools import git_ai
from serenity_core.tools.semantic_vault import SemanticVault

from serenity_core.orchestrator.queue import (
    global_circuit_breaker,
    trim_context_tool_pairs,
    truncate_tool_output,
)
from serenity_core.tools.approval import (
    global_approval_broker,
    is_command_catastrophic,
    is_command_preapproved,
)
from serenity_core.tools.checkpoints import CheckpointManager
from serenity_core.tools.diagnostics import run_post_edit_verification
from serenity_core.tools.executor import dispatch_tool_call, get_primary_workspace_dir
from serenity_core.tools.parser import (
    ToolRepeatTracker,
    _find_balanced_brace,
    _strip_tool_call_tags,
    canonical_tool_fingerprint,
    extract_instructions,
    extract_json,
    normalize_tool_target,
)

LongTermMemoryManager = state.LongTermMemoryManager
log_message = state.log_message
workspace_dir = state.workspace_dir

SUPERVISOR_LOW_MODEL = state.SUPERVISOR_LOW_MODEL
SUPERVISOR_HIGH_MODEL = state.SUPERVISOR_HIGH_MODEL
SUPERVISOR_MODEL = state.SUPERVISOR_MODEL
W1_MODEL = state.W1_MODEL
W2_MODEL = state.W2_MODEL
W3_MODEL = state.W3_MODEL
W4_MODEL = state.W4_MODEL
CURRENT_MODEL = state.CURRENT_MODEL
CONTEXT_WINDOW = state.CONTEXT_WINDOW
AUTOSWAP_TIMEOUT = state.AUTOSWAP_TIMEOUT
reasoning_strength = state.reasoning_strength
limit_tier = state.limit_tier
repeat_detection = state.repeat_detection
auto_continue_enabled = state.auto_continue_enabled
inference_lock = state.inference_lock
sessions_history = state.sessions_history

NOISE_DIRS = frozenset({
    ".git", "node_modules", ".venv", "venv", "dist", "build", "out",
    "__pycache__", ".serenity_cache", ".pytest_cache", ".idea", ".vscode-test"
})

def build_workspace_snapshot(ws_dir: Optional[str], max_entries: int = 40) -> str:
    """Builds a compact top-level directory snapshot, filtering noise dirs and .env* files."""
    target = os.path.abspath(ws_dir) if ws_dir and os.path.isdir(ws_dir) else os.path.abspath(workspace_dir)
    if not os.path.isdir(target):
        return "(workspace directory unavailable)"
    dirs_out: List[str] = []
    files_out: List[str] = []
    try:
        with os.scandir(target) as it:
            for entry in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
                name = entry.name
                if name.lower().startswith(".env"):
                    continue
                if entry.is_dir():
                    if name in NOISE_DIRS:
                        continue
                    dirs_out.append(f"{name}/")
                else:
                    files_out.append(name)
    except Exception:
        return "(snapshot unavailable)"
    combined = dirs_out + files_out
    if len(combined) > max_entries:
        shown = combined[:max_entries]
        return ", ".join(shown) + f", ... (+{len(combined) - max_entries} more)"
    return ", ".join(combined) if combined else "(empty workspace)"

PYTHON_TOOL_STUBS = """AVAILABLE TOOLS (Programmatic Tool Calling):
```python
def create_or_update_plan(steps: list[str], current_focus: str) -> dict:
def list_directory(path: str = ".", depth: int = 1) -> list[str]:
def get_workspace_overview(max_depth: int = 2) -> str:
def read_file(path: str, start_line: int | None = None, end_line: int | None = None) -> str:
def write_file(path: str, content: str) -> str:
def insert_edit_into_file(path: str, target_content: str, new_content: str) -> str:
def replace_string_in_file(path: str, target_content: str, new_content: str) -> str:
def multi_replace_string_in_file(path: str, replacements: list[dict[str, str]]) -> str:
def grep_search(query: str, path: str = ".") -> list[str]:
def semantic_search(query: str, top_k: int = 8) -> list[dict]:
def get_diagnostics(path: str | None = None, severity: str = "error") -> list[dict]:
def run_command(command: str) -> str:
def store_memory(key: str, category: str, content: str) -> dict:
def query_memory(query: str, category: str | None = None) -> list[dict]:
def update_memory(key: str, content: str) -> dict:
def delete_memory(key: str) -> bool:
def resolve_merge_conflict(file_path: str) -> dict:
def list_dynamic_tools() -> list[str]:
def propose_dynamic_tool(name: str, code: str) -> dict:
def execute_dynamic_tool(name: str, args: dict | None = None) -> dict:
```"""

def build_supervisor_prompt() -> str:
    """Dynamically builds the supervisor prompt from active configured roles."""
    return f"""
Reasoning strength: {reasoning_strength}.
You are the Orchestrator of a multi-agent system. Your goal is to solve tasks directly with tools, or delegate to configured workers when needed.

CONFIGURED ROLES:
- Supervisor High: {SUPERVISOR_HIGH_MODEL}
- Supervisor Low: {SUPERVISOR_LOW_MODEL}
- W1 (Reasoning & Architecture): {W1_MODEL}
- W2 (Code Synthesis): {W2_MODEL}
- W3 (Fast Utilities): {W3_MODEL}
- W4 (Specialized): {W4_MODEL}

{PYTHON_TOOL_STUBS}

DECISION PROCESS:
1. Analyze the current state and user request.
2. Solve the task directly using tools when possible.
3. Only delegate to W1-W4 when specialized subagent execution is needed.
4. Once you have enough information, respond directly in plain Markdown with NO tool call block.
"""

SUPERVISOR_PROMPT = build_supervisor_prompt()

class QueryRequest(BaseModel):
    prompt: str
    context: str = ""
    model: Optional[str] = None
    session_id: Optional[str] = None
    workspace_dir: Optional[str] = None
    mode: Optional[str] = None
    stateless: bool = False
    messages: Optional[List[Dict[str, Any]]] = None
    tools: Optional[List[Dict[str, Any]]] = None

class FimRequest(BaseModel):
    prefix: str
    suffix: str
    model: Optional[str] = None
    workspace_dir: Optional[str] = None


FIM_CONTEXT_CHARS = 16000


def fit_fim_context(prefix: str, suffix: str) -> tuple[str, str]:
    """Keep inline completion prompts within the native context of small FIM models."""
    prefix_budget = min(len(prefix), FIM_CONTEXT_CHARS * 3 // 4)
    suffix_budget = FIM_CONTEXT_CHARS - prefix_budget
    return prefix[-prefix_budget:], suffix[:suffix_budget]


async def reset_autoswap_timer():
    """Resets the inactivity timer."""
    if state.autoswap_timer_task and not state.autoswap_timer_task.done():
        state.autoswap_timer_task.cancel()
    state.autoswap_timer_task = asyncio.create_task(autoswap_timer_worker())


async def autoswap_timer_worker():
    try:
        await asyncio.sleep(state.AUTOSWAP_TIMEOUT)
        await preload_supervisor()
    except asyncio.CancelledError:
        pass


async def preload_supervisor():
    """Warms up the heavy Supervisor model in VRAM during idle time."""
    async with state.inference_lock:
        sup_model = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
        ctx_win = state.get_attr("CONTEXT_WINDOW", state.CONTEXT_WINDOW)
        resolved_model_name = await resolve_model(sup_model)
        log_message(f"[Autoswap] Idle timeout. Warm-loading '{resolved_model_name}' into GPU VRAM...")
        try:
            proc = state.get_attr("llama_server_process", state.llama_server_process)
            active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)
            if proc is None or proc.poll() is not None or active_name != resolved_model_name:
                await start_llama_server(resolved_model_name, ctx_win)
            payload = {
                "model": resolved_model_name,
                "prompt": "",
                "stream": False,
                "keep_alive": -1,
            }
            async with httpx.AsyncClient(timeout=20) as client:
                await client.post(state.get_attr("LLAMA_SERVER_URL", state.LLAMA_SERVER_URL), json=payload)
            log_message(f"[Autoswap] Successfully warm-loaded '{resolved_model_name}'.")
        except Exception as e:
            log_message(f"[Autoswap] Warm-load failed: {e}")

class StreamingThoughtFilter:
    def __init__(self, start_in_thought: bool = True, max_buffer_limit: int = 16384):
        self.buffer = ""
        self.in_thought = start_in_thought
        self.thought_started = start_in_thought
        self.initial_start_in_thought = start_in_thought
        self.max_buffer_limit = max_buffer_limit
        self.start_tags = [
            "<|channel>thought", "<|channel|>thought", "<channel>thought",
            "<think>", "<|think|>", "<thought>", "<|thought|>"
        ]
        self.end_tags = [
            "<channel|>", "<|channel|>", "<turn|>",
            "</think>", "</|think|>",
            "</thought>", "</|thought|>"
        ]
        self.lookahead_tags = [
            "<|channel", "<channel", "<think", "<thought", "</think", "</thought",
            "<|turn", "<turn", "<|tool_call", "<tool_call", "call:",
            "<tool_call|>", "<|tool_call|>", "</tool_call>", "```python", "```py", "```json"
        ]
        self.has_seen_explicit_thought_tag = False

    def _is_incomplete_tool_call(self, text: str) -> bool:
        if not text:
            return False
        stripped = text.strip()
        if re.search(r'(?:<\|?tool_call\|?>?|<\|?channel\|?>*|<tool_call\b|\bcall:\s*[a-zA-Z0-9_:]*|\bcall:[^\s{\(]*)$', stripped, re.DOTALL):
            return True
        if "<tool_call>" in text and "</tool_call>" not in text:
            return True
        # Hold back incomplete fenced tool/json blocks during live streaming
        fence_match = re.search(r'```(?:python|py|json)\b', text)
        if fence_match:
            after_fence = text[fence_match.end():]
            if "```" not in after_fence:
                return True
        match = re.search(r'(?:<\|?channel\|?>)*\s*(?:<\|?tool_call\|?>?)\s*call:\s*([^\s{\(]+)\s*', text, re.DOTALL)
        if not match:
            return False
        start_idx = match.end()
        if start_idx < len(text) and text[start_idx] == '{':
            brace_end = _find_balanced_brace(text, start_idx)
            if brace_end == -1:
                return True
            tail = text[brace_end + 1:]
            if "<|tool_call" in text and not re.search(r'<\|?tool_call\|?>|</?\|?tool_call\|?>', tail):
                return True
            return False
        elif start_idx < len(text) and text[start_idx] == '(':
            paren_close = text.find(')', start_idx)
            if paren_close == -1:
                return True
            tail = text[paren_close + 1:]
            if "<|tool_call" in text and not re.search(r'<\|?tool_call\|?>|</?\|?tool_call\|?>', tail):
                return True
            return False
        return True

    def _has_trailing_partial_tag(self, text: str) -> bool:
        stripped = text.rstrip()
        if not stripped:
            return False
        for tag in self.lookahead_tags + self.start_tags + self.end_tags:
            for i in range(2, min(len(tag), 15)):
                if stripped.endswith(tag[:i]):
                    return True
        return False

    def feed(self, chunk: str) -> List[Dict[str, Any]]:
        thought_chunk, content_chunk = self.feed_demux(chunk)
        events: List[Dict[str, Any]] = []
        if thought_chunk:
            events.append({"type": "thought", "content": thought_chunk})
        if content_chunk:
            events.append({"type": "content", "content": content_chunk})
        return events

    def feed_demux(self, chunk: str) -> tuple[str, str]:
        self.buffer += chunk
        thought_out = ""
        content_out = ""

        if self.in_thought and not self.has_seen_explicit_thought_tag:
            stripped_buf = self.buffer.lstrip()
            if (stripped_buf.startswith("❌") or
                stripped_buf.startswith("Error:") or
                stripped_buf.startswith("### ") or
                stripped_buf.startswith("```") or
                stripped_buf.startswith("def ") or
                stripped_buf.startswith("import ")):
                self.in_thought = False
                self.thought_started = False

        if not self.thought_started:
            for tag in self.start_tags:
                idx = self.buffer.find(tag)
                if idx != -1:
                    pre_content = self.buffer[:idx]
                    if pre_content:
                        content_out += self.clean_tool_tags(pre_content)
                    self.in_thought = True
                    self.thought_started = True
                    self.has_seen_explicit_thought_tag = True
                    self.buffer = self.buffer[idx + len(tag):]
                    break
            if not self.thought_started:
                if len(self.buffer) > 25 and not self._has_trailing_partial_tag(self.buffer):
                    if self._is_incomplete_tool_call(self.buffer) and len(self.buffer) < self.max_buffer_limit:
                        return ("", "")
                    flushed = self.clean_tool_tags(self.buffer)
                    self.buffer = ""
                    content_out += flushed
                    return (thought_out, content_out)

        if self.in_thought:
            for end_tag in self.end_tags:
                idx = self.buffer.find(end_tag)
                if idx != -1:
                    thought_text = self.buffer[:idx]
                    if thought_text:
                        thought_out += thought_text
                    self.in_thought = False
                    self.buffer = self.buffer[idx + len(end_tag):]
                    if self._is_incomplete_tool_call(self.buffer) and len(self.buffer) < self.max_buffer_limit:
                        return (thought_out, "")
                    if self._has_trailing_partial_tag(self.buffer):
                        return (thought_out, "")
                    flushed = self.clean_tool_tags(self.buffer)
                    self.buffer = ""
                    content_out += flushed
                    return (thought_out, content_out)

            # Stream thought chunks incrementally while holding back partial end-tags
            safe_len = len(self.buffer) - 20
            if safe_len > 0 and not self._has_trailing_partial_tag(self.buffer):
                thought_out += self.buffer[:safe_len]
                self.buffer = self.buffer[safe_len:]
            return (thought_out, "")
        else:
            if self._is_incomplete_tool_call(self.buffer) and len(self.buffer) < self.max_buffer_limit:
                return (thought_out, "")
            if self._has_trailing_partial_tag(self.buffer):
                return (thought_out, "")
            flushed = self.clean_tool_tags(self.buffer)
            self.buffer = ""
            content_out += flushed
            return (thought_out, content_out)

    def clean_tool_tags(self, text: str) -> str:
        cleaned = _strip_tool_call_tags(text)
        if "```python" in cleaned or "```py" in cleaned:
            def _strip_ptc_block(m: re.Match) -> str:
                blk = m.group(0)
                return "" if extract_json(blk) else blk
            cleaned = re.sub(r'```(?:python|py)\s*[\s\S]*?```', _strip_ptc_block, cleaned)
        return cleaned

    def flush_remaining(self) -> str:
        if self.in_thought:
            # Never leak unclosed internal thought text as user-facing content
            self.buffer = ""
            return ""
        flushed = self.clean_tool_tags(self.buffer)
        self.buffer = ""
        return flushed

    def flush(self) -> List[Dict[str, Any]]:
        if self.in_thought:
            rem_thought = self.buffer.strip()
            self.buffer = ""
            return [{"type": "thought", "content": rem_thought}] if rem_thought else []
        rem = self.flush_remaining()
        if rem:
            return [{"type": "content", "content": rem}]
        return []

# --- Custom Model Mapping Helpers ---
MAX_HISTORY_TURNS = 10

def is_standalone_model(model_id: str) -> bool:
    return model_id not in ["serenity-supervisor", "serenity-supervisor-high", "serenity-supervisor-low"]

def map_custom_model_id(model_id: str) -> str:
    if model_id in ["serenity-supervisor", "serenity-supervisor-high", "serenity-supervisor-low"]:
        return SUPERVISOR_MODEL
    return model_id

def validate_workspace_path(path_value: str) -> str:
    if not isinstance(path_value, str):
        raise ValueError("Workspace path must be a string")
    if "\x00" in path_value:
        raise ValueError("Workspace path contains invalid characters")

    raw = path_value.strip()
    if not raw or raw in (".", ".."):
        raise ValueError("Workspace path is empty or invalid")

    normalized = os.path.normpath(raw)
    parts = normalized.replace("\\", "/").split("/")
    if ".." in parts:
        raise ValueError("Workspace path traversal '..' is not allowed")

    return normalized

def _format_external_tools_prompt(tools: Optional[List[Dict[str, Any]]]) -> tuple[str, set]:
    """Formats OpenAI/VS Code tool definitions for prompt injection and returns allowed tool names."""
    if not tools:
        return ("", set())
    names: set = set()
    lines = ["EXTERNAL TOOLS (call via JSON `{\"name\": \"...\", \"arguments\": {...}}` or ```python call):"]
    for t in tools:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = fn.get("name")
        if not name or not isinstance(name, str):
            continue
        names.add(name)
        desc = (fn.get("description") or "").strip().splitlines()[0] if fn.get("description") else ""
        params = fn.get("parameters") or fn.get("inputSchema") or {}
        props = params.get("properties") if isinstance(params, dict) else {}
        req = set(params.get("required") or []) if isinstance(params, dict) else set()
        sig_parts = []
        if isinstance(props, dict):
            for k, v in props.items():
                ptype = v.get("type", "any") if isinstance(v, dict) else "any"
                suffix = "" if k in req else " | None = None"
                sig_parts.append(f"{k}: {ptype}{suffix}")
        lines.append(f"- {name}({', '.join(sig_parts)}): {desc}")
    return ("\n".join(lines), names) if names else ("", set())

def _extract_mode_and_prompt(request: QueryRequest) -> tuple[str, str]:
    raw_prompt = (request.prompt or "").strip()
    mode = (request.mode or "").strip().lower()
    for prefix, m in (("/explore", "explore"), ("/plan", "plan"), ("/execute", "execute"), ("/agent", "agent")):
        if raw_prompt.lower() == prefix or raw_prompt.lower().startswith(prefix + " "):
            if not mode:
                mode = m
            raw_prompt = raw_prompt[len(prefix):].strip()
            break
    if mode not in ("agent", "explore", "plan", "execute"):
        mode = "agent"
    return (mode, raw_prompt or request.prompt)

def _iter_skill_roots(primary_ws: str) -> List[tuple[str, str]]:
    """Return ordered (source_label, directory) roots for skill discovery."""
    home_agents = os.path.join(os.path.expanduser("~"), ".agents")
    bundled_agents = os.path.join(state.workspace_dir, ".agents")
    roots: List[tuple[str, str]] = [
        ("workspace", os.path.join(primary_ws, ".agents", "skills")),
        ("workspace", os.path.join(primary_ws, ".agents")),
        ("user", os.path.join(home_agents, "skills")),
        ("user", home_agents),
        ("bundled", os.path.join(bundled_agents, "skills")),
    ]
    seen_dirs: set[str] = set()
    unique: List[tuple[str, str]] = []
    for label, d in roots:
        if not d or not os.path.isdir(d):
            continue
        rp = os.path.normcase(os.path.realpath(d))
        if rp in seen_dirs:
            continue
        seen_dirs.add(rp)
        unique.append((label, d))
    return unique


def list_available_skills(primary_ws: str) -> List[Dict[str, str]]:
    """Discover all available SKILL.md definitions across workspace, user ~/.agents, and bundled roots."""
    skills: List[Dict[str, str]] = []
    seen_names: set[str] = set()
    for source_label, root_dir in _iter_skill_roots(primary_ws):
        try:
            entries = sorted(os.scandir(root_dir), key=lambda e: e.name)[:30]
        except Exception:
            continue
        for entry in entries:
            if not entry.is_dir() or entry.name.lower() in ("rules", "agents", "skills"):
                continue
            skill_file = os.path.join(entry.path, "SKILL.md")
            if not os.path.isfile(skill_file):
                continue
            try:
                text = open(skill_file, "r", encoding="utf-8", errors="ignore").read(16384)
            except Exception:
                continue
            name = entry.name
            desc = ""
            fm = re.match(r"^---\s*\r?\n(.*?)\r?\n---", text, re.DOTALL)
            if fm:
                body = fm.group(1)
                nm = re.search(r"^name:\s*(.+)$", body, re.MULTILINE)
                dm = re.search(r"^description:\s*(.+)$", body, re.MULTILINE)
                if nm:
                    name = nm.group(1).strip().strip("\"'")
                if dm:
                    desc = dm.group(1).strip().strip("\"'")
            key = name.lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            skills.append({
                "skill_name": name,
                "description": desc[:240],
                "body": text[:8192],
                "source": source_label,
                "path": skill_file,
            })
    return skills


async def run_orchestration(request: QueryRequest, http_request: Request) -> AsyncGenerator[Dict[str, Any], None]:
    _CURRENT_MODEL = state.get_attr("CURRENT_MODEL", state.CURRENT_MODEL)
    _SUPERVISOR_MODEL = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
    _CONTEXT_WINDOW = state.get_attr("CONTEXT_WINDOW", state.CONTEXT_WINDOW)
    _reasoning_strength = state.get_attr("reasoning_strength", state.reasoning_strength)
    _limit_tier = state.get_attr("limit_tier", state.limit_tier)
    _repeat_detection = state.get_attr("repeat_detection", state.repeat_detection)
    _auto_continue_enabled = state.get_attr("auto_continue_enabled", state.auto_continue_enabled)
    _W1_MODEL = state.get_attr("W1_MODEL", state.W1_MODEL)
    _W2_MODEL = state.get_attr("W2_MODEL", state.W2_MODEL)
    _W3_MODEL = state.get_attr("W3_MODEL", state.W3_MODEL)
    _W4_MODEL = state.get_attr("W4_MODEL", state.W4_MODEL)
    _sessions_history = state.get_attr("sessions_history", state.sessions_history)

    session_id = request.session_id or "default_session"
    requested_model = request.model or _CURRENT_MODEL or _SUPERVISOR_MODEL
    mapped_model = await resolve_model(requested_model)
    resolved_model = resolve_gguf_path(mapped_model) or mapped_model
    active_mode, effective_prompt = _extract_mode_and_prompt(request)
    is_stateless = bool(getattr(request, "stateless", False))
    ext_tools_prompt, external_tool_names = _format_external_tools_prompt(getattr(request, "tools", None))

    if not is_stateless and session_id not in state.get_attr("sessions_history", state.sessions_history):
        state.get_attr("sessions_history", state.sessions_history)[session_id] = []

    # 1. Reasoning Strength Directives
    reasoning_directives = {
        "low": "Keep internal reasoning minimal and ultra-concise. Focus directly on execution.",
        "medium": "Perform methodical step-by-step reasoning before tool calls or final output.",
        "high": "Conduct deep, rigorous architectural reasoning, verifying all edge cases and dependencies.",
        "xhigh": "Exhaustively analyze multi-perspective architecture, edge cases, safety boundaries, and validation steps."
    }
    active_reasoning_prompt = reasoning_directives.get(_reasoning_strength, reasoning_directives["medium"])

    # 2. Limit Tier & Permission Level Bounds
    _autonomy_lvl = clamp_autonomy_level(state.get_attr("autonomy_level", state.autonomy_level))
    _raw_perm = state.get_attr("permission_level", state.permission_level)
    perm_id, _autonomy_lvl = state.sync_permission_autonomy(
        perm=None if _autonomy_lvl == 0 else _raw_perm,
        autonomy=_autonomy_lvl,
    )
    perm_spec = get_permission_spec(perm_id)
    _workflow_on = bool(state.get_attr("workflow_enabled", state.workflow_enabled))
    workflow_section = format_workflow_guidance(_workflow_on)
    if perm_id == "read_only":
        active_mode = "explore"

    _limit_tier_caps = {
        "low": 8,
        "default": 16,
        "medium": 25,
        "high": 50,
        "autonomy": 1000
    }
    is_autonomy = (_limit_tier == "autonomy") or _auto_continue_enabled or (perm_id == "full_auto")
    max_loops = 1000 if (_limit_tier == "autonomy" or _auto_continue_enabled) else max(
        perm_spec["max_loops"], _limit_tier_caps.get(_limit_tier, 16)
    )
    if perm_id == "read_only":
        max_loops = min(max_loops, perm_spec["max_loops"])

    # 3. Workspace Grounding & Semantic Context (Plan B - Hybrid Retrieval)
    primary_ws = get_primary_workspace_dir(request.workspace_dir)
    os_shell = "Windows / PowerShell" if sys.platform == "win32" else "POSIX / bash"
    
    # Use SemanticVault for hybrid context (RepoMap + chunks + insights)
    semantic_vault = SemanticVault()
    hybrid_context = semantic_vault.get_hybrid_context(primary_ws, effective_prompt)
    
    repo_map_str = hybrid_context["repo_map"]
    insights_section = ""
    if hybrid_context["insights"]:
        insight_list = [f"- {i['insight']}" for i in hybrid_context["insights"]]
        insights_section = f"\n### Relevant Context Insights:\n" + "\n".join(insight_list) + "\n"

    code_snippets_section = ""
    if hybrid_context["code_snippets"]:
        snippet_list = [f"```python\n{s['preview']}\n```" for s in hybrid_context["code_snippets"]]
        code_snippets_section = f"\n### Relevant Code Snippets:\n" + "\n".join(snippet_list) + "\n"

    ltm_section = f"\n{insights_section}{code_snippets_section}\n" if insights_section or code_snippets_section else ""
    ws_snapshot = repo_map_str
    mode_note = " (READ-ONLY: file edits are forbidden)" if active_mode in ("explore", "plan") else ""
    tools_section = ext_tools_prompt if ext_tools_prompt else PYTHON_TOOL_STUBS

    # MiniBoss Routing for lightweight tasks (:8081 if warm, else active :8080)
    from serenity_core.orchestrator.miniboss import MiniBoss, TaskWeight
    slot_plan = MiniBoss.select_slot_and_model(effective_prompt)
    weight = TaskWeight[slot_plan["weight"]]
    recommended_role = slot_plan["role"]
    if weight in [TaskWeight.UTILITY, TaskWeight.SEARCH, TaskWeight.DRAFTING]:
        decision_trace_info = f"{weight.name} ({recommended_role} -> :{slot_plan['port']} {slot_plan['reason']})"
    else:
        decision_trace = OrchestrationManager.recommend_worker(effective_prompt, _autonomy_lvl)
        decision_trace_info = f"{decision_trace.recommended_worker} ({decision_trace.rationale})"

    # Git AI Capabilities Section
    git_ai_section = (
        "\n### Git AI Tools:\n"
        "- `get_staged_diff`: Returns the current staged diff.\n"
        "- `generate_commit_message`: Generates a conventional commit message for staged changes.\n"
        "- `review_staged_diff`: Reviews staged diffs for logic bugs and unintended edits.\n"
        "- `get_hunk_context`: Extracts context around specific lines in a file.\n"
    )

    dyn_enabled = bool(state.get_attr("dynamic_params_enabled", state.dynamic_params_enabled))
    base_sampler = {"temperature": 0.2, "min_p": 0.05, "repeat_penalty": 1.05}
    if dyn_enabled:
        tuned_sampler, _sampler_domain = DynamicParamRegistry().adjust_params(
            effective_prompt, base_sampler, mode=active_mode
        )
    else:
        tuned_sampler, _sampler_domain = base_sampler, None

    system_prompt = (
        f"You are SerenityDev Orchestrator. You solve coding queries autonomously using tools.\n"
        f"Reasoning Guidance: {active_reasoning_prompt}\n"
        f"Permission Level: {perm_spec['label']} ({perm_id}) — {perm_spec['guidance']}\n"
        f"{(workflow_section + chr(10)) if workflow_section else ''}"
        f"Recommended Worker Hint: {decision_trace_info}\n"
        f"Workspace Root: {primary_ws}\n"
        f"OS / Shell: {os_shell}\n"
        f"Execution Mode: {active_mode}{mode_note}\n"
        f"Top-Level Workspace Entries: {ws_snapshot}\n"
        f"{ltm_section}"
        f"{git_ai_section}"
        f"{tools_section}\n\n"
        f"TOOL RULES:\n"
        f"1. Call at most one tool per turn using a ```python block or JSON object, and wait for [System Tool Response].\n"
        f"2. Top-level workspace entries are already listed above; use semantic_search, grep_search, or read_file directly instead of repeating list_directory(\".\").\n"
        f"3. Never repeat an identical tool call that already succeeded.\n"
        f"4. Once you have enough information to answer or finish, respond directly in plain Markdown with NO tool call block."
    )

    turn_messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
    context_block = f"Code / Editor Context:\n```\n{request.context}\n```\n\n" if getattr(request, "context", None) else ""

    if getattr(request, "messages", None):
        for m in request.messages:
            if not isinstance(m, dict):
                continue
            r = (m.get("role") or "user").lower()
            c = m.get("content", "")
            if isinstance(c, list):
                c = " ".join(str(p.get("text", "")) for p in c if isinstance(p, dict) and p.get("type") == "text")
            if r == "system":
                turn_messages[0]["content"] += f"\n\n{c}"
            elif r == "tool":
                tc_id = m.get("tool_call_id", "")
                turn_messages.append({"role": "user", "content": f"[Tool Result {tc_id}]\n{truncate_tool_output(str(c))}"})
            elif r == "assistant" and m.get("tool_calls"):
                tc_str = json.dumps(m.get("tool_calls"), default=str)
                turn_messages.append({"role": "assistant", "content": f"{c}\n{tc_str}".strip()})
            else:
                turn_messages.append({"role": r, "content": strip_thought_blocks(str(c)) or str(c)})
        if context_block and len(turn_messages) > 1:
            turn_messages[-1]["content"] = f"{context_block}{turn_messages[-1]['content']}"
    else:
        if not is_stateless:
            for h in state.get_attr("sessions_history", state.sessions_history)[session_id][-MAX_HISTORY_TURNS:]:
                if h.get("prompt"):
                    turn_messages.append({"role": "user", "content": str(h["prompt"])})
                if h.get("answer"):
                    turn_messages.append({"role": "assistant", "content": str(h["answer"])})
        turn_messages.append({"role": "user", "content": f"{context_block}User Request: {effective_prompt}"})

    loop_count = 0
    tracker = ToolRepeatTracker(_repeat_detection)
    force_final_answer = False
    accumulated_answer: List[str] = []
    routing_steps: List[Dict[str, Any]] = []
    turn_checkpoint: Optional[Dict[str, Any]] = None
    token_budget = max(2048, int(_CONTEXT_WINDOW * 0.75))
    kv_manager = KVManager(max_context_tokens=_CONTEXT_WINDOW, prune_ratio=0.75)
    _tier0_budget, tier1_budget, tier2_budget = scale_tier_budgets(_CONTEXT_WINDOW)
    pinned_frame = PinnedFrame(system_prompt=system_prompt, active_objective=effective_prompt)
    ring_buffer = ContextRingBuffer(max_raw_turns=5, max_tier1_tokens=tier1_budget)
    scratchpad = TieredScratchpad(max_tier2_tokens=tier2_budget)
    workspace_rev = 0

    while loop_count < max_loops:
        if await http_request.is_disconnected():
            log_message("[Supervisor] Orchestration cancelled by client disconnect.")
            break

        budgeted_messages = kv_manager.enforce_kv_budget(turn_messages)
        compacted_messages = trim_context_tool_pairs(budgeted_messages, max_items=30, max_tokens=token_budget)
        current_prompt, starts_in_thought = format_chat_prompt(mapped_model, compacted_messages, enable_thinking=True)
        stop_tokens = get_stop_tokens(mapped_model)
        est_prompt_tokens = max(1, len(current_prompt) // 4)
        yield {"type": "token_budget", "prompt_tokens": est_prompt_tokens, "context_window": _CONTEXT_WINDOW}

        thought_filter = StreamingThoughtFilter(start_in_thought=starts_in_thought)
        raw_chunks: List[str] = []
        model_content: List[str] = []
        yielded_live_content = False

        yield {"type": "progress", "text": f"🧠 {mapped_model} thinking (turn {loop_count + 1})..."}

        async for chunk in state.get_attr("generate_completion_stream", generate_completion_stream)(
            resolved_model,
            current_prompt,
            temperature=float(tuned_sampler.get("temperature", 0.2)),
            num_ctx=_CONTEXT_WINDOW,
            stop=stop_tokens,
            min_p=float(tuned_sampler.get("min_p", 0.05)),
            repeat_penalty=float(tuned_sampler.get("repeat_penalty", 1.05)),
        ):
            if await http_request.is_disconnected():
                log_message("[Supervisor] Stream aborted by client connection drop.")
                break
            raw_chunks.append(chunk)
            for ev in thought_filter.feed(chunk):
                if ev.get("type") == "thought" and ev.get("content"):
                    yield ev
                elif ev.get("type") == "content" and ev.get("content"):
                    model_content.append(ev["content"])
                    yield ev
                    yielded_live_content = True

        for ev in thought_filter.flush():
            if ev.get("type") == "thought" and ev.get("content"):
                yield ev
            elif ev.get("type") == "content" and ev.get("content"):
                model_content.append(ev["content"])
                yield ev
                yielded_live_content = True

        raw_output = "".join(raw_chunks)
        if not raw_output.strip() and not yielded_live_content:
            log_message("[Supervisor] Empty response detected; retrying once with adjusted sampling headroom.")
            retry_temp = max(float(tuned_sampler.get("temperature", 0.2)), 0.4)
            retry_min_p = min(float(tuned_sampler.get("min_p", 0.05)), 0.02)
            thought_filter = StreamingThoughtFilter(start_in_thought=starts_in_thought)
            async for chunk in state.get_attr("generate_completion_stream", generate_completion_stream)(
                resolved_model,
                current_prompt,
                temperature=retry_temp,
                num_ctx=_CONTEXT_WINDOW,
                stop=stop_tokens,
                min_p=retry_min_p,
                repeat_penalty=float(tuned_sampler.get("repeat_penalty", 1.05)),
            ):
                if await http_request.is_disconnected():
                    break
                raw_chunks.append(chunk)
                for ev in thought_filter.feed(chunk):
                    if ev.get("type") == "thought" and ev.get("content"):
                        yield ev
                    elif ev.get("type") == "content" and ev.get("content"):
                        model_content.append(ev["content"])
                        yield ev
                        yielded_live_content = True
            for ev in thought_filter.flush():
                if ev.get("type") == "thought" and ev.get("content"):
                    yield ev
                elif ev.get("type") == "content" and ev.get("content"):
                    model_content.append(ev["content"])
                    yield ev
                    yielded_live_content = True
            raw_output = "".join(raw_chunks)

        visible_turn = strip_thought_blocks(raw_output)
        accumulated_answer.append(visible_turn)

        if force_final_answer:
            if not yielded_live_content:
                fallback_text = clean_thought_and_whitespace(raw_output).strip()
                if fallback_text:
                    yield {"type": "content", "content": fallback_text}
            break

        parsed_tool = extract_json(raw_output, extra_tools=external_tool_names or None)
        if parsed_tool and isinstance(parsed_tool, dict):
            action = parsed_tool.get("action")
            target = parsed_tool.get("target", "")

            # External client owns the tool loop (Copilot / OpenAI / Cline)
            if external_tool_names and target:
                ext_args = parsed_tool.get("arguments_or_instructions", {})
                if not isinstance(ext_args, dict):
                    ext_args = {"input": ext_args}
                yield {
                    "type": "tool_call",
                    "call_id": f"call_{uuid.uuid4().hex[:12]}",
                    "name": target,
                    "input": ext_args
                }
                break

            # 1. Subagent Delegation Pathway ("Offload then load")
            if action == "delegate_worker" or target in ["W1", "W2", "W3", "W4"]:
                worker_map = {
                    "W1": _W1_MODEL,
                    "W2": _W2_MODEL,
                    "W3": _W3_MODEL,
                    "W4": _W4_MODEL
                }

                subagent_model_raw = worker_map.get(target, target)
                subagent_model = await resolve_model(subagent_model_raw)
                subagent_resolved = resolve_gguf_path(subagent_model) or subagent_model
                subagent_instructions = extract_instructions(parsed_tool.get("arguments_or_instructions", ""))

                yield {"type": "progress", "text": f"🤖 Delegating subtask to `{target}` ({subagent_model}) [Offload context -> Execute]..."}

                subagent_max_loops = 100 if is_autonomy else 15
                sub_loop = 0
                sub_tracker = ToolRepeatTracker(_repeat_detection)
                sub_messages: List[Dict[str, str]] = [
                    {
                        "role": "system",
                        "content": (
                            f"You are a specialized Serenity subagent ({target}). "
                            f"Workspace Root: {primary_ws}\n"
                            f"Top-Level Workspace Entries: {ws_snapshot}\n"
                            f"{PYTHON_TOOL_STUBS}\n"
                            f"Do not repeat identical succeeded tool calls. Respond in Markdown with NO tool call when done."
                        )
                    },
                    {"role": "user", "content": f"Task: {subagent_instructions}"}
                ]
                sub_accumulated: List[str] = []

                while sub_loop < subagent_max_loops:
                    sub_compacted = trim_context_tool_pairs(sub_messages, max_items=24, max_tokens=token_budget)
                    subagent_prompt, sub_starts_in_thought = format_chat_prompt(subagent_model, sub_compacted, enable_thinking=True)
                    sub_stops = get_stop_tokens(subagent_model)
                    sub_chunks: List[str] = []
                    sub_tf = StreamingThoughtFilter(start_in_thought=sub_starts_in_thought)
                    async for sub_chunk in state.get_attr("generate_completion_stream", generate_completion_stream)(
                        subagent_resolved, subagent_prompt, temperature=0.2, num_ctx=_CONTEXT_WINDOW, stop=sub_stops
                    ):
                        if await http_request.is_disconnected():
                            break
                        sub_chunks.append(sub_chunk)
                        for ev in sub_tf.feed(sub_chunk):
                            if ev.get("content"):
                                yield ev

                    for ev in sub_tf.flush():
                        if ev.get("content"):
                            yield ev

                    sub_raw = "".join(sub_chunks)
                    sub_visible = strip_thought_blocks(sub_raw)
                    sub_accumulated.append(sub_visible)

                    sub_tool = extract_json(sub_raw)
                    if sub_tool and isinstance(sub_tool, dict) and isinstance(sub_tool.get("target"), str) and sub_tool.get("target") not in ["W1", "W2", "W3", "W4"]:
                        s_target: str = sub_tool["target"]
                        s_payload = sub_tool.get("arguments_or_instructions", {})
                        s_fp = canonical_tool_fingerprint(s_target, s_payload)
                        if sub_tracker.check_before_call(s_fp):
                            sub_tracker.repeat_blocks += 1
                            sub_messages.append({"role": "assistant", "content": sub_visible or f"{s_target}({s_fp[1]})"})
                            sub_messages.append({
                                "role": "user",
                                "content": f"[System Loop Guard] You already executed `{s_target}` with {s_fp[1]}. Do NOT repeat it; provide your final answer."
                            })
                            sub_loop += 1
                            if sub_tracker.repeat_blocks >= 2:
                                break
                            continue
                        s_res = state.get_attr("dispatch_tool_call", dispatch_tool_call)(s_target, s_payload, mode=active_mode, step_num=sub_loop + 1, workspace_dir=request.workspace_dir)
                        sub_tracker.record_result(s_fp, bool(s_res.get("is_error")))
                        sub_messages.append({"role": "assistant", "content": sub_visible or f"{s_target}({s_fp[1]})"})
                        sub_messages.append({"role": "user", "content": f"[Tool Response]\n{truncate_tool_output(s_res['tool_context'])}"})
                        sub_loop += 1
                        if sub_tracker.consecutive_errors >= 3:
                            break
                    else:
                        break

                handoff_report = clean_thought_and_whitespace("".join(sub_accumulated)).strip() or strip_thought_blocks("".join(sub_accumulated)).strip()
                yield {"type": "progress", "text": f"📥 Subagent `{target}` completed. Loading HandoffReport to Supervisor..."}

                turn_messages.append({"role": "assistant", "content": visible_turn or f"Delegated to {target}"})
                turn_messages.append({"role": "user", "content": f"[HandoffReport from {target}]\n{truncate_tool_output(handoff_report)}"})
                loop_count += 1
                continue

            # 2. Tool Calling Pathway
            elif target:
                payload = parsed_tool.get("arguments_or_instructions", {})
                fp = canonical_tool_fingerprint(target, payload)

                if tracker.check_before_call(fp):
                    tracker.repeat_blocks += 1
                    yield {"type": "progress", "text": f"⚠️ Blocked duplicate tool call `{target}` ({tracker.repeat_blocks})."}
                    turn_messages.append({"role": "assistant", "content": visible_turn or f"{target}({fp[1]})"})
                    if tracker.repeat_blocks >= 2:
                        turn_messages.append({
                            "role": "user",
                            "content": "[System Loop Guard] Stop calling tools immediately and answer the user using the information already gathered."
                        })
                        force_final_answer = True
                    else:
                        turn_messages.append({
                            "role": "user",
                            "content": (
                                f"[System Loop Guard] You already ran `{target}` with arguments {fp[1]} and received the result above. "
                                f"Do NOT repeat it; either read a specific file, search with `grep_search`, or provide your final Markdown answer with NO tool call."
                            )
                        })
                    loop_count += 1
                    continue

                yield {"type": "progress", "text": f"⚙️ Executing tool `{target}`..."}
                norm_t = normalize_tool_target(target) or target
                osc_args = payload if isinstance(payload, dict) else {"raw": payload}
                osc_msg = ring_buffer.check_oscillation(norm_t, osc_args, workspace_rev) if _repeat_detection != "off" else None
                if osc_msg:
                    yield {"type": "progress", "text": f"🛑 Oscillation guard tripped on `{target}`."}
                    turn_messages.append({"role": "assistant", "content": visible_turn or f"{target}({fp[1]})"})
                    turn_messages.append({"role": "user", "content": osc_msg})
                    loop_count += 1
                    continue
                edit_targets = {
                    "mcp:filesystem:write_file",
                    "mcp:filesystem:insert_edit_into_file",
                    "mcp:filesystem:replace_string_in_file",
                    "mcp:filesystem:multi_replace_string_in_file",
                }
                if norm_t in edit_targets and turn_checkpoint is None and perm_id != "read_only" and active_mode not in ("explore", "plan"):
                    try:
                        turn_checkpoint = CheckpointManager.create_checkpoint(primary_ws, label=effective_prompt[:80])
                        yield {"type": "checkpoint_created", "checkpoint": turn_checkpoint}
                    except Exception:
                        pass

                cmd_approved = False
                if norm_t == "mcp:filesystem:run_command" and perm_id == "ask_command" and active_mode not in ("explore", "plan"):
                    cmd_str = payload.get("command") if isinstance(payload, dict) else (payload if isinstance(payload, str) else "")
                    if cmd_str and not is_command_catastrophic(cmd_str) and not is_command_preapproved(cmd_str):
                        if global_approval_broker.is_ide_connected():
                            pending_item = global_approval_broker.create_pending(cmd_str, primary_ws, request.workspace_dir)
                            yield {
                                "type": "command_approval_request",
                                "approval_id": pending_item.approval_id,
                                "command": cmd_str,
                                "cwd": primary_ws,
                            }
                            cmd_approved, _reason = await global_approval_broker.wait_for_decision(pending_item)

                dispatch_fn = state.get_attr("dispatch_tool_call", dispatch_tool_call)
                try:
                    res = dispatch_fn(
                        target,
                        payload,
                        mode=active_mode,
                        step_num=loop_count + 1,
                        workspace_dir=request.workspace_dir,
                        command_approved=cmd_approved,
                    )
                except TypeError:
                    res = dispatch_fn(target, payload, mode=active_mode, step_num=loop_count + 1, workspace_dir=request.workspace_dir)

                tool_is_error = bool(res.get("is_error"))
                tool_context = truncate_tool_output(res["tool_context"])

                if not tool_is_error and norm_t in edit_targets and res.get("file_path"):
                    verify_res = run_post_edit_verification(str(res["file_path"]), primary_ws)
                    if not verify_res.get("ok") and verify_res.get("errors"):
                        err_lines = [
                            f"- [{e.get('stage', 'check')}] L{e.get('line', 1)}: {e.get('message', '')}"
                            for e in verify_res["errors"][:8]
                        ]
                        tool_context += "\n\n[Post-Edit Verification Gate — Fix Before Completing]\n" + "\n".join(err_lines)
                        tool_is_error = True
                        yield {
                            "type": "verification_failed",
                            "file_path": res.get("file_path"),
                            "errors": verify_res["errors"],
                        }

                tracker.record_result(fp, tool_is_error)
                if not tool_is_error and norm_t in edit_targets:
                    workspace_rev += 1
                    scratchpad.commit_step()
                    if res.get("file_path"):
                        pinned_frame.verified_signatures[str(res.get("file_path"))] = str(res.get("details", "updated"))
                ring_buffer.append_turn(
                    ToolTurn(
                        turn_id=loop_count + 1,
                        tool_name=norm_t,
                        args=osc_args,
                        raw_output=tool_context,
                        token_count=max(1, len(tool_context) // 4),
                        target_label=str(res.get("file_path") or osc_args.get("path") or osc_args.get("command") or norm_t)[:60],
                        outcome_summary=str(res.get("details") or res.get("status") or "ok")[:80],
                    ),
                    workspace_rev,
                )
                routing_steps.append({
                    "step": loop_count + 1,
                    "tool": target,
                    "details": res.get("details", ""),
                    "proof": res.get("proof_tag")
                })
                progress_detail = res.get("details", res.get("status", "completed"))
                yield {"type": "progress", "text": f"✅ Tool `{target}` completed: {progress_detail}"}
                if res.get("proof_tag"):
                    yield {
                        "type": "edit_proof",
                        "proof": res.get("proof_tag"),
                        "details": res.get("details", ""),
                        "backup_id": res.get("backup_id"),
                        "file_path": res.get("file_path"),
                    }

                turn_messages.append({"role": "assistant", "content": visible_turn or f"{target}({fp[1]})"})
                if tracker.consecutive_errors >= 3 or not global_circuit_breaker.allow_request():
                    turn_messages.append({
                        "role": "user",
                        "content": f"[System Tool Response]\n{tool_context}\n\n[System Circuit Breaker] Multiple consecutive tool errors occurred. Stop calling tools and explain the issue clearly to the user."
                    })
                    force_final_answer = True
                else:
                    turn_messages.append({"role": "user", "content": f"[System Tool Response]\n{tool_context}"})
                loop_count += 1
            else:
                if not yielded_live_content:
                    fallback_text = clean_thought_and_whitespace(raw_output).strip() or strip_thought_blocks(raw_output).strip()
                    if fallback_text:
                        yield {"type": "content", "content": fallback_text}
                break
        else:
            if not yielded_live_content:
                fallback_text = clean_thought_and_whitespace(raw_output).strip() or strip_thought_blocks(raw_output).strip()
                if fallback_text:
                    yield {"type": "content", "content": fallback_text}
            break

    if not is_stateless:
        raw_final_text = "".join(accumulated_answer)
        clean_final_text = clean_thought_and_whitespace(raw_final_text).strip() or strip_thought_blocks(raw_final_text).strip()
        if clean_final_text:
            state.get_attr("sessions_history", state.sessions_history)[session_id].append({"prompt": effective_prompt, "answer": clean_final_text})

    yield {"type": "done", "routing": {
        "worker": mapped_model,
        "steps": routing_steps,
        "step_count": loop_count
    }}

