"""
Canonical Shared Post-Quantum Cryptography (PQC) v2 Module for Serenity Ecosystem.

Implements Docs/PQC_WIRE_SPEC.md:
- Hybrid KEM: X25519 + ML-KEM-768 (FIPS 203) -> HKDF-SHA256 -> AES-256-GCM
- Hybrid Signatures: Ed25519 + ML-DSA-65 (FIPS 204, Pure)
- Password KDF: Argon2id (RFC 9106) with parameter floor & HMAC-SHA256 verifier v2
- Versioned Wire/Storage Formats: SERENITY_ENCZ_V2, SERENITY_SMP_V2, SERENITY_JSON_V2, pqc_v2:
- Windows DPAPI OS master key protection (ctypes crypt32) + SQLite column sealing
- Bridge v2 session key schedule/framing & HTTP X-PQC-Sig-V2 auth helpers
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import secrets
import struct
import sys
import time
import zlib
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple, Union

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.mldsa import (
    MLDSA65PrivateKey,
    MLDSA65PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.mlkem import (
    MLKEM768PrivateKey,
    MLKEM768PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# ==============================================================================
# 1. CONSTANTS & DOMAIN LABELS
# ==============================================================================

X25519_KEY_LEN = 32
MLKEM768_PK_LEN = 1184
MLKEM768_SEED_LEN = 64
MLKEM768_CT_LEN = 1088
ED25519_KEY_LEN = 32
ED25519_SIG_LEN = 64
MLDSA65_PK_LEN = 1952
MLDSA65_SEED_LEN = 32
MLDSA65_SIG_LEN = 3309

IDENTITY_PUB_V2_LEN = X25519_KEY_LEN + MLKEM768_PK_LEN + ED25519_KEY_LEN + MLDSA65_PK_LEN  # 3200
IDENTITY_PRIV_V2_LEN = X25519_KEY_LEN + MLKEM768_SEED_LEN + ED25519_KEY_LEN + MLDSA65_SEED_LEN  # 160
HYBRID_KEM_CT_LEN = X25519_KEY_LEN + MLKEM768_CT_LEN  # 1120
HYBRID_SIG_V2_LEN = ED25519_SIG_LEN + MLDSA65_SIG_LEN  # 3373

CTX_ENVELOPE = "SERENITY-SIG-V2-ENVELOPE"
CTX_HANDSHAKE = "SERENITY-SIG-V2-HANDSHAKE"
CTX_AUTH = "SERENITY-SIG-V2-AUTH"
CTX_MANIFEST = "SERENITY-SIG-V2-MANIFEST"
CTX_ARTIFACT = "SERENITY-SIG-V2-ARTIFACT"

KEM_DOMAIN_ENVELOPE = b"SERENITY-PQC-V2-KEM-ENVELOPE"

ARGON2ID_DESKTOP: Tuple[int, int, int] = (65536, 3, 4)
ARGON2ID_MOBILE: Tuple[int, int, int] = (32768, 3, 2)
ARGON2ID_MIN_M_KIB = 19456
ARGON2ID_MIN_T = 2
ARGON2ID_MIN_P = 1
SALT_SIZE = 16
NONCE_SIZE = 12
MAX_ZLIB_DECOMPRESS_BYTES = 50 * 1024 * 1024

ENCZ_V2_MAGIC = b"SERENITY_ENCZ_V2"
SMP_V2_MAGIC = b"SERENITY_SMP_V2\x00"
SMP_V2_MODE_ARGON2ID = 0x11
SMP_V2_MODE_HYBRID_KEM = 0x12
SECRET_V2_PREFIX = "pqc_v2:"
SECRET_V2_KDF_ARGON2ID = 0x01
SECRET_V2_KDF_OS_HKDF = 0x02


# ==============================================================================
# 2. CANONICAL ENCODINGS & SAFE DECOMPRESSION
# ==============================================================================


def b64u_encode(data: bytes) -> str:
    """RFC 4648 URL-safe base64 without '=' padding."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64u_decode(text: str) -> bytes:
    """RFC 4648 URL-safe base64 decode accepting optional '=' padding."""
    clean = str(text).strip()
    pad = (-len(clean)) % 4
    return base64.urlsafe_b64decode(clean + ("=" * pad))


