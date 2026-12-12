/**
 * Chat webview HTML for the SerenityDev sidebar panel.
 *
 * Reconstructed 2026-12-12: src/extension.ts (PQC v2 split, ce6c4bc) imports
 * getChatWebviewHtml from ./workbench/chatWebviewHtml.js, but the module was never
 * committed. This file restores the verbatim HTML template from the pre-split
 * src/extension.ts (ce6c4bc~1, _getHtmlForWebview). Its postMessage protocol was
 * verified compatible with the current extension.ts handler (all 27 posted types
 * are accepted by the current onDidReceiveMessage switch).
 */
export function getChatWebviewHtml(): string {
    return `<!DOCTYPE html>
        <html lang="en">
        <head>
            <meta charset="UTF-8">
            <style>
                :root {
                    --card-bg: var(--vscode-editor-inactiveSelectionBackground, rgba(255,255,255,0.06));
                    --border-color: var(--vscode-widget-border, rgba(255,255,255,0.12));
                    --accent-color: #3b82f6;
                    --autonomy-color: #eab308;
                }
                * { box-sizing: border-box; }
                body {
                    font-family: var(--vscode-font-family, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif);
                    color: var(--vscode-editor-foreground);
                    padding: 8px;
                    font-size: 11px;
                    display: flex;
                    flex-direction: column;
                    height: 100vh;
                    margin: 0;
                    background: transparent;
                }
                #chatContainer { display: flex; flex-direction: column; height: 100%; width: 100%; overflow: hidden; }
                
                /* Header */
                .header-bar { display: flex; justify-content: space-between; align-items: center; padding-bottom: 6px; border-bottom: 1px solid var(--border-color); margin-bottom: 6px; }
                .title-group { display: flex; align-items: center; gap: 6px; font-weight: 700; font-size: 12px; }
                .status-badge { font-size: 10px; font-weight: 600; padding: 2px 8px; border-radius: 12px; display: inline-flex; align-items: center; gap: 4px; transition: all 0.2s ease; user-select: none; cursor: pointer; }
                .status-online { background: rgba(34, 197, 94, 0.15); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.4); }
                .status-online:hover { background: rgba(34, 197, 94, 0.3); }
                .status-offline { background: rgba(239, 68, 68, 0.15); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.4); }
                .status-offline:hover { background: rgba(239, 68, 68, 0.3); }

                /* Controls Grid */
                .controls-container { display: flex; flex-direction: column; gap: 4px; margin-bottom: 6px; background: var(--card-bg); padding: 6px; border-radius: 6px; border: 1px solid var(--border-color); }
                .controls-row { display: flex; align-items: center; gap: 6px; }
                .control-group { display: flex; align-items: center; gap: 4px; flex: 1; min-width: 0; }
                .control-label { font-size: 10px; opacity: 0.8; white-space: nowrap; font-weight: 500; }
                .control-select, .control-input {
                    flex: 1;
                    min-width: 0;
                    background: var(--vscode-input-background);
                    color: var(--vscode-input-foreground);
                    border: 1px solid var(--vscode-input-border, var(--border-color));
                    border-radius: 4px;
                    padding: 3px 5px;
                    font-size: 10.5px;
                    font-family: inherit;
                }
                .control-select:focus, .control-input:focus { outline: 1px solid var(--vscode-focusBorder); border-color: var(--vscode-focusBorder); }
                
                /* Toolbar */
                .toolbar { display: flex; flex-wrap: wrap; gap: 4px; padding-bottom: 6px; border-bottom: 1px solid var(--border-color); margin-bottom: 6px; }
                .tool-btn {
                    background: var(--vscode-button-secondaryBackground, rgba(255,255,255,0.08));
                    color: var(--vscode-button-secondaryForeground, var(--vscode-foreground));
                    border: 1px solid var(--border-color);
                    font-size: 10px;
                    padding: 3px 8px;
                    border-radius: 4px;
                    cursor: pointer;
                    display: inline-flex;
                    align-items: center;
                    gap: 3px;
                    font-weight: 500;
                    transition: all 0.15s ease;
                }
                .tool-btn:hover { background: var(--vscode-button-hoverBackground); color: var(--vscode-button-foreground); }
                .tool-btn.primary { background: var(--vscode-button-background); color: var(--vscode-button-foreground); font-weight: 600; }
                .tool-btn.accent { background: #8b5cf6; color: #ffffff; }
                .tool-btn.autonomy { background: rgba(234, 179, 8, 0.2); color: #facc15; border-color: rgba(234, 179, 8, 0.4); font-weight: 600; }
                .tool-btn.active { background: #10b981; color: white; }

                /* Chat Output */
                #output { flex: 1; overflow-y: auto; padding: 4px; margin-bottom: 6px; display: flex; flex-direction: column; gap: 8px; }
                .msg { padding: 8px 10px; border-radius: 6px; line-height: 1.45; word-break: break-word; }
                .msg.user { background: var(--vscode-button-background); color: var(--vscode-button-foreground); align-self: flex-end; max-width: 85%; }
                .msg.agent { background: var(--card-bg); border: 1px solid var(--border-color); align-self: flex-start; width: 100%; }
                
                /* Thought Accordion & Subagent Cards */
                details.thought-box {
                    background: rgba(0, 0, 0, 0.25);
                    border: 1px solid var(--border-color);
                    border-radius: 4px;
                    padding: 4px 8px;
                    margin: 6px 0;
                    font-family: var(--vscode-editor-font-family, monospace);
                    font-size: 10px;
                }
                details.thought-box summary { cursor: pointer; color: #a78bfa; font-weight: 600; user-select: none; }
                details.thought-box pre { margin: 4px 0 0 0; white-space: pre-wrap; color: #94a3b8; }
                
                .subagent-card {
                    background: rgba(59, 130, 246, 0.1);
                    border-left: 3px solid #3b82f6;
                    padding: 6px 8px;
                    margin: 4px 0;
                    border-radius: 0 4px 4px 0;
                    font-size: 10px;
                }
                .routing-box {
                    font-family: var(--vscode-editor-font-family, monospace);
                    font-size: 10px;
                    background: rgba(0,0,0,0.25);
                    border-left: 3px solid var(--vscode-textLink-foreground, #38bdf8);
                    padding: 6px 8px;
                    margin-top: 6px;
                    border-radius: 0 4px 4px 0;
                }

                /* Input Area */
                #inputContainer { display: flex; gap: 4px; align-items: flex-end; }
                textarea#promptInput {
                    flex: 1;
                    background: var(--vscode-input-background);
                    color: var(--vscode-input-foreground);
                    border: 1px solid var(--vscode-input-border, var(--border-color));
                    resize: none;
                    border-radius: 6px;
                    font-family: inherit;
                    font-size: 11.5px;
                    padding: 6px 8px;
                    min-height: 34px;
                    max-height: 120px;
                }
                textarea#promptInput:focus { outline: 1px solid var(--vscode-focusBorder); }
                .action-btn {
                    padding: 6px 12px;
                    border-radius: 6px;
                    font-weight: 600;
                    font-size: 11px;
                    border: none;
                    cursor: pointer;
                    height: 34px;
                }
                .action-btn.ask { background: var(--vscode-button-background); color: var(--vscode-button-foreground); }
                .action-btn.ask:hover { background: var(--vscode-button-hoverBackground); }
                .action-btn.clear { background: var(--vscode-button-secondaryBackground, #475569); color: var(--vscode-button-secondaryForeground, white); }

                /* Memory Modal */
                .modal-overlay {
                    display: none;
                    position: fixed;
                    top: 0; left: 0; right: 0; bottom: 0;
                    background: rgba(0,0,0,0.65);
                    z-index: 100;
                    padding: 12px;
                    backdrop-filter: blur(2px);
                }
                .modal-content {
                    background: var(--vscode-editor-background, #1e1e1e);
                    border: 1px solid var(--border-color);
                    border-radius: 8px;
                    height: 90vh;
                    display: flex;
                    flex-direction: column;
                    padding: 12px;
                    gap: 8px;
                }
                .memory-list { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; }
                .memory-item { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 6px; padding: 6px 8px; display: flex; flex-direction: column; gap: 2px; }
                .memory-item-header { display: flex; justify-content: space-between; align-items: center; }
                .memory-cat-tag { font-size: 9px; text-transform: uppercase; background: rgba(59, 130, 246, 0.2); color: #60a5fa; padding: 1px 5px; border-radius: 3px; font-weight: 600; }
                .memory-del-btn { background: transparent; border: none; color: #f87171; cursor: pointer; font-size: 11px; padding: 0 4px; }
                .memory-del-btn:hover { color: #ef4444; }
            </style>
        </head>
        <body>
            <div id="chatContainer">
                <div class="header-bar">
                    <div class="title-group">
                        <span>🧠 SerenityDev Core</span>
                    </div>
                    <span id="serverStatusBadge" class="status-badge status-offline" onclick="toggleServerState()" title="Click to toggle SerenityDev server">🔴 Offline (Click to Start)</span>
                </div>

                <!-- Controls Grid Row 1: Model, Reasoning, Limits -->
                <div class="controls-container">
                    <div class="controls-row">
                        <div class="control-group" style="flex: 2;">
                            <span class="control-label">Model:</span>
                            <select id="activeModelSelect" class="control-select" onchange="onModelChange(this)">
                                <option value="">Detecting models...</option>
                            </select>
                        </div>
                        <div class="control-group" style="flex: 1.2;">
                            <span class="control-label">Reasoning:</span>
                            <select id="reasoningSelect" class="control-select" onchange="onReasoningChange(this)">
                                <option value="low">Low (Concise)</option>
                                <option value="medium" selected>Medium (Standard)</option>
                                <option value="high">High (Deep)</option>
                                <option value="xhigh">XHigh (Max)</option>
                            </select>
                        </div>
                        <div class="control-group" style="flex: 1.2;">
                            <span class="control-label">Limit:</span>
                            <select id="limitTierSelect" class="control-select" onchange="onLimitTierChange(this)">
                                <option value="default" selected>Default (16)</option>
                                <option value="low">Low (8)</option>
                                <option value="medium">Medium (25)</option>
                                <option value="high">High (50)</option>
                                <option value="autonomy">⚡ Autonomy (∞)</option>
                            </select>
                        </div>
                    </div>

                    <!-- Controls Grid Row 2: KV Quant (K/V), Context, GPU Layers, Auto-Cont -->
                    <div class="controls-row">
                        <div class="control-group">
                            <span class="control-label">K:</span>
                            <select id="kvSelectK" class="control-select" onchange="onKVChange()">
                                <option value="f16" selected>f16</option>
                                <option value="q8_0">q8_0</option>
                                <option value="q5_1">q5_1</option>
                                <option value="q5_0">q5_0</option>
                                <option value="q4_0">q4_0</option>
                                <option value="turbo4_tcq">turbo4_tcq</option>
                            </select>
                        </div>
                        <div class="control-group">
                            <span class="control-label">V:</span>
                            <select id="kvSelectV" class="control-select" onchange="onKVChange()">
                                <option value="f16" selected>f16</option>
                                <option value="q8_0">q8_0</option>
                                <option value="q5_1">q5_1</option>
                                <option value="q5_0">q5_0</option>
                                <option value="q4_0">q4_0</option>
                                <option value="turbo4_tcq">turbo4_tcq</option>
                            </select>
                        </div>
                        <div class="control-group">
                            <span class="control-label">Ctx:</span>
                            <select id="ctxSelect" class="control-select" onchange="onCtxChange(this)">
                                <option value="2048">2k</option>
                                <option value="4096">4k</option>
                                <option value="8192">8k</option>
                                <option value="16384" selected>16k</option>
                                <option value="32768">32k</option>
                                <option value="65536">64k</option>
                                <option value="131072">128k</option>
                                <option value="262144">256k</option>
                            </select>
                        </div>
                        <div class="control-group">
                            <span class="control-label">GPU:</span>
                            <input type="text" id="gpuLayersInput" class="control-input" placeholder="Auto (-1) or 0-99" title="Type -1 for Auto, 0 for CPU, or any layer count" onchange="onGpuLayersChange(this)" />
                        </div>
                        <button id="autoContBtn" class="tool-btn" onclick="toggleAutoCont()" title="Toggle Auto-Continue unlimited loops">♾️ Auto-Cont</button>
                    </div>

                    <!-- Controls Grid Row 3: Permission Level, 5-Stage Workflow, Repeat Guard, Auto-Param, Auto-Detect, Air-Gap -->
                    <div class="controls-row">
                        <div class="control-group" style="flex: 1.5;">
                            <span class="control-label">Perm:</span>
                            <select id="permissionSelect" class="control-select" onchange="onPermissionChange(this)">
                                <option value="read_only">Read-Only (Observe)</option>
                                <option value="edit">Edit Files (No Cmds)</option>
                                <option value="ask_command" selected>Ask Before Cmds</option>
                                <option value="full_auto">Full Auto</option>
                            </select>
                        </div>
                        <div class="control-group" style="flex: 0.9;">
                            <span class="control-label">Repeat:</span>
                            <select id="repeatSelect" class="control-select" onchange="onRepeatChange(this)">
                                <option value="lazy" selected>Lazy</option>
                                <option value="hyper">Hyper</option>
                                <option value="off">Off</option>
                            </select>
                        </div>
                        <button id="workflowBtn" class="tool-btn" onclick="toggleWorkflow()" title="Optional 5-Stage Workflow (Plan -> Refine -> Execute -> Verify -> Test/Doc)">📋 Workflow</button>
                        <button id="dynParamBtn" class="tool-btn active" onclick="toggleDynParams()" title="Toggle DynamicParamRegistry task-aware sampling">🎯 Auto-Param</button>
                        <button class="tool-btn" onclick="runAutoDetect()" title="Auto-detect GPU/VRAM/KV optimal settings">⚡ Auto-Detect</button>
                        <button id="airGapBtn" class="tool-btn" onclick="toggleAirGap()" title="Toggle Offline / Air-Gap network lock">🛡️ Air-Gap</button>
                    </div>
                </div>

                <!-- Toolbar -->
                <div class="toolbar">
                    <button class="tool-btn accent" onclick="openMemoryModal()">🧠 Memory</button>
                    <button class="tool-btn" onclick="sendCmd('setRoleModel')">🎭 Roles</button>
                    <button class="tool-btn" onclick="sendCmd('unloadModel')">🧹 Unload</button>
                    <button class="tool-btn" onclick="sendCmd('restartServer')">🔄 Restart</button>
                    <button class="tool-btn" onclick="sendCmd('scanModels')">🔍 Scan</button>
                    <button class="tool-btn" onclick="openSettingsPanel()">⚙️ Settings</button>
                    <button class="tool-btn" onclick="restoreCheckpoint()">⏪ Rollback</button>
                </div>
                
                <!-- Chat Output -->
                <div id="output">
                    <div class="msg agent">
                        <strong>SerenityDev:</strong> Core Initialized.<br/>
                        <span style="opacity: 0.8; font-size: 10px;">Select a model or type queries below. Use @file:, @folder:, @symbol:, @problems, @git, @terminal pills.</span>
                    </div>
                </div>

                <!-- Token Budget & Context Pills -->
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; margin-bottom:4px; font-size:10px;">
                    <div style="display:flex; gap:3px; flex-wrap:wrap;">
                        <button class="tool-btn" style="padding:1px 5px;" onclick="insertPill('@file:')">@file</button>
                        <button class="tool-btn" style="padding:1px 5px;" onclick="insertPill('@folder:')">@folder</button>
                        <button class="tool-btn" style="padding:1px 5px;" onclick="insertPill('@symbol:')">@symbol</button>
                        <button class="tool-btn" style="padding:1px 5px;" onclick="insertPill('@problems ')">@problems</button>
                        <button class="tool-btn" style="padding:1px 5px;" onclick="insertPill('@git ')">@git</button>
                        <button class="tool-btn" style="padding:1px 5px;" onclick="insertPill('@terminal ')">@terminal</button>
                    </div>
                    <div style="display:flex; align-items:center; gap:4px; white-space:nowrap;">
                        <span id="tokenBudgetText" style="opacity:0.85;">0 / 16384 tok</span>
                        <button class="tool-btn" style="padding:1px 5px;" onclick="compactSession()" title="Compact conversation history">🗜️ Compact</button>
                    </div>
                </div>
                <div style="height:3px; background:rgba(255,255,255,0.08); border-radius:2px; margin-bottom:5px; overflow:hidden;">
                    <div id="tokenBudgetBar" style="height:100%; width:0%; background:#3b82f6; transition:width 0.25s ease;"></div>
                </div>
                
                <!-- Input Area -->
                <div id="inputContainer">
                    <textarea id="promptInput" rows="2" placeholder="Ask Serenity to plan, refactor, or edit code... (Enter to submit, Shift+Enter for newline)" onkeydown="handleKeyDown(event)"></textarea>
                    <button class="action-btn ask" onclick="submitQuery()">Ask</button>
                    <button class="action-btn clear" onclick="clearSession()">Clear</button>
                </div>
            </div>

            <!-- Long-Term Memory Modal -->
            <div id="memoryModal" class="modal-overlay">
                <div class="modal-content">
                    <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border-color); padding-bottom: 6px;">
                        <span style="font-weight: 700; font-size: 12px;">🧠 Long-Term Memory Manager</span>
                        <button class="tool-btn" onclick="closeMemoryModal()">✕ Close</button>
                    </div>
                    <div style="display: flex; gap: 4px;">
                        <input type="text" id="memorySearchInput" class="control-input" placeholder="Search persistent memories..." oninput="filterMemories(this.value)" />
                        <button class="tool-btn" style="color: #f87171;" onclick="purgeAllMemories()">🧹 Purge All</button>
                    </div>
                    <div id="memoryListContainer" class="memory-list">
                        <div style="opacity: 0.7; text-align: center; margin-top: 20px;">Loading persistent memories...</div>
                    </div>
                    <!-- Quick Add Memory -->
                    <div style="border-top: 1px solid var(--border-color); padding-top: 6px; display: flex; flex-direction: column; gap: 4px;">
                        <div style="font-weight: 600; font-size: 10px;">➕ Store Knowledge Fact:</div>
                        <div style="display: flex; gap: 4px;">
                            <input type="text" id="newMemKey" class="control-input" placeholder="Key (e.g. auth_pattern)" style="flex: 1;" />
                            <select id="newMemCat" class="control-select" style="flex: 1;">
                                <option value="architecture">Architecture</option>
                                <option value="decisions">Decisions</option>
                                <option value="code_patterns">Code Patterns</option>
                                <option value="preferences">Preferences</option>
                                <option value="general" selected>General</option>
                            </select>
                        </div>
                        <div style="display: flex; gap: 4px;">
                            <input type="text" id="newMemContent" class="control-input" placeholder="Content to persist..." style="flex: 3;" />
                            <button class="tool-btn primary" onclick="saveNewMemory()">Save</button>
                        </div>
                    </div>
                </div>
            </div>

            <script>
                const vscode = acquireVsCodeApi();
                let globalConfig = null;
                let cachedMemories = [];

                function escapeHtml(str) {
                    if (!str) return '';
                    return String(str)
                        .replace(/&/g, '&amp;')
                        .replace(/</g, '&lt;')
                        .replace(/>/g, '&gt;')
                        .replace(/"/g, '&quot;')
                        .replace(/'/g, '&#039;');
                }

                function sendCmd(commandName) {
                    vscode.postMessage({ type: 'runCommand', command: commandName });
                }

                function onModelChange(selectEl) {
                    if (selectEl.value) {
                        vscode.postMessage({ type: 'selectActiveModel', model: selectEl.value });
                    }
                }

                function onReasoningChange(selectEl) {
                    vscode.postMessage({ type: 'setReasoningStrength', value: selectEl.value });
                }

                function onLimitTierChange(selectEl) {
                    vscode.postMessage({ type: 'setLimitTier', value: selectEl.value });
                }

                function onKVChange() {
                    const kEl = document.getElementById('kvSelectK');
                    const vEl = document.getElementById('kvSelectV');
                    vscode.postMessage({ type: 'setKVCache', k: kEl ? kEl.value : 'f16', v: vEl ? vEl.value : 'f16' });
                }

                function onPermissionChange(selectEl) {
                    vscode.postMessage({ type: 'setPermissionLevel', value: selectEl.value });
                }

                function toggleWorkflow() {
                    vscode.postMessage({ type: 'toggleWorkflow' });
                }

                function openSettingsPanel() {
                    vscode.postMessage({ type: 'openSettings' });
                }

                function restoreCheckpoint(cpId) {
                    vscode.postMessage({ type: 'restoreCheckpoint', checkpointId: cpId });
                }

                function compactSession() {
                    vscode.postMessage({ type: 'compactSession' });
                }

                function insertPill(pill) {
                    const input = document.getElementById('promptInput');
                    if (!input) return;
                    const cur = input.value;
                    input.value = (cur && !cur.endsWith(' ')) ? (cur + ' ' + pill) : (cur + pill);
                    input.focus();
                }

                function reviewDiff(backupId, filePath) {
                    vscode.postMessage({ type: 'reviewEditDiff', backupId: backupId, filePath: filePath || '' });
                }

                function onRepeatChange(selectEl) {
                    vscode.postMessage({ type: 'setRepeatDetection', value: selectEl.value });
                }

                function toggleDynParams() {
                    vscode.postMessage({ type: 'toggleDynamicParams' });
                }

                function runAutoDetect() {
                    vscode.postMessage({ type: 'autoDetectHardware' });
                }

                function toggleAirGap() {
                    vscode.postMessage({ type: 'toggleOfflineMode' });
                }

                function onCtxChange(selectEl) {
                    vscode.postMessage({ type: 'setContextSize', size: selectEl.value });
                }

                function onGpuLayersChange(inputEl) {
                    vscode.postMessage({ type: 'setGpuLayers', layers: inputEl.value.trim() });
                }

                function toggleAutoCont() {
                    vscode.postMessage({ type: 'toggleAutoContinue' });
                }

                let lastPromptText = '';

                function toggleServerState() {
                    const badge = document.getElementById('serverStatusBadge');
                    const isOnline = badge && badge.classList.contains('status-online');
                    if (isOnline) {
                        sendCmd('stopServer');
                    } else {
                        sendCmd('startServer');
                    }
                }

                function handleKeyDown(event) {
                    if (event.key === 'Enter' && !event.shiftKey) {
                        event.preventDefault();
                        submitQuery();
                    }
                }

                function submitQuery(retryText) {
                    const input = document.getElementById('promptInput');
                    const text = (typeof retryText === 'string') ? retryText : (input ? input.value.trim() : '');
                    if (!text) return;
                    lastPromptText = text;
                    if (typeof retryText !== 'string' && input) {
                        input.value = '';
                    }

                    const modelSelect = document.getElementById('activeModelSelect');
                    const selectedModel = modelSelect ? modelSelect.value : undefined;

                    const out = document.getElementById('output');
                    out.innerHTML += '<div class="msg user"><strong>You:</strong> ' + escapeHtml(text) + '</div>';
                    out.innerHTML += '<div id="statusBox" class="routing-box">⚙️ Initializing Autonomous Routing Pipeline...</div>';
                    
                    vscode.postMessage({ type: 'sendQuery', value: text, model: selectedModel });
                    out.scrollTop = out.scrollHeight;
                }

                function retryLastQuery() {
                    if (lastPromptText) {
                        submitQuery(lastPromptText);
                    }
                }

                function clearSession() {
                    const out = document.getElementById('output');
                    out.innerHTML = '<div class="msg agent"><strong>SerenityDev:</strong> Session cleared. Fresh context initialized.</div>';
                    vscode.postMessage({ type: 'clearSession' });
                }

                function keepEdit(backupId, btnEl) {
                    vscode.postMessage({ type: 'keepEdit', backupId: backupId });
                    if (btnEl && btnEl.parentElement) {
                        btnEl.parentElement.innerHTML = '<span style="color: #4ade80; font-weight: 600;">✓ Kept</span>';
                    }
                }

                function rejectEdit(backupId, btnEl) {
                    vscode.postMessage({ type: 'revertEdit', backupId: backupId });
                    if (btnEl && btnEl.parentElement) {
                        btnEl.parentElement.innerHTML = '<span style="color: #f87171; font-weight: 600;">❌ Reverted</span>';
                    }
                }

                function parseProofBadges(rawText) {
                    if (!rawText) return '';
                    var badgeRegex = new RegExp('(?:PROOF:\\\\s*)?(edited:[^\\\\s\\\\n\\\\(\\\\)]+)-(\\\\d+)\\\\+(\\\\d+)(?:\\\\s*\\\\(backup:([^\\\\)]+)\\\\))?', 'g');
                    return rawText.replace(badgeRegex, function(match, proof, dels, adds, bakId) {
                        const bId = bakId ? bakId.trim() : '';
                        const safeBId = escapeHtml(bId);
                        const safeProof = escapeHtml(proof);
                        const safeDels = escapeHtml(dels);
                        const safeAdds = escapeHtml(adds);
                        const btnHtml = safeBId ? '<span style="margin-left: 8px;">' +
                            '<button onclick="keepEdit(&quot;' + safeBId + '&quot;, this)" style="background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; padding: 2px 8px; border-radius: 3px; cursor: pointer; margin-right: 4px; font-weight: bold; font-size: 10px;">Keep</button>' +
                            '<button onclick="rejectEdit(&quot;' + safeBId + '&quot;, this)" style="background: #dc2626; color: white; border: none; padding: 2px 8px; border-radius: 3px; cursor: pointer; font-weight: bold; font-size: 10px;">Reject</button>' +
                            '</span>' : '';
                        return '<div style="background: rgba(0,0,0,0.3); border: 1px solid var(--border-color); padding: 5px 8px; border-radius: 4px; margin: 4px 0; font-family: var(--vscode-editor-font-family, monospace); font-size: 10px; display: flex; justify-content: space-between; align-items: center;">' +
                                '<span>📝 <code>' + safeProof + '-' + safeDels + '+' + safeAdds + '</code></span>' + btnHtml + '</div>';
                    });
                }

                /* Memory Modal Helpers */
                function openMemoryModal() {
                    document.getElementById('memoryModal').style.display = 'block';
                    vscode.postMessage({ type: 'fetchMemories' });
                }
                function closeMemoryModal() {
                    document.getElementById('memoryModal').style.display = 'none';
                }
                function renderMemories(memories) {
                    cachedMemories = memories;
                    const container = document.getElementById('memoryListContainer');
                    if (!memories || memories.length === 0) {
                        container.innerHTML = '<div style="opacity: 0.7; text-align: center; margin-top: 20px;">No persistent memories stored.</div>';
                        return;
                    }
                    let html = '';
                    memories.forEach(m => {
                        html += '<div class="memory-item">' +
                            '<div class="memory-item-header">' +
                                '<span style="font-weight: 600;">' + escapeHtml(m.key) + '</span>' +
                                '<div style="display: flex; align-items: center; gap: 4px;">' +
                                    '<span class="memory-cat-tag">' + escapeHtml(m.category || 'general') + '</span>' +
                                    '<button class="memory-del-btn" onclick="deleteMemory(&quot;' + escapeHtml(m.key) + '&quot;)">🗑️</button>' +
                                '</div>' +
                            '</div>' +
                            '<div style="font-size: 10.5px; opacity: 0.9;">' + escapeHtml(m.content) + '</div>' +
                            '</div>';
                    });
                    container.innerHTML = html;
                }
                function filterMemories(query) {
                    if (!query) {
                        renderMemories(cachedMemories);
                        return;
                    }
                    const q = query.toLowerCase();
                    const filtered = cachedMemories.filter(m => 
                        (m.key && m.key.toLowerCase().includes(q)) || 
                        (m.content && m.content.toLowerCase().includes(q)) ||
                        (m.category && m.category.toLowerCase().includes(q))
                    );
                    renderMemories(filtered);
                }
                function saveNewMemory() {
                    const k = document.getElementById('newMemKey').value.trim();
                    const c = document.getElementById('newMemCat').value;
                    const val = document.getElementById('newMemContent').value.trim();
                    if (!k || !val) return;
                    vscode.postMessage({ type: 'storeMemory', key: k, category: c, content: val });
                    document.getElementById('newMemKey').value = '';
                    document.getElementById('newMemContent').value = '';
                }
                function deleteMemory(key) {
                    vscode.postMessage({ type: 'deleteMemory', key: key });
                }
                function purgeAllMemories() {
                    if (confirm('Purge all long-term memories from the database?')) {
                        vscode.postMessage({ type: 'purgeMemories' });
                    }
                }

                let activeTurnState = null;

                vscode.postMessage({ type: 'fetchConfig' });
                setInterval(() => { vscode.postMessage({ type: 'fetchConfig' }); }, 8000);

                window.addEventListener('message', event => {
                    const message = event.data;
                    const out = document.getElementById('output');
                    
                    if (message.type === 'serverOffline') {
                        const badge = document.getElementById('serverStatusBadge');
                        if (badge) {
                            badge.className = 'status-badge status-offline';
                            badge.textContent = '🔴 Offline (Click to Start)';
                        }
                        return;
                    } else if (message.type === 'configLoaded') {
                        globalConfig = message.config;
                        const badge = document.getElementById('serverStatusBadge');
                        const modelSelect = document.getElementById('activeModelSelect');
                        const reasoningSelect = document.getElementById('reasoningSelect');
                        const limitTierSelect = document.getElementById('limitTierSelect');
                        const kvSelectK = document.getElementById('kvSelectK');
                        const kvSelectV = document.getElementById('kvSelectV');
                        const ctxSelect = document.getElementById('ctxSelect');
                        const gpuInput = document.getElementById('gpuLayersInput');
                        const autoContBtn = document.getElementById('autoContBtn');
                        const permSelect = document.getElementById('permissionSelect');
                        const workflowBtn = document.getElementById('workflowBtn');
                        const repeatSelect = document.getElementById('repeatSelect');
                        const dynParamBtn = document.getElementById('dynParamBtn');
                        const airGapBtn = document.getElementById('airGapBtn');

                        if (badge) {
                            badge.className = 'status-badge status-online';
                            badge.textContent = '🟢 Online (Click to Stop)';
                        }

                        if (globalConfig) {
                            if (modelSelect) {
                                const available = Array.isArray(globalConfig.available_models) ? globalConfig.available_models : [];
                                const current = globalConfig.current_model || '';
                                const currentOptions = Array.from(modelSelect.options).map(o => o.value).join(',');
                                const nextOptions = available.join(',');
                                if (currentOptions !== nextOptions || !modelSelect.value) {
                                    let html = '';
                                    available.forEach(m => {
                                        const sel = current && m === current ? 'selected' : '';
                                        html += '<option value="' + escapeHtml(m) + '" ' + sel + '>' + escapeHtml(m) + '</option>';
                                    });
                                    if (available.length === 0 && current) {
                                        html = '<option value="' + escapeHtml(current) + '" selected>' + escapeHtml(current) + '</option>';
                                    }
                                    modelSelect.innerHTML = html;
                                }
                                if (current && modelSelect.value !== current) {
                                    modelSelect.value = current;
                                }
                            }
                            if (reasoningSelect && globalConfig.reasoning_strength) {
                                reasoningSelect.value = globalConfig.reasoning_strength;
                            }
                            if (limitTierSelect && globalConfig.limit_tier) {
                                limitTierSelect.value = globalConfig.limit_tier;
                            }
                            if (kvSelectK && globalConfig.cache_type_k) {
                                kvSelectK.value = globalConfig.cache_type_k;
                            }
                            if (kvSelectV && globalConfig.cache_type_v) {
                                kvSelectV.value = globalConfig.cache_type_v;
                            }
                            if (ctxSelect && globalConfig.context_window) {
                                ctxSelect.value = String(globalConfig.context_window);
                            }
                            if (gpuInput) {
                                gpuInput.value = (globalConfig.gpu_layers === null || globalConfig.gpu_layers === -1 || globalConfig.gpu_layers === undefined) ? 'Auto' : String(globalConfig.gpu_layers);
                            }
                            if (autoContBtn) {
                                autoContBtn.className = globalConfig.auto_continue ? 'tool-btn autonomy active' : 'tool-btn';
                            }
                            if (permSelect && globalConfig.permission_level) {
                                permSelect.value = String(globalConfig.permission_level);
                            }
                            if (workflowBtn) {
                                workflowBtn.className = globalConfig.workflow_enabled ? 'tool-btn active' : 'tool-btn';
                            }
                            if (repeatSelect && globalConfig.repeat_detection) {
                                repeatSelect.value = globalConfig.repeat_detection;
                            }
                            if (dynParamBtn) {
                                dynParamBtn.className = (globalConfig.dynamic_params ?? true) ? 'tool-btn active' : 'tool-btn';
                            }
                            if (airGapBtn) {
                                airGapBtn.className = globalConfig.offline_mode ? 'tool-btn autonomy active' : 'tool-btn';
                                airGapBtn.textContent = globalConfig.offline_mode ? '🛡️ Air-Gap ON' : '🛡️ Air-Gap';
                            }
                        }
                        return;
                    } else if (message.type === 'memoriesLoaded') {
                        renderMemories(message.memories || []);
                        return;
                    } else if (message.type === 'streamStart') {
                        const sid = escapeHtml(message.streamId);
                        activeTurnState = {
                            id: message.streamId,
                            startMs: Date.now(),
                            thoughtChars: 0,
                            contentText: '',
                            thoughtText: ''
                        };
                        out.innerHTML += '<div id="turn_' + sid + '" class="msg agent">' +
                            '<strong>SerenityDev:</strong> ' +
                            '<details id="thought_box_' + sid + '" class="thought-box" style="display:none;" open>' +
                                '<summary id="thought_sum_' + sid + '">💭 Internal Reasoning (0.0s • 0 tok/s)</summary>' +
                                '<pre id="thought_pre_' + sid + '"></pre>' +
                            '</details>' +
                            '<div id="content_box_' + sid + '" style="white-space: pre-wrap;"></div>' +
                            '<div id="proof_box_' + sid + '"></div>' +
                            '<div id="routing_box_' + sid + '"></div>' +
                        '</div>';
                        out.scrollTop = out.scrollHeight;
                        return;
                    } else if (message.type === 'streamThought' && activeTurnState && activeTurnState.id === message.streamId) {
                        const sid = escapeHtml(message.streamId);
                        activeTurnState.thoughtText += message.content;
                        activeTurnState.thoughtChars += String(message.content).length;
                        const box = document.getElementById('thought_box_' + sid);
                        const pre = document.getElementById('thought_pre_' + sid);
                        const sum = document.getElementById('thought_sum_' + sid);
                        if (box) { box.style.display = 'block'; }
                        if (pre) { pre.textContent = activeTurnState.thoughtText; }
                        if (sum) {
                            const sec = Math.max(0.1, (Date.now() - activeTurnState.startMs) / 1000);
                            const tokRate = Math.round((activeTurnState.thoughtChars / 4) / sec);
                            sum.textContent = '💭 Internal Reasoning (' + sec.toFixed(1) + 's • ' + tokRate + ' tok/s)';
                        }
                        out.scrollTop = out.scrollHeight;
                        return;
                    } else if (message.type === 'streamContent' && activeTurnState && activeTurnState.id === message.streamId) {
                        const sid = escapeHtml(message.streamId);
                        const thoughtBox = document.getElementById('thought_box_' + sid);
                        if (thoughtBox && thoughtBox.open) { thoughtBox.open = false; }
                        activeTurnState.contentText += message.content;
                        const cBox = document.getElementById('content_box_' + sid);
                        if (cBox) { cBox.textContent = activeTurnState.contentText; }
                        out.scrollTop = out.scrollHeight;
                        return;
                    } else if (message.type === 'streamProgress') {
                        const statusBox = document.getElementById('statusBox');
                        if (statusBox) {
                            statusBox.innerHTML += '<div>' + escapeHtml(String(message.text)) + '</div>';
                        }
                        out.scrollTop = out.scrollHeight;
                        return;
                    } else if (message.type === 'injectAndSend' && message.value) {
                        submitQuery(String(message.value));
                        return;
                    } else if (message.type === 'tokenBudget') {
                        const used = Number(message.promptTokens || 0);
                        const cap = Math.max(1, Number(message.contextWindow || 16384));
                        const pct = Math.min(100, Math.round((used / cap) * 100));
                        const txt = document.getElementById('tokenBudgetText');
                        const bar = document.getElementById('tokenBudgetBar');
                        if (txt) { txt.textContent = used + ' / ' + cap + ' tok (' + pct + '%)'; }
                        if (bar) {
                            bar.style.width = pct + '%';
                            bar.style.background = pct >= 85 ? '#ef4444' : (pct >= 65 ? '#eab308' : '#3b82f6');
                        }
                        return;
                    } else if (message.type === 'checkpointCreated' && activeTurnState && message.checkpoint) {
                        const sid = escapeHtml(activeTurnState.id);
                        const rBox = document.getElementById('proof_box_' + sid);
                        if (rBox) {
                            const cpId = escapeHtml(String(message.checkpoint.id || ''));
                            rBox.innerHTML += '<div style="font-size:10px; opacity:0.85; margin:2px 0;">📌 Checkpoint <code>' + cpId + '</code> <button class="tool-btn" style="padding:1px 6px;" onclick="restoreCheckpoint(&quot;' + cpId + '&quot;)">⏪ Rollback Turn</button></div>';
                        }
                        return;
                    } else if (message.type === 'streamProof' && activeTurnState && activeTurnState.id === message.streamId) {
                        const sid = escapeHtml(activeTurnState.id);
                        const pBox = document.getElementById('proof_box_' + sid);
                        if (pBox && message.proof) {
                            const rawBadge = String(message.proof) + (message.backupId ? ' (backup:' + String(message.backupId) + ')' : '');
                            pBox.innerHTML += parseProofBadges(rawBadge);
                            if (message.backupId) {
                                const safeBId = escapeHtml(String(message.backupId));
                                const safeFp = escapeHtml(String(message.filePath || ''));
                                pBox.innerHTML += '<div style="margin:2px 0;"><button class="tool-btn" style="padding:1px 6px;" onclick="reviewDiff(&quot;' + safeBId + '&quot;, &quot;' + safeFp + '&quot;)">⇄ Open Native Diff</button></div>';
                            }
                        }
                        return;
                    } else if (message.type === 'streamDone' && activeTurnState && activeTurnState.id === message.streamId) {
                        const sid = escapeHtml(message.streamId);
                        const thoughtBox = document.getElementById('thought_box_' + sid);
                        if (thoughtBox && thoughtBox.open) { thoughtBox.open = false; }
                        const rBox = document.getElementById('routing_box_' + sid);
                        if (rBox && message.routing) {
                            let stepList = '';
                            const steps = Array.isArray(message.routing.steps) ? message.routing.steps : [];
                            const stepCount = typeof message.routing.step_count === 'number' ? message.routing.step_count : steps.length;
                            steps.forEach((s) => {
                                stepList += '<div style="margin-top: 2px;">🛠️ Step ' + escapeHtml(String(s.step)) + ': <code>' + escapeHtml(String(s.tool)) + '</code> ➡️ ' + parseProofBadges(s.details) + '</div>';
                            });
                            rBox.innerHTML = '<div class="routing-box">🗺️ Execution Plan Turns: ' + stepCount + '<br/>Worker: ' + escapeHtml(String(message.routing.worker || 'Supervisor')) + stepList + '</div>';
                        }
                        activeTurnState = null;
                        out.scrollTop = out.scrollHeight;
                        return;
                    } else if (message.type === 'updateStatus') {
                        const statusBox = document.getElementById('statusBox');
                        if (statusBox) {
                            let logHtml = '';
                            const logs = Array.isArray(message.logs) ? message.logs : [];
                            logs.forEach((l) => { logHtml += '<div>⚙️ ' + escapeHtml(l) + '</div>'; });
                            statusBox.innerHTML = logHtml;
                        }
                        out.scrollTop = out.scrollHeight;
                        return;
                    } else if (message.type === 'statusDone') {
                        const statusBox = document.getElementById('statusBox');
                        if (statusBox) {
                            statusBox.id = '';
                        }
                        return;
                    } else if (message.type === 'addResponse') {
                        let routingHtml = '';
                        if (message.routing) {
                            let stepList = '';
                            const steps = Array.isArray(message.routing.steps) ? message.routing.steps : [];
                            const stepCount = typeof message.routing.step_count === 'number'
                                ? message.routing.step_count
                                : (Array.isArray(message.routing.steps) ? message.routing.steps.length : 0);
                            if (steps.length > 0) {
                                steps.forEach((s) => {
                                    stepList += '<div style="margin-top: 2px;">🛠️ Step ' + escapeHtml(String(s.step)) + ': <code>' + escapeHtml(String(s.tool)) + '</code> ➡️ ' + parseProofBadges(s.details) + '</div>';
                                });
                            }
                            routingHtml = '<div class="routing-box">🗺️ Execution Plan Turns: ' + stepCount + '<br/>Worker: ' + escapeHtml(String(message.routing.worker || 'Supervisor')) + stepList + '</div>';
                        }
                        const thoughtHtml = (message.thoughts && String(message.thoughts).trim())
                            ? '<details class="thought-box"><summary>💭 Internal Reasoning</summary><pre>' + escapeHtml(String(message.thoughts)) + '</pre></details>'
                            : '';
                        const formattedVal = parseProofBadges(message.value);
                        const isErrorMsg = String(message.value).includes('Model Error') || String(message.value).includes('❌');
                        const retryBtn = isErrorMsg ? '<div style="margin-top: 6px;"><button class="tool-btn" style="font-size: 10px; padding: 2px 8px;" onclick="retryLastQuery()">🔄 Retry</button></div>' : '';
                        out.innerHTML += '<div class="msg agent"><strong>SerenityDev:</strong> ' + thoughtHtml + formattedVal + retryBtn + routingHtml + '</div>';
                    } else if (message.type === 'addError') {
                        out.innerHTML += '<div class="msg" style="color: #f87171">❌ Error: ' + escapeHtml(String(message.value)) + 
                            ' <button class="tool-btn" style="margin-left: 6px; font-size: 10px; padding: 2px 6px;" onclick="retryLastQuery()">🔄 Retry</button></div>';
                    }
                    out.scrollTop = out.scrollHeight;
                });
            </script>
        </body>
        </html>`;
}
