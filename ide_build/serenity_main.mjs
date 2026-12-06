/**
 * SerenityIDE Electron Main-Process Sidecar Lifecycle Wrapper.
 * Loaded via resources/app/package.json ("main": "./out/serenity-main.js").
 */
import * as cp from 'node:child_process';
import * as fs from 'node:fs';
import * as http from 'node:http';
import * as net from 'node:net';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const appRoot = path.resolve(__dirname, '..');
const ideRoot = path.resolve(appRoot, '..', '..');

const CLI_ONLY_FLAGS = new Set([
    '--version', '-v', '--help', '-h',
    '--list-extensions', '--install-extension', '--uninstall-extension', '--status',
]);

function isCliOnlyInvocation() {
    if (process.env.ELECTRON_RUN_AS_NODE === '1') { return true; }
    return process.argv.slice(1).some((arg) => CLI_ONLY_FLAGS.has(arg));
}

function setupLocalizedCacheEnv() {
    const baseCache = process.env.SERENITY_DATA_DIR || path.join(ideRoot, 'data', 'serenity_cache');
    const dirs = {
        SERENITY_DATA_DIR: baseCache,
        TEMP: path.join(baseCache, 'temp'),
        TMP: path.join(baseCache, 'temp'),
        CUDA_CACHE_PATH: path.join(baseCache, 'cuda_cache'),
        TRITON_CACHE_DIR: path.join(baseCache, 'triton_cache'),
        PYTHONPYCACHEPREFIX: path.join(baseCache, 'pycache'),
    };
    for (const dirPath of new Set(Object.values(dirs))) {
        try { fs.mkdirSync(dirPath, { recursive: true }); } catch { /* ignore */ }
    }
    for (const [k, v] of Object.entries(dirs)) {
        if (!process.env[k]) { process.env[k] = v; }
    }
}

function probeSerenityHealth(port, timeoutMs = 800) {
    return new Promise((resolve) => {
        const req = http.get({ hostname: '127.0.0.1', port, path: '/health', timeout: timeoutMs }, (res) => {
            let body = '';
            res.on('data', (c) => { body += c.toString('utf8'); });
            res.on('end', () => {
                try {
                    const parsed = JSON.parse(body);
                    resolve(res.statusCode === 200 && parsed?.server === 'SerenityOrchestrator');
                } catch {
                    resolve(false);
                }
            });
        });
        req.on('error', () => resolve(false));
        req.on('timeout', () => { req.destroy(); resolve(false); });
    });
}

function isPortFree(port) {
    return new Promise((resolve) => {
        const srv = net.createServer();
        srv.once('error', () => resolve(false));
        srv.once('listening', () => { srv.close(() => resolve(true)); });
        srv.listen(port, '127.0.0.1');
    });
}

function findEphemeralPort() {
    return new Promise((resolve) => {
        const srv = net.createServer();
        srv.listen(0, '127.0.0.1', () => {
            const addr = srv.address();
            const port = (addr && typeof addr === 'object') ? addr.port : 18002;
            srv.close(() => resolve(port));
        });
    });
}

function reapOrphanLlamaProcesses(ports = [8080, 8081]) {
    if (process.platform !== 'win32') { return; }
    for (const port of ports) {
        try {
            const out = cp.execSync(`netstat -ano | findstr LISTENING | findstr :${port}`, {
                encoding: 'utf8',
                windowsHide: true,
                stdio: ['ignore', 'pipe', 'ignore'],
            });
            for (const line of out.split(/\r?\n/)) {
                const parts = line.trim().split(/\s+/);
                const pid = parts[parts.length - 1];
                if (pid && /^\d+$/.test(pid) && pid !== '0') {
                    try {
                        const procName = cp.execSync(`tasklist /FI "PID eq ${pid}" /NH`, {
                            encoding: 'utf8',
                            windowsHide: true,
                            stdio: ['ignore', 'pipe', 'ignore'],
                        });
                        if (procName.toLowerCase().includes('llama-server')) {
                            cp.execFileSync('taskkill', ['/F', '/PID', pid], { stdio: 'ignore', windowsHide: true });
                        }
                    } catch { /* ignore */ }
                }
            }
        } catch { /* port not listening */ }
    }
}

