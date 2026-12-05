"""Web UI dashboard endpoint for SerenityCore."""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()

@router.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    """Serves the highly responsive, feature-rich glassmorphic Orchestrator Playground Dashboard."""
    html_content = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>SerenityDev Agent Console</title>
    <!-- Tailwind CSS -->
    <script src="https://cdn.tailwindcss.com"></script>
    <!-- Google Fonts -->
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Outfit:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
    <!-- Marked Markdown & Prism Code Styling -->
    <script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
    <style>
        body {
            font-family: 'Inter', sans-serif;
            background: radial-gradient(circle at 50% 10%, #150d2c 0%, #080614 70%, #020204 100%);
        }
        h1, h2, h3, h4 {
            font-family: 'Outfit', sans-serif;
        }
        .glass-card {
            background: rgba(22, 16, 45, 0.45);
            backdrop-filter: blur(16px);
            -webkit-backdrop-filter: blur(16px);
            border: 1px solid rgba(255, 255, 255, 0.08);
            box-shadow: 0 12px 42px 0 rgba(0, 0, 0, 0.5);
            transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
        }
        .glass-card:hover {
            border-color: rgba(147, 51, 234, 0.25);
            box-shadow: 0 12px 42px 0 rgba(147, 51, 234, 0.12);
        }
        .glow-cyan {
            box-shadow: 0 0 18px rgba(6, 182, 212, 0.35);
        }
        .glow-purple {
            box-shadow: 0 0 18px rgba(168, 85, 247, 0.35);
        }
        .custom-scrollbar::-webkit-scrollbar {
            width: 6px;
            height: 6px;
        }
        .custom-scrollbar::-webkit-scrollbar-track {
            background: rgba(0, 0, 0, 0.2);
            border-radius: 4px;
        }
        .custom-scrollbar::-webkit-scrollbar-thumb {
            background: rgba(255, 255, 255, 0.12);
            border-radius: 4px;
        }
        .custom-scrollbar::-webkit-scrollbar-thumb:hover {
            background: rgba(168, 85, 247, 0.45);
        }
        @keyframes pulse-slow {
            0%, 100% { opacity: 1; transform: scale(1); }
            50% { opacity: 0.6; transform: scale(0.96); }
        }
        .pulsing-indicator {
            animation: pulse-slow 2.5s infinite ease-in-out;
        }
        .neon-border-active {
            border-color: rgba(168, 85, 247, 0.6);
            box-shadow: 0 0 15px rgba(168, 85, 247, 0.2);
        }
    </style>
</head>
<body class="text-slate-100 min-h-screen pb-12 custom-scrollbar">
    <!-- Header -->
    <header class="border-b border-white/5 py-4 mb-6 bg-black/35 backdrop-blur-md sticky top-0 z-40">
        <div class="max-w-7xl mx-auto px-6 flex justify-between items-center">
            <div class="flex items-center gap-3">
                <div class="w-9 h-9 rounded-xl bg-gradient-to-tr from-purple-600 to-cyan-400 flex items-center justify-center glow-purple">
                    <span class="text-white font-bold text-xl">S</span>
                </div>
                <div>
                    <h1 class="text-lg font-bold tracking-tight bg-clip-text text-transparent bg-gradient-to-r from-white to-purple-200">SerenityDev Orchestrator</h1>
                    <p class="text-[10px] text-cyan-400 font-mono tracking-widest uppercase">Autonomous Tool-Wielding Core</p>
                </div>
            </div>
            
            <div class="flex items-center gap-4">
                <div class="relative group">
                    <div id="connectionStatus" class="flex items-center gap-2 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/25 cursor-pointer hover:bg-emerald-500/20 transition-colors">
                        <span class="w-2.5 h-2.5 rounded-full bg-emerald-400 pulsing-indicator glow-cyan"></span>
                        <span class="text-xs font-semibold text-emerald-400 uppercase tracking-wider">SYSTEM ACTIVE</span>
                        <span class="text-xs opacity-65 group-hover:opacity-100">▼</span>
                    </div>
                    <div class="absolute right-0 mt-2 w-52 bg-slate-900 border border-white/10 rounded-xl shadow-2xl opacity-0 invisible group-hover:opacity-100 group-hover:visible transition-all duration-200 z-50">
                        <div class="py-1">
                            <button onclick="sendControlCommand('restart')" class="w-full text-left px-4 py-2.5 text-xs hover:bg-purple-600/20 hover:text-purple-300 transition-colors flex items-center gap-2">
                                <span>🔄</span> Soft Reset State
                            </button>
                            <button onclick="sendControlCommand('clear_logs')" class="w-full text-left px-4 py-2.5 text-xs hover:bg-cyan-600/20 hover:text-cyan-300 transition-colors flex items-center gap-2">
                                <span>🗑️</span> Clear Terminal Logs
                            </button>
                            <div class="border-t border-white/5 my-1"></div>
                            <button onclick="sendControlCommand('shutdown')" class="w-full text-left px-4 py-2.5 text-xs text-rose-400 hover:bg-rose-950/30 hover:text-rose-300 transition-colors flex items-center gap-2">
                                <span>⏹️</span> Shutdown Server
                            </button>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    </header>

    <!-- Main Grid Content -->
    <main class="max-w-7xl mx-auto px-6 grid grid-cols-1 lg:grid-cols-12 gap-6">
        
        <!-- Left Side (8 Columns): Interactive Playground & Config -->
        <div class="lg:col-span-8 space-y-6">
            
            <!-- Dynamic Configuration Panel -->
            <div class="glass-card p-5 rounded-2xl">
                <div class="flex flex-wrap items-center justify-between gap-4 mb-4">
                    <div>
                        <h2 class="text-sm font-bold font-mono tracking-wider text-purple-300 uppercase">Routing & Model Configuration</h2>
                        <p class="text-xs text-slate-400">Manage active inference engine and dynamic VRAM caching</p>
                    </div>
                </div>

                <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 border-t border-white/5">
                    <div>
                        <label class="block text-xs font-mono text-slate-400 mb-1.5">Active Target Model</label>
                        <select id="activeModelSelect" onchange="updateActiveModel()" class="w-full bg-slate-950/80 border border-white/10 rounded-lg px-3 py-2 text-xs font-mono text-slate-200 focus:outline-none focus:border-purple-500">
                            <option value="gemma-4-E4B-it-Coder.Q4_K_M">Gemma-4 (E4B-it-Coder) [Active Coder]</option>
                            <option value="gemma-4-26B-A4B">Gemma-4 (26B-A4B) [Supervisor / W1]</option>
                            <option value="codegemma-7b-it">CodeGemma (7B-it) [W2 Synthesizer]</option>
                        </select>
                    </div>
                    <div>
                        <label class="block text-xs font-mono text-slate-400 mb-1.5">Autoswap State</label>
                        <div class="bg-black/35 border border-white/5 rounded-lg px-3 py-2 text-xs flex justify-between items-center">
                            <span class="text-slate-400">Supervisor VRAM Swap</span>
                            <span class="font-mono text-cyan-400 font-semibold" id="autoswapStatus">Initialized (4m timeout)</span>
                        </div>
                    </div>
                </div>

                <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 mt-3 border-t border-white/5">
                    <div>
                        <label class="block text-xs font-mono text-slate-400 mb-1.5">KV Cache Key (K)</label>
                        <select id="cacheTypeKSelect" onchange="updateCacheCompression()" class="w-full bg-slate-950/80 border border-white/10 rounded-lg px-3 py-2 text-xs font-mono text-slate-200 focus:outline-none focus:border-purple-500">
                            <option value="f16">fp16 (Default)</option>
                            <option value="q8_0">q8_0 (8-bit quantization)</option>
                            <option value="q5_1">q5_1 (5-bit quantization)</option>
                            <option value="q5_0">q5_0 (5-bit quantization)</option>
                            <option value="q4_0">q4_0 (4-bit quantization)</option>
                            <option value="turbo4_tcq">turbo4_tcq</option>
                            <option value="turbo3_tcq">turbo3_tcq</option>
                            <option value="turbo2_tcq">turbo2_tcq</option>
                        </select>
                    </div>
                    <div>
                        <label class="block text-xs font-mono text-slate-400 mb-1.5">KV Cache Value (V)</label>
                        <select id="cacheTypeVSelect" onchange="updateCacheCompression()" class="w-full bg-slate-950/80 border border-white/10 rounded-lg px-3 py-2 text-xs font-mono text-slate-200 focus:outline-none focus:border-purple-500">
                            <option value="f16">fp16 (Default)</option>
                            <option value="q8_0">q8_0 (8-bit quantization)</option>
                            <option value="q5_1">q5_1 (5-bit quantization)</option>
                            <option value="q5_0">q5_0 (5-bit quantization)</option>
                            <option value="q4_0">q4_0 (4-bit quantization)</option>
                            <option value="turbo4_tcq">turbo4_tcq</option>
                            <option value="turbo3_tcq">turbo3_tcq</option>
                            <option value="turbo2_tcq">turbo2_tcq</option>
                        </select>
                    </div>
                </div>
            </div>

            <!-- Interactive Live Playground (Chat Panel) -->
            <div class="glass-card rounded-2xl flex flex-col h-[520px] overflow-hidden">
                <div class="px-5 py-3.5 bg-black/40 border-b border-white/5 flex justify-between items-center">
                    <div class="flex items-center gap-2">
                        <span class="w-2.5 h-2.5 rounded-full bg-purple-500 glow-purple"></span>
                        <span class="font-semibold text-xs tracking-wider text-slate-300">SERENITY DEV AGENT PLAYGROUND</span>
                    </div>
                    <span class="text-[9px] font-mono bg-purple-900/30 border border-purple-500/25 px-2 py-0.5 rounded text-purple-300 uppercase tracking-widest">Interactive API</span>
                </div>
                
                <!-- Chat Log Area -->
                <div id="chatLog" class="flex-1 p-5 overflow-y-auto custom-scrollbar space-y-4">
                    <div class="flex gap-3">
                        <div class="w-8 h-8 rounded-lg bg-purple-600 flex items-center justify-center text-xs font-bold shrink-0">🤖</div>
                        <div class="bg-slate-900/60 border border-white/5 rounded-xl px-4 py-3 text-xs max-w-[85%] text-slate-200">
                            <p class="font-semibold text-purple-300 mb-1">SerenityDev Agent Core</p>
                            Greetings! I am equipped with real-time autonomous workspace tools: `list_directory`, `read_file`, `write_file`, `insert_edit_into_file`, `replace_string_in_file`, `multi_replace_string_in_file`, and `grep_search`. I can autonomously investigate context and execute edits across the project. How can I help you program today?
                        </div>
                    </div>
                </div>

                <!-- Live Thinking & Tool Execution Progress -->
                <div id="thinkingTimeline" class="hidden px-5 py-3 bg-slate-950/80 border-t border-b border-white/5 space-y-2">
                    <div class="flex items-center gap-2">
                        <div class="w-3.5 h-3.5 rounded-full border-2 border-purple-500 border-t-transparent animate-spin"></div>
                        <span class="text-[11px] font-mono text-purple-300 font-bold uppercase tracking-wider">Agent Thinking & Tool Execution pipeline active...</span>
                    </div>
                    <div id="timelineSteps" class="space-y-1.5 pl-5 text-[10px] font-mono text-slate-400">
                        <!-- Filled by JS -->
                    </div>
                </div>

                <!-- Chat Input -->
                <div class="p-4 bg-slate-950/60 border-t border-white/5 flex gap-3">
                    <input type="text" id="chatInput" placeholder="Ask Serenity to research files, write code, or explain features..." onkeydown="handleInputKey(event)" class="flex-1 bg-slate-900 border border-white/10 rounded-xl px-4 py-2.5 text-xs text-slate-100 placeholder-slate-500 focus:outline-none focus:border-purple-500 focus:ring-1 focus:ring-purple-500">
                    <button id="sendBtn" onclick="sendPlaygroundQuery()" class="px-5 py-2.5 rounded-xl bg-purple-600 hover:bg-purple-500 text-xs font-bold text-white transition flex items-center gap-1.5 glow-purple">
                        <span>Send</span> ➡️
                    </button>
                </div>
            </div>

            <!-- Model Registry & Library status -->
            <div class="glass-card p-5 rounded-2xl">
                <div class="flex justify-between items-center mb-4">
                    <div>
                        <h2 class="text-sm font-bold font-mono tracking-wider text-cyan-300 uppercase">Target Model Registry</h2>
                        <p class="text-[11px] text-slate-400">Available local source configurations</p>
                    </div>
                    <button onclick="triggerRegisterAll()" id="btnRegisterAll" class="px-3.5 py-1.5 text-xs font-bold rounded-lg bg-purple-600/35 border border-purple-500/35 text-purple-200 hover:bg-purple-600 transition">
                        Scan & Register Missing
                    </button>
                </div>

                <div class="overflow-x-auto custom-scrollbar">
                    <table class="w-full text-left border-collapse min-w-[600px]">
                        <thead>
                            <tr class="border-b border-white/5 text-slate-400 text-[10px] uppercase tracking-wider font-mono">
                                <th class="pb-2 font-semibold">Orchestrator Role</th>
                                <th class="pb-2 font-semibold">Target Model</th>
                                <th class="pb-2 font-semibold">Workspace Source</th>
                                <th class="pb-2 font-semibold">Library State</th>
                                <th class="pb-2 font-semibold text-right">Actions</th>
                            </tr>
                        </thead>
                        <tbody id="registryTableBody" class="divide-y divide-white/5 text-xs">
                            <!-- Filled dynamically -->
                        </tbody>
                    </table>
                </div>
            </div>

        </div>

        <!-- Right Side (4 Columns): Real-time Diagnostic Indicators & Live Logs -->
        <div class="lg:col-span-4 space-y-6">
            
            <!-- VRAM & GPU Status Panel -->
            <div class="glass-card p-5 rounded-2xl space-y-4">
                <h2 class="text-sm font-bold font-mono tracking-wider text-cyan-300 uppercase">Hardware & VRAM Footprint</h2>
                
                <!-- System VRAM progress -->
                <div class="space-y-2">
                    <div class="flex justify-between text-xs font-mono">
                        <span class="text-slate-400">GPU VRAM Resident</span>
                        <span class="text-cyan-400 font-bold" id="gpuMemoryVal">Detecting...</span>
                    </div>
                    <div class="w-full h-2 rounded-full bg-slate-800 overflow-hidden">
                        <div id="gpuMemoryBar" class="h-full bg-gradient-to-r from-cyan-400 to-purple-500 transition-all duration-500" style="width: 0%"></div>
                    </div>
                </div>

                <!-- Llama-Server Active VRAM Loader -->
                <div class="pt-3 border-t border-white/5">
                    <span class="text-[10px] font-mono text-slate-400 block mb-2 uppercase">VRAM Resident Models (Llama-Server API)</span>
                    <div id="vramContainer" class="space-y-2">
                        <div class="py-4 flex flex-col items-center justify-center border border-dashed border-white/10 rounded-xl bg-black/25">
                            <span class="text-xl mb-1">💤</span>
                            <span class="text-[10px] font-semibold text-slate-500 tracking-wide uppercase">VRAM Resident: NONE</span>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Active Concurrency Lock -->
            <div class="glass-card p-5 rounded-2xl flex items-center justify-between">
                <div>
                    <h3 class="text-xs font-mono font-bold text-slate-400 uppercase tracking-widest">Inference Lock</h3>
                    <p class="text-[10px] text-slate-500 mt-0.5" id="lockSubtitle">Ready for immediate pipeline execution.</p>
                </div>
                <div id="lockBadge" class="px-3 py-1.5 rounded-xl bg-emerald-500/10 border border-emerald-500/25 text-emerald-400 font-mono font-bold text-xs flex items-center gap-1.5">
                    <span class="w-2 h-2 rounded-full bg-emerald-400 pulsing-indicator"></span> 🔓 FREE
                </div>
            </div>

            <!-- Quick Warm Load Controls -->
            <div class="glass-card p-5 rounded-2xl space-y-3">
                <h3 class="text-xs font-mono font-bold text-slate-400 uppercase tracking-widest">Warm-Load Model Library</h3>
                <div class="grid grid-cols-1 gap-2">
                    <button onclick="triggerPreload('gemma-4-26B-A4B')" class="py-2 text-[11px] font-mono font-semibold rounded-lg bg-black/40 border border-white/5 hover:border-purple-500/40 hover:bg-purple-600/15 transition text-left px-3 flex justify-between items-center">
                        <span>Preload Supervisor</span> <span class="text-slate-500">26B</span>
                    </button>
                    <button onclick="triggerPreload('qwen3.6-35B-A3B')" class="py-2 text-[11px] font-mono font-semibold rounded-lg bg-black/40 border border-white/5 hover:border-purple-500/40 hover:bg-purple-600/15 transition text-left px-3 flex justify-between items-center">
                        <span>Preload Explainer (W3)</span> <span class="text-slate-500">35B</span>
                    </button>
                </div>
            </div>

            <!-- Live Mono Terminal Logs -->
            <div class="glass-card rounded-2xl overflow-hidden flex flex-col h-[320px]">
                <div class="px-4 py-3 bg-black/40 border-b border-white/5 flex justify-between items-center">
                    <div class="flex items-center gap-2">
                        <span class="w-2 h-2 rounded-full bg-cyan-400"></span>
                        <span class="font-mono text-[10px] font-semibold tracking-wider text-slate-300 uppercase">Live Pipeline Output</span>
                    </div>
                    <span class="text-[9px] font-mono bg-white/10 px-2 py-0.5 rounded text-slate-400 uppercase">Activity</span>
                </div>
                
                <div id="terminalConsole" class="flex-1 p-4 bg-black/60 font-mono text-[11px] text-cyan-400/90 overflow-y-auto custom-scrollbar space-y-2 flex flex-col justify-end">
                    <!-- Logs populated here -->
                </div>
            </div>

        </div>

    </main>

    <!-- Modal countdown popup -->
    <div id="countdownModal" class="fixed inset-0 z-50 hidden flex items-center justify-center bg-black/90 backdrop-blur-md">
        <div class="text-center">
            <div class="w-16 h-16 rounded-full border-4 border-rose-500/20 border-t-rose-500 animate-spin mx-auto mb-6"></div>
            <h3 class="text-xl font-bold text-rose-400 mb-1">Shutting Down</h3>
            <p id="countdownText" class="text-slate-400 font-mono text-xs">Terminating server and port binding on 8002...</p>
        </div>
    </div>

    <!-- Script Block -->
    <script>
        let logsLength = 0;
        let isConsolidationUpdating = false;

        async function fetchStatus() {
            try {
                const res = await fetch("/api/status");
                const data = await res.json();

                // 1. Update GPU memory card
                const memVal = document.getElementById("gpuMemoryVal");
                const memBar = document.getElementById("gpuMemoryBar");
                if (data.gpu_memory) {
                    const pct = ((data.gpu_memory.used / data.gpu_memory.total) * 100).toFixed(0);
                    memVal.textContent = `${data.gpu_memory.used.toFixed(1)} / ${data.gpu_memory.total.toFixed(1)} ${data.gpu_memory.unit}`;
                    memBar.style.width = `${pct}%`;
                } else {
                    // Fallback to active loaded VRAM sum
                    let activeVramGb = 0;
                    const loadedVram = Array.isArray(data.loaded_vram) ? data.loaded_vram : [];
                    if (loadedVram.length > 0) {
                        loadedVram.forEach(m => {
                            activeVramGb += (m.size_vram / 1024 / 1024 / 1024);
                        });
                    }
                    if (activeVramGb > 0) {
                        memVal.textContent = `${activeVramGb.toFixed(1)} GB (Resident)`;
                        memBar.style.width = `${Math.min((activeVramGb / 24) * 100, 100).toFixed(0)}%`;
                    } else {
                        memVal.textContent = "Standby (CPU Mode)";
                        memBar.style.width = "4%";
                    }
                }

                // 2. Concurrency lock UI
                const lockBadge = document.getElementById("lockBadge");
                const lockSub = document.getElementById("lockSubtitle");
                if (data.lock_active) {
                    lockBadge.className = "px-3 py-1.5 rounded-xl bg-purple-600/10 border border-purple-500/25 text-purple-400 font-mono font-bold text-xs flex items-center gap-1.5";
                    lockBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-purple-400 pulsing-indicator glow-purple"></span> 🔒 ACTIVE`;
                    lockSub.textContent = "Pipeline executing active inference request...";
                } else {
                    lockBadge.className = "px-3 py-1.5 rounded-xl bg-emerald-500/10 border border-emerald-500/25 text-emerald-400 font-mono font-bold text-xs flex items-center gap-1.5";
                    lockBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-400 pulsing-indicator"></span> 🔓 FREE`;
                    lockSub.textContent = "Ready for immediate pipeline execution.";
                }

                // 3. Model & Cache UI Switch Sync (prevent infinite triggers)
                if (!isConsolidationUpdating) {
                    const modelSel = document.getElementById("activeModelSelect");
                    if (modelSel && data.current_model) {
                        modelSel.value = data.current_model;
                    }
                    
                    if (data.cache_type_k) {
                        document.getElementById("cacheTypeKSelect").value = data.cache_type_k;
                    }
                    if (data.cache_type_v) {
                        document.getElementById("cacheTypeVSelect").value = data.cache_type_v;
                    }
                }

                // 4. Update VRAM resident models
                updateVramUI(data.loaded_vram);

                // 5. Update Model Registry status
                updateRegistryUI(data.registry);

                // 6. Update logs
                updateLogsUI(data.logs);

            } catch (err) {
                console.error("Status fetching failed:", err);
            }
        }

        function updateVramUI(models) {
            const container = document.getElementById("vramContainer");
            if (!models || models.length === 0) {
                container.innerHTML = `
                    <div class="py-4 flex flex-col items-center justify-center border border-dashed border-white/10 rounded-xl bg-black/25">
                        <span class="text-xl mb-1">💤</span>
                        <span class="text-[10px] font-semibold text-slate-500 tracking-wide uppercase">VRAM Resident: NONE</span>
                    </div>
                `;
                return;
            }
            
            let html = "";
            models.forEach(m => {
                const gbSize = (m.size_vram / 1024 / 1024 / 1024).toFixed(2);
                html += `
                    <div class="p-3 rounded-xl bg-purple-950/20 border border-purple-500/15 flex justify-between items-center text-xs">
                        <div>
                            <span class="text-[9px] bg-purple-500/20 border border-purple-500/30 px-1.5 py-0.5 rounded font-mono text-purple-300 uppercase tracking-wider">Loaded</span>
                            <h4 class="font-bold text-slate-200 mt-1.5 font-mono">${m.name.split(':')[0]}</h4>
                        </div>
                        <div class="text-right">
                            <span class="text-sm font-bold text-cyan-400 font-mono">${gbSize}</span>
                            <span class="text-[10px] text-slate-500 font-mono">GB</span>
                        </div>
                    </div>
                `;
            });
            container.innerHTML = html;
        }

        function updateRegistryUI(registry) {
            const tbody = document.getElementById("registryTableBody");
            let html = "";
            
            const roleMap = {
                "gemma-4-26B-A4B": "Supervisor / W1 Tier",
                "codegemma-7b-it": "W2 Coding Worker",
                "qwen3.6-35B-A3B": "W3 Explainer Tier",
                "codegemma-2b": "Autocompleter (FIM)"
            };

            registry.forEach(r => {
                const role = roleMap[r.name] || "Worker";
                const regBadge = r.registered 
                    ? `<span class="px-2 py-0.5 text-[9px] font-bold rounded-full bg-emerald-500/10 border border-emerald-500/20 text-emerald-400 uppercase font-mono">OK</span>`
                    : `<span class="px-2 py-0.5 text-[9px] font-bold rounded-full bg-rose-500/10 border border-rose-500/20 text-rose-400 uppercase font-mono">UNREG</span>`;
                
                const srcBadge = r.source_present 
                    ? `<span class="text-slate-300 font-mono text-[10px]">💾 ${r.source_type}</span>`
                    : `<span class="text-slate-500 font-mono text-[10px]">🚫 Missing</span>`;

                const btnPreload = r.registered
                    ? `<button onclick="triggerPreload('${r.name}')" class="px-2 py-1 text-[10px] rounded bg-black/40 border border-white/10 hover:border-purple-500 hover:text-white transition font-mono">Warm Load</button>`
                    : `<button disabled class="px-2 py-1 text-[10px] rounded bg-black/10 border border-white/5 text-slate-600 cursor-not-allowed font-mono">Warm Load</button>`;

                const btnRegister = !r.registered && r.source_present
                    ? `<button onclick="triggerRegisterSingle()" class="px-2 py-1 text-[10px] rounded bg-purple-600 text-white font-mono hover:bg-purple-500 transition">Register</button>`
                    : ``;

                html += `
                    <tr class="hover:bg-white/5 transition">
                        <td class="py-3 font-semibold text-slate-200">${role}</td>
                        <td class="py-3 font-mono text-slate-400 text-[11px]">${r.name}</td>
                        <td class="py-3">${srcBadge}</td>
                        <td class="py-3">${regBadge}</td>
                        <td class="py-3 text-right space-x-1.5">${btnRegister}${btnPreload}</td>
                    </tr>
                `;
            });
            tbody.innerHTML = html;
        }

        function updateLogsUI(logs) {
            const consoleBox = document.getElementById("terminalConsole");
            if (!logs || logs.length === 0) {
                consoleBox.innerHTML = `<div class="text-slate-500 italic text-center py-6">Waiting for activity logs...</div>`;
                return;
            }
            if (logs.length !== logsLength) {
                logsLength = logs.length;
                let html = "";
                logs.forEach(l => {
                    let line = l;
                    if (line.includes("[Orchestrator]")) line = `<span class="text-cyan-400 font-bold">${line}</span>`;
                    else if (line.includes("[Supervisor]")) line = `<span class="text-purple-400 font-bold">${line}</span>`;
                    else if (line.includes("[Worker]")) line = `<span class="text-amber-400 font-mono">${line}</span>`;
                    else if (line.includes("Successfully")) line = `<span class="text-emerald-400">${line}</span>`;
                    else if (line.includes("Error") || line.includes("failed")) line = `<span class="text-rose-400 font-semibold">${line}</span>`;
                    html += `<div>${line}</div>`;
                });
                consoleBox.innerHTML = html;
                consoleBox.scrollTop = consoleBox.scrollHeight;
            }
        }

        // Live Chat Playground Implementation
        async function sendPlaygroundQuery() {
            const input = document.getElementById("chatInput");
            const sendBtn = document.getElementById("sendBtn");
            const text = input.value.trim();
            if (!text) return;

            // Append User Message to Playground
            appendChatMessage("User", text);
            input.value = "";
            input.disabled = true;
            sendBtn.disabled = true;

            // Trigger timeline loader
            const timeline = document.getElementById("thinkingTimeline");
            const stepsContainer = document.getElementById("timelineSteps");
            timeline.classList.remove("hidden");
            stepsContainer.innerHTML = `<div>🟢 Initializing Routing Pipeline...</div>`;

            // Start polling timeline status during inference
            const timelineTimer = setInterval(async () => {
                try {
                    const statusRes = await fetch("/api/status");
                    const statusData = await statusRes.json();
                    if (statusData.logs && statusData.logs.length > 0) {
                        let html = "";
                        statusData.logs.slice(-5).forEach(l => {
                            html += `<div>⚙️ ${l}</div>`;
                        });
                        stepsContainer.innerHTML = html;
                    }
                } catch (e) {}
            }, 800);

            try {
                const res = await fetch("/ask", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ prompt: text, session_id: "playground" })
                });
                
                clearInterval(timelineTimer);
                timeline.classList.add("hidden");

                if (res.ok) {
                    const data = await res.json();
                    appendChatMessage("Serenity", data.answer, data.routing);
                } else {
                    appendChatMessage("Serenity", "❌ Error: Failed to generate agentic solution from worker pool.");
                }
            } catch (err) {
                clearInterval(timelineTimer);
                timeline.classList.add("hidden");
                appendChatMessage("Serenity", "❌ Error: Host API became completely unreachable.");
            } finally {
                input.disabled = false;
                sendBtn.disabled = false;
                input.focus();
            }
        }

        function appendChatMessage(sender, text, routing = null) {
            const chatLog = document.getElementById("chatLog");
            const bubble = document.createElement("div");
            bubble.className = "flex gap-3";
            const messageText = typeof text === "string" ? text : "No response was returned by the model.";
            
            const isUser = (sender === "User");
            const avatar = isUser ? "👤" : "🤖";
            const senderName = isUser ? "You" : "SerenityDev";
            const nameColor = isUser ? "text-cyan-400" : "text-purple-300";

            let routingBox = "";
            if (routing && typeof routing === "object") {
                const steps = Array.isArray(routing.steps) ? routing.steps : [];
                const stepCount = steps.length;
                let stepDetails = "";
                if (steps.length > 0) {
                    stepDetails = `<div class="mt-2 pl-4 border-l border-white/5 space-y-1 text-[10px] font-mono text-slate-400">`;
                    steps.forEach(s => {
                        stepDetails += `<div>🛠️ Step ${s.step}: <code>${s.tool}</code> ➡️ <em>${s.details}</em></div>`;
                    });
                    stepDetails += `</div>`;
                }

                routingBox = `
                    <div class="mt-3 p-3 rounded-lg bg-black/40 border border-white/5 text-[10px] font-mono text-slate-300">
                        <div class="flex justify-between items-center mb-1 text-purple-300 font-bold uppercase tracking-wider">
                            <span>🗺️ System Routing Details</span>
                            <span class="text-[9px] text-cyan-400">${routing.review_badge}</span>
                        </div>
                        <div>Target Worker: <span class="text-cyan-400 font-semibold">${routing.worker || "unknown"}</span> (${typeof routing.worker_model === "string" ? routing.worker_model.split(':')[0] : "unknown"})</div>
                        <div>Reasoning: <span class="italic">"${routing.reason || "No routing explanation was returned."}"</span></div>
                        ${stepDetails}
                    </div>
                `;
            }

            // HTML content with basic markdown rendering for premium markdown answers
            const formattedText = marked.parse ? marked.parse(messageText) : messageText.replace(/\n/g, "<br/>");

            bubble.innerHTML = `
                <div class="w-8 h-8 rounded-lg ${isUser ? 'bg-cyan-600' : 'bg-purple-600'} flex items-center justify-center text-xs font-bold shrink-0">${avatar}</div>
                <div class="bg-slate-900/60 border border-white/5 rounded-xl px-4 py-3 text-xs max-w-[85%] text-slate-200">
                    <p class="font-semibold ${nameColor} mb-1.5">${senderName}</p>
                    <div class="prose prose-invert prose-xs leading-relaxed max-w-none">${formattedText}</div>
                    ${routingBox}
                </div>
            `;
            chatLog.appendChild(bubble);
            chatLog.scrollTop = chatLog.scrollHeight;
        }

        function handleInputKey(event) {
            if (event.key === "Enter") {
                sendPlaygroundQuery();
            }
        }

        // Update Active Model API
        async function updateActiveModel() {
            isConsolidationUpdating = true;
            const selectVal = document.getElementById("activeModelSelect").value;
            try {
                await fetch("/api/config", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ current_model: selectVal })
                });
            } catch (err) {}
            isConsolidationUpdating = false;
        }

        // Update KV cache compression API
        async function updateCacheCompression() {
            isConsolidationUpdating = true;
            const kVal = document.getElementById("cacheTypeKSelect").value;
            const vVal = document.getElementById("cacheTypeVSelect").value;
            try {
                await fetch("/api/config", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ cache_type_k: kVal, cache_type_v: vVal })
                });
            } catch (err) {}
            isConsolidationUpdating = false;
        }
 
         // Quick action command handler
        async function sendControlCommand(command) {
            if (command === 'shutdown') {
                const confirmed = confirm("⚠️ Shutdown SerenityDev Orchestrator process?\nThis releases port 8002 completely.");
                if (!confirmed) return;
            }
            try {
                const res = await fetch(`/api/${command}`, { method: "POST" });
                if (command === 'shutdown') {
                    document.getElementById("countdownModal").classList.remove("hidden");
                    setTimeout(() => {
                        window.close();
                    }, 2500);
                }
            } catch (err) {}
        }

        async function triggerPreload(model) {
            try {
                await fetch(`/api/preload/${model}`, { method: "POST" });
            } catch (err) {}
        }

        async function triggerRegisterAll() {
            const btn = document.getElementById("btnRegisterAll");
            btn.disabled = true;
            btn.innerText = "Scanning...";
            try {
                await fetch("/api/register", { method: "POST" });
            } catch (err) {}
            setTimeout(() => {
                btn.disabled = false;
                btn.innerText = "Scan & Register Missing";
            }, 3000);
        }

        // Initial setup
        fetchStatus();
        setInterval(fetchStatus, 1000);
    </script>
</body>
</html>
"""
    return HTMLResponse(content=html_content)
