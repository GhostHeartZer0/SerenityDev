# Change Log
All notable changes to the 'SerenityDev' extension will be documented in this file.

## Version 1.8.6 (Fresh-Clone Readiness & Post-Audit Setup Fixes)
- **Fresh-Clone Readiness & Post-Audit Fixes (`c5ba919`, `setup.py`, `pyproject.toml`, `package.json`, `src/workbench/chatWebviewHtml.ts`, `src/workbench/telemetryHud.ts`, `Docs/pqc_test_vectors.json`)**:
  - Added `.venv` bootstrap, lazy `setuptools` import, `npm run compile`, and inference readiness check to `setup.py`; fixed `--no-venv` / active-venv silent no-op in `setup.py:main()`; fixed `pyproject.toml` rename + schema; aligned `package.json` to `1.8.6`; restored `chatWebviewHtml.ts` and `telemetryHud.ts`; made PQC test vector paths repo-local.

## [Unreleased]
- **SerenityIDE Startup Fixes (2026-12-28)**:
  - **Gray Window Fix (`VSCodium-win32-x64-1.143.17232/resources/app/product.json`)**: Restored missing `defaultChatAgent` configuration block from `product.json.bak`. The workbench renderer was crashing before paint due to `undefined.chatExtensionId` access when the block was absent.
  - **Python Environment Bootstrap (`.venv/`)**: Created virtual environment and installed all dependencies from `requirements.txt` (fastapi, uvicorn, pydantic, httpx, cryptography, tree-sitter, etc.) to resolve `ModuleNotFoundError` in sidecar server.
  - **Process Lock Cleanup**: Killed stale VSCodium instance holding single-instance lock; removed stale `code.lock` from `data/user-data/`.
  - **GPU Cache Reset**: Cleared `GPUCache`, `CachedData`, and `Code Cache` directories to force fresh renderer initialization.
  - **Verification**: IDE launches successfully with workbench rendering ("Welcome - SerenityIDE" window), sidecar health check returns `{"status": "ok", "server": "SerenityOrchestrator"}` on `:8002`.
- **llama.cpp v1.2.0 Prep (`.gitignore`)**: Added `bin/`, `EDITLOG/`, and `TOOLS/` to `.gitignore` for local `llama-server.exe` CUDA binary deployment, gitignored edit logs, and 4GB build tools (LLVM20, VSBuildTools, VSCache).
- **GGUF Header Guard Hardening & Qwen4 Auto-Restore (`serenity_core/hardware.py`, `src/test/test_section3_port.py`)**:
  - Hardened `patch_gguf_architecture` to open `"rb"` first (opening `"r+b"` only when a known safe repair is queued), added `qwen4exp`/`qwen4`/`qwen4exp_ple` restore guard, synced `KNOWN_NATIVE_ARCHS`, and removed the destructive fallback that overwrote unknown architectures to `llama` (`8 passed` in `src/test/test_section3_port.py`).
- **Post-Quantum Cryptography (PQC) v2 Migration (Wave 3)**:
  - **Python Backend `:8002` & Auth (`serenity_core/security/pqc_crypto.py`, `serenity_core/security/middleware.py`, `serenity_core/api/routes.py`, `serenity_core/mcp/server.py`, `start_native_mcp.py`, `pre_commit_secret_check.py`)**:
    - Replaced `SHA3-512(MAC || ts || secret)` in `PQCEnforcementMiddleware` with Hybrid `Ed25519 + ML-DSA-65` (`X-PQC-Sig-V2`, `X-PQC-Key-ID`, `X-PQC-Timestamp` ±30s, `X-PQC-Nonce` replay cache) via `pqc_crypto.verify_http_request_v2(..., ctx=CTX_AUTH)`; rejected legacy `X-PQC-Signature`; added v2 headers to `CORSMiddleware`.
    - Added `GET /api/pqc/identity` and `POST /api/pqc/register-client`; upgraded `verify_mcp_auth` and `/api/shutdown` for `X-PQC-Sig-V2` enforcement; gated legacy `:8089` CA HTTP server behind `SERENITY_ALLOW_LEGACY_CA_HTTP=1`.
  - **Vault, Session Rotation & LTM (`serenity_core/security/vault.py`, `seal_secrets.py`, `encrypt_key.py`, `startup.py`, `serenity_core/tools/semantic_vault.py`, `serenity_core/tools/dynamic_tools.py`)**:
    - Migrated `pqc_v1:` secrets to `pqc_v2:` (`kdf_id=0x02` Windows DPAPI master key `.serenity_cache/.serenity_dev_master.dpapi`), keeping read-only `pqc_v1:` decrypt + auto re-seal; managed server `IdentityPrivateV2`/`IdentityPublicV2` and `trusted_clients_v2.json`.
    - Fixed `SessionRotationManager` / `/api/session/rotate` to generate a fresh 32B per-epoch session key wrapped under DPAPI in `session_state.pqc`.
    - Added `CTX_MANIFEST`-signed `.serenity/tools/manifest.pqc.json` for dynamic tools and AES-256-GCM column encryption (`seal_column`/`unseal_column`) in `SemanticVault`.
  - **TypeScript Extension & Sidecar (`src/crypto/pqcCrypto.ts`, `src/crypto/secretStorageManager.ts`, `src/workbench/httpClient.ts`, `src/workbench/inlineEditAndDiff.ts`, `src/extension.ts`, `ide_build/serenity_main.mjs`, `package.json`)**:
    - Bundled `@noble/post-quantum@0.7.1`, `@noble/curves@2.4.0`, `@noble/hashes@2.4.0`; stored `IdentityPrivateV2` seeds in `vscode.SecretStorage` and signed `:8002` requests with `X-PQC-Sig-V2` (zero edits to `StreamingThoughtFilter` / `chatWebviewHtml.ts`).
  - **JetBrains Plugin (`jetbrains-plugin/src/main/kotlin/PqcAuthV2.kt`, `SerenityDevAction.kt`, `build.gradle.kts`)**:
    - Added `org.bouncycastle:bcprov-jdk18on:1.87` lightweight API for `IdentityPublicV2`/`IdentityPrivateV2`, `Ed25519 + ML-DSA-65` signing, `PasswordSafe` persistence, and `X-PQC-Sig-V2` request signing.
  - **Verification**: `pytest tests/test_pqc_serenitydev_v2.py tests/ -q` (`19 passed`), Node `dist/pqcCryptoV2.test.cjs` (`10/10` suites passed), `npm run compile` (0 errors), and JetBrains `.\gradlew.bat test` (`4 passed`, 0 failures).
- **Agent Steering (src/extension.ts)**: Implemented silent interruption for mid-generation prompts by setting his._streamCancelledByUser = true before destroying the active HTTP request, preventing error dialogs in the UI.

## Version 1.8.5 (UI Alignment & Autonomy/Permission Sync)
- **Chat Webview & Settings UI Alignment**:
  - Resolved mismatch between Chat Webview DOM IDs (`autonomySelect`, `permissionSelect`) and Settings/Backend config (`autonomy_level`, `permission_level`).
  - Standardized control names and state synchronization for Autonomy and Permission levels across all UI components.
  - Cleaned up redundant control elements in the Settings Panel.
- **Documentation**: Updated `CHANGELOG.md` and `TODO.txt`.
# Change Log
All notable changes to the "SerenityDev" extension will be documented in this file.

## Version 1.8.4 (SerenityIDE UI Polish, Persistence, Skills & Copilot/Sparkle Cleanup)
- **Chat Webview Syntax & Smoothness (`src/workbench/chatWebviewHtml.ts`, `src/extension.ts`)**:
  - Fixed `fenceRe` regex newline escaping (`Uncaught SyntaxError: Failed to execute 'write' on 'Document': Invalid regular expression: missing /`) that prevented webview script execution, froze the status badge on yellow, and disabled all buttons.
  - Replaced `innerHTML +=` with `insertAdjacentHTML('beforeend', ...)` so active subagent DOM refs and `<details>` state are preserved; batched `streamThought` & `streamContent` via `requestAnimationFrame`; added smart bottom-lock scroll, auto-grow textarea, `Escape`-to-stop, `<summary>`-only thought toggle, delegated `data-action` click handling (fixing Windows backslash escaping in `reviewDiff`), and VS Code modal confirmation for `purgeMemories`.
  - Added collapsible `🎛️ Controls` drawer, **Load / Unload** toggle (`serenity.loadModel` / `serenity.unloadModel`), **`🔄 Reset`** (`serenity.resetSession` with stream abort + session clear + `/api/restart` soft-reload + immediate rehydrate), and interactive **Autonomy (0–7)** selector.
- **Persistence, Sampling & Autonomy (`serenity_core/state.py`, `serenity_core/inference/manager.py`, `serenity_core/orchestrator/engine.py`, `serenity_core/api/routes.py`, `src/workbench/settingsPanel.ts`, `package.json`)**:
  - Moved runtime `serenity_config.json`, `models.json`, and `models_dirs.json` to `SERENITY_DATA_DIR` (seeded once from `workspace_dir`) so IDE rebuilds never wipe user settings.
  - Added persisted `persist_settings` toggle (`serenitydev.persistSettings`), `inject_agents_md` toggle (`serenitydev.injectAgentsMd`), base sampling parameters (`temperature`, `top_p`, `top_k`, `min_p`, `repeat_penalty`, `max_tokens`), and per-model `model_profiles` persistence across model switches and sessions.
  - Wired `top_p`, `top_k`, and `max_tokens` through `_call_stream_fn` and `generate_completion_stream` to `llama-server`; added `POST /api/control/load`, `POST /api/control/clear_compat`, `GET /api/skills`, non-blocking `GET /api/config`, and `unload_all_models()` on shutdown/lifespan exit.
- **4-Stage Iterative Workflow & Plan State (`serenity_core/orchestrator/autonomy.py`, `serenity_core/tools/executor.py`)**:
  - Updated `WORKFLOW_STAGES` to `Analyze & Plan -> Delegate & Execute -> Verify & Refine -> Confirm Tests Pass & Document` and fixed `create_or_update_plan` to write `state.active_system_plan`.
- **Agents, Skills & `.env` Hygiene (`serenity_core/orchestrator/engine.py`, `.agents/skills/serenity-efficiency-guard/SKILL.md`, `startup.py`, `seal_secrets.py`, `ide_build/build_serenityide.py`)**:
  - Added `serenity-efficiency-guard` skill; expanded skill/`AGENTS.md` discovery across workspace, user `~/.agents/`, and bundled `.agents/` (lifting `SKILL.md` cap to 8192 chars); bundled `.agents/` into `extensions/serenity-dev/`.
  - Routed auto-generated `.env` to `SERENITY_DATA_DIR` in `startup.py` / `seal_secrets.py` so no `.env` leaks into bundled extensions.
- **Copilot/Auth Scrub & SCM Sparkle (`ide_build/build_serenityide.py`, `ide_build/serenity_main.mjs`, `.vscode/settings.json`, `VSCodium-win32-x64-1.143.17232/data/user-data/User/settings.json`)**:
  - Scrubbed GitHub Copilot, Apple, Google, and Microsoft URLs & auth providers from `defaultChatAgent` (setting `provider.default` / `provider.enterprise` to local `serenity-local` / `serenity-enterprise` stubs so `workbench.desktop.main.js` `JCn` / `Aco.provider.enterprise.id` boot cleanly without blank window); granted `contribSourceControlInputBoxMenu` to bundled `GhostHeartZer0.SerenityDev` and moved `serenity.gitGenerateCommitMessage` (`$(sparkle)`) into `scm/inputBox`.
  - Seeded `models_dirs.json`, `models.json`, and `serenity_config.json` into `data/serenity_cache` / bundled extension and forwarded `serenitydev.modelsPath` in `serenity_main.mjs` so local GGUFs load immediately on boot (`55` models detected).
  - Enabled `chat.disableAIFeatures: true` to block `github.copilot-chat` install prompts, and added sidecar logging to `sidecar.log` in `ide_build/serenity_main.mjs`.
  - **Fix (Agent Window Restoration)**: Removed `"chat.disableAIFeatures": true` from workspace `.vscode/settings.json` to restore Copilot Chat in VS Code; changed `defaultChatAgent.extensionId` / `chatExtensionId` in `ide_build/build_serenityide.py` to `"GhostHeartZer0.serenity-isolated-chat"` (and updated `src/test/test_phase1_ide.py` + cleared `ghostheartzer0.serenity-dev` from `extensionsIdentifiers/disabled` in `VSCodium-win32-x64-1.143.17232/data/user-data/User/globalStorage/state.vscdb`) so VSCodium's `chat.disableAIFeatures: true` no longer disables `GhostHeartZer0.SerenityDev`.
