"""Socket-level Offline / Air-Gap Mode interceptor for SerenityCore.

Ported from Environment M System/network_guard.py: blocks all non-loopback
outbound TCP/UDP connections and external DNS lookups when active while
preserving 127.0.0.1 / localhost / ::1 / local IPC.
"""

import socket
from typing import Any

_OFFLINE_MODE_ACTIVE = False
_ORIGINAL_SOCKET_CONNECT = socket.socket.connect
_ORIGINAL_SOCKET_CONNECT_EX = socket.socket.connect_ex
_ORIGINAL_SOCKET_SENDTO = socket.socket.sendto
_ORIGINAL_CREATE_CONNECTION = socket.create_connection
_ORIGINAL_GETADDRINFO = socket.getaddrinfo

_LOOPBACK_HOSTS = {
    "127.0.0.1",
    "localhost",
    "::1",
    "::ffff:127.0.0.1",
    "0.0.0.0",
    "testclient",
}


def _is_loopback(address: Any) -> bool:
    """Return True for loopback hosts or non-INET (Unix/pipe) addresses."""
    try:
        if not isinstance(address, (tuple, list, str)):
            # Non-INET socket addresses (e.g., AF_UNIX / Windows named pipe / None)
            return True
        if isinstance(address, (tuple, list)):
            if len(address) == 0:
                return True
            host = address[0]
        else:
            host = address
        if not isinstance(host, str):
            return True
        norm = host.strip().lower()
        if not norm:
            return True
        return norm in _LOOPBACK_HOSTS or norm.startswith("127.")
    except Exception:
        return False


def _guarded_connect(self: socket.socket, address: Any):
    if _OFFLINE_MODE_ACTIVE and not _is_loopback(address):
        raise PermissionError(
            f"[OFFLINE MODE] External network connection to {address} blocked by policy."
        )
    return _ORIGINAL_SOCKET_CONNECT(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any):
    if _OFFLINE_MODE_ACTIVE and not _is_loopback(address):
        raise PermissionError(
            f"[OFFLINE MODE] External network connect_ex to {address} blocked by policy."
        )
    return _ORIGINAL_SOCKET_CONNECT_EX(self, address)


def _guarded_sendto(self: socket.socket, data: Any, *args: Any):
    if _OFFLINE_MODE_ACTIVE and args:
        address = args[-1]
        if address is not None and not _is_loopback(address):
            raise PermissionError(
                f"[OFFLINE MODE] External UDP sendto to {address} blocked by policy."
            )
    return _ORIGINAL_SOCKET_SENDTO(self, data, *args)


def _guarded_create_connection(
    address: Any,
    timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,
    source_address: Any = None,
):
    if _OFFLINE_MODE_ACTIVE and not _is_loopback(address):
        raise PermissionError(
            f"[OFFLINE MODE] External connection creation to {address} blocked by policy."
        )
    return _ORIGINAL_CREATE_CONNECTION(address, timeout=timeout, source_address=source_address)


def _guarded_getaddrinfo(
    host: Any,
    port: Any,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
):
    if _OFFLINE_MODE_ACTIVE and host not in (None, "") and not _is_loopback(host):
        raise PermissionError(
            f"[OFFLINE MODE] External DNS resolution for '{host}' blocked by policy."
        )
    return _ORIGINAL_GETADDRINFO(host, port, family, type, proto, flags)


def enable_offline_mode() -> None:
    """Activate socket-level Air-Gap mode, blocking external network traffic."""
    global _OFFLINE_MODE_ACTIVE
    _OFFLINE_MODE_ACTIVE = True
    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
    socket.socket.sendto = _guarded_sendto  # type: ignore[method-assign]
    socket.create_connection = _guarded_create_connection
    socket.getaddrinfo = _guarded_getaddrinfo


def disable_offline_mode() -> None:
    """Restore original socket functions and deactivate Air-Gap mode."""
    global _OFFLINE_MODE_ACTIVE
    _OFFLINE_MODE_ACTIVE = False
    socket.socket.connect = _ORIGINAL_SOCKET_CONNECT  # type: ignore[method-assign]
    socket.socket.connect_ex = _ORIGINAL_SOCKET_CONNECT_EX  # type: ignore[method-assign]
    socket.socket.sendto = _ORIGINAL_SOCKET_SENDTO  # type: ignore[method-assign]
    socket.create_connection = _ORIGINAL_CREATE_CONNECTION
    socket.getaddrinfo = _ORIGINAL_GETADDRINFO


def set_offline_mode(enabled: bool) -> bool:
    """Enable or disable Air-Gap mode and return the resulting state."""
    if enabled:
        enable_offline_mode()
    else:
        disable_offline_mode()
    return _OFFLINE_MODE_ACTIVE


def is_offline_mode() -> bool:
    """Return True if Air-Gap / Offline Mode is currently active."""
    return _OFFLINE_MODE_ACTIVE
