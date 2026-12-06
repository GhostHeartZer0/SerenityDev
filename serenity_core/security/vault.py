"""Security vault, path containment, identity management, and session rotation for SerenityCore."""

import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Union

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from serenity_core import state
from serenity_core.security import pqc_crypto


class SerenityKeyVault:
    """DPAPI-bound Key Vault (pqc_v2) with read-only pqc_v1 legacy decryption."""

    _cached_entropy: Optional[bytes] = None

    @classmethod
    def _master_key_path(cls) -> str:
        return os.path.join(state.cache_dir, ".serenity_dev_master.dpapi")

    @classmethod
    def get_master_key(cls) -> bytes:
        return pqc_crypto.load_or_create_os_master_key(cls._master_key_path())

    @classmethod
    def get_machine_entropy(cls) -> bytes:
        """Legacy hardware entropy helper (used ONLY for read-only pqc_v1 decryption)."""
        if cls._cached_entropy is not None:
            return cls._cached_entropy

        components = [str(uuid.getnode()).encode("utf-8")]
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                guid, _ = winreg.QueryValueEx(key, "MachineGuid")
                if guid:
                    components.append(str(guid).encode("utf-8"))
        except Exception:
            pass

        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            result = subprocess.run(
                ["wmic", "csproduct", "get", "UUID"],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=flags,
            )
            if result.returncode == 0:
                lines = [line.strip() for line in result.stdout.splitlines() if line.strip() and "UUID" not in line]
                if lines:
                    components.append(lines[0].encode("utf-8"))
        except Exception:
            pass

        combined = b"|".join(components)
        cls._cached_entropy = hashlib.sha3_512(combined).digest()
        return cls._cached_entropy

    @staticmethod
    def get_legacy_entropy() -> bytes:
        return hashlib.sha3_512(str(uuid.getnode()).encode("utf-8")).digest()

    @classmethod
    def get_entropy_candidates(cls) -> List[bytes]:
        candidates = [cls.get_machine_entropy()]
        legacy = cls.get_legacy_entropy()
        if legacy not in candidates:
            candidates.append(legacy)
        return candidates

    @classmethod
    def _unlock_v1_readonly(cls, key_blob: str) -> str:
        raw_payload = bytes.fromhex(key_blob[7:])
        if len(raw_payload) < 13:
            raise ValueError("[PQC Error] Key payload too short.")

        nonce = raw_payload[:12]
        ciphertext = raw_payload[12:]
        for entropy in cls.get_entropy_candidates():
            try:
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM

                derived_key = hashlib.shake_256(entropy).digest(32)
                return AESGCM(derived_key).decrypt(nonce, ciphertext, None).decode("utf-8")
            except Exception:
                pass

            try:
                keystream = hashlib.shake_256(entropy + nonce).digest(len(ciphertext))
                plain_bytes = bytes(value ^ key for value, key in zip(ciphertext, keystream))
                text = plain_bytes.decode("utf-8")
                if text and all(32 <= ord(char) <= 126 or char in "\r\n\t" for char in text):
                    return text
            except Exception:
                pass

        raise PermissionError("[Security Breach] Hardware mismatch or corrupted PQC key blob.")

    @classmethod
    def unlock(cls, key_blob: str, field_ctx: str = "env_secret") -> str:
        if not key_blob:
            return ""
        if key_blob.startswith("pqc_v2:"):
            return pqc_crypto.secret_v2_decrypt(
                key_blob, cls.get_master_key(), field_ctx=field_ctx
            ).decode("utf-8")
        if key_blob.startswith("pqc_v1:"):
            return cls._unlock_v1_readonly(key_blob)
        raise ValueError("[PQC Error] Key blob is not encrypted with PQC format (pqc_v2: or legacy pqc_v1:).")

    @classmethod
    def encrypt(cls, plaintext: str, field_ctx: str = "env_secret") -> str:
        """Encrypts plaintext into pqc_v2: format bound to the DPAPI OS master key."""
        return pqc_crypto.secret_v2_encrypt(
            plaintext,
            cls.get_master_key(),
            field_ctx=field_ctx,
            kdf_id=pqc_crypto.SECRET_V2_KDF_OS_HKDF,
        )

    @classmethod
    def needs_reseal(cls, key_blob: str) -> bool:
        return bool(key_blob and key_blob.startswith("pqc_v1:"))

    @classmethod
    def reseal(cls, key_blob: str, field_ctx: str = "env_secret") -> str:
        plain = cls.unlock(key_blob, field_ctx=field_ctx)
        return cls.encrypt(plain, field_ctx=field_ctx)


