import * as crypto from 'node:crypto';
import * as zlib from 'node:zlib';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { ml_kem768 as mlKem768 } from '@noble/post-quantum/ml-kem.js';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { ml_dsa65 as mlDsa65 } from '@noble/post-quantum/ml-dsa.js';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { x25519, ed25519 } from '@noble/curves/ed25519.js';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { argon2id } from '@noble/hashes/argon2.js';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { hkdf } from '@noble/hashes/hkdf.js';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { sha256 } from '@noble/hashes/sha2.js';
// @ts-expect-error TS1479: esbuild bundles @noble/* ESM packages cleanly into CJS dist/extension.js
import { hmac } from '@noble/hashes/hmac.js';

export const KEM_X25519_PK_LEN = 32;
export const KEM_X25519_SK_LEN = 32;
export const KEM_MLKEM768_PK_LEN = 1184;
export const KEM_MLKEM768_SEED_LEN = 64;
export const KEM_MLKEM768_CT_LEN = 1088;
export const KEM_CT_V2_LEN = KEM_X25519_PK_LEN + KEM_MLKEM768_CT_LEN; // 1120

export const SIG_ED25519_PK_LEN = 32;
export const SIG_ED25519_SK_LEN = 32;
export const SIG_MLDSA65_PK_LEN = 1952;
export const SIG_MLDSA65_SEED_LEN = 32;
export const SIG_ED25519_SIG_LEN = 64;
export const SIG_MLDSA65_SIG_LEN = 3309;
export const SIG_V2_LEN = SIG_ED25519_SIG_LEN + SIG_MLDSA65_SIG_LEN; // 3373

export const IDENTITY_PUBLIC_V2_LEN =
    KEM_X25519_PK_LEN + KEM_MLKEM768_PK_LEN + SIG_ED25519_PK_LEN + SIG_MLDSA65_PK_LEN; // 3200
export const IDENTITY_PRIVATE_V2_LEN =
    KEM_X25519_SK_LEN + KEM_MLKEM768_SEED_LEN + SIG_ED25519_SK_LEN + SIG_MLDSA65_SEED_LEN; // 160

export const ARGON2ID_MIN_M_KIB = 19456;
export const ARGON2ID_MIN_T = 2;
export const ARGON2ID_MIN_P = 1;
export const ARGON2ID_MIN_SALT_LEN = 16;

export const ARGON2ID_DESKTOP_PROFILE = { mKib: 65536, t: 3, p: 4, dkLen: 32 } as const;
export const ARGON2ID_MOBILE_PROFILE = { mKib: 32768, t: 3, p: 2, dkLen: 32 } as const;

export const DEFAULT_KEM_DOMAIN_LABEL = 'SERENITY-PQC-V2-KEM-ENVELOPE';

export type SigContextV2 =
    | 'SERENITY-SIG-V2-ENVELOPE'
    | 'SERENITY-SIG-V2-HANDSHAKE'
    | 'SERENITY-SIG-V2-AUTH'
    | 'SERENITY-SIG-V2-MANIFEST'
    | 'SERENITY-SIG-V2-ARTIFACT';

export interface IdentityPublicV2 {
    kemX25519Pk: Uint8Array;
    kemMlkem768Pk: Uint8Array;
    sigEd25519Pk: Uint8Array;
    sigMldsa65Pk: Uint8Array;
}

export interface IdentityPrivateV2 {
    kemX25519Sk: Uint8Array;
    kemMlkem768Seed: Uint8Array;
    sigEd25519Sk: Uint8Array;
    sigMldsa65Seed: Uint8Array;
}

export interface ExpandedIdentityPrivateV2 extends IdentityPrivateV2 {
    kemMlkem768Sk: Uint8Array;
    sigMldsa65Sk: Uint8Array;
}

export interface Argon2idParams {
    mKib?: number;
    t?: number;
    p?: number;
    dkLen?: number;
}

export interface SerenityJsonV2 {
    v: 2;
    alg: 'X25519-MLKEM768-HKDFSHA256-AES256GCM';
    kid: string;
    salt: string;
    kem_ct: string;
    nonce: string;
    aad_ctx: string;
    ct: string;
    sig: {
        alg: 'Ed25519-MLDSA65';
        kid: string;
        ctx: 'SERENITY-SIG-V2-ENVELOPE';
        val: string;
    };
}

export interface BridgeSessionKeysV2 {
    c2sKey: Uint8Array;
    s2cKey: Uint8Array;
    c2sIvPrefix: Uint8Array;
    s2cIvPrefix: Uint8Array;
    authKey: Uint8Array;
}

export interface BridgeFrameV2 {
    v: 2;
    sid: string;
    seq: number;
    ct: string;
}

export interface HttpAuthHeadersV2 {
    'X-PQC-Sig-V2': string;
    'X-PQC-Key-ID': string;
    'X-PQC-Timestamp': string;
    'X-PQC-Nonce': string;
}

const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder();

export { sha256 };

export function utf8(s: string): Uint8Array {
    return textEncoder.encode(s);
}

export function concatBytes(...parts: Uint8Array[]): Uint8Array {
    let total = 0;
    for (const p of parts) {
        total += p.length;
    }
    const out = new Uint8Array(total);
    let offset = 0;
    for (const p of parts) {
        out.set(p, offset);
        offset += p.length;
    }
    return out;
}

