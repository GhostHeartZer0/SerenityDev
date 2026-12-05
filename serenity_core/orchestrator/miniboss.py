"""
MiniBoss Lightweight Router for SerenityIDE.
Sits above ModularRegistry/OrchestrationManager as a fast dispatcher for task-specific lightweight workflows.
"""

import re
from enum import Enum, auto
from typing import Any, Dict, List, Optional, Tuple

from serenity_core.orchestrator.autonomy import (
    IntentProfiler,
    QueryProfile,
)
from serenity_core import state


class TaskWeight(Enum):
    UTILITY = auto()     # Low latency, e.g., FIM, simple rename
    SEARCH = auto()      # Repo-wide lookup/semantic search
    DRAFTING = auto()    # Single-purpose drafting (commit msg, short refactor)
    COMPLEX = auto()     # Multi-step, multi-file, reasoning-heavy

    @classmethod
    def from_profile(cls, profile: QueryProfile, text: str) -> "TaskWeight":
        q = text.lower()
        # Rule 1: If it's a very short prompt and high speed preference, it's UTILITY
        if profile.speed_preference > 0.7 and len(q) < 50:
            return cls.UTILITY

        # Rule 2: Search/Lookup keywords
        search_keywords = ("search", "where", "find", "locate", "list", "grep", "what is", "which")
        if profile.factual_need > 0.6 or any(k in q for k in search_keywords):
            return cls.SEARCH

        # Rule 3: Drafting/Commit keywords
        drafting_keywords = ("commit", "message", "write", "draft", "suggest", "refactor this")
        if profile.reasoning_complexity < 0.5 and any(k in q for k in drafting_keywords):
            return cls.DRAFTING

        # Rule 4: Complex reasoning or multi-file mentions
        if (profile.reasoning_complexity > 0.5 or "and" in q or "all" in q or "files" in q) and profile.coordination_need > 0.3:
            return cls.COMPLEX

        return cls.DRAFTING  # Default to drafting for ambiguous short tasks


class MiniBoss:
    """
    Lightweight dispatcher that routes by task weight.
    
    Routing Logic:
    - UTILITY -> E2B (Fast FIM/Routing)
    - SEARCH   -> E4B + TurboVecIndex (Repo-wide lookup)
    - DRAFTING -> E2B (Commit drafting/Simple refactor)
    - COMPLEX  -> OrchestrationManager (W1, W2, etc.)
    """

    @staticmethod
    def route_task(prompt: str) -> Tuple[TaskWeight, str]:
        """Determines weight and returns (weight, recommended_model_role)."""
        if MiniBoss.is_git_workflow(prompt):
            return TaskWeight.DRAFTING, "E2B"

        profile = IntentProfiler.profile(prompt)
        weight = TaskWeight.from_profile(profile, prompt)

        if weight == TaskWeight.UTILITY:
            return weight, "E2B"
        elif weight == TaskWeight.SEARCH:
            return weight, "E4B"
        elif weight == TaskWeight.DRAFTING:
            return weight, "E2B"
        else:
            # Delegate to the heavy orchestration manager (W1-W4)
            return weight, "ORCHESTRATOR"

    @staticmethod
    def resolve_role_model(role: str) -> Optional[str]:
        """Resolve an abstract MiniBoss role (E2B, E4B, ORCHESTRATOR) to a configured model name."""
        extra = state.get_attr("extra_roles", state.extra_roles) or {}
        if role == "E2B":
            return extra.get("low_latency_router") or state.get_attr("FIM_MODEL", state.FIM_MODEL)
        if role == "E4B":
            return extra.get("wide_context_reader") or state.get_attr("SUPERVISOR_LOW_MODEL", state.SUPERVISOR_LOW_MODEL)
        if role == "ORCHESTRATOR":
            return state.get_attr("CURRENT_MODEL", state.CURRENT_MODEL)
        return None

    @staticmethod
    def select_slot_and_model(prompt: str, allow_model_swap: bool = False) -> Dict[str, Any]:
        """Select inference slot (:8081 if warm, else active :8080) without thrashing VRAM."""
        weight, role = MiniBoss.route_task(prompt)
        primary_model = (
            state.get_attr("active_llama_server_model_name", None)
            or state.get_attr("CURRENT_MODEL", state.CURRENT_MODEL)
        )
        fim_proc = state.get_attr("fim_llama_server_process", None)
        fim_status = str(state.get_attr("fim_slot_status", "idle"))
        fim_warm = fim_proc is not None and fim_proc.poll() is None and fim_status.startswith("online")

        if weight in (TaskWeight.UTILITY, TaskWeight.SEARCH, TaskWeight.DRAFTING):
            if fim_warm:
                return {
                    "weight": weight.name,
                    "role": role,
                    "port": 8081,
                    "model": state.get_attr("FIM_MODEL", state.FIM_MODEL),
                    "swap_model": False,
                    "reason": "warm_secondary_slot",
                }
            if allow_model_swap:
                target_model = MiniBoss.resolve_role_model(role) or primary_model
                return {
                    "weight": weight.name,
                    "role": role,
                    "port": 8080,
                    "model": target_model,
                    "swap_model": target_model != primary_model,
                    "reason": "opt_in_model_swap",
                }
            return {
                "weight": weight.name,
                "role": role,
                "port": 8080,
                "model": primary_model,
                "swap_model": False,
                "reason": "active_primary_fallback",
            }

        return {
            "weight": weight.name,
            "role": role,
            "port": 8080,
            "model": primary_model,
            "swap_model": False,
            "reason": "complex_orchestrator",
        }

    @staticmethod
    def is_git_workflow(prompt: str) -> bool:
        """Checks if the prompt is a native Git AI workflow request."""
        q = prompt.lower()
        git_triggers = (
            "commit message", "staged diff", "conflict", "merge", 
            "conventional commit", "review diff", "resolve conflict"
        )
        return any(trigger in q for trigger in git_triggers)

    @staticmethod
    def get_git_workflow_type(prompt: str) -> Optional[str]:
        """Identifies specific Git workflow type."""
        q = prompt.lower()
        if "commit" in q or "message" in q:
            return "COMMIT_MESSAGE"
        if "diff" in q or "review" in q or "staged" in q:
            return "DIFF_REVIEW"
        if "conflict" in q or "merge" in q or "resolve" in q:
            return "CONFLICT_RESOLUTION"
        return None
