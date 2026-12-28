"""Comprehensive PQC v2 test suite for SerenityDev Python backend."""

import asyncio
import hashlib
import json
import os
import sqlite3
import tempfile
import time

import pytest
from fastapi.testclient import TestClient

from serenity_core import state
from serenity_core.security import pqc_crypto
from serenity_core.security.vault import (
    LOCAL_API_KEY,
    SerenityKeyVault,
    SessionRotationManager,
    get_expected_mcp_token,
    load_or_create_server_identity,
)
from serenity_core.tools.approval import global_approval_broker
from serenity_core.tools.dynamic_tools import DynamicToolRegistry
from serenity_core.tools.semantic_vault import SemanticVault


def _load_vectors():
    vec_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "Docs",
        "pqc_test_vectors.json",
    )
    with open(vec_path, "r", encoding="utf-8") as fp:
        return json.load(fp)


def test_pqc_test_vectors_100_percent():
    tv = _load_vectors()

    # 1. Identity v2
    identities = {}
    for name in ("alice", "bob"):
        entry = tv["identity_v2"][name]
        seeds = entry["private_seeds_hex"]
        priv = pqc_crypto.IdentityPrivateV2(
            kem_x25519_sk=bytes.fromhex(seeds["kem_x25519_sk"]),
            kem_mlkem768_seed=bytes.fromhex(seeds["kem_mlkem768_seed"]),
            sig_ed25519_sk=bytes.fromhex(seeds["sig_ed25519_sk"]),
            sig_mldsa65_seed=bytes.fromhex(seeds["sig_mldsa65_seed"]),
        )
        pub = priv.public_identity()
        assert pub.fingerprint() == entry["fp_v2"]
        assert pub.pk_bind().hex() == entry["pk_bind_hex"]
        assert pub.to_dict() == entry["public_b64u"]
        identities[name] = (priv, pub)

    # 2. Argon2id v2
    pw = tv["argon2id_v2"]["password_utf8"]
    for prof_name in ("desktop", "mobile"):
        prof = tv["argon2id_v2"][prof_name]
        salt = pqc_crypto.b64u_decode(prof["salt_b64u"])
        dk = pqc_crypto.derive_argon2id_key(
            pw, salt, m_kib=prof["m_kib"], t=prof["t"], p=prof["p"]
        )
        assert dk.hex() == prof["derived_key_hex"]
        assert pqc_crypto.compute_vault_verifier_v2(dk) == prof["vault_verifier_v2"]

    # 3. Hybrid KEM v2 (python-cryptography, node-noble, java-bouncycastle)
    bob_priv, bob_pub = identities["bob"]
    for vec in tv["hybrid_kem_v2"]["vectors"]:
        kem_ct = pqc_crypto.b64u_decode(vec["kem_ct_b64u"])
        salt = pqc_crypto.b64u_decode(vec["salt_b64u"])
        domain_label = vec["domain_label"].encode("ascii")
        aead_key = pqc_crypto.hybrid_kem_decapsulate(
            kem_ct, bob_priv, salt, domain_label=domain_label
        )
        assert aead_key.hex() == vec["aead_key_hex"]

    # 4. Hybrid Sig v2 (matrix + negative cases)
    alice_priv, alice_pub = identities["alice"]
    for vec in tv["hybrid_sig_v2"]["matrix"]:
        payload = pqc_crypto.b64u_decode(vec["payload_b64u"])
        sig_v2 = pqc_crypto.b64u_decode(vec["sig_v2_b64u"])
        assert pqc_crypto.hybrid_verify(alice_pub, vec["ctx"], payload, sig_v2) is True

    for neg in tv["hybrid_sig_v2"]["negative_cases"]:
        payload = pqc_crypto.b64u_decode(neg["payload_b64u"])
        sig_v2 = pqc_crypto.b64u_decode(neg["sig_v2_b64u"])
        assert pqc_crypto.hybrid_verify(alice_pub, neg["ctx"], payload, sig_v2) is False

    # 5. Envelopes v2: ENCZ, SMP, JSON, pqc_v2_secret, Bridge Handshake
    envs = tv["envelopes_v2"]
    for encz in envs["serenity_encz_v2"]:
        key = bytes.fromhex(encz["key_hex"])
        blob = pqc_crypto.b64u_decode(encz["blob_b64u"])
        pt = pqc_crypto.encz_v2_decrypt(blob, key, encz["context_id"])
        assert pt == pqc_crypto.b64u_decode(encz["plaintext_b64u"])

    smp = envs["serenity_smp_v2"]
    inner_expected = smp["inner_envelope"]
    inner_0x11 = pqc_crypto.smp_v2_decrypt(
        smp["mode_0x11_argon2id"]["blob_b64u"],
        passphrase=smp["mode_0x11_argon2id"]["password_utf8"],
    )
    assert inner_0x11 == inner_expected

    inner_0x12 = pqc_crypto.smp_v2_decrypt(
        smp["mode_0x12_hybrid_kem"]["blob_b64u"], own_priv=bob_priv
    )
    assert inner_0x12 == inner_expected

    sig_v2_inner = pqc_crypto.b64u_decode(inner_expected["sig_v2"])
    inner_body = {k: v for k, v in inner_expected.items() if k != "sig_v2"}
    assert pqc_crypto.hybrid_verify(
        alice_pub, pqc_crypto.CTX_ENVELOPE, pqc_crypto.canonical_json(inner_body), sig_v2_inner
    )

    j_vec = envs["serenity_json_v2"]
    j_pt = pqc_crypto.json_v2_open(j_vec["envelope"], bob_priv, alice_pub)
    assert j_pt == pqc_crypto.b64u_decode(j_vec["plaintext_b64u"])

    s_vec = envs["pqc_v2_secret"]
    s_pt = pqc_crypto.secret_v2_decrypt(
        s_vec["sealed"],
        bytes.fromhex(s_vec["master_key_hex"]),
        field_ctx=s_vec["field_ctx"],
    )
    assert s_pt == pqc_crypto.b64u_decode(s_vec["plaintext_b64u"])

    bh = envs["bridge_handshake_v2"]
    ch = bh["client_hello"]
    ch_no_sig = {k: v for k, v in ch.items() if k != "client_sig"}
    assert pqc_crypto.hybrid_verify(
        alice_pub,
        pqc_crypto.CTX_HANDSHAKE,
        pqc_crypto.canonical_json(ch_no_sig),
        pqc_crypto.b64u_decode(ch["client_sig"]),
    )