export function b64uEncode(data: Uint8Array): string {
    return Buffer.from(data.buffer, data.byteOffset, data.byteLength)
        .toString('base64')
        .replace(/\+/g, '-')
        .replace(/\//g, '_')
        .replace(/=+$/g, '');
}

export function b64uDecode(str: string): Uint8Array {
    const normalized = str.replace(/-/g, '+').replace(/_/g, '/');
    const padLen = (4 - (normalized.length % 4)) % 4;
    const padded = normalized + '='.repeat(padLen);
    return new Uint8Array(Buffer.from(padded, 'base64'));
}

export function hexToBytes(hex: string): Uint8Array {
    if (hex.length % 2 !== 0 || !/^[0-9a-fA-F]*$/.test(hex)) {
        throw new Error('Invalid hex string');
    }
    return new Uint8Array(Buffer.from(hex, 'hex'));
}

export function bytesToHex(bytes: Uint8Array): string {
    return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength).toString('hex');
}

function sortJsonKeys(value: unknown): unknown {
    if (Array.isArray(value)) {
        return value.map(sortJsonKeys);
    }
    if (value !== null && typeof value === 'object') {
        const record = value as Record<string, unknown>;
        const sorted: Record<string, unknown> = {};
        for (const key of Object.keys(record).sort()) {
            if (record[key] !== undefined) {
                sorted[key] = sortJsonKeys(record[key]);
            }
        }
        return sorted;
    }
    return value;
}

export function canonicalJson(value: unknown): string {
    return JSON.stringify(sortJsonKeys(value));
}

function isAllZero(bytes: Uint8Array): boolean {
    let acc = 0;
    for (let i = 0; i < bytes.length; i++) {
        acc |= bytes[i];
    }
    return acc === 0;
}

function uint32Be(n: number): Uint8Array {
    const buf = new Uint8Array(4);
    new DataView(buf.buffer).setUint32(0, n, false);
    return buf;
}

function uint16Be(n: number): Uint8Array {
    const buf = new Uint8Array(2);
    new DataView(buf.buffer).setUint16(0, n, false);
    return buf;
}

function uint64Be(seq: number | bigint): Uint8Array {
    const buf = new Uint8Array(8);
    new DataView(buf.buffer).setBigUint64(0, BigInt(seq), false);
    return buf;
}

function aes256GcmEncrypt(
    key: Uint8Array,
    nonce: Uint8Array,
    plaintext: Uint8Array,
    aad: Uint8Array
): Uint8Array {
    if (key.length !== 32) {
        throw new Error(`Invalid AES-256-GCM key length: ${key.length}`);
    }
    if (nonce.length !== 12) {
        throw new Error(`Invalid AES-256-GCM nonce length: ${nonce.length}`);
    }
    const cipher = crypto.createCipheriv('aes-256-gcm', key, nonce);
    cipher.setAAD(aad);
    const enc = cipher.update(plaintext);
    const fin = cipher.final();
    const tag = cipher.getAuthTag();
    return concatBytes(new Uint8Array(enc), new Uint8Array(fin), new Uint8Array(tag));
}

function aes256GcmDecrypt(
    key: Uint8Array,
    nonce: Uint8Array,
    ciphertextWithTag: Uint8Array,
    aad: Uint8Array
): Uint8Array {
    if (key.length !== 32) {
        throw new Error(`Invalid AES-256-GCM key length: ${key.length}`);
    }
    if (nonce.length !== 12) {
        throw new Error(`Invalid AES-256-GCM nonce length: ${nonce.length}`);
    }
    if (ciphertextWithTag.length < 16) {
        throw new Error('Ciphertext too short for AES-GCM tag');
    }
    const ct = ciphertextWithTag.subarray(0, ciphertextWithTag.length - 16);
    const tag = ciphertextWithTag.subarray(ciphertextWithTag.length - 16);
    const decipher = crypto.createDecipheriv('aes-256-gcm', key, nonce);
    decipher.setAAD(aad);
    decipher.setAuthTag(tag);
    const dec = decipher.update(ct);
    const fin = decipher.final();
    return concatBytes(new Uint8Array(dec), new Uint8Array(fin));
}

export function generateIdentityV2(): { publicKey: IdentityPublicV2; privateKey: IdentityPrivateV2 } {
    const kemX25519Sk = new Uint8Array(crypto.randomBytes(KEM_X25519_SK_LEN));
    const kemMlkem768Seed = new Uint8Array(crypto.randomBytes(KEM_MLKEM768_SEED_LEN));
    const sigEd25519Sk = new Uint8Array(crypto.randomBytes(SIG_ED25519_SK_LEN));
    const sigMldsa65Seed = new Uint8Array(crypto.randomBytes(SIG_MLDSA65_SEED_LEN));

    const privateKey: IdentityPrivateV2 = {
        kemX25519Sk,
        kemMlkem768Seed,
        sigEd25519Sk,
        sigMldsa65Seed,
    };
    return {
        publicKey: deriveIdentityPublicV2(privateKey),
        privateKey,
    };
}

export function deriveIdentityPublicV2(priv: IdentityPrivateV2): IdentityPublicV2 {
    const kemX25519Pk = x25519.getPublicKey(priv.kemX25519Sk);
    const kemMlkem = mlKem768.keygen(priv.kemMlkem768Seed);
    const sigEd25519Pk = ed25519.getPublicKey(priv.sigEd25519Sk);
    const sigMldsa = mlDsa65.keygen(priv.sigMldsa65Seed);
    return {
        kemX25519Pk,
        kemMlkem768Pk: kemMlkem.publicKey,
        sigEd25519Pk,
        sigMldsa65Pk: sigMldsa.publicKey,
    };
}

