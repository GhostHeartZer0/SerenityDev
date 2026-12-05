# SerenityDev Reliability & IDE Integration Upgrade Plan

**Target Codebase:** `SerenityDev-main` (`serenitydevserver.py`, `src/extension.ts`, `start_native_mcp.py`, `src/test/`)  
**Primary Goal:** Eliminate `list_directory` infinite tool loops, make multi-step tool calling and context usage dependable across models, and deliver reliable native integration with **VS Code** and **Antigravity**.

---

## Diagnostic Summary (Audit Findings)

| Area | Location | Root Cause | Impact |
| :--- | :--- | :--- | :--- |
| Thought-block stripping | `serenitydevserver.py:4808` vs `1685` | Prompt pre-fills `<\|channel>thought\n`, so `raw_output` only has `<channel\|>`. `strip_thought_blocks()` requires the opening tag and fails to strip reasoning. | Tool parser scans internal thoughts and re-fires mentioned tools like `list_directory(".")`. |
| False-positive tool parsing | `serenitydevserver.py:2014`, `2113–2118`, `1715` | Pre-pass runs on raw text before stripping thoughts; loose regex matches tool names in prose; `normalize_tool_action()` treats any JSON with `"name"` as a tool call. | Explanations or JSON snippets (`package.json`) trigger unintended tool calls. |
| Dead loop & circuit guards | `serenitydevserver.py:4812`, `457`, `519` | `executed_calls = set()` is never read/updated; `global_circuit_breaker` and `trim_context_tool_pairs()` are never called in `run_orchestration()` or subagent loops. | Model loops identically until `max_loops` or context overflow. |
| Unbounded prompt growth | `serenitydevserver.py:4924` | Appends raw `raw_output` (with thoughts + duplicate `<turn\|>` risk) and full tool output every turn with no trimming. | Rapid context bloat, degraded reasoning, and `CONTEXT_WINDOW` errors. |
| Under-directed prompt | `serenitydevserver.py:4793–4809`, `1154–1165` | `run_orchestration()` ignores `SUPERVISOR_PROMPT`; sends 6 lines with no workspace path, no repo overview, no stop/finish rules, and missing memory tool stubs. | Model starts blind and defaults to `list_directory(".")` repeatedly. |
| Hardcoded Gemma-4 tokens | `serenitydevserver.py:4793`, `4041`, `999` | Hardcodes `<\|turn>`, `<\|think\|>`, `<\|channel>thought` for all models; `stop` has duplicate `"<turn\|>"` and omits non-Gemma stop tokens. | Corrupts prompts and stop detection on Qwen, Llama, Mistral, DeepSeek, etc. |
| VS Code LM Provider | `src/extension.ts:527`, `538–663` | Advertises `toolCalling: true` but drops `LanguageModelToolCallPart`/`ResultPart`, ignores `options.tools`, and re-appends flattened history to `'native_lm_picker'` every turn. | Native Copilot/VS Code tool calling fails; history grows quadratically. |
| `@serenity` Chat Participant | `src/extension.ts:431–506` | Never sends `context` (active file, selection, diagnostics, `request.references`); `/clear` is sent literally as prompt text. | Model cannot see what the user is editing; `/clear` does not reset session. |
| OpenAI API split-brain | `serenitydevserver.py:4028–4142` | `stream=True` bypasses orchestration/tools; `stream=False` passes Gemma-4-formatted text into `run_orchestration()`, double-wrapping `<\|turn>` tags. | Breaks OpenAI-compatible IDE clients and Antigravity tool flows. |
| Antigravity MCP & shell | `serenitydevserver.py:3628`, `3724`, `2794` | `notifications/roots/list_changed` only logs without saving roots; `workspace_dir` missing from MCP tool schemas; `run_command` hardcodes `powershell -NoProfile -Command "{command}"`. | MCP operates in wrong directory; commands with quotes/`$` or on Linux/macOS break. |
| Streaming & timeouts | `serenitydevserver.py:4827–4835`, `1124` | `run_orchestration()` buffers `model_content` until turn end; `httpx.AsyncClient(timeout=60)` aborts long `llama-server` generations. | UI feels stalled and long coding turns time out mid-stream. |

---

## Phase 1 — Eliminate Infinite Tool Loops & Harden Parsing

**Goal:** Guarantee that a model can never loop endlessly on `list_directory` (or any other tool) and that reasoning text or JSON examples are never mistaken for tool calls.

