"""Headless TriAttentionScorer, TurboQuantCache, and KVManager.

Ported from Environment M System/tri_attention_core.py and System/kv_manager.py.
"""

import logging
import math
from typing import Any, Dict, List


class TriAttentionScorer:
    """Trigonometric KV sparsity scorer preserving system/root and recent context."""

    def __init__(self, budget_ratio: float = 0.5):
        self.budget_ratio = max(0.1, min(0.9, float(budget_ratio)))

    def _trig_score(self, index: int, total: int) -> float:
        if total <= 1:
            return 1.0
        pos = index / (total - 1)
        base_curve = math.cos(math.pi * pos) ** 2
        ripple = 0.1 * math.sin(10 * math.pi * pos) ** 2
        return base_curve + ripple

    def score_messages(self, messages: List[Dict[str, Any]]) -> List[float]:
        scores: List[float] = []
        total = len(messages)
        for i, msg in enumerate(messages):
            if msg.get("role") == "system":
                scores.append(100.0)
                continue
            if i >= total - 2:
                scores.append(10.0 + self._trig_score(i, total))
                continue
            score = self._trig_score(i, total)
            content = str(msg.get("content", ""))
            if msg.get("role") == "assistant" and len(content) < 50:
                score *= 0.5
            scores.append(score)
        return scores

    def select_top_k_indices(self, scores: List[float], budget_count: int) -> List[int]:
        if budget_count >= len(scores):
            return list(range(len(scores)))
        sorted_by_score = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        return sorted(sorted_by_score[:budget_count])


class TurboQuantCache:
    """Normalizes KV cache quantization profiles and estimates relative VRAM footprint."""

    BYTES_PER_ELEM: Dict[str, float] = {
        "f16": 2.0,
        "fp16": 2.0,
        "q8_0": 1.0625,
        "q5_1": 0.75,
        "q5_0": 0.6875,
        "q4_0": 0.5625,
        "turbo4_tcq": 0.5625,
        "turbo3_tcq": 0.4375,
        "turbo2_tcq": 0.3125,
    }

    @classmethod
    def normalize_llama_server_type(cls, cache_type: str) -> str:
        cleaned = (cache_type or "f16").strip().lower()
        if "turbo" in cleaned:
            return "q4_0"
        if cleaned in cls.BYTES_PER_ELEM:
            return "f16" if cleaned == "fp16" else cleaned
        return "f16"

    @classmethod
    def compression_ratio(cls, cache_type_k: str, cache_type_v: str) -> float:
        bk = cls.BYTES_PER_ELEM.get((cache_type_k or "f16").lower(), 2.0)
        bv = cls.BYTES_PER_ELEM.get((cache_type_v or "f16").lower(), 2.0)
        return round((bk + bv) / 4.0, 3)


class KVManager:
    """Manages context window scaling and TriAttention budget enforcement."""

    CTX_LADDER = (
        2048, 4096, 6144, 8192, 12288, 16384, 24576, 32768, 40860,
        49152, 57344, 65536, 81920, 98304, 114688, 131072, 163840, 196608, 229376, 262144,
    )

    def __init__(self, max_context_tokens: int = 16384, prune_ratio: float = 0.75):
        self.max_context_tokens = max(2048, int(max_context_tokens or 16384))
        self.prune_ratio = max(0.2, min(0.95, float(prune_ratio)))
        self.scorer = TriAttentionScorer(budget_ratio=self.prune_ratio)
        self.logger = logging.getLogger("KVManager")

    def set_max_context(self, max_context_tokens: int) -> None:
        self.max_context_tokens = max(2048, int(max_context_tokens or 16384))

    @classmethod
    def compute_scaled_context(
        cls,
        current_ctx: int,
        required_tokens: int,
        mode: str = "step_up",
        max_cap: int = 262144,
    ) -> int:
        cur = max(2048, int(current_ctx or 4096))
        req = max(cur + 1, int(required_tokens))
        m = str(mode or "step_up").lower().strip()

        if m == "2x":
            target = cur
            while target < req and target < max_cap:
                target *= 2
            for step in cls.CTX_LADDER:
                if step >= target:
                    return min(max_cap, step)
            return min(max_cap, target)

        if m == "step_up":
            next_steps = [s for s in cls.CTX_LADDER if s > cur]
            for step in next_steps:
                if step >= req:
                    return min(max_cap, step)
            return min(max_cap, next_steps[-1] if next_steps else max_cap)

        for step in cls.CTX_LADDER:
            if step >= req and step > cur:
                return min(max_cap, step)
        return min(max_cap, max(cur, req))

    @staticmethod
    def _estimate_tokens(content: Any) -> int:
        if isinstance(content, str):
            return max(1, len(content) // 4)
        if isinstance(content, list):
            total = 0
            for item in content:
                if isinstance(item, dict):
                    if item.get("type") in ("image_url", "input_audio"):
                        total += 576
                    else:
                        txt = item.get("text", "") or str(item.get("image_url", ""))
                        total += len(str(txt)) // 4
                else:
                    total += len(str(item)) // 4
            return max(1, total)
        return 1

    def get_messages_token_count(self, messages: List[Dict[str, Any]]) -> int:
        return sum(self._estimate_tokens(msg.get("content", "")) for msg in messages)

    def enforce_kv_budget(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Prunes middle turns via TriAttentionScorer when token count exceeds 90% of max_context_tokens."""
        if not messages:
            return messages
        current_tokens = self.get_messages_token_count(messages)
        trigger_threshold = int(self.max_context_tokens * 0.9)
        if current_tokens < trigger_threshold:
            return messages

        target_tokens = int(self.max_context_tokens * self.prune_ratio)
        scores = self.scorer.score_messages(messages)
        last_idx = len(messages) - 1
        sorted_indices = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)

        kept_indices: set[int] = set()
        tokens_accumulated = 0

        for idx in sorted_indices:
            msg = messages[idx]
            msg_tokens = self._estimate_tokens(msg.get("content", ""))
            is_mandatory = msg.get("role") == "system" or idx == last_idx
            if tokens_accumulated + msg_tokens <= target_tokens or is_mandatory:
                kept_indices.add(idx)
                tokens_accumulated += msg_tokens

        # Keep adjacent assistant/tool-response pairs intact
        for idx in list(kept_indices):
            content_str = str(messages[idx].get("content", ""))
            if "[System Tool Response]" in content_str or "[Tool Result" in content_str:
                if idx > 0 and (idx - 1) not in kept_indices:
                    kept_indices.add(idx - 1)

        return [messages[i] for i in sorted(kept_indices)]
