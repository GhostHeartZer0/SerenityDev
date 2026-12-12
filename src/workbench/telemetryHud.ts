import * as vscode from 'vscode';

/**
 * Lightweight telemetry HUD for the SerenityDev workbench.
 *
 * Reconstructed 2026-12-12: src/extension.ts (PQC v2 split, ce6c4bc) imports
 * TelemetryHud from ./workbench/telemetryHud.js, but the module was never
 * committed. This implementation restores the exact API surface used by
 * extension.ts: constructor, syncFromStatus(statusData), update(data),
 * dispose(). Payloads are handled defensively: the SSE 'telemetry' event can
 * carry a SystemMonitor.get_snapshot() shape (cpu_percent, ram_percent,
 * gpu_name, vram_used_gib, vram_total_gib, gpu_util_percent, gpu_temp_c)
 * optionally merged with inference_telemetry (tokens/sec etc.).
 */
export class TelemetryHud implements vscode.Disposable {
    private readonly item: vscode.StatusBarItem;
    private lastTextUpdate = 0;
    private pending: Record<string, any> | null = null;
    private pendingTimer: ReturnType<typeof setTimeout> | null = null;

    constructor() {
        this.item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 99);
        this.item.command = 'serenity.toggleServer';
        this.item.text = '$(dashboard) Serenity';
        this.item.tooltip = 'SerenityDev telemetry - click to toggle the local server';
        this.item.show();
    }

    /** Merge a status snapshot (SerenityStatusBarController.refresh() is void-typed; kept defensive). */
    syncFromStatus(statusData: unknown): void {
        if (!statusData || typeof statusData !== 'object') {
            return;
        }
        const snap = statusData as Record<string, any>;
        const bits = this._formatBits(snap);
        if (bits.length) {
            this._applyText(bits.join(' | '), this._formatTooltip(snap));
        }
    }

    /** Apply one SSE telemetry event (data.type === 'telemetry'), throttled to 4 Hz. */
    update(data: unknown): void {
        if (!data || typeof data !== 'object') {
            return;
        }
        const merged: Record<string, any> = { ...(data as Record<string, any>) };
        const nested = merged.telemetry;
        if (nested && typeof nested === 'object') {
            Object.assign(merged, nested);
        }
        const inf = merged.inference_telemetry;
        if (inf && typeof inf === 'object') {
            Object.assign(merged, inf);
        }
        const now = Date.now();
        if (now - this.lastTextUpdate < 250) {
            this.pending = merged;
            if (!this.pendingTimer) {
                this.pendingTimer = setTimeout(() => {
                    this.pendingTimer = null;
                    if (this.pending) {
                        const p = this.pending;
                        this.pending = null;
                        this.syncFromStatus(p);
                    }
                }, 250);
            }
            return;
        }
        this.syncFromStatus(merged);
    }

    private _formatBits(snap: Record<string, any>): string[] {
        const bits: string[] = [];
        const tps = snap.tokens_per_second ?? snap.tps ?? snap.tokensPerSecond;
        if (typeof tps === 'number' && tps > 0) {
            bits.push(`${tps.toFixed(1)} t/s`);
        }
        if (typeof snap.gpu_util_percent === 'number') {
            bits.push(`GPU ${snap.gpu_util_percent}%`);
        }
        if (typeof snap.vram_used_gib === 'number' && typeof snap.vram_total_gib === 'number' && snap.vram_total_gib > 0) {
            bits.push(`VRAM ${snap.vram_used_gib.toFixed(1)}/${snap.vram_total_gib.toFixed(0)}G`);
        }
        if (typeof snap.cpu_percent === 'number') {
            bits.push(`CPU ${Math.round(snap.cpu_percent)}%`);
        }
        if (typeof snap.ram_percent === 'number') {
            bits.push(`RAM ${Math.round(snap.ram_percent)}%`);
        }
        return bits;
    }

    private _formatTooltip(snap: Record<string, any>): string {
        const lines: string[] = ['SerenityDev telemetry'];
        if (typeof snap.gpu_name === 'string' && snap.gpu_name) {
            lines.push(`GPU: ${snap.gpu_name}`);
        }
        if (typeof snap.gpu_temp_c === 'number') {
            lines.push(`GPU temp: ${snap.gpu_temp_c} C`);
        }
        if (typeof snap.cpu_cores === 'number') {
            lines.push(`CPU cores: ${snap.cpu_cores}`);
        }
        if (typeof snap.ram_used_gb === 'number' && typeof snap.ram_total_gb === 'number') {
            lines.push(`RAM: ${snap.ram_used_gb}/${snap.ram_total_gb} GB`);
        }
        return lines.join('\n');
    }

    private _applyText(text: string, tooltip: string): void {
        this.lastTextUpdate = Date.now();
        this.item.text = `$(dashboard) ${text}`;
        this.item.tooltip = tooltip;
    }

    dispose(): void {
        if (this.pendingTimer) {
            clearTimeout(this.pendingTimer);
            this.pendingTimer = null;
        }
        this.item.dispose();
    }
}