- **Verification**: `npm run package` clean, Node `vm.Script` webview JS syntax check clean, `build_serenityide.py --skip-npm-package` clean, and `25 passed` across `test_thought_and_tool_parsing.py`, `test_phase1_ide.py`, `test_phase2_phase3.py`, `test_finalization_v183.py`, and `tests/test_finalization_gates.py`.

## Version 1.8.3 (SerenityIDE Finalization — Zero Copilot, Hover Telemetry HUD & Universal SSE)
- **Fix**: SerenityIDE blank window — stop stripping `product.defaultChatAgent` (workbench boot `TypeError` `chatExtensionId`); fix `\r\r\n` in generated `.cmd` launchers (broken `^` continuation); GUI launcher clears `ELECTRON_RUN_AS_NODE`.
- **Zero-Pass Copilot Removal & Profile Isolation (`ide_build/build_serenityide.py`, `.gitignore`, `.vscodeignore`, `src/test/test_phase1_ide.py`)**:
  - Removed `defaultChatAgent` from `product.json` overlay and stripped Copilot/AI/telemetry keys (`defaultChatAgent`, `chatParticipantRegistry`, `aiGallery`, `aiCustomization`, `telemetryEndpoint`, `aiConfig`, `appCenter`, `msftInternalDomains`, `sendASmile`, `tasConfig`, `chatWelcomeView`, `voiceWsUrl`, `updateUrl`) and GitHub/Copilot `trustedExtensionAuthAccess` entries before recomputing `out/` checksums last.
  - Injected `configurationDefaults` (`chat.disableAIFeatures: true`, `chat.commandCenter.enabled: false`, `chat.agent.enabled: false`, `inlineChat.enabled: false`, `github.copilot.enable: {"*": false}`, `workbench.secondarySideBar.defaultVisibility: "visible"`).
  - Updated `SerenityIDE.cmd` with `--user-data-dir` and `--extensions-dir` isolation while preserving `SERENITY_PYTHON_PATH` and `SERENITY_DATA_DIR`.
- **Hover-Open Telemetry HUD & Backend Timings (`src/workbench/telemetryHud.ts`, `src/workbench/statusBar.ts`, `serenity_core/inference/manager.py`, `serenity_core/state.py`)**:
  - Added `TelemetryHud` status bar item (`$(pulse) <decode_tps> t/s · <pct>%`) with trusted Markdown hover tooltip showing model/slot, context usage bar, prefill/decode `tok/s`, input/output/KV-cached tokens, VRAM, and `[Compact Context]` / `[Local AI Settings]` command links.
  - Extracted `llama-server` `timings` and `usage` (`stream_options: {"include_usage": true}`) in `generate_completion_stream` into `telemetry_sink` and `state.last_inference_telemetry` (exposed in `GET /api/status` and live `telemetry` SSE events).
- **Standardized Universal SSE Protocol & Chat Webview (`serenity_core/orchestrator/engine.py`, `serenity_core/api/routes.py`, `src/extension.ts`, `src/workbench/chatWebviewHtml.ts`, `package.json`)**:
  - Standardized `run_orchestration` SSE events (`thought_delta`, `response_delta`, `tool_start`, `tool_end`, `plan_update`, `question_ask`, `skill_loaded`, `subagent_start`, `subagent_end`, `telemetry`, `done`) while preserving `StreamingThoughtFilter` isolation and dual-event compatibility across `@serenity`, LM provider, `/v1/chat/completions`, `/v1/responses`, `/v1/completions`, and `/ask`.
  - Added `POST /api/session/{id}/cancel`, `POST /api/session/{id}/answer`, `ask_user_question` tool, workspace `.agents/skills/*/SKILL.md` matching, `retainContextWhenHidden: true`, Secondary Side Bar first-launch placement, `serenity.focusChat` (`Ctrl+L` / `Ctrl+Alt+I`), `serenity.compactContext`, `requestAnimationFrame` streaming, Stop abort, and nested subagent/tool/plan/question cards.
- **Verification**: Passed `npm run check-types`, `npm run lint`, `npm run package`, `ide_build/build_serenityide.py --skip-npm-package`, and `pytest` (`test_finalization_v183.py` + Phase 0–4 regression suites).

## Version 1.8.2 (SerenityIDE Grey-Screen / `defaultChatAgent` Boot Fix)
- **Sidecar, Overlay & Settings Fixes (`ide_build/serenity_main.mjs`, `ide_build/build_serenityide.py`, `.vscode/settings.json`, `src/test/test_phase1_ide.py`)**:
  - Restored `ide_build/serenity_main.mjs` lines 4–20 from `HEAD`.
  - Updated `build_serenityide.py` to patch from `product.json.bak` when present (preserving `"version": "1.143.17232"`), strip `voiceWsUrl` and `updateUrl`, set `"builtInExtensionsEnabledWithAutoUpdates": []` and `"trustedExtensionAuthAccess": {}` in `build_product_overlay()`, and fix `defaultChatAgent` IDs to `"GhostHeartZer0.SerenityDev"`.
  - Updated `.vscode/settings.json` with `"chat.disableAIFeatures": false` and `"workbench.colorTheme": "Serenity Apex"`.
  - Updated `src/test/test_phase1_ide.py` to validate zero-Copilot `defaultChatAgent` (`GhostHeartZer0.SerenityDev`), `builtInExtensionsEnabledWithAutoUpdates == []`, `trustedExtensionAuthAccess == {}`, and `version == "1.143.17232"`.
- **JetBrains / Android Studio Plugin Compatibility (`jetbrains-plugin/build.gradle.kts`)**: Set `patchPluginXml.untilBuild` to `""` (omitting `until-build`, keeping `since-build="241"`) and rebuilt `jetbrains-plugin/build/distributions/serenitydev-jetbrains-plugin-1.0.0.zip` for Android Studio `AI-262.10968.63` and newer builds.
- **Workbench Boot Fix (`ide_build/build_serenityide.py`, `ide_build/serenityide_product_overlay.json`)**: Removed `defaultChatAgent` from `COPILOT_AND_TELEMETRY_KEYS` and replaced it with a zero-Copilot, zero-URL `GhostHeartZer0.serenity-dev` stub in `build_product_overlay()`, preventing VSCodium 1.143.17232 `initServices()` (`JCn`) from crashing with `TypeError: Cannot read properties of undefined (reading 'chatExtensionId')` on `#monaco-parts-splash`.
- **Verification**: Re-ran `ide_build/build_serenityide.py --skip-npm-package`, verified via CDP that `.monaco-workbench` mounts with zero renderer exceptions (`Welcome - SerenityIDE`), and passed `tests/test_finalization_gates.py` (`4 passed`).

## Version 1.8.1 (Phase 4 & Finalization — Serenity Ecosystem, Git AI, MiniBoss & Dynamic Tool Authoring)
- **Gemma-4 Empty-Response Retry & Finalization Gates (`serenity_core/orchestrator/engine.py`, `tests/test_finalization_gates.py`)**: Added one-shot retry with relaxed sampling headroom (`temperature >= 0.4`, `min_p <= 0.02`) on empty model output; added unit gates for real-time `generate_completion_stream` SSE chunking, `arbitrate_fim_vram` VRAM saturation offloading, and `WorkspaceQueue.prune_stale()`.
- **Packaging, Branding & Hygiene (`package.json`, `ide_build/build_serenityide.py`, `README.md`, `TODO.txt`)**: Synced `package.json` to `1.8.1`, added `--install-starter-pack` and `vsc-extension-quickstart.md` cleanup to `build_serenityide.py`, updated `README.md` for SerenityIDE v1.8.1, and removed stale root `.vsix` files and `Known_Issues&TODO.md`.
- **Ecosystem Registry & Config Sync (`serenity_core/state.py`, `serenity_core/inference/manager.py`, `serenity_core/api/routes.py`)**: Added `sync_serenitypc_registry()`, `POST /api/config/sync_ecosystem`, `override_tensors` (`-ot`), `schema_version` 4.0.0, and fixed `-nkvo` gating.
- **Native Git AI & `MiniBoss` Routing (`serenity_core/tools/git_ai.py`, `serenity_core/orchestrator/miniboss.py`, `serenity_core/orchestrator/engine.py`, `src/workbench/gitAi.ts`, `package.json`)**: Added AI commit message, staged diff review, conflict resolution, SCM title bar commands, warm `:8081`/active `:8080` slot routing, and restored `DynamicParamRegistry`/`KVManager` imports.
- **Dynamic Tool Sandbox & `DiffEditor` HITL Gate (`serenity_core/tools/dynamic_tools.py`, `serenity_core/tools/approval.py`, `serenity_core/tools/parser.py`, `serenity_core/tools/executor.py`, `src/workbench/commandApproval.ts`)**: Wired `propose_dynamic_tool()`, `execute_dynamic_tool()`, `vscode.diff` review + SHA-256 TOCTOU gate, and `/api/dynamic_tools/*` routes.
- **Tests & Hygiene**: `49 passed` across Phase 0-4 pytest suites, `npm run package` clean, `pre_commit_secret_check.py` clean, `ide_build/build_serenityide.py` bundled; removed untracked root debug scripts.

## Version 1.8.0
- **Phase 2 — Electron Sidecar & Dual-Slot Inference (`ide_build/serenity_main.mjs`, `serenity_core/inference/manager.py`, `src/workbench/statusBar.ts`)**:
  - Added Electron main-process ESM wrapper (`serenity-main.js`) with CLI fast-bypass (`--version`), localized `.cache`/`.tmp` routing, `:8002` port probing/fallback, orphan `:8080`/`:8081` `llama-server.exe` reaping, and clean shutdown.
  - Added dual-slot `:8080` (Primary) + `:8081` (FIM/Embeddings) `llama-server` lifecycle with NVML VRAM arbitration (`arbitrate_fim_vram`), `/v1/embeddings`, GGUF metadata inspector (`inspect_gguf_metadata`), and 3-item status bar telemetry (`statusBar.ts`).
- **Phase 3 — Native Workbench UI, Diffs, Approvals & Diagnostics (`src/workbench/`, `serenity_core/tools/`, `serenity_core/orchestrator/`)**:
  - Replaced Autonomy 0–7 / Deep Cook in UX & orchestration with **Permission Levels** (`read_only`, `edit`, `ask_command`, `full_auto`) + optional **5-Stage Workflow** (`Analyze & Plan -> Review & Refine -> Delegate & Execute -> Verify & Modify -> Confirm Tests Pass & Document`), preserving backward-compatible shims.
  - Added `CommandApprovalBroker` (`serenity_core/tools/approval.py`, `commandApproval.ts`) for modal `Run Once / Always Allow Pattern / Deny` prompts, `DiagnosticsStore` + post-edit verification gate (`tools/diagnostics.py`, `diagnostics.ts`, `get_diagnostics` tool, `workspace://diagnostics` MCP resource), and `CheckpointManager` (`tools/checkpoints.py`) for Git/untracked turn rollback.
  - Built `inlineEditAndDiff.ts` (`Ctrl+K` / `Ctrl+Shift+K`, `serenity-backup:` `DiffEditor`, CodeLens Accept/Reject/Diff), `terminalWatcher.ts` (`Fix with Serenity`), `contextPills.ts` (`@file`, `@folder`, `@symbol`, `@problems`, `@git`, `@terminal`), `settingsPanel.ts` (`Local AI Settings`), and live token budget meter + `/api/session/{id}/compact`.
- **Context Ring-Buffer Addon (`serenity_core/context/ring_buffer.py`)**:
  - Implemented `PinnedFrame` (Tier 0), `ContextRingBuffer` with FIFO `ToolTurn` -> `ToolReceipt` eviction & oscillation circuit-breaking (Tier 1), `TieredScratchpad` (Tier 2), and `--cache-reuse 256` on `llama-server`.
- **Verification**: `npm run package` clean (`tsc`, `eslint`, `esbuild`), `serenityide.cmd --version` clean (`1.143.17232 x64`), and `pytest` passing (`31 passed` in `test_phase2_phase3.py`, `test_phase0_core.py`, `test_phase1_ide.py`, `test_section3_port.py`, `test_thought_and_tool_parsing.py`).