- [x] **1.1 Fix `strip_thought_blocks()` for pre-filled thought channels** (`serenitydevserver.py:1678–1698`)
  - Handle outputs that begin *inside* a thought block (i.e., `raw_output` contains `<channel|>` or `</think>` or `</thought>` without a preceding opening tag) by stripping everything up to and including the closing tag.
  - Keep a separate helper `extract_thought_and_visible(text)` so thought text can be logged or streamed to a collapsible thinking UI without ever reaching the tool parser.
- [x] **1.2 Lock down `extract_json()` and `normalize_tool_action()`** (`serenitydevserver.py:1707–1738`, `2006–2190`)
  - Always strip thought blocks **first** before running *any* JSON, XML, native `<|tool_call>`, or Python PTC extraction (remove the raw-text pre-pass at `lines 2013–2023`).
  - Remove the overly broad prose regex fallback (`lines 2113–2118`) or restrict it strictly to standalone lines/fenced blocks so mentioning `list_directory(".")` in an explanation never triggers execution.
  - In `normalize_tool_action()`, require `tool_name` to match a registered tool allowlist (built-in tools, `mcp:*`, or `W1`–`W4`) so arbitrary JSON containing `"name"` (like `package.json`) is ignored.
- [x] **1.3 Wire real Loop / Repeat Detection & `CircuitBreaker`** (`serenitydevserver.py:457`, `4811–4926`, `4870–4898`)
  - Implement canonical call fingerprinting: `(normalized_tool_name, canonical_json_args)` tracked per turn in both `run_orchestration()` and the subagent loop.
  - Add configurable `repeat_detection` mode (`"hyper" | "lazy" | "off"`, matching `TODO.txt`) via `/api/config`:
    - `hyper`: block on 2nd identical call (1 repeat).
    - `lazy` (default): allow 1 retry on error, block on 2nd identical successful call or 3rd consecutive call to the same tool with same args.
    - `off`: log warning only, rely on `max_loops` and `CircuitBreaker`.
  - When a repeat is intercepted, do **not** re-execute the tool—inject a clear corrective system message: *"You already ran `list_directory(".")` and received the result above. Do not repeat it; either read a specific file, search with `grep_search`, or provide your final answer."*
  - Wire `global_circuit_breaker` to halt after N consecutive tool errors (e.g., 3) and force a final explanatory response.
- [x] **1.4 Wire structured turn history & `trim_context_tool_pairs()`** (`serenitydevserver.py:519–530`, `4816–4925`)
  - Replace raw string concatenation (`current_prompt += ...`) with a structured `messages: List[Dict[str, str]]` list rendered per turn.
  - Strip thought blocks from prior assistant turns before appending to `messages` (preserving only the clean tool call + tool result).
  - Cap individual tool outputs (`list_directory`, `read_file`, `grep_search`, `run_command`) to a token-safe budget (e.g., 6,000–8,000 chars with explicit truncation markers) and run `trim_context_tool_pairs()` whenever estimated tokens exceed 75% of `CONTEXT_WINDOW`.

**Phase 1 Exit Criteria:**
- Replaying a Gemma-4 output with pre-filled `<|channel>thought` mentioning `list_directory(".")` inside reasoning does **not** invoke `list_directory`.
- A model attempting `list_directory(".")` twice in a row receives the corrective directive and moves on or concludes.

---

## Phase 2 — Better Direction, Workspace Grounding & Multi-Model Framing

**Goal:** Port the tool-calling discipline from SerenityPC into SerenityDev so the model immediately knows its environment, available tools, and exact stop conditions.

- [x] **2.1 Replace the 6-line inline prompt with a structured Orchestrator Prompt** (`serenitydevserver.py:1154–1198`, `4793–4809`)
  - Inject live workspace grounding at turn 0:
    - Resolved `workspace_dir` absolute path and OS/shell type (`Windows/PowerShell` vs `Linux/bash`).
    - Compact shallow directory snapshot (top-level entries, excluding `.git`, `node_modules`, `.venv`, `dist`, `build`, `__pycache__`) so the model rarely needs an initial `list_directory(".")` at all.
    - Active editor context (`file path`, `language`, `selection`, `diagnostics`) when provided by VS Code or Antigravity.
  - Include explicit behavioral directives:
    - *One tool call per turn (or structured batch if supported); wait for tool output before assuming results.*
    - *Use `grep_search` to locate symbols/files instead of recursively calling `list_directory`.*
    - *Once you have enough information to answer or complete the edit, respond directly in plain Markdown with NO tool call block.*
    - *Never repeat a tool call with identical arguments if it already succeeded.*
  - Complete `PYTHON_TOOL_STUBS` so all dispatched tools—including `store_memory`, `query_memory`, `update_memory`, `delete_memory`—are documented with exact parameter names and defaults.
