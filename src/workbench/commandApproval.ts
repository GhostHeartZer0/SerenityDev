import * as vscode from 'vscode';
import { API_BASE, workbenchHttp } from './httpClient.js';

const activePrompts = new Set<string>();

export async function handleCommandApprovalRequest(req: {
    approval_id: string;
    command: string;
    cwd?: string;
    kind?: string;
    metadata?: {
        file_path?: string;
        tool_name?: string;
        sha256?: string;
        previous_content?: string;
    };
}): Promise<void> {
    if (!req?.approval_id || activePrompts.has(req.approval_id)) {
        return;
    }
    activePrompts.add(req.approval_id);
    try {
        let decision = 'deny';
        let pattern: string | undefined;

        if (req.kind === 'dynamic_tool' && req.metadata?.file_path) {
            const leftDoc = await vscode.workspace.openTextDocument({
                content: req.metadata.previous_content || '',
                language: 'python',
            });
            const rightUri = vscode.Uri.file(req.metadata.file_path);
            await vscode.commands.executeCommand(
                'vscode.diff',
                leftDoc.uri,
                rightUri,
                `Serenity Dynamic Tool Review: ${req.metadata.tool_name || 'tool'}`
            );

            const msg = `Serenity requests approval to register dynamic tool:\n\n${req.command}\n\nInspect the diff editor before approving.`;
            const choice = await vscode.window.showWarningMessage(
                msg,
                { modal: true },
                'Approve & Register',
                'Deny'
            );
            if (choice === 'Approve & Register') {
                decision = 'allow_once';
            }
        } else {
            const msg = `Serenity requests permission to run command:\n\n${req.command}\n\nWorking dir: ${req.cwd || '(workspace)'}`;
            const choice = await vscode.window.showWarningMessage(
                msg,
                { modal: true },
                'Run Once',
                'Always Allow Pattern',
                'Deny'
            );

            if (choice === 'Run Once') {
                decision = 'allow_once';
            } else if (choice === 'Always Allow Pattern') {
                const firstTok = req.command.trim().split(/\s+/)[0] || '';
                const escaped = firstTok.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
                const pat = await vscode.window.showInputBox({
                    prompt: 'Confirm regex pattern to allowlist for future commands',
                    value: `^${escaped}(\\s+|$)`,
                });
                if (pat && pat.trim()) {
                    decision = 'allow_pattern';
                    pattern = pat.trim();
                }
            }
        }

        await workbenchHttp('POST', `${API_BASE}/approvals/resolve`, {
            approval_id: req.approval_id,
            decision,
            pattern,
        }, 5000);
    } catch (err) {
        console.error('[Serenity] Approval resolution error:', err);
    } finally {
        activePrompts.delete(req.approval_id);
    }
}

export function registerApprovalPoller(context: vscode.ExtensionContext): void {
    const timer = setInterval(async () => {
        try {
            const res = await workbenchHttp<{ pending?: any[] }>('GET', `${API_BASE}/approvals/pending`, undefined, 2500);
            const list = res.data?.pending;
            if (Array.isArray(list)) {
                for (const item of list) {
                    void handleCommandApprovalRequest(item);
                }
            }
        } catch { /* ignore when offline */ }
    }, 2500);

    context.subscriptions.push({ dispose: () => clearInterval(timer) });
}