export function expandIdentityPrivateV2(priv: IdentityPrivateV2): ExpandedIdentityPrivateV2 {
    const kemMlkem = mlKem768.keygen(priv.kemMlkem768Seed);
    const sigMldsa = mlDsa65.keygen(priv.sigMldsa65Seed);
    return {
        ...priv,
        kemMlkem768Sk: kemMlkem.secretKey,
        sigMldsa65Sk: sigMldsa.secretKey,
    };
}

export function identityPublicToBytes(pub: IdentityPublicV2): Uint8Array {
    if (
        pub.kemX25519Pk.length !== KEM_X25519_PK_LEN ||
        pub.kemMlkem768Pk.length !== KEM_MLKEM768_PK_LEN ||
        pub.sigEd25519Pk.length !== SIG_ED25519_PK_LEN ||
        pub.sigMldsa65Pk.length !== SIG_MLDSA65_PK_LEN
    ) {
        throw new Error('Invalid IdentityPublicV2 component lengths');
    }
    return concatBytes(pub.kemX25519Pk, pub.kemMlkem768Pk, pub.sigEd25519Pk, pub.sigMldsa65Pk);
}

export function identityPublicFromBytes(raw: Uint8Array): IdentityPublicV2 {
    if (raw.length !== IDENTITY_PUBLIC_V2_LEN) {
        throw new Error(`Invalid IdentityPublicV2 length: ${raw.length}`);
    }
    let off = 0;
    const kemX25519Pk = raw.subarray(off, (off += KEM_X25519_PK_LEN));
    const kemMlkem768Pk = raw.subarray(off, (off += KEM_MLKEM768_PK_LEN));
    const sigEd25519Pk = raw.subarray(off, (off += SIG_ED25519_PK_LEN));
    const sigMldsa65Pk = raw.subarray(off, (off += SIG_MLDSA65_PK_LEN));
    return { kemX25519Pk, kemMlkem768Pk, sigEd25519Pk, sigMldsa65Pk };
}

export function identityPrivateToBytes(priv: IdentityPrivateV2): Uint8Array {
    if (
        priv.kemX25519Sk.length !== KEM_X25519_SK_LEN ||
        priv.kemMlkem768Seed.length !== KEM_MLKEM768_SEED_LEN ||
        priv.sigEd25519Sk.length !== SIG_ED25519_SK_LEN ||
        priv.sigMldsa65Seed.length !== SIG_MLDSA65_SEED_LEN
    ) {
        throw new Error('Invalid IdentityPrivateV2 seed lengths');
    }
    return concatBytes(
        priv.kemX25519Sk,
        priv.kemMlkem768Seed,
        priv.sigEd25519Sk,
        priv.sigMldsa65Seed
    );
}

export function identityPrivateFromBytes(raw: Uint8Array): IdentityPrivateV2 {
    if (raw.length !== IDENTITY_PRIVATE_V2_LEN) {
        throw new Error(`Invalid IdentityPrivateV2 length: ${raw.length}`);
    }
    let off = 0;
    const kemX25519Sk = raw.subarray(off, (off += KEM_X25519_SK_LEN));
    const kemMlkem768Seed = raw.subarray(off, (off += KEM_MLKEM768_SEED_LEN));
    const sigEd25519Sk = raw.subarray(off, (off += SIG_ED25519_SK_LEN));
    const sigMldsa65Seed = raw.subarray(off, (off += SIG_MLDSA65_SEED_LEN));
    return { kemX25519Sk, kemMlkem768Seed, sigEd25519Sk, sigMldsa65Seed };
}

export function fingerprintV2(pub: IdentityPublicV2): string {
    const input = concatBytes(
        utf8('SERENITY-FP-V2\0'),
        pub.kemX25519Pk,
        pub.kemMlkem768Pk,
        pub.sigEd25519Pk,
        pub.sigMldsa65Pk
    );
    return bytesToHex(sha256(input)).slice(0, 32);
}

export function pkBind(sigEd25519Pk: Uint8Array, sigMldsa65Pk: Uint8Array): Uint8Array {
    if (sigEd25519Pk.length !== SIG_ED25519_PK_LEN || sigMldsa65Pk.length !== SIG_MLDSA65_PK_LEN) {
        throw new Error('Invalid signing public key lengths for pkBind');
    }
    return sha256(concatBytes(utf8('SERENITY-ID-V2\0'), sigEd25519Pk, sigMldsa65Pk));
}

export function hybridKemEncapsulate(
    rcptPub: Pick<IdentityPublicV2, 'kemX25519Pk' | 'kemMlkem768Pk'>,
    salt16: Uint8Array,
    domainLabel: string = DEFAULT_KEM_DOMAIN_LABEL,
    ephSkOpt?: Uint8Array
): {
    kemCt: Uint8Array;
    aeadKey: Uint8Array;
    ephPk: Uint8Array;
    ssX25519: Uint8Array;
    ssMlkem: Uint8Array;
    transcriptHash: Uint8Array;
} {
    if (salt16.length !== 16) {
        throw new Error(`Invalid salt16 length: ${salt16.length}`);
    }
    const ephSk = ephSkOpt ?? new Uint8Array(crypto.randomBytes(KEM_X25519_SK_LEN));
    const ephPk = x25519.getPublicKey(ephSk);
    const ssX25519 = x25519.getSharedSecret(ephSk, rcptPub.kemX25519Pk);
    if (isAllZero(ssX25519)) {
        throw new Error('Rejected all-zero X25519 shared secret');
    }

    const { cipherText: mlkemCt, sharedSecret: ssMlkem } = mlKem768.encapsulate(rcptPub.kemMlkem768Pk);
    const kemCt = concatBytes(ephPk, mlkemCt);
    const ikm = concatBytes(ssMlkem, ssX25519);
    const transcriptHash = sha256(
        concatBytes(ephPk, rcptPub.kemX25519Pk, mlkemCt, rcptPub.kemMlkem768Pk)
    );
    const info = concatBytes(utf8(domainLabel), new Uint8Array([0x00]), transcriptHash);
    const aeadKey = hkdf(sha256, ikm, salt16, info, 32);

    return { kemCt, aeadKey, ephPk, ssX25519, ssMlkem, transcriptHash };
}

