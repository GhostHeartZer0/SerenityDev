/// <reference types="node" />

import * as http from 'http';
import * as vscode from 'vscode';
declare const require: any;
import * as cp from 'child_process';
import * as path from 'path';
import * as fs from 'fs';
import { randomBytes } from 'crypto';
import { API_BASE, SERVER_BASE, SERVER_HOST, SERVER_PORT, workbenchHttp } from './workbench/httpClient.js';
import { SerenityStatusBarController } from './workbench/statusBar.js';
import { registerDiagnosticsSync } from './workbench/diagnostics.js';
import { registerTerminalWatcher } from './workbench/terminalWatcher.js';
import { handleCommandApprovalRequest, registerApprovalPoller } from './workbench/commandApproval.js';
import { clearPendingEditByBackup, registerInlineEditAndDiff, trackPendingEdit } from './workbench/inlineEditAndDiff.js';
import { resolveContextPills } from './workbench/contextPills.js';
import { registerSettingsPanel } from './workbench/settingsPanel.js';
import { registerGitAiCommands } from './workbench/gitAi.js';

const serenityHttp = workbenchHttp;

function makeHttpError(status: number, data: any): any {
    const e: any = new Error(`HTTP ${status}`);
    e.response = { status, data };
    return e;
}

type SerenityHttpError = Error & { response?: { status: number; data: any } };

interface SerenityAxiosShim {
    isAxiosError(error: unknown): error is SerenityHttpError;
    get<T = any>(url: string, opts?: any): Promise<{ status: number; data: T }>;
    post<T = any>(url: string, body?: any, opts?: any): Promise<{ status: number; data: T }>;
    delete<T = any>(url: string, opts?: any): Promise<{ status: number; data: T }>;
}

async function serenityAxiosRequest<T = any>(method: 'GET' | 'POST' | 'DELETE', url: string, body?: unknown, opts?: { timeout?: number; signal?: AbortSignal }): Promise<{ status: number; data: T }> {
    const timeout = opts?.timeout || 5000;
    const r = await serenityHttp(method, url, body, timeout, opts?.signal);
    if (r.status >= 400) {
        throw makeHttpError(r.status, r.data);
    }
    return r;
}
// Shim to maintain compatibility with existing code using `axios`
const axios: SerenityAxiosShim = {
    isAxiosError: (error: unknown): error is SerenityHttpError => !!error && typeof error === 'object' && 'response' in error,
    get: <T = any>(url: string, opts?: any) => serenityAxiosRequest<T>('GET', url, undefined, opts),
    post: <T = any>(url: string, body?: any, opts?: any) => serenityAxiosRequest<T>('POST', url, body, opts),
    delete: <T = any>(url: string, opts?: any) => serenityAxiosRequest<T>('DELETE', url, undefined, opts)
};
// Global safety net to prevent extension host crashes from unhandled rejections
const unhandledRejectionMarker = '__serenityDevUnhandledRejectionHandler';
const processWithMarker = process as NodeJS.Process & { [unhandledRejectionMarker]?: boolean };
if (!processWithMarker[unhandledRejectionMarker]) {
    processWithMarker[unhandledRejectionMarker] = true;
    process.on('unhandledRejection', (reason) => {
        console.error('[SerenityDev] Unhandled Rejection:', reason);
    });
}

let serverProcess: cp.ChildProcess | undefined;

/**
 * Synchronously terminates the managed server process (and its process tree on Windows).
 */
function stopServerProcess(): void {
    const proc = serverProcess;
    if (!proc) {
        return;
    }
    serverProcess = undefined;
    if (proc.killed || proc.exitCode !== null) {
        return;
    }
    try {
        if (process.platform === 'win32' && proc.pid) {
            cp.execFileSync('taskkill', ['/pid', String(proc.pid), '/T', '/F'], {
                stdio: 'ignore',
                windowsHide: true,
            });
        } else {
            proc.kill('SIGTERM');
        }
    } catch {
        try {
            proc.kill('SIGKILL');
        } catch {
            // Process already exited.
        }
    }
}

process.once('exit', stopServerProcess);
process.once('SIGINT', stopServerProcess);
process.once('SIGTERM', stopServerProcess);
let serverOutputChannel: vscode.OutputChannel;
let statusBarController: SerenityStatusBarController;

function createSafeMarkdown(content: string): vscode.MarkdownString {
    const md = new vscode.MarkdownString(content);
    md.supportHtml = true;
    md.isTrusted = { enabledCommands: ['serenity.keepEdit', 'serenity.revertEdit', 'serenity.keepChange', 'serenity.rejectChange'] };
    return md;
}

function getErrorMessage(error: unknown): string {
    if (axios.isAxiosError(error)) {
        const detail = error.response?.data?.detail;
        if (typeof detail === 'string' && detail) { return detail; }
        const message = error.response?.data?.message;
        if (typeof message === 'string' && message) { return message; }
        return error.message;
    }
    if (error instanceof Error) { return error.message; }
    if (typeof error === 'string') { return error; }
    if (error && typeof error === 'object') {
        try { return JSON.stringify(error); } catch { return 'Unknown error'; }
    }
    return 'Unknown error';
}

function parseSseLine(line: string, onEvent: (data: any) => void): void {
    const trimmed = line.trim();
    if (!trimmed.startsWith('data:')) { return; }
    const payload = trimmed.substring(5).trim();
    if (!payload || payload === '[DONE]') { return; }
    try {
        onEvent(JSON.parse(payload));
    } catch (error) {
        console.warn('SerenityDev returned invalid SSE data:', payload, error);
    }
}

function findPythonInterpreter(context: vscode.ExtensionContext): { pythonPath: string; venvDir?: string } {
    const isWin = process.platform === 'win32';
    const config = vscode.workspace.getConfiguration('serenitydev');
    let customPy = process.env.SERENITY_PYTHON_PATH?.trim() || config.get<string>('pythonPath');

    // Fall back to standard VS Code python.defaultInterpreterPath if serenitydev.pythonPath not customized
    if (!customPy || customPy === 'python') {
        const pyConfig = vscode.workspace.getConfiguration('python');
        const defaultPy = pyConfig.get<string>('defaultInterpreterPath');
        if (defaultPy && defaultPy !== 'python') {
            customPy = defaultPy;
        }
    }

    if (customPy && customPy !== 'python') {
        // Resolve ${workspaceFolder} variable if present
        if (customPy.includes('${workspaceFolder}') && vscode.workspace.workspaceFolders?.[0]) {
            customPy = customPy.replace(/\$\{workspaceFolder\}/g, vscode.workspace.workspaceFolders[0].uri.fsPath);
        }
        if (fs.existsSync(customPy)) {
            const stat = fs.statSync(customPy);
            if (stat.isFile()) {
                // Determine potential venv root from interpreter path (e.g. .venv/Scripts/python.exe -> .venv)
                const binDir = path.dirname(customPy);
                const parentDir = path.dirname(binDir);
                const isVenv = fs.existsSync(path.join(parentDir, 'pyvenv.cfg')) ||
                    fs.existsSync(path.join(binDir, 'activate')) ||
                    fs.existsSync(path.join(binDir, 'activate.bat')) ||
                    fs.existsSync(path.join(binDir, 'Activate.ps1'));
                return { pythonPath: customPy, venvDir: isVenv ? parentDir : undefined };
            } else if (stat.isDirectory()) {
                const candPy = isWin ? path.join(customPy, 'Scripts', 'python.exe') : path.join(customPy, 'bin', 'python');
                if (fs.existsSync(candPy)) {
                    return { pythonPath: candPy, venvDir: customPy };
                }
            }
        }
    }

    const candidateDirs: string[] = [];

    if (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0) {
        for (const wf of vscode.workspace.workspaceFolders) {
            candidateDirs.push(path.join(wf.uri.fsPath, '.venv'));
            candidateDirs.push(path.join(wf.uri.fsPath, 'venv'));
        }
    }

    const homeDir = process.env.USERPROFILE || process.env.HOME || '';
    if (homeDir) {
        candidateDirs.push(path.join(homeDir, 'SerenityDev', '.venv'));
    }

    candidateDirs.push(
        path.join(context.extensionPath, '.venv'),
        path.join(context.extensionPath, 'venv'),
        path.resolve(context.extensionPath, '..', '..', '..', '..', '.venv'),
        path.resolve(context.extensionPath, '..', '..', '..', '.venv')
    );

    for (const cand of candidateDirs) {
        if (!fs.existsSync(cand)) { continue; }
        const candPy = isWin ? path.join(cand, 'Scripts', 'python.exe') : path.join(cand, 'bin', 'python');
        if (fs.existsSync(candPy)) {
            return { pythonPath: candPy, venvDir: cand };
        }
    }

    return { pythonPath: isWin ? 'python' : 'python3' };
}

function findServerScript(context: vscode.ExtensionContext): string | undefined {
    const envScript = process.env.SERENITY_SERVER_SCRIPT?.trim();
    const configuredScript = vscode.workspace.getConfiguration('serenitydev').get<string>('serverScript');
    const candidates = [envScript, configuredScript];
    for (const workspaceFolder of vscode.workspace.workspaceFolders ?? []) {
        candidates.push(path.join(workspaceFolder.uri.fsPath, 'serenitydevserver.py'));
    }
    const homeDir = process.env.USERPROFILE || process.env.HOME || '';
    if (homeDir) {
        candidates.push(path.join(homeDir, 'SerenityDev', 'serenitydevserver.py'));
    }
    candidates.push(
        path.resolve(context.extensionPath, '..', '..', '..', '..', 'serenitydevserver.py'),
        path.join(context.extensionPath, 'serenitydevserver.py')
    );

    for (const c of candidates) {
        if (c && fs.existsSync(c)) {
            return c;
        }
    }
    return undefined;
}

