"""CORS, PQC/Bearer enforcement middleware, and token-redacting access log filter."""

import hashlib
import hmac
import logging
import os
import time
import uuid

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from serenity_core import state
from serenity_core.security.vault import LOCAL_API_KEY, get_expected_mcp_token, raw_env_key

ALLOWED_ORIGIN_REGEX = r"^(vscode-webview://.*|https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?)$"
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
_PUBLIC_EXEMPT_PATHS = {
    "/health",
    "/v1/health",
    "/.well-known/oauth-protected-resource",
}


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
        pqc_signature = request.headers.get("X-PQC-Signature")
        timestamp_str = request.headers.get("X-PQC-Timestamp")
        pqc_verified = False

        if pqc_signature or timestamp_str:
            try:
                ts = float(timestamp_str or "0")
                if abs(time.time() - ts) > 30:
                    return JSONResponse(status_code=401, content={"detail": "Request expired / Replay detected."})
                mac_bytes = uuid.getnode().to_bytes(8, byteorder="big")
                expected_sig = hashlib.sha3_512(
                    mac_bytes + str(int(ts)).encode("utf-8") + self.secret_key.encode("utf-8")
                ).hexdigest()
                if not hmac.compare_digest(pqc_signature or "", expected_sig):
                    return JSONResponse(status_code=401, content={"detail": "Cryptographic Identity Mismatch."})
                pqc_verified = True
            except Exception as e:
                return JSONResponse(status_code=401, content={"detail": f"PQC Signature Verification Failed: {str(e)}"})

        client_host = getattr(request.client, "host", "") if request.client else ""
        enforce_pqc = os.environ.get("ENFORCE_PQC_AUTH", "false").lower() in ("true", "1", "yes")

        if client_host not in _LOCAL_HOSTS or enforce_pqc:
            path = request.url.path
            is_public = (
                request.method == "OPTIONS"
                or path in _PUBLIC_EXEMPT_PATHS
                or path.startswith("/.well-known/oauth-protected-resource/")
            )
            if path == "/mcp" and request.method == "GET":
                if os.environ.get("ENFORCE_MCP_AUTH", "false").lower() not in ("true", "1", "yes"):
                    is_public = True

            if not is_public and not pqc_verified:
                provided_token = _extract_bearer_or_api_token(request)
                expected_mcp = get_expected_mcp_token()
                valid_tokens = [tok for tok in (expected_mcp, LOCAL_API_KEY, raw_env_key, self.secret_key) if tok]
                matched = any(hmac.compare_digest(provided_token, v) for v in valid_tokens)
                if not provided_token or not matched:
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Unauthorized: Valid Bearer token or PQC signature required."},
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