export function hybridKemDecapsulate(
    rcptPriv: Pick<IdentityPrivateV2, 'kemX25519Sk' | 'kemMlkem768Seed'>,
    rcptPub: Pick<IdentityPublicV2, 'kemX25519Pk' | 'kemMlkem768Pk'>,
    kemCt: Uint8Array,
    salt16: Uint8Array,
    domainLabel: string = DEFAULT_KEM_DOMAIN_LABEL
): {
    aeadKey: Uint8Array;
    ssX25519: Uint8Array;
    ssMlkem: Uint8Array;
    transcriptHash: Uint8Array;
} {
    if (kemCt.length !== KEM_CT_V2_LEN) {
        throw new Error(`Invalid kem_ct length: ${kemCt.length}`);
    }
    if (salt16.length !== 16) {
        throw new Error(`Invalid salt16 length: ${salt16.length}`);
    }
    const ephPk = kemCt.subarray(0, KEM_X25519_PK_LEN);
    const mlkemCt = kemCt.subarray(KEM_X25519_PK_LEN, KEM_CT_V2_LEN);

    const ssX25519 = x25519.getSharedSecret(rcptPriv.kemX25519Sk, ephPk);
    if (isAllZero(ssX25519)) {
        throw new Error('Rejected all-zero X25519 shared secret');
    }

    const mlkemSk = mlKem768.keygen(rcptPriv.kemMlkem768Seed).secretKey;
    const ssMlkem = mlKem768.decapsulate(mlkemCt, mlkemSk);

    const ikm = concatBytes(ssMlkem, ssX25519);
    const transcriptHash = sha256(
        concatBytes(ephPk, rcptPub.kemX25519Pk, mlkemCt, rcptPub.kemMlkem768Pk)
    );
    const info = concatBytes(utf8(domainLabel), new Uint8Array([0x00]), transcriptHash);
    const aeadKey = hkdf(sha256, ikm, salt16, info, 32);

    return { aeadKey, ssX25519, ssMlkem, transcriptHash };
}

function buildHybridSigMessage(
    ctx: string,
    sigEd25519Pk: Uint8Array,
    sigMldsa65Pk: Uint8Array,
    payload: Uint8Array
): { mHybrid: Uint8Array; ctxBytes: Uint8Array } {
    const ctxBytes = utf8(ctx);
    if (ctxBytes.length < 1 || ctxBytes.length > 255) {
        throw new Error(`Invalid signature context length: ${ctxBytes.length}`);
    }
    const bind = pkBind(sigEd25519Pk, sigMldsa65Pk);
    const payloadHash = sha256(payload);
    const mHybrid = concatBytes(
        utf8('SERENITY-HYBRID-SIG-V2\0'),
        new Uint8Array([ctxBytes.length]),
        ctxBytes,
        bind,
        payloadHash
    );
    return { mHybrid, ctxBytes };
}

export function hybridSign(
    priv: Pick<IdentityPrivateV2, 'sigEd25519Sk' | 'sigMldsa65Seed'>,
    pub: Pick<IdentityPublicV2, 'sigEd25519Pk' | 'sigMldsa65Pk'>,
    ctx: SigContextV2 | string,
    payload: Uint8Array,
    opts?: { deterministic?: boolean }
): Uint8Array {
    const { mHybrid, ctxBytes } = buildHybridSigMessage(
        ctx,
        pub.sigEd25519Pk,
        pub.sigMldsa65Pk,
        payload
    );
    const edSig = ed25519.sign(mHybrid, priv.sigEd25519Sk);
    const mldsaSk = mlDsa65.keygen(priv.sigMldsa65Seed).secretKey;
    const mlSig = mlDsa65.sign(mHybrid, mldsaSk, {
        context: ctxBytes,
        ...(opts?.deterministic ? { extraEntropy: false } : {}),
    });
    return concatBytes(edSig, mlSig);
}

export function hybridVerify(
    pub: Pick<IdentityPublicV2, 'sigEd25519Pk' | 'sigMldsa65Pk'>,
    ctx: SigContextV2 | string,
    payload: Uint8Array,
    sigV2: Uint8Array
): boolean {
    if (sigV2.length !== SIG_V2_LEN) {
        return false;
    }
    try {
        const { mHybrid, ctxBytes } = buildHybridSigMessage(
            ctx,
            pub.sigEd25519Pk,
            pub.sigMldsa65Pk,
            payload
        );
        const edSig = sigV2.subarray(0, SIG_ED25519_SIG_LEN);
        const mlSig = sigV2.subarray(SIG_ED25519_SIG_LEN, SIG_V2_LEN);
        const edOk = ed25519.verify(edSig, mHybrid, pub.sigEd25519Pk);
        if (!edOk) {
            return false;
        }
        return mlDsa65.verify(mlSig, mHybrid, pub.sigMldsa65Pk, { context: ctxBytes });
    } catch {
        return false;
    }
}