## Version 1.7.3
- **Phase 0 Remediation (`serenitydevserver.py`, `serenity_core/`, `src/test/`)**:
  - Restored clean `serenitydevserver.py` facade & entrypoint (removed unfinished Phase-2 duplicate block, re-exported `serenity_core.state` and stdlib symbols).
  - Removed broken orphan stubs (`serenity_core/generation_service.py`, `src/serenity_core/`, `src/extension/`, stale root `resources/`).
  - Wired `WorkspaceQueue` across `/v1/responses` and `/v1/completions`, fixed `/fim` `state.get_attr("resolve_model", resolve_model)` facade lookup, and scoped `kill_llama_server_processes(port=8080)` to the target port PID.
  - Fixed `package.json` invalid nested `configurationDefaults` in `commands`, removed hardcoded personal paths in `src/extension.ts` (added `SERENITY_PYTHON_PATH` / `SERENITY_SERVER_SCRIPT` & built-in `.venv` discovery), and updated `tsconfig.json` / `.gitignore` / `.vscodeignore`.
- **Phase 1 VSCodium / SerenityIDE Bootstrap (`ide_build/build_serenityide.py`, `src/test/test_phase1_ide.py`)**:
  - Added reproducible `ide_build/build_serenityide.py` generating `ide_build/serenityide_product_overlay.json` and `ide_build/open_vsx_starter_pack.json` (`basedpyright`, `ruff`, `clangd`, `open-remote-ssh`, `rust-analyzer`).
  - Scrubbed Copilot/telemetry keys in `VSCodium-win32-x64-1.143.17232/resources/app/product.json`, applied `SerenityIDE` branding, set Open VSX gallery + `Serenity Apex` default theme, and recomputed `out/` SHA-256 checksums.
  - Bundled native `serenity-dev` (with `dist/extension.js` + `serenity_core/`) and `theme-serenity` (9 SerenityPC themes) into `VSCodium-win32-x64-1.143.17232/resources/app/extensions/` and `extensions/serenity-dev/`, plus `bin/serenityide.cmd` / `SerenityIDE.cmd` launchers.

## Version 1.7.2
- **Environment M / SerenityPC Section 3 Port (`serenity_core/`, `themes/`, `src/extension.ts`)**:
  - **Localized Environment & Network Guard (`serenity_core/state.py`, `serenity_core/security/network_guard.py`)**: Ported `setup_localized_environment()` (`.serenity_cache` temp/CUDA/Triton/pycache hygiene) and socket-level Offline / Air-Gap Mode (`POST /api/security/offline`) blocking external traffic while keeping `127.0.0.1` / `localhost` / `::1` operational.
  - **Headless Hardware Profile, GGUF Auto-Healer & Telemetry (`serenity_core/hardware.py`, `serenity_core/inference/manager.py`)**: Ported `HardwareProfile`, `SystemMonitor.get_snapshot()`, `enable_fault_debugging()`, `patch_gguf_architecture()`, and `run_auto_detect()` (`POST /api/hardware/auto_detect`); wired GGUF pre-spawn healing and optimal thread count (`-t`) into `start_llama_server()`.
  - **Model-Family FIM Prompt Templates (`serenity_core/inference/formatting.py`, `serenity_core/api/routes.py`)**: Added `detect_fim_family()`, `format_fim_prompt()`, and `clean_fim_completion()` supporting `codegemma`, `qwen_coder`, `starcoder`, `deepseek_coder`, and `codellama` in `/fim` while preserving inline indentation.
  - **KVManager, DynamicParamRegistry & Autonomy 0–7 (`serenity_core/orchestrator/`)**: Ported `TriAttentionScorer`, `TurboQuantCache`, `KVManager`, `DynamicParamRegistry`, `AUTONOMY_LEVEL_SPECS` (`0–7` + Deep Cook stages), `IntentProfiler`, and `OrchestrationManager`, enforcing Autonomy `0` read-only and `< 3` no-command gates in `dispatch_tool_call()`.
  - **Workspace-Indexed `SemanticVault` & `TurboVecIndex` (`serenity_core/tools/semantic_vault.py`, `serenity_core/mcp/server.py`)**: Added SQLite `SemanticVault` + incremental AST/symbol `TurboVecIndex` (`semantic_search` tool, `POST /api/vault/search`, and MCP `workspace://semantic_vault` resource) plus `validate_tool_schema()`.
  - **Collapsible `ThinkingDisplay` SSE, Quick Settings & SerenityPC Themes (`src/extension.ts`, `themes/`, `package.json`)**: Upgraded webview chat to live SSE streaming (`/ask_stream`) with collapsible `ThinkingDisplay` (`tok/s` + elapsed time badges), fixed `addResponse`/`addError` duplicate/error render bug, added Quick Settings controls (Autonomy `0–7`, Repeat Guard, separate `K`/`V` quant, `Auto-Param`, `Auto-Detect`, `Air-Gap`), enriched status bar telemetry, and packaged all 9 SerenityPC dark color themes (`Apex`, `Obsidian Dark`, `Crystal Cavern`, `Matrix`, `Cecilia`, `Goth`, `Natural`, `Persona`, `Yellow Blacket`).
- **Verification**: 70/70 `src/test` pytest suite passing (`test_section3_port.py` added), `pre_commit_secret_check.py` clean, and `build_extension.py` packaging passing (`SerenityDev-1.7.2.vsix`).

## Version 1.7.1
- **SerenityCore Modularization (`serenity_core/`, `serenitydevserver.py`)**:
  - Split `serenitydevserver.py` into `serenity_core/` (`state.py`, `security/`, `inference/`, `orchestrator/`, `tools/`, `mcp/`, `api/`) while preserving `serenitydevserver.py` as a thin backward-compatible entrypoint and facade.
- **Out-of-Process Inference, Watchdog & `-fa` Gating (`serenity_core/inference/manager.py`)**:
  - Removed in-process `llama_cpp.Llama` execution from streaming/preload paths; all inference now runs out-of-process via `llama-server` (with `python -m llama_cpp.server` subprocess fallback).
  - Gated `-fa` (`on` / `off`) and `--cache-type-k`/`--cache-type-v` on `offload_kqv` (passing `-nkvo` when KV cache is pinned to RAM).
  - Added 3-step fault-classifier fallback (`GGML_ASSERT` / OOM / CPU fallback) with `.serenity_cache/model_compat.json` profile caching, 5s `_llama_watchdog_loop` health monitor, and config/env resolution replacing hardcoded personal paths.
- **WorkspaceQueue & FIM Hardening (`serenity_core/orchestrator/queue.py`, `serenity_core/api/routes.py`, `src/extension.ts`)**:
  - Wired per-workspace `WorkspaceQueue` async bucket serialization across `/ask_stream`, `/ask`, `/v1/chat/completions`, and `/fim`, plus `GET /api/queue/status` and `/api/status` queue telemetry.
  - Added `/fim` single-slot VRAM non-eviction guard, 300 ms debounce, 150-up/50-down bounded cursor window, and `workspace_dir` payload in `src/extension.ts`.
- **Security, Key Rotation & Test Isolation (`serenity_core/security/`, `start_native_mcp.py`, `pre_commit_secret_check.py`, `src/test/`)**:
  - Restricted `CORSMiddleware` to `vscode-webview://`, `localhost`, and `127.0.0.1`; enforced Bearer/PQC authentication on non-localhost requests in `PQCEnforcementMiddleware`.
  - Added query-token redaction in `TokenRedactingAccessFilter` and `log_message()`, rotated `LOCAL_API_KEY` and `SERENITY_MCP_TOKEN`, relocated MCP TLS certs to `.serenity_cache/certs/`, removed leaked root certs/logs, and hardened `pre_commit_secret_check.py` and `.vscodeignore`.
  - Added `src/test/test_phase0_core.py` and isolated `src/test/test_controls.py` config/memory paths to temporary directories.

## Version 1.7.0
- **Thought Isolation & Tool Parser Hardening (`serenitydevserver.py`)**:
  - Added `extract_thought_and_visible()` and updated `strip_thought_blocks()` to strip pre-filled thought channels (`<channel|>`, `</think>`, `</thought>`) and unclosed trailing thought blocks without leaking reasoning to the tool parser or response stream.
  - Removed raw-text JSON pre-pass and loose prose regex in `extract_json()`; enforced registered tool allowlist (`_is_registered_tool`, `normalize_tool_target`) in `normalize_tool_action()` and `_parse_python_func_call()`.
  - Updated `StreamingThoughtFilter` to emit dedicated `{"type": "thought", "content": ...}` events, hold back incomplete fenced tool blocks, and never leak truncated thoughts into `content`.
- **Loop Breaker, Context Compaction & Grounded Prompts (`serenitydevserver.py`)**:
  - Added `canonical_tool_fingerprint()`, `ToolRepeatTracker` (`repeat_detection`: `hyper | lazy | off` in `/api/config` & `/api/status`), `CircuitBreaker` 3-error trip, `truncate_tool_output()`, and token-budget `trim_context_tool_pairs()` across `run_orchestration()` and subagent loops.
  - Added `build_workspace_snapshot()`, expanded `PYTHON_TOOL_STUBS` (including memory tools + `get_workspace_overview`), and added dynamic `build_supervisor_prompt()`.
  - Added `detect_model_family()`, `get_stop_tokens()`, and `format_chat_prompt()` supporting Gemma-4, Gemma-2/3, Llama-3, and ChatML/Qwen3/DeepSeek/Nemotron/Olmo/Phi-4.
- **VS Code & Antigravity Integration (`src/extension.ts`, `serenitydevserver.py`, `package.json`)**:
  - Updated `provideLanguageModelChatResponse()` to parse/emit `LanguageModelToolCallPart` and `LanguageModelToolResultPart`, forward `options.tools`, and run `stateless: true`.
  - Enriched `@serenity` with active editor selection/cursor window, `request.references`, diagnostics, explicit `mode`, and `/clear` session reset (`DELETE /api/session/native_chat`).
  - Unified `/v1/chat/completions` (`stream=False` double-wrapping fix + OpenAI `tools`/`tool_calls` support) and `run_orchestration()` live token/thought streaming.
  - Tracked MCP `roots` / `rootUri` on `initialize` and `notifications/roots/list_changed`, added `get_workspace_overview` + `list_directory(depth)` + `workspace_dir` schemas, and hardened `run_command` (`-EncodedCommand` on Windows, `/bin/bash -lc` on POSIX).
  - Replaced `httpx.AsyncClient(timeout=60)` with `httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)` and cleaned up `package.json` webview icon descriptor.
- **Automated Regression Suite (`src/test/`)**:
  - Added `test_thought_and_tool_parsing.py`, `test_loop_breaker.py`, and `test_openai_and_mcp.py`; aligned `test_mcp.py` JSON-RPC HTTP 200 status assertions (51/51 Python tests passing, `npm run package` passing).

## Version 1.6.9
- **Latency & Cache Optimization (`serenitydevserver.py`)**:
  - Added in-memory `MODEL_METADATA_CACHE` keyed by `(path, mtime)` to avoid recursive disk and GGUF header rereads.
  - Slashed `/api/status` latency from `3575 ms` to `31 ms` and `/api/models` from `5790?11781 ms` to `11 ms`.
  - Filtered non-LLM models (TTS, whisper, embeddings, rerank) from model registry.
- **Zombie Process Termination & VRAM Recovery (`serenitydevserver.py`, `start_native_mcp.py`)**:
  - Terminated 4 orphaned `llama-server.exe` processes, recovering ~14.5 GB RAM and freeing 3.7+ GiB GPU VRAM.
  - Added `kill_llama_server_processes()` on server start, `unload_llama_server()`, and shutdown routes.
  - Sanitized experimental turbo cache types (`turbo*_tcq` -> `q4_0`) for `llama-server.exe`.
  - Fixed port freeing type check (`int(pid) != os.getpid()`) in `start_native_mcp.py`.