def unlock_env_secret(raw_value: str) -> str:
    if not raw_value:
        return ""
    if raw_value.startswith("pqc_v2:") or raw_value.startswith("pqc_v1:"):
        try:
            return SerenityKeyVault.unlock(raw_value)
        except Exception:
            return raw_value
    return raw_value


raw_env_key = os.getenv("LOCAL_API_KEY") or os.getenv("LOCALAPI_KEY") or os.getenv("LOCALAPIKEY") or ""
LOCAL_API_KEY = unlock_env_secret(raw_env_key)
state.raw_env_key = raw_env_key
state.LOCAL_API_KEY = LOCAL_API_KEY


def get_expected_mcp_token() -> str:
    raw_mcp = os.environ.get("SERENITY_MCP_TOKEN", "").strip()
    if raw_mcp:
        return unlock_env_secret(raw_mcp)
    return hmac.new(
        SerenityKeyVault.get_master_key(),
        b"SERENITY_MCP_TOKEN_V2",
        hashlib.sha256,
    ).hexdigest()[:32]


def _identity_v2_path() -> str:
    return os.path.join(state.cache_dir, ".serenity_dev_identity_v2.json")


def _trusted_clients_v2_path() -> str:
    return os.path.join(state.cache_dir, "trusted_clients_v2.json")


def load_or_create_server_identity() -> pqc_crypto.IdentityPrivateV2:
    """Loads or creates the server's Hybrid IdentityPrivateV2, sealed with DPAPI master key."""
    path = _identity_v2_path()
    master_key = SerenityKeyVault.get_master_key()
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        sealed_priv = str(data.get("priv_sealed", ""))
        raw_priv = pqc_crypto.secret_v2_decrypt(
            sealed_priv, master_key, field_ctx="server_identity_v2"
        )
        return pqc_crypto.IdentityPrivateV2.from_raw_bytes(raw_priv)

    priv = pqc_crypto.IdentityPrivateV2.generate()
    pub = priv.public_identity()
    payload = {
        "v": 2,
        "fp_v2": pub.fingerprint(),
        "pub": pub.to_dict(),
        "priv_sealed": pqc_crypto.secret_v2_encrypt(
            priv.to_raw_bytes(),
            master_key,
            field_ctx="server_identity_v2",
            kdf_id=pqc_crypto.SECRET_V2_KDF_OS_HKDF,
        ),
        "created_at": int(time.time()),
    }
    pqc_crypto._atomic_write_bytes(path, json.dumps(payload, indent=2).encode("utf-8"))
    return priv


def get_server_public_identity_info() -> Dict[str, Any]:
    priv = load_or_create_server_identity()
    pub = priv.public_identity()
    return {
        "v": 2,
        "fp_v2": pub.fingerprint(),
        "identity_public_v2": pqc_crypto.b64u_encode(pub.to_raw_bytes()),
        "pub": pub.to_dict(),
    }


def _parse_public_identity(pub_input: Union[str, Dict[str, Any], pqc_crypto.IdentityPublicV2]) -> pqc_crypto.IdentityPublicV2:
    if isinstance(pub_input, pqc_crypto.IdentityPublicV2):
        return pub_input
    if isinstance(pub_input, str):
        return pqc_crypto.IdentityPublicV2.from_raw_bytes(pqc_crypto.b64u_decode(pub_input))
    if isinstance(pub_input, dict):
        return pqc_crypto.IdentityPublicV2.from_dict(pub_input)
    raise TypeError("Unsupported IdentityPublicV2 input type.")