export function deriveArgon2idKey(
    password: string | Uint8Array,
    salt: Uint8Array,
    params: Argon2idParams = {}
): Uint8Array {
    const mKib = params.mKib ?? ARGON2ID_DESKTOP_PROFILE.mKib;
    const t = params.t ?? ARGON2ID_DESKTOP_PROFILE.t;
    const p = params.p ?? ARGON2ID_DESKTOP_PROFILE.p;
    const dkLen = params.dkLen ?? 32;

    if (
        mKib < ARGON2ID_MIN_M_KIB ||
        t < ARGON2ID_MIN_T ||
        p < ARGON2ID_MIN_P ||
        salt.length < ARGON2ID_MIN_SALT_LEN
    ) {
        throw new Error(
            `Argon2id parameters below security floor: m_kib=${mKib}, t=${t}, p=${p}, saltLen=${salt.length}`
        );
    }

    const pwBytes = typeof password === 'string' ? utf8(password) : password;
    return argon2id(pwBytes, salt, { m: mKib, t, p, dkLen });
}

export function computeVaultVerifierV2(derivedKey: Uint8Array): string {
    return bytesToHex(hmac(sha256, derivedKey, utf8('SERENITY_VAULT_VERIFIER_V2')));
}

const ENCZ_MAGIC = utf8('SERENITY_ENCZ_V2'); // 16B

export function enczV2Encrypt(
    key32: Uint8Array,
    plaintext: Uint8Array,
    contextId: string,
    compress = true,
    nonce12Opt?: Uint8Array
): Uint8Array {
    const flags = compress ? 0x01 : 0x00;
    const nonce = nonce12Opt ?? new Uint8Array(crypto.randomBytes(12));
    const body = compress ? new Uint8Array(zlib.deflateSync(plaintext)) : plaintext;
    const header = concatBytes(ENCZ_MAGIC, new Uint8Array([flags]), nonce);
    const aad = concatBytes(ENCZ_MAGIC, new Uint8Array([flags]), utf8(contextId));
    const ct = aes256GcmEncrypt(key32, nonce, body, aad);
    return concatBytes(header, ct);
}

export function enczV2Decrypt(key32: Uint8Array, blob: Uint8Array, contextId: string): Uint8Array {
    if (blob.length < 16 + 1 + 12 + 16) {
        throw new Error('ENCZ v2 blob too short');
    }
    const magic = blob.subarray(0, 16);
    if (!crypto.timingSafeEqual(magic, ENCZ_MAGIC)) {
        throw new Error('Invalid ENCZ v2 magic');
    }
    const flags = blob[16];
    if ((flags & ~0x01) !== 0) {
        throw new Error(`Unknown ENCZ v2 flag bits: 0x${flags.toString(16)}`);
    }
    const nonce = blob.subarray(17, 29);
    const ctWithTag = blob.subarray(29);
    const aad = concatBytes(ENCZ_MAGIC, new Uint8Array([flags]), utf8(contextId));
    const dec = aes256GcmDecrypt(key32, nonce, ctWithTag, aad);
    if ((flags & 0x01) !== 0) {
        return new Uint8Array(zlib.inflateSync(dec));
    }
    return dec;
}

const SMP_V2_MAGIC = utf8('SERENITY_SMP_V2\0'); // 16B

export function smpV2EncryptPassphrase(
    innerEnvelope: unknown,
    password: string,
    params: Argon2idParams = {},
    opts?: { salt16?: Uint8Array; nonce12?: Uint8Array }
): string {
    const mKib = params.mKib ?? ARGON2ID_DESKTOP_PROFILE.mKib;
    const t = params.t ?? ARGON2ID_DESKTOP_PROFILE.t;
    const p = params.p ?? ARGON2ID_DESKTOP_PROFILE.p;
    const salt = opts?.salt16 ?? new Uint8Array(crypto.randomBytes(16));
    const nonce = opts?.nonce12 ?? new Uint8Array(crypto.randomBytes(12));

    const key = deriveArgon2idKey(password, salt, { mKib, t, p, dkLen: 32 });
    const header = concatBytes(
        SMP_V2_MAGIC,
        new Uint8Array([0x11]),
        uint32Be(mKib),
        uint16Be(t),
        new Uint8Array([p]),
        salt
    );
    const aad = header.subarray(0, 40);
    const compressed = new Uint8Array(zlib.deflateSync(utf8(canonicalJson(innerEnvelope))));
    const ct = aes256GcmEncrypt(key, nonce, compressed, aad);
    return b64uEncode(concatBytes(header, nonce, ct));
}

export function smpV2EncryptKem(
    innerEnvelope: unknown,
    recipientPub: Pick<IdentityPublicV2, 'kemX25519Pk' | 'kemMlkem768Pk'>,
    opts?: { salt16?: Uint8Array; nonce12?: Uint8Array; ephSk?: Uint8Array }
): string {
    const salt = opts?.salt16 ?? new Uint8Array(crypto.randomBytes(16));
    const nonce = opts?.nonce12 ?? new Uint8Array(crypto.randomBytes(12));
    const { kemCt, aeadKey } = hybridKemEncapsulate(
        recipientPub,
        salt,
        DEFAULT_KEM_DOMAIN_LABEL,
        opts?.ephSk
    );
    const header = concatBytes(SMP_V2_MAGIC, new Uint8Array([0x12]), kemCt, salt);
    const aad = header.subarray(0, 1153);
    const compressed = new Uint8Array(zlib.deflateSync(utf8(canonicalJson(innerEnvelope))));
    const ct = aes256GcmEncrypt(aeadKey, nonce, compressed, aad);
    return b64uEncode(concatBytes(header, nonce, ct));
}

