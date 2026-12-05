"""Autonomy levels (0-7), Deep Cook stages, IntentProfiler, and OrchestrationManager.

Ported from Environment M System/autonomy_core.py and System/orchestration_manager.py.
"""

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


AUTONOMY_LEVEL_SPECS: Dict[int, Dict[str, Any]] = {
    0: {
        "level": 0,
        "name": "OBSERVE MODE",
        "allow_writes": False,
        "allow_commands": False,
        "max_loops": 6,
        "guidance": "Strictly read-only exploration. File writes and terminal commands are disabled.",
    },
    1: {
        "level": 1,
        "name": "BURN MODE",
        "allow_writes": True,
        "allow_commands": False,
        "max_loops": 8,
        "guidance": "Rapid, minimal, high-velocity pass; strip excess overhead. Terminal commands disabled.",
    },
    2: {
        "level": 2,
        "name": "SIMMER MODE",
        "allow_writes": True,
        "allow_commands": False,
        "max_loops": 12,
        "guidance": "Pinpoint fact retrieval, clean edits, strict scope discipline. Terminal commands disabled.",
    },
    3: {
        "level": 3,
        "name": "BAKE MODE",
        "allow_writes": True,
        "allow_commands": True,
        "max_loops": 16,
        "guidance": "Structured multi-phase progression, clean edits, and verified command execution.",
    },
    4: {
        "level": 4,
        "name": "SLOW COOKER MODE",
        "allow_writes": True,
        "allow_commands": True,
        "max_loops": 25,
        "guidance": "Patient, steady weighing of underlying architecture, nuance, and observed facts.",
    },
    5: {
        "level": 5,
        "name": "FURNACE MODE",
        "allow_writes": True,
        "allow_commands": True,
        "max_loops": 40,
        "guidance": "Maximum-heat technical deduction and rigorous test/build verification.",
    },
    6: {
        "level": 6,
        "name": "TRANSCENDENT MODE",
        "allow_writes": True,
        "allow_commands": True,
        "max_loops": 75,
        "guidance": "Holistic cross-level synthesis integrating speed, search, structure, and multi-worker delegation.",
    },
    7: {
        "level": 7,
        "name": "DEEP COOK",
        "allow_writes": True,
        "allow_commands": True,
        "max_loops": 1000,
        "guidance": "Full autonomous multi-cycle execution with exhaustive verification until completion.",
    },
}


def clamp_autonomy_level(level: Any) -> int:
    try:
        return max(0, min(7, int(level)))
    except Exception:
        return 3


def get_autonomy_spec(level: Any) -> Dict[str, Any]:
    return dict(AUTONOMY_LEVEL_SPECS[clamp_autonomy_level(level)])


PERMISSION_LEVEL_SPECS: Dict[str, Dict[str, Any]] = {
    "read_only": {
        "id": "read_only",
        "label": "Read-Only (Observe)",
        "allow_writes": False,
        "allow_commands": False,
        "ask_commands": False,
        "max_loops": 8,
        "guidance": "Strictly read-only exploration. File writes and terminal commands are disabled.",
    },
    "edit": {
        "id": "edit",
        "label": "Edit Files (No Commands)",
        "allow_writes": True,
        "allow_commands": False,
        "ask_commands": False,
        "max_loops": 20,
        "guidance": "Scoped file inspection and edits enabled. Terminal command execution is disabled.",
    },
    "ask_command": {
        "id": "ask_command",
        "label": "Ask Before Commands",
        "allow_writes": True,
        "allow_commands": True,
        "ask_commands": True,
        "max_loops": 30,
        "guidance": "File edits enabled; non-allowlisted terminal commands require interactive user approval.",
    },
    "full_auto": {
        "id": "full_auto",
        "label": "Full Auto",
        "allow_writes": True,
        "allow_commands": True,
        "ask_commands": False,
        "max_loops": 100,
        "guidance": "Autonomous file edits and safe command execution enabled until task completion.",
    },
}

WORKFLOW_STAGES: List[Dict[str, str]] = [
    {"id": "analyze_plan", "label": "Analyze & Plan", "detail": "Inspect relevant symbols/files and outline concrete steps."},
    {"id": "review_refine", "label": "Review & Refine", "detail": "Check edge cases, constraints, and dependencies before editing."},
    {"id": "delegate_execute", "label": "Delegate & Execute", "detail": "Apply minimal clean changes directly or via W1-W4 workers."},
    {"id": "verify_modify", "label": "Verify & Modify", "detail": "Check LSP diagnostics and fix any newly introduced errors."},
    {"id": "test_document", "label": "Confirm Tests Pass & Document", "detail": "Run targeted tests and summarize verified results."},
]