function resolveSidecarPaths() {
    const extDir = path.join(appRoot, 'extensions', 'serenity-dev');
    const serverScript = process.env.SERENITY_SERVER_SCRIPT || path.join(extDir, 'serenitydevserver.py');
    const repoRoot = path.resolve(ideRoot, '..');
    const venvPy = process.platform === 'win32'
        ? path.join(repoRoot, '.venv', 'Scripts', 'python.exe')
        : path.join(repoRoot, '.venv', 'bin', 'python');
    const pythonPath = process.env.SERENITY_PYTHON_PATH
        || (fs.existsSync(venvPy) ? venvPy : (process.platform === 'win32' ? 'python' : 'python3'));
    return { pythonPath, serverScript, cwd: path.dirname(serverScript) };
}

let sidecarProc = null;
let activeSerenityPort = 8002;

function shutdownSidecar() {
    const proc = sidecarProc;
    sidecarProc = null;
    if (proc && proc.pid) {
        try {
            const token = process.env.SERENITY_MCP_TOKEN?.trim();
            const req = http.request({
                hostname: '127.0.0.1',
                port: activeSerenityPort,
                path: '/api/shutdown',
                method: 'POST',
                timeout: 500,
                ...(token ? { headers: { Authorization: `Bearer ${token}` } } : {}),
            });
            req.on('error', () => {});
            req.end();
        } catch { /* ignore */ }
        try {
            if (process.platform === 'win32') {
                cp.execFileSync('taskkill', ['/pid', String(proc.pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true });
            } else {
                proc.kill('SIGTERM');
            }
        } catch { /* ignore */ }
    }
    reapOrphanLlamaProcesses([8080, 8081]);
}

async function bootstrapSidecar() {
    setupLocalizedCacheEnv();
    const preferredPort = Number(process.env.SERENITY_PORT || '8002');
    if (await probeSerenityHealth(preferredPort)) {
        activeSerenityPort = preferredPort;
        process.env.SERENITY_PORT = String(activeSerenityPort);
        return;
    }

    if (await isPortFree(preferredPort)) {
        activeSerenityPort = preferredPort;
    } else {
        activeSerenityPort = await findEphemeralPort();
    }
    process.env.SERENITY_PORT = String(activeSerenityPort);

    reapOrphanLlamaProcesses([8080, 8081]);
    const { pythonPath, serverScript, cwd } = resolveSidecarPaths();
    if (!fs.existsSync(serverScript)) {
        return;
    }

    const baseCache = process.env.SERENITY_DATA_DIR || path.join(ideRoot, 'data', 'serenity_cache');
    const logDir = path.join(baseCache, 'logs');
    try { fs.mkdirSync(logDir, { recursive: true }); } catch { /* ignore */ }
    let stdioOpt = 'ignore';
    try {
        const logFd = fs.openSync(path.join(logDir, 'sidecar.log'), 'a');
        stdioOpt = ['ignore', logFd, logFd];
    } catch { /* fallback to ignore */ }

    let modelsPathEnv = process.env.SERENITY_MODELS_PATH || '';
    if (!modelsPathEnv) {
        for (const settingsCandidate of [
            path.join(ideRoot, 'data', 'user-data', 'User', 'settings.json'),
            path.join(ideRoot, 'user-data', 'User', 'settings.json'),
        ]) {
            try {
                if (fs.existsSync(settingsCandidate)) {
                    const rawSettings = fs.readFileSync(settingsCandidate, 'utf8');
                    const parsed = JSON.parse(rawSettings);
                    if (parsed && typeof parsed['serenitydev.modelsPath'] === 'string' && parsed['serenitydev.modelsPath'].trim()) {
                        modelsPathEnv = parsed['serenitydev.modelsPath'].trim();
                        break;
                    }
                }
            } catch { /* ignore malformed settings */ }
        }
    }

    sidecarProc = cp.spawn(pythonPath, [serverScript], {
        cwd,
        env: {
            ...process.env,
            PYTHONUNBUFFERED: '1',
            SERENITY_PORT: String(activeSerenityPort),
            SERENITY_DATA_DIR: baseCache,
            ...(modelsPathEnv ? { SERENITY_MODELS_PATH: modelsPathEnv } : {}),
        },
        windowsHide: true,
        stdio: stdioOpt,
    });
    sidecarProc.on('exit', () => { sidecarProc = null; });

    try {
        const electron = await import('electron');
        electron.app?.once?.('will-quit', shutdownSidecar);
    } catch { /* ignore */ }
    process.once('exit', shutdownSidecar);
    process.once('SIGINT', shutdownSidecar);
    process.once('SIGTERM', shutdownSidecar);
}

if (!isCliOnlyInvocation()) {
    await bootstrapSidecar();
}

await import('./main.js');
