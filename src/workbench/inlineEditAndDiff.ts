import * as http from 'http';
import * as path from 'path';
import * as vscode from 'vscode';
import { API_BASE, getAuthToken, SERVER_HOST, SERVER_PORT, workbenchHttp } from './httpClient.js';

interface PendingFileEdit {
    backupId: string;
    filePath: string;
    startLine: number;
    endLine: number;
}

const pendingEditsByPath = new Map<string, PendingFileEdit>();
const codeLensChangedEmitter = new vscode.EventEmitter<void>();

const addedLineDecoration = vscode.window.createTextEditorDecorationType({
    backgroundColor: 'rgba(34, 197, 94, 0.14)',
    isWholeLine: true,
    overviewRulerColor: 'rgba(34, 197, 94, 0.7)',
    overviewRulerLane: vscode.OverviewRulerLane.Right,
});

function applyHunkDecorations(): void {
    for (const editor of vscode.window.visibleTextEditors) {
        const entry = pendingEditsByPath.get(path.resolve(editor.document.uri.fsPath));
        if (!entry) {
            editor.setDecorations(addedLineDecoration, []);
            continue;
        }
        const s = Math.max(0, Math.min(entry.startLine, editor.document.lineCount - 1));
        const e = Math.max(s, Math.min(entry.endLine, editor.document.lineCount - 1));
        editor.setDecorations(addedLineDecoration, [new vscode.Range(s, 0, e, 0)]);
    }
}

export function trackPendingEdit(backupId: string, filePath: string, startLine = 0, endLine = 20): void {
    if (!backupId || !filePath) { return; }
    const absPath = path.resolve(filePath);
    pendingEditsByPath.set(absPath, { backupId, filePath: absPath, startLine, endLine });
    applyHunkDecorations();
    codeLensChangedEmitter.fire();
}

export function clearPendingEditByBackup(backupId: string): void {
    for (const [k, v] of pendingEditsByPath.entries()) {
        if (v.backupId === backupId) {
            pendingEditsByPath.delete(k);
        }
    }
    applyHunkDecorations();
    codeLensChangedEmitter.fire();
}

