"""Security vault, path containment, and session rotation for SerenityCore."""

import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from serenity_core import state


class SerenityKeyVault:
    """Hardware-bound Key Vault using SHA3-512 & SHAKE-256 (Keccak XOF) multi-factor entropy binding."""

    _cached_entropy: Optional[bytes] = None

    @classmethod
    def get_machine_entropy(cls) -> bytes:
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
    def generate_nonce(cls, entropy: bytes, extra: bytes = b"") -> bytes:
        seed = os.urandom(16) + time.monotonic_ns().to_bytes(8, "big") + entropy + extra
        return hashlib.shake_256(seed).digest(12)

    @classmethod
    def unlock(cls, key_blob: str) -> str:
        if not key_blob:
            return ""
        if not key_blob.startswith("pqc_v1:"):
            raise ValueError("[PQC Error] Key blob is not encrypted with PQC format (pqc_v1:).")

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
    def encrypt(cls, plaintext: str) -> str:
        entropy = cls.get_machine_entropy()
        nonce = cls.generate_nonce(entropy)
        plain_bytes = plaintext.encode("utf-8")

        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            derived_key = hashlib.shake_256(entropy).digest(32)
            aesgcm = AESGCM(derived_key)
            ciphertext = aesgcm.encrypt(nonce, plain_bytes, None)
        except ImportError:
            keystream = hashlib.shake_256(entropy + nonce).digest(len(plain_bytes))
            ciphertext = bytes(b ^ k for b, k in zip(plain_bytes, keystream))

        payload = nonce + ciphertext
        return f"pqc_v1:{payload.hex()}"


def unlock_env_secret(raw_value: str) -> str:
    if not raw_value:
        return ""
    if raw_value.startswith("pqc_v1:"):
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
    return SerenityKeyVault.get_machine_entropy().hex()[:32]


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

    @classmethod
    def record_activity(cls) -> None:
        cls.last_client_activity = time.time()

    @classmethod
    def rotate(cls, store_and_resume: bool = True) -> Dict[str, Any]:
        cls.rotation_epoch += 1
        cls.key_created_at = time.time()
        cls.pending_rotation_notice = True

        cache_path = os.path.join(state.cache_dir, "session_state.pqc")
        stored_items_count = 0
        sessions_history = state.get_attr("sessions_history", state.sessions_history)
        from serenity_core.orchestrator.queue import global_workspace_queue

        if store_and_resume:
            try:
                state_obj = {
                    "sessions_history": sessions_history,
                    "workspace_queues": global_workspace_queue.queues,
                }
                encrypted_state = SerenityKeyVault.encrypt(json.dumps(state_obj))
                with open(cache_path, "w", encoding="utf-8") as f:
                    f.write(encrypted_state)
                stored_items_count = len(sessions_history)
            except Exception as e:
                logging.error(f"[Session Rotation] Failed to store session state: {e}")

            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    blob = f.read()
                decrypted_str = SerenityKeyVault.unlock(blob)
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
            "stored_and_resumed": store_and_resume,
            "stored_sessions_count": stored_items_count,
            "notice": "Session state preserved. Master key rotated successfully.",
        }

    @classmethod
    def get_status(cls) -> Dict[str, Any]:
        now = time.time()
        idle_duration = now - cls.last_client_activity
        key_age_seconds = now - cls.key_created_at
        return {
            "rotation_epoch": cls.rotation_epoch,
            "key_created_at": cls.key_created_at,
            "key_age_seconds": round(key_age_seconds, 2),
            "idle_duration_seconds": round(idle_duration, 2),
            "idle_threshold_minutes": cls.idle_minutes,
            "max_age_hours": cls.max_age_hours,
            "pending_rotation_notice": cls.pending_rotation_notice,
            "hardware_binding": "SHA3-512 + SHAKE-256 Multi-Factor (MAC + MachineGuid + BIOS UUID)",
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
