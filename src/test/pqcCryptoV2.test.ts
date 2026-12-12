import * as assert from 'node:assert/strict';
import * as fs from 'node:fs';
import {
    b64uDecode,
    b64uEncode,
    bridgeDecryptFrame,
    bridgeDeriveSessionKeys,
    bridgeEncryptFrame,
    bytesToHex,
    canonicalJson,
    computeVaultVerifierV2,
    concatBytes,
    deriveArgon2idKey,
    deriveIdentityPublicV2,
    enczV2Decrypt,
    enczV2Encrypt,
    fingerprintV2,
    hexToBytes,
    hybridKemDecapsulate,
    hybridKemEncapsulate,
    hybridSign,
    hybridVerify,
    IDENTITY_PRIVATE_V2_LEN,
    IDENTITY_PUBLIC_V2_LEN,
    IdentityPrivateV2,
    identityPrivateFromBytes,
    identityPrivateToBytes,
    IdentityPublicV2,
    identityPublicFromBytes,
    identityPublicToBytes,
    jsonV2Open,
    jsonV2Seal,
    pkBind,
    secretV2Decrypt,
    secretV2Encrypt,
    SerenityJsonV2,
    sha256,
    signHttpRequestV2,
    smpV2Decrypt,
    smpV2EncryptKem,
    smpV2EncryptPassphrase,
    utf8,
    verifyHttpRequestV2,
} from '../crypto/pqcCrypto.js';

// Repo-local test vectors (jest runs from the repository root); override with PQC_VECTORS_PATH.
const DEFAULT_VECTORS_PATH = 'Docs/pqc_test_vectors.json';

interface VectorIdentity {
    fp_v2: string;
    pk_bind_hex: string;
    public_b64u: {
        kem_x25519_pk: string;
        kem_mlkem768_pk: string;
        sig_ed25519_pk: string;
        sig_mldsa65_pk: string;
    };
    private_seeds_hex: {
        kem_x25519_sk: string;
        kem_mlkem768_seed: string;
        sig_ed25519_sk: string;
        sig_mldsa65_seed: string;
    };
}

function loadVectors(): any {
    const p = process.env.PQC_VECTORS_PATH || DEFAULT_VECTORS_PATH;
    return JSON.parse(fs.readFileSync(p, 'utf8'));
}

function toPub(v: VectorIdentity): IdentityPublicV2 {
    return {
        kemX25519Pk: b64uDecode(v.public_b64u.kem_x25519_pk),
        kemMlkem768Pk: b64uDecode(v.public_b64u.kem_mlkem768_pk),
        sigEd25519Pk: b64uDecode(v.public_b64u.sig_ed25519_pk),
        sigMldsa65Pk: b64uDecode(v.public_b64u.sig_mldsa65_pk),
    };
}

function toPriv(v: VectorIdentity): IdentityPrivateV2 {
    return {
        kemX25519Sk: hexToBytes(v.private_seeds_hex.kem_x25519_sk),
        kemMlkem768Seed: hexToBytes(v.private_seeds_hex.kem_mlkem768_seed),
        sigEd25519Sk: hexToBytes(v.private_seeds_hex.sig_ed25519_sk),
        sigMldsa65Seed: hexToBytes(v.private_seeds_hex.sig_mldsa65_seed),
    };
}