def load_trusted_clients() -> Dict[str, pqc_crypto.IdentityPublicV2]:
    path = _trusted_clients_v2_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception:
        return {}
    clients_raw = data.get("clients", {}) if isinstance(data, dict) else {}
    out: Dict[str, pqc_crypto.IdentityPublicV2] = {}
    for fp_v2, entry in clients_raw.items():
        try:
            if isinstance(entry, dict) and entry.get("pub_b64u"):
                pub = pqc_crypto.IdentityPublicV2.from_raw_bytes(
                    pqc_crypto.b64u_decode(entry["pub_b64u"])
                )
            elif isinstance(entry, dict) and entry.get("pub"):
                pub = pqc_crypto.IdentityPublicV2.from_dict(entry["pub"])
            else:
                continue
            if pub.fingerprint() == fp_v2:
                out[fp_v2] = pub
        except Exception:
            continue
    return out


def register_trusted_client(
    pub_input: Union[str, Dict[str, Any], pqc_crypto.IdentityPublicV2],
    label: str = "client",
) -> Dict[str, Any]:
    pub = _parse_public_identity(pub_input)
    fp_v2 = pub.fingerprint()
    path = _trusted_clients_v2_path()
    existing: Dict[str, Any] = {"v": 2, "clients": {}}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fp:
                loaded = json.load(fp)
            if isinstance(loaded, dict) and isinstance(loaded.get("clients"), dict):
                existing = loaded
        except Exception:
            pass
    now_ts = int(time.time())
    existing.setdefault("clients", {})[fp_v2] = {
        "label": str(label or "client")[:64],
        "pub_b64u": pqc_crypto.b64u_encode(pub.to_raw_bytes()),
        "registered_at": now_ts,
    }
    pqc_crypto._atomic_write_bytes(path, json.dumps(existing, indent=2).encode("utf-8"))
    return {"fp_v2": fp_v2, "label": str(label or "client")[:64], "registered_at": now_ts}


def get_trusted_client(fp_v2: str) -> Optional[pqc_crypto.IdentityPublicV2]:
    if not fp_v2:
        return None
    clients = load_trusted_clients()
    if fp_v2 in clients:
        return clients[fp_v2]
    try:
        server_pub = load_or_create_server_identity().public_identity()
        if server_pub.fingerprint() == fp_v2:
            return server_pub
    except Exception:
        pass
    return None


def validate_path_containment(target_path: str, base_workspace: str, allowed_dirs: Optional[List[str]] = None) -> bool:
    """Validates that target_path stays within base_workspace or user-allowed directories (resolving symlinks and drive casing)."""
    if not target_path:
        return False
    try:
        real_target = os.path.realpath(target_path)
        candidates = [base_workspace] + (allowed_dirs or [])

        for base in candidates:
            if not base:
                continue
            real_base = os.path.realpath(base)

            if sys.platform == "win32":
                rt = os.path.normcase(real_target)
                rb = os.path.normcase(real_base)
            else:
                rt, rb = real_target, real_base

            if rt == rb or rt.startswith(rb + os.sep):
                return True
        return False
    except Exception:
        return False


