"""Circuit breaker, context compaction, and workspace-aware prompt queue."""

import asyncio
import os
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple


class WorkspaceQueueBusy(Exception):
    """Raised when a non-blocking FIM request encounters a busy workspace bucket."""


class CircuitBreaker:
    """Sliding-window circuit breaker for API calls and tool executions (adapted from gork-build xai-circuit-breaker)."""

    def __init__(self, failure_threshold: int = 5, recovery_timeout: float = 30.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failures: List[float] = []
        self.state = "CLOSED"  # CLOSED, OPEN, HALF-OPEN
        self.last_state_change = time.time()

    def record_success(self) -> None:
        self.failures.clear()
        self.state = "CLOSED"

    def record_failure(self) -> None:
        now = time.time()
        self.failures.append(now)
        self.failures = [t for t in self.failures if now - t <= 60.0]
        if len(self.failures) >= self.failure_threshold:
            self.state = "OPEN"
            self.last_state_change = now

    def allow_request(self) -> bool:
        now = time.time()
        if self.state == "OPEN":
            if now - self.last_state_change > self.recovery_timeout:
                self.state = "HALF-OPEN"
                return True
            return False
        return True


class WorkspaceQueue:
    """Session & workspace-aware prompt queue manager (adapted from gork-build xai-prompt-queue)."""

    def __init__(self):
        self.queues: Dict[str, List[Dict[str, Any]]] = {}
        self.running_prompts: Dict[str, Optional[str]] = {}
        self._locks: Dict[Tuple[int, str], asyncio.Lock] = {}

    @staticmethod
    def resolve_bucket(workspace_dir: Optional[str], session_id: Optional[str] = None) -> str:
        if workspace_dir and isinstance(workspace_dir, str) and workspace_dir.strip():
            return f"ws:{os.path.normcase(os.path.abspath(workspace_dir.strip()))}"
        return (session_id or "default").strip() or "default"

    def _get_lock(self, bucket_id: str) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, bucket_id)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def is_busy(self, bucket_id: str) -> bool:
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            return bool(self.running_prompts.get(bucket_id))
        lock = self._locks.get((loop_id, bucket_id))
        return bool(lock and lock.locked())

    def prune_stale(self, bucket_id: str, max_age_sec: float = 300.0) -> int:
        entries = self.queues.get(bucket_id)
        if not entries:
            return 0
        now = time.time()
        kept = [e for e in entries if (now - float(e.get("timestamp", now))) <= max_age_sec]
        removed = len(entries) - len(kept)
        if removed:
            self.queues[bucket_id] = kept
        return removed

    def enqueue(self, session_id: str, prompt_id: str, text: str, kind: str = "user") -> Dict[str, Any]:
        if session_id not in self.queues:
            self.queues[session_id] = []
        if kind == "fim":
            self.queues[session_id] = [e for e in self.queues[session_id] if e.get("kind") != "fim"]
        entry = {"id": prompt_id, "text": text, "kind": kind, "timestamp": time.time()}
        self.queues[session_id].append(entry)
        return entry

    def dequeue(self, session_id: str) -> Optional[Dict[str, Any]]:
        if session_id in self.queues and self.queues[session_id]:
            item = self.queues[session_id].pop(0)
            self.running_prompts[session_id] = item["id"]
            return item
        self.running_prompts[session_id] = None
        return None

    def clear_queue(self, session_id: str) -> None:
        if session_id in self.queues:
            self.queues[session_id].clear()

    def get_status(self, session_id: str) -> Dict[str, Any]:
        return {
            "session_id": session_id,
            "running_prompt_id": self.running_prompts.get(session_id),
            "pending_count": len(self.queues.get(session_id, [])),
        }

    def summary(self) -> Dict[str, Any]:
        buckets = set(self.queues.keys()) | set(self.running_prompts.keys())
        return {
            "active_buckets": sum(1 for b in buckets if self.running_prompts.get(b)),
            "total_pending": sum(len(self.queues.get(b, [])) for b in buckets),
            "buckets": {b: self.get_status(b) for b in sorted(buckets)},
        }

    @asynccontextmanager
    async def acquire(
        self, bucket_id: str, prompt_id: str, text: str, kind: str = "user"
    ) -> AsyncIterator[Dict[str, Any]]:
        self.prune_stale(bucket_id)
        lock = self._get_lock(bucket_id)
        if kind == "fim" and lock.locked():
            raise WorkspaceQueueBusy(f"Bucket '{bucket_id}' is busy")
        entry = self.enqueue(bucket_id, prompt_id, text, kind=kind)
        await lock.acquire()
        try:
            active_item = self.dequeue(bucket_id) or entry
            yield active_item
        finally:
            self.running_prompts[bucket_id] = None
            lock.release()


def truncate_tool_output(text: str, max_chars: int = 7000) -> str:
    """Caps tool output to a token-safe character budget with an explicit truncation marker."""
    if not text or len(text) <= max_chars:
        return text or ""
    omitted = len(text) - max_chars
    return f"{text[:max_chars]}\n... [Truncated {omitted} chars to fit context budget] ..."


def trim_context_tool_pairs(
    messages: List[Dict[str, str]], max_items: int = 24, max_tokens: Optional[int] = None
) -> List[Dict[str, str]]:
    """Context compaction helper: preserves leading system/user turns and trims oldest tail pairs without orphaning tool responses."""
    if not messages:
        return messages
    pin_count = 2 if (len(messages) >= 2 and messages[0].get("role") == "system") else 1
    pinned = list(messages[:pin_count])
    tail = list(messages[pin_count:])

    if max_items > pin_count and len(pinned) + len(tail) > max_items:
        keep_tail = max(0, max_items - len(pinned))
        tail = tail[-keep_tail:] if keep_tail > 0 else []

    def _is_orphan_tool_msg(msg: Dict[str, str]) -> bool:
        c = msg.get("content", "")
        return (
            msg.get("role") == "tool"
            or "[System Tool Response]" in c
            or "[Tool Response]" in c
            or "[System Loop Guard]" in c
        )

    while tail and _is_orphan_tool_msg(tail[0]):
        tail.pop(0)

    if max_tokens is not None and max_tokens > 0:
        while len(tail) > 2:
            est_tokens = sum(len(str(m.get("content", ""))) for m in (pinned + tail)) // 4
            if est_tokens <= max_tokens:
                break
            tail.pop(0)
            while tail and _is_orphan_tool_msg(tail[0]):
                tail.pop(0)

    return pinned + tail


global_circuit_breaker = CircuitBreaker()
global_workspace_queue = WorkspaceQueue()