- **VS Code Extension & Webview Robustness (`src/extension.ts`, `package.json`, `.vscodeignore`)**:
  - Switched `isServerOnline()` to `/health` probe (`28 ms`) with 3s timeout; raised `/api/models` timeout to 8s.
  - Prioritized active workspace and repo `.venv` in Python interpreter / server script resolution.
  - Fixed `stopServer` route to `/api/shutdown` and registered trusted Markdown command permissions (`serenity.keepEdit`, `serenity.revertEdit`).
  - Webview `sendQuery` now ensures server startup, clears status polling intervals in `finally`, and eliminates dropdown option flickering.
  - Replaced invalid Activity Bar codicon with `serenity_icon.png` in `package.json`.
  - Pruned `.vscodeignore` payload from 2.28 MB to 576 KB (excluded `.vsix`, heavy images, logs, and dev configs).
- **Gemma-4 Chat Templating & History Isolation (`serenitydevserver.py`)**:
  - Replaced invalid `<|turn|>` tokens with official `<turn|>`.
  - Ensured `StreamingThoughtFilter` never leaks internal thoughts on truncated runs.
  - Stripped internal thoughts and tool context before saving user turns to `sessions_history`.
- **Test Suite Isolation (`src/test/test_all_features.py`, `src/test/test_mcp.py`)**:
  - Isolated configuration and long-term memory to `tempfile` directories during test runs.
- **Dependency Updates (`package.json`, `package-lock.json`)**:
  - Updated `@azure/identity` (`4.13.2` -> `4.14.1`) and `@azure/msal-node` (`5.6.0` -> `7.2.3`).
  - Pinned and upgraded vulnerable transitive dependencies via `overrides`: `minimatch` (`11.0.9`, `^11.0.1`), `qs` (`6.17.1`, `^6.16.1`), `glob` (`14.0.6`, `^14.0.2`), and `serialize-javascript` (`7.1.4`, `^7.1.3`), resolving all 15 npm audit vulnerabilities.

## Version 1.6.8
- **Dependency Security & Vulnerability Remediation (`package.json`, `package-lock.json`)**:
  - Pinned and upgraded vulnerable transitive dependencies via overrides: `shell-quote` (1.12.0), `markdown-it` (14.3.3), `fast-uri` (3.1.9), `undici` (7.30.1), `brace-expansion` (5.0.12), and `js-yaml` (4.3.2).
  - Resolved 0 npm vulnerabilities and eliminated Dependabot security alerts.
- **Extension Server Resolution Fix (`src/extension.ts`)**:
  - Updated `findServerScript()` to prioritize `vscode.workspace.workspaceFolders` before `context.extensionPath`, preventing booting the bundled stale server over live workspace updates.
- **Packaging Hygiene (`.vscodeignore`)**:
  - Excluded `venv/**`, `.idea/**`, `.pytest_cache/**`, `Edge Gallery/**`, and `jetbrains-plugin/**` from VSIX packaging, reducing payload to 2.18 MB.
- **GGML Assertion Abort Fix (`serenitydevserver.py`)**:
  - In `get_llama_model()`, guarded quantized `type_k` and `type_v` cache settings with `if offload_kqv`, preventing fatal C++ `GGML_ASSERT(n_inputs < GGML_SCHED_MAX_SPLIT_INPUTS)` aborts inside `llama_cpp` during hybrid CPU/GPU layer offloading.
- **Antigravity MCP SSE Stream & Notification Compliance (`serenitydevserver.py`)**:
  - In `mcp_streamable_http_endpoint()`, added SSE keepalive stream on `GET /mcp` when `Accept: text/event-stream` is requested.
  - In `process_mcp_rpc_message()`, returned HTTP 202 Accepted (`Response(status_code=202)`) without JSON body for JSON-RPC notifications (`req_id is None`).
- **VS Code Copilot Chat & @serenity Command Preservation (`src/extension.ts`)**:
  - Prepended `/${request.command}` to the prompt in `@serenity` handler, preventing loss of `/plan`, `/explore`, `/execute`, and `/agent`.
  - Added `Authorization: Bearer ${authToken}` header to `/ask_stream` `http.request` calls.
- **Streaming Keepalive & OpenAI History Context (`serenitydevserver.py`)**:
  - Emitted initial `{"type": "progress", "text": "🧠 {mapped_model} thinking (turn {loop_count + 1})..."}` before entering the completion stream loop in `run_orchestration()` to prevent Copilot timeout during warmup.
  - Passed complete `formatted_prompt` into `QueryRequest` in non-streaming `/v1/chat/completions` instead of discarding conversation history.
