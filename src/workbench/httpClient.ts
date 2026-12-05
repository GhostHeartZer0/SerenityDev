import * as http from 'http';
import * as vscode from 'vscode';

export const SERVER_HOST = '127.0.0.1';
export const SERVER_PORT = Number(process.env.SERENITY_PORT || '8002');
export const SERVER_BASE = `http://${SERVER_HOST}:${SERVER_PORT}`;
export const API_BASE = `${SERVER_BASE}/api`;

export function getAuthToken(): string | undefined {
    return process.env.SERENITY_MCP_TOKEN || vscode.workspace.getConfiguration('serenitydev').get<string>('mcpToken')?.trim() || undefined;
}

export function workbenchHttp<T = any>(
    method: string,
    url: string,
    body?: unknown,
    timeoutMs = 5000,
    signal?: AbortSignal
): Promise<{ status: number; data: T }> {
    return new Promise((resolve, reject) => {
        let settled = false;
        const u = new URL(url);
        const payload = body === undefined ? undefined : JSON.stringify(body);
        const authToken = getAuthToken();
        const req = http.request({
            hostname: u.hostname,
            port: Number(u.port || 80),
            path: `${u.pathname}${u.search}`,
            method,
            headers: {
                'Content-Type': 'application/json',
                ...(authToken ? { 'Authorization': `Bearer ${authToken}` } : {}),
                ...(payload ? { 'Content-Length': Buffer.byteLength(payload) } : {}),
            },
        }, (res) => {
            const chunks: Buffer[] = [];
            res.on('data', (c) => chunks.push(c));
            res.on('end', () => {
                if (settled) { return; }
                settled = true;
                const raw = Buffer.concat(chunks).toString('utf8');
                let data: any = raw;
                try { if (raw.length > 0) { data = JSON.parse(raw); } } catch { /* raw text */ }
                resolve({ status: res.statusCode || 0, data });
            });
        });
        const timer = setTimeout(() => {
            if (!settled) {
                settled = true;
                const err = new Error(`SerenityDev HTTP timeout after ${timeoutMs}ms`);
                req.destroy(err);
                reject(err);
            }
        }, timeoutMs);
        const onAbort = () => {
            if (!settled) {
                settled = true;
                const err = new Error('SerenityDev request aborted');
                req.destroy(err);
                reject(err);
            }
        };
        if (signal) {
            if (signal.aborted) { onAbort(); } else { signal.addEventListener('abort', onAbort, { once: true }); }
        }
        req.on('error', (err) => {
            if (!settled) { settled = true; clearTimeout(timer); reject(err); }
        });
        req.on('close', () => {
            clearTimeout(timer);
            if (signal) { signal.removeEventListener('abort', onAbort); }
        });
        if (payload) { req.write(payload); }
        req.end();
    });
}
