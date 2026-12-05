import * as cp from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';
import { formatWorkspaceProblems } from './diagnostics.js';
import { getLastTerminalOutput } from './terminalWatcher.js';

function getGitContextSummary(wsDir: string): string {
    if (!wsDir) { return ''; }
    try {
        const status = cp.execSync('git status -s', { cwd: wsDir, encoding: 'utf8', timeout: 3000, windowsHide: true }).trim();
        const diffStat = cp.execSync('git diff --stat', { cwd: wsDir, encoding: 'utf8', timeout: 3000, windowsHide: true }).trim();
        return `Git Status:\n${status || '(clean)'}\n\nGit Diff Stat:\n${diffStat || '(none)'}`;
    } catch {
        return '(git status unavailable)';
    }
}

export async function resolveContextPills(rawPrompt: string): Promise<{ cleanPrompt: string; contextText: string }> {
    const wsDir = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath || '';
    const blocks: string[] = [];

    if (/@problems\b/i.test(rawPrompt)) {
        const probs = formatWorkspaceProblems(25);
        blocks.push(`[@problems]\n${probs || '(no active workspace errors or warnings)'}`);
    }
    if (/@git\b/i.test(rawPrompt)) {
        blocks.push(`[@git]\n${getGitContextSummary(wsDir)}`);
    }
    if (/@terminal\b/i.test(rawPrompt)) {
        const termOut = getLastTerminalOutput();
        blocks.push(`[@terminal]\n${termOut || '(no recent terminal output captured)'}`);
    }

    const fileMatches = rawPrompt.matchAll(/@file:([^\s]+)/gi);
    for (const m of fileMatches) {
        const rel = m[1];
        const abs = wsDir ? path.resolve(wsDir, rel) : path.resolve(rel);
        if (fs.existsSync(abs) && fs.statSync(abs).isFile()) {
            try {
                const txt = fs.readFileSync(abs, 'utf8').slice(0, 6000);
                blocks.push(`[@file:${rel}]\n\`\`\`\n${txt}\n\`\`\``);
            } catch { /* ignore */ }
        }
    }

    const folderMatches = rawPrompt.matchAll(/@folder:([^\s]+)/gi);
    for (const m of folderMatches) {
        const rel = m[1];
        const abs = wsDir ? path.resolve(wsDir, rel) : path.resolve(rel);
        if (fs.existsSync(abs) && fs.statSync(abs).isDirectory()) {
            try {
                const items = fs.readdirSync(abs).slice(0, 80);
                blocks.push(`[@folder:${rel}]\n${items.join('\n')}`);
            } catch { /* ignore */ }
        }
    }

    const symMatches = rawPrompt.matchAll(/@symbol:([^\s]+)/gi);
    for (const m of symMatches) {
        const symName = m[1];
        try {
            const syms = await vscode.commands.executeCommand<vscode.SymbolInformation[]>(
                'vscode.executeWorkspaceSymbolProvider',
                symName
            );
            if (Array.isArray(syms) && syms.length > 0) {
                const lines = syms.slice(0, 12).map((s) => {
                    const rel = vscode.workspace.asRelativePath(s.location.uri, false);
                    return `- ${s.name} (${vscode.SymbolKind[s.kind]}) at ${rel}:${s.location.range.start.line + 1}`;
                });
                blocks.push(`[@symbol:${symName}]\n${lines.join('\n')}`);
            }
        } catch { /* ignore */ }
    }

    return {
        cleanPrompt: rawPrompt,
        contextText: blocks.join('\n\n'),
    };
}