def test_pqc_v1_to_v2_reseal_and_session_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "cache_dir", str(tmp_path))

    # Create a legacy pqc_v1 blob using SHAKE-256 XOR fallback
    entropy = SerenityKeyVault.get_machine_entropy()
    nonce = os.urandom(12)
    secret_plain = "sk-legacy-pqc-v1-secret-1234"
    ks = hashlib.shake_256(entropy + nonce).digest(len(secret_plain.encode("utf-8")))
    ct_xor = bytes(b ^ k for b, k in zip(secret_plain.encode("utf-8"), ks))
    v1_blob = f"pqc_v1:{(nonce + ct_xor).hex()}"

    assert SerenityKeyVault.unlock(v1_blob) == secret_plain
    assert SerenityKeyVault.needs_reseal(v1_blob) is True

    v2_blob = SerenityKeyVault.reseal(v1_blob)
    assert v2_blob.startswith("pqc_v2:")
    assert SerenityKeyVault.needs_reseal(v2_blob) is False
    assert SerenityKeyVault.unlock(v2_blob) == secret_plain
    assert os.path.isfile(os.path.join(str(tmp_path), ".serenity_dev_master.dpapi"))

    # Session rotation generates a fresh 32B per-epoch key wrapped under DPAPI master key
    r1 = SessionRotationManager.rotate(store_and_resume=True)
    r2 = SessionRotationManager.rotate(store_and_resume=True)
    assert r2["epoch"] == r1["epoch"] + 1
    assert r1["epoch_key_fp"] != r2["epoch_key_fp"]

    session_file = os.path.join(str(tmp_path), "session_state.pqc")
    assert os.path.isfile(session_file)
    with open(session_file, "r", encoding="utf-8") as fp:
        env = json.load(fp)
    assert env["v"] == 2
    assert env["wrapped_key"].startswith("pqc_v2:")
    assert env["state"].startswith("pqc_v2:")


