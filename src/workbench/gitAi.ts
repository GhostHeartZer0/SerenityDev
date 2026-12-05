import * as path from 'path';
import * as vscode from 'vscode';
import { API_BASE, workbenchHttp } from './httpClient.js';

function getWorkspaceDir(): string {
    return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || '';
}

export function registerGitAiCommands(context: vscode.ExtensionContext): void {
    context.subscriptions.push(
        vscode.commands.registerCommand('serenity.gitGenerateCommitMessage', async () => {
            const ws = getWorkspaceDir();
            if (!ws) {
                vscode.window.showWarningMessage('Open a workspace folder first.');
                return;
            }
            try {
                const res = await workbenchHttp<{ message?: string }>(
                    'POST',
                    `${API_BASE}/git/commit_message`,
                    { workspace_dir: ws },
                    35000
                );
                const msg = (res.data?.message || '').trim();
                if (!msg) {
                    vscode.window.showInformationMessage('No staged changes to generate a commit message for.');
                    return;
                }
                const gitExt = vscode.extensions.getExtension('vscode.git');
                const gitApi = gitExt?.isActive ? gitExt.exports.getAPI(1) : undefined;
                const repo = gitApi?.repositories?.[0];
                if (repo?.inputBox) {
                    repo.inputBox.value = msg;
                } else {
                    await vscode.env.clipboard.writeText(msg);
                    vscode.window.showInformationMessage('Commit message copied to clipboard.');
                }
            } catch (err: any) {
                vscode.window.showErrorMessage(`Serenity Git AI failed: ${err?.message || err}`);
            }
        }),

        vscode.commands.registerCommand('serenity.gitReviewStagedDiff', async () => {
            const ws = getWorkspaceDir();
            if (!ws) {
                vscode.window.showWarningMessage('Open a workspace folder first.');
                return;
            }
            try {
                const res = await workbenchHttp<{ review?: string }>(
                    'POST',
                    `${API_BASE}/git/review_diff`,
                    { workspace_dir: ws },
                    45000
                );
                const doc = await vscode.workspace.openTextDocument({
                    content: `# Serenity Staged Diff Review\n\n${res.data?.review || 'No staged changes.'}`,
                    language: 'markdown',
                });
                await vscode.window.showTextDocument(doc, { preview: true });
            } catch (err: any) {
                vscode.window.showErrorMessage(`Serenity Diff Review failed: ${err?.message || err}`);
            }
        }),

        vscode.commands.registerCommand('serenity.gitResolveMergeConflict', async () => {
            const ws = getWorkspaceDir();
            if (!ws) {
                vscode.window.showWarningMessage('Open a workspace folder first.');
                return;
            }
            const activeFile = vscode.window.activeTextEditor?.document.uri.fsPath;
            const relPath = activeFile && activeFile.startsWith(ws) ? path.relative(ws, activeFile) : undefined;
            try {
                const res = await workbenchHttp<{
                    has_conflicts?: boolean;
                    file_path?: string;
                    resolved?: string;
                }>(
                    'POST',
                    `${API_BASE}/git/resolve_conflict`,
                    { workspace_dir: ws, file_path: relPath },
                    45000
                );
                if (!res.data?.has_conflicts || !res.data?.file_path) {
                    vscode.window.showInformationMessage('No merge conflicts detected.');
                    return;
                }
                const targetUri = vscode.Uri.file(path.join(ws, res.data.file_path));
                const proposedDoc = await vscode.workspace.openTextDocument({
                    content: res.data.resolved || '',
                    language: vscode.window.activeTextEditor?.document.languageId || 'plaintext',
                });
                await vscode.commands.executeCommand(
                    'vscode.diff',
                    targetUri,
                    proposedDoc.uri,
                    `Serenity Conflict Resolution: ${res.data.file_path}`
                );
            } catch (err: any) {
                vscode.window.showErrorMessage(`Serenity Conflict Resolution failed: ${err?.message || err}`);
            }
        })
    );
}