export function smpV2Decrypt<T = Record<string, unknown>>(
    b64uPacket: string,
    credentials: {
        password?: string;
        recipientPriv?: Pick<IdentityPrivateV2, 'kemX25519Sk' | 'kemMlkem768Seed'>;
        recipientPub?: Pick<IdentityPublicV2, 'kemX25519Pk' | 'kemMlkem768Pk'>;
    }
): T {
    const raw = b64uDecode(b64uPacket);
    if (raw.length < 17) {
        throw new Error('SMP v2 packet too short');
    }
    if (!crypto.timingSafeEqual(raw.subarray(0, 16), SMP_V2_MAGIC)) {
        throw new Error('Invalid SMP v2 magic');
    }
    const mode = raw[16];
    let key: Uint8Array;
    let headerLen: number;

    if (mode === 0x11) {
        headerLen = 40;
        if (raw.length < headerLen + 12 + 16) {
            throw new Error('SMP v2 mode 0x11 packet too short');
        }
        if (credentials.password === undefined) {
            throw new Error('Password required for SMP v2 mode 0x11');
        }
        const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
        const mKib = view.getUint32(17, false);
        const t = view.getUint16(21, false);
        const p = raw[23];
        const salt = raw.subarray(24, 40);
        key = deriveArgon2idKey(credentials.password, salt, { mKib, t, p, dkLen: 32 });
    } else if (mode === 0x12) {
        headerLen = 1153;
        if (raw.length < headerLen + 12 + 16) {
            throw new Error('SMP v2 mode 0x12 packet too short');
        }
        if (!credentials.recipientPriv || !credentials.recipientPub) {
            throw new Error('Recipient keys required for SMP v2 mode 0x12');
        }
        const kemCt = raw.subarray(17, 1137);
        const salt = raw.subarray(1137, 1153);
        key = hybridKemDecapsulate(
            credentials.recipientPriv,
            credentials.recipientPub,
            kemCt,
            salt,
            DEFAULT_KEM_DOMAIN_LABEL
        ).aeadKey;
    } else {
        throw new Error(`Unsupported SMP v2 mode: 0x${mode.toString(16)}`);
    }

    const aad = raw.subarray(0, headerLen);
    const nonce = raw.subarray(headerLen, headerLen + 12);
    const ctWithTag = raw.subarray(headerLen + 12);
    const dec = aes256GcmDecrypt(key, nonce, ctWithTag, aad);
    const jsonText = textDecoder.decode(zlib.inflateSync(dec));
    return JSON.parse(jsonText) as T;
}

export function jsonV2Seal(
    plaintext: Uint8Array,
    recipientPub: IdentityPublicV2,
    senderPriv: IdentityPrivateV2,
    senderPub: IdentityPublicV2,
    aadCtx: string,
    opts?: { salt16?: Uint8Array; nonce12?: Uint8Array; ephSk?: Uint8Array }
): SerenityJsonV2 {
    const kid = fingerprintV2(recipientPub);
    const senderKid = fingerprintV2(senderPub);
    const salt = opts?.salt16 ?? new Uint8Array(crypto.randomBytes(16));
    const nonce = opts?.nonce12 ?? new Uint8Array(crypto.randomBytes(12));
    const { kemCt, aeadKey } = hybridKemEncapsulate(
        recipientPub,
        salt,
        DEFAULT_KEM_DOMAIN_LABEL,
        opts?.ephSk
    );
    const aad = concatBytes(
        utf8('SERENITY-JSON-V2\0'),
        utf8(kid),
        new Uint8Array([0x00]),
        utf8(aadCtx),
        new Uint8Array([0x00]),
        salt,
        kemCt
    );
    const ct = aes256GcmEncrypt(aeadKey, nonce, plaintext, aad);
    const envBody = {
        v: 2 as const,
        alg: 'X25519-MLKEM768-HKDFSHA256-AES256GCM' as const,
        kid,
        salt: b64uEncode(salt),
        kem_ct: b64uEncode(kemCt),
        nonce: b64uEncode(nonce),
        aad_ctx: aadCtx,
        ct: b64uEncode(ct),
    };
    const sigVal = hybridSign(
        senderPriv,
        senderPub,
        'SERENITY-SIG-V2-ENVELOPE',
        utf8(canonicalJson(envBody))
    );

    return {
        ...envBody,
        sig: {
            alg: 'Ed25519-MLDSA65',
            kid: senderKid,
            ctx: 'SERENITY-SIG-V2-ENVELOPE',
            val: b64uEncode(sigVal),
        },
    };
}