export function runAllPqcCryptoV2Tests(): { passed: number; names: string[] } {
    const vectors = loadVectors();
    const names: string[] = [];

    const run = (name: string, fn: () => void) => {
        fn();
        names.push(name);
    };

    // Group 1: Identity v2
    run('Group 1: Identity v2 key expansion, raw bytes, fp_v2, pk_bind', () => {
        for (const who of ['alice', 'bob'] as const) {
            const vec: VectorIdentity = vectors.identity_v2[who];
            const priv = toPriv(vec);
            const expectedPub = toPub(vec);
            const derivedPub = deriveIdentityPublicV2(priv);

            assert.equal(b64uEncode(derivedPub.kemX25519Pk), vec.public_b64u.kem_x25519_pk);
            assert.equal(b64uEncode(derivedPub.kemMlkem768Pk), vec.public_b64u.kem_mlkem768_pk);
            assert.equal(b64uEncode(derivedPub.sigEd25519Pk), vec.public_b64u.sig_ed25519_pk);
            assert.equal(b64uEncode(derivedPub.sigMldsa65Pk), vec.public_b64u.sig_mldsa65_pk);

            const pubRaw = identityPublicToBytes(derivedPub);
            assert.equal(pubRaw.length, IDENTITY_PUBLIC_V2_LEN);
            const pubRt = identityPublicFromBytes(pubRaw);
            assert.equal(fingerprintV2(pubRt), vec.fp_v2);

            const privRaw = identityPrivateToBytes(priv);
            assert.equal(privRaw.length, IDENTITY_PRIVATE_V2_LEN);
            const privRt = identityPrivateFromBytes(privRaw);
            assert.deepEqual(privRt, priv);

            const bindHex = bytesToHex(pkBind(expectedPub.sigEd25519Pk, expectedPub.sigMldsa65Pk));
            assert.equal(bindHex, vec.pk_bind_hex);
        }
    });

    // Group 2: Argon2id v2
    run('Group 2: Argon2id desktop & mobile KAT + security floor', () => {
        const a2 = vectors.argon2id_v2;
        for (const profileKey of ['desktop', 'mobile'] as const) {
            const p = a2[profileKey];
            const salt = b64uDecode(p.salt_b64u);
            const dk = deriveArgon2idKey(a2.password_utf8, salt, {
                mKib: p.m_kib,
                t: p.t,
                p: p.p,
                dkLen: p.len,
            });
            assert.equal(bytesToHex(dk), p.derived_key_hex);
            assert.equal(computeVaultVerifierV2(dk), p.vault_verifier_v2);
        }

        assert.throws(() => deriveArgon2idKey('pw', new Uint8Array(16), { mKib: 19455, t: 2, p: 1 }));
        assert.throws(() => deriveArgon2idKey('pw', new Uint8Array(16), { mKib: 19456, t: 1, p: 1 }));
        assert.throws(() => deriveArgon2idKey('pw', new Uint8Array(15), { mKib: 19456, t: 2, p: 1 }));
    });

    // Group 3: Hybrid KEM v2
    run('Group 3: Hybrid KEM v2 cross-runtime decapsulation + round-trip', () => {
        const bobPriv = toPriv(vectors.identity_v2.bob);
        const bobPub = toPub(vectors.identity_v2.bob);

        for (const vec of vectors.hybrid_kem_v2.vectors) {
            const kemCt = b64uDecode(vec.kem_ct_b64u);
            const salt = b64uDecode(vec.salt_b64u);
            const res = hybridKemDecapsulate(bobPriv, bobPub, kemCt, salt, vec.domain_label);
            assert.equal(bytesToHex(res.ssX25519), vec.ss_x25519_hex, `ssX25519 mismatch for ${vec.producer}`);
            assert.equal(bytesToHex(res.ssMlkem), vec.ss_mlkem_hex, `ssMlkem mismatch for ${vec.producer}`);
            assert.equal(
                bytesToHex(res.transcriptHash),
                vec.transcript_hash_hex,
                `transcriptHash mismatch for ${vec.producer}`
            );
            assert.equal(bytesToHex(res.aeadKey), vec.aead_key_hex, `aeadKey mismatch for ${vec.producer}`);
        }

        const rtSalt = new Uint8Array(16).fill(0x42);
        const enc = hybridKemEncapsulate(bobPub, rtSalt);
        const dec = hybridKemDecapsulate(bobPriv, bobPub, enc.kemCt, rtSalt);
        assert.deepEqual(dec.aeadKey, enc.aeadKey);
    });

    // Group 4: Hybrid Sig v2 (9 positive + 4 negative + round-trip)
    run('Group 4: Hybrid Sig v2 9 positive matrix + 4 negative tamper cases', () => {
        const alicePub = toPub(vectors.identity_v2.alice);
        const alicePriv = toPriv(vectors.identity_v2.alice);

        assert.equal(vectors.hybrid_sig_v2.matrix.length, 9);
        for (const vec of vectors.hybrid_sig_v2.matrix) {
            const payload = b64uDecode(vec.payload_b64u);
            const sigV2 = b64uDecode(vec.sig_v2_b64u);
            assert.equal(
                hybridVerify(alicePub, vec.ctx, payload, sigV2),
                true,
                `Expected valid sig for ${vec.producer} / ${vec.ctx}`
            );
        }

        assert.equal(vectors.hybrid_sig_v2.negative_cases.length, 4);
        for (const neg of vectors.hybrid_sig_v2.negative_cases) {
            const payload = b64uDecode(neg.payload_b64u);
            const sigV2 = b64uDecode(neg.sig_v2_b64u);
            assert.equal(
                hybridVerify(alicePub, neg.ctx, payload, sigV2),
                false,
                `Expected rejection for negative case ${neg.name}`
            );
        }

        const msg = utf8('roundtrip-hybrid-sig-test');
        const sig = hybridSign(alicePriv, alicePub, 'SERENITY-SIG-V2-AUTH', msg);
        assert.equal(hybridVerify(alicePub, 'SERENITY-SIG-V2-AUTH', msg, sig), true);
    });

    // Group 5: Envelopes v2 (ENCZ, SMP, JSON, pqc_v2_secret, Bridge Handshake & Frames)
    run('Group 5a: SERENITY_ENCZ_V2 zlib & raw KAT + round-trip', () => {
        for (const vec of vectors.envelopes_v2.serenity_encz_v2) {
            const key = hexToBytes(vec.key_hex);
            const blob = b64uDecode(vec.blob_b64u);
            const expectedPt = b64uDecode(vec.plaintext_b64u);
            const dec = enczV2Decrypt(key, blob, vec.context_id);
            assert.deepEqual(dec, expectedPt);

            const reEnc = enczV2Encrypt(key, expectedPt, vec.context_id, vec.flags === 1);
            assert.deepEqual(enczV2Decrypt(key, reEnc, vec.context_id), expectedPt);
        }
    });

    run('Group 5b: SERENITY_SMP_V2 0x11 & 0x12 KAT + round-trip', () => {
        const alicePub = toPub(vectors.identity_v2.alice);
        const bobPriv = toPriv(vectors.identity_v2.bob);
        const bobPub = toPub(vectors.identity_v2.bob);
        const smp = vectors.envelopes_v2.serenity_smp_v2;

        const dec11 = smpV2Decrypt(smp.mode_0x11_argon2id.blob_b64u, {
            password: smp.mode_0x11_argon2id.password_utf8,
        });
        assert.deepEqual(dec11, smp.inner_envelope);

        const dec12 = smpV2Decrypt(smp.mode_0x12_hybrid_kem.blob_b64u, {
            recipientPriv: bobPriv,
            recipientPub: bobPub,
        });
        assert.deepEqual(dec12, smp.inner_envelope);

        // Verify inner envelope signature
        const { sig_v2: innerSigB64u, ...unsignedInner } = smp.inner_envelope;
        const innerSigOk = hybridVerify(
            alicePub,
            'SERENITY-SIG-V2-ENVELOPE',
            utf8(canonicalJson(unsignedInner)),
            b64uDecode(innerSigB64u)
        );
        assert.equal(innerSigOk, true);

        const rt11 = smpV2EncryptPassphrase(smp.inner_envelope, 'test-pw-v2', { mKib: 19456, t: 2, p: 1 });
        assert.deepEqual(smpV2Decrypt(rt11, { password: 'test-pw-v2' }), smp.inner_envelope);

        const rt12 = smpV2EncryptKem(smp.inner_envelope, bobPub);
        assert.deepEqual(
            smpV2Decrypt(rt12, { recipientPriv: bobPriv, recipientPub: bobPub }),
            smp.inner_envelope
        );
    });

    run('Group 5c: SERENITY_JSON_V2 KAT + round-trip', () => {
        const alicePriv = toPriv(vectors.identity_v2.alice);
        const alicePub = toPub(vectors.identity_v2.alice);
        const bobPriv = toPriv(vectors.identity_v2.bob);
        const bobPub = toPub(vectors.identity_v2.bob);
        const jv2 = vectors.envelopes_v2.serenity_json_v2;

        const opened = jsonV2Open(jv2.envelope as SerenityJsonV2, bobPriv, bobPub, alicePub);
        assert.deepEqual(opened, b64uDecode(jv2.plaintext_b64u));

        const sealed = jsonV2Seal(opened, bobPub, alicePriv, alicePub, 'mail:v2');
        assert.deepEqual(jsonV2Open(sealed, bobPriv, bobPub, alicePub), opened);
    });

    run('Group 5d: pqc_v2_secret KAT + round-trip', () => {
        const sec = vectors.envelopes_v2.pqc_v2_secret;
        const masterKey = hexToBytes(sec.master_key_hex);
        const dec = secretV2Decrypt(sec.sealed, sec.field_ctx, masterKey);
        assert.deepEqual(dec, b64uDecode(sec.plaintext_b64u));

        const reSealed = secretV2Encrypt(dec, sec.field_ctx, masterKey, 0x02);
        assert.equal(reSealed.startsWith('pqc_v2:'), true);
        assert.deepEqual(secretV2Decrypt(reSealed, sec.field_ctx, masterKey), dec);
        assert.throws(() => secretV2Decrypt('pqc_v1:abc', sec.field_ctx, masterKey));
    });

    run('Group 5e: Bridge Handshake v2 + Record Framing KAT', () => {
        const alicePriv = toPriv(vectors.identity_v2.alice);
        const alicePub = toPub(vectors.identity_v2.alice);
        const bobPriv = toPriv(vectors.identity_v2.bob);
        const bobPub = toPub(vectors.identity_v2.bob);
        const bh = vectors.envelopes_v2.bridge_handshake_v2;

        const ch = bh.client_hello;
        const { client_sig: clientSigB64u, ...chUnsigned } = ch;
        assert.equal(
            hybridVerify(
                alicePub,
                'SERENITY-SIG-V2-HANDSHAKE',
                utf8(canonicalJson(chUnsigned)),
                b64uDecode(clientSigB64u)
            ),
            true
        );

        const sh = bh.server_hello;
        const th = sha256(
            concatBytes(
                utf8(canonicalJson(ch)),
                b64uDecode(sh.server_nonce),
                b64uDecode(sh.kem_ct_to_client),
                utf8(sh.session_id)
            )
        );
        assert.equal(bytesToHex(th), bh.transcript_hash_hex);
        assert.equal(
            hybridVerify(bobPub, 'SERENITY-SIG-V2-HANDSHAKE', th, b64uDecode(sh.server_sig)),
            true
        );

        // Decapsulate static KEM (to master bob) and ephemeral KEM (to client alice eph)
        const zeroSalt = new Uint8Array(16);
        const staticRes = hybridKemDecapsulate(bobPriv, bobPub, b64uDecode(ch.kem_ct_to_master), zeroSalt);
        const clientEphPriv = {
            kemX25519Sk: hexToBytes(bh.client_eph_x25519_sk_hex),
            kemMlkem768Seed: hexToBytes(bh.client_eph_mlkem768_seed_hex),
        };
        const clientEphPub = {
            kemX25519Pk: b64uDecode(ch.client_eph_x25519_pk),
            kemMlkem768Pk: b64uDecode(ch.client_eph_mlkem768_pk),
        };
        const ephRes = hybridKemDecapsulate(
            clientEphPriv,
            clientEphPub,
            b64uDecode(sh.kem_ct_to_client),
            zeroSalt
        );

        const keys = bridgeDeriveSessionKeys(
            ephRes.ssMlkem,
            ephRes.ssX25519,
            staticRes.ssMlkem,
            staticRes.ssX25519,
            b64uDecode(ch.client_nonce),
            b64uDecode(sh.server_nonce),
            th
        );
        assert.equal(bytesToHex(keys.c2sKey), bh.c2s_key_hex);
        assert.equal(bytesToHex(keys.s2cKey), bh.s2c_key_hex);
        assert.equal(bytesToHex(keys.c2sIvPrefix), bh.c2s_iv_prefix_hex);
        assert.equal(bytesToHex(keys.s2cIvPrefix), bh.s2c_iv_prefix_hex);
        assert.equal(bytesToHex(keys.authKey), bh.auth_key_hex);

        const c2sPt = bridgeDecryptFrame(keys, 'C2S', bh.c2s_frame);
        assert.deepEqual(c2sPt, b64uDecode(bh.c2s_plaintext_b64u));
        const s2cPt = bridgeDecryptFrame(keys, 'S2C', bh.s2c_frame);
        assert.deepEqual(s2cPt, b64uDecode(bh.s2c_plaintext_b64u));

        const rtFrame = bridgeEncryptFrame(keys, 'C2S', sh.session_id, 2, utf8('ping-v2'));
        assert.deepEqual(bridgeDecryptFrame(keys, 'C2S', rtFrame), utf8('ping-v2'));
        void alicePriv;
    });

    // HTTP Request Auth v2
    run('HTTP Auth v2 signHttpRequestV2 / verifyHttpRequestV2', () => {
        const alicePriv = toPriv(vectors.identity_v2.alice);
        const alicePub = toPub(vectors.identity_v2.alice);
        const body = utf8('{"prompt":"hello"}');
        const now = 1796544000;

        const headers = signHttpRequestV2(alicePriv, alicePub, 'POST', '/ask_stream', body, {
            timestamp: now,
            nonce: 'test-nonce-1',
        });
        assert.equal(
            verifyHttpRequestV2(alicePub, 'POST', '/ask_stream', body, { ...headers }, now),
            true
        );
        assert.equal(
            verifyHttpRequestV2(alicePub, 'POST', '/ask_stream', utf8('{"prompt":"tampered"}'), { ...headers }, now),
            false
        );
        assert.equal(
            verifyHttpRequestV2(alicePub, 'POST', '/other', body, { ...headers }, now),
            false
        );
        assert.equal(
            verifyHttpRequestV2(alicePub, 'POST', '/ask_stream', body, { ...headers }, now + 31),
            false
        );
        assert.equal(
            verifyHttpRequestV2(
                alicePub,
                'POST',
                '/ask_stream',
                body,
                { ...headers, 'X-PQC-Key-ID': '0'.repeat(32) },
                now
            ),
            false
        );
    });

    return { passed: names.length, names };
}

// Mocha integration when run under @vscode/test-cli, or standalone Node execution
declare const suite: ((name: string, fn: () => void) => void) | undefined;
declare const test: ((name: string, fn: () => void) => void) | undefined;

if (typeof suite === 'function' && typeof test === 'function') {
    suite('PQC Crypto v2 Test Vectors', () => {
        test('passes all 5 normative vector groups, 4 negative tamper cases, and HTTP Auth v2', () => {
            const res = runAllPqcCryptoV2Tests();
            assert.equal(res.passed, 10);
        });
    });
} else {
    const res = runAllPqcCryptoV2Tests();
    for (const n of res.names) {
        console.log(`PASS: ${n}`);
    }
    console.log(`ALL ${res.passed}/${res.passed} PQC Crypto v2 test suites passed.`);
}
