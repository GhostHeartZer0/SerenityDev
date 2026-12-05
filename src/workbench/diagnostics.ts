import * as vscode from 'vscode';
import { API_BASE, workbenchHttp } from './httpClient.js';

export function formatWorkspaceProblems(maxItems = 25): string {
    const all = vscode.languages.getDiagnostics();
    const lines: string[] = [];
    for (const [uri, diags] of all) {
        if (uri.scheme !== 'file') { continue; }
        const rel = vscode.workspace.asRelativePath(uri, false);
        for (const d of diags) {
            if (d.severity !== vscode.DiagnosticSeverity.Error && d.severity !== vscode.DiagnosticSeverity.Warning) {
                continue;
            }
            const sev = d.severity === vscode.DiagnosticSeverity.Error ? 'ERROR' : 'WARN';
            lines.push(`- [${sev}] ${rel}:${d.range.start.line + 1}:${d.range.start.character + 1} ${d.message}`);
            if (lines.length >= maxItems) {
                return lines.join('\n');
            }
        }
    }
    return lines.join('\n');
}

export function registerDiagnosticsSync(context: vscode.ExtensionContext): void {
    let timer: NodeJS.Timeout | undefined;
    const syncNow = async () => {
        const wsDir = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || '';
        const payload: any[] = [];
        for (const [uri, diags] of vscode.languages.getDiagnostics()) {
            if (uri.scheme !== 'file') { continue; }
            const rel = vscode.workspace.asRelativePath(uri, false);
            for (const d of diags) {
                if (d.severity !== vscode.DiagnosticSeverity.Error && d.severity !== vscode.DiagnosticSeverity.Warning) {
                    continue;
                }
                payload.push({
                    path: rel,
                    line: d.range.start.line + 1,
                    column: d.range.start.character + 1,
                    severity: d.severity === vscode.DiagnosticSeverity.Error ? 'error' : 'warning',
                    message: d.message,
                    source: d.source || 'lsp',
                });
                if (payload.length >= 150) { break; }
            }
            if (payload.length >= 150) { break; }
        }
        try {
            await workbenchHttp('POST', `${API_BASE}/diagnostics/sync`, {
                workspace_dir: wsDir,
                diagnostics: payload,
            }, 3000);
        } catch { /* server may not be started yet */ }
    };

    const scheduleSync = () => {
        if (timer) { clearTimeout(timer); }
        timer = setTimeout(() => { void syncNow(); }, 400);
    };

    context.subscriptions.push(
        vscode.languages.onDidChangeDiagnostics(scheduleSync),
        { dispose: () => { if (timer) { clearTimeout(timer); } } }
    );
    scheduleSync();
}