def test_http_pqc_v2_auth_replay_skew_tamper_and_v1_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "cache_dir", str(tmp_path))
    monkeypatch.setenv("ENFORCE_PQC_AUTH", "true")
    monkeypatch.setenv("ENFORCE_MCP_AUTH", "true")

    from serenity_core.api.routes import app

    client = TestClient(app)

    # 1. Public identity endpoint returns server IdentityPublicV2 + fp_v2
    id_resp = client.get("/api/pqc/identity")
    assert id_resp.status_code == 200
    id_data = id_resp.json()
    assert id_data["v"] == 2
    assert len(id_data["fp_v2"]) == 32

    # 2. Generate a client keypair and register it via loopback + Bearer token
    client_priv = pqc_crypto.IdentityPrivateV2.generate()
    client_pub = client_priv.public_identity()
    bearer_tok = LOCAL_API_KEY or get_expected_mcp_token()
    reg_resp = client.post(
        "/api/pqc/register-client",
        headers={"Authorization": f"Bearer {bearer_tok}"},
        json={
            "identity_public_v2": pqc_crypto.b64u_encode(client_pub.to_raw_bytes()),
            "label": "pytest-client",
        },
    )
    assert reg_resp.status_code == 200
    assert reg_resp.json()["fp_v2"] == client_pub.fingerprint()

    # 3. Bearer-only request MUST be rejected when ENFORCE_PQC_AUTH=true
    r_bearer = client.get("/api/session/status", headers={"Authorization": f"Bearer {bearer_tok}"})
    assert r_bearer.status_code == 401

    # 4. Legacy fake v1 X-PQC-Signature MUST be rejected
    r_v1 = client.get(
        "/api/session/status",
        headers={"X-PQC-Signature": "deadbeef", "X-PQC-Timestamp": str(int(time.time()))},
    )
    assert r_v1.status_code == 401

    # 5. Valid X-PQC-Sig-V2 succeeds
    headers = pqc_crypto.sign_http_request_v2(client_priv, "GET", "/api/session/status")
    r_ok = client.get("/api/session/status", headers=headers)
    assert r_ok.status_code == 200

    # 6. Replay of same X-PQC-Nonce MUST be rejected
    r_replay = client.get("/api/session/status", headers=headers)
    assert r_replay.status_code == 401

    # 7. Timestamp skew > 30s MUST be rejected
    stale_headers = pqc_crypto.sign_http_request_v2(
        client_priv, "GET", "/api/session/status", timestamp=int(time.time()) - 120
    )
    r_stale = client.get("/api/session/status", headers=stale_headers)
    assert r_stale.status_code == 401

    # 8. Tampered body MUST be rejected
    body_a = b'{"store_and_resume":true}'
    body_b = b'{"store_and_resume":false}'
    tamper_headers = pqc_crypto.sign_http_request_v2(
        client_priv, "POST", "/api/session/rotate", body=body_a
    )
    r_tamper = client.post("/api/session/rotate", content=body_b, headers=tamper_headers)
    assert r_tamper.status_code == 401