export function jsonV2Open(
    envelope: SerenityJsonV2,
    recipientPriv: IdentityPrivateV2,
    recipientPub: IdentityPublicV2,
    senderPub: IdentityPublicV2
): Uint8Array {
    if (envelope.v !== 2 || envelope.alg !== 'X25519-MLKEM768-HKDFSHA256-AES256GCM') {
        throw new Error('Unsupported SERENITY_JSON_V2 version or algorithm');
    }
    if (envelope.kid !== fingerprintV2(recipientPub)) {
        throw new Error('SERENITY_JSON_V2 recipient kid mismatch');
    }
    if (
        envelope.sig?.alg !== 'Ed25519-MLDSA65' ||
        envelope.sig?.ctx !== 'SERENITY-SIG-V2-ENVELOPE'
    ) {
        throw new Error('Unsupported SERENITY_JSON_V2 signature metadata');
    }
    if (envelope.sig.kid !== fingerprintV2(senderPub)) {
        throw new Error('SERENITY_JSON_V2 sender kid mismatch');
    }
    const { sig: _sig, ...envNoSig } = envelope;
    const sigVal = b64uDecode(envelope.sig.val);
    const sigOk = hybridVerify(
        senderPub,
        'SERENITY-SIG-V2-ENVELOPE',
        utf8(canonicalJson(envNoSig)),
        sigVal
    );
    if (!sigOk) {
        throw new Error('SERENITY_JSON_V2 hybrid signature verification failed');
    }

    const salt = b64uDecode(envelope.salt);
    const kemCt = b64uDecode(envelope.kem_ct);
    const nonce = b64uDecode(envelope.nonce);
    const ct = b64uDecode(envelope.ct);

    const { aeadKey } = hybridKemDecapsulate(
        recipientPriv,
        recipientPub,
        kemCt,
        salt,
        DEFAULT_KEM_DOMAIN_LABEL
    );
    const aad = concatBytes(
        utf8('SERENITY-JSON-V2\0'),
        utf8(envelope.kid),
        new Uint8Array([0x00]),
        utf8(envelope.aad_ctx),
        new Uint8Array([0x00]),
        salt,
        kemCt
    );
    return aes256GcmDecrypt(aeadKey, nonce, ct, aad);
}

const SECRET_V2_PREFIX = 'pqc_v2:';
const SECRET_V2_AAD_MAGIC = utf8('SERENITY_SECRET_V2');

export function secretV2Encrypt(
    plaintext: Uint8Array | string,
    fieldCtx: string,
    keyMaterial: Uint8Array | string,
    kdfId: 0x01 | 0x02 = 0x02,
    opts?: { salt16?: Uint8Array; nonce12?: Uint8Array; argon2idParams?: Argon2idParams }
): string {
    const pt = typeof plaintext === 'string' ? utf8(plaintext) : plaintext;
    const salt = opts?.salt16 ?? new Uint8Array(crypto.randomBytes(16));
    const nonce = opts?.nonce12 ?? new Uint8Array(crypto.randomBytes(12));

    let key: Uint8Array;
    if (kdfId === 0x02) {
        const masterKey = typeof keyMaterial === 'string' ? utf8(keyMaterial) : keyMaterial;
        key = hkdf(
            sha256,
            masterKey,
            salt,
            concatBytes(utf8('SERENITY_SECRET_V2\0'), utf8(fieldCtx)),
            32
        );
    } else if (kdfId === 0x01) {
        key = deriveArgon2idKey(keyMaterial, salt, opts?.argon2idParams);
    } else {
        throw new Error(`Unsupported secretV2 kdf_id: ${kdfId}`);
    }

    const prefixBytes = new Uint8Array([0x02, kdfId]);
    const aad = concatBytes(SECRET_V2_AAD_MAGIC, prefixBytes, salt, utf8(fieldCtx));
    const ct = aes256GcmEncrypt(key, nonce, pt, aad);
    return SECRET_V2_PREFIX + b64uEncode(concatBytes(prefixBytes, salt, nonce, ct));
}

export function secretV2Decrypt(
    sealed: string,
    fieldCtx: string,
    keyMaterial: Uint8Array | string,
    argon2idParams?: Argon2idParams
): Uint8Array {
    if (!sealed.startsWith(SECRET_V2_PREFIX)) {
        throw new Error('Rejected non-pqc_v2 secret string');
    }
    const raw = b64uDecode(sealed.slice(SECRET_V2_PREFIX.length));
    if (raw.length < 2 + 16 + 12 + 16) {
        throw new Error('pqc_v2 secret payload too short');
    }
    const version = raw[0];
    const kdfId = raw[1];
    if (version !== 0x02) {
        throw new Error(`Unsupported pqc_v2 secret version: ${version}`);
    }
    const salt = raw.subarray(2, 18);
    const nonce = raw.subarray(18, 30);
    const ctWithTag = raw.subarray(30);

    let key: Uint8Array;
    if (kdfId === 0x02) {
        const masterKey = typeof keyMaterial === 'string' ? utf8(keyMaterial) : keyMaterial;
        key = hkdf(
            sha256,
            masterKey,
            salt,
            concatBytes(utf8('SERENITY_SECRET_V2\0'), utf8(fieldCtx)),
            32
        );
    } else if (kdfId === 0x01) {
        key = deriveArgon2idKey(keyMaterial, salt, argon2idParams);
    } else {
        throw new Error(`Unsupported pqc_v2 kdf_id: ${kdfId}`);
    }

    const aad = concatBytes(SECRET_V2_AAD_MAGIC, new Uint8Array([version, kdfId]), salt, utf8(fieldCtx));
    return aes256GcmDecrypt(key, nonce, ctWithTag, aad);
}