- **Android Studio Context Injection (`serenitydevserver.py`)**:
  - Injected `request.context` inside ```` ``` ```` code blocks into `current_prompt` in `run_orchestration()`, capturing selected editor code sent by `SerenityDevAction.kt` / `IntelliJ.kt`.
- **VSIX Packaging & Deployment**:
  - Rebuilt `SerenityDev-1.6.0.vsix` and force-installed into both VS Code and Antigravity IDE.

## Version 1.6.7
- **Localhost MCP Exemption & Dedicated SSE/Messages Transport**:
  - Allowed plain HTTP and bypassed Bearer token authentication in `serenitydevserver.py` `/mcp` route and `verify_mcp_auth()` when `request.client.host in ("127.0.0.1", "::1", "localhost")`.
  - Added dedicated `GET /mcp/sse` and `POST /mcp/messages` endpoints for local SSE MCP clients.
- **Antigravity STDIO Bridge & Configuration**:
  - Implemented `--stdio` flag in `start_native_mcp.py` dispatching JSON-RPC 2.0 lines from `sys.stdin` to `process_mcp_rpc_message()` and writing clean responses to `sys.stdout`.
  - Configured `~/.gemini/config/mcp_config.json` with `serenitydev` stdio command and args.
- **Root CA Server Port Relocation**:
  - Moved temporary `rootCA.pem` HTTP download server in `start_native_mcp.py` from port `8080` to `8089` to eliminate collisions with `llama-server`.
- **VSCode / Copilot LanguageModelChat Streaming Fallback**:
  - Added boolean `hasReportedText` tracking in `provideLanguageModelChatResponse` in `src/extension.ts`.
  - Forwarded `progress` and `edit_proof` events as formatted markdown parts (`vscode.LanguageModelTextPart`).
  - Added step summary fallback ensuring Copilot never receives an empty completion turn on stream exit.
- **Thought Channel Isolation & Exit Flush**:
  - Flushed `StreamingThoughtFilter.flush_remaining()` as `{"type": "content", "content": ...}` chunks before emitting `[DONE]` across direct completion and orchestration streams.
- **Extension Purge, Rebuild & Multi-IDE Reinstall**:
  - Purged stale extension directories, rebuilt `SerenityDev-1.6.0.vsix` via `build_extension.py`, and reinstalled fresh package into both VS Code and Antigravity IDE.
- **Markdown Security Hardening**:
  - Scoped `createSafeMarkdown()` in `src/extension.ts` with `isTrusted: { enabledCommands: ['serenity.keepChange', 'serenity.rejectChange'] }` and `supportHtml: true`.
- **JetBrains / Android Studio Plugin Scaffolding**:
  - Migrated `IntelliJ.kt` to `jetbrains-plugin/src/main/kotlin/SerenityDevAction.kt`, replaced manual string parsing with bundled `com.google.gson.JsonParser`, and forwarded API key headers.
  - Scaffolded complete `jetbrains-plugin/` project with `build.gradle.kts`, `settings.gradle.kts`, `gradle.properties`, wrapper, and `META-INF/plugin.xml`.

## Version 1.6.6
- **MCP Server Discovery, RFC 9728 OAuth & Protocol Compliance Fix**:
  - **Stateless Server Discovery (`server/discover`)**: Added handler for `server/discover` (and `discover` alias) in `serenitydevserver.py` complying with MCP 2026-07-28 stateless discovery specification, eliminating 404 handshake fallback loops.
  - **MCP Prompts Protocol Support (`prompts/list`, `prompts/get`)**: Added `MCP_PROMPTS_DEFINITIONS` list and handlers for `prompts/list` and `prompts/get` to honor the advertised prompts capability in `initialize`.
  - **Client Notifications Acceptance**: Extended notification dispatcher to accept `notifications/roots/list_changed`, `roots/list_changed`, and all generic client notifications (`notifications/*` or `id: None`) with HTTP 200 rather than falling through to 404 Method Not Found.
  - **RFC 9728 OAuth 2.0 Protected Resource Metadata**: Implemented discovery endpoints at `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/{resource_path:path}` returning RFC 9728 metadata for MCP clients without 404 errors.
  - **Stateless Subscriptions Listen (`subscriptions/listen`, `subscriptions/cancel`)**: Implemented MCP 2026-07-28 notification stream listener returning SSE `StreamingResponse` (`text/event-stream`) with initial `notifications/subscriptions/acknowledged` handshake and keepalives, plus JSON fallback and cancellation routes, resolving 404 on `subscriptions/listen`.
  - **Automated Test Coverage**: Added tests in `src/test/test_mcp.py` (`test_mcp_server_discover`, `test_mcp_prompts_list_and_get`, `test_mcp_notifications_roots_list_changed`, `test_mcp_oauth_protected_resource`, `test_mcp_subscriptions_listen_and_cancel`). All 34 unit tests pass.

  ## Version 1.6.5
- **Security Hardening & AI-Accelerated Attack Surface Mitigation**:
  - **Git History Secret Audit**: Audited repository commit history for private keys, PEM/CRT files, and API key tokens (`sk-`, `ghp_`, `AIzaSy`). Confirmed 0 secrets committed across all branches.
  - **Automated Pre-Commit Secret Scanner**: Created `pre_commit_secret_check.py` and installed `.git/hooks/pre-commit` to prevent accidental staging and committing of `.env` files, certificates, private keys, high-entropy API tokens, and credentials.
  - **Dependency Vulnerability Remediation**: Fixed moderate DoS/parsing vulnerability in `qs` via `npm audit fix` (updated `package-lock.json` to `qs@6.16.0`). Audited Python dependencies via `pip-audit` (`0 vulnerabilities` across `requirements.txt`). Upgraded `pydantic-settings` to remediate `GHSA-4xgf-cpjx-pc3j`.
  - **MCP & Tool Execution Sandboxing Audit**: Verified `is_path_allowed()` and `validate_path_containment()` path traversal barriers, case normalization, symlink resolution, and `.env` isolation. Verified two-tier command execution sandbox in `serenitydevserver.py` (`COMMAND_RULES`) blocking arbitrary shell code evaluation, process kills, destructive file removals, and token leakage.
  - **Git History Optimization**: Filtered historical `node_modules` blobs via `git-filter-repo` and pruned unreferenced objects. Reduced `.git` footprint from ~24 MB to ~2.4 MB (90% reduction).

## Version 1.6.4
- **Documentation & Model Architecture Chart Overhaul**:
  - Rewrote `README.md` following decreasing-verbosity structure: concise overview and purpose, 5-step Quick Setup Guide with explicit OS, Python (3.10–3.14), CUDA/GPU, and backend compiler prerequisites, daily usage patterns (Sidebar, Copilot Chat participant `@serenity`, status control panel), feature execution guide, and quick reference tables.
  - Overhauled Model Routing Chart: added Mermaid delegation flowchart linking Supervisors (`supervisor_low`, `supervisor_high`) and Orchestrator (`orchestrator_turbo`) to Workers (`w1_reasoning`, `w2_code`, `w3_fast`, `w4_specialized`, `fim`), accompanied by a comprehensive Role Matrix table detailing default weights, turn caps, and role specializations.
  - Added dedicated License & Credits attribution block (Author GhostHeartZer0, llama.cpp, MCP, model providers, and backend frameworks); verified Apache 2.0 `LICENSE.md` compliance.

- **MCP Architecture Hardening & Code Improvements**:
  - **JSON-RPC Spec Alignment**: Updated `/mcp` route in `serenitydevserver.py` to advertise `tools`, `resources`, and `prompts` capabilities with `listChanged` flags. Added `"initialized"` method handshake alias alongside `"notifications/initialized"`. Standardized `tools/call` parsing to handle arguments wrapped in `arguments`, `parameters`, or stringified JSON with automatic deserialization. Guaranteed `-32601` method not found errors include incoming request `id`.
  - **Dynamic MCP Resource Registration**: Added `resources/list` and `resources/read` handlers in `serenitydevserver.py`, exposing `workspace://files` (JSON file listing) and `workspace://git_status` (working tree diff/status) with directory exclusion filters (`.git`, `.venv`, `node_modules`, `__pycache__`, `.env`).
  - **Native MCP TLS & Multi-Interface SAN Binding**: Enhanced `start_native_mcp.py` to detect all local network adapter IP addresses via `get_all_local_ips()` and bind them along with system hostname into the leaf certificate `SubjectAlternativeName`. Subclassed `ReusableHTTPServer` (`allow_reuse_address = True`) and served `rootCA.pem` / `rootCA.crt` with `application/x-x509-ca-cert` for immediate Android certificate installation. Ignored `*.crt` and `rootCA.crt` in `.gitignore`.
  - **VS Code Client Auth Token Synchronization**: Updated `serenityHttp` in `src/extension.ts` to automatically attach `Authorization: Bearer <token>` when `process.env.SERENITY_MCP_TOKEN` or configured `serenitydev.mcpToken` is present. Contributed `serenitydev.mcpToken` setting in `package.json`.
  - **Automated Verification**: Expanded unit test suite `src/test/test_mcp.py` covering initialize capabilities, notification aliases, parameter variations, dynamic resource listing and reading, error conditions, and network address detection. All 29 unit tests pass.
- **Direct Model GPU Offload & GGML Split Inputs Fix**: Resolved `GGML_ASSERT(n_inputs < GGML_SCHED_MAX_SPLIT_INPUTS)` crash during hybrid CPU/GPU layer offload in `get_llama_model()` by conditionally setting `flash_attn` to match `offload_kqv`. Enabled active in-memory model loading and inference execution directly utilizing VRAM (4.62 / 6.0 GiB active).
- **Online/Offline Server Toggle & Process Lifecycle Control**: Added `serenity.stopServer` and `serenity.toggleServer` commands with clean child process termination. Upgraded the SerenityDev webview status badge so clicking while online stops the server and clicking while offline starts it, with hover state and click feedback.
- **Active Model Dispatch & Config Corruption Fix**: Fixed `load_server_config()` and `update_config()` in `serenitydevserver.py` where `SUPERVISOR_MODEL` was inadvertently overwritten by `roles["orchestrator_turbo"]` (Nemotron). Updated `run_orchestration()` to respect `request.model` and fall back to `CURRENT_MODEL` before `SUPERVISOR_MODEL`. Updated webview `sendQuery` to pass the user's actively selected model directly in the query payload.
- **Chat Error Retry Button**: Added `[🔄 Retry]` action button in webview output whenever a model loading or inference error occurs, automatically re-submitting the last prompt with the active configuration.

- **Webview Script Syntax Error & UI Button Crash Fix**: Fixed unescaped inline single quotes in `parseProofBadges` and `renderMemories` (`src/extension.ts`) by replacing them with HTML entity `&quot;`. Template literal string evaluation in Node previously stripped backslashes from `\'`, emitting broken JS string concatenations (`'' + safeBId + ''`) and invalid regex quantifiers into the webview `<script>` block. This syntax error stopped webview script execution entirely and caused `Uncaught ReferenceError: sendCmd is not defined` on button clicks. Recompiled and packaged `SerenityDev-1.6.0.vsix`.
- **Debugging Attach to Process & Process-Blindness Fix**: Restored Python and Node "Attach using Process ID" (`debugpy`, `python`, `node`) as well as direct "Python Debugger: Launch SerenityDev Server" configurations in `.vscode/launch.json`. Added `PYTHONUNBUFFERED=1` environment variable when spawning `serenitydevserver.py` in `src/extension.ts` so all server startup, diagnostic, and error logs stream to the VS Code Output Channel in real time without block buffering delay.
- **MCP Logic Verification & Unified StreamableHTTP Engine**: Verified and unified the Model Context Protocol (MCP) JSON-RPC 2.0 StreamableHTTP `/mcp` endpoint in `serenitydevserver.py`. Standardized PQC Bearer token authentication (`ENFORCE_MCP_AUTH`), timing-safe verification, HTTPS scheme enforcement (`ENFORCE_MCP_HTTPS`), and tool execution dispatch across all 11 MCP tools (`read_file`, `write_file`, `list_directory`, `grep_search`, `insert_edit_into_file`, `replace_string_in_file`, `run_command`, `store_memory`, `query_memory`, `update_memory`, `delete_memory`). Cleaned up duplicate unmounted legacy handlers.
- **Dedicated MCP Test Suite**: Created automated unit test suite `src/test/test_mcp.py` validating MCP handshake (`GET /mcp`), protocol negotiation (`initialize`), notifications, ping, tools listing, tool calling, error handling (`-32601`, `-32700`), auth enforcement, and HTTPS enforcement. All 26 test cases pass cleanly.
- **Decoupled Reasoning Strength vs Limit Tiers**: Decoupled thought depth (`reasoning_strength`: `low`, `medium`, `high`, `xhigh`) from execution loop turn bounds (`limit_tier`: `default` [16 turns], `low` [8 turns], `medium` [25 turns], `high` [50 turns], `autonomy` [1000+ unconstrained turns with unlimited tool calling and auto-continue]).
- **Subagent Independent Loop Budgets & "Offload then Load" Flow**: Subagent worker tasks (`W1`..`W4`) execute with independent per-agent execution loop budgets (15 turns in standard mode, 100+ turns in autonomy mode), bypassing parent loop bounds. Subagent context is serialized, loaded into the subagent, and synthesized into a structured `HandoffReport` loaded back into the supervisor context without context bloat.
- **Agent-Maintained Persistent Long-Term Memory (LTM)**: Implemented `LongTermMemoryManager` with persistent JSON storage in `.serenity_cache/long_term_memory.json`. Integrated typed Python memory tools (`store_memory`, `query_memory`, `update_memory`, `delete_memory`), REST API endpoints (`GET /api/memory`, `POST /api/memory`, `DELETE /api/memory/{key}`, `DELETE /api/memory`, `DELETE /api/session/clear`), and automatic top-fact prompt context injection.
- **GPU Layer Text Input**: Replaced fixed hardcoded GPU layer offload dropdown options with direct text box / integer input (`Auto (-1)` or any custom layer count like `0` for CPU or `33`, `60`, `99`), applying changes directly without artificial layer limits.
- **Debugging Port Conflict & Server Startup Fix**: Removed `/api/status` bypass in `free_port()` so starting `serenitydevserver.py` directly (or in debugger) cleanly terminates stale background processes holding port 8002, eliminating `WinError 10048` socket collisions.
- **Pylance Type Narrowing for Subagent Dispatch**: Added explicit `isinstance(sub_tool.get("target"), str)` validation and typing for `dispatch_tool_call` target argument.

## Version 1.6.3
- **Auto Context Window Expansion Fix**: Fixed `cap_n_ctx_for_model()` and dynamic context expansion in `serenitydevserver.py`. Context window dynamically scales upward to fit prompts and tool outputs for models with large native train contexts without getting artificially clamped by the default `CONTEXT_WINDOW` config, while properly enforcing hard context caps on models like `codegemma` and `gemma-2`.
- **Accurate Model Execution Error Reporting**: Improved direct `llama_cpp` and server fallback error handling in `serenitydevserver.py` to report exact exception reasons rather than incorrectly masking context limit errors as unsupported architecture errors.
- **Split-Mode Bypass & Graph Partition Protection**: Passed `split_mode=0` (`LLAMA_SPLIT_MODE_NONE`) into `Llama` initialization and `-sm none` into `llama-server` in `serenitydevserver.py`. Prevents the GGML scheduler from treating partial CPU/GPU layer offloading as cross-device multi-GPU splits, completely preventing `GGML_SCHED_MAX_SPLIT_INPUTS` assertion crashes during hybrid execution.
- **Dynamic VRAM KV Guard for Large Architectures**: Retains full native context window and reasoning capacity for Qwen 3.8 and Nemotron 30B without arbitrary token truncation; memory safety is handled dynamically by pinning KV Cache to system RAM (`offload_kqv=False`) and scaling layer offload dynamically.
- **Virtual Environment & Python Interpreter Resolution**: Fixed Python interpreter discovery in `src/extension.ts` (`findPythonInterpreter`) to support direct `python.exe` binary paths, auto-derive `VIRTUAL_ENV` root directory and `PATH` prepending for virtualenvs, resolve `${workspaceFolder}` template variables, and fall back to VS Code's `python.defaultInterpreterPath`. Cleaned up `activate_virtualenv()` in `startup.py` to inspect active `VIRTUAL_ENV` and `sys.prefix` dynamically without hardcoded machine paths.
- **Dynamic Context Session History**: Replaced static 3-turn orchestration cap in `serenitydevserver.py` with dynamic session history retention scaled to the active context token budget.
- **Direct Model Output**: Eliminated hardcoded fallback placeholder string (`"I have completed analyzing the workspace."`) in favor of direct, unfiltered model output.
- **Font Options & UI Customization**:
  - Updated `UI_FONT_OPTIONS` and `MONO_FONT_OPTIONS` font configurations across UI themes.
  - Font packages referenced in `Misc/Fonts` with native Windows system font fallbacks.

## Version 1.6.2
- **Llama-Server Background Pipe Drain & Non-Blocking Polling**: Fixed `start_llama_server()` in serenitydevserver.py by attaching continuous daemon threads to drain `llama_server_process` `stdout` and `stderr` pipes. Eliminates OS pipe buffer saturation deadlocks and guarantees failure messages are captured cleanly during health checks.
- **Async Test Suite Integration**: Marked async test functions in `src/test/test_agent.py` with `@pytest.mark.asyncio`, allowing test suite execution across all test files.
- **Adaptive Thought Channel Closure & Zero-Response Fallback**: Fixed `StreamingThoughtFilter.flush_remaining()` and `run_orchestration` in `serenitydevserver.py` to synthesize and preserve valid final content when models complete generation without an explicit `<channel|>` closing tag. Added a safety text fallback so requests never return 0 tokens to VS Code.
- **Robust VS Code Chat Part Extraction**: Updated `provideLanguageModelChatResponse` in `src/extension.ts` to extract text from all part formats and duck-typed reference attachments.
- **Eliminated Subprocess Window Popups**: Added `creationflags=subprocess.CREATE_NO_WINDOW` across `start_llama_server` and `free_port` Windows commands (`netstat`, `taskkill`), guaranteeing 100% silent background subprocess execution without console popups.
- **Tool Workspace Path Resolution**: Implemented `resolve_workspace_path` and `get_primary_workspace_dir` in `serenitydevserver.py`. Filesystem tools (`read_file`, `list_directory`, `grep_search`, `write_file`, `insert_edit_into_file`, `replace_string_in_file`, `multi_replace_string_in_file`, `run_command`) now dynamically resolve relative paths against the active VS Code workspace folder (`request.workspace_dir` / `SERENITY_WORKSPACE_DIR`) instead of falling back to the packaged extension installation directory.
- **Nuked Model Consolidation**: Completely removed model consolidation flags, persistence, state variables, and UI controls across `serenitydevserver.py`, `serenity_config.json`, `src/extension.ts`, and Dashboard UI.
- **SerenityDev Rebranding**: Renamed planning and orchestration library views, commands, and headers to "SerenityDev" across `package.json`, `src/extension.ts`, and webviews.
- **Accurate Model Resolution & Low Memory Footprint**: Upgraded `resolve_model()` in `serenitydevserver.py` with token intersection scoring and substring matching. Short/abbreviated model names (such as `gemma-4-e2b-q2`) resolve directly to exact quantized GGUF weights (`gemma-4-E2B-it-qat-UD-Q2_K_XL`) rather than erroneously falling back to heavy supervisor models.
- **Direct Llama-CPP Streaming Fixes**: Fixed `llm.n_ctx()` call in `generate_completion_stream`, passed `type_k` and `type_v` quantized KV cache parameters (`q8_0`, `q5_1`) into `Llama` constructor, added dynamic context headroom clamping, and standardized SSE response headers with `data: [DONE]\n\n` termination.
- **Standardized Model Reporting**: Cleaned up `/api/models` and OpenAI-compatible `/v1/models` routes in `serenitydevserver.py` to dynamically report all 25+ installed GGUF models and role aliases directly to VS Code Copilot Chat and local OpenAI clients.
- **Verified Tool Calling & Standalone Boot**: Verified `serenitydevserver.py` standalone execution, port initialization with socket cleanup delay, streaming inference, and MCP tool execution (`list_directory`) via automated test suite `src/test/verify_fixes.py`.
- **Extension Package Build**: Rebuilt `SerenityDev-1.6.0.vsix` with 0 compilation errors.

## Version 1.6.1
- **Streaming Output Disaggregation**: Reorganized streaming loop in `serenitydevserver.py` to dispatch `thought`, `tool_call`, and `result` events on separate async channels, ensuring JSON blocks are parsed and yielded immediately upon closing tag detection without being blocked by long-running synchronous operations like `llama_server_response.stdout.readline()` or `mcp.run_command()`.
- **Direct MCP Tool Execution**: Bypassed `llama-server` for MCP-registered Python tools by implementing a new streaming handler that detects tool calls targeting `mcp` scopes and routes them directly through the `subprocess.Popen` managed `mcp:terminal:run_command` interface.
- **Real-Time Stream Monitoring**: Added `is_streaming` flag and `asyncio.create_task` for non-blocking monitoring of the tool execution subprocess, enabling concurrent generation of completion tokens and command output.
- **Blocking Operation Mitigation**: Wrapped `pynvml` library usage in `get_vram_info()` and `calculate_dynamic_gpu_layers()` with `try...except` blocks to gracefully handle missing or incompatible NVML installations, preventing server crashes and falling back to memory-mapped file estimates.
- **Dependency Injection Pattern**: Refactored `serenitydevserver.py` to pass the `McpServerWrapper` instance into the `LLMStreamProcessor`, facilitating seamless tool targeting without relying on global state.
- **Robust Error Handling**: Enhanced error management across the streaming pipeline, adding `try...except` blocks around file I/O, subprocess execution, and model inference to provide specific feedback and prevent abrupt server termination.

## Version 1.6.0
- **Multi-Line PTC Parsing Fix**: Fixed `extract_json` in `serenitydevserver.py` to parse full Python code blocks with `ast.parse(mode='exec')` + `ast.walk()`, enabling multi-line triple-quoted arguments (e.g. `insert_edit_into_file` with `new_content="""..."""`) to parse and execute as tool calls instead of leaking as raw text. Falls back to line-by-line parsing for simple single-line calls. [Done]
- **Config Persistence (`serenity_config.json`)**: All server engine settings (KV cache quantization, context window, GPU layers, auto-continue, active model, model consolidation, role assignments) are now persisted to `serenity_config.json` on every `/api/config` POST and automatically loaded on server startup via `load_server_config()`. [Done]
- **96k Context Window Option**: Added `98304 (96k Extended)` to `serenity.setContextSize` QuickPick in `src/extension.ts`, filling the gap between 64k and 128k. Updated explainer text to reflect 2k-256k range. [Done]
- **Eliminated Windows Terminal Flashing**: Replaced synchronous `nvidia-smi` subprocess polling with in-process `pynvml` memory queries for real-time `/api/status` queries. Cached hardware entropy in `SerenityKeyVault` and added `creationflags=subprocess.CREATE_NO_WINDOW` across all Python subprocess executions (`wmic`, `powershell`, `nvidia-smi`, `mcp:terminal:run_command`, `seal_secrets.py`). Set `windowsHide: true` on Node.js `cp.spawn` in `src/extension.ts` to guarantee completely silent, invisible background server execution. [Done]
- **Server Auto-Start & Resilient Boot Engine**: Implemented `ensureServerStarted()` in `src/extension.ts` with multi-path virtualenv detection (workspace, extension dir, user home, global `SerenityDev`), automatic port 8002 health check probing, background boot on activation, and auto-generation of sealed hardware-bound keys in `startup.py`. Added command `serenity.startServer` and offline webview banner with one-click boot. [Done]
- **Active Model Selector & Dynamic Detection Scanner**: Added live Model Selector dropdown directly into the top header of the Planning & Orchestration sidebar webview, populated with all discovered GGUFs from `models/` and custom folders. Implemented commands `serenity.selectModel` (instant active model switching) and `serenity.scanModels` (trigger directory rescan and report detected model counts). [Done]
- **Role-Based Effort Levels & Dynamic Model Mapping**: Passed Supervisor/Orchestrator effort tiers as explicit roles (`supervisor_low`, `supervisor_high`, `orchestrator_turbo`, `w1_reasoning`, `w2_code`, `w3_fast`, `w4_specialized`, `fim`). Updated `serenitydevserver.py` to route and resolve specific models per role dynamically based on execution mode. Added interactive Role Assignment modal in the Planning & Orchestration Library webview and command `serenity.setRoleModel` for instant one-click model swapping across effort levels. [Done]
- **Auto-Continue (Unlimited Iteration) Toggle**: Implemented `auto_continue` toggle parameter in `QueryRequest`, `ConfigUpdate`, and `serenitydevserver.py` allowing the multi-turn agentic orchestrator to iterate up to 500 loops until task completion without premature cutoff. Added toolbar toggle in the Planning Library sidebar and command `serenity.toggleAutoContinue`. [Done]
- **Model Reporting & Capabilities Pipeline**: Updated `/api/models` endpoint and GGUF header parser in `serenitydevserver.py` to extract native model context lengths (e.g. 262,144 / 256k tokens) and report dynamic capabilities (`toolCalling`, `imageInput`, `tools`, `vision`). Updated `provideLanguageModelChatInformation` in `src/extension.ts` and added `262144 (Ultra 256k)` to `serenity.setContextSize` quickpick. [Done]
- **Server Control Commands Suite**: Implemented interactive VS Code commands with quickpick and input workflows in `src/extension.ts` and `package.json`:
  - `serenity.restartServer`: Soft restart endpoint `/api/restart` clearing server state and inference locks.
  - `serenity.unloadModel`: Dedicated `/api/control/unload` and `/api/unload` endpoints to release `llama-server` and direct `llama-cpp-python` allocations and free GPU VRAM instantly.
  - `serenity.setKVCache`: Interactive selection for Key and Value cache quantization (`f16`, `q8_0`, `q4_0`, `q5_1`).
  - `serenity.setContextSize`: Context window configuration (`2048` to `262144` tokens) with runtime reload.
  - `serenity.setGpuLayers`: Dynamic GPU layer offload control (`Auto (VRAM Guard)`, `0 (CPU)`, `4`, `16`, `32`, `40`, `60`, `99 (All Layers)`).
  - `serenity.showMenu`: Server control quickpick menu integrating all control and status actions. [Done]
- **Planning & Orchestration Library Explainer Dialog & UI**: Added an interactive explanation modal and standalone documentation panel (`serenity.explainPlanning`) detailing the hierarchical Supervisor-Worker architecture, multi-turn tool loops, and memory governance. Added quick-action toolbar controls directly into the sidebar webview. [Done]
- **PTC Prompt Directive Enforcement**: Updated `PYTHON_TOOL_STUBS` and worker prompt execution directives in `serenitydevserver.py` to mandate executable Python function call syntax and forbid unexecuted natural language tool intent statements. [Done]
- **Tool Call Isolation & Execution Fix**: Resolved premature tool call stripping before execution. Separated `strip_thought_blocks()` from `clean_thought_and_whitespace()` in `serenitydevserver.py`, updated `extract_json()` to parse all tool call syntaxes (Native Gemma `<|tool_call>`, XML `<tool_call>`, PTC Python functions, and markdown JSON) without pre-stripping, and hardened `StreamingThoughtFilter` lookahead buffering for closing tool tags (`<tool_call|>`, `</tool_call>`). [Done]
- **Shared VRAM Guard**: Implemented dynamic context-scaled VRAM headroom calculation in `get_vram_info()` and `calculate_dynamic_gpu_layers()` in `serenitydevserver.py`. Automatically calculates compute graph and CUDA driver buffer requirements, preventing allocations from spilling past dedicated physical VRAM into Windows Shared GPU Memory paging. [Done]
- **Anti-Split Graph Protection & KV RAM Pinning**: Pinned KV cache to system RAM (`offload_kqv=False`) during partial layer offloading, Sliding Window Attention (SWA), and high-context workloads (e.g., Gemma-4 / Gemma-2 at 49k+ context), eliminating cross-device attention graph splits and resolving `GGML_ASSERT(n_inputs < GGML_SCHED_MAX_SPLIT_INPUTS)` assertion crashes. [Done]
- **Resilient Recovery Fallbacks**: Wrapped `Llama` direct instantiation in `get_llama_model()` with multi-tier recovery fallbacks (auto-halving GPU layers, disabling flash attention, and fallback to CPU mode) to guarantee uninterrupted server uptime. [Done]
- **Updated CUDA 13.3 llama_cpp Binaries**: Synced latest CUDA-compiled `llama_cpp` binaries (including 258 MB `ggml-cuda.dll`) from `SerenityPC` into workspace `.venv`. [Done]
- **Extension Packaging & Version Sync**: Bumped extension version to 1.6.0 in `package.json`, excluded TLS keys (`*.key`, `*.pem`, `*.crt`) from VSIX packaging in `.vscodeignore`, and rebuilt `SerenityDev-1.6.0.vsix` via `build_extension.py`. [Done]

## Version 1.5.9
- **Grep Search Single-File & Regex Support**: Fixed `grep_search` in `serenitydevserver.py` to support targeting single files directly alongside directory trees (`os.path.isfile`), compiled regex queries with case-insensitivity, and added fallback to literal substring matching when regex compilation fails or produces no match. [Done]
- **NVML / NVIDIA-ML-PY Warning Cleanliness**: Filtered `pynvml` `FutureWarning` in `serenitydevserver.py` at module initialization and during VRAM metric discovery so `nvidia-ml-py` metrics query cleanly without console pollution. [Done]
- **Thought Channel Real-Time Demuxing & Lookahead Buffer**: Refactored `StreamingThoughtFilter` in `serenitydevserver.py` to strictly demux internal reasoning from user-facing output buffers without swallowing direct answers or error text, implementing lookahead buffering for partial tags (`<|channel`, `<think`, `<|turn`) and eliminating blank UI dropouts in the VSCode AI window. [Done]
- **Dynamic Model Folder Configuration & UI Picker**: Replaced hardcoded model paths with dynamic candidate discovery in `serenitydevserver.py` (`get_candidate_model_dirs`, `add_custom_model_dir`), added `serenitydev.modelsPath` VSCode workspace setting in `package.json`, and added `"Add Model Folder..."` quickpick action and command (`serenity.addModelFolder`) in `src/extension.ts`. [Done]
- **Thread Safety & Process Crash Protection**: Guarded direct `llama_cpp` generation in `generate_completion_stream` with an inference thread lock (`direct_llama_lock`) and thread-safe cancellation event (`cancel_event`), eliminating race conditions and native Access Violation `0xC0000005` process segfaults on cancelled or concurrent streams. [Done]
- **Fenced JSON Tool Parsing Repair**: Updated `extract_json` in `serenitydevserver.py` to extract fenced JSON tool calls before tag sanitization, resolving supervisor routing retry loops. [Done]
- **Incomplete Tool Call Regex Hardening**: Fixed word boundary matching in `_is_incomplete_tool_call` to prevent false positive buffer stalls on words ending in `"call"`. [Done]
- **VSCode Extension Python Path Prioritization**: Configured `src/extension.ts` to prioritize workspace `.venv\Scripts\python.exe` (Python 3.12) to ensure compiled C-extensions (`llama_cpp.pyd`) load seamlessly, added support for `System` messages in Language Model Chat Provider, and wired `thought` SSE channel updates to chat progress. [Done]

## Version 1.5.8
- Restored CUDA acceleration and VRAM offloading in local Python environment (`.venv`): deployed CUDA-compiled `llama_cpp_python` binaries with `ggml-cuda.dll`, enabled dynamic GPU layer allocation and Flash Attention on NVIDIA GeForce RTX 3050. [Done]
- Integrated `nvidia-ml-py` in [requirements.txt](requirements.txt) for direct NVML VRAM hardware metrics queries. [Done]

## Version 1.5.7
- Added Windows 11 CIM/PowerShell fallback to `SerenityKeyVault.get_machine_entropy()` in `serenitydevserver.py` and `seal_secrets.py` for environments where `wmic` is deprecated or uninstalled. [Done]
- Added multi-candidate entropy fallback list (`get_entropy_candidates()`) to `SerenityKeyVault.unlock()` ensuring graceful decoding across legacy MAC, MachineGuid, and BIOS UUID combinations. [Done]
- Decoupled `seal_secrets.py` from top-level `serenitydevserver.py` imports to break circular boot dependency deadlocks when `.env` is unsealed or corrupted. [Done]
- Integrated automated virtual environment (`.venv` / `venv`) activation across startup workflows in `startup.py`: `activate_virtualenv()` dynamically discovers local virtual environments, injects site-packages into `sys.path`, sets `VIRTUAL_ENV`, and prepends the virtual binary directory to `PATH`. [Done]
- Updated `start_native_mcp.py` to run environment and virtualenv validation before importing server and crypto libraries. [Done]
- Enhanced VSCode extension (`src/extension.ts`) server spawning to auto-detect workspace/extension `.venv` Python executables and propagate `VIRTUAL_ENV` and updated `PATH` to child processes. [Done]
- Created cross-platform launcher scripts for standard and MCP servers (`start_server.bat`, `start_server.ps1`, `start_server.sh`, `start_mcp.bat`, `start_mcp.ps1`, `start_mcp.sh`). [Done]

## Version 1.5.6
- Implemented Programmatic Tool Calling (PTC) & Clean Stubs paradigm (arXiv:2608.06370v1): transitioned tool declarations in prompts and chat templates from verbose Gemma pseudo-JSON tags to typed Python function stubs (`PYTHON_TOOL_STUBS`). [Done]
- Added AST-based Python function call parsing (`_parse_python_func_call` and `extract_json`) in `serenitydevserver.py` supporting both standard Python invocation syntax (`read_file(...)`, `run_command(...)`, code blocks) and backward-compatible JSON/native tags. [Done]
- Fixed VSCode tool calling visualization in `src/extension.ts`: enabled `supportHtml: true` and `isTrusted: true` in `createSafeMarkdown()` so collapsible `<details>` and formatted execution summary cards render natively in VSCode Markdown chat. [Done]
- Enhanced tool execution streaming across Standalone (Path A) and Supervisor (Path B) to yield formatted `<details>` collapsible cards with parameters, execution status, and output previews into the client SSE stream. [Done]
- Created unit tests in `src/test/test_ptc_parsing.py` validating Python function call, code block, and JSON fallback parsing. [Done]

## Version 1.5.5
- Comprehensive security hardening across extension & server: HTML entity escaping for webview inputs & proof badges, `createSafeMarkdown` helper (`isTrusted=false`, `supportHtml=false`), `shell=False` list-argument subprocess execution with security notes on affected modules, `validate_path_containment` with symlink & user-allowed dir resolution, robust `extract_json` parser, and async lock synchronization. [Done]
- Resolved tool call chat stream leakage in `serenitydevserver.py`: tool execution events now route as `type: "progress"` updates during orchestration streaming instead of cluttering main markdown content streams or truncating `/ask` JSON responses. [Done]
- Fixed syntax compilation error in VSCode extension (`src/extension.ts`): removed stray `pip uninstall bandit` command string from source. [Done]
- Completed Android Studio & JetBrains IDE plugin implementation in `IntelliJ.kt`: added interactive prompt input dialogs via `Messages.showInputDialog()`, thread-safe editor buffer replacements using `WriteCommandAction.runWriteCommandAction()`, and user error popups for offline devserver detection. [Done]
- Enhanced `clean_thought_and_whitespace()` in `serenitydevserver.py` to strip unhandled native `<|tool_call|>` and `call:...` tags from final synthesized outputs. [Done]
- Fixed TypeScript syntax & parsing errors in `src/extension.ts`: converted unescaped template literal backticks inside `parseProofBadges` webview HTML generator to single-quoted string concatenation. [Done]
- Fixed infinite hang during `llama-server` process startup in `serenitydevserver.py`: replaced `subprocess.DEVNULL` with `subprocess.PIPE` stdout/stderr capture, added `poll()` status checks inside health polling loop, migrated blocking `urllib.request` health checks to non-blocking `httpx.AsyncClient`, fixed invalid `-fa` flag syntax to `-fa on`, removed problematic `--model-draft` and `--mmproj` flags causing architecture load crashes (`dflash`), and added graceful `llama_cpp` fallback / error reporting when `llama-server` cannot load unsupported GGUF architectures (`muse-glimmer`). [Done]

## Version 1.5.4
- Created `dispatch_tool_call()` unified tool execution engine in `serenitydevserver.py`, consolidating tool execution logic across Standalone (Path A), Supervisor Pipeline (Path B), Worker Inner Tool Loop, and the MCP HTTP endpoint (`/mcp`). [Done]
- Hardened `StreamingThoughtFilter` and `_strip_tool_call_tags()` in `serenitydevserver.py` to buffer incomplete tag prefixes (`call:`, `<|tool_call`) and suppress raw JSON markdown blocks (`action: "call_tool"`) from leaking into user chat streams. [Done]
- Standardized line-range parsing (`parse_read_file_args`) and automatic output truncation across `read_file`, `list_directory`, and `grep_search` to prevent context window bloat during deep codebase exploration. [Done]
- Updated dynamic Llama-CPP context reload threshold calculation (`generate_completion_stream`) to expand in 8,192 token increments, eliminating frequent model reloads during conversation turns. [Done]

## Version 1.5.3
- Added edit proof calculation (`edited:filename-del+add`) and pre-edit snapshot backups (`backup_id`) across standalone (Path A) and supervisor (Path B) file edit tools (`write_file`, `replace_string_in_file`, `insert_edit_into_file`, `multi_replace_string_in_file`) in `serenitydevserver.py`. [Done]
- Implemented `/api/edit/revert` and `/api/edit/keep` endpoints in `serenitydevserver.py` to restore pre-edit file buffers or release backup snapshots on demand. [Done]
- Added interactive inline Keep (`✓ Kept`) and Reject (`❌ Reverted`) proof badge cards in VSCode chat webview (`src/extension.ts`) with postMessage IPC to server revert/keep endpoints. [Done]
- Standardized `/plan` slash command and plan generation mode with task list checkbox formatting (`- [ ] Task N`) and state tracking in `active_system_plan` (`serenitydevserver.py`). [Done]
- Fixed response assembly in `/ask` endpoint (`serenitydevserver.py`) and updated `IntelliJ.kt` so Android Studio receives formatted execution summaries with tool edit details instead of raw model signature headers ("Generated by gemma-4..."). [Done]

## Version 1.5.2

- Resolved git merge conflicts and syntax errors in `package-lock.json` across devDependencies, engine limits, and transitive dependency overrides. [Done]
- Added `diff` (`^8.0.3`) and `mocha` (`^12.0.0`) overrides to `package.json` to patch `jsdiff` DoS vulnerability (GHSA-73rr-hh4g-fpgx). [Done]
- Added `brace-expansion` override (`^5.0.8`) to `package.json` to enforce security patch for nested dependency resolution. [Done]
- Hardened `axios` against inherited prototype proxy/auth bypass (GHSA-gcfj-64vw-6mp9 / GHSA-xj6q-8x83-jv6g): normalized request configs in `Axios.prototype.request` via `mergeConfig` and `dispatchRequest` using null-prototype own-property checks, and restricted `setProxy` and `mergeConfig` map parsing to own properties (`proxy`, `auth`). [Done]
- Patched CWE-407 quadratic complexity / DoS vulnerability in `node_modules/shell-quote` (`parse.js`): replaced $O(n^2)$ `acc.concat` in `.reduce()` with linear `forEach`/`push` accumulator mutation and added defensive input length cap (`MAX_INPUT_LENGTH = 1,000,000`). [Done]
- Patched CWE-93 CRLF injection vulnerability (GHSA-hmw2-7cc7-3qxx) in `node_modules/form-data`: escaped `\r`, `\n`, and `"` as `%0D`, `%0A`, and `%22` in `_multiPartHeader` field names and `_getContentDisposition` filenames. [Done]
- Fixed raw native tool call leakage in `StreamingThoughtFilter` (`serenitydevserver.py`): replaced non-greedy regex stripping with `_strip_tool_call_tags()` using `_find_balanced_brace()` for brace-balanced argument parsing, added partial tool call stream buffering to prevent premature chunk flushing across boundaries, and added `[Tool Filter]` logging for stripped tool call text. [Done]
- Added standalone mini agentic tool loop (Path A) in `serenitydevserver.py`: after each generation, `extract_json()` detects native `<|tool_call>call:X{...}<tool_call|>` output; if a tool call is found, it is dispatched inline (all filesystem + terminal tools, full write access, security-gated), result appended to context, and re-generated. Loop capped at 8 iterations with duplicate call guard. Fixes Gemma-4 native tool calls leaking as plaintext and ending chat. [Done]
- Added `bash`, `sh`, `shell`, `run` aliases → `mcp:terminal:run_command` in target normalizer (`serenitydevserver.py`) to handle Gemma-4's `call:Bash{command:...}` tool call syntax. [Done]
- Added per-worker inner tool loop (Phase 2, Path B) in `serenitydevserver.py`: workers can now resolve native tool calls emitted mid-generation (up to 8 iterations, duplicate guard, full tool dispatch), appending results to worker context before re-generating. [Done]
- Added worker delegation caps in `serenitydevserver.py` supervisor loop: Supervisor Low = max 3 worker delegations per run; Supervisor High = max 5; Orchestrator/Turbo = unlimited. [Done]

## Version 1.5.1

- Fixed native tool call regex parsing in `extract_json()` (`serenitydevserver.py`) to support end tag variants like `<tool_call|>` / `<|tool_call|>` and sanitize template quote escape artifacts (`<|"|>`) prior to JSON deserialization. [Done]
- Added `shutil.which` resolution and `LLAMA_SERVER_BIN` environment variable lookup in `start_llama_server` (`serenitydevserver.py`) to resolve `FileNotFoundError: [WinError 2]` when `llama-server` binary is missing from PATH. [Done]
- Configured mode effort levels in `serenitydevserver.py`: Low Mode (8 max steps, low-resource efficiency), High Mode (25 max steps, full reasoning), and Autonomous Turbo Orchestrator Mode (100 max steps for nigh-indefinite sub-agent delegation, plan oversight, and tool execution). [Done]
- Adjusted duplicate tool call guard thresholds: allowed up to 5 identical retries for terminal polling/test commands (`run_command`) and 3 for identical file operations before breaking loop to Worker W1. [Done]
- Cleaned up model display names in `/api/models` (`serenitydevserver.py`) and `package.json`: removed redundant `Serenity:` prefix from model names, labeled Orchestrator as `Orchestrator - Turbo Mode`, and updated vendor display name to `SerenityDev`. [Done]
- Hardened `COMMAND_RULES` in `serenitydevserver.py`: explicitly blacklisted `python -c`, `python -i`, and bare `python`, while explicitly whitelisting `python --version`, `python -m pip (list|check)`, script execution (`python <script>.py`), and module entry points (`python -m <module>`). [Done]
- Implemented real-time `<details>` block streaming in `serenitydevserver.py` during orchestration, streaming tool args, status icons, and raw output blocks directly to VS Code Copilot Chat UI to eliminate blank "Analyzing" delays. [Done]

## Version 1.5.0
- Overhauled `extract_json()` and added `normalize_tool_action()` helper in `serenitydevserver.py` to parse JSON array tool call structures (`[{"tool_name": "...", "args": {...}}]`), extract non-standard schema keys (`tool_name`, `name`, `tool`, `function`, `args`, `arguments`, `parameters`), and eliminate raw tool call JSON string leakage in chat stream outputs. [Done]
- Hardened MCP tool execution parameter fallbacks in `execute_mcp_tool_call()` and supervisor tool handlers (`file_path` -> `path`, `replace_string` / `replacement` -> `new_content`, `search_string` / `old_content` -> `target_content`) in `serenitydevserver.py`. [Done]
- Hardened `SerenityKeyVault` with composite multi-factor hardware entropy (OS MAC, Windows `MachineGuid`, BIOS UUID) to prevent user-space MAC address spoofing attacks, squeezed 96-bit nonces directly from SHAKE-256 to prevent GCM nonce reuse catastrophes, enforced constant-time digest comparisons (`hmac.compare_digest`), implemented `SessionRotationManager` with encrypted state preservation/resumption, added `/api/session/rotate` and `/api/session/status` endpoints, and launched an autonomous downtime session rotation loop (default 10-minute idle threshold). [Done]
- Limited server process permissions & .env rogue agent isolation. Added is_path_allowed checks to read/write/edit/grep tools, blacklisted .env in command execution rules, filtered list_directory, and sanitized subprocess environment. [Done]
- Fixed LOCAL_API_KEY structure in dotenv loading & fallback to prevent ValueError startup crash and handle local key configuration. [Done]
- Implemented SerenityKeyVault with SHA3-512 & SHAKE-256 (Keccak XOF) hardware MAC entropy binding for pqc_v1: key blobs. [Done]
- Added PQCEnforcementMiddleware for request signature and 30s sliding window replay protection. [Done]
- Created startup.py & config_guard.py for strict environment validation; enforced zero fallback key policy in serenitydevserver.py (fails fast if LOCALAPIKEY is missing or unencrypted). [Done]
- Cleaned up and updated .gitignore rules (added build/test/venv/cache patterns, unignored .env.example template). [Done]
- Created seal_secrets.py CLI tool to generate hardware-bound PQC key blobs (`pqc_v1:...`) with MAC + SHA3-512 + SHAKE-256 entropy. [Done]
- Updated .vscodeignore to exclude .env, .venv, scratch, and cache files from VSIX packaging. [Done]
- Updated build_extension.py to calculate and output the absolute VSIX file path on successful build. [Done]
- Added Ollama & OpenAI API compatibility routes (`/api/tags`, `/api/version`, `/v1/models`, `/v1/models/{model_id}`, `/v1/chat/completions`, `/health`) and `CORSMiddleware` in `serenitydevserver.py` to prevent 404 errors and resolve client HTTP upgrade/preflight edge cases. [Done]
- Re-encrypted LOCAL_API_KEY in .env using encrypt_key.py bound to current machine hardware MAC entropy to resolve cryptography.exceptions.InvalidTag error. [Done]
- Added graceful `asyncio.CancelledError` handling across completion streaming, OpenAI compatibility routes, and supervisor loops in `serenitydevserver.py` to prevent task group tracebacks on client disconnections. [Done]
- Allowed absolute and drive-qualified workspace directory paths from Android Studio and VS Code plugins in `validate_workspace_path` and `run_orchestration` in `serenitydevserver.py`. [Done]
- Expanded native tool call parsing in `extract_json` in `serenitydevserver.py` to match tag variants like `<channel|><|tool_call>call:read_file{...}` and prevent orchestrator stalling. [Done]
- Implemented `get_vram_info()` in `serenitydevserver.py` using `pynvml` & `nvidia-smi` to track Total VRAM, Free VRAM, and Self Process VRAM (`free + self_used`) for accurate dynamic GPU offloading. [Done]
- Added `parse_read_file_args()` in `serenitydevserver.py` supporting all line range parameters (`start_line`, `startLine`, `start`, `line`, `range`, `path:1520`, `path around line 1520`). [Done]
- Added tool target normalization routing in `serenitydevserver.py` to map model tool aliases (`search_files` -> `grep_search`, `list_files` -> `list_directory`, etc.). [Done]
- Implemented tool target namespace prefix stripping in `serenitydevserver.py` (e.g. `google:mcp:code_interpreter:read_file` -> `read_file`) to ensure tool call execution across custom client schemas. [Done]
- Created and refactored `SERENITY.md` specification document with Caveman Principle, Ponytail Laziness Ladder, tool target schemas, and execution pipeline rules. [Done]
- Merged `src/Serenity.md` manifest into root `SERENITY.md` (adding Offload-then-Load OTL protocol, memory workaround specs, sub-agent logic flows, and tool optimization matrix). [Done]
- Updated `clean_thought_and_whitespace()` in `serenitydevserver.py` with robust regexes to strip pipe-wrapped think/thought tags (`<|think|>`, `<|thought|>`, `<|channel|>thought`) and prevent thought-trace JSON leakage from breaking tool calls. [Done]
- Removed duplicate leading `<bos>` tags from all prompt templates in `serenitydevserver.py` to eliminate `llama.py` duplicate BOS runtime warnings and preserve chat template token alignment. [Done]
- Updated `StreamingThoughtFilter` to initialize with `start_in_thought=True` by default and clean out unneeded native tool call tags during worker Markdown output streaming. [Done]
- Fixed f-string literal brace escaping in `review_prompt` in `serenitydevserver.py` (`{{` and `}}`) to resolve `ValueError: Invalid format specifier` runtime stream crash. [Done]
- Added parameter key fallbacks (`search_string`, `replace_string`, `old_content`, `new_content`, `target`, `replacement`) to `replace_string_in_file` handler in `serenitydevserver.py`. [Done]
- Reset `max_tool_loops` default to 10 (Low mode) / 30 (High mode) in `serenitydevserver.py`, and added optional `max_steps` parameter support in `QueryRequest` so clients can customize execution depth. [Done]
- Implemented `executed_tool_calls` signature tracking and duplicate tool call interception in `serenitydevserver.py` to block models from repeatedly re-reading identical files. [Done]
- Updated `list_directory` handler in `serenitydevserver.py` to parse and list subdirectories (`path`, `directory`, `folder`) instead of hardcoding `.`, allowing models to inspect subfolders like `gradle` or `app`. [Done]
- Hardened all MCP tool handlers in `serenitydevserver.py`: added auto-creation of parent directories (`os.makedirs`) in `write_file`, parameter key fallbacks across `insert_edit_into_file` and `multi_replace_string_in_file`, and directory scoping (`path`/`dir`) for `grep_search`. [Done]
- Added OpenAI `/v1/responses`, `/responses`, `/v1/completions`, `/completions`, and `/chat/completions` API compatibility endpoints to `serenitydevserver.py` to fix Android Studio, JetBrains, and VS Code IDE 404 connection errors. [Done]
- Updated tool matrix in `src/SERENITY.md` to document optional subdirectory `path` parameter support for `list_directory`. [Done]
- Implemented HTTPS-enforced StreamableHTTP Model Context Protocol (MCP) endpoint (`@app.api_route("/mcp")`) in `serenitydevserver.py` supporting `initialize`, `tools/list`, `tools/call`, `ping`, and `notifications/initialized` for Google AI Edge Gallery and external MCP clients. [Done]
- Created `start_native_mcp.py` to run custom native HTTPS MCP server directly on LAN IP (`0.0.0.0:8443`) with PQC hardware-seeded Local Root CA (`rootCA.pem`) and SHA-384 signed TLS certificates for Android trust without third-party tunnel services. [Done]
- Updated `.gitignore` to exclude TLS certificates, keys (`*.pem`, `*.key`, `rootCA.*`, `cert.*`), and credential files from git version control. [Done]
- Cleaned up rule redundancy between `.agents/AGENTS.md` and `src/SERENITY.md`: established `.agents/AGENTS.md` as the auto-injected systemic rulebook, and updated `src/SERENITY.md` to reference `.agents/AGENTS.md` while maintaining technical architecture specifications. [Done]
- Added `cap_n_ctx_for_model()` in `serenitydevserver.py` to auto-cap context allocations (`n_ctx`) to model-specific training limits (e.g. 8192 max for CodeGemma models), eliminating `n_ctx_seq > n_ctx_train` context overflow warnings. [Done]
- Added `/mcp` GET/POST Streamable HTTP JSON-RPC 2.0 endpoints with PQC Bearer token auth in `serenitydevserver.py`. Refactored `start_native_mcp.py` for HTTPS-only security with auto-serve `rootCA.pem` HTTP downloader on port 8080. Hardened `verify_mcp_auth` for flexible token headers (`Authorization: Bearer <token>`, `Authorization: <token>`, `Bearer: <token>`, `?token=`) and allowed optional GET discovery probes for Edge Gallery initialization. [Done]
- Enforced strict role separation in `serenitydevserver.py` and `src/SERENITY.md`: Supervisor functions as Planner & Architect (`create_or_update_plan`, task decomposition, review), while Workers function as pure Executors (tool operations, direct code synthesis, ultra-terse summary for Supervisor without chatter). [Done]
- Updated model registry (`/api/models`) and startup logs in `serenitydevserver.py` to assign the `Agent` role to registered/discovered models (e.g. `Serenity: <model> (Agent)`), reserving the `Worker` title strictly for explicit delegation phases by the Supervisor. [Done]
- Added `unload_direct_llama_model = unload_llama_model` function alias in `serenitydevserver.py` to resolve `NameError: name 'unload_direct_llama_model' is not defined` runtime stream failure during model reloading. [Done]
- Updated `/api/status` endpoint in `serenitydevserver.py` with non-blocking `query_nvidia_smi_sync()` executed in `asyncio.to_thread` with tight timeout (1.5s) and `cached_gpu_memory` fallback, resolving `subprocess.TimeoutExpired` crashes when `nvidia-smi` blocks on CUDA context locks. [Done]
- Updated optional `llama_cpp` import in `serenitydevserver.py` to check `importlib.util.find_spec("llama_cpp")` before loading, preventing IDE debuggers from breaking on unhandled `ModuleNotFoundError` exceptions. [Done]
- Fixed model unloading hangs in `unload_llama_model()` and `unload_llama_server()` by invoking explicit `.close()`, `del`, and 2s timeout fallbacks before garbage collection. [Done]
- Redesigned Orchestration Report output formatting in `serenitydevserver.py` using native GFM Markdown and `<details open>` collapsible blocks, ensuring clean layout rendering in VS Code and Android Studio IDE clients. [Done]
- Fixed host string literal in `start_native_mcp.py` (`host="0.0.0.0"`), resolving socket `[Errno 11001] getaddrinfo failed` startup crashes. [Done]
- Added automatic `free_port()` cleanup in `start_native_mcp.py` to auto-terminate zombie processes occupying ports 8443 or 8080 on Windows (`Errno 10048 WSAEADDRINUSE`) with `subprocess.run` exit code handling. [Done]

## Version 1.4.20 2026-07-20 
- Gemma-4 Chat templates updated to the july release, boasting improved benchmark scores, tool call handling, and thought handling.
- added compatibility with Windows Smart App Control and localized cache
- cleared up workflow and added TODO to CHANGELOG.

## [Version 1.0.2]
- Initial commit

### To-Do List: (Items marked [Done] must be tested and verified, then they will be crossed out and added above)

2. kv cache compression settings (add to UI and verify it works / changes) [Done] 

3. separate values for k and v: fp16, q8_0, q5_1, q5_0, q4_0, turbo4_tcq, turbo3_tcq, turbo2_tcq [Done] 

4. implement terminal command whitelist / blacklist filtering in devserver for run_command. [Done]

6. ensure for each task and worker the temp and such is set properly thruout. [Done] 

7. Adapted gork-build Rust architecture to improve this codebase. Added: 1) Tool-Pair-Safe context trimming, 2) Workspace/Session prompt queue manager & decongestion, 3) Sliding-window CircuitBreaker for API/tool resilience. Annotated Rust-exclusive features (Alacritty PTY handles, Ratatui TUI rendering, D-Bus sleep listeners). [Done]

8. fix the extension icon not showing up in VSCode.

9. map MOE router sizes
test and learn gemma-4 params. figure out: what works best for coding? what has the lowest probability of skipping the response/ what parameters provide the most complete and accurate response?
add git commands to harness

10. review FIM handling and VRAM usage; let it be on unless VRAM is to be saturated especially by a large LLM being loaded. load FIM if there is space, auto-offload for Orchestrator / Supervisor and secondary routing phases.
11.  Smart App Control & Cache Localization:
   - Localize TEMP/TMP and CUDA compiler cache paths to the workspace to bypass Windows security policy blocks.
   - Ensure all subprocess backends (MSVC, CMake, Pip, PyTorch, Triton) respect the localized variables. [Done] 
"when running tests, if it involves significant VRAM/RAM usage (such as testing output of a coding agent or running like tests for LLMs), it is acceptable to create a script that runs a test then re-wakes the model for parsing the result, specifically as a workaround for memory constraints." [Done] 

TBD:

- make auto-pushing verified updates a thing. 
- auto-log git changes before pushing.

- test and learn gemma-4 params. figure out: what works best for coding? what has the lowest probability of skipping the response / what parameters provide the most complete and accurate response?
- introduce workspace-specific buckets for proper queue decongestion

- clearing irrelevant queue congestion

- for main.py (serenitydevserver.py): decide upon relevancy, consider an auto-param adjustment mode that does NOT override settings, but creates a temp state that bases off the persona settings, but adjusts (ie. lowers temp for coding, adjusts for content flow being multimodal, text, analysis and data handling, etc.)

- add git commands to harness (Note: harness/tests currently exist in SerenityPC workspace)

- update README and create LICENSE.md
