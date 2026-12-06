/// <reference types="node" />

import * as http from 'http';
import * as vscode from 'vscode';
declare const require: any;
import * as cp from 'child_process';
import * as path from 'path';
import * as fs from 'fs';
import { randomBytes } from 'crypto';
import { API_BASE, buildPqcAuthHeaders, registerPqcClient, SERVER_BASE, SERVER_HOST, SERVER_PORT, workbenchHttp } from './workbench/httpClient.js';
import { initializeSecretStorage } from './crypto/secretStorageManager.js';
import { SerenityStatusBarController } from './workbench/statusBar.js';
import { registerDiagnosticsSync } from './workbench/diagnostics.js';
import { registerTerminalWatcher } from './workbench/terminalWatcher.js';
import { handleCommandApprovalRequest, registerApprovalPoller } from './workbench/commandApproval.js';
import { clearPendingEditByBackup, registerInlineEditAndDiff, trackPendingEdit } from './workbench/inlineEditAndDiff.js';
import { resolveContextPills } from './workbench/contextPills.js';
import { registerSettingsPanel } from './workbench/settingsPanel.js';
import { registerGitAiCommands } from './workbench/gitAi.js';
import { TelemetryHud } from './workbench/telemetryHud.js';
import { getChatWebviewHtml } from './workbench/chatWebviewHtml.js';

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
let telemetryHud: TelemetryHud;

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
        for (let elapsed = 0, delay = 250; elapsed < 6000; elapsed += delay, delay = Math.min(1000, delay * 2)) {
            if (await isServerOnline()) {
                serverOutputChannel.appendLine("[SerenityDev] Server is already running on port 8002.");
                void registerPqcClient();
                await updateStatusBar();
                return true;
            }
            if (!showOutputOnFailure && elapsed === 0 && !process.env.SERENITY_PYTHON_PATH && !serverProcess) {
                break;
            }
            await new Promise((r) => setTimeout(r, delay));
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

        for (let elapsed = 0, delay = 250; elapsed < 15000; elapsed += delay, delay = Math.min(1000, delay * 2)) {
            await new Promise((r) => setTimeout(r, delay));
            if (await isServerOnline()) {
                serverOutputChannel.appendLine("[SerenityDev] Server successfully connected on port 8002.");
                void registerPqcClient();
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
        const statusData = await statusBarController.refresh();
        if (telemetryHud && statusData !== undefined) {
            telemetryHud.syncFromStatus(statusData);
        }
    }
}

export function activate(context: vscode.ExtensionContext) {
    void initializeSecretStorage(context).then(() => registerPqcClient()).catch(() => {});
    serverOutputChannel = vscode.window.createOutputChannel("Serenity Server");
    statusBarController = new SerenityStatusBarController();
    telemetryHud = new TelemetryHud();

    context.subscriptions.push(serverOutputChannel, statusBarController, telemetryHud, { dispose: stopServerProcess });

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

            const authHeaders = buildPqcAuthHeaders('POST', '/ask_stream', postData);
            const req = http.request({
                hostname: SERVER_HOST,
                port: SERVER_PORT,
                path: '/ask_stream',
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Content-Length': Buffer.byteLength(postData),
                    ...authHeaders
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
                            } else if (data.type === 'thought' || data.type === 'thought_delta') {
                                if (!reportedThoughtProgress) {
                                    response.progress('💭 Reasoning...');
                                    reportedThoughtProgress = true;
                                }
                            } else if ((data.type === 'content' || data.type === 'response_delta') && typeof data.content === 'string') {
                                response.markdown(createSafeMarkdown(data.content));
                            } else if (data.type === 'telemetry') {
                                telemetryHud?.update(data);
                            } else if (data.type === 'error' && typeof data.detail === 'string') {
                                response.markdown(createSafeMarkdown(`❌ **Error:** ${data.detail}`));
                            }
                        });
                    }
                });

                res.on('end', () => {
                    if (buffer.trim()) {
                        parseSseLine(buffer, (data) => {
                            if ((data.type === 'content' || data.type === 'response_delta') && typeof data.content === 'string') {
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

                const authHeaders = buildPqcAuthHeaders('POST', '/ask_stream', postData);
                const req = http.request({
                    hostname: SERVER_HOST,
                    port: SERVER_PORT,
                    path: '/ask_stream',
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'Content-Length': Buffer.byteLength(postData),
                        ...authHeaders
                    }
                }, (res: http.IncomingMessage) => {
                    let buffer = '';
                    let hasReportedOutput = false;
                    const stepSummaries: string[] = [];

                    const handleDataEvent = (data: any) => {
                        if (data.type === 'thought' || data.type === 'thought_delta') {
                            return;
                        } else if (data.type === 'telemetry') {
                            telemetryHud?.update(data);
                        } else if (data.type === 'tool_call' && typeof data.name === 'string') {
                            const callId = typeof data.call_id === 'string' ? data.call_id : `call_${Date.now()}`;
                            const inputObj = (data.input && typeof data.input === 'object') ? data.input : {};
                            progress.report(new vscode.LanguageModelToolCallPart(callId, data.name, inputObj));
                            hasReportedOutput = true;
                        } else if ((data.type === 'content' || data.type === 'response_delta') && typeof data.content === 'string') {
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
    vscode.window.registerWebviewViewProvider(SerenityChatProvider.viewType, provider, {
        webviewOptions: { retainContextWhenHidden: true }
    }),
    vscode.commands.registerCommand('serenity.focusChat', async () => {
        await vscode.commands.executeCommand('serenity.chatView.focus');
    }),
    vscode.commands.registerCommand('serenity.compactContext', async () => {
        await provider.compactCurrentSession();
    })
);

registerDiagnosticsSync(context);
registerTerminalWatcher(context, (prompt) => provider.submitPromptFromCommand(prompt));
registerApprovalPoller(context);
registerInlineEditAndDiff(context);
registerSettingsPanel(context, updateStatusBar);
registerGitAiCommands(context);

context.subscriptions.push(
    vscode.commands.registerCommand('serenity.startServer', async () => {
        provider.notifyConnecting();
        vscode.window.showInformationMessage('🚀 Starting SerenityDev Server...');
        const online = await ensureServerStarted(context, true);
        if (online) {
            vscode.window.showInformationMessage('🟢 SerenityDev Server is running and healthy.');
        } else {
            vscode.window.showErrorMessage('❌ Failed to start SerenityDev Server. Check output logs.');
        }
        await updateStatusBar();
        await provider.hydrateConfig();
    }),
    vscode.commands.registerCommand('serenity.stopServer', async () => {
        stopServerProcess();
        try {
            await axios.post(`${API_BASE}/shutdown`, {}, { timeout: 2000 }).catch(() => { });
        } catch { }
        vscode.window.showInformationMessage('🛑 SerenityDev Server stopped.');
        await updateStatusBar();
        await provider.hydrateConfig();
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
            await provider.hydrateConfig();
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
        provider.notifyConnecting();
        try {
            if (await isServerOnline()) {
                await axios.post(`${API_BASE}/restart`);
                vscode.window.showInformationMessage('🔄 SerenityDev Server soft-reloaded. Internal state reset.');
            } else {
                const ok = await ensureServerStarted(context, true);
                if (ok) {
                    vscode.window.showInformationMessage('🟢 SerenityDev Server started.');
                }
            }
            await updateStatusBar();
            await provider.hydrateConfig();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to restart SerenityDev server: ${err.message}`);
            await provider.hydrateConfig();
        }
    }),
    vscode.commands.registerCommand('serenity.loadModel', async () => {
        try {
            if (!(await ensureServerStarted(context, true))) {
                vscode.window.showErrorMessage('❌ SerenityDev Server is offline.');
                return;
            }
            const res = await axios.post(`${API_BASE}/control/load`, {}, { timeout: 120000 });
            const loadedName = res.data?.model || 'active model';
            vscode.window.showInformationMessage(`⚡ Loaded ${loadedName} into GPU VRAM.`);
            await updateStatusBar();
            await provider.hydrateConfig();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to load model: ${getErrorMessage(err)}`);
            await provider.hydrateConfig();
        }
    }),
    vscode.commands.registerCommand('serenity.unloadModel', async () => {
        try {
            await axios.post(`${API_BASE}/control/unload`);
            vscode.window.showInformationMessage('🧹 SerenityDev: Active models unloaded. VRAM freed.');
            await updateStatusBar();
            await provider.hydrateConfig();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to unload models: ${err.message}`);
        }
    }),
    vscode.commands.registerCommand('serenity.resetSession', async () => {
        await provider.resetSessionAndSoftReload();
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
            vscode.window.showInformationMessage(`📋 4-Stage Workflow ${nextVal ? 'ENABLED' : 'DISABLED'}`);
            await provider.hydrateConfig();
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to toggle Workflow: ${getErrorMessage(err)}`);
        }
    })
);

const interval = setInterval(updateStatusBar, 5000);
context.subscriptions.push({ dispose: () => clearInterval(interval) });
updateStatusBar();
void ensureServerStarted(context).then(async (ok) => {
    if (ok) {
        const wsCfg = vscode.workspace.getConfiguration('serenitydev');
        const persist = wsCfg.get<boolean>('persistSettings');
        const injectAgents = wsCfg.get<boolean>('injectAgentsMd');
        const patch: Record<string, unknown> = {};
        if (typeof persist === 'boolean') { patch.persist_settings = persist; }
        if (typeof injectAgents === 'boolean') { patch.inject_agents_md = injectAgents; }
        if (Object.keys(patch).length > 0) {
            await axios.post(`${API_BASE}/config`, patch).catch(() => { });
        }
        await provider.hydrateConfig();
    } else {
        await provider.hydrateConfig();
    }
});

context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((e) => {
        if (e.affectsConfiguration('serenitydev.persistSettings') || e.affectsConfiguration('serenitydev.injectAgentsMd')) {
            const wsCfg = vscode.workspace.getConfiguration('serenitydev');
            void axios.post(`${API_BASE}/config`, {
                persist_settings: wsCfg.get<boolean>('persistSettings', true),
                inject_agents_md: wsCfg.get<boolean>('injectAgentsMd', true),
            }).then(() => provider.hydrateConfig()).catch(() => { });
        }
    })
);

if (!context.globalState.get<boolean>('serenity.layoutInitialized')) {
    setTimeout(async () => {
        try {
            await vscode.commands.executeCommand('serenity.chatView.focus');
        } catch { /* ignore if workbench layout command unavailable */ }
        await context.globalState.update('serenity.layoutInitialized', true);
    }, 1200);
}
}

class SerenityChatProvider implements vscode.WebviewViewProvider {
    public static readonly viewType = 'serenity.chatView';
    private _view?: vscode.WebviewView;
    private _sessionId: string;
    private _activeStreamReq?: http.ClientRequest;
    private _streamCancelledByUser = false;

    private _generateSessionId(): string {
        return `session_${randomBytes(16).toString('hex')}`;
    }

    constructor(
        private readonly _extensionUri: vscode.Uri,
        private readonly _context: vscode.ExtensionContext
    ) {
        this._sessionId = this._generateSessionId();
    }

    public notifyConnecting(): void {
        this._view?.webview.postMessage({ type: 'serverConnecting' });
    }

    public async resetSessionAndSoftReload(): Promise<void> {
        this._streamCancelledByUser = true;
        if (this._activeStreamReq) {
            try { this._activeStreamReq.destroy(); } catch { /* ignore */ }
            this._activeStreamReq = undefined;
        }
        try {
            await axios.post(`${API_BASE}/session/${this._sessionId}/cancel`, {}, { timeout: 1500 });
        } catch { /* ignore */ }
        try {
            await axios.delete(`${API_BASE}/session/${this._sessionId}`, { timeout: 1500 });
        } catch { /* ignore */ }
        this._sessionId = this._generateSessionId();
        this.notifyConnecting();
        try {
            if (await isServerOnline()) {
                await axios.post(`${API_BASE}/restart`, {}, { timeout: 8000 });
            } else {
                await ensureServerStarted(this._context, true);
            }
            await updateStatusBar();
            await this.hydrateConfig();
            vscode.window.showInformationMessage('🔄 Session reset & SerenityCore soft-reloaded.');
        } catch (err: any) {
            await this.hydrateConfig();
            vscode.window.showErrorMessage(`Reset failed: ${getErrorMessage(err)}`);
        }
    }

    public async hydrateConfig(): Promise<void> {
        if (!this._view) { return; }
        try {
            const cfgRes = await axios.get(`${API_BASE}/config`, { timeout: 2500 });
            this._view.webview.postMessage({ type: 'configLoaded', config: cfgRes.data });
        } catch {
            this._view.webview.postMessage({ type: 'serverOffline' });
        }
    }

    public async compactCurrentSession(): Promise<void> {
        try {
            const compRes = await axios.post(`${API_BASE}/session/${this._sessionId}/compact`, {}, { timeout: 4000 });
            vscode.window.showInformationMessage(`🗜️ Compacted session (${compRes.data?.before ?? 0} → ${compRes.data?.after ?? 0} turns).`);
        } catch (err: any) {
            vscode.window.showErrorMessage(`Failed to compact session: ${err.message}`);
        }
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
                if (this._activeStreamReq) {
                    this._streamCancelledByUser = true;
                    this._activeStreamReq.destroy();
                    this._activeStreamReq = undefined;
                }
                this._streamCancelledByUser = false;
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
                        const reqPath = `${u.pathname}${u.search}`;
                        const authHeaders = buildPqcAuthHeaders('POST', reqPath, bodyStr);
                        let sseBuf = '';
                        const req = http.request({
                            hostname: u.hostname,
                            port: Number(u.port || 80),
                            path: reqPath,
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                ...authHeaders,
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
                                        const agentId = ev.agent_id || 'supervisor';
                                        if ((ev.type === 'thought' || ev.type === 'thought_delta') && ev.content) {
                                            this._view?.webview.postMessage({ type: 'streamThought', streamId, agentId, parentAgentId: ev.parent_agent_id, content: ev.content });
                                        } else if ((ev.type === 'content' || ev.type === 'response_delta') && ev.content) {
                                            this._view?.webview.postMessage({ type: 'streamContent', streamId, agentId, parentAgentId: ev.parent_agent_id, content: ev.content });
                                        } else if (ev.type === 'progress' && ev.text) {
                                            this._view?.webview.postMessage({ type: 'streamProgress', streamId, agentId, text: ev.text });
                                        } else if (ev.type === 'tool_start') {
                                            this._view?.webview.postMessage({
                                                type: 'toolStart',
                                                streamId,
                                                agentId,
                                                parentAgentId: ev.parent_agent_id,
                                                callId: ev.call_id,
                                                name: ev.name,
                                                args: ev.args,
                                                requiresApproval: Boolean(ev.requires_approval),
                                                approvalId: ev.approval_id,
                                            });
                                        } else if (ev.type === 'tool_end') {
                                            this._view?.webview.postMessage({
                                                type: 'toolEnd',
                                                streamId,
                                                agentId,
                                                parentAgentId: ev.parent_agent_id,
                                                callId: ev.call_id,
                                                name: ev.name,
                                                status: ev.status,
                                                output: ev.output,
                                                diffUri: ev.diff_uri,
                                                backupId: ev.backup_id,
                                                proof: ev.proof,
                                            });
                                        } else if (ev.type === 'plan_update') {
                                            this._view?.webview.postMessage({ type: 'planUpdate', streamId, agentId, stages: ev.stages, status: ev.status });
                                        } else if (ev.type === 'question_ask') {
                                            this._view?.webview.postMessage({ type: 'questionAsk', streamId, agentId, questionId: ev.question_id, prompt: ev.prompt, options: ev.options });
                                        } else if (ev.type === 'skill_loaded') {
                                            this._view?.webview.postMessage({ type: 'skillLoaded', streamId, skillName: ev.skill_name, description: ev.description });
                                        } else if (ev.type === 'subagent_start') {
                                            this._view?.webview.postMessage({ type: 'subagentStart', streamId, agentId: ev.agent_id, parentAgentId: ev.parent_agent_id, role: ev.role, model: ev.model, task: ev.task });
                                        } else if (ev.type === 'subagent_end') {
                                            this._view?.webview.postMessage({ type: 'subagentEnd', streamId, agentId: ev.agent_id, parentAgentId: ev.parent_agent_id, summary: ev.summary, status: ev.status });
                                        } else if (ev.type === 'telemetry') {
                                            telemetryHud?.update(ev);
                                            this._view?.webview.postMessage({ type: 'telemetry', ...ev });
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
                            res.on('close', () => {
                                resolve();
                            });
                            res.on('error', reject);
                        });
                        this._activeStreamReq = req;
                        req.on('error', (err) => {
                            if (this._streamCancelledByUser) {
                                resolve();
                            } else {
                                reject(err);
                            }
                        });
                        req.write(bodyStr);
                        req.end();
                    });
                } catch (err: any) {
                    if (!this._streamCancelledByUser) {
                        this._view?.webview.postMessage({
                            type: 'addError',
                            value: getErrorMessage(err) || 'Inference pipeline failure.'
                        });
                    }
                } finally {
                    this._activeStreamReq = undefined;
                    this._streamCancelledByUser = false;
                    this._view?.webview.postMessage({ type: 'statusDone' });
                }
            } else if (data.type === 'cancelStream') {
                this._streamCancelledByUser = true;
                if (this._activeStreamReq) {
                    try { this._activeStreamReq.destroy(); } catch { /* ignore */ }
                    this._activeStreamReq = undefined;
                }
                try {
                    await axios.post(`${API_BASE}/session/${this._sessionId}/cancel`, {}, { timeout: 2000 });
                } catch { /* ignore */ }
            } else if (data.type === 'answerQuestion') {
                try {
                    await axios.post(`${API_BASE}/session/${this._sessionId}/answer`, {
                        question_id: data.questionId,
                        answer: String(data.answer || '')
                    }, { timeout: 3000 });
                } catch (err: any) {
                    vscode.window.showErrorMessage(`Failed to submit answer: ${err.message}`);
                }
            } else if (data.type === 'resolveApproval') {
                try {
                    await axios.post(`${API_BASE}/approvals/resolve`, {
                        approval_id: data.approvalId,
                        decision: data.decision || 'deny'
                    }, { timeout: 3000 });
                } catch { /* ignore */ }
            } else if (data.type === 'copyCodeBlock' && typeof data.code === 'string') {
                await vscode.env.clipboard.writeText(data.code);
                vscode.window.setStatusBarMessage('Copied code block to clipboard.', 2000);
            } else if (data.type === 'applyCodeBlock' && typeof data.code === 'string') {
                const editor = vscode.window.activeTextEditor;
                if (editor) {
                    await editor.edit((eb) => {
                        eb.replace(editor.selection, data.code);
                    });
                } else {
                    await vscode.env.clipboard.writeText(data.code);
                    vscode.window.showInformationMessage('No active editor; copied code block to clipboard.');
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
                await this.compactCurrentSession();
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
                    const confirm = await vscode.window.showWarningMessage(
                        'Purge all long-term memories from the database?',
                        { modal: true },
                        'Purge All'
                    );
                    if (confirm !== 'Purge All') { return; }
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

    private _getHtmlForWebview(_webview: vscode.Webview) {
        return getChatWebviewHtml();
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