async function isServerOnline(): Promise<boolean> {
    try {
        const res = await axios.get(`${SERVER_BASE}/health`, { timeout: 3000 });
        return res.status === 200;
    } catch {
        return false;
    }
}

let serverStartPromise: Promise<boolean> | null = null;

async function ensureServerStarted(context: vscode.ExtensionContext, showOutputOnFailure: boolean = false): Promise<boolean> {
    if (serverStartPromise) {
        return serverStartPromise;
    }

    serverStartPromise = (async () => {
        if (await isServerOnline()) {
            serverOutputChannel.appendLine("[SerenityDev] Server is already running on port 8002.");
            await updateStatusBar();
            return true;
        }

        if (serverProcess && !serverProcess.killed && serverProcess.exitCode === null) {
            serverOutputChannel.appendLine("[SerenityDev] Server process is already running/starting. Waiting for health...");
            for (let attempt = 1; attempt <= 15; attempt++) {
                await new Promise((r) => setTimeout(r, 1000));
                if (await isServerOnline()) {
                    await updateStatusBar();
                    return true;
                }
            }
        }

        const { pythonPath, venvDir } = findPythonInterpreter(context);
        const serverScript = findServerScript(context);

        if (!serverScript) {
            vscode.window.showErrorMessage("SerenityDev Error: 'serenitydevserver.py' not found in extension or workspace.");
            return false;
        }

        const isWin = process.platform === 'win32';
        const spawnEnv: NodeJS.ProcessEnv = { ...process.env, PYTHONUNBUFFERED: '1' };
        if (venvDir) {
            spawnEnv.VIRTUAL_ENV = venvDir;
            const binDir = isWin ? path.join(venvDir, 'Scripts') : path.join(venvDir, 'bin');
            spawnEnv.PATH = binDir + (isWin ? ';' : ':') + (spawnEnv.PATH || '');
        }

        const config = vscode.workspace.getConfiguration('serenitydev');
        const customModelsPath = config.get<string>('modelsPath');
        if (customModelsPath) {
            spawnEnv.SERENITY_MODELS_PATH = customModelsPath;
        }
        const workspaceDirs = vscode.workspace.workspaceFolders?.map(f => f.uri.fsPath) ?? [];
        if (workspaceDirs.length > 0) {
            spawnEnv.SERENITY_WORKSPACE_DIR = workspaceDirs.join(path.delimiter);
        }
        const serverCwd = path.dirname(serverScript);
        serverOutputChannel.appendLine(`[SerenityDev] Booting server via ${pythonPath} at ${serverScript}...`);

        try {
            serverProcess = cp.spawn(pythonPath, [serverScript], { cwd: serverCwd, env: spawnEnv, windowsHide: true });

            if (serverProcess.stdout) {
                serverProcess.stdout.on('data', (d: Buffer | string) => {
                    serverOutputChannel.append(d.toString());
                });
            }
            if (serverProcess.stderr) {
                serverProcess.stderr.on('data', (d: Buffer | string) => {
                    serverOutputChannel.append(d.toString());
                });
            }
            serverProcess.on('error', (err: Error) => {
                serverOutputChannel.appendLine(`[SerenityDev Error] Server process error: ${err.message}`);
                if (showOutputOnFailure) {
                    serverOutputChannel.show(true);
                }
            });
            serverProcess.on('close', (code: number | null) => {
                serverOutputChannel.appendLine(`[SerenityDev] Server process terminated with exit code ${code}`);
                serverProcess = undefined;
                updateStatusBar();
            });
        } catch (err: any) {
            serverOutputChannel.appendLine(`[SerenityDev Error] Failed to spawn process: ${err.message}`);
            if (showOutputOnFailure) {
                serverOutputChannel.show();
            }
            return false;
        }

        for (let attempt = 1; attempt <= 20; attempt++) {
            await new Promise((r) => setTimeout(r, 1000));
            if (await isServerOnline()) {
                serverOutputChannel.appendLine("[SerenityDev] Server successfully connected on port 8002.");
                await updateStatusBar();
                return true;
            }
        }

        serverOutputChannel.appendLine("[SerenityDev Warning] Server did not respond within 20 seconds. Check logs.");
        if (showOutputOnFailure) {
            serverOutputChannel.show();
        }
        return false;
    })();

    try {
        return await serverStartPromise;
    } finally {
        serverStartPromise = null;
    }
}

async function updateStatusBar() {
    if (statusBarController) {
        await statusBarController.refresh();
    }
}

