"""CORS, PQC v2 / Bearer enforcement middleware, and token-redacting access log filter."""

import hmac
import logging
import os
import threading
import time
from typing import Dict, Tuple

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from serenity_core import state
from serenity_core.security import pqc_crypto
from serenity_core.security.vault import (
    LOCAL_API_KEY,
    get_expected_mcp_token,
    get_trusted_client,
    raw_env_key,
)

ALLOWED_ORIGIN_REGEX = r"^(vscode-webview://.*|https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?)$"
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
_PUBLIC_EXEMPT_PATHS = {
    "/health",
    "/v1/health",
    "/api/pqc/identity",
    "/.well-known/oauth-protected-resource",
}
_NONCE_TTL_SECONDS = 60.0
_NONCE_LOCK = threading.Lock()
_NONCE_CACHE: Dict[Tuple[str, str], float] = {}


def _check_and_record_nonce(key_id: str, nonce: str, now_ts: float) -> bool:
    """Returns True if nonce is fresh, False if replayed within TTL window."""
    with _NONCE_LOCK:
        expired = [k for k, ts in _NONCE_CACHE.items() if (now_ts - ts) > _NONCE_TTL_SECONDS]
        for k in expired:
            del _NONCE_CACHE[k]
        cache_key = (key_id, nonce)
        if cache_key in _NONCE_CACHE:
            return False
        _NONCE_CACHE[cache_key] = now_ts
        return True


def _extract_bearer_or_api_token(request: Request) -> str:
    auth_header = request.headers.get("authorization", "").strip()
    bearer_header = request.headers.get("bearer", "").strip()
    api_key_header = request.headers.get("x-api-key", "").strip()
    token_param = request.query_params.get("token", "").strip()

    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    if auth_header:
        return auth_header
    if bearer_header:
        return bearer_header
    if api_key_header:
        return api_key_header
    if token_param:
        return token_param
    return ""


class PQCEnforcementMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, secret_key: str):
        super().__init__(app)
        self.secret_key = secret_key

    async def dispatch(self, request: Request, call_next) -> Response:
        legacy_sig = request.headers.get("X-PQC-Signature")
        sig_v2 = request.headers.get("X-PQC-Sig-V2")
        key_id = request.headers.get("X-PQC-Key-ID", "").strip()
        ts_raw = request.headers.get("X-PQC-Timestamp", "").strip()
        nonce = request.headers.get("X-PQC-Nonce", "").strip()
        pqc_verified = False
        request.state.pqc_verified = False

        if legacy_sig and not sig_v2:
            return JSONResponse(
                status_code=401,
                content={"detail": "Legacy v1 X-PQC-Signature is rejected; use X-PQC-Sig-V2."},
            )

        if sig_v2 or key_id or nonce or ts_raw:
            if not (sig_v2 and key_id and ts_raw and nonce):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Incomplete X-PQC-Sig-V2 authentication headers."},
                )
            try:
                ts_val = int(ts_raw)
            except ValueError:
                return JSONResponse(status_code=401, content={"detail": "Invalid X-PQC-Timestamp."})

            now_ts = time.time()
            if abs(now_ts - ts_val) > 30:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Request expired / timestamp skew > 30s."},
                )

            pub = get_trusted_client(key_id)
            if pub is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Untrusted or unknown X-PQC-Key-ID."},
                )

            body = await request.body()
            if not pqc_crypto.verify_http_request_v2(
                pub,
                dict(request.headers),
                request.method,
                request.url.path,
                body=body,
                max_skew_sec=30,
                now_ts=int(now_ts),
            ):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "X-PQC-Sig-V2 verification failed."},
                )

            if not _check_and_record_nonce(key_id, nonce, now_ts):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Replay detected: duplicate X-PQC-Nonce."},
                )

            pqc_verified = True
            request.state.pqc_verified = True
            request.state.pqc_key_id = key_id

        client_host = getattr(request.client, "host", "") if request.client else ""
        enforce_pqc = os.environ.get("ENFORCE_PQC_AUTH", "false").lower() in ("true", "1", "yes")
        path = request.url.path

        if client_host not in _LOCAL_HOSTS or enforce_pqc:
            is_public = (
                request.method == "OPTIONS"
                or path in _PUBLIC_EXEMPT_PATHS
                or path.startswith("/.well-known/oauth-protected-resource/")
            )
            if path == "/mcp" and request.method == "GET":
                if os.environ.get("ENFORCE_MCP_AUTH", "false").lower() not in ("true", "1", "yes"):
                    is_public = True

            # Client registration on loopback may authenticate with Bearer/API key to bootstrap its pubkey
            if path == "/api/pqc/register-client" and client_host in _LOCAL_HOSTS:
                is_public = True

            if not is_public and not pqc_verified:
                if enforce_pqc:
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Unauthorized: Valid X-PQC-Sig-V2 signature required."},
                    )
                provided_token = _extract_bearer_or_api_token(request)
                expected_mcp = get_expected_mcp_token()
                valid_tokens = [tok for tok in (expected_mcp, LOCAL_API_KEY, raw_env_key, self.secret_key) if tok]
                matched = any(hmac.compare_digest(provided_token, v) for v in valid_tokens)
                if not provided_token or not matched:
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Unauthorized: Valid Bearer token or X-PQC-Sig-V2 signature required."},
                    )

        return await call_next(request)


class TokenRedactingAccessFilter(logging.Filter):
    """Suppresses noisy /api/status logs and redacts query-string tokens in uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg_str = record.getMessage()
        if "GET /api/status" in msg_str:
            return False
        if isinstance(record.msg, str):
            record.msg = state.redact_tokens(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    state.redact_tokens(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (state.redact_tokens(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
        return True


EndpointFilter = TokenRedactingAccessFilter
