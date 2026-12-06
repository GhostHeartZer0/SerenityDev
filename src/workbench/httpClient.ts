import * as http from 'http';
import { signHttpRequestV2, utf8 } from '../crypto/pqcCrypto.js';
import { getCachedIdentityV2, getCachedMcpToken } from '../crypto/secretStorageManager.js';

export const SERVER_HOST = '127.0.0.1';
export const SERVER_PORT = Number(process.env.SERENITY_PORT || '8002');
export const SERVER_BASE = `http://${SERVER_HOST}:${SERVER_PORT}`;
export const API_BASE = `${SERVER_BASE}/api`;

export function getAuthToken(): string | undefined {
    return getCachedMcpToken();
}

export function buildPqcAuthHeaders(
    method: string,
    path: string,
    body?: string | Uint8Array
): Record<string, string> {
    const headers: Record<string, string> = {};
    const authToken = getAuthToken();
    if (authToken) {
        headers['Authorization'] = `Bearer ${authToken}`;
    }
    const id = getCachedIdentityV2();
    if (id) {
        const bodyBytes =
            body === undefined ? new Uint8Array(0) : typeof body === 'string' ? utf8(body) : body;
        const pqcHeaders = signHttpRequestV2(id.privateKey, id.publicKey, method, path, bodyBytes);
        Object.assign(headers, pqcHeaders);
    }
    return headers;
}

export async function registerPqcClient(): Promise<boolean> {
    const id = getCachedIdentityV2();
    if (!id) {
        return false;
    }
    try {
        const res = await workbenchHttp<{ ok?: boolean }>(
            'POST',
            `${API_BASE}/pqc/register-client`,
            {
                client_id: 'serenitydev-ide',
                fp_v2: id.fpV2,
                identity_public_v2_b64u: id.publicB64u,
            },
            3000
        );
        return res.status >= 200 && res.status < 300;
    } catch {
        return false;
    }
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
        const reqPath = `${u.pathname}${u.search}`;
        const authHeaders = buildPqcAuthHeaders(method, reqPath, payload);
        const req = http.request({
            hostname: u.hostname,
            port: Number(u.port || 80),
            path: reqPath,
            method,
            headers: {
                'Content-Type': 'application/json',
                ...authHeaders,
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