export function activate(context: vscode.ExtensionContext) {
    serverOutputChannel = vscode.window.createOutputChannel("Serenity Server");
    statusBarController = new SerenityStatusBarController();

    context.subscriptions.push(serverOutputChannel, statusBarController, { dispose: stopServerProcess });

    context.subscriptions.push(
        vscode.commands.registerCommand('serenity.keepEdit', async (backupId: string) => {
            try {
                await axios.post(`${API_BASE}/edit/keep`, { backup_id: backupId });
                clearPendingEditByBackup(backupId);
                vscode.window.showInformationMessage(`✅ Edit kept (Backup: ${backupId})`);
            } catch (err: any) {
                vscode.window.showErrorMessage(`Failed to keep edit: ${err.message}`);
            }
        }),
        vscode.commands.registerCommand('serenity.revertEdit', async (backupId: string) => {
            try {
                await axios.post(`${API_BASE}/edit/revert`, { backup_id: backupId });
                clearPendingEditByBackup(backupId);
                vscode.window.showWarningMessage(`❌ File edit reverted to original state.`);
            } catch (err: any) {
                vscode.window.showErrorMessage(`Failed to revert edit: ${err.message}`);
            }
        })
    );

    async function collectEditorContext(references?: readonly vscode.ChatPromptReference[]): Promise<string> {
        const sections: string[] = [];
        const editor = vscode.window.activeTextEditor;
        if (editor) {
            const doc = editor.document;
            const relPath = vscode.workspace.asRelativePath(doc.uri, false);
            const langId = doc.languageId;
            if (!editor.selection.isEmpty) {
                const selText = doc.getText(editor.selection).slice(0, 4000);
                sections.push(`Active File: ${relPath} (${langId}, selected L${editor.selection.start.line + 1}-L${editor.selection.end.line + 1}):\n\`\`\`${langId}\n${selText}\n\`\`\``);
            } else {
                const curLine = editor.selection.active.line;
                const startLine = Math.max(0, curLine - 40);
                const endLine = Math.min(doc.lineCount - 1, curLine + 40);
                const range = new vscode.Range(startLine, 0, endLine, doc.lineAt(endLine).text.length);
                const snippet = doc.getText(range).slice(0, 4000);
                sections.push(`Active File: ${relPath} (${langId}, cursor L${curLine + 1}, showing L${startLine + 1}-L${endLine + 1}):\n\`\`\`${langId}\n${snippet}\n\`\`\``);
            }

            const diags = vscode.languages.getDiagnostics(doc.uri)
                .filter(d => d.severity === vscode.DiagnosticSeverity.Error || d.severity === vscode.DiagnosticSeverity.Warning)
                .slice(0, 15);
            if (diags.length > 0) {
                const diagLines = diags.map(d => {
                    const sev = d.severity === vscode.DiagnosticSeverity.Error ? 'ERROR' : 'WARN';
                    return `- [${sev}] L${d.range.start.line + 1}: ${d.message}`;
                });
                sections.push(`Active Diagnostics (${relPath}):\n${diagLines.join('\n')}`);
            }
        }

        if (references && references.length > 0) {
            for (const ref of references.slice(0, 5)) {
                try {
                    const val: any = ref.value;
                    if (val instanceof vscode.Uri) {
                        const doc = await vscode.workspace.openTextDocument(val);
                        const rel = vscode.workspace.asRelativePath(val, false);
                        sections.push(`Referenced File (${rel}):\n\`\`\`${doc.languageId}\n${doc.getText().slice(0, 4000)}\n\`\`\``);
                    } else if (val && val.uri instanceof vscode.Uri && val.range instanceof vscode.Range) {
                        const doc = await vscode.workspace.openTextDocument(val.uri);
                        const rel = vscode.workspace.asRelativePath(val.uri, false);
                        sections.push(`Referenced Range (${rel}:L${val.range.start.line + 1}-L${val.range.end.line + 1}):\n\`\`\`${doc.languageId}\n${doc.getText(val.range).slice(0, 4000)}\n\`\`\``);
                    } else if (typeof val === 'string' && val.trim()) {
                        sections.push(`Reference (${ref.id || 'context'}): ${val.slice(0, 2000)}`);
                    }
                } catch { }
            }
        }
        return sections.join('\n\n');
    }

    const chatParticipant = vscode.chat.createChatParticipant('serenitydev.assistant', async (request: vscode.ChatRequest, chatContext: vscode.ChatContext, response: vscode.ChatResponseStream, token: vscode.CancellationToken) => {
        if (request.command === 'clear' || request.prompt.trim().toLowerCase() === '/clear') {
            if (await ensureServerStarted(context, false)) {
                try {
                    await axios.delete(`${API_BASE}/session/native_chat`, { timeout: 3000 });
                } catch { }
            }
            response.markdown(createSafeMarkdown('🧹 **Session cleared.** Fresh context initialized.'));
            return;
        }

        response.progress('Initiating SerenityDev Orchestration Pipeline...');

        if (!(await ensureServerStarted(context, true))) {
            response.markdown(createSafeMarkdown('❌ **SerenityDev server is unavailable.** Check the Serenity Server output for details.'));
            return;
        }

        const editorContext = await collectEditorContext(request.references);

        return new Promise<void>((resolve) => {
            const postData = JSON.stringify({
                prompt: request.prompt,
                mode: request.command || 'agent',
                context: editorContext,
                session_id: 'native_chat',
                workspace_dir: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || ''
            });

            const authToken = process.env.SERENITY_MCP_TOKEN || vscode.workspace.getConfiguration('serenitydev').get<string>('mcpToken')?.trim();
            const req = http.request({
                hostname: SERVER_HOST,
                port: SERVER_PORT,
                path: '/ask_stream',
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Content-Length': Buffer.byteLength(postData),
                    ...(authToken ? { 'Authorization': `Bearer ${authToken}` } : {})
                }
            }, (res: http.IncomingMessage) => {
                let buffer = '';
                let reportedThoughtProgress = false;
                res.on('data', (chunk: any) => {
                    buffer += chunk.toString();
                    const lines = buffer.split('\n');
                    buffer = lines.pop() || '';

                    for (const line of lines) {
                        parseSseLine(line, (data) => {
                            if (data.type === 'progress' && typeof data.text === 'string') {
                                response.progress(data.text);
                            } else if (data.type === 'thought') {
                                if (!reportedThoughtProgress) {
                                    response.progress('💭 Reasoning...');
                                    reportedThoughtProgress = true;
                                }
                            } else if (data.type === 'content' && typeof data.content === 'string') {
                                response.markdown(createSafeMarkdown(data.content));
                            } else if (data.type === 'error' && typeof data.detail === 'string') {
                                response.markdown(createSafeMarkdown(`❌ **Error:** ${data.detail}`));
                            }
                        });
                    }
                });

                res.on('end', () => {
                    if (buffer.trim()) {
                        parseSseLine(buffer, (data) => {
                            if (data.type === 'content' && typeof data.content === 'string') {
                                response.markdown(createSafeMarkdown(data.content));
                            }
                        });
                    }
                    if (res.statusCode && res.statusCode >= 400) {
                        response.markdown(createSafeMarkdown(`❌ **Server returned HTTP ${res.statusCode}.**`));
                    }
                    resolve();
                });
            });

            req.on('error', (err: any) => {
                response.markdown(createSafeMarkdown(`❌ **Server Communication Error:** ${err.message}`));
                resolve();
            });

            token.onCancellationRequested(() => {
                req.destroy();
                resolve();
            });

            req.write(postData);
            req.end();
        });
    });

    chatParticipant.iconPath = vscode.Uri.joinPath(context.extensionUri, 'serenity_icon.png');
    context.subscriptions.push(chatParticipant);

    const lmProvider: vscode.LanguageModelChatProvider = {
        async provideLanguageModelChatInformation(options: any, token: vscode.CancellationToken): Promise<vscode.LanguageModelChatInformation[]> {
            try {
                if (!(await ensureServerStarted(context))) { return []; }
                const response = await axios.get(`${API_BASE}/models`, { timeout: 8000 });
                if (response.data && Array.isArray(response.data.models)) {
                    return response.data.models
                        .filter((m: any) => m && typeof m.id === 'string' && m.id.length > 0)
                        .map((m: any) => ({
                            id: m.id,
                            name: typeof m.name === 'string' && m.name.length > 0 ? m.name : m.id,
                            family: typeof m.family === 'string' && m.family.length > 0 ? m.family : 'serenity-supervisor',
                            version: typeof m.version === 'string' && m.version.length > 0 ? m.version : '1.0.0',
                            maxInputTokens: typeof m.maxInputTokens === 'number' && m.maxInputTokens > 0 ? m.maxInputTokens : 16384,
                            maxOutputTokens: typeof m.maxOutputTokens === 'number' && m.maxOutputTokens > 0 ? m.maxOutputTokens : 16384,
                            capabilities: {
                                toolCalling: m.capabilities?.toolCalling === true,
                                imageInput: m.capabilities?.imageInput === true
                            }
                        })) as vscode.LanguageModelChatInformation[];
                }
            } catch (err) {
                console.error("Failed to fetch models from devserver:", err);
            }
            return [];
        },

        async provideLanguageModelChatResponse(
            model: vscode.LanguageModelChatInformation,
            messages: readonly vscode.LanguageModelChatRequestMessage[],
            options: vscode.ProvideLanguageModelChatResponseOptions,
            progress: vscode.Progress<vscode.LanguageModelResponsePart>,
            token: vscode.CancellationToken
        ): Promise<void> {
            if (!(await ensureServerStarted(context, true))) {
                progress.report(new vscode.LanguageModelTextPart('❌ SerenityDev server is unavailable.'));
                return;
            }

            let prompt = '';
            const structuredMessages: any[] = [];
            for (const msg of messages) {
                let textContent = '';
                const role = msg.role === vscode.LanguageModelChatMessageRole.Assistant
                    ? 'assistant'
                    : (msg.role === vscode.LanguageModelChatMessageRole.User ? 'user' : 'system');

                const textParts: string[] = [];
                const toolCalls: any[] = [];
                const toolResults: any[] = [];

                for (const part of msg.content || []) {
                    if (part instanceof vscode.LanguageModelTextPart) {
                        textContent += part.value;
                        textParts.push(part.value);
                    } else if (part instanceof vscode.LanguageModelToolCallPart) {
                        toolCalls.push({
                            id: part.callId,
                            type: 'function',
                            function: {
                                name: part.name,
                                arguments: JSON.stringify(part.input ?? {})
                            }
                        });
                    } else if (part instanceof vscode.LanguageModelToolResultPart) {
                        const resultText = (part.content || []).map((c: any) => {
                            if (c instanceof vscode.LanguageModelTextPart) { return c.value; }
                            if (c && typeof c.value === 'string') { return c.value; }
                            if (typeof c === 'string') { return c; }
                            return JSON.stringify(c);
                        }).join('\n');
                        toolResults.push({
                            role: 'tool',
                            tool_call_id: part.callId,
                            content: resultText
                        });
                    } else if (part && typeof (part as any).value === 'string') {
                        textContent += (part as any).value;
                        textParts.push((part as any).value);
                    } else if (part && typeof (part as any).text === 'string') {
                        textContent += (part as any).text;
                        textParts.push((part as any).text);
                    } else if (typeof part === 'string') {
                        textContent += part;
                        textParts.push(part);
                    }
                }

                if (msg.role === vscode.LanguageModelChatMessageRole.User) {
                    prompt += `User: ${textContent}\n`;
                    structuredMessages.push({ role, content: textParts.join('') });
                    for (const tr of toolResults) {
                        structuredMessages.push(tr);
                    }
                } else if (msg.role === vscode.LanguageModelChatMessageRole.Assistant) {
                    prompt += `Assistant: ${textContent}\n`;
                    if (toolCalls.length > 0) {
                        structuredMessages.push({
                            role: 'assistant',
                            content: textParts.join(''),
                            tool_calls: toolCalls
                        });
                    } else {
                        structuredMessages.push({ role, content: textParts.join('') });
                    }
                } else {
                    prompt += `System: ${textContent}\n`;
                    structuredMessages.push({ role, content: textParts.join('') });
                }
            }

            const mappedTools = Array.isArray(options?.tools)
                ? options.tools.map((t: any) => ({
                    type: 'function',
                    function: {
                        name: t.name,
                        description: t.description || '',
                        parameters: t.inputSchema || { type: 'object', properties: {} }
                    }
                }))
                : [];
            const externalToolLoop = mappedTools.length > 0;

            return new Promise<void>((resolve) => {
                const postData = JSON.stringify({
                    prompt: externalToolLoop ? '' : prompt,
                    model: model.id,
                    session_id: 'native_lm_picker',
                    stateless: true,
                    ...(externalToolLoop ? { messages: structuredMessages, tools: mappedTools } : {}),
                    workspace_dir: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || ''
                });

                const authToken = process.env.SERENITY_MCP_TOKEN || vscode.workspace.getConfiguration('serenitydev').get<string>('mcpToken')?.trim();
                const req = http.request({
                    hostname: SERVER_HOST,
                    port: SERVER_PORT,
                    path: '/ask_stream',
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'Content-Length': Buffer.byteLength(postData),
                        ...(authToken ? { 'Authorization': `Bearer ${authToken}` } : {})
                    }
                }, (res: http.IncomingMessage) => {
                    let buffer = '';
                    let hasReportedOutput = false;
                    const stepSummaries: string[] = [];

                    const handleDataEvent = (data: any) => {
                        if (data.type === 'thought') {
                            return;
                        } else if (data.type === 'tool_call' && typeof data.name === 'string') {
                            const callId = typeof data.call_id === 'string' ? data.call_id : `call_${Date.now()}`;
                            const inputObj = (data.input && typeof data.input === 'object') ? data.input : {};
                            progress.report(new vscode.LanguageModelToolCallPart(callId, data.name, inputObj));
                            hasReportedOutput = true;
                        } else if (data.type === 'content' && typeof data.content === 'string') {
                            progress.report(new vscode.LanguageModelTextPart(data.content));
                            hasReportedOutput = true;
                        } else if (data.type === 'progress' && typeof data.text === 'string') {
                            if (!externalToolLoop) {
                                progress.report(new vscode.LanguageModelTextPart(`\n_${data.text}_\n\n`));
                                hasReportedOutput = true;
                            }
                            stepSummaries.push(data.text);
                        } else if (data.type === 'edit_proof') {
                            const proofTag = data.proof ? `\`${data.proof}\`` : (data.details || 'Edit applied');
                            progress.report(new vscode.LanguageModelTextPart(`\n> 📝 **Edit Proof:** ${proofTag}\n\n`));
                            hasReportedOutput = true;
                            stepSummaries.push(`Applied edit: ${data.proof || data.details || 'Edit applied'}`);
                        } else if (data.type === 'error' && typeof data.detail === 'string') {
                            progress.report(new vscode.LanguageModelTextPart(`\n\n❌ **Error:** ${data.detail}\n\n`));
                            hasReportedOutput = true;
                        }
                    };

                    res.on('data', (chunk: any) => {
                        buffer += chunk.toString();
                        const lines = buffer.split('\n');
                        buffer = lines.pop() || '';

                        for (const line of lines) {
                            parseSseLine(line, handleDataEvent);
                        }
                    });

                    res.on('end', () => {
                        if (buffer.trim()) {
                            parseSseLine(buffer, handleDataEvent);
                        }
                        if (res.statusCode && res.statusCode >= 400) {
                            progress.report(new vscode.LanguageModelTextPart(`❌ SerenityDev server returned HTTP ${res.statusCode}.`));
                            hasReportedOutput = true;
                        }
                        if (!hasReportedOutput) {
                            const fallback = stepSummaries.length > 0
                                ? `Task completed:\n\n${stepSummaries.map(s => `- ${s}`).join('\n')}`
                                : 'Task completed successfully.';
                            progress.report(new vscode.LanguageModelTextPart(fallback));
                        }
                        resolve();
                    });
                });

                req.on('error', (err: any) => {
                    const msg = err.code === 'ECONNRESET'
                        ? '⚠️ Backend process terminated unexpectedly. Check terminal logs for CUDA/VRAM crash.'
                        : `❌ Server Communication Error: ${err.message}`;
                    progress.report(new vscode.LanguageModelTextPart(`\n\n${msg}\n`));
                    resolve();
                });

                token.onCancellationRequested(() => {
                    req.destroy();
                    resolve();
                });

                req.write(postData);
                req.end();
            });
        },

        async provideTokenCount(
            model: vscode.LanguageModelChatInformation,
            text: string | vscode.LanguageModelChatRequestMessage,
            token: vscode.CancellationToken
        ): Promise<number> {
            const content = typeof text === 'string' ? text : (text.content || []).map(p => {
                if (p instanceof vscode.LanguageModelTextPart) {
                    return p.value;
                }
                return '';
            }).join('');
            return Math.ceil(content.length / 4);
        }
    };