class SessionRotationManager:
    idle_minutes: int = 10
    max_age_hours: float = 1.0
    last_client_activity: float = time.time()
    key_created_at: float = time.time()
    rotation_epoch: int = 1
    pending_rotation_notice: bool = False
    current_session_key: Optional[bytes] = None

    @classmethod
    def ensure_session_key(cls) -> bytes:
        if cls.current_session_key is None or len(cls.current_session_key) != 32:
            cls.current_session_key = os.urandom(32)
        return cls.current_session_key

    @classmethod
    def record_activity(cls) -> None:
        cls.last_client_activity = time.time()

    @classmethod
    def rotate(cls, store_and_resume: bool = True) -> Dict[str, Any]:
        cls.rotation_epoch += 1
        cls.key_created_at = time.time()
        cls.pending_rotation_notice = True

        new_epoch_key = os.urandom(32)
        cls.current_session_key = new_epoch_key
        epoch_key_fp = hashlib.sha256(new_epoch_key).hexdigest()[:16]

        cache_path = os.path.join(state.cache_dir, "session_state.pqc")
        stored_items_count = 0
        sessions_history = state.get_attr("sessions_history", state.sessions_history)
        from serenity_core.orchestrator.queue import global_workspace_queue

        if store_and_resume:
            try:
                master_key = SerenityKeyVault.get_master_key()
                wrapped_key = pqc_crypto.secret_v2_encrypt(
                    new_epoch_key,
                    master_key,
                    field_ctx=f"session_epoch:{cls.rotation_epoch}",
                    kdf_id=pqc_crypto.SECRET_V2_KDF_OS_HKDF,
                )
                state_obj = {
                    "epoch": cls.rotation_epoch,
                    "key_created_at": cls.key_created_at,
                    "sessions_history": sessions_history,
                    "workspace_queues": global_workspace_queue.queues,
                }
                sealed_state = pqc_crypto.secret_v2_encrypt(
                    json.dumps(state_obj),
                    new_epoch_key,
                    field_ctx=f"session_state:{cls.rotation_epoch}",
                    kdf_id=pqc_crypto.SECRET_V2_KDF_OS_HKDF,
                )
                envelope = {
                    "v": 2,
                    "epoch": cls.rotation_epoch,
                    "wrapped_key": wrapped_key,
                    "state": sealed_state,
                }
                pqc_crypto._atomic_write_bytes(cache_path, json.dumps(envelope).encode("utf-8"))
                stored_items_count = len(sessions_history)
            except Exception as e:
                logging.error(f"[Session Rotation] Failed to store session state: {e}")

            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    envelope = json.load(f)
                master_key = SerenityKeyVault.get_master_key()
                unwrapped_key = pqc_crypto.secret_v2_decrypt(
                    envelope["wrapped_key"],
                    master_key,
                    field_ctx=f"session_epoch:{envelope['epoch']}",
                )
                decrypted_str = pqc_crypto.secret_v2_decrypt(
                    envelope["state"],
                    unwrapped_key,
                    field_ctx=f"session_state:{envelope['epoch']}",
                ).decode("utf-8")
                restored = json.loads(decrypted_str)
                if isinstance(restored, dict):
                    if "sessions_history" in restored and isinstance(restored["sessions_history"], dict):
                        sessions_history.update(restored["sessions_history"])
                    if "workspace_queues" in restored and isinstance(restored["workspace_queues"], dict):
                        for k, v in restored["workspace_queues"].items():
                            global_workspace_queue.queues[k] = v
            except Exception as e:
                logging.error(f"[Session Rotation] Failed to restore session state: {e}")

        logging.info(f"[Security] Session rotated to Epoch {cls.rotation_epoch} (store_and_resume={store_and_resume}).")
        return {
            "epoch": cls.rotation_epoch,
            "key_created_at": cls.key_created_at,
            "epoch_key_fp": epoch_key_fp,
            "stored_and_resumed": store_and_resume,
            "stored_sessions_count": stored_items_count,
            "notice": "Session state preserved. Per-epoch 32B session key rotated successfully.",
        }

    @classmethod
    def get_status(cls) -> Dict[str, Any]:
        now = time.time()
        idle_duration = now - cls.last_client_activity
        key_age_seconds = now - cls.key_created_at
        epoch_key = cls.ensure_session_key()
        return {
            "rotation_epoch": cls.rotation_epoch,
            "key_created_at": cls.key_created_at,
            "key_age_seconds": round(key_age_seconds, 2),
            "epoch_key_fp": hashlib.sha256(epoch_key).hexdigest()[:16],
            "idle_duration_seconds": round(idle_duration, 2),
            "idle_threshold_minutes": cls.idle_minutes,
            "max_age_hours": cls.max_age_hours,
            "pending_rotation_notice": cls.pending_rotation_notice,
            "hardware_binding": "Windows DPAPI + HKDF-SHA256 + AES-256-GCM (pqc_v2)",
        }

    @classmethod
    def check_downtime_and_rotate(cls) -> None:
        now = time.time()
        idle_seconds = now - cls.last_client_activity
        key_age_seconds = now - cls.key_created_at
        if idle_seconds >= cls.idle_minutes * 60 and key_age_seconds >= cls.max_age_hours * 3600:
            cls.rotate(store_and_resume=True)


class SessionRotationMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        SessionRotationManager.record_activity()
        response = await call_next(request)
        return response