def test_dynamic_tool_manifest_sign_verify_and_tamper_block(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "cache_dir", str(tmp_path / "cache"))
    os.makedirs(state.cache_dir, exist_ok=True)
    load_or_create_server_identity()

    ws_dir = tmp_path / "ws"
    tools_dir = ws_dir / ".serenity" / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    tool_file = tools_dir / "SampleTool.py"
    tool_file.write_text(
        "from serenity_core.tools.dynamic_tools import DynamicToolBase\n"
        "class SampleTool(DynamicToolBase):\n"
        "    async def run(self, **kwargs):\n"
        "        return 'ok'\n",
        encoding="utf-8",
    )

    registry = DynamicToolRegistry(workspace_dir=str(ws_dir))
    global_approval_broker.mark_ide_active()

    async def _approve():
        task = asyncio.create_task(registry.register_tool_file(str(tool_file), str(ws_dir)))
        await asyncio.sleep(0.05)
        pending = global_approval_broker.list_pending()
        assert len(pending) >= 1
        aid = pending[-1]["approval_id"]
        global_approval_broker.resolve_approval(aid, "allow_once")
        return await task

    ok, _ = asyncio.run(_approve())
    assert ok is True

    manifest_path = tools_dir / "manifest.pqc.json"
    assert manifest_path.is_file()
    assert registry.verify_manifest() == (True, "ok")
    assert registry.is_file_approved(str(tool_file)) is True

    # Tampering with tool file MUST invalidate approval
    tool_file.write_text(tool_file.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
    assert registry.is_file_approved(str(tool_file)) is False

    # Restore tool file, then tamper with manifest signature -> MUST reject
    tool_file.write_text(
        "from serenity_core.tools.dynamic_tools import DynamicToolBase\n"
        "class SampleTool(DynamicToolBase):\n"
        "    async def run(self, **kwargs):\n"
        "        return 'ok'\n",
        encoding="utf-8",
    )
    assert registry.is_file_approved(str(tool_file)) is True

    mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
    flipped = "B" if mdata["sig"][0] == "A" else "A"
    mdata["sig"] = flipped + mdata["sig"][1:]
    manifest_path.write_text(json.dumps(mdata), encoding="utf-8")
    v_ok, v_reason = registry.verify_manifest()
    assert v_ok is False
    assert "invalid" in v_reason or "error" in v_reason
    assert registry.is_file_approved(str(tool_file)) is False


def test_semantic_vault_column_encryption(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "cache_dir", str(tmp_path / "cache"))
    os.makedirs(state.cache_dir, exist_ok=True)
    db_path = str(tmp_path / "semantic_vault.db")
    sv = SemanticVault(db_path=db_path)

    sv.ingest_interaction(
        user_input="secret prompt text",
        thought_stream="internal thought",
        final_response="final answer",
        affect_state={"valence": 0.5},
    )
    sv.store_insight(
        insight="User prefers DPAPI-bound AES-256-GCM column encryption.",
        emotional_shift={"calm": 0.2},
        world_delta={"encrypted": True},
        concept_family="security",
    )

    # Verify raw SQLite rows are encrypted with pqc_v2:
    conn = sqlite3.connect(db_path)
    ih_row = conn.execute(
        "SELECT user_input, thought_stream, final_response, affect_state FROM interaction_history LIMIT 1"
    ).fetchone()
    assert all(str(col).startswith("pqc_v2:") for col in ih_row)

    di_row = conn.execute(
        "SELECT insight, emotional_shift, world_delta FROM distilled_insights LIMIT 1"
    ).fetchone()
    assert all(str(col).startswith("pqc_v2:") for col in di_row)

    # Insert a legacy plaintext row and verify transparent unsealing
    conn.execute(
        "INSERT INTO distilled_insights (insight, emotional_shift, world_delta, concept_family, importance_weight, dominance_weight, timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("Legacy plaintext insight row", "{}", "{}", "legacy", 1.0, 0.5, int(time.time() * 1000) + 10),
    )
    conn.commit()
    conn.close()

    recent = sv.get_recent_grounding(limit=5)
    insights_text = [r["insight"] for r in recent]
    assert "User prefers DPAPI-bound AES-256-GCM column encryption." in insights_text
    assert "Legacy plaintext insight row" in insights_text

    matched = sv.get_grounding_for_prompt("DPAPI AES-256-GCM encryption", limit=5)
    assert any("DPAPI-bound" in r["insight"] for r in matched)
