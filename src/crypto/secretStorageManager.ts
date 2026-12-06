import * as vscode from 'vscode';
import {
    b64uDecode,
    b64uEncode,
    deriveIdentityPublicV2,
    fingerprintV2,
    generateIdentityV2,
    IDENTITY_PRIVATE_V2_LEN,
    identityPrivateFromBytes,
    IdentityPrivateV2,
    identityPrivateToBytes,
    IdentityPublicV2,
    identityPublicToBytes,
} from './pqcCrypto.js';

const SECRET_KEY_IDENTITY_V2 = 'serenitydev.pqc.identityPrivateV2';
const SECRET_KEY_MCP_TOKEN = 'serenitydev.pqc.mcpToken';

let cachedPriv: IdentityPrivateV2 | undefined;
let cachedPub: IdentityPublicV2 | undefined;
let cachedMcpToken: string | undefined;

export async function initializeSecretStorage(context: vscode.ExtensionContext): Promise<{
    identityPublic: IdentityPublicV2;
    identityPrivate: IdentityPrivateV2;
    fpV2: string;
    mcpToken: string | undefined;
}> {
    const identity = await getOrCreateIdentityV2(context);
    const mcpToken = await loadAndMigrateMcpToken(context);
    return {
        identityPublic: identity.publicKey,
        identityPrivate: identity.privateKey,
        fpV2: fingerprintV2(identity.publicKey),
        mcpToken,
    };
}

export async function getOrCreateIdentityV2(context: vscode.ExtensionContext): Promise<{
    publicKey: IdentityPublicV2;
    privateKey: IdentityPrivateV2;
}> {
    if (cachedPriv && cachedPub) {
        return { publicKey: cachedPub, privateKey: cachedPriv };
    }

    const stored = await context.secrets.get(SECRET_KEY_IDENTITY_V2);
    if (stored) {
        try {
            const raw = b64uDecode(stored.trim());
            if (raw.length === IDENTITY_PRIVATE_V2_LEN) {
                const priv = identityPrivateFromBytes(raw);
                const pub = deriveIdentityPublicV2(priv);
                cachedPriv = priv;
                cachedPub = pub;
                return { publicKey: pub, privateKey: priv };
            }
        } catch {
            // Fall through to regenerate if corrupted
        }
    }

    const generated = generateIdentityV2();
    const encoded = b64uEncode(identityPrivateToBytes(generated.privateKey));
    await context.secrets.store(SECRET_KEY_IDENTITY_V2, encoded);
    cachedPriv = generated.privateKey;
    cachedPub = generated.publicKey;
    return generated;
}

export async function loadAndMigrateMcpToken(
    context: vscode.ExtensionContext
): Promise<string | undefined> {
    const config = vscode.workspace.getConfiguration('serenitydev');
    const legacyPlaintext = config.get<string>('mcpToken')?.trim();

    if (legacyPlaintext) {
        await context.secrets.store(SECRET_KEY_MCP_TOKEN, legacyPlaintext);
        cachedMcpToken = legacyPlaintext;
        // Clear plaintext setting from both workspace and global scopes if present
        const inspected = config.inspect<string>('mcpToken');
        if (inspected?.workspaceValue) {
            await config.update('mcpToken', undefined, vscode.ConfigurationTarget.Workspace);
        }
        if (inspected?.globalValue) {
            await config.update('mcpToken', undefined, vscode.ConfigurationTarget.Global);
        }
        return cachedMcpToken;
    }

    const storedToken = (await context.secrets.get(SECRET_KEY_MCP_TOKEN))?.trim();
    cachedMcpToken = storedToken || undefined;
    return cachedMcpToken;
}

export async function setMcpToken(
    context: vscode.ExtensionContext,
    token: string | undefined
): Promise<void> {
    const trimmed = token?.trim();
    if (trimmed) {
        await context.secrets.store(SECRET_KEY_MCP_TOKEN, trimmed);
        cachedMcpToken = trimmed;
    } else {
        await context.secrets.delete(SECRET_KEY_MCP_TOKEN);
        cachedMcpToken = undefined;
    }
}

export function getCachedMcpToken(): string | undefined {
    return process.env.SERENITY_MCP_TOKEN?.trim() || cachedMcpToken;
}

export function getCachedIdentityV2(): {
    publicKey: IdentityPublicV2;
    privateKey: IdentityPrivateV2;
    fpV2: string;
    publicB64u: string;
} | undefined {
    if (!cachedPriv || !cachedPub) {
        return undefined;
    }
    return {
        publicKey: cachedPub,
        privateKey: cachedPriv,
        fpV2: fingerprintV2(cachedPub),
        publicB64u: b64uEncode(identityPublicToBytes(cachedPub)),
    };
}
