"""Deterministic Tiered Working Memory & Context Ring-Buffer."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any


def scale_tier_budgets(n_ctx: int) -> tuple[int, int, int]:
    """Scale Tier 0 / Tier 1 / Tier 2 token budgets proportionally for active n_ctx."""
    ctx = max(4096, int(n_ctx or 16384))
    if ctx >= 80_000:
        return (8_000, 40_000, 32_000)
    return (max(512, int(ctx * 0.10)), max(2048, int(ctx * 0.50)), max(1024, int(ctx * 0.40)))


@dataclass(slots=True)
class ToolReceipt:
    """Deterministic 1-line summary replacing evicted raw tool payloads."""

    turn_id: int
    tool_name: str
    target: str
    outcome: str

    def render(self) -> str:
        return f"[Turn {self.turn_id} | {self.tool_name}({self.target}) -> {self.outcome}]"


@dataclass(slots=True)
class ToolTurn:
    """Active raw tool execution stored in Tier 1."""

    turn_id: int
    tool_name: str
    args: dict[str, Any]
    raw_output: str
    token_count: int
    target_label: str
    outcome_summary: str
    args_hash: str = field(init=False)

    def __post_init__(self) -> None:
        canonical = json.dumps(self.args, sort_keys=True, default=str)
        self.args_hash = hashlib.sha256(f"{self.tool_name}:{canonical}".encode()).hexdigest()[:12]

    def to_receipt(self) -> ToolReceipt:
        return ToolReceipt(
            turn_id=self.turn_id,
            tool_name=self.tool_name,
            target=self.target_label,
            outcome=self.outcome_summary,
        )


@dataclass
class PinnedFrame:
    """Tier 0 static/low-churn prefix for KV-cache reuse."""

    system_prompt: str
    active_objective: str
    verified_signatures: dict[str, str] = field(default_factory=dict)
    subagent_state: dict[str, Any] = field(default_factory=dict)

    def render(self) -> str:
        sig_block = "\n".join(f"### {path}\n{sigs}" for path, sigs in self.verified_signatures.items())
        return (
            f"{self.system_prompt}\n\n"
            f"## Active Objective\n{self.active_objective}\n\n"
            f"## Verified Workspace Signatures\n{sig_block or '(none)'}\n\n"
            f"## Subagent State\n{json.dumps(self.subagent_state, indent=2)}"
        )


class ContextRingBuffer:
    """Deterministic Tier 1 manager with oscillation circuit-breaking."""

    def __init__(self, max_raw_turns: int = 5, max_tier1_tokens: int = 40_000) -> None:
        self.max_raw_turns = max_raw_turns
        self.max_tier1_tokens = max_tier1_tokens
        self.receipts: list[ToolReceipt] = []
        self.raw_turns: deque[ToolTurn] = deque()
        self._tier1_tokens: int = 0
        self._last_workspace_revision: int = 0

    def check_oscillation(self, tool_name: str, args: dict[str, Any], workspace_rev: int) -> str | None:
        """
        Detects repeated identical tool calls without a workspace state change.
        Returns a forced-choice constraint string if tripped, otherwise None.
        """
        canonical = json.dumps(args, sort_keys=True, default=str)
        sig = hashlib.sha256(f"{tool_name}:{canonical}".encode()).hexdigest()[:12]

        recent_matches = [t for t in self.raw_turns if t.args_hash == sig]
        if recent_matches and workspace_rev == self._last_workspace_revision:
            self.raw_turns = deque(t for t in self.raw_turns if t.args_hash != sig)
            self._recalculate_tokens()
            return (
                f"[CIRCUIT BREAKER] `{tool_name}` with identical arguments was already executed "
                f"with no state change. Do not re-run it. Commit to a code edit, a different tool, "
                f"or report the blocker directly."
            )
        return None

    def append_turn(self, turn: ToolTurn, workspace_rev: int) -> None:
        self._last_workspace_revision = workspace_rev
        self.raw_turns.append(turn)
        self._tier1_tokens += turn.token_count
        self._evict_if_needed()

    def _evict_if_needed(self) -> None:
        while len(self.raw_turns) > self.max_raw_turns or self._tier1_tokens > self.max_tier1_tokens:
            if not self.raw_turns:
                break
            oldest = self.raw_turns.popleft()
            self._tier1_tokens -= oldest.token_count
            self.receipts.append(oldest.to_receipt())

    def _recalculate_tokens(self) -> None:
        self._tier1_tokens = sum(t.token_count for t in self.raw_turns)

    def render_tier1(self) -> str:
        receipt_block = "\n".join(r.render() for r in self.receipts)
        raw_block = "\n\n".join(
            f"### Turn {t.turn_id}: {t.tool_name}({t.target_label})\n{t.raw_output}"
            for t in self.raw_turns
        )
        return (
            f"## Historical Tool Receipts\n{receipt_block or '(none)'}\n\n"
            f"## Active Tool Outputs\n{raw_block or '(none)'}"
        )


class TieredScratchpad:
    """Tier 2 ephemeral scratchpad cleared on task-step commit."""

    def __init__(self, max_tier2_tokens: int = 32_000) -> None:
        self.max_tier2_tokens = max_tier2_tokens
        self._notes: list[tuple[str, str]] = []
        self._tokens: int = 0

    def add_note(self, key: str, content: str) -> None:
        text = str(content or "")
        tok = max(1, len(text) // 4)
        self._notes.append((str(key), text))
        self._tokens += tok
        while self._tokens > self.max_tier2_tokens and len(self._notes) > 1:
            _k, dropped = self._notes.pop(0)
            self._tokens -= max(1, len(dropped) // 4)

    def commit_step(self) -> None:
        self._notes.clear()
        self._tokens = 0

    def render_tier2(self) -> str:
        if not self._notes:
            return "(empty)"
        return "\n\n".join(f"### {k}\n{v}" for k, v in self._notes)
