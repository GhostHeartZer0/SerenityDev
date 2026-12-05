import * as vscode from 'vscode';
import { API_BASE, workbenchHttp } from './httpClient.js';

export function registerSettingsPanel(
    context: vscode.ExtensionContext,
    onConfigUpdated: () => Promise<void>
): void {
    let panel: vscode.WebviewPanel | undefined;

    const loadState = async () => {
        const [cfgRes, modelsRes, statusRes] = await Promise.all([
            workbenchHttp<any>('GET', `${API_BASE}/config`, undefined, 4000).catch(() => ({ data: {} })),
            workbenchHttp<any>('GET', `${API_BASE}/models`, undefined, 5000).catch(() => ({ data: { models: [] } })),
            workbenchHttp<any>('GET', `${API_BASE}/status`, undefined, 4000).catch(() => ({ data: {} })),
        ]);
        return {
            config: cfgRes.data || {},
            models: modelsRes.data?.models || [],
            status: statusRes.data || {},
        };
    };

    context.subscriptions.push(
        vscode.commands.registerCommand('serenity.openSettings', async () => {
            if (panel) {
                panel.reveal(vscode.ViewColumn.One);
                panel.webview.postMessage({ type: 'state', payload: await loadState() });
                return;
            }

            panel = vscode.window.createWebviewPanel(
                'serenityLocalAiSettings',
                'SerenityIDE: Local AI Settings',
                vscode.ViewColumn.One,
                { enableScripts: true, retainContextWhenHidden: true }
            );

            panel.onDidDispose(() => { panel = undefined; }, null, context.subscriptions);

            panel.webview.onDidReceiveMessage(async (msg: any) => {
                if (msg.type === 'load') {
                    panel?.webview.postMessage({ type: 'state', payload: await loadState() });
                } else if (msg.type === 'saveConfig') {
                    try {
                        await workbenchHttp('POST', `${API_BASE}/config`, msg.body || {}, 6000);
                        await onConfigUpdated();
                        panel?.webview.postMessage({ type: 'saved', payload: await loadState() });
                    } catch (err: any) {
                        vscode.window.showErrorMessage(`Failed to save Serenity settings: ${err?.message || err}`);
                    }
                } else if (msg.type === 'autoDetect') {
                    await vscode.commands.executeCommand('serenity.autoDetectHardware');
                    panel?.webview.postMessage({ type: 'state', payload: await loadState() });
                } else if (msg.type === 'resetBreaker') {
                    await workbenchHttp('POST', `${API_BASE}/control/reset_breaker`, {}, 3000);
                    panel?.webview.postMessage({ type: 'state', payload: await loadState() });
                }
            }, null, context.subscriptions);

            panel.webview.html = getSettingsHtml();
            panel.webview.postMessage({ type: 'state', payload: await loadState() });
        })
    );
}