def canonical_json(obj: Any) -> bytes:
    """Deterministic UTF-8 compact JSON with sorted keys and NaN rejected."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _safe_zlib_decompress(compressed: bytes, max_bytes: int = MAX_ZLIB_DECOMPRESS_BYTES) -> bytes:
    """Decompresses zlib payload with a strict upper bound to prevent zip bombs."""
    decomp = zlib.decompressobj()
    out = decomp.decompress(compressed, max_bytes)
    if decomp.unconsumed_tail:
        raise ValueError("Compressed payload exceeds maximum safe decompression size.")
    return out + decomp.flush()


# ==============================================================================
# 3. IDENTITY PRIMITIVES (v2)
# ==============================================================================


@dataclass(frozen=True)
class IdentityPublicV2:
    """Hybrid public identity (3,200 bytes raw): X25519 + ML-KEM-768 + Ed25519 + ML-DSA-65."""

    kem_x25519_pk: bytes
    kem_mlkem768_pk: bytes
    sig_ed25519_pk: bytes
    sig_mldsa65_pk: bytes

    def __post_init__(self) -> None:
        if len(self.kem_x25519_pk) != X25519_KEY_LEN:
            raise ValueError(f"Invalid X25519 public key length: {len(self.kem_x25519_pk)}")
        if len(self.kem_mlkem768_pk) != MLKEM768_PK_LEN:
            raise ValueError(f"Invalid ML-KEM-768 public key length: {len(self.kem_mlkem768_pk)}")
        if len(self.sig_ed25519_pk) != ED25519_KEY_LEN:
            raise ValueError(f"Invalid Ed25519 public key length: {len(self.sig_ed25519_pk)}")
        if len(self.sig_mldsa65_pk) != MLDSA65_PK_LEN:
            raise ValueError(f"Invalid ML-DSA-65 public key length: {len(self.sig_mldsa65_pk)}")

    def to_raw_bytes(self) -> bytes:
        return (
            self.kem_x25519_pk
            + self.kem_mlkem768_pk
            + self.sig_ed25519_pk
            + self.sig_mldsa65_pk
        )

    @classmethod
    def from_raw_bytes(cls, raw: bytes) -> "IdentityPublicV2":
        if len(raw) != IDENTITY_PUB_V2_LEN:
            raise ValueError(f"IdentityPublicV2 requires {IDENTITY_PUB_V2_LEN} bytes, got {len(raw)}")
        off1 = X25519_KEY_LEN
        off2 = off1 + MLKEM768_PK_LEN
        off3 = off2 + ED25519_KEY_LEN
        return cls(
            kem_x25519_pk=raw[:off1],
            kem_mlkem768_pk=raw[off1:off2],
            sig_ed25519_pk=raw[off2:off3],
            sig_mldsa65_pk=raw[off3:],
        )

    def fingerprint(self) -> str:
        """32 lowercase hex char fp_v2."""
        return hashlib.sha256(b"SERENITY-FP-V2\x00" + self.to_raw_bytes()).hexdigest()[:32]

    def pk_bind(self) -> bytes:
        """32-byte signing public-key binding hash."""
        return hashlib.sha256(
            b"SERENITY-ID-V2\x00" + self.sig_ed25519_pk + self.sig_mldsa65_pk
        ).digest()

    def to_dict(self) -> Dict[str, str]:
        return {
            "kem_x25519_pk": b64u_encode(self.kem_x25519_pk),
            "kem_mlkem768_pk": b64u_encode(self.kem_mlkem768_pk),
            "sig_ed25519_pk": b64u_encode(self.sig_ed25519_pk),
            "sig_mldsa65_pk": b64u_encode(self.sig_mldsa65_pk),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "IdentityPublicV2":
        return cls(
            kem_x25519_pk=b64u_decode(data["kem_x25519_pk"]),
            kem_mlkem768_pk=b64u_decode(data["kem_mlkem768_pk"]),
            sig_ed25519_pk=b64u_decode(data["sig_ed25519_pk"]),
            sig_mldsa65_pk=b64u_decode(data["sig_mldsa65_pk"]),
        )


@dataclass(frozen=True)
class IdentityPrivateV2:
    """Hybrid private identity seeds (160 bytes raw): X25519 + ML-KEM-768 + Ed25519 + ML-DSA-65."""

    kem_x25519_sk: bytes
    kem_mlkem768_seed: bytes
    sig_ed25519_sk: bytes
    sig_mldsa65_seed: bytes

    def __post_init__(self) -> None:
        if len(self.kem_x25519_sk) != X25519_KEY_LEN:
            raise ValueError(f"Invalid X25519 private key length: {len(self.kem_x25519_sk)}")
        if len(self.kem_mlkem768_seed) != MLKEM768_SEED_LEN:
            raise ValueError(f"Invalid ML-KEM-768 seed length: {len(self.kem_mlkem768_seed)}")
        if len(self.sig_ed25519_sk) != ED25519_KEY_LEN:
            raise ValueError(f"Invalid Ed25519 private key length: {len(self.sig_ed25519_sk)}")
        if len(self.sig_mldsa65_seed) != MLDSA65_SEED_LEN:
            raise ValueError(f"Invalid ML-DSA-65 seed length: {len(self.sig_mldsa65_seed)}")

    @classmethod
    def generate(cls) -> "IdentityPrivateV2":
        x_sk = X25519PrivateKey.generate().private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        mlkem_seed = MLKEM768PrivateKey.generate().private_bytes_raw()
        ed_sk = Ed25519PrivateKey.generate().private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        mldsa_seed = MLDSA65PrivateKey.generate().private_bytes_raw()
        return cls(
            kem_x25519_sk=x_sk,
            kem_mlkem768_seed=mlkem_seed,
            sig_ed25519_sk=ed_sk,
            sig_mldsa65_seed=mldsa_seed,
        )

    def to_raw_bytes(self) -> bytes:
        return (
            self.kem_x25519_sk
            + self.kem_mlkem768_seed
            + self.sig_ed25519_sk
            + self.sig_mldsa65_seed
        )

    @classmethod
    def from_raw_bytes(cls, raw: bytes) -> "IdentityPrivateV2":
        if len(raw) != IDENTITY_PRIV_V2_LEN:
            raise ValueError(f"IdentityPrivateV2 requires {IDENTITY_PRIV_V2_LEN} bytes, got {len(raw)}")
        off1 = X25519_KEY_LEN
        off2 = off1 + MLKEM768_SEED_LEN
        off3 = off2 + ED25519_KEY_LEN
        return cls(
            kem_x25519_sk=raw[:off1],
            kem_mlkem768_seed=raw[off1:off2],
            sig_ed25519_sk=raw[off2:off3],
            sig_mldsa65_seed=raw[off3:],
        )

    def public_identity(self) -> IdentityPublicV2:
        x_pk = X25519PrivateKey.from_private_bytes(self.kem_x25519_sk).public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        mlkem_pk = MLKEM768PrivateKey.from_seed_bytes(self.kem_mlkem768_seed).public_key().public_bytes_raw()
        ed_pk = Ed25519PrivateKey.from_private_bytes(self.sig_ed25519_sk).public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        mldsa_pk = MLDSA65PrivateKey.from_seed_bytes(self.sig_mldsa65_seed).public_key().public_bytes_raw()
        return IdentityPublicV2(
            kem_x25519_pk=x_pk,
            kem_mlkem768_pk=mlkem_pk,
            sig_ed25519_pk=ed_pk,
            sig_mldsa65_pk=mldsa_pk,
        )


# ==============================================================================
# 4. HYBRID KEM (X25519 + ML-KEM-768 -> HKDF-SHA256)
# ==============================================================================


def hybrid_kem_encapsulate_raw(
    rcpt_x25519_pk: bytes,
    rcpt_mlkem768_pk: bytes,
    salt: bytes,
    domain_label: bytes = KEM_DOMAIN_ENVELOPE,
    eph_x25519_sk: Optional[bytes] = None,
) -> Tuple[bytes, bytes]:
    """Encapsulates to raw recipient X25519 + ML-KEM-768 keys; returns (kem_ct_1120b, aead_key_32b)."""
    if len(rcpt_x25519_pk) != X25519_KEY_LEN:
        raise ValueError("Invalid recipient X25519 public key length.")
    if len(rcpt_mlkem768_pk) != MLKEM768_PK_LEN:
        raise ValueError("Invalid recipient ML-KEM-768 public key length.")
    if len(salt) < SALT_SIZE:
        raise ValueError("Salt must be at least 16 bytes.")

    eph_priv = (
        X25519PrivateKey.from_private_bytes(eph_x25519_sk)
        if eph_x25519_sk is not None
        else X25519PrivateKey.generate()
    )
    eph_pk = eph_priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    ss_x25519 = eph_priv.exchange(X25519PublicKey.from_public_bytes(rcpt_x25519_pk))
    if ss_x25519 == b"\x00" * 32:
        raise ValueError("Rejected all-zero X25519 shared secret.")

    ss_mlkem, mlkem_ct = MLKEM768PublicKey.from_public_bytes(rcpt_mlkem768_pk).encapsulate()
    kem_ct = eph_pk + mlkem_ct
    ikm = ss_mlkem + ss_x25519
    transcript_hash = hashlib.sha256(
        eph_pk + rcpt_x25519_pk + mlkem_ct + rcpt_mlkem768_pk
    ).digest()
    info = domain_label + b"\x00" + transcript_hash
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=info,
    ).derive(ikm)
    return kem_ct, aead_key


def hybrid_kem_decapsulate_raw(
    kem_ct: bytes,
    own_x25519_sk: bytes,
    own_mlkem768_seed: bytes,
    salt: bytes,
    domain_label: bytes = KEM_DOMAIN_ENVELOPE,
) -> bytes:
    """Decapsulates kem_ct (1120B) using raw X25519 sk + ML-KEM-768 seed; returns aead_key (32B)."""
    if len(kem_ct) != HYBRID_KEM_CT_LEN:
        raise ValueError(f"Invalid hybrid KEM ciphertext length: {len(kem_ct)}")
    if len(salt) < SALT_SIZE:
        raise ValueError("Salt must be at least 16 bytes.")

    eph_pk = kem_ct[:X25519_KEY_LEN]
    mlkem_ct = kem_ct[X25519_KEY_LEN:]

    own_x_priv = X25519PrivateKey.from_private_bytes(own_x25519_sk)
    own_x_pk = own_x_priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    ss_x25519 = own_x_priv.exchange(X25519PublicKey.from_public_bytes(eph_pk))
    if ss_x25519 == b"\x00" * 32:
        raise ValueError("Rejected all-zero X25519 shared secret.")

    own_mlkem_priv = MLKEM768PrivateKey.from_seed_bytes(own_mlkem768_seed)
    own_mlkem_pk = own_mlkem_priv.public_key().public_bytes_raw()
    ss_mlkem = own_mlkem_priv.decapsulate(mlkem_ct)

    ikm = ss_mlkem + ss_x25519
    transcript_hash = hashlib.sha256(
        eph_pk + own_x_pk + mlkem_ct + own_mlkem_pk
    ).digest()
    info = domain_label + b"\x00" + transcript_hash
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=info,
    ).derive(ikm)


def hybrid_kem_encapsulate(
    rcpt_pub: IdentityPublicV2,
    salt: bytes,
    domain_label: bytes = KEM_DOMAIN_ENVELOPE,
    eph_x25519_sk: Optional[bytes] = None,
) -> Tuple[bytes, bytes]:
    return hybrid_kem_encapsulate_raw(
        rcpt_pub.kem_x25519_pk,
        rcpt_pub.kem_mlkem768_pk,
        salt=salt,
        domain_label=domain_label,
        eph_x25519_sk=eph_x25519_sk,
    )


def hybrid_kem_decapsulate(
    kem_ct: bytes,
    own_priv: IdentityPrivateV2,
    salt: bytes,
    domain_label: bytes = KEM_DOMAIN_ENVELOPE,
) -> bytes:
    return hybrid_kem_decapsulate_raw(
        kem_ct=kem_ct,
        own_x25519_sk=own_priv.kem_x25519_sk,
        own_mlkem768_seed=own_priv.kem_mlkem768_seed,
        salt=salt,
        domain_label=domain_label,
    )


# ==============================================================================
# 5. HYBRID SIGNATURES (Ed25519 + ML-DSA-65, Pure FIPS 204)
# ==============================================================================


def _build_hybrid_sig_message(
    ctx: Union[str, bytes], pk_bind: bytes, payload: bytes
) -> Tuple[bytes, bytes]:
    ctx_bytes = ctx.encode("ascii") if isinstance(ctx, str) else bytes(ctx)
    if not (1 <= len(ctx_bytes) <= 255):
        raise ValueError(f"Signature context must be 1..255 bytes, got {len(ctx_bytes)}")
    m_hybrid = (
        b"SERENITY-HYBRID-SIG-V2\x00"
        + bytes([len(ctx_bytes)])
        + ctx_bytes
        + pk_bind
        + hashlib.sha256(payload).digest()
    )
    return ctx_bytes, m_hybrid


def hybrid_sign(priv: IdentityPrivateV2, ctx: Union[str, bytes], payload: bytes) -> bytes:
    """Produces 3,373-byte hybrid signature (Ed25519 64B || Pure ML-DSA-65 3,309B)."""
    pub = priv.public_identity()
    ctx_bytes, m_hybrid = _build_hybrid_sig_message(ctx, pub.pk_bind(), payload)
    ed_sig = Ed25519PrivateKey.from_private_bytes(priv.sig_ed25519_sk).sign(m_hybrid)
    ml_sig = MLDSA65PrivateKey.from_seed_bytes(priv.sig_mldsa65_seed).sign(
        m_hybrid, context=ctx_bytes
    )
    return ed_sig + ml_sig


def hybrid_verify(
    pub: IdentityPublicV2, ctx: Union[str, bytes], payload: bytes, sig_v2: bytes
) -> bool:
    """Verifies BOTH Ed25519 and Pure ML-DSA-65 components of a 3,373-byte hybrid signature."""
    if not isinstance(sig_v2, (bytes, bytearray)) or len(sig_v2) != HYBRID_SIG_V2_LEN:
        return False
    try:
        ctx_bytes, m_hybrid = _build_hybrid_sig_message(ctx, pub.pk_bind(), payload)
        ed_sig = bytes(sig_v2[:ED25519_SIG_LEN])
        ml_sig = bytes(sig_v2[ED25519_SIG_LEN:])
        Ed25519PublicKey.from_public_bytes(pub.sig_ed25519_pk).verify(ed_sig, m_hybrid)
        MLDSA65PublicKey.from_public_bytes(pub.sig_mldsa65_pk).verify(
            ml_sig, m_hybrid, context=ctx_bytes
        )
        return True
    except Exception:
        return False


# ==============================================================================
# 6. ARGON2ID KDF & VAULT VERIFIER v2
# ==============================================================================


def derive_argon2id_key(
    password: str,
    salt: bytes,
    m_kib: int = ARGON2ID_DESKTOP[0],
    t: int = ARGON2ID_DESKTOP[1],
    p: int = ARGON2ID_DESKTOP[2],
    length: int = 32,
) -> bytes:
    """Derives a 256-bit key via Argon2id, enforcing minimum parameter floors."""
    if not isinstance(password, str):
        raise TypeError("Password must be a string.")
    if len(salt) < SALT_SIZE:
        raise ValueError(f"Argon2id salt must be >= {SALT_SIZE} bytes.")
    if int(m_kib) < ARGON2ID_MIN_M_KIB or int(t) < ARGON2ID_MIN_T or int(p) < ARGON2ID_MIN_P:
        raise ValueError(
            f"Argon2id parameters below security floor: m_kib={m_kib}, t={t}, p={p}"
        )
    kdf = Argon2id(
        salt=bytes(salt),
        length=int(length),
        iterations=int(t),
        lanes=int(p),
        memory_cost=int(m_kib),
    )
    return kdf.derive(password.encode("utf-8"))


def compute_vault_verifier_v2(key: bytes) -> str:
    return hmac.new(key, b"SERENITY_VAULT_VERIFIER_V2", hashlib.sha256).hexdigest()


def verify_vault_verifier_v2(key: bytes, stored_verifier: str) -> bool:
    if not stored_verifier:
        return False
    return hmac.compare_digest(compute_vault_verifier_v2(key), str(stored_verifier))


# ==============================================================================
# 7. SERENITY_ENCZ_V2 (LOCAL ENCRYPTED HISTORY / QUEUE ARCHIVES)
# ==============================================================================


def encz_v2_encrypt(
    plaintext: bytes,
    key: bytes,
    context_id: str = "history",
    compress: bool = True,
    nonce: Optional[bytes] = None,
) -> bytes:
    """Encrypts plaintext into SERENITY_ENCZ_V2 format."""
    if len(key) != 32:
        raise ValueError("AES-256-GCM requires a 32-byte key.")
    flags = 0x01 if compress else 0x00
    body = zlib.compress(plaintext) if compress else plaintext
    iv = nonce if nonce is not None else secrets.token_bytes(NONCE_SIZE)
    if len(iv) != NONCE_SIZE:
        raise ValueError(f"Nonce must be {NONCE_SIZE} bytes.")
    aad = ENCZ_V2_MAGIC + bytes([flags]) + context_id.encode("utf-8")
    ct = AESGCM(key).encrypt(iv, body, aad)
    return ENCZ_V2_MAGIC + bytes([flags]) + iv + ct


def encz_v2_decrypt(blob: bytes, key: bytes, context_id: str = "history") -> bytes:
    """Decrypts a SERENITY_ENCZ_V2 blob."""
    if len(key) != 32:
        raise ValueError("AES-256-GCM requires a 32-byte key.")
    min_len = len(ENCZ_V2_MAGIC) + 1 + NONCE_SIZE + 16
    if not blob.startswith(ENCZ_V2_MAGIC) or len(blob) < min_len:
        raise ValueError("Invalid SERENITY_ENCZ_V2 header or length.")
    off = len(ENCZ_V2_MAGIC)
    flags = blob[off]
    if flags & ~0x01:
        raise ValueError(f"Unknown SERENITY_ENCZ_V2 flag bits: 0x{flags:02x}")
    iv = blob[off + 1 : off + 1 + NONCE_SIZE]
    ct = blob[off + 1 + NONCE_SIZE :]
    aad = ENCZ_V2_MAGIC + bytes([flags]) + context_id.encode("utf-8")
    body = AESGCM(key).decrypt(iv, ct, aad)
    return _safe_zlib_decompress(body) if (flags & 0x01) else body


# ==============================================================================
# 8. SERENITY_SMP_V2 (P2P / DEADDROP ENVELOPE)
# ==============================================================================


def _serialize_smp_payload(payload_obj: Any) -> bytes:
    if isinstance(payload_obj, (bytes, bytearray)):
        raw = bytes(payload_obj)
    elif isinstance(payload_obj, str):
        raw = payload_obj.encode("utf-8")
    else:
        raw = canonical_json(payload_obj)
    return zlib.compress(raw, level=6)


def smp_v2_encrypt_passphrase(
    payload_obj: Any,
    passphrase: str,
    m_kib: int = ARGON2ID_DESKTOP[0],
    t: int = ARGON2ID_DESKTOP[1],
    p: int = ARGON2ID_DESKTOP[2],
    salt: Optional[bytes] = None,
    nonce: Optional[bytes] = None,
) -> str:
    """Encrypts payload into SERENITY_SMP_V2 mode 0x11 (Argon2id passphrase)."""
    s = salt if salt is not None else os.urandom(SALT_SIZE)
    iv = nonce if nonce is not None else os.urandom(NONCE_SIZE)
    key = derive_argon2id_key(passphrase, s, m_kib=m_kib, t=t, p=p)
    header = SMP_V2_MAGIC + bytes([SMP_V2_MODE_ARGON2ID]) + struct.pack(">IHB", m_kib, t, p) + s
    compressed = _serialize_smp_payload(payload_obj)
    ct = AESGCM(key).encrypt(iv, compressed, header)
    return b64u_encode(header + iv + ct)


def smp_v2_encrypt_kem(
    payload_obj: Any,
    rcpt_pub: IdentityPublicV2,
    salt: Optional[bytes] = None,
    nonce: Optional[bytes] = None,
) -> str:
    """Encrypts payload into SERENITY_SMP_V2 mode 0x12 (Hybrid X25519+ML-KEM-768)."""
    s = salt if salt is not None else os.urandom(SALT_SIZE)
    iv = nonce if nonce is not None else os.urandom(NONCE_SIZE)
    kem_ct, aead_key = hybrid_kem_encapsulate(rcpt_pub, s, domain_label=KEM_DOMAIN_ENVELOPE)
    header = SMP_V2_MAGIC + bytes([SMP_V2_MODE_HYBRID_KEM]) + kem_ct + s
    compressed = _serialize_smp_payload(payload_obj)
    ct = AESGCM(aead_key).encrypt(iv, compressed, header)
    return b64u_encode(header + iv + ct)


def smp_v2_decrypt(
    encoded_b64u: str,
    passphrase: Optional[str] = None,
    own_priv: Optional[IdentityPrivateV2] = None,
) -> Dict[str, Any]:
    """Decrypts a SERENITY_SMP_V2 (0x11 or 0x12) packet and returns the parsed JSON dict."""
    raw = b64u_decode(encoded_b64u)
    if not raw.startswith(SMP_V2_MAGIC) or len(raw) < 18:
        raise ValueError("Invalid SERENITY_SMP_V2 packet header.")
    mode = raw[16]
    if mode == SMP_V2_MODE_ARGON2ID:
        if len(raw) < 40 + NONCE_SIZE + 16:
            raise ValueError("Truncated SERENITY_SMP_V2 mode 0x11 packet.")
        if not passphrase:
            raise PermissionError("Passphrase required for SMP v2 mode 0x11 decryption.")
        m_kib, t, p = struct.unpack(">IHB", raw[17:24])
        salt = raw[24:40]
        aad = raw[:40]
        iv = raw[40 : 40 + NONCE_SIZE]
        ct = raw[40 + NONCE_SIZE :]
        key = derive_argon2id_key(passphrase, salt, m_kib=m_kib, t=t, p=p)
    elif mode == SMP_V2_MODE_HYBRID_KEM:
        hdr_len = 17 + HYBRID_KEM_CT_LEN + SALT_SIZE  # 1153
        if len(raw) < hdr_len + NONCE_SIZE + 16:
            raise ValueError("Truncated SERENITY_SMP_V2 mode 0x12 packet.")
        if own_priv is None:
            raise PermissionError("IdentityPrivateV2 required for SMP v2 mode 0x12 decryption.")
        kem_ct = raw[17 : 17 + HYBRID_KEM_CT_LEN]
        salt = raw[17 + HYBRID_KEM_CT_LEN : hdr_len]
        aad = raw[:hdr_len]
        iv = raw[hdr_len : hdr_len + NONCE_SIZE]
        ct = raw[hdr_len + NONCE_SIZE :]
        key = hybrid_kem_decapsulate(kem_ct, own_priv, salt, domain_label=KEM_DOMAIN_ENVELOPE)
    else:
        raise ValueError(f"Unsupported SERENITY_SMP_V2 mode: 0x{mode:02x}")

    compressed = AESGCM(key).decrypt(iv, ct, aad)
    json_bytes = _safe_zlib_decompress(compressed)
    return json.loads(json_bytes.decode("utf-8"))


# ==============================================================================
# 9. SERENITY_JSON_V2 (STRUCTURED JSON HYBRID ENVELOPE)
# ==============================================================================


def _json_v2_aad(kid: str, aad_ctx: str, salt: bytes, kem_ct: bytes) -> bytes:
    return (
        b"SERENITY-JSON-V2\x00"
        + kid.encode("ascii")
        + b"\x00"
        + aad_ctx.encode("ascii")
        + b"\x00"
        + salt
        + kem_ct
    )


def json_v2_seal(
    plaintext: bytes,
    rcpt_pub: IdentityPublicV2,
    sender_priv: IdentityPrivateV2,
    aad_ctx: str = "mail:v2",
    sig_ctx: str = CTX_ENVELOPE,
    salt: Optional[bytes] = None,
    nonce: Optional[bytes] = None,
) -> Dict[str, Any]:
    s = salt if salt is not None else os.urandom(SALT_SIZE)
    iv = nonce if nonce is not None else os.urandom(NONCE_SIZE)
    rcpt_kid = rcpt_pub.fingerprint()
    sender_kid = sender_priv.public_identity().fingerprint()
    kem_ct, aead_key = hybrid_kem_encapsulate(rcpt_pub, s, domain_label=KEM_DOMAIN_ENVELOPE)
    aad = _json_v2_aad(rcpt_kid, aad_ctx, s, kem_ct)
    ct = AESGCM(aead_key).encrypt(iv, plaintext, aad)
    env_body: Dict[str, Any] = {
        "v": 2,
        "alg": "X25519-MLKEM768-HKDFSHA256-AES256GCM",
        "kid": rcpt_kid,
        "salt": b64u_encode(s),
        "kem_ct": b64u_encode(kem_ct),
        "nonce": b64u_encode(iv),
        "aad_ctx": aad_ctx,
        "ct": b64u_encode(ct),
    }
    sig_val = hybrid_sign(sender_priv, sig_ctx, canonical_json(env_body))
    env_body["sig"] = {
        "alg": "Ed25519-MLDSA65",
        "kid": sender_kid,
        "ctx": sig_ctx,
        "val": b64u_encode(sig_val),
    }
    return env_body


def json_v2_open(
    envelope: Dict[str, Any],
    own_priv: IdentityPrivateV2,
    sender_pub: IdentityPublicV2,
) -> bytes:
    if envelope.get("v") != 2:
        raise ValueError("Unsupported SERENITY_JSON_V2 version.")
    if envelope.get("alg") != "X25519-MLKEM768-HKDFSHA256-AES256GCM":
        raise ValueError("Unsupported SERENITY_JSON_V2 algorithm.")
    own_kid = own_priv.public_identity().fingerprint()
    kid = str(envelope.get("kid", ""))
    if kid != own_kid:
        raise PermissionError("SERENITY_JSON_V2 recipient kid mismatch.")

    sig = envelope.get("sig") or {}
    if sig.get("alg") != "Ed25519-MLDSA65":
        raise ValueError("Unsupported SERENITY_JSON_V2 signature algorithm.")
    if sig.get("kid") != sender_pub.fingerprint():
        raise PermissionError("SERENITY_JSON_V2 sender kid mismatch.")
    sig_ctx = str(sig.get("ctx", ""))
    sig_val = b64u_decode(sig["val"])
    env_no_sig = {k: v for k, v in envelope.items() if k != "sig"}
    if not hybrid_verify(sender_pub, sig_ctx, canonical_json(env_no_sig), sig_val):
        raise ValueError("SERENITY_JSON_V2 hybrid signature verification failed.")

    salt = b64u_decode(envelope["salt"])
    kem_ct = b64u_decode(envelope["kem_ct"])
    iv = b64u_decode(envelope["nonce"])
    aad_ctx = str(envelope["aad_ctx"])
    ct = b64u_decode(envelope["ct"])

    aead_key = hybrid_kem_decapsulate(kem_ct, own_priv, salt, domain_label=KEM_DOMAIN_ENVELOPE)
    aad = _json_v2_aad(kid, aad_ctx, salt, kem_ct)
    return AESGCM(aead_key).decrypt(iv, ct, aad)


# ==============================================================================
# 10. WINDOWS DPAPI & pqc_v2: SECRET STORAGE + SQLITE COLUMN HELPERS
# ==============================================================================

_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def dpapi_protect(data: bytes) -> bytes:
    """Protects bytes with Windows DPAPI (CurrentUser scope, UI forbidden)."""
    if sys.platform != "win32":
        raise RuntimeError("DPAPI is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    in_blob = _DATA_BLOB(len(data), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(blob: bytes) -> bytes:
    """Unprotects Windows DPAPI-sealed bytes."""
    if sys.platform != "win32":
        raise RuntimeError("DPAPI is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    in_blob = _DATA_BLOB(len(blob), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _atomic_write_bytes(target_path: str, data: bytes) -> None:
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{target_path}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        with open(tmp_path, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def load_or_create_os_master_key(key_file: str) -> bytes:
    """
    Loads or creates a 32-byte OS-protected master key.
    On Windows, wraps/unwraps via DPAPI (CryptProtectData/CryptUnprotectData).
    On non-Windows, uses SERENITY_OS_MASTER_KEY env or 0o600 raw keyfile.
    """
    abs_path = os.path.abspath(key_file)
    if sys.platform == "win32":
        if os.path.isfile(abs_path):
            with open(abs_path, "rb") as fp:
                raw_key = dpapi_unprotect(fp.read())
            if len(raw_key) != 32:
                raise ValueError("Invalid DPAPI master key length.")
            return raw_key
        raw_key = secrets.token_bytes(32)
        _atomic_write_bytes(abs_path, dpapi_protect(raw_key))
        return raw_key

    env_key = os.environ.get("SERENITY_OS_MASTER_KEY", "").strip()
    if env_key:
        raw_key = bytes.fromhex(env_key) if len(env_key) == 64 else b64u_decode(env_key)
        if len(raw_key) == 32:
            return raw_key
    if os.path.isfile(abs_path):
        with open(abs_path, "rb") as fp:
            raw_key = fp.read()
        if len(raw_key) != 32:
            raise ValueError("Invalid OS master key length.")
        return raw_key
    raw_key = secrets.token_bytes(32)
    _atomic_write_bytes(abs_path, raw_key)
    try:
        os.chmod(abs_path, 0o600)
    except OSError:
        pass
    return raw_key


def _derive_secret_v2_key(kdf_id: int, key_or_pass: Union[bytes, str], salt: bytes, field_ctx: str) -> bytes:
    if kdf_id == SECRET_V2_KDF_OS_HKDF:
        master_key = (
            bytes.fromhex(key_or_pass) if isinstance(key_or_pass, str) else bytes(key_or_pass)
        )
        if len(master_key) != 32:
            raise ValueError("Master key must be 32 bytes for pqc_v2 kdf_id=0x02.")
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            info=b"SERENITY_SECRET_V2\x00" + field_ctx.encode("utf-8"),
        ).derive(master_key)
    if kdf_id == SECRET_V2_KDF_ARGON2ID:
        if not isinstance(key_or_pass, str):
            raise TypeError("Passphrase must be str for pqc_v2 kdf_id=0x01.")
        return derive_argon2id_key(key_or_pass, salt)
    raise ValueError(f"Unsupported pqc_v2 kdf_id: 0x{kdf_id:02x}")


def secret_v2_encrypt(
    plaintext: Union[str, bytes],
    key_or_pass: Union[bytes, str],
    field_ctx: str = "default",
    kdf_id: int = SECRET_V2_KDF_OS_HKDF,
    salt: Optional[bytes] = None,
    nonce: Optional[bytes] = None,
) -> str:
    """Seals a secret into 'pqc_v2:<b64u>' format."""
    pt_bytes = plaintext.encode("utf-8") if isinstance(plaintext, str) else bytes(plaintext)
    s = salt if salt is not None else os.urandom(SALT_SIZE)
    iv = nonce if nonce is not None else os.urandom(NONCE_SIZE)
    key = _derive_secret_v2_key(kdf_id, key_or_pass, s, field_ctx)
    hdr = bytes([0x02, kdf_id]) + s
    aad = b"SERENITY_SECRET_V2" + hdr + field_ctx.encode("utf-8")
    ct = AESGCM(key).encrypt(iv, pt_bytes, aad)
    return SECRET_V2_PREFIX + b64u_encode(hdr + iv + ct)


def secret_v2_decrypt(
    sealed: str,
    key_or_pass: Union[bytes, str],
    field_ctx: str = "default",
) -> bytes:
    """Decrypts a 'pqc_v2:<b64u>' secret string."""
    if not isinstance(sealed, str) or not sealed.startswith(SECRET_V2_PREFIX):
        raise ValueError("Secret does not start with 'pqc_v2:'.")
    raw = b64u_decode(sealed[len(SECRET_V2_PREFIX) :])
    if len(raw) < 2 + SALT_SIZE + NONCE_SIZE + 16:
        raise ValueError("Truncated pqc_v2 secret.")
    if raw[0] != 0x02:
        raise ValueError(f"Unsupported pqc_v2 version byte: 0x{raw[0]:02x}")
    kdf_id = raw[1]
    salt = raw[2 : 2 + SALT_SIZE]
    iv = raw[2 + SALT_SIZE : 2 + SALT_SIZE + NONCE_SIZE]
    ct = raw[2 + SALT_SIZE + NONCE_SIZE :]
    key = _derive_secret_v2_key(kdf_id, key_or_pass, salt, field_ctx)
    aad = b"SERENITY_SECRET_V2" + raw[: 2 + SALT_SIZE] + field_ctx.encode("utf-8")
    return AESGCM(key).decrypt(iv, ct, aad)


def seal_column(value: Optional[str], master_key: bytes, field_ctx: str) -> Optional[str]:
    """Idempotently encrypts a SQLite text column with pqc_v2: (passes None/empty/already-sealed through)."""
    if value is None or value == "":
        return value
    s = str(value)
    if s.startswith(SECRET_V2_PREFIX):
        return s
    return secret_v2_encrypt(s, master_key, field_ctx=field_ctx, kdf_id=SECRET_V2_KDF_OS_HKDF)


def unseal_column(value: Optional[str], master_key: bytes, field_ctx: str) -> Optional[str]:
    """Decrypts a pqc_v2:-sealed SQLite text column; passes legacy plaintext through unchanged."""
    if value is None or value == "":
        return value
    s = str(value)
    if not s.startswith(SECRET_V2_PREFIX):
        return s
    return secret_v2_decrypt(s, master_key, field_ctx=field_ctx).decode("utf-8")


# ==============================================================================
# 11. BRIDGE HANDSHAKE & RECORD FRAMING (v2)
# ==============================================================================


def bridge_derive_session_keys(
    client_hello: Dict[str, Any],
    server_nonce: bytes,
    kem_ct_to_client: bytes,
    session_id: str,
    ss_eph_mlkem: bytes,
    ss_eph_x25519: bytes,
    ss_static_mlkem: bytes,
    ss_static_x25519: bytes,
) -> Dict[str, bytes]:
    """Derives the 104-byte Bridge v2 session key schedule from handshake transcript & secrets."""
    ch_no_sig = {k: v for k, v in client_hello.items() if k != "client_sig"}
    # Note: Wire spec th = SHA-256(canonical(ClientHello) || server_nonce(32) || kem_ct_to_client(1120) || session_id_utf8)
    # Check both full ClientHello or unsigned if needed; spec says canonical(ClientHello).
    th = hashlib.sha256(
        canonical_json(client_hello)
        + server_nonce
        + kem_ct_to_client
        + session_id.encode("utf-8")
    ).digest()
    _ = ch_no_sig
    client_nonce = b64u_decode(client_hello["client_nonce"])
    ikm = ss_eph_mlkem + ss_eph_x25519 + ss_static_mlkem + ss_static_x25519
    salt = client_nonce + server_nonce
    info = b"SERENITY-PQC-V2-BRIDGE-SESSION\x00" + th
    okm = HKDF(
        algorithm=hashes.SHA256(),
        length=104,
        salt=salt,
        info=info,
    ).derive(ikm)
    return {
        "transcript_hash": th,
        "c2s_key": okm[0:32],
        "s2c_key": okm[32:64],
        "c2s_iv_prefix": okm[64:68],
        "s2c_iv_prefix": okm[68:72],
        "auth_key": okm[72:104],
    }


def bridge_encrypt_frame(
    session_id: str,
    seq: int,
    direction: bytes,
    key: bytes,
    iv_prefix: bytes,
    plaintext: bytes,
) -> Dict[str, Any]:
    if direction not in (b"C2S", b"S2C"):
        raise ValueError("Direction must be b'C2S' or b'S2C'.")
    if seq < 1:
        raise ValueError("Sequence number must be >= 1.")
    seq_be = struct.pack(">Q", seq)
    nonce = iv_prefix + seq_be
    aad = b"SERENITY-BRIDGE-V2\x00" + direction + session_id.encode("utf-8") + b"\x00" + seq_be
    ct = AESGCM(key).encrypt(nonce, plaintext, aad)
    return {"v": 2, "sid": session_id, "seq": seq, "ct": b64u_encode(ct)}


def bridge_decrypt_frame(
    frame: Dict[str, Any],
    direction: bytes,
    key: bytes,
    iv_prefix: bytes,
    expected_sid: Optional[str] = None,
    last_rx_seq: int = 0,
) -> bytes:
    if direction not in (b"C2S", b"S2C"):
        raise ValueError("Direction must be b'C2S' or b'S2C'.")
    if frame.get("v") != 2:
        raise ValueError("Invalid bridge frame version.")
    sid = str(frame.get("sid", ""))
    if expected_sid is not None and sid != expected_sid:
        raise PermissionError("Bridge frame session_id mismatch.")
    seq = int(frame.get("seq", 0))
    if seq <= last_rx_seq:
        raise ValueError(f"Non-monotonic bridge frame seq {seq} <= {last_rx_seq}.")
    seq_be = struct.pack(">Q", seq)
    nonce = iv_prefix + seq_be
    aad = b"SERENITY-BRIDGE-V2\x00" + direction + sid.encode("utf-8") + b"\x00" + seq_be
    return AESGCM(key).decrypt(nonce, b64u_decode(frame["ct"]), aad)


# ==============================================================================
# 12. HTTP REQUEST AUTH v2 HELPERS (X-PQC-Sig-V2)
# ==============================================================================


def build_auth_v2_signing_payload(
    method: str, path: str, timestamp: int, nonce: str, body: bytes = b""
) -> bytes:
    body_hash_hex = hashlib.sha256(body or b"").hexdigest()
    msg = f"{method.upper()}\n{path}\n{int(timestamp)}\n{nonce}\n{body_hash_hex}"
    return msg.encode("utf-8")


def sign_http_request_v2(
    priv: IdentityPrivateV2,
    method: str,
    path: str,
    body: bytes = b"",
    timestamp: Optional[int] = None,
    nonce: Optional[str] = None,
) -> Dict[str, str]:
    ts = int(time.time()) if timestamp is None else int(timestamp)
    nc = nonce if nonce is not None else secrets.token_hex(16)
    payload = build_auth_v2_signing_payload(method, path, ts, nc, body)
    sig_v2 = hybrid_sign(priv, CTX_AUTH, payload)
    return {
        "X-PQC-Sig-V2": b64u_encode(sig_v2),
        "X-PQC-Key-ID": priv.public_identity().fingerprint(),
        "X-PQC-Timestamp": str(ts),
        "X-PQC-Nonce": nc,
    }


def verify_http_request_v2(
    pub: IdentityPublicV2,
    headers: Dict[str, str],
    method: str,
    path: str,
    body: bytes = b"",
    max_skew_sec: int = 30,
    now_ts: Optional[int] = None,
) -> bool:
    norm = {str(k).lower(): str(v) for k, v in headers.items()}
    sig_b64 = norm.get("x-pqc-sig-v2", "")
    key_id = norm.get("x-pqc-key-id", "")
    ts_raw = norm.get("x-pqc-timestamp", "")
    nonce = norm.get("x-pqc-nonce", "")
    if not (sig_b64 and key_id and ts_raw and nonce):
        return False
    if key_id != pub.fingerprint():
        return False
    try:
        ts = int(ts_raw)
        cur = int(time.time()) if now_ts is None else int(now_ts)
        if abs(cur - ts) > max_skew_sec:
            return False
        payload = build_auth_v2_signing_payload(method, path, ts, nonce, body)
        sig_v2 = b64u_decode(sig_b64)
        return hybrid_verify(pub, CTX_AUTH, payload, sig_v2)
    except Exception:
        return False