const inlineCompletionProvider: vscode.InlineCompletionItemProvider = {
    async provideInlineCompletionItems(document, position, _context, token) {
        if (token.isCancellationRequested) { return []; }

        // 300 ms debounce before hitting backend or VRAM
        const debouncedOk = await new Promise<boolean>((resolve) => {
            let done = false;
            const timer = setTimeout(() => {
                if (!done) { done = true; cancelSub.dispose(); resolve(true); }
            }, 300);
            const cancelSub = token.onCancellationRequested(() => {
                if (!done) { done = true; clearTimeout(timer); cancelSub.dispose(); resolve(false); }
            });
        });
        if (!debouncedOk || token.isCancellationRequested) { return []; }
        if (!(await ensureServerStarted(context))) { return []; }
        if (token.isCancellationRequested) { return []; }

        // Bounded cursor window: 150 lines above, 50 lines below
        const startLine = Math.max(0, position.line - 150);
        const endLine = Math.min(document.lineCount - 1, position.line + 50);
        const prefix = document.getText(new vscode.Range(new vscode.Position(startLine, 0), position));
        const suffix = document.getText(new vscode.Range(position, document.lineAt(endLine).range.end));
        const workspaceDir = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;

        const controller = new AbortController();
        const cancellationSubscription = token.onCancellationRequested(() => controller.abort());
        try {
            const response = await axios.post<{ completion?: string }>(
                `${SERVER_BASE}/fim`,
                { prefix, suffix, workspace_dir: workspaceDir },
                { timeout: 60000, signal: controller.signal }
            );
            const completion = response.data?.completion;
            if (typeof completion !== 'string' || completion.length === 0) { return []; }
            return [new vscode.InlineCompletionItem(completion, new vscode.Range(position, position))];
        } catch (error) {
            console.error(`SerenityDev inline completion failed: ${getErrorMessage(error)}`);
            return [];
        } finally {
            cancellationSubscription.dispose();
        }
    }
};

context.subscriptions.push(
    vscode.lm.registerLanguageModelChatProvider('serenitydev', lmProvider),
    vscode.languages.registerInlineCompletionItemProvider({ pattern: '**' }, inlineCompletionProvider)
);

const provider = new SerenityChatProvider(context.extensionUri, context);
context.subscriptions.push(
    vscode.window.registerWebviewViewProvider(SerenityChatProvider.viewType, provider)
);

registerDiagnosticsSync(context);
registerTerminalWatcher(context, (prompt) => provider.submitPromptFromCommand(prompt));
registerApprovalPoller(context);
registerInlineEditAndDiff(context);
registerSettingsPanel(context, updateStatusBar);
registerGitAiCommands(context);