export function registerInlineEditAndDiff(context: vscode.ExtensionContext): void {
    // 1. Virtual document provider for backup snapshots
    const backupProvider: vscode.TextDocumentContentProvider = {
        async provideTextDocumentContent(uri: vscode.Uri): Promise<string> {
            const backupId = uri.authority || uri.path.replace(/^\/+/, '').split('/')[0];
            if (!backupId) { return ''; }
            try {
                const res = await workbenchHttp<{ content?: string }>('GET', `${API_BASE}/edit/backup/${encodeURIComponent(backupId)}`, undefined, 4000);
                return typeof res.data?.content === 'string' ? res.data.content : '';
            } catch {
                return '// Original backup snapshot unavailable';
            }
        },
    };

    // 2. CodeLens provider for inline Accept / Reject / Diff
    const lensProvider: vscode.CodeLensProvider = {
        onDidChangeCodeLenses: codeLensChangedEmitter.event,
        provideCodeLenses(document: vscode.TextDocument): vscode.CodeLens[] {
            const entry = pendingEditsByPath.get(path.resolve(document.uri.fsPath));
            if (!entry) { return []; }
            const line = Math.max(0, Math.min(entry.startLine, document.lineCount - 1));
            const range = new vscode.Range(line, 0, line, 0);
            return [
                new vscode.CodeLens(range, {
                    title: '✓ Accept Edit',
                    command: 'serenity.keepEdit',
                    arguments: [entry.backupId],
                }),
                new vscode.CodeLens(range, {
                    title: '✕ Reject Edit',
                    command: 'serenity.revertEdit',
                    arguments: [entry.backupId],
                }),
                new vscode.CodeLens(range, {
                    title: '⇄ Open Diff',
                    command: 'serenity.reviewEditDiff',
                    arguments: [entry.backupId, entry.filePath],
                }),
            ];
        },
    };

    context.subscriptions.push(
        addedLineDecoration,
        codeLensChangedEmitter,
        vscode.workspace.registerTextDocumentContentProvider('serenity-backup', backupProvider),
        vscode.languages.registerCodeLensProvider({ scheme: 'file' }, lensProvider),
        vscode.window.onDidChangeVisibleTextEditors(() => applyHunkDecorations()),
        vscode.commands.registerCommand('serenity.reviewEditDiff', async (backupId: string, filePath?: string) => {
            if (!backupId) { return; }
            let targetPath = filePath;
            if (!targetPath) {
                const res = await workbenchHttp<{ file_path?: string }>('GET', `${API_BASE}/edit/backup/${encodeURIComponent(backupId)}`, undefined, 4000);
                targetPath = res.data?.file_path;
            }
            if (!targetPath) {
                vscode.window.showWarningMessage('Unable to locate target file for diff.');
                return;
            }
            const rightUri = vscode.Uri.file(targetPath);
            const leftUri = vscode.Uri.parse(`serenity-backup://${encodeURIComponent(backupId)}/${path.basename(targetPath)}`);
            await vscode.commands.executeCommand('vscode.diff', leftUri, rightUri, `Serenity Diff: ${path.basename(targetPath)}`);
        }),
        vscode.commands.registerCommand('serenity.restoreCheckpoint', async (checkpointId?: string) => {
            try {
                let targetId = checkpointId;
                if (!targetId) {
                    const wsDir = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || '';
                    const listRes = await workbenchHttp<{ checkpoints?: any[] }>('GET', `${API_BASE}/checkpoints?workspace_dir=${encodeURIComponent(wsDir)}`, undefined, 4000);
                    const cps = listRes.data?.checkpoints || [];
                    if (cps.length === 0) {
                        vscode.window.showInformationMessage('No checkpoints available.');
                        return;
                    }
                    const picked = await vscode.window.showQuickPick(
                        cps.map((c: any) => ({ label: c.label || c.id, description: c.id, id: c.id })),
                        { placeHolder: 'Select pre-edit checkpoint to restore' }
                    );
                    if (!picked) { return; }
                    targetId = picked.id;
                }
                await workbenchHttp('POST', `${API_BASE}/checkpoints/restore`, { checkpoint_id: targetId }, 10000);
                pendingEditsByPath.clear();
                applyHunkDecorations();
                codeLensChangedEmitter.fire();
                vscode.window.showInformationMessage(`⏪ Restored workspace checkpoint (${targetId}).`);
            } catch (err: any) {
                vscode.window.showErrorMessage(`Checkpoint restore failed: ${err?.message || err}`);
            }
        }),
        vscode.commands.registerCommand('serenity.inlineEdit', async () => {
            const editor = vscode.window.activeTextEditor;
            if (!editor) {
                vscode.window.showWarningMessage('Open a file to use Serenity Inline Edit.');
                return;
            }
            const instruction = await vscode.window.showInputBox({
                prompt: 'Serenity Inline Edit (Ctrl+K): Describe the code change',
                placeHolder: 'e.g. Add input validation and handle null edge case',
            });
            if (!instruction || !instruction.trim()) { return; }

            const doc = editor.document;
            const relPath = vscode.workspace.asRelativePath(doc.uri, false);
            const hasSel = !editor.selection.isEmpty;
            const targetRange = hasSel
                ? new vscode.Range(editor.selection.start.line, 0, editor.selection.end.line, doc.lineAt(editor.selection.end.line).text.length)
                : new vscode.Range(0, 0, doc.lineCount - 1, doc.lineAt(doc.lineCount - 1).text.length);
            const originalSlice = doc.getText(targetRange);
            const wsDir = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || '';

            await vscode.window.withProgress({
                location: vscode.ProgressLocation.Notification,
                title: `Serenity Inline Edit: ${relPath}`,
                cancellable: true,
            }, async (_progress, token) => {
                const prompt =
                    `Apply this inline edit to \`${relPath}\` (${doc.languageId}): ${instruction.trim()}\n` +
                    `Use \`replace_string_in_file\` or \`write_file\` directly on \`${relPath}\`.\n` +
                    `Target block (L${targetRange.start.line + 1}-L${targetRange.end.line + 1}):\n` +
                    `\`\`\`${doc.languageId}\n${originalSlice.slice(0, 6000)}\n\`\`\``;

                await new Promise<void>((resolve) => {
                    const bodyStr = JSON.stringify({
                        prompt,
                        mode: 'execute',
                        session_id: `inline_${Date.now()}`,
                        workspace_dir: wsDir,
                        stateless: true,
                    });
                    const authToken = getAuthToken();
                    const req = http.request({
                        hostname: SERVER_HOST,
                        port: SERVER_PORT,
                        path: '/ask_stream',
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'Content-Length': Buffer.byteLength(bodyStr),
                            ...(authToken ? { 'Authorization': `Bearer ${authToken}` } : {}),
                        },
                    }, (res) => {
                        let buf = '';
                        res.on('data', (chunk: Buffer) => {
                            buf += chunk.toString('utf8');
                            const lines = buf.split(/\r?\n/);
                            buf = lines.pop() ?? '';
                            for (const line of lines) {
                                const trimmed = line.trim();
                                if (!trimmed.startsWith('data:')) { continue; }
                                const payload = trimmed.slice(5).trim();
                                if (!payload || payload === '[DONE]') { continue; }
                                try {
                                    const ev = JSON.parse(payload);
                                    if (ev.type === 'edit_proof' && ev.backup_id && ev.file_path) {
                                        trackPendingEdit(ev.backup_id, ev.file_path, targetRange.start.line, targetRange.end.line);
                                    }
                                } catch { /* ignore */ }
                            }
                        });
                        res.on('end', () => resolve());
                        res.on('error', () => resolve());
                    });
                    token.onCancellationRequested(() => { req.destroy(); resolve(); });
                    req.on('error', () => resolve());
                    req.write(bodyStr);
                    req.end();
                });
            });
        })
    );
}
