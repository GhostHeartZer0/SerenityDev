import * as vscode from 'vscode';
import { API_BASE, workbenchHttp } from './httpClient.js';

export class SerenityStatusBarController implements vscode.Disposable {
    private readonly primaryItem: vscode.StatusBarItem;
    private readonly unloadItem: vscode.StatusBarItem;
    private readonly airGapItem: vscode.StatusBarItem;
    private polling = false;

    constructor() {
        this.primaryItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
        this.primaryItem.command = 'serenity.showMenu';
        this.primaryItem.text = '$(sync~spin) Serenity: Starting...';
        this.primaryItem.show();

        this.unloadItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 99);
        this.unloadItem.command = 'serenity.unloadModel';
        this.unloadItem.text = '$(trash) Free VRAM';
        this.unloadItem.tooltip = 'Unload active models from GPU VRAM (:8080 & :8081)';

        this.airGapItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 98);
        this.airGapItem.command = 'serenity.toggleOfflineMode';
        this.airGapItem.text = '$(globe) Local';
        this.airGapItem.tooltip = 'Toggle Air-Gap / Offline Mode';
        this.airGapItem.show();
    }

    async refresh(): Promise<void> {
        if (this.polling) { return; }
        this.polling = true;
        try {
            const res = await workbenchHttp<any>('GET', `${API_BASE}/status`, undefined, 4000);
            if (res.status >= 400 || !res.data) { throw new Error(`HTTP ${res.status}`); }
            const d = res.data;
            const status = d.status;
            const currentModel = String(d.current_model || 'Supervisor');
            const modelShort = currentModel.split('\\').pop()?.split('/').pop()?.replace(/\.gguf$/i, '') || currentModel;
            const gpuMem = d.gpu_memory;
            const telem = d.telemetry;
            const vramUsed = gpuMem?.used ?? telem?.vram_used_gib;
            const vramFree = telem?.vram_free_gib;
            const vramTotal = gpuMem?.total ?? telem?.vram_total_gib;
            const vramPart = vramUsed !== undefined
                ? (vramFree !== undefined ? ` | ${vramUsed}G/${vramFree}G free` : ` | ${vramUsed}/${vramTotal ?? '?'}G`)
                : '';
            const ctxK = d.context_window ? `${Math.round(Number(d.context_window) / 1024)}k` : '16k';
            const kvStr = `${d.cache_type_k || 'f16'}/${d.cache_type_v || 'f16'}`;
            const permLabel = String(d.permission_level || 'ask_command');
            const fimSlot = d.slots?.fim;
            const slotStr = fimSlot?.online ? ':8080+:8081' : ':8080';

            if (status === 'online') {
                this.primaryItem.text = `$(check) ${modelShort}${vramPart} | ${ctxK} (${kvStr}) [${slotStr}]`;
                this.primaryItem.tooltip = `SerenityIDE Online (${currentModel})\nPermission: ${permLabel} | Slots: ${slotStr}\nFIM Slot: ${fimSlot?.status || 'idle'}\nClick for Control Panel`;
                this.primaryItem.backgroundColor = undefined;
            } else if (status === 'paused') {
                this.primaryItem.text = '$(pause) Serenity: Paused';
                this.primaryItem.tooltip = 'SerenityDev Server Paused\nClick to Resume';
                this.primaryItem.backgroundColor = new vscode.ThemeColor('statusBarItem.errorBackground');
            }

            const hasLoaded = (Array.isArray(d.loaded_vram) && d.loaded_vram.length > 0) || Boolean(fimSlot?.online);
            if (hasLoaded) { this.unloadItem.show(); } else { this.unloadItem.hide(); }

            if (d.offline_mode) {
                this.airGapItem.text = '$(shield) Air-Gap ON';
                this.airGapItem.backgroundColor = new vscode.ThemeColor('statusBarItem.warningBackground');
            } else {
                this.airGapItem.text = '$(globe) Local';
                this.airGapItem.backgroundColor = undefined;
            }
            this.airGapItem.show();
        } catch {
            this.primaryItem.text = '$(error) Serenity: Offline';
            this.primaryItem.tooltip = 'SerenityDev Server Offline — Click for Control Panel';
            this.primaryItem.backgroundColor = undefined;
            this.unloadItem.hide();
        } finally {
            this.polling = false;
        }
        this.primaryItem.show();
    }

    dispose(): void {
        this.primaryItem.dispose();
        this.unloadItem.dispose();
        this.airGapItem.dispose();
    }
}
