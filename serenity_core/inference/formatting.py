"""Chat templating, stop tokens, and thought-channel separation (verbatim)."""

import re
from typing import Any, Dict, List, Optional, Tuple

def detect_model_family(model_name: str) -> str:
    """Detects chat template family for a model name."""
    lower = (model_name or "").lower()
    if "gemma-4" in lower or "gemma4" in lower:
        return "gemma4"
    if any(k in lower for k in ("gemma-2", "gemma-3", "gemma2", "gemma3", "codegemma")):
        return "gemma2_3"
    if "llama-3" in lower or "llama3" in lower:
        return "llama3"
    return "chatml"

def get_stop_tokens(model_name: str, extra_stops: Optional[List[str]] = None) -> List[str]:
    """Returns deduplicated stop tokens for the given model family."""
    family = detect_model_family(model_name)
    if family == "gemma4":
        base = ["<turn|>", "<eos>"]
    elif family == "gemma2_3":
        base = ["<end_of_turn>", "<eos>"]
    elif family == "llama3":
        base = ["<|eot_id|>", "<|eom_id|>", "<|end_of_text|>"]
    else:
        base = ["<|im_end|>", "<|endoftext|>", "<turn|>"]
    if extra_stops:
        for s in extra_stops:
            if s and s not in base:
                base.append(s)
    return base

def _is_reasoning_model(model_name: str) -> bool:
    lower = (model_name or "").lower()
    return any(k in lower for k in ("qwen3", "deepseek-r1", "qwq", "think", "reasoning"))

def format_chat_prompt(model_name: str, messages: List[Dict[str, Any]], enable_thinking: bool = True) -> Tuple[str, bool]:
    """Formats structured messages using the model's official chat template. Returns (prompt, starts_in_thought)."""
    family = detect_model_family(model_name)
    lower = (model_name or "").lower()

    def _msg_content(m: Dict[str, Any]) -> str:
        c = m.get("content", "")
        if isinstance(c, list):
            parts = []
            for item in c:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif isinstance(item, str):
                    parts.append(item)
            return " ".join(parts)
        return "" if c is None else str(c)

    if family == "gemma4":
        out = []
        for m in messages:
            role = (m.get("role") or "user").lower()
            if role == "assistant":
                role = "model"
            elif role == "tool":
                role = "user"
            content = _msg_content(m)
            if role == "system":
                prefix = "<|think|>\n" if enable_thinking else ""
                out.append(f"<|turn>system\n{prefix}{content}<turn|>\n")
            else:
                out.append(f"<|turn>{role}\n{content}<turn|>\n")
        if enable_thinking:
            out.append("<|turn>model\n<|channel>thought\n")
            return ("".join(out), True)
        if any(sz in lower for sz in ("12b", "26b", "31b")):
            out.append("<|turn>model\n<|channel>thought\n<channel|>")
            return ("".join(out), False)
        out.append("<|turn>model\n")
        return ("".join(out), False)

    if family == "gemma2_3":
        sys_parts = [_msg_content(m) for m in messages if (m.get("role") or "").lower() == "system"]
        sys_prefix = ("\n\n".join(p for p in sys_parts if p)).strip()
        out = []
        merged_sys = False
        for m in messages:
            role = (m.get("role") or "user").lower()
            if role == "system":
                continue
            if role == "assistant":
                role = "model"
            elif role == "tool":
                role = "user"
            content = _msg_content(m)
            if role == "user" and sys_prefix and not merged_sys:
                content = f"{sys_prefix}\n\n{content}".strip()
                merged_sys = True
            out.append(f"<start_of_turn>{role}\n{content}<end_of_turn>\n")
        if sys_prefix and not merged_sys:
            out.insert(0, f"<start_of_turn>user\n{sys_prefix}<end_of_turn>\n")
        out.append("<start_of_turn>model\n")
        return ("".join(out), False)

    if family == "llama3":
        out = ["<|begin_of_text|>"]
        for m in messages:
            role = (m.get("role") or "user").lower()
            if role == "model":
                role = "assistant"
            elif role == "tool":
                role = "ipython"
            content = _msg_content(m)
            out.append(f"<|start_header_id|>{role}<|end_header_id|>\n\n{content}<|eot_id|>")
        out.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return ("".join(out), False)

    # ChatML / Qwen3 / DeepSeek / Nemotron / Olmo / Phi-4 / Granite / LFM3
    out = []
    for m in messages:
        role = (m.get("role") or "user").lower()
        if role == "model":
            role = "assistant"
        content = _msg_content(m)
        out.append(f"<|im_start|>{role}\n{content}<|im_end|>\n")
    if _is_reasoning_model(model_name):
        if enable_thinking:
            out.append("<|im_start|>assistant\n<think>\n")
            return ("".join(out), True)
        out.append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
        return ("".join(out), False)
    out.append("<|im_start|>assistant\n")
    return ("".join(out), False)


_THOUGHT_OPEN_RE = re.compile(
    r'<\|?(?:channel\|?>?\s*thought|thought\|?>|think\|?>)',
    re.IGNORECASE
)
_THOUGHT_CLOSE_RE = re.compile(
    r'<\|?channel\|?>|</\|?(?:thought|think)\|?>',
    re.IGNORECASE
)
_STRAY_CONTROL_EDGE_RE = re.compile(
    r'^(?:\s*(?:<\|think\|>|<turn\|>|<\|im_end\|>|<\|eot_id\|>|<end_of_turn>))+'
    r'|(?:\s*(?:<\|think\|>|<turn\|>|<\|im_end\|>|<\|eot_id\|>|<end_of_turn>))+$'
)

