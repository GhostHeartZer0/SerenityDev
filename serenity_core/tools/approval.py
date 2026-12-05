"""Interactive terminal command approval broker and allowlist matching."""

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from serenity_core import state
from serenity_core.tools.executor import COMMAND_RULES, is_command_allowed, split_command_statements


def is_command_catastrophic(command_line: str) -> bool:
    """Return True if any statement matches an explicit blacklist rule in COMMAND_RULES."""
    for stmt in split_command_statements(command_line):
        stmt = stmt.strip()
        if not stmt:
            continue
        for pattern, allowed in COMMAND_RULES:
            if not allowed and re.search(pattern, stmt, re.I):
                return True
    return False


def is_command_preapproved(command_line: str) -> bool:
    """Return True if command passes static whitelist OR user-approved regex patterns."""
    if is_command_catastrophic(command_line):
        return False
    if is_command_allowed(command_line):
        return True
    patterns = state.get_attr("approved_command_patterns", state.approved_command_patterns) or []
    for raw_pat in patterns:
        try:
            if re.search(str(raw_pat), command_line, re.I):
                return True
        except re.error:
            continue
    return False


@dataclass
class PendingApproval:
    approval_id: str
    command: str
    cwd: str
    workspace_dir: Optional[str] = None
    kind: str = "command"  # command | dynamic_tool
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: str = "deny"  # allow_once | allow_pattern | deny
    pattern: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "command": self.command,
            "cwd": self.cwd,
            "workspace_dir": self.workspace_dir,
            "kind": self.kind,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


class CommandApprovalBroker:
    """Coordinates async command approval between orchestration loop and IDE UI."""

    def __init__(self) -> None:
        self._pending: Dict[str, PendingApproval] = {}
        self.ide_client_last_seen: float = 0.0

    def mark_ide_active(self) -> None:
        self.ide_client_last_seen = time.time()

    def is_ide_connected(self, max_age_sec: float = 30.0) -> bool:
        return (time.time() - self.ide_client_last_seen) <= max_age_sec

    def create_pending(
        self,
        command: str,
        cwd: str,
        workspace_dir: Optional[str] = None,
        kind: str = "command",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PendingApproval:
        aid = f"apr_{uuid.uuid4().hex[:10]}"
        item = PendingApproval(
            approval_id=aid,
            command=command,
            cwd=cwd,
            workspace_dir=workspace_dir,
            kind=kind,
            metadata=dict(metadata or {}),
        )
        self._pending[aid] = item
        return item

    async def wait_for_decision(self, item: PendingApproval, timeout: float = 120.0) -> Tuple[bool, str]:
        try:
            await asyncio.wait_for(item.event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(item.approval_id, None)
            return False, "timeout"

        self._pending.pop(item.approval_id, None)
        if item.decision in ("allow_once", "allow_pattern"):
            if item.decision == "allow_pattern" and item.pattern:
                pats = list(state.get_attr("approved_command_patterns", state.approved_command_patterns) or [])
                if item.pattern not in pats:
                    pats.append(item.pattern)
                    state.set_attr("approved_command_patterns", pats)
                    state.save_server_config()
            return True, item.decision
        return False, "deny"

    def resolve_approval(self, approval_id: str, decision: str, pattern: Optional[str] = None) -> bool:
        item = self._pending.get(approval_id)
        if not item:
            return False
        dec = str(decision or "deny").strip().lower()
        if dec not in ("allow_once", "allow_pattern", "deny"):
            dec = "deny"
        item.decision = dec
        item.pattern = pattern.strip() if isinstance(pattern, str) and pattern.strip() else None
        item.event.set()
        return True

    def list_pending(self) -> List[Dict[str, Any]]:
        now = time.time()
        stale = [k for k, v in self._pending.items() if now - v.created_at > 300.0]
        for k in stale:
            self._pending.pop(k, None)
        return [v.to_dict() for v in self._pending.values()]


global_approval_broker = CommandApprovalBroker()