export function bridgeDeriveSessionKeys(
    ssEphMlkem: Uint8Array,
    ssEphX25519: Uint8Array,
    ssStaticMlkem: Uint8Array,
    ssStaticX25519: Uint8Array,
    clientNonce32: Uint8Array,
    serverNonce32: Uint8Array,
    transcriptHash32: Uint8Array
): BridgeSessionKeysV2 {
    if (
        ssEphMlkem.length !== 32 ||
        ssEphX25519.length !== 32 ||
        ssStaticMlkem.length !== 32 ||
        ssStaticX25519.length !== 32 ||
        clientNonce32.length !== 32 ||
        serverNonce32.length !== 32 ||
        transcriptHash32.length !== 32
    ) {
        throw new Error('Invalid input length for bridgeDeriveSessionKeys');
    }
    const ikm = concatBytes(ssEphMlkem, ssEphX25519, ssStaticMlkem, ssStaticX25519);
    const salt = concatBytes(clientNonce32, serverNonce32);
    const info = concatBytes(utf8('SERENITY-PQC-V2-BRIDGE-SESSION\0'), transcriptHash32);
    const okm = hkdf(sha256, ikm, salt, info, 104);

    return {
        c2sKey: okm.subarray(0, 32),
        s2cKey: okm.subarray(32, 64),
        c2sIvPrefix: okm.subarray(64, 68),
        s2cIvPrefix: okm.subarray(68, 72),
        authKey: okm.subarray(72, 104),
    };
}

export function bridgeEncryptFrame(
    keys: BridgeSessionKeysV2,
    dir: 'C2S' | 'S2C',
    sid: string,
    seq: number,
    plaintext: Uint8Array
): BridgeFrameV2 {
    const key = dir === 'C2S' ? keys.c2sKey : keys.s2cKey;
    const ivPrefix = dir === 'C2S' ? keys.c2sIvPrefix : keys.s2cIvPrefix;
    const seqBytes = uint64Be(seq);
    const nonce = concatBytes(ivPrefix, seqBytes);
    const aad = concatBytes(
        utf8('SERENITY-BRIDGE-V2\0'),
        utf8(dir),
        utf8(sid),
        new Uint8Array([0x00]),
        seqBytes
    );
    const ct = aes256GcmEncrypt(key, nonce, plaintext, aad);
    return {
        v: 2,
        sid,
        seq,
        ct: b64uEncode(ct),
    };
}

export function bridgeDecryptFrame(
    keys: BridgeSessionKeysV2,
    dir: 'C2S' | 'S2C',
    frame: BridgeFrameV2
): Uint8Array {
    if (frame.v !== 2) {
        throw new Error(`Unsupported bridge frame version: ${frame.v}`);
    }
    const key = dir === 'C2S' ? keys.c2sKey : keys.s2cKey;
    const ivPrefix = dir === 'C2S' ? keys.c2sIvPrefix : keys.s2cIvPrefix;
    const seqBytes = uint64Be(frame.seq);
    const nonce = concatBytes(ivPrefix, seqBytes);
    const aad = concatBytes(
        utf8('SERENITY-BRIDGE-V2\0'),
        utf8(dir),
        utf8(frame.sid),
        new Uint8Array([0x00]),
        seqBytes
    );
    return aes256GcmDecrypt(key, nonce, b64uDecode(frame.ct), aad);
}

export function signHttpRequestV2(
    priv: Pick<IdentityPrivateV2, 'sigEd25519Sk' | 'sigMldsa65Seed'>,
    pub: IdentityPublicV2,
    method: string,
    path: string,
    bodyBytes: Uint8Array = new Uint8Array(0),
    opts?: { timestamp?: number; nonce?: string }
): HttpAuthHeadersV2 {
    const timestamp = opts?.timestamp ?? Math.floor(Date.now() / 1000);
    const nonce = opts?.nonce ?? b64uEncode(new Uint8Array(crypto.randomBytes(16)));
    const bodyHashHex = bytesToHex(sha256(bodyBytes));
    const canonicalMsg = `${method.toUpperCase()}\n${path}\n${timestamp}\n${nonce}\n${bodyHashHex}`;
    const sigV2 = hybridSign(priv, pub, 'SERENITY-SIG-V2-AUTH', utf8(canonicalMsg));

    return {
        'X-PQC-Sig-V2': b64uEncode(sigV2),
        'X-PQC-Key-ID': fingerprintV2(pub),
        'X-PQC-Timestamp': String(timestamp),
        'X-PQC-Nonce': nonce,
    };
}

export function verifyHttpRequestV2(
    pub: IdentityPublicV2,
    method: string,
    path: string,
    bodyBytes: Uint8Array,
    headers: Record<string, string | undefined>,
    nowSec: number = Math.floor(Date.now() / 1000),
    maxSkewSec = 30
): boolean {
    const sigB64u = headers['X-PQC-Sig-V2'] ?? headers['x-pqc-sig-v2'];
    const keyId = headers['X-PQC-Key-ID'] ?? headers['x-pqc-key-id'];
    const tsStr = headers['X-PQC-Timestamp'] ?? headers['x-pqc-timestamp'];
    const nonce = headers['X-PQC-Nonce'] ?? headers['x-pqc-nonce'];

    if (!sigB64u || !keyId || !tsStr || !nonce) {
        return false;
    }
    if (keyId !== fingerprintV2(pub)) {
        return false;
    }
    const ts = Number(tsStr);
    if (!Number.isInteger(ts) || Math.abs(nowSec - ts) > maxSkewSec) {
        return false;
    }
    const bodyHashHex = bytesToHex(sha256(bodyBytes));
    const canonicalMsg = `${method.toUpperCase()}\n${path}\n${ts}\n${nonce}\n${bodyHashHex}`;
    try {
        const sigV2 = b64uDecode(sigB64u);
        return hybridVerify(pub, 'SERENITY-SIG-V2-AUTH', utf8(canonicalMsg), sigV2);
    } catch {
        return false;
    }
}
