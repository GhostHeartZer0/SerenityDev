# SerenityIDE Master Architecture & Implementation Plan

**Target:** Standalone, Copilot-free, local-LLM-first IDE forked from **VSCodium / Code - OSS**, powered by a modularized **SerenityCore** backend (`SerenityDev` v1.7.0 + **SerenityPC / Environment M** subsystems).  
**Primary Hardware Baseline:** Intel i7-12700KF, NVIDIA RTX 3050 (6 GB VRAM), 32 GB RAM, `S:\LLM` model store — with graceful fallback for CPU-only / low-VRAM rigs (matching SerenityPC Legacy).

---

## 1. Strategic Architecture: Why This Stack

Building a custom VS Code fork eliminates the friction of fighting VS Code's Copilot-centric APIs, extension host limits, and multi-IDE drift (VS Code vs. Antigravity vs. JetBrains) while preserving the editor ergonomics and extension ecosystem.

| Layer | Foundation | Role in SerenityIDE |
| :--- | :--- | :--- |
| **Editor Shell** | [VSCodium](https://vscodium.com/) build pipeline (Code - OSS 1.143+) | Pre-stripped of Microsoft branding, telemetry, and proprietary `product.json` bindings; defaults to **Open VSX**. |
| **Native AI UI Patterns** | [Void Editor](https://github.com/voideditor/void) (archived Apache-2.0 reference) | Code-level reference for `src/vs/workbench/contrib/serenity/` native React panes, inline `Ctrl+K` diffs, and workbench service wiring. |
| **Backend Daemon (`SerenityCore`)** | Refactored `serenitydevserver.py` (v1.7.0) | Managed Electron sidecar handling orchestration, MCP 2024–2026 server, tool execution, memory, and OpenAI-compatible APIs. |
| **Inference Pool** | Out-of-process `llama-server` (`Environment M` fork) | Process-isolated GGUF inference supporting `turbo*_tcq` KV cache, flash attention gating, and safe crash recovery. |
| **Shared Ecosystem** | **SerenityPC (`Environment M`)** `System/` modules | Shared `S:\LLM` model registry, `serenity_config.json`, `SemanticVault`, `HardwareProfile`, `KVManager`, `network_guard`, and color themes. |

### Stripping Copilot & Telemetry Completely
1. **`product.json` Scrub**: Remove `defaultChatAgent`, `chatParticipantRegistry`, Copilot extension recommendations, experiment endpoints, and all Microsoft telemetry keys; configure `extensionsGallery` for Open VSX.
2. **Workbench Patch**: Default `chat.disableAIFeatures` and strip Copilot title-bar upsells (`chatSetup.ts`) so no GitHub login prompts or Copilot icons ever render.
3. **Open-Source Extension Defaults**: Because Microsoft-proprietary extensions (Pylance, Remote SSH, C# DevKit) are license-locked to official VS Code, ship a curated Open VSX starter pack: `basedpyright`, `ruff`, `clangd`, `open-remote-ssh`, and `rust-analyzer`.

---

## 2. Phase 0: Pre-Fork Remediation (`SerenityDev.zip` Audit Fixes)

Before embedding `SerenityDev` into the fork, resolve the concrete defects identified in the v1.7.0 audit:

| Severity | Finding | Location | Required Fix |
| :--- | :--- | :--- | :--- |
| **Critical** | In-process `llama-cpp-python` crashes entire FastAPI server (`GGML_ASSERT(n_inputs < GGML_SCHED_MAX_SPLIT_INPUTS)` on Gemma-4 partial offload 16/42 layers). | `server_stdout.log`, `serenitydevserver.py:983–1022` | Move all inference out-of-process to `llama-server` subprocesses with a health watchdog and automatic safe-parameter fallback. |
| **Critical** | `start_llama_server()` hardcodes `"-fa", "on"` even when `offload_kqv=False` (inconsistent with `get_llama_model()`). | `serenitydevserver.py:849` | Gate `-fa on` on `offload_kqv` (pass `-fa off` when KV cache is pinned to RAM). |
| **High** | FIM prompt hardcodes CodeLlama tags (`<pre><suf><mid>`) while config uses `codegemma-2b-f16`; `extension.ts` fires `/fim` on every keystroke with no debounce and sends the entire file; `/fim` unloads the active chat model. | `serenitydevserver.py:5747–5788`, `src/extension.ts:854–879` | Add model-aware FIM templates (`codegemma`, `qwen2.5-coder`, `starcoder`, `codellama`), 300 ms debounce, bounded cursor window (150 lines up / 50 down), and dual-slot or VRAM-gated FIM scheduling. |
| **High** | Private keys (`cert.key`, `rootCA.key`) and `server_stdout.log` (containing a live `?token=...` query string) are bundled inside `SerenityDev.zip`. | Archive root | Rotate keys and MCP tokens; add `*.key`, `*.pem`, `*.log` to `.gitignore` and build-packaging ignore lists; redact query tokens in access logs. |
| **Medium** | `CORSMiddleware` mixes `allow_origins=["*"]` with `allow_credentials=True`; `PQCEnforcementMiddleware` is bypassed if signature headers are omitted. | `serenitydevserver.py:1539–1564` | Restrict CORS to `vscode-webview://`, `http://localhost:*`, `http://127.0.0.1:*`; enforce Bearer or PQC auth consistently on non-localhost or sensitive routes. |
| **Medium** | `WorkspaceQueue` (`global_workspace_queue`) is unwired from `/ask_stream`, `/v1/chat/completions`, and `/fim`; 7,090-line monolith with hardcoded personal paths (`L830–831`, `L854–855`). | `serenitydevserver.py:491–561`, `L830–855` | Split into `serenity_core/` modules (`api/`, `inference/`, `orchestrator/`, `tools/`, `mcp/`, `security/`); wire per-workspace queue buckets; move all binary/template paths to config. |

---

## 3. SerenityPC (`Environment M`) Interface & Code Porting Blueprint

SerenityPC already solves hard local-AI UX and systems problems. Reuse its proven patterns rather than reinventing them in the IDE.

### Interface & UX Ideas to Port from SerenityPC
- **Signature Color Themes (`serenity_resources.py`)**: Ship SerenityPC's custom dark palettes as built-in VS Code Color Themes—**Apex** (`#1b1b1f` / `#ff6a00` amber), **Obsidian Dark** (`#0e0d13` / `#6D00FF`), **Crystal Cavern** (`#090414` / `#00e5ff`), **Matrix**, **Cecilia** (`#02140e` / `#00ff66`), **Goth**, **Natural**, and **Persona**—so the IDE feels unmistakably part of the Serenity suite.
- **Collapsible `ThinkingDisplay` Stream**: Port SerenityPC's live reasoning drawer into the IDE chat view, showing thought tokens (`<|channel>thought`) cleanly separated from visible Markdown and tool calls with token-rate (`tok/s`) and elapsed time badges.
- **Quick Settings & Hardware Auto-Detect (`System/settings_ui.py`)**: Mirror SerenityPC's Quick Settings bar in the IDE sidebar/status bar: instant toggles for **Model Role**, **Reasoning Depth (High/Low)**, **Autonomy Level (0–7)**, **Context Window**, **GPU Layers**, **KV Cache (K/V)**, **Repeat Detection**, and one-click **Auto-Detect Hardware**.
- **Localized Cache & Smart App Control Hygiene (`main.py:setup_localized_environment`)**: Route `.tmp`, `.cache/cuda`, `.cache/triton`, and `.cache/pycache` into the IDE's local writable data folder so Windows Smart App Control and portable installs work cleanly.

### Code & Backend Subsystems to Share / Port from SerenityPC
- **`System/serenity_utils.py`**: `HardwareProfile`, `SystemMonitor` (live CPU/RAM/NVML VRAM telemetry), `patch_gguf_architecture` (GGUF pre-tokenizer auto-healing), `enable_fault_debugging` (`faulthandler`), and `log_uncaught_exception`.
- **`System/kv_manager.py` & `System/tri_attention_core.py`**: `KVManager`, `TurboQuantCache`, and `TurboVecIndex` for VRAM-efficient KV compression and fast local vector lookup.
- **`System/semantic_vault.py`**: Workspace-indexed `SemanticVault` exposed as an MCP resource/tool so the coding agent retrieves relevant files/functions semantically instead of burning context on repeated `list_directory` calls.
- **`System/orchestration_manager.py` & `System/tool_registry.py`**: Port SerenityPC's subagent delegation (`OrchestrationManager`), autonomy levels (`0–7`), `Deep Cook` multi-cycle planning phases, `GemmaToolRegistry`, and `DynamicParamRegistry` (auto-adjusting temperature/min_p per task type: coding, planning, FIM, analysis).
- **`System/network_guard.py`**: Hard **Offline / Air-Gap Mode** toggle that blocks outbound internet calls across the backend while keeping `127.0.0.1` inference and MCP operational.
- **`System/stt_manager.py`** *(optional phase)*: Local voice-to-prompt input button in the chat box for hands-free coding prompts.

---

## 4. Comprehensive Error Detection, Diagnostics & Self-Healing Architecture

Error detection must span four distinct layers—code/compiler, inference/hardware, agent/tool loop, and daemon/build health—so failures are caught early, surfaced clearly in the UI, and auto-recovered wherever safe.

### Layer 1: Live Code, LSP & Build Error Detection (IDE -> Agent)
1. **Continuous LSP Diagnostics Feed**: Subscribe to `vscode.languages.onDidChangeDiagnostics` in the workbench contrib. Maintain a live error/warning index per open file and workspace, exposed as:
   - An automatic context block attached to chat/edit prompts (`Active Errors in File`).
   - An MCP resource (`workspace://diagnostics`) and tool (`get_diagnostics(path?, severity?)`).
2. **Post-Edit Verification Gate**: Whenever the agent modifies a file (`write_file`, `replace_string_in_file`), automatically run a fast verification pass before completing the turn:
   - **Stage A (Immediate, <1s)**: Query LSP diagnostics on the edited file for newly introduced syntax/type errors.
   - **Stage B (Configurable per workspace)**: Run fast linter/typecheck (`ruff`, `basedpyright`, `tsc --noEmit`, `cargo check`) or targeted unit tests (`pytest -q`).
   - If new errors appear, inject the exact file, line, column, and error message back into the agent loop (capped by `CircuitBreaker`) so the model self-corrects before handing control back.
3. **Terminal Error Scraper & One-Click Fix**: Hook VS Code's `window.onDidEndTerminalShellExecution` (Shell Integration API). When a command exits non-zero, parse stack traces / compiler errors (`file:line:col`) and render a subtle **"Fix with Serenity"** inline action in the terminal gutter.

### Layer 2: Inference & Hardware Fault Detection (`llama-server` Watchdog)
1. **Out-of-Process Crash Isolation**: Every `llama-server` process runs as a monitored child with stdout/stderr ring buffers and a 5-second `/health` heartbeat.
2. **Signature-Based Fault Classifier**: Parse `llama-server` stderr in real time for known failure signatures and trigger deterministic recovery:
   - **`GGML_ASSERT` / `GGML_SCHED_MAX_SPLIT_INPUTS`**: Automatically retry with `offload_kqv=False`, `-fa off`, and stepped-down `n_gpu_layers` (or full CPU fallback), logging the exact working profile to a per-model compatibility cache.
   - **`CUDA out of memory` / `cudaMalloc failed`**: Flush KV cache, halve `n_ctx` (down to 4096 floor) or reduce `n_gpu_layers` by 25%, and alert the user in the VRAM status bar.
   - **Stalled / Hung Stream**: Distinguish prefill time from generation stalls; abort and recycle the slot if zero tokens arrive for >90s post-prefill, while honoring user Cancel immediately.
   - **Bad / Missing GGUF Pre-Tokenizer**: Run `patch_gguf_architecture` check from SerenityPC before spawning `llama-server`.
3. **Python Daemon Fault Handling**: Enable `faulthandler` (`enable_fault_debugging`) and structured JSON crash dumps in `.serenity_logs/` with automatic zombie `llama-server.exe` reaping on both startup and unclean exit.

### Layer 3: Agent & Tool-Calling Error Detection
1. **Loop & Repeat Guard**: Keep v1.7.0's `ToolRepeatTracker` (`hyper` / `lazy` / `off`) with canonical fingerprinting and corrective system feedback.
2. **Circuit Breaker**: Trip `CircuitBreaker` after 3 consecutive tool or verification errors, stopping runaway token burn and presenting a structured diagnostic summary to the user.
3. **Output & Tag Integrity Checks**:
   - Validate all tool calls against `GemmaToolRegistry` schemas before dispatch; return precise parameter-mismatch feedback instead of crashing.
   - Detect **empty / skipped responses** (known Gemma-4 sampling edge case tracked in `TODO.txt`) and automatically retry once with adjusted sampling headroom (`min_p`, `temperature`).
   - Detect leaked thought tags (`<|channel>thought`, `<channel|>`, `<turn|>`) in visible output and log parser telemetry so template regressions are caught immediately.

### Layer 4: Security, Port & Regression Checks
- **Port & Conflict Detection**: Probe `8002` (SerenityCore), `8080` (Primary LLM), `8081` (FIM/Embed), and `8089` (CA server) on startup; dynamically rebind or prompt if occupied by a non-Serenity process.
- **Secret & Artifact Hygiene**: Run `pre_commit_secret_check.py` automatically in CI/packaging to block `.key`, `.pem`, `.log`, or unencrypted API tokens from ever entering a release bundle.
- **`Wringer` Eval Gate**: Wire `Wringer` (Levels 1–7) plus unit tests (`test_thought_and_tool_parsing.py`, `test_loop_breaker.py`, `test_openai_and_mcp.py`, plus new git/FIM/diagnostics suites) as the release gate for backend changes.

---

## 5. Missing Features Plan (Gap Analysis for a Complete AI IDE)

Compared to a full local AI IDE, `SerenityDev` v1.7.0 is missing several core capabilities. Each is scoped below for native implementation in `SerenityIDE`:

| Category | Missing Feature | Planned Native Implementation |
| :--- | :--- | :--- |
| **Editing UX** | Inline Edit (`Ctrl+K`) & Native Diff Review | Promote `keepEdit`/`revertEdit` from markdown links to VS Code's native `DiffEditor` and inline green/red hunk decorations with Accept/Reject code lenses and keyboard shortcuts. |
| **Safety & Rollback** | Multi-File Checkpoints | Auto-create a lightweight shadow Git commit/stash snapshot before every multi-file agent run so the user can roll back an entire turn in one click. |
| **Terminal Control** | Interactive Command Approval | Replace silent blacklist rejection in `is_command_allowed()` with an interactive modal (**Run Once / Always Allow Pattern / Deny**) respecting SerenityPC autonomy levels (`0–7`). |
| **Codebase Context** | Repo-Wide Symbol & Semantic Index | Combine Tree-sitter AST symbol extraction (repo map) with SerenityPC's `SemanticVault` / `TurboVecIndex` for fast local RAG; add `@file`, `@folder`, `@symbol`, `@problems`, `@git`, `@terminal` context pills. |
| **Context Visibility** | Live Token & Context Budget Meter | Show exact `prompt_tokens / n_ctx` bar in the chat input box with one-click **Compact History** (`trim_context_tool_pairs`) and **Purge Session**. |
| **Model Management** | Multi-Slot Pool & GGUF Inspector | Support Primary (`:8080`) + FIM/Embed (`:8081`) slots with automatic VRAM arbitration (auto-pause FIM when a heavy model saturates 6 GB VRAM); display GGUF quant, MoE active/total experts, and train context limit in the Model Picker. |
| **Dynamic Sampling** | Auto-Parameter Adjustment | Port SerenityPC's `DynamicParamRegistry` so temperature, `min_p`, `top_p`, and `repeat_penalty` auto-tune per task (Coding vs. FIM vs. Planning vs. Chat) without overwriting user base defaults. |
| **Git Workflows** | Native Git AI Actions | Built-in **Generate Commit Message** (SCM title bar), **Review Staged Diff**, **Explain Blame/History**, and **Resolve Merge Conflict** actions. |
| **Extensibility** | Dynamic Tool Authoring (`TODO.txt`) | Sandboxed tool-drafting flow where Supervisor/Orchestrator can propose a new workspace tool, open it in a Diff Editor for mandatory user review, and register it only after explicit approval. |
| **Privacy** | Air-Gap / Offline Toggle | Status-bar button wired to `network_guard` that hard-blocks outbound network calls from the backend and extensions. |

---

## 6. Phased Implementation Roadmap

### Phase 0 — Stabilize & Modularize `SerenityCore` (1–2 Weeks)
- [x] Split `serenitydevserver.py` (7,090 lines) into `serenity_core/` (`api/`, `inference/`, `orchestrator/`, `tools/`, `mcp/`, `security/`).
- [x] Replace in-process `llama_cpp` execution with out-of-process `llama-server` process manager + health/stderr fault watchdog (eliminating `GGML_ASSERT` daemon crashes).
- [x] Fix `start_llama_server()` `-fa` gating when `offload_kqv=False`.
- [x] Fix FIM prompt templates per model family (`codegemma`, `qwen2.5-coder`, `starcoder`, `codellama`) — implemented in `format_fim_prompt()` alongside 300 ms debounce + 150-up/50-down bounded cursor window + VRAM non-eviction guard.
- [x] Wire `WorkspaceQueue` across `/ask_stream`, `/v1/chat/completions`, and `/fim`.
- [x] Rotate leaked `cert.key`, `rootCA.key`, and MCP token; tighten CORS and `PQCEnforcementMiddleware`; remove hardcoded machine paths.

### Phase 1 — VSCodium Fork Bootstrap & Copilot Removal (1–2 Weeks)
- [x] Fork VSCodium build scripts and pin to current stable Code - OSS release.
- [x] Configure `product.json` branding (`SerenityIDE`), Open VSX gallery, zero telemetry, and zero Copilot hooks.
- [x] Bundle `SerenityDev` extension natively under `extensions/serenity-dev/` (zero VSIX installation required).
- [x] Package SerenityPC color themes (`Apex`, `Obsidian Dark`, `Crystal Cavern`, `Cecilia`, `Matrix`) as built-in themes.
- [x] Verify clean Windows x64 build and startup on the i7-12700KF / RTX 3050 6 GB workstation.

### Phase 2 — Electron Sidecar Lifecycle & Dual-Slot Inference (2 Weeks)
- [x] Spawn and manage `SerenityCore` directly from the IDE's Electron main process (clean shutdown, port probing, zombie `llama-server.exe` cleanup, localized `.cache`/`.tmp` paths via `ide_build/serenity_main.mjs`).
- [x] Implement dual-slot `llama-server` management (`:8080` Primary, `:8081` FIM/Embeddings) with automatic VRAM arbitration via NVML.
- [x] Add live **Status Bar Telemetry** (Active Model, VRAM Used/Free, `n_ctx`, K/V quant, Offline Mode indicator, one-click Unload VRAM).
- [x] Integrate `HardwareProfile` + `run_auto_detect` and `patch_gguf_architecture` from SerenityPC.

### Phase 3 — Native Workbench UI, Diffs & Error Detection Loop (2–3 Weeks)
- [x] Build `src/workbench/` native extension suite + sidebar (Chat + collapsible `ThinkingDisplay` + live token budget meter + `@` context pills).
- [x] Implement native `Ctrl+K` Inline Edit, `DiffEditor` review, inline hunk Accept/Reject CodeLens, and pre-edit Git checkpoints.
- [x] Wire **Layer 1 Error Detection**: live LSP `onDidChangeDiagnostics` feed, post-edit verification gate (LSP + syntax/ruff), and terminal non-zero exit **"Fix with Serenity"** action.
- [x] Replace silent command blocking with interactive **Terminal Command Approval** modal tied to **Permission Levels** (`Read-Only`, `Edit`, `Ask-Command`, `Full-Auto`) + optional **5-Stage Workflow** (`Analyze/Plan -> Review/Refine -> Execute -> Verify -> Test/Doc`).
- [x] Build the dedicated **Local AI Settings** page (Role Matrix: `Agent`, `Supervisor High/Low`, `W1–W4`, `FIM`; GGUF inspector; KV-cache controls; `repeat_detection` & `CircuitBreaker` settings).

### Phase 4 — Serenity Ecosystem & Advanced Capabilities (2–3 Weeks)
- [x] Sync `S:\LLM` model registry (`models_dirs.json`) and `serenity_config.json` schema with **SerenityPC** and **Environment M**.
- [x] Wire `SemanticVault` + `TurboVecIndex` + Tree-sitter AST repo map for local semantic code retrieval.
- [x] Add native Git AI workflows (commit messages, staged diff review, conflict resolution) and `MiniBoss` lightweight orchestrator routing.
- [x] Implement sandboxed **Dynamic Tool Authoring** with mandatory user diff approval.
- [x] Run full `Wringer` (Levels 1–7) and end-to-end IDE regression suite (chat, FIM, multi-file edit + rollback, crash recovery, air-gap mode).

## Addon: Deterministic Tiered Working Memory & Context Ring-Buffer *(Implemented in `serenity_core/context/ring_buffer.py` + `--cache-reuse 256`)*

### 1. Objective
Eliminate the latency and bandwidth bottleneck of LLM-summarized 75% (60k/80k) context compaction by replacing linear chat-history compression with a deterministic, OS-style virtual memory layout. Zero inference tokens are spent summarizing stale file reads or tool outputs.

### 2. 80k Token Budget Allocation

| Tier | Allocation | Persistence Policy | Contents |
| :--- | :--- | :--- | :--- |
| **Tier 0: Pinned Frame** | `0 – 8,000` | Prefix-pinned (`--cache-reuse`); mutated only via structured diffs | System prompt, active task objective, verified file ASTs/signatures, `shadow_wizard` subagent state |
| **Tier 1: Tool Ring-Buffer** | `8,000 – 48,000` | FIFO; last `N` (3–5) turns kept verbatim, older turns deterministically collapsed to 1-line receipts | Raw `view_range`, `grep`, pytest tracebacks, and collapsed historical receipts |
| **Tier 2: Ephemeral Scratchpad** | `48,000 – 80,000` | Cleared on task-step commit | Active multi-file diffs, `Deep Cook` verification passes, and `E4B` MCP subagent JSON briefs |

---

### 3. Context Manager Schema (`serenity_core/context/ring_buffer.py`)

```python
from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolReceipt:
    """Deterministic 1-line summary replacing evicted raw tool payloads."""
    turn_id: int
    tool_name: str
    target: str
    outcome: str

    def render(self) -> str:
        return f"[Turn {self.turn_id} | {self.tool_name}({self.target}) -> {self.outcome}]"


@dataclass(slots=True)
class ToolTurn:
    """Active raw tool execution stored in Tier 1."""
    turn_id: int
    tool_name: str
    args: dict[str, Any]
    raw_output: str
    token_count: int
    target_label: str
    outcome_summary: str
    args_hash: str = field(init=False)

    def __post_init__(self) -> None:
        canonical = json.dumps(self.args, sort_keys=True, default=str)
        self.args_hash = hashlib.sha256(f"{self.tool_name}:{canonical}".encode()).hexdigest()[:12]

    def to_receipt(self) -> ToolReceipt:
        return ToolReceipt(
            turn_id=self.turn_id,
            tool_name=self.tool_name,
            target=self.target_label,
            outcome=self.outcome_summary,
        )


@dataclass
class PinnedFrame:
    """Tier 0 static/low-churn prefix for KV-cache reuse."""
    system_prompt: str
    active_objective: str
    verified_signatures: dict[str, str] = field(default_factory=dict)  # path -> AST/signature block
    subagent_state: dict[str, Any] = field(default_factory=dict)

    def render(self) -> str:
        sig_block = "\n".join(f"### {path}\n{sigs}" for path, sigs in self.verified_signatures.items())
        return (
            f"{self.system_prompt}\n\n"
            f"## Active Objective\n{self.active_objective}\n\n"
            f"## Verified Workspace Signatures\n{sig_block or '(none)'}\n\n"
            f"## Subagent State\n{json.dumps(self.subagent_state, indent=2)}"
        )


class ContextRingBuffer:
    """Deterministic Tier 1 manager with oscillation circuit-breaking."""

    def __init__(self, max_raw_turns: int = 5, max_tier1_tokens: int = 40_000) -> None:
        self.max_raw_turns = max_raw_turns
        self.max_tier1_tokens = max_tier1_tokens
        self.receipts: list[ToolReceipt] = []
        self.raw_turns: deque[ToolTurn] = deque()
        self._tier1_tokens: int = 0
        self._last_workspace_revision: int = 0

    def check_oscillation(self, tool_name: str, args: dict[str, Any], workspace_rev: int) -> str | None:
        """
        Detects repeated identical tool calls without a workspace state change.
        Returns a forced-choice constraint string if tripped, otherwise None.
        """
        canonical = json.dumps(args, sort_keys=True, default=str)
        sig = hashlib.sha256(f"{tool_name}:{canonical}".encode()).hexdigest()[:12]

        recent_matches = [t for t in self.raw_turns if t.args_hash == sig]
        if recent_matches and workspace_rev == self._last_workspace_revision:
            # Purge redundant turns to prevent KV-cache induction lock
            self.raw_turns = deque(t for t in self.raw_turns if t.args_hash != sig)
            self._recalculate_tokens()
            return (
                f"[CIRCUIT BREAKER] `{tool_name}` with identical arguments was already executed "
                f"with no state change. Do not re-run it. Commit to a code edit, a different tool, "
                f"or report the blocker directly."
            )
        return None

    def append_turn(self, turn: ToolTurn, workspace_rev: int) -> None:
        self._last_workspace_revision = workspace_rev
        self.raw_turns.append(turn)
        self._tier1_tokens += turn.token_count
        self._evict_if_needed()

    def _evict_if_needed(self) -> None:
        while len(self.raw_turns) > self.max_raw_turns or self._tier1_tokens > self.max_tier1_tokens:
            if not self.raw_turns:
                break
            oldest = self.raw_turns.popleft()
            self._tier1_tokens -= oldest.token_count
            self.receipts.append(oldest.to_receipt())

    def _recalculate_tokens(self) -> None:
        self._tier1_tokens = sum(t.token_count for t in self.raw_turns)

    def render_tier1(self) -> str:
        receipt_block = "\n".join(r.render() for r in self.receipts)
        raw_block = "\n\n".join(
            f"### Turn {t.turn_id}: {t.tool_name}({t.target_label})\n{t.raw_output}"
            for t in self.raw_turns
        )
        return (
            f"## Historical Tool Receipts\n{receipt_block or '(none)'}\n\n"
            f"## Active Tool Outputs\n{raw_block or '(none)'}"
        )
