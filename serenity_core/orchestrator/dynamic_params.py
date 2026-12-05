"""ModularRegistry and DynamicParamRegistry for non-destructive task-aware sampling.

Ported from Environment M System/modular_registry.py.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Tuple


class ModularRegistry:
    """Thread-safe, extensible decorator-based handler registry."""

    def __init__(self, name: str = "ModularRegistry"):
        self.name = name
        self._handlers: Dict[str, Callable[..., Any]] = {}
        self._metadata: Dict[str, Dict[str, Any]] = {}

    def register(self, key: str, handler: Optional[Callable[..., Any]] = None, **metadata: Any):
        if handler is None:
            def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                self._handlers[key] = fn
                self._metadata[key] = metadata
                return fn
            return decorator
        self._handlers[key] = handler
        self._metadata[key] = metadata
        return handler

    def get(self, key: str, default: Any = None) -> Optional[Callable[..., Any]]:
        return self._handlers.get(key, default)

    def get_metadata(self, key: str) -> Dict[str, Any]:
        return self._metadata.get(key, {})

    def has(self, key: str) -> bool:
        return key in self._handlers

    def execute(self, key: str, *args: Any, **kwargs: Any) -> Any:
        handler = self._handlers.get(key)
        if not handler:
            raise KeyError(f"[{self.name}] No handler registered for key: '{key}'")
        return handler(*args, **kwargs)

    def list_keys(self) -> List[str]:
        return list(self._handlers.keys())


class DynamicParamRegistry(ModularRegistry):
    """Evaluates prompt/mode intent and tunes temperature/min_p/top_p/repeat_penalty in-memory."""

    def __init__(self) -> None:
        super().__init__(name="DynamicParamRegistry")
        self._register_default_rules()

    def _register_default_rules(self) -> None:
        @self.register("fim", priority=110)
        def fim_rule(text: str, base_params: Dict[str, Any], mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
            if (mode or "").lower() == "fim":
                adjusted = dict(base_params)
                adjusted["temperature"] = 0.0
                adjusted["min_p"] = 0.05
                adjusted["top_p"] = 0.95
                adjusted["repeat_penalty"] = 1.02
                return {"domain": "FIM / Autocomplete", "params": adjusted}
            return None

        @self.register("coding", priority=100)
        def coding_rule(text: str, base_params: Dict[str, Any], mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
            code_pattern = (
                r"\b(def |class |import |function|const |var |let |fn |async |struct |enum |interface |"
                r"sql|query|regex|json|yaml|html|css|javascript|typescript|python|c\+\+|rust|golang|"
                r"bash|powershell|refactor|debug|unittest|pytest|syntax|compile|algorithm|traceback|exception)\b"
            )
            if (mode or "").lower() == "execute" or re.search(code_pattern, text, re.IGNORECASE) or "```" in text:
                adjusted = dict(base_params)
                base_temp = float(base_params.get("temperature", 0.4))
                adjusted["temperature"] = max(0.15, min(0.30, base_temp * 0.65))
                adjusted["min_p"] = max(float(base_params.get("min_p", 0.05)), 0.08)
                adjusted["top_p"] = min(float(base_params.get("top_p", 0.95)), 0.88)
                adjusted["repeat_penalty"] = max(float(base_params.get("repeat_penalty", 1.05)), 1.05)
                return {"domain": "Coding / Technical", "params": adjusted}
            return None

        @self.register("planning", priority=95)
        def planning_rule(text: str, base_params: Dict[str, Any], mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
            if (mode or "").lower() in ("plan", "explore") or re.search(
                r"\b(plan|architect|design|roadmap|audit|review|analyze)\b", text, re.IGNORECASE
            ):
                adjusted = dict(base_params)
                adjusted["temperature"] = 0.25
                adjusted["min_p"] = max(float(base_params.get("min_p", 0.05)), 0.06)
                adjusted["top_p"] = min(float(base_params.get("top_p", 0.95)), 0.90)
                adjusted["repeat_penalty"] = max(float(base_params.get("repeat_penalty", 1.05)), 1.05)
                return {"domain": "Planning / Architecture", "params": adjusted}
            return None

        @self.register("math_logic", priority=90)
        def math_rule(text: str, base_params: Dict[str, Any], mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
            math_pattern = (
                r"\b(solve|calculate|equation|integral|derivative|matrix|vector|proof|theorem|"
                r"polynomial|eigenvalue|probability|statistics|formula|arithmetic|gcd|lcm)\b"
            )
            if re.search(math_pattern, text, re.IGNORECASE):
                adjusted = dict(base_params)
                base_temp = float(base_params.get("temperature", 0.4))
                adjusted["temperature"] = max(0.15, min(0.25, base_temp * 0.5))
                adjusted["min_p"] = max(float(base_params.get("min_p", 0.05)), 0.10)
                adjusted["top_p"] = min(float(base_params.get("top_p", 0.95)), 0.85)
                return {"domain": "Math & Logic", "params": adjusted}
            return None

        @self.register("creative", priority=80)
        def creative_rule(text: str, base_params: Dict[str, Any], mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
            creative_pattern = r"\b(story|poem|poetry|fiction|novel|creative|narrative|dialogue|brainstorm|metaphor)\b"
            if re.search(creative_pattern, text, re.IGNORECASE):
                adjusted = dict(base_params)
                adjusted["temperature"] = 0.75
                adjusted["top_p"] = 0.95
                adjusted["min_p"] = 0.04
                return {"domain": "Creative / Narrative", "params": adjusted}
            return None

        @self.register("factual", priority=70)
        def factual_rule(text: str, base_params: Dict[str, Any], mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
            factual_pattern = r"^(who is|what is|when did|where is|define|list the|summarize|extract|explain)\b"
            if re.search(factual_pattern, text.strip(), re.IGNORECASE):
                adjusted = dict(base_params)
                adjusted["temperature"] = 0.25
                adjusted["top_p"] = 0.90
                return {"domain": "Factual / Extraction", "params": adjusted}
            return None

    def adjust_params(
        self,
        prompt: str,
        base_params: Dict[str, Any],
        mode: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        if not prompt and not mode:
            return dict(base_params), None

        sorted_keys = sorted(
            self._handlers.keys(),
            key=lambda k: self._metadata.get(k, {}).get("priority", 0),
            reverse=True,
        )
        for key in sorted_keys:
            try:
                result = self._handlers[key](prompt or "", base_params, mode=mode)
                if result and isinstance(result, dict) and "params" in result:
                    return result["params"], result.get("domain", key)
            except Exception:
                continue
        return dict(base_params), None