context.subscriptions.push(
    vscode.commands.registerCommand('serenity.startServer', async () => {
        vscode.window.showInformationMessage('🚀 Starting SerenityDev Server...');
        const online = await ensureServerStarted(context, true);
        if (online) {
            vscode.window.showInformationMessage('🟢 SerenityDev Server is running and healthy.');
        } else {
            vscode.window.showErrorMessage('❌ Failed to start SerenityDev Server. Check output logs.');
        }
        await updateStatusBar();
    }),
    vscode.commands.registerCommand('serenity.stopServer', async () => {
        stopServerProcess();
        try {
            await axios.post(`${API_BASE}/shutdown`, {}, { timeout: 2000 }).catch(() => { });
        } catch { }
        vscode.window.showInformationMessage('🛑 SerenityDev Server stopped.');
        await updateStatusBar();
    }),
    vscode.commands.registerCommand('serenity.toggleServer', async () => {
        if (await isServerOnline()) {
            await vscode.commands.executeCommand('serenity.stopServer');
        } else {
            await vscode.commands.executeCommand('serenity.startServer');
        }
    }),
    vscode.commands.registerCommand('serenity.selectModel', async () => {
        try {
            const modelsRes = await axios.get(`${API_BASE}/models`);
            interface ModelQuickPickItem extends vscode.QuickPickItem {
                modelId: string;
            }
            const modelsList = modelsRes.data?.models || [];
            const picks: ModelQuickPickItem[] = modelsList.map((m: any) => ({
                label: m.name || m.id,
                description: `ID: ${m.id}`,
                modelId: m.id
            }));

            if (picks.length === 0) {
                vscode.window.showWarningMessage('No models currently detected. Try adding a custom model folder.');
                return;
            }

            const chosen = await vscode.window.showQuickPick<ModelQuickPickItem>(picks, {
                placeHolder: 'Select Active Model for SerenityDev Orchestrator'
            });
            if (!chosen) { return; }

            await axios.post(`${API_BASE}/config`, { current_model: chosen.modelId });
            vscode.window.showInformationMessage(`✅ Active Model switched to: ${chosen.label}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to switch active model: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.scanModels', async () => {
        try {
            await axios.post(`${API_BASE}/register`);
            await new Promise(r => setTimeout(r, 600));
            const modelsRes = await axios.get(`${API_BASE}/models`);
            const modelsList = modelsRes.data?.models || [];
            vscode.window.showInformationMessage(`🔍 Scan Complete: Detected ${modelsList.length} local models.`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Model scan failed: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.explainPlanning', () => {
        const panel = vscode.window.createWebviewPanel(
            'serenityPlanningExplainer',
            'SerenityDev: Planning & Orchestration Architecture',
            vscode.ViewColumn.Beside,
            { enableScripts: true, retainContextWhenHidden: true }
        );
        panel.webview.html = getPlanningExplainerHtml();
    }),
    vscode.commands.registerCommand('serenity.restartServer', async () => {
        try {
            await axios.post(`${API_BASE}/restart`);
            vscode.window.showInformationMessage('🔄 SerenityDev Server restarted. Internal state reset.');
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to restart SerenityDev server: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.unloadModel', async () => {
        try {
            await axios.post(`${API_BASE}/control/unload`);
            vscode.window.showInformationMessage('🧹 SerenityDev: Active models unloaded. VRAM freed.');
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to unload models: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setKVCache', async () => {
        const kChoice = await vscode.window.showQuickPick([
            'f16 (Standard Unquantized)',
            'q8_0 (8-bit Quantized - Medium Saving)',
            'q4_0 (4-bit Quantized - Maximum Saving)',
            'q5_1 (5-bit Quantized - Balanced)'
        ], { placeHolder: 'Select Key Cache Quantization (K)' });
        if (!kChoice) { return; }

        const vChoice = await vscode.window.showQuickPick([
            'f16 (Standard Unquantized)',
            'q8_0 (8-bit Quantized - Medium Saving)',
            'q4_0 (4-bit Quantized - Maximum Saving)',
            'q5_1 (5-bit Quantized - Balanced)'
        ], { placeHolder: 'Select Value Cache Quantization (V)' });
        if (!vChoice) { return; }

        const kVal = kChoice.split(' ')[0];
        const vVal = vChoice.split(' ')[0];
        try {
            await axios.post(`${API_BASE}/config`, { cache_type_k: kVal, cache_type_v: vVal });
            vscode.window.showInformationMessage(`⚙️ KV Cache updated: K=${kVal}, V=${vVal}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to update KV Cache: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setContextSize', async () => {
        const ctxChoice = await vscode.window.showQuickPick([
            '2048 (Low Memory)',
            '4096 (Standard)',
            '8192 (Medium)',
            '16384 (Default 16k)',
            '32768 (Large 32k)',
            '65536 (Huge 64k)',
            '98304 (96k Extended)',
            '128000 (Maximum 128k)',
            '262144 (Ultra 256k)',
            'Custom Value...'
        ], { placeHolder: 'Select Context Window Size (tokens)' });
        if (!ctxChoice) { return; }

        let ctxSize = 16384;
        if (ctxChoice.startsWith('Custom')) {
            const input = await vscode.window.showInputBox({
                prompt: 'Enter context window size in tokens (e.g. 8192, 32768)',
                validateInput: (v) => (!isNaN(Number(v)) && Number(v) >= 512 ? null : 'Must be integer >= 512')
            });
            if (!input) { return; }
            ctxSize = parseInt(input, 10);
        } else {
            ctxSize = parseInt(ctxChoice.split(' ')[0], 10);
        }

        try {
            await axios.post(`${API_BASE}/config`, { context_window: ctxSize });
            vscode.window.showInformationMessage(`📐 Context Window set to: ${ctxSize} tokens`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to update context size: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setGpuLayers', async () => {
        const input = await vscode.window.showInputBox({
            prompt: 'Enter GPU Layer Offload Count (-1 for Auto/Dynamic VRAM Guard, 0 for CPU only, or any layer count)',
            placeHolder: '-1 (Auto), 0 (CPU), or any integer (e.g. 33, 60)',
            validateInput: (v) => {
                const clean = v.trim().toLowerCase();
                if (clean === 'auto' || clean === '-1') {
                    return null;
                }
                if (!isNaN(Number(clean)) && Number(clean) >= 0) {
                    return null;
                }
                return 'Must be "Auto", "-1", or an integer >= 0';
            }
        });
        if (input === undefined) { return; }

        const clean = input.trim().toLowerCase();
        const layers = (clean === 'auto' || clean === '-1') ? -1 : parseInt(clean, 10);

        try {
            await axios.post(`${API_BASE}/config`, { gpu_layers: layers });
            const label = layers === -1 ? 'Auto (Dynamic VRAM Guard)' : `${layers} layers`;
            vscode.window.showInformationMessage(`⚡ GPU Layer Offload set to: ${label}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to update GPU layers: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setReasoningStrength', async () => {
        const choice = await vscode.window.showQuickPick([
            { label: 'Low', description: 'Concise thoughts, minimal intermediate token generation', value: 'low' },
            { label: 'Medium', description: 'Balanced step-by-step reasoning and verification', value: 'medium' },
            { label: 'High', description: 'Deep architectural reasoning, edge case analysis', value: 'high' },
            { label: 'XHigh', description: 'Exhaustive multi-perspective breakdown and validation', value: 'xhigh' }
        ], { placeHolder: 'Select Reasoning Strength (Thought Depth)' });
        if (!choice) { return; }

        try {
            await axios.post(`${API_BASE}/config`, { reasoning_strength: choice.value });
            vscode.window.showInformationMessage(`💭 Reasoning Strength set to: ${choice.label}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to update reasoning strength: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setLimitTier', async () => {
        const choice = await vscode.window.showQuickPick([
            { label: 'Default (16 turns)', description: 'Standard balanced execution loop cap', value: 'default' },
            { label: 'Low (8 turns)', description: 'Fast token-efficient single-task turn cap', value: 'low' },
            { label: 'Medium (25 turns)', description: 'Multi-step planning and editing turn cap', value: 'medium' },
            { label: 'High (50 turns)', description: 'Complex deep-dive refactoring turn cap', value: 'high' },
            { label: '⚡ Autonomy (Unlimited)', description: 'Unrestricted 1000+ loops, auto-continue active, max subagents', value: 'autonomy' }
        ], { placeHolder: 'Select Execution Limit Tier' });
        if (!choice) { return; }

        try {
            await axios.post(`${API_BASE}/config`, { limit_tier: choice.value });
            vscode.window.showInformationMessage(`🎯 Limit Tier set to: ${choice.label}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to update limit tier: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.manageMemory', async () => {
        try {
            const memRes = await axios.get(`${API_BASE}/memory`);
            const memories = memRes.data?.memories || [];
            const items: vscode.QuickPickItem[] = [
                { label: '➕ Store New Memory...', description: 'Add a persistent architectural fact or preference' },
                { label: '🧹 Purge All Long-Term Memories', description: `Delete all ${memories.length} entries from database` }
            ];
            memories.forEach((m: any) => {
                items.push({
                    label: `[${(m.category || 'general').toUpperCase()}] ${m.key}`,
                    description: m.content
                });
            });

            const selection = await vscode.window.showQuickPick(items, {
                placeHolder: `Long-Term Memory Database (${memories.length} entries)`
            });
            if (!selection) { return; }

            if (selection.label.startsWith('➕')) {
                const keyInput = await vscode.window.showInputBox({ prompt: 'Memory Key (e.g. preferred_framework, auth_pattern)' });
                if (!keyInput) { return; }
                const catInput = await vscode.window.showQuickPick(['architecture', 'decisions', 'code_patterns', 'preferences', 'general'], { placeHolder: 'Select Category' });
                if (!catInput) { return; }
                const contentInput = await vscode.window.showInputBox({ prompt: 'Memory Content to persist across agent turns' });
                if (!contentInput) { return; }
                await axios.post(`${API_BASE}/memory`, { key: keyInput, category: catInput, content: contentInput });
                vscode.window.showInformationMessage(`🧠 Saved persistent memory: ${keyInput}`);
            } else if (selection.label.startsWith('🧹')) {
                const confirm = await vscode.window.showWarningMessage('Are you sure you want to purge all long-term memories?', { modal: true }, 'Purge All');
                if (confirm === 'Purge All') {
                    await axios.delete(`${API_BASE}/memory`);
                    vscode.window.showInformationMessage('🧠 Purged all long-term memories.');
                }
            } else {
                const rawKey = selection.label.split('] ')[1] || selection.label;
                const action = await vscode.window.showQuickPick(['Delete Memory', 'Keep / Cancel'], { placeHolder: `Action for memory '${rawKey}'` });
                if (action === 'Delete Memory') {
                    await axios.delete(`${API_BASE}/memory/${encodeURIComponent(rawKey)}`);
                    vscode.window.showInformationMessage(`🗑️ Deleted memory: ${rawKey}`);
                }
            }
        } catch (err: any) {
            vscode.window.showErrorMessage(`Memory management error: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.purgeSession', async () => {
        try {
            await axios.delete(`${API_BASE}/session/clear`);
            vscode.window.showInformationMessage('🧹 Ephemeral session memories purged.');
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to purge session: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setRoleModel', async () => {
        const roles = [
            { label: '👑 Supervisor (Low Effort)', key: 'supervisor_low', desc: 'Fast, token-efficient (8 max steps)' },
            { label: '👑 Supervisor (High Effort)', key: 'supervisor_high', desc: 'Deep reasoning (25 max steps)' },
            { label: '⚡ Orchestrator (Turbo Effort)', key: 'orchestrator_turbo', desc: 'Autonomous multi-turn loop (100 max steps)' },
            { label: '🛠️ Worker 1 (Architecture & Reasoning)', key: 'w1_reasoning', desc: 'Complex reasoning & system architecture' },
            { label: '💻 Worker 2 (Heavy Code Synthesis)', key: 'w2_code', desc: 'Precise code writing and file editing' },
            { label: '⚡ Worker 3 (Fast Utilities & Scripts)', key: 'w3_fast', desc: 'Fast file inspection and execution' },
            { label: '🧩 Worker 4 (Specialized Worker)', key: 'w4_specialized', desc: 'Secondary specialized tasks' },
            { label: '✍️ FIM (Inline Autocomplete)', key: 'fim', desc: 'Fast fill-in-the-middle autocomplete' }
        ];

        const rolePick = await vscode.window.showQuickPick(
            roles.map(r => ({ label: r.label, description: r.desc, key: r.key })),
            { placeHolder: 'Select Role / Effort Level to Assign Model' }
        );
        if (!rolePick) { return; }

        try {
            const modelsRes = await axios.get(`${API_BASE}/models`);
            interface ModelQuickPickItem extends vscode.QuickPickItem {
                modelId: string;
            }
            const modelsList = modelsRes.data?.models || [];
            const modelPicks: ModelQuickPickItem[] = modelsList.map((m: any) => ({
                label: m.name || m.id,
                description: `ID: ${m.id}`,
                modelId: m.id
            }));

            if (modelPicks.length === 0) {
                vscode.window.showWarningMessage('No local models found to assign.');
                return;
            }

            const chosenModel = await vscode.window.showQuickPick<ModelQuickPickItem>(modelPicks, {
                placeHolder: `Select Model to assign to ${rolePick.label}`
            });
            if (!chosenModel) { return; }

            await axios.post(`${API_BASE}/config`, {
                roles: { [rolePick.key]: chosenModel.modelId }
            });
            vscode.window.showInformationMessage(`🎭 Assigned '${chosenModel.label}' to ${rolePick.label}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to assign model: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.toggleAutoContinue', async () => {
        try {
            const cfgRes = await axios.get(`${API_BASE}/config`);
            const currentAuto = cfgRes.data?.auto_continue || false;
            const newAuto = !currentAuto;
            await axios.post(`${API_BASE}/config`, { auto_continue: newAuto });
            const statusStr = newAuto ? 'ENABLED (Unlimited Iteration up to 1000 loops)' : 'DISABLED (Standard step caps)';
            vscode.window.showInformationMessage(`♾️ Auto-Continue ${statusStr}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to toggle Auto-Continue: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.addModelFolder', async () => {
        const folderUri = await vscode.window.showOpenDialog({
            canSelectFiles: false,
            canSelectFolders: true,
            canSelectMany: false,
            openLabel: 'Select Model Folder'
        });
        if (folderUri && folderUri.length > 0) {
            const folderPath = folderUri[0].fsPath;
            try {
                await axios.post(`${API_BASE}/config`, { custom_models_dir: folderPath });
                const config = vscode.workspace.getConfiguration('serenitydev');
                await config.update('modelsPath', folderPath, vscode.ConfigurationTarget.Global);
                vscode.window.showInformationMessage(`📁 Added custom model folder: ${folderPath}`);
                await updateStatusBar();
            } catch (err: any) {
                vscode.window.showErrorMessage(`Failed to add model folder: ${err.message}`);
            }
        }
    }),
    vscode.commands.registerCommand('serenity.showMenu', async () => {
        const options = [
            '🚀 Start SerenityDev Server',
            '🎯 Select Active Model...',
            '💭 Set Reasoning Strength (Thoughts)...',
            '🎯 Set Limit Tier (Execution Bounds)...',
            '🧠 Manage Long-Term Memory...',
            '🧹 Purge Current Session Memory',
            '🔍 Scan & Detect Local GGUF Models',
            '🎭 Assign Models to Roles / Effort Levels...',
            '♾️ Toggle Auto-Continue (Unlimited Iteration)',
            'ℹ️ Explain SerenityDev Architecture',
            '🔄 Restart Server',
            '🧹 Unload Model (Free VRAM)',
            '⚙️ Set K/V Cache Quantization...',
            '📐 Set Context Window Size...',
            '⚡ Set GPU Layer Offload (Text Box Input)...',
            '⏸️ Pause Server',
            '▶️ Resume Server',
            '📁 Add Custom GGUF Model Folder...'
        ];
        const selection = await vscode.window.showQuickPick(options, {
            placeHolder: 'SerenityDev Server & Orchestration Control Panel'
        });

        if (!selection) { return; }

        if (selection.includes('Start SerenityDev Server')) {
            vscode.commands.executeCommand('serenity.startServer');
        } else if (selection.includes('Select Active Model')) {
            vscode.commands.executeCommand('serenity.selectModel');
        } else if (selection.includes('Set Reasoning Strength')) {
            vscode.commands.executeCommand('serenity.setReasoningStrength');
        } else if (selection.includes('Set Limit Tier')) {
            vscode.commands.executeCommand('serenity.setLimitTier');
        } else if (selection.includes('Manage Long-Term Memory')) {
            vscode.commands.executeCommand('serenity.manageMemory');
        } else if (selection.includes('Purge Current Session')) {
            vscode.commands.executeCommand('serenity.purgeSession');
        } else if (selection.includes('Scan & Detect')) {
            vscode.commands.executeCommand('serenity.scanModels');
        } else if (selection.includes('Explain SerenityDev')) {
            vscode.commands.executeCommand('serenity.explainPlanning');
        } else if (selection.includes('Assign Models to Roles')) {
            vscode.commands.executeCommand('serenity.setRoleModel');
        } else if (selection.includes('Toggle Auto-Continue')) {
            vscode.commands.executeCommand('serenity.toggleAutoContinue');
        } else if (selection.includes('Restart Server')) {
            vscode.commands.executeCommand('serenity.restartServer');
        } else if (selection.includes('Unload Model')) {
            vscode.commands.executeCommand('serenity.unloadModel');
        } else if (selection.includes('Set K/V Cache')) {
            vscode.commands.executeCommand('serenity.setKVCache');
        } else if (selection.includes('Set Context Window')) {
            vscode.commands.executeCommand('serenity.setContextSize');
        } else if (selection.includes('Set GPU Layer')) {
            vscode.commands.executeCommand('serenity.setGpuLayers');
        } else if (selection.includes('Pause Server')) {
            try {
                await axios.post(`${API_BASE}/control/pause`);
                vscode.window.showWarningMessage('⏸️ Serenity Server Paused');
                await updateStatusBar();
            } catch (err: any) {
                vscode.window.showErrorMessage(`Failed to pause server: ${err.message}`);
            }
        } else if (selection.includes('Resume Server')) {
            try {
                await axios.post(`${API_BASE}/control/resume`);
                vscode.window.showInformationMessage('▶️ Serenity Server Resumed');
                await updateStatusBar();
            } catch (err: any) {
                vscode.window.showErrorMessage(`Failed to resume server: ${err.message}`);
            }
        } else if (selection.includes('Add Custom GGUF')) {
            vscode.commands.executeCommand('serenity.addModelFolder');
        }
    })
);

context.subscriptions.push(
    vscode.commands.registerCommand('serenity.autoDetectHardware', async () => {
        try {
            const res = await axios.post(`${API_BASE}/hardware/auto_detect`, { apply: true }, { timeout: 10000 });
            const r = res.data?.report || {};
            vscode.window.showInformationMessage(
                `⚡ Auto-Detect Applied: ${r.gpu_layers ?? '?'} layers, Ctx ${r.recommended_ctx ?? '?'}, K/V=${r.cache_type_k ?? 'f16'}/${r.cache_type_v ?? 'f16'}, Threads=${r.optimal_threads ?? '?'}`
            );
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Hardware Auto-Detect failed: ${getErrorMessage(err)}`);
        }
    }),
    vscode.commands.registerCommand('serenity.toggleOfflineMode', async () => {
        try {
            const cfgRes = await axios.get(`${API_BASE}/config`, { timeout: 3000 });
            const nextState = !Boolean(cfgRes.data?.offline_mode);
            await axios.post(`${API_BASE}/security/offline`, { enabled: nextState }, { timeout: 3000 });
            vscode.window.showInformationMessage(`🛡️ Air-Gap Offline Mode ${nextState ? 'ENABLED' : 'DISABLED'}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to toggle Offline Mode: ${getErrorMessage(err)}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setAutonomyLevel', async () => {
        const items = [
            '0 - Observe (Read-Only)',
            '1 - Burn (Minimal Writes, No Cmds)',
            '2 - Simmer (Scoped Edits, No Cmds)',
            '3 - Bake (Standard Edits + Cmds)',
            '4 - Slow Cooker (Deep Architecture)',
            '5 - Furnace (Rigorous Verification)',
            '6 - Transcendent (Multi-Worker)',
            '7 - Deep Cook (Full Autonomy)'
        ];
        const pick = await vscode.window.showQuickPick(items, { placeHolder: 'Select Autonomy Level (0-7)' });
        if (!pick) { return; }
        const lvl = parseInt(pick.charAt(0), 10);
        try {
            await axios.post(`${API_BASE}/config`, { autonomy_level: lvl });
            vscode.window.showInformationMessage(`🤖 Autonomy Level set to L${lvl}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to set Autonomy Level: ${getErrorMessage(err)}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setRepeatDetection', async () => {
        const pick = await vscode.window.showQuickPick(['lazy', 'hyper', 'off'], {
            placeHolder: 'Select Tool Repeat Detection Mode'
        });
        if (!pick) { return; }
        try {
            await axios.post(`${API_BASE}/config`, { repeat_detection: pick });
            vscode.window.showInformationMessage(`🔁 Repeat Detection: ${pick.toUpperCase()}`);
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to set Repeat Detection: ${getErrorMessage(err)}`);
        }
    }),
    vscode.commands.registerCommand('serenity.setPermissionLevel', async () => {
        const pick = await vscode.window.showQuickPick([
            { label: 'Read-Only (Observe)', description: 'No file edits or terminal commands', value: 'read_only' },
            { label: 'Edit Files (No Commands)', description: 'Allow file edits, block terminal commands', value: 'edit' },
            { label: 'Ask Before Commands', description: 'Allow file edits, prompt modal for non-allowlisted commands', value: 'ask_command' },
            { label: 'Full Auto', description: 'Autonomous file edits and safe commands', value: 'full_auto' }
        ], { placeHolder: 'Select Serenity Permission Level' });
        if (!pick) { return; }
        try {
            await axios.post(`${API_BASE}/config`, { permission_level: pick.value });
            vscode.window.showInformationMessage(`🛡️ Permission Level: ${pick.label}`);
            await updateStatusBar();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to set Permission Level: ${getErrorMessage(err)}`);
        }
    }),
    vscode.commands.registerCommand('serenity.toggleWorkflow', async () => {
        try {
            const cfgRes = await axios.get(`${API_BASE}/config`, { timeout: 3000 });
            const nextVal = !Boolean(cfgRes.data?.workflow_enabled);
            await axios.post(`${API_BASE}/config`, { workflow_enabled: nextVal });
            vscode.window.showInformationMessage(`📋 5-Stage Workflow ${nextVal ? 'ENABLED' : 'DISABLED'}`);
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to toggle Workflow: ${getErrorMessage(err)}`);
        }
    })
);

const interval = setInterval(updateStatusBar, 5000);
context.subscriptions.push({ dispose: () => clearInterval(interval) });
updateStatusBar();
ensureServerStarted(context);
}

class SerenityChatProvider implements vscode.WebviewViewProvider {
    public static readonly viewType = 'serenity.chatView';
    private _view?: vscode.WebviewView;
    private _sessionId: string;

    private _generateSessionId(): string {
        return `session_${randomBytes(16).toString('hex')}`;
    }

    constructor(
        private readonly _extensionUri: vscode.Uri,
        private readonly _context: vscode.ExtensionContext
    ) {
        this._sessionId = this._generateSessionId();
    }

    public submitPromptFromCommand(prompt: string): void {
        if (this._view) {
            this._view.show?.(true);
            this._view.webview.postMessage({ type: 'injectAndSend', value: prompt });
        } else {
            void vscode.commands.executeCommand('serenity.chatView.focus').then(() => {
                setTimeout(() => {
                    this._view?.webview.postMessage({ type: 'injectAndSend', value: prompt });
                }, 400);
            });
        }
    }

    public resolveWebviewView(
        webviewView: vscode.WebviewView,
        context: vscode.WebviewViewResolveContext,
        _token: vscode.CancellationToken,
    ) {
        this._view = webviewView;

        webviewView.webview.options = {
            enableScripts: true,
            localResourceRoots: [this._extensionUri]
        };

        webviewView.webview.html = this._getHtmlForWebview(webviewView.webview);

        webviewView.webview.onDidReceiveMessage(async (data: any) => {
            if (data.type === 'sendQuery') {
                try {
                    await ensureServerStarted(this._context);
                    const pillCtx = await resolveContextPills(String(data.value || ''));
                    const postPayload: any = {
                        prompt: pillCtx.cleanPrompt,
                        context: pillCtx.contextText,
                        session_id: this._sessionId,
                        workspace_dir: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || ''
                    };
                    if (data.model) {
                        postPayload.model = data.model;
                    }
                    const streamId = `turn_${Date.now()}_${randomBytes(3).toString('hex')}`;
                    this._view?.webview.postMessage({ type: 'streamStart', streamId });

                    await new Promise<void>((resolve, reject) => {
                        const u = new URL(`${SERVER_BASE}/ask_stream`);
                        const bodyStr = JSON.stringify(postPayload);
                        const authToken = process.env.SERENITY_MCP_TOKEN || vscode.workspace.getConfiguration('serenitydev').get<string>('mcpToken')?.trim();
                        let sseBuf = '';
                        const req = http.request({
                            hostname: u.hostname,
                            port: Number(u.port || 80),
                            path: `${u.pathname}${u.search}`,
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                ...(authToken ? { 'Authorization': `Bearer ${authToken}` } : {}),
                                'Content-Length': Buffer.byteLength(bodyStr)
                            }
                        }, (res) => {
                            if ((res.statusCode || 0) >= 400) {
                                reject(new Error(`Server returned HTTP ${res.statusCode}`));
                                res.resume();
                                return;
                            }
                            res.on('data', (chunk: Buffer) => {
                                sseBuf += chunk.toString('utf8');
                                const lines = sseBuf.split(/\r?\n/);
                                sseBuf = lines.pop() ?? '';
                                for (const line of lines) {
                                    parseSseLine(line, (ev: any) => {
                                        if (!ev || typeof ev !== 'object') { return; }
                                        if (ev.type === 'thought' && ev.content) {
                                            this._view?.webview.postMessage({ type: 'streamThought', streamId, content: ev.content });
                                        } else if (ev.type === 'content' && ev.content) {
                                            this._view?.webview.postMessage({ type: 'streamContent', streamId, content: ev.content });
                                        } else if (ev.type === 'progress' && ev.text) {
                                            this._view?.webview.postMessage({ type: 'streamProgress', streamId, text: ev.text });
                                        } else if (ev.type === 'edit_proof') {
                                            if (ev.backup_id && ev.file_path) {
                                                trackPendingEdit(ev.backup_id, ev.file_path);
                                            }
                                            this._view?.webview.postMessage({
                                                type: 'streamProof',
                                                streamId,
                                                proof: ev.proof,
                                                backupId: ev.backup_id,
                                                filePath: ev.file_path
                                            });
                                        } else if (ev.type === 'token_budget') {
                                            this._view?.webview.postMessage({
                                                type: 'tokenBudget',
                                                promptTokens: ev.prompt_tokens,
                                                contextWindow: ev.context_window
                                            });
                                        } else if (ev.type === 'checkpoint_created' && ev.checkpoint) {
                                            this._view?.webview.postMessage({
                                                type: 'checkpointCreated',
                                                streamId,
                                                checkpoint: ev.checkpoint
                                            });
                                        } else if (ev.type === 'verification_failed') {
                                            this._view?.webview.postMessage({
                                                type: 'streamProgress',
                                                streamId,
                                                text: `⚠️ Post-Edit Check (${ev.file_path || ''}): ${(ev.errors || []).length} error(s) injected for self-fix`
                                            });
                                        } else if (ev.type === 'command_approval_request') {
                                            void handleCommandApprovalRequest(ev);
                                        } else if (ev.type === 'done') {
                                            this._view?.webview.postMessage({ type: 'streamDone', streamId, routing: ev.routing });
                                        }
                                    });
                                }
                            });
                            res.on('end', () => {
                                if (sseBuf.trim()) {
                                    parseSseLine(sseBuf, (ev: any) => {
                                        if (ev?.type === 'done') {
                                            this._view?.webview.postMessage({ type: 'streamDone', streamId, routing: ev.routing });
                                        }
                                    });
                                }
                                resolve();
                            });
                            res.on('error', reject);
                        });
                        req.on('error', reject);
                        req.setTimeout(300000, () => {
                            req.destroy(new Error('SerenityDev stream timed out after 300s'));
                        });
                        req.write(bodyStr);
                        req.end();
                    });
                } catch (err: any) {
                    this._view?.webview.postMessage({
                        type: 'addError',
                        value: getErrorMessage(err) || 'Inference pipeline failure.'
                    });
                } finally {
                    this._view?.webview.postMessage({ type: 'statusDone' });
                }
            } else if (data.type === 'clearSession') {
                try {
                    await axios.delete(`${API_BASE}/session/${this._sessionId}`);
                } catch (e) { }
                this._sessionId = this._generateSessionId();
                vscode.window.showInformationMessage('🧹 Ephemeral session cleared.');
            } else if (data.type === 'revertEdit') {
                vscode.commands.executeCommand('serenity.revertEdit', data.backupId);
            } else if (data.type === 'keepEdit') {
                vscode.commands.executeCommand('serenity.keepEdit', data.backupId);
            } else if (data.type === 'reviewEditDiff') {
                vscode.commands.executeCommand('serenity.reviewEditDiff', data.backupId, data.filePath);
            } else if (data.type === 'restoreCheckpoint') {
                vscode.commands.executeCommand('serenity.restoreCheckpoint', data.checkpointId);
            } else if (data.type === 'compactSession') {
                try {
                    const compRes = await axios.post(`${API_BASE}/session/${this._sessionId}/compact`, {}, { timeout: 4000 });
                    vscode.window.showInformationMessage(`🗜️ Compacted session (${compRes.data?.before ?? 0} → ${compRes.data?.after ?? 0} turns).`);
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to compact session: ${err.message}`);
                }
            } else if (data.type === 'setPermissionLevel') {
                try {
                    await axios.post(`${API_BASE}/config`, { permission_level: data.value });
                    await updateStatusBar();
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set permission level: ${err.message}`);
                }
            } else if (data.type === 'toggleWorkflow') {
                try {
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    const nextVal = !Boolean(cfgRes.data?.workflow_enabled);
                    await axios.post(`${API_BASE}/config`, { workflow_enabled: nextVal });
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to toggle workflow: ${err.message}`);
                }
            } else if (data.type === 'openSettings') {
                vscode.commands.executeCommand('serenity.openSettings');
            } else if (data.type === 'fetchConfig') {
                try {
                    const cfgRes = await axios.get(`${API_BASE}/config`, { timeout: 2000 });
                    this._view?.webview.postMessage({
                        type: 'configLoaded',
                        config: cfgRes.data
                    });
                } catch (e) {
                    this._view?.webview.postMessage({
                        type: 'serverOffline'
                    });
                }
            } else if (data.type === 'selectActiveModel') {
                try {
                    await axios.post(`${API_BASE}/config`, { current_model: data.model });
                    vscode.window.showInformationMessage(`🎯 Active Model switched to: ${data.model}`);
                    await updateStatusBar();
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to switch active model: ${err.message}`);
                }
            } else if (data.type === 'setReasoningStrength') {
                try {
                    await axios.post(`${API_BASE}/config`, { reasoning_strength: data.value });
                    vscode.window.showInformationMessage(`💭 Reasoning Strength: ${data.value.toUpperCase()}`);
                    await updateStatusBar();
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set reasoning strength: ${err.message}`);
                }
            } else if (data.type === 'setLimitTier') {
                try {
                    await axios.post(`${API_BASE}/config`, { limit_tier: data.value });
                    vscode.window.showInformationMessage(`🎯 Limit Tier: ${data.value.toUpperCase()}`);
                    await updateStatusBar();
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set limit tier: ${err.message}`);
                }
            } else if (data.type === 'setKVCache') {
                try {
                    await axios.post(`${API_BASE}/config`, { cache_type_k: data.k, cache_type_v: data.v });
                    vscode.window.showInformationMessage(`⚙️ KV Cache: K=${data.k}, V=${data.v}`);
                    await updateStatusBar();
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set KV cache: ${err.message}`);
                }
            } else if (data.type === 'setContextSize') {
                try {
                    await axios.post(`${API_BASE}/config`, { context_window: parseInt(data.size, 10) });
                    vscode.window.showInformationMessage(`📐 Context Window: ${data.size} tokens`);
                    await updateStatusBar();
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set context size: ${err.message}`);
                }
            } else if (data.type === 'setGpuLayers') {
                try {
                    const layers = data.layers === -1 || data.layers === '-1' || String(data.layers).toLowerCase() === 'auto' ? -1 : parseInt(data.layers, 10);
                    await axios.post(`${API_BASE}/config`, { gpu_layers: layers });
                    const label = layers === -1 ? 'Auto (Dynamic VRAM Guard)' : `${layers} layers`;
                    vscode.window.showInformationMessage(`⚡ GPU Layers: ${label}`);
                    await updateStatusBar();
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set GPU layers: ${err.message}`);
                }
            } else if (data.type === 'toggleAutoContinue') {
                try {
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    const currentAuto = cfgRes.data?.auto_continue || false;
                    const newAuto = !currentAuto;
                    await axios.post(`${API_BASE}/config`, { auto_continue: newAuto });
                    vscode.window.showInformationMessage(`♾️ Auto-Continue ${newAuto ? 'ENABLED' : 'DISABLED'}`);
                    await updateStatusBar();
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to toggle auto-continue: ${err.message}`);
                }
            } else if (data.type === 'setAutonomyLevel') {
                try {
                    const lvl = parseInt(data.level, 10);
                    await axios.post(`${API_BASE}/config`, { autonomy_level: lvl });
                    await updateStatusBar();
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set autonomy level: ${err.message}`);
                }
            } else if (data.type === 'setRepeatDetection') {
                try {
                    await axios.post(`${API_BASE}/config`, { repeat_detection: data.value });
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to set repeat detection: ${err.message}`);
                }
            } else if (data.type === 'toggleDynamicParams') {
                try {
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    const nextVal = !Boolean(cfgRes.data?.dynamic_params ?? true);
                    await axios.post(`${API_BASE}/config`, { dynamic_params: nextVal });
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to toggle dynamic params: ${err.message}`);
                }
            } else if (data.type === 'autoDetectHardware') {
                try {
                    const res = await axios.post(`${API_BASE}/hardware/auto_detect`, { apply: true }, { timeout: 10000 });
                    const r = res.data?.report || {};
                    vscode.window.showInformationMessage(
                        `⚡ Auto-Detect: ${r.gpu_layers ?? '?'} layers, Ctx ${r.recommended_ctx ?? '?'}, K/V=${r.cache_type_k ?? 'f16'}/${r.cache_type_v ?? 'f16'}`
                    );
                    await updateStatusBar();
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Auto-Detect failed: ${err.message}`);
                }
            } else if (data.type === 'toggleOfflineMode') {
                try {
                    const cfgRes = await axios.get(`${API_BASE}/config`);
                    const nextVal = !Boolean(cfgRes.data?.offline_mode);
                    await axios.post(`${API_BASE}/security/offline`, { enabled: nextVal });
                    vscode.window.showInformationMessage(`🛡️ Air-Gap Mode ${nextVal ? 'ENABLED' : 'DISABLED'}`);
                    await updateStatusBar();
                    const updated = await axios.get(`${API_BASE}/config`);
                    this._view?.webview.postMessage({ type: 'configLoaded', config: updated.data });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to toggle Air-Gap mode: ${err.message}`);
                }
            } else if (data.type === 'fetchMemories') {
                try {
                    const memRes = await axios.get(`${API_BASE}/memory`);
                    this._view?.webview.postMessage({
                        type: 'memoriesLoaded',
                        memories: memRes.data?.memories || []
                    });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to load memories: ${err.message}`);
                }
            } else if (data.type === 'storeMemory') {
                try {
                    await axios.post(`${API_BASE}/memory`, {
                        key: data.key,
                        category: data.category || 'general',
                        content: data.content
                    });
                    vscode.window.showInformationMessage(`🧠 Stored memory: ${data.key}`);
                    const memRes = await axios.get(`${API_BASE}/memory`);
                    this._view?.webview.postMessage({ type: 'memoriesLoaded', memories: memRes.data?.memories || [] });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to store memory: ${err.message}`);
                }
            } else if (data.type === 'deleteMemory') {
                try {
                    await axios.delete(`${API_BASE}/memory/${encodeURIComponent(data.key)}`);
                    vscode.window.showInformationMessage(`🗑️ Deleted memory: ${data.key}`);
                    const memRes = await axios.get(`${API_BASE}/memory`);
                    this._view?.webview.postMessage({ type: 'memoriesLoaded', memories: memRes.data?.memories || [] });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to delete memory: ${err.message}`);
                }
            } else if (data.type === 'purgeMemories') {
                try {
                    await axios.delete(`${API_BASE}/memory`);
                    vscode.window.showInformationMessage('🧠 Purged all long-term memories.');
                    this._view?.webview.postMessage({ type: 'memoriesLoaded', memories: [] });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to purge memories: ${err.message}`);
                }
            } else if (data.type === 'startServer') {
                vscode.commands.executeCommand('serenity.startServer');
            } else if (data.type === 'stopServer') {
                vscode.commands.executeCommand('serenity.stopServer');
            } else if (data.type === 'toggleServer') {
                vscode.commands.executeCommand('serenity.toggleServer');
            } else if (data.type === 'scanModels') {
                vscode.commands.executeCommand('serenity.scanModels');
            } else if (data.type === 'runCommand') {
                if (data.command) {
                    vscode.commands.executeCommand(`serenity.${data.command}`);
                }
            }
        });
    }

    private _getHtmlForWebview(webview: vscode.Webview) {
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
}

function getPlanningExplainerHtml(): string {
    return `<!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <style>
            body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background-color: #0d1117; color: #c9d1d9; padding: 24px; line-height: 1.6; max-width: 900px; margin: 0 auto; }
            h1, h2, h3 { color: #58a6ff; font-weight: 600; }
            h1 { border-bottom: 1px solid #30363d; padding-bottom: 10px; font-size: 24px; }
            h2 { font-size: 18px; margin-top: 24px; color: #79c0ff; }
            .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 16px; margin: 12px 0; }
            .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 12px; margin: 12px 0; }
            .code-box { background: #090d13; border: 1px solid #30363d; border-radius: 6px; padding: 10px; font-family: monospace; font-size: 12px; color: #e6edf3; overflow-x: auto; }
            ul { padding-left: 20px; }
            li { margin-bottom: 6px; }
        </style>
    </head>
    <body>
        <h1>🧠 SerenityDev: Architecture & Orchestration</h1>
        <p><strong>SerenityDev</strong> is a high-performance hierarchical multi-agent coordination core.</p>
        <h2>🗺️ 1. Hierarchical Supervisor-Worker Effort Tiers</h2>
        <div class="grid">
            <div class="card">
                <h3>👑 Supervisor (Low Effort)</h3>
                <p>Fast, token-efficient routing and planning capped at 8 max steps.</p>
            </div>
            <div class="card">
                <h3>👑 Supervisor (High Effort)</h3>
                <p>Deep reasoning and comprehensive plan formulation capped at 25 max steps.</p>
            </div>
            <div class="card">
                <h3>⚡ Orchestrator (Turbo Effort)</h3>
                <p>Autonomous multi-agent execution loop with 100 max steps.</p>
            </div>
        </div>
        <h2>⌨️ Quick Commands in VS Code</h2>
        <div class="code-box">
Ctrl+Shift+P -> "Serenity: Start Server"<br/>
Ctrl+Shift+P -> "Serenity: Select Active Model"<br/>
Ctrl+Shift+P -> "Serenity: Scan & Detect Models"<br/>
Ctrl+Shift+P -> "Serenity: Show Control Menu"
        </div>
    </body>
    </html>`;
}

export function deactivate() {
    stopServerProcess();
}