- [x] **2.2 Model-aware chat template & stop-token resolver** (`serenitydevserver.py:997–1000`, `4035–4043`, `4793`)
  - Add `format_chat_prompt(model_name, messages, enable_thinking)` and `get_stop_tokens(model_name)` supporting:
    - **Gemma-4**: `<|turn>system ... <turn|>`, `<|turn>model\n<|channel>thought\n`, stops `["<turn|>", "<eos>"]`.
    - **Gemma-2 / Gemma-3**: `<start_of_turn>user ... <end_of_turn>`, stops `["<end_of_turn>", "<eos>"]`.
    - **Qwen / ChatML / DeepSeek**: `<|im_start|>system ... <|im_end|>`, stops `["<|im_end|>", "<|endoftext|>"]`.
    - **Llama-3 / 3.1 / 3.2 / 3.3**: `<|start_header_id|> ... <|eot_id|>`, stops `["<|eot_id|>", "<|eom_id|>"]`.
  - Prefer `llama-server`'s `/v1/chat/completions` (which reads the GGUF's native Jinja template automatically) when available, falling back to `format_chat_prompt()` for raw `/completion` or direct `llama-cpp-python`.
- [x] **2.3 Clean up `SUPERVISOR_PROMPT` & Worker Roles** (`serenitydevserver.py:1167–1198`)
  - Remove hardcoded stale model filenames in `SUPERVISOR_PROMPT`; dynamically populate active roles (`Agent`, `W1`–`W4`) from `serenity_config.json` / scanned models.
  - Ensure `Agent` role is default for direct user queries and `Worker` delegation only triggers when explicitly configured and enabled.

**Phase 2 Exit Criteria:**
- Asking *"what files are in this repo and where is the main entry point?"* succeeds in 0–1 tool calls with zero redundant `list_directory` loops across both Gemma-4 and Qwen/Llama GGUFs.

---

## Phase 3 — Native VS Code & Antigravity Integration Overhaul

**Goal:** Make SerenityDev a first-class citizen in VS Code (Chat Participant + Language Model Provider) and Antigravity (MCP + OpenAI-compatible endpoints).

- [x] **3.1 Fix VS Code `provideLanguageModelChatResponse()`** (`src/extension.ts:538–663`)
  - Parse all `LanguageModelChatRequestMessage` content parts—including `LanguageModelTextPart`, `LanguageModelToolCallPart`, and `LanguageModelToolResultPart`—into structured `messages` instead of flattening to one string.
  - Pass `options.tools` to the backend and emit native `vscode.LanguageModelToolCallPart` when the model invokes a VS Code-provided tool (instead of running SerenityDev's internal loop blindly when Copilot/VS Code owns the tool loop).
  - Stop sending `session_id: 'native_lm_picker'` to a stateful `sessions_history` endpoint when VS Code already passes the full `messages` array on every request (mark request `stateless: true` to eliminate quadratic history bloat).
- [x] **3.2 Enrich `@serenity` Chat Participant & Fix Slash Commands** (`src/extension.ts:431–506`)
  - Collect and attach editor context in `postData.context`:
    - Active file relative path + language ID + selected text (or surrounding window around cursor).
    - Attached `request.references` (files/symbols referenced via `#file` / `#selection` in VS Code Chat).
    - Active editor diagnostics (errors/warnings from `vscode.languages.getDiagnostics()`).
  - Handle `/clear` directly in `extension.ts` by calling `DELETE /api/session/native_chat` and confirming in chat (do not forward `"/clear"` to the LLM).
  - Pass explicit `mode` (`"agent"`, `"plan"`, `"explore"`, `"ask"`) based on `request.command` instead of relying on prompt text prefixes.
- [x] **3.3 Unify OpenAI `/v1/chat/completions` & Add Native `tools` Support** (`serenitydevserver.py:4021–4143`)
  - Extend `OpenAIChatCompletionRequest` to accept `tools`, `tool_choice`, `stop`, `top_p`, `min_p`, `repeat_penalty`, and `workspace_dir`.
  - Fix the `stream=False` double-wrapping bug (`line 4114`) so it never feeds pre-formatted `<|turn>` tags into `run_orchestration()`.
  - When `tools` are supplied by an external client (Antigravity, Cline, Continue), return OpenAI-standard `tool_calls` (both streaming deltas and non-streaming) instead of intercepting tools server-side.
- [x] **3.4 Fix Antigravity MCP Workspace Roots & `run_command`** (`serenitydevserver.py:2485–2646`, `2794`, `3626–3780`)
  - Track active client workspace roots when `initialize` (`params.rootUri` / `roots`) or `notifications/roots/list_changed` arrives, and add an optional `workspace_dir` parameter to filesystem/shell entries in `MCP_TOOLS_DEFINITIONS`.
  - Fix `run_command` (`line 2794`):
    - On Windows: pass command safely via `["powershell", "-NoProfile", "-EncodedCommand", base64_utf16le]` (or `subprocess.run(command, shell=True)` with validated cwd) so embedded quotes and `$` variables never break.
    - On Linux/macOS: run via `["/bin/bash", "-lc", command]`.
  - Add a `get_workspace_overview` or enhance `list_directory` with optional `depth` and automatic `.gitignore` / noise-dir filtering (`.git`, `node_modules`, `.venv`, `dist`, `out`).

**Phase 3 Exit Criteria:**
- In VS Code, `@serenity` sees the active file/selection without needing `read_file` first, `/clear` resets history cleanly, and Copilot/LM Picker tool calls round-trip via `LanguageModelToolCallPart`.
- In Antigravity, MCP tools operate in the active Antigravity project root (not SerenityDev's launch folder) and `run_command` handles quoted arguments cleanly.

---

## Phase 4 — Real-Time Streaming, Timeouts & Subagent Stability

- [x] **4.1 Stream visible tokens live during `run_orchestration()`** (`serenitydevserver.py:4821–4845`)
  - Use a small lookahead buffer in `StreamingThoughtFilter` to detect tool-call prefixes (` ```python`, ` ```json`, `<tool_call>`, `<|tool_call>`); stream normal prose immediately instead of waiting for the entire turn to finish.
- [x] **4.2 Fix `llama-server` HTTP timeouts & cancellation** (`serenitydevserver.py:1124`)
  - Replace `httpx.AsyncClient(timeout=60)` with `httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)` so long reasoning/coding streams never drop at 60s, while still honoring client disconnect cancellation.
- [x] **4.3 Harden subagent delegation loop** (`serenitydevserver.py:4850–4905`)
  - Resolve GGUF path with `resolve_gguf_path(subagent_model) or subagent_model` before calling `generate_completion_stream`.
  - Share the same loop-detection, context-trimming, and model-aware prompt formatter with subagents.
- [x] **4.4 Fix VS Code extension icon packaging** (`package.json`, `.vscodeignore`)
  - Verify `icon` path in `package.json` and activity bar SVG/PNG asset inclusion in `.vscodeignore` so the sidebar icon renders reliably in both VS Code and Antigravity.

---

## Phase 5 — Automated Verification & Regression Suite

- [x] **5.1 Add targeted unit tests in `src/test/`**:
  - `test_thought_and_tool_parsing.py`: pre-filled `<|channel>thought` stripping, prose mentions of `list_directory(".")`, JSON with `"name"` key (`package.json`), valid Python PTC & native `<|tool_call>`.
  - `test_loop_breaker.py`: `hyper` / `lazy` / `off` repeat interception, corrective feedback injection, `CircuitBreaker` trip after consecutive errors, `trim_context_tool_pairs()` budget enforcement.
  - `test_openai_and_mcp.py`: `/v1/chat/completions` `stream=False` (no double `<|turn>` wrapping), `tools`/`tool_calls` formatting, MCP `roots` resolution, and `run_command` quoting safety.
- [ ] **5.2 End-to-end IDE smoke tests** (tracked as `[HUMAN VERIFICATION]` in `TODO.txt`):
  - VS Code `@serenity` with `#file` reference + `/clear`.
  - VS Code LM Picker multi-turn conversation (verify prompt token count stays linear, not quadratic).
  - Antigravity MCP `tools/list`, `resources/read` (`workspace://files`, `workspace://git_status`), and `tools/call` (`grep_search`, `read_file`, `replace_string_in_file`).