function getSettingsHtml(): string {
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<style>
  body { font-family: var(--vscode-font-family); color: var(--vscode-foreground); background: var(--vscode-editor-background); padding: 18px; max-width: 960px; margin: 0 auto; font-size: 12px; }
  h1 { font-size: 18px; margin-bottom: 12px; border-bottom: 1px solid var(--vscode-widget-border); padding-bottom: 8px; }
  .card { background: var(--vscode-editor-inactiveSelectionBackground, rgba(255,255,255,0.04)); border: 1px solid var(--vscode-widget-border); border-radius: 6px; padding: 12px; margin-bottom: 14px; }
  .card h2 { font-size: 13px; margin: 0 0 10px 0; color: var(--vscode-textLink-foreground); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 11px; }
  select, input, textarea { background: var(--vscode-input-background); color: var(--vscode-input-foreground); border: 1px solid var(--vscode-input-border, #444); border-radius: 4px; padding: 5px 7px; font-family: inherit; font-size: 12px; }
  .row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 8px; }
  button { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; border-radius: 4px; padding: 6px 12px; cursor: pointer; font-weight: 600; }
  button.secondary { background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground); }
  table { width: 100%; border-collapse: collapse; font-size: 11px; }
  th, td { text-align: left; padding: 5px 6px; border-bottom: 1px solid var(--vscode-widget-border); }
</style>
</head>
<body>
  <h1>SerenityIDE Local AI Settings</h1>

  <div class="card">
    <h2>Role Matrix (Agent, Supervisors, Workers & FIM :8081)</h2>
    <div class="grid" id="roleMatrix">
      <label>Current / Agent<select id="current_model"></select></label>
      <label>Supervisor High<select id="supervisor_high"></select></label>
      <label>Supervisor Low<select id="supervisor_low"></select></label>
      <label>Orchestrator Turbo<select id="orchestrator_turbo"></select></label>
      <label>W1 (Reasoning)<select id="w1_reasoning"></select></label>
      <label>W2 (Code Synthesis)<select id="w2_code"></select></label>
      <label>W3 (Fast Utilities)<select id="w3_fast"></select></label>
      <label>W4 (Specialized)<select id="w4_specialized"></select></label>
      <label>FIM (:8081 Slot)<select id="fim"></select></label>
    </div>
  </div>

  <div class="card">
    <h2>Dual-Slot Inference, Hardware & KV Cache</h2>
    <div class="grid">
      <label>Dual-Slot (:8080 + :8081)<select id="dual_slot_enabled"><option value="true">Enabled (VRAM Arbitrated)</option><option value="false">Disabled (Single Slot)</option></select></label>
      <label>Context Window<input id="context_window" type="number" min="512" step="512" /></label>
      <label>GPU Layers (-1 Auto, 0 CPU)<input id="gpu_layers" type="number" min="-1" /></label>
      <label>K Cache<select id="cache_type_k"><option value="f16">f16</option><option value="q8_0">q8_0</option><option value="q5_1">q5_1</option><option value="q4_0">q4_0</option><option value="turbo4_tcq">turbo4_tcq</option></select></label>
      <label>V Cache<select id="cache_type_v"><option value="f16">f16</option><option value="q8_0">q8_0</option><option value="q5_1">q5_1</option><option value="q4_0">q4_0</option><option value="turbo4_tcq">turbo4_tcq</option></select></label>
    </div>
    <div class="row">
      <button class="secondary" onclick="vscode.postMessage({type:'autoDetect'})">Auto-Detect Hardware</button>
    </div>
  </div>

  <div class="card">
    <h2>Permissions, 5-Stage Workflow & Verification</h2>
    <div class="grid">
      <label>Permission Level
        <select id="permission_level">
          <option value="read_only">Read-Only (Observe)</option>
          <option value="edit">Edit Files (No Commands)</option>
          <option value="ask_command">Ask Before Commands</option>
          <option value="full_auto">Full Auto</option>
        </select>
      </label>
      <label>Optional 5-Stage Workflow
        <select id="workflow_enabled"><option value="false">Off (Direct)</option><option value="true">On (Plan -> Refine -> Execute -> Verify -> Test/Doc)</option></select>
      </label>
      <label>Post-Edit Verification Gate
        <select id="post_edit_verify"><option value="true">Enabled</option><option value="false">Disabled</option></select>
      </label>
      <label>Repeat Detection<select id="repeat_detection"><option value="lazy">Lazy</option><option value="hyper">Hyper</option><option value="off">Off</option></select></label>
    </div>
    <div class="row">
      <label style="flex:1;">Approved Command Regex Patterns (one per line)
        <textarea id="approved_command_patterns" rows="3" placeholder="^pytest\\b"></textarea>
      </label>
    </div>
    <div class="row">
      <span id="breakerStatus">CircuitBreaker: closed</span>
      <button class="secondary" onclick="vscode.postMessage({type:'resetBreaker'})">Reset Circuit Breaker</button>
      <button onclick="saveAll()">Save Settings</button>
      <span id="saveMsg" style="color:#4ade80;"></span>
    </div>
  </div>

  <div class="card">
    <h2>GGUF Model Inspector</h2>
    <table>
      <thead><tr><th>Model</th><th>Quant</th><th>Size</th><th>Layers</th><th>Max Ctx</th><th>MoE</th></tr></thead>
      <tbody id="ggufTable"></tbody>
    </table>
  </div>

<script>
const vscode = acquireVsCodeApi();
const roleKeys = ['supervisor_high','supervisor_low','orchestrator_turbo','w1_reasoning','w2_code','w3_fast','w4_specialized','fim'];

function fillSelect(id, options, selected) {
  const el = document.getElementById(id);
  if (!el) return;
  el.innerHTML = options.map(o => '<option value="' + o + '"' + (o === selected ? ' selected' : '') + '>' + o + '</option>').join('');
}

window.addEventListener('message', (ev) => {
  const msg = ev.data;
  if (msg.type === 'state' || msg.type === 'saved') {
    const { config, models, status } = msg.payload || {};
    const avail = Array.isArray(config.available_models) ? config.available_models : [];
    fillSelect('current_model', avail.length ? avail : [config.current_model || ''], config.current_model);
    const roles = config.roles || {};
    for (const rk of roleKeys) {
      const opts = avail.length ? avail : [roles[rk] || ''];
      fillSelect(rk, opts, roles[rk]);
    }
    document.getElementById('dual_slot_enabled').value = String(config.dual_slot_enabled ?? true);
    document.getElementById('context_window').value = config.context_window || 16384;
    document.getElementById('gpu_layers').value = config.gpu_layers ?? -1;
    document.getElementById('cache_type_k').value = config.cache_type_k || 'f16';
    document.getElementById('cache_type_v').value = config.cache_type_v || 'f16';
    document.getElementById('permission_level').value = config.permission_level || 'ask_command';
    document.getElementById('workflow_enabled').value = String(config.workflow_enabled ?? false);
    document.getElementById('post_edit_verify').value = String(config.post_edit_verify ?? true);
    document.getElementById('repeat_detection').value = config.repeat_detection || 'lazy';
    document.getElementById('approved_command_patterns').value = (config.approved_command_patterns || []).join('\\n');

    const cb = status.circuit_breaker || {};
    document.getElementById('breakerStatus').textContent = 'CircuitBreaker: ' + (cb.state || 'closed') + ' (failures=' + (cb.failures || 0) + ')';

    const rows = (models || []).filter(m => m.gguf_metadata && avail.includes(m.id)).map(m => {
      const g = m.gguf_metadata;
      return '<tr><td>' + m.id + '</td><td>' + (g.quantization || '-') + '</td><td>' + (g.size_gib ?? '-') + ' GiB</td><td>' + (g.layers ?? '-') + '</td><td>' + (g.context_length ?? '-') + '</td><td>' + (g.is_moe ? ('Yes (' + (g.expert_used_count || '?') + '/' + (g.expert_count || '?') + ')') : 'No') + '</td></tr>';
    });
    document.getElementById('ggufTable').innerHTML = rows.join('') || '<tr><td colspan="6">No local GGUFs scanned.</td></tr>';
    if (msg.type === 'saved') {
      document.getElementById('saveMsg').textContent = 'Saved!';
      setTimeout(() => { document.getElementById('saveMsg').textContent = ''; }, 2500);
    }
  }
});

function saveAll() {
  const roles = {};
  for (const rk of roleKeys) {
    const el = document.getElementById(rk);
    if (el && el.value) roles[rk] = el.value;
  }
  const pats = document.getElementById('approved_command_patterns').value.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
  vscode.postMessage({
    type: 'saveConfig',
    body: {
      current_model: document.getElementById('current_model').value,
      roles,
      dual_slot_enabled: document.getElementById('dual_slot_enabled').value === 'true',
      context_window: Number(document.getElementById('context_window').value || 16384),
      gpu_layers: Number(document.getElementById('gpu_layers').value),
      cache_type_k: document.getElementById('cache_type_k').value,
      cache_type_v: document.getElementById('cache_type_v').value,
      permission_level: document.getElementById('permission_level').value,
      workflow_enabled: document.getElementById('workflow_enabled').value === 'true',
      post_edit_verify: document.getElementById('post_edit_verify').value === 'true',
      repeat_detection: document.getElementById('repeat_detection').value,
      approved_command_patterns: pats
    }
  });
}

vscode.postMessage({ type: 'load' });
</script>
</body>
</html>`;
}