def extract_thought_and_visible(text: str) -> tuple[str, str]:
    """Separates internal thought/reasoning traces from visible response content, handling pre-filled and unclosed tags."""
    if not text:
        return ("", "")

    thoughts: List[str] = []
    work = text

    def _collect(pattern: str, src: str) -> str:
        def _repl(m: re.Match) -> str:
            inner = m.group(1) if m.lastindex else m.group(0)
            if inner and inner.strip():
                thoughts.append(inner.strip())
            return ""
        return re.sub(pattern, _repl, src, flags=re.DOTALL | re.IGNORECASE)

    # 1. Paired thought blocks
    work = _collect(r'ễ(.*?)ễ', work)
    work = _collect(r'<\|?(?:thought|think)\|?>(.*?)</\|?(?:thought|think)\|?>', work)
    work = _collect(r'<\|?channel\|?>?thought\b(.*?)<\|?channel\|?>', work)

    # 2. Pre-filled thought channel (closing tag present without preceding opening tag)
    close_match = _THOUGHT_CLOSE_RE.search(work)
    if close_match:
        pre = work[:close_match.start()]
        open_in_pre = _THOUGHT_OPEN_RE.search(pre)
        if not open_in_pre:
            if pre.strip():
                thoughts.append(pre.strip())
            work = work[close_match.end():]
            # Handle any additional orphan closing tags if nested
            while True:
                next_close = _THOUGHT_CLOSE_RE.search(work)
                if not next_close or _THOUGHT_OPEN_RE.search(work[:next_close.start()]):
                    break
                seg = work[:next_close.start()]
                if seg.strip():
                    thoughts.append(seg.strip())
                work = work[next_close.end():]

    # 3. Unclosed trailing opening thought tag
    open_match = _THOUGHT_OPEN_RE.search(work)
    if open_match:
        trailing = work[open_match.end():]
        if trailing.strip():
            thoughts.append(trailing.strip())
        work = work[:open_match.start()]

    visible = _STRAY_CONTROL_EDGE_RE.sub("", work).strip()
    return ("\n".join(thoughts).strip(), visible)

def strip_thought_blocks(text: str) -> str:
    """Removes thinking/reasoning blocks only, preserving all tool calls and response content."""
    return extract_thought_and_visible(text)[1]

def clean_thought_and_whitespace(text: str) -> str:
    from serenity_core.tools.parser import _strip_tool_call_tags
    """Removes thinking blocks, tool call tags, and leading/trailing blank lines/whitespace for final display."""
    if not text:
        return ""
    text = strip_thought_blocks(text)
    text = _strip_tool_call_tags(text)
    return text.strip()


_FIM_SPECS: Dict[str, Tuple[str, str, str, List[str]]] = {
    "codegemma": (
        "<|fim_prefix|>",
        "<|fim_suffix|>",
        "<|fim_middle|>",
        ["<|file_separator|>", "<|fim_prefix|>", "<|fim_suffix|>", "<|fim_middle|>", "<end_of_turn>", "<eos>"],
    ),
    "qwen_coder": (
        "<|fim_prefix|>",
        "<|fim_suffix|>",
        "<|fim_middle|>",
        ["<|endoftext|>", "<|fim_pad|>", "<|repo_name|>", "<|file_sep|>", "<|fim_prefix|>", "<|fim_suffix|>", "<|fim_middle|>", "<|im_end|>"],
    ),
    "starcoder": (
        "<fim_prefix>",
        "<fim_suffix>",
        "<fim_middle>",
        ["<|endoftext|>", "<file_sep>", "<fim_prefix>", "<fim_suffix>", "<fim_middle>"],
    ),
    "deepseek_coder": (
        "<｜fim▁begin｜>",
        "<｜fim▁hole｜>",
        "<｜fim▁end｜>",
        ["<｜end▁of▁sentence｜>", "<|EOT|>", "<｜fim▁begin｜>", "<｜fim▁hole｜>", "<｜fim▁end｜>"],
    ),
    "codellama": (
        "<PRE> ",
        " <SUF>",
        " <MID>",
        ["<EOT>", "</s>", "<PRE>", "<SUF>", "<MID>", "<pre>", "<suf>", "<mid>"],
    ),
}


def detect_fim_family(model_name: str) -> str:
    """Detects the FIM token family for a local GGUF model name."""
    lower = (model_name or "").lower()
    if "codegemma" in lower or "gemma" in lower:
        return "codegemma"
    if "qwen" in lower:
        return "qwen_coder"
    if "starcoder" in lower or "santacoder" in lower:
        return "starcoder"
    if "deepseek" in lower:
        return "deepseek_coder"
    return "codellama"


def format_fim_prompt(model_name: str, prefix: str, suffix: str) -> Tuple[str, List[str]]:
    """Builds a model-family-accurate FIM prompt and returns (prompt, stop_tokens)."""
    family = detect_fim_family(model_name)
    pre_tok, suf_tok, mid_tok, stops = _FIM_SPECS.get(family, _FIM_SPECS["codellama"])
    return f"{pre_tok}{prefix}{suf_tok}{suffix}{mid_tok}", list(stops)


def clean_fim_completion(raw_text: str, stop_tokens: Optional[List[str]] = None) -> str:
    """Strips thought blocks and stray FIM stop tokens while preserving valid inline indentation."""
    if not raw_text:
        return ""
    cleaned = raw_text
    if _THOUGHT_OPEN_RE.search(cleaned) or _THOUGHT_CLOSE_RE.search(cleaned):
        cleaned = strip_thought_blocks(cleaned)
    for tok in (stop_tokens or []):
        if tok and tok in cleaned:
            cleaned = cleaned.split(tok, 1)[0]
    return cleaned.rstrip("\r\n")
