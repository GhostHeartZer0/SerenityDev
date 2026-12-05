import * as vscode from 'vscode';

export interface TerminalErrorInfo {
    command: string;
    exitCode: number;
    output: string;
    fileRefs: string[];
}

let lastTerminalOutput = '';
let lastTerminalError: TerminalErrorInfo | undefined;

export function getLastTerminalOutput(): string {
    return lastTerminalOutput;
}

export function getLastTerminalError(): TerminalErrorInfo | undefined {
    return lastTerminalError;
}

function extractFileRefs(text: string): string[] {
    const refs = new Set<string>();
    const re = /([A-Za-z0-9_./\\-]+\.(?:py|ts|tsx|js|jsx|rs|c|cpp|h|go|java|json)):(\d+)(?::(\d+))?/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(text)) !== null) {
        refs.add(`${m[1]}:${m[2]}${m[3] ? ':' + m[3] : ''}`);
        if (refs.size >= 10) { break; }
    }
    return Array.from(refs);
}

export function registerTerminalWatcher(
    context: vscode.ExtensionContext,
    onFixWithSerenity: (prompt: string) => void
): void {
    const winAny = vscode.window as any;
    if (typeof winAny.onDidEndTerminalShellExecution === 'function') {
        const sub = winAny.onDidEndTerminalShellExecution(async (ev: any) => {
            let captured = '';
            try {
                if (ev.execution && typeof ev.execution.read === 'function') {
                    for await (const chunk of ev.execution.read()) {
                        captured += String(chunk);
                        if (captured.length > 8000) {
                            captured = captured.slice(-6000);
                        }
                    }
                }
            } catch { /* stream unavailable */ }

            const cmdLine = String(ev.execution?.commandLine?.value || ev.execution?.commandLine || '').trim();
            if (captured.trim()) {
                lastTerminalOutput = `$ ${cmdLine}\n${captured.slice(-6000)}`;
            }

            if (typeof ev.exitCode === 'number' && ev.exitCode !== 0) {
                const fileRefs = extractFileRefs(captured);
                lastTerminalError = {
                    command: cmdLine,
                    exitCode: ev.exitCode,
                    output: captured.slice(-4000),
                    fileRefs,
                };
                const picked = await vscode.window.showErrorMessage(
                    `Terminal command exited with code ${ev.exitCode}${cmdLine ? `: ${cmdLine.slice(0, 60)}` : ''}`,
                    'Fix with Serenity'
                );
                if (picked === 'Fix with Serenity') {
                    void vscode.commands.executeCommand('serenity.fixTerminalError');
                }
            }
        });
        context.subscriptions.push(sub);
    }

    context.subscriptions.push(
        vscode.commands.registerCommand('serenity.fixTerminalError', () => {
            if (!lastTerminalError) {
                vscode.window.showInformationMessage('No recent failed terminal command recorded.');
                return;
            }
            const refText = lastTerminalError.fileRefs.length > 0
                ? `\nDetected locations: ${lastTerminalError.fileRefs.join(', ')}`
                : '';
            const prompt =
                `Fix the following terminal failure (exit code ${lastTerminalError.exitCode}):\n` +
                `Command: \`${lastTerminalError.command}\`${refText}\n\n` +
                `\`\`\`\n${lastTerminalError.output}\n\`\`\``;
            onFixWithSerenity(prompt);
        })
    );
}