def normalize_permission_level(val: Any) -> str:
    """Normalize string permission level or legacy int autonomy level (0-7)."""
    if isinstance(val, str):
        cleaned = val.strip().lower()
        if cleaned in PERMISSION_LEVEL_SPECS:
            return cleaned
        if cleaned.isdigit():
            val = int(cleaned)
    try:
        lvl = int(val)
        if lvl <= 0:
            return "read_only"
        if lvl <= 2:
            return "edit"
        if lvl <= 4:
            return "ask_command"
        return "full_auto"
    except Exception:
        return "ask_command"


def get_permission_spec(val: Any) -> Dict[str, Any]:
    return dict(PERMISSION_LEVEL_SPECS[normalize_permission_level(val)])


def format_workflow_guidance(enabled: bool) -> str:
    """Return optional 5-stage workflow prompt directive when enabled."""
    if not enabled:
        return ""
    lines = ["Optional 5-Stage Workflow Enabled:"]
    for idx, st in enumerate(WORKFLOW_STAGES, start=1):
        lines.append(f"{idx}. {st['label']}: {st['detail']}")
    return "\n".join(lines)


@dataclass
class QueryProfile:
    factual_need: float = 0.0
    reasoning_complexity: float = 0.0
    speed_preference: float = 0.0
    coordination_need: float = 0.0


@dataclass
class DecisionTrace:
    query_profile: QueryProfile
    recommended_worker: str
    autonomy_level: int
    stage_name: str
    rationale: str
    timestamp: float = field(default_factory=time.time)


class IntentProfiler:
    """Extracts feature scores from user queries for worker routing."""

    FACTUAL_PATTERNS = (
        r"\b(find|search|where|list|locate|grep|semantic|read|inspect|status)\b",
    )
    REASONING_PATTERNS = (
        r"\b(architect|design|refactor|debug|explain|why|how|optimize|plan|fix|implement)\b",
    )
    SPEED_PATTERNS = (
        r"\b(quick|brief|short|tldr|fast|one-liner|rename)\b",
    )

    @classmethod
    def profile(cls, query: str) -> QueryProfile:
        q = (query or "").lower().strip()
        fact_hits = sum(len(re.findall(p, q)) for p in cls.FACTUAL_PATTERNS)
        reason_hits = sum(len(re.findall(p, q)) for p in cls.REASONING_PATTERNS)
        speed_hits = sum(len(re.findall(p, q)) for p in cls.SPEED_PATTERNS)

        factual = min(1.0, fact_hits * 0.35)
        reasoning = min(1.0, reason_hits * 0.35 + (0.2 if len(q) > 140 else 0.0))
        speed = min(1.0, speed_hits * 0.5 + (0.25 if len(q) < 40 and reasoning < 0.2 else 0.0))
        coord = min(1.0, (factual + reasoning) * 0.5)
        return QueryProfile(
            factual_need=round(factual, 3),
            reasoning_complexity=round(reasoning, 3),
            speed_preference=round(speed, 3),
            coordination_need=round(coord, 3),
        )


class OrchestrationManager:
    """Recommends worker specialization (W1-W4) and records DecisionTrace."""

    @staticmethod
    def recommend_worker(query: str, autonomy_level: int = 3) -> DecisionTrace:
        spec = get_autonomy_spec(autonomy_level)
        prof = IntentProfiler.profile(query)
        q_low = (query or "").lower()

        if any(k in q_low for k in ("test", "verify", "audit", "security", "lint")):
            worker = "W4"
            rationale = "Verification/audit intent routed to W4."
        elif prof.reasoning_complexity >= 0.5 and any(k in q_low for k in ("architect", "design", "plan", "refactor")):
            worker = "W1"
            rationale = "High architectural reasoning routed to W1."
        elif prof.speed_preference >= 0.45 and prof.reasoning_complexity < 0.35:
            worker = "W3"
            rationale = "Fast utility/search intent routed to W3."
        else:
            worker = "W2"
            rationale = "Code synthesis/implementation routed to W2."

        return DecisionTrace(
            query_profile=prof,
            recommended_worker=worker,
            autonomy_level=spec["level"],
            stage_name=spec["name"],
            rationale=rationale,
        )
