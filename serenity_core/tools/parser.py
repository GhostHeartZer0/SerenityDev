"""Tool call parsing, normalization, and repeat tracking."""

import ast
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from serenity_core.inference.formatting import strip_thought_blocks
from serenity_core.orchestrator.queue import global_circuit_breaker
from serenity_core.state import log_message

TOOL_ALIAS_MAP: Dict[str, str] = {
    "read_file": "mcp:filesystem:read_file",
    "read": "mcp:filesystem:read_file",
    "view_file": "mcp:filesystem:read_file",
    "cat": "mcp:filesystem:read_file",
    "grep_search": "mcp:filesystem:grep_search",
    "grep": "mcp:filesystem:grep_search",
    "search": "mcp:filesystem:grep_search",
    "search_files": "mcp:filesystem:grep_search",
    "list_directory": "mcp:filesystem:list_directory",
    "list_dir": "mcp:filesystem:list_directory",
    "ls": "mcp:filesystem:list_directory",
    "get_workspace_overview": "mcp:filesystem:get_workspace_overview",
    "workspace_overview": "mcp:filesystem:get_workspace_overview",
    "write_file": "mcp:filesystem:write_file",
    "write": "mcp:filesystem:write_file",
    "create_file": "mcp:filesystem:write_file",
    "insert_edit_into_file": "mcp:filesystem:insert_edit_into_file",
    "insert": "mcp:filesystem:insert_edit_into_file",
    "replace_string_in_file": "mcp:filesystem:replace_string_in_file",
    "replace": "mcp:filesystem:replace_string_in_file",
    "multi_replace_string_in_file": "mcp:filesystem:multi_replace_string_in_file",
    "multi_replace": "mcp:filesystem:multi_replace_string_in_file",
    "create_or_update_plan": "mcp:plan:create_or_update_plan",
    "update_plan": "mcp:plan:create_or_update_plan",
    "plan": "mcp:plan:create_or_update_plan",
    "create_plan": "mcp:plan:create_or_update_plan",
    "run_command": "mcp:filesystem:run_command",
    "exec": "mcp:filesystem:run_command",
    "terminal": "mcp:filesystem:run_command",
    "execute": "mcp:filesystem:run_command",
    "bash": "mcp:filesystem:run_command",
    "sh": "mcp:filesystem:run_command",
    "shell": "mcp:filesystem:run_command",
    "run": "mcp:filesystem:run_command",
    "store_memory": "mcp:memory:store_memory",
    "save_memory": "mcp:memory:store_memory",
    "remember": "mcp:memory:store_memory",
    "query_memory": "mcp:memory:query_memory",
    "search_memory": "mcp:memory:query_memory",
    "recall_memory": "mcp:memory:query_memory",
    "recall": "mcp:memory:query_memory",
    "update_memory": "mcp:memory:update_memory",
    "modify_memory": "mcp:memory:update_memory",
    "delete_memory": "mcp:memory:delete_memory",
    "forget_memory": "mcp:memory:delete_memory",
    "remove_memory": "mcp:memory:delete_memory",
    "semantic_search": "mcp:vault:semantic_search",
    "vault_search": "mcp:vault:semantic_search",
    "code_search": "mcp:vault:semantic_search",
    "get_diagnostics": "mcp:diagnostics:get_diagnostics",
    "diagnostics": "mcp:diagnostics:get_diagnostics",
    "get_staged_diff": "mcp:git:get_staged_diff",
    "generate_commit_message": "mcp:git:generate_commit_message",
    "review_staged_diff": "mcp:git:review_staged_diff",
    "get_hunk_context": "mcp:git:get_hunk_context",
    "resolve_merge_conflict": "mcp:git:resolve_merge_conflict",
    "propose_dynamic_tool": "mcp:dynamic:propose_dynamic_tool",
    "execute_dynamic_tool": "mcp:dynamic:execute_dynamic_tool",
    "list_dynamic_tools": "mcp:dynamic:list_dynamic_tools",
}

def normalize_tool_target(target: str) -> Optional[str]:
    """Maps any supported tool name or alias to its canonical mcp:... identifier, or None if unknown."""
    if not target or not isinstance(target, str):
        return None
    raw = target.strip()
    if not raw:
        return None
    norm = raw.lower()
    core = norm.split(":")[-1].strip()
    if core in TOOL_ALIAS_MAP:
        return TOOL_ALIAS_MAP[core]
    if norm.startswith("mcp:"):
        return raw
    return None

def _is_registered_tool(name: str, extra_tools: Optional[set] = None) -> bool:
    """Returns True only if name is a registered built-in tool, worker (W1-W4), mcp:*, or external tool."""
    if not name or not isinstance(name, str):
        return False
    clean = name.strip()
    if not clean:
        return False
    if clean in {"W1", "W2", "W3", "W4"}:
        return True
    if extra_tools and clean in extra_tools:
        return True
    if clean.lower().startswith("mcp:"):
        return True
    return normalize_tool_target(clean) is not None

def normalize_tool_action(obj: Any, extra_tools: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Normalizes parsed JSON dicts or arrays into standard Serenity tool call structures."""
    if isinstance(obj, list) and len(obj) > 0:
        obj = obj[0]

    if isinstance(obj, dict):
        if "action" in obj and "target" in obj:
            t = obj.get("target")
            if isinstance(t, str) and _is_registered_tool(t, extra_tools):
                return obj
            return None
        tool_name = obj.get("tool_name") or obj.get("name") or obj.get("tool") or obj.get("function") or obj.get("target")
        if isinstance(tool_name, str) and _is_registered_tool(tool_name, extra_tools):
            clean_name = tool_name.strip()
            args = obj.get("args") or obj.get("arguments") or obj.get("parameters") or obj.get("arguments_or_instructions") or {}
            reason = obj.get("reason") or obj.get("explanation") or "Parsed tool action"
            summary = obj.get("step_summary") or obj.get("summary") or f"Execute tool: {clean_name}"
            action_type = "delegate_worker" if clean_name in {"W1", "W2", "W3", "W4"} else "call_tool"
            return {
                "action": action_type,
                "target": clean_name,
                "arguments_or_instructions": args,
                "step_summary": summary,
                "reason": reason
            }
        if isinstance(obj.get("steps"), list) and set(obj.keys()) <= {"steps", "focus", "current_focus"}:
            return {
                "action": "call_tool",
                "target": "mcp:filesystem:create_or_update_plan",
                "arguments_or_instructions": obj,
                "step_summary": "Plan updated",
                "reason": "Plan update"
            }
    return None

def _strip_tool_call_tags(text: str) -> str:
    """Strips native tool call tags and tool invocation statements from text using brace-balanced matching."""
    if not text:
        return ""
    
    # Fast check
    if "call:" not in text and "<|tool_call" not in text and "<tool_call" not in text and "tool_call" not in text and "```json" not in text:
        return text

    # Strip XML-style <tool_call>...</tool_call>
    text = re.sub(r'<tool_call>.*?(?:</tool_call>|$)', '', text, flags=re.DOTALL)

    # Pre-pass: Strip markdown code blocks containing tool call JSON
    text = re.sub(r'```json\s*\{\s*["\']action["\']\s*:\s*["\'](?:call_tool|delegate_worker)["\'].*?```', '', text, flags=re.DOTALL)

    result = []
    i = 0
    length = len(text)
    
    # Match prefixes like <|channel>thought <|tool_call>call:func_name or simple call:func_name
    tool_prefix_pattern = re.compile(
        r'(?:<\|?channel\|?>)*\s*(?:<\|?tool_call\|?>?)*\s*call:\s*([^\s{\(]+)\s*',
        re.DOTALL
    )

    while i < length:
        match = tool_prefix_pattern.search(text, i)
        if not match:
            result.append(text[i:])
            break
        
        # Append text prior to the tool call
        result.append(text[i:match.start()])
        
        start_idx = match.end()
        end_idx = start_idx

        # Check for brace args block
        if start_idx < length and text[start_idx] == '{':
            balanced_end = _find_balanced_brace(text, start_idx)
            if balanced_end != -1:
                end_idx = balanced_end + 1
            else:
                # Unbalanced brace - consume to end or next tag
                end_idx = length
        elif start_idx < length and text[start_idx] == '(':
            # Fallback parenthesized args
            paren_close = text.find(')', start_idx)
            if paren_close != -1:
                end_idx = paren_close + 1
            else:
                end_idx = length

        # Consume trailing closing tool_call tags if present
        tail = text[end_idx:]
        end_tag_match = re.match(r'\s*(?:<\|?tool_call\|?>|</?\|?tool_call\|?>)', tail)
        if end_tag_match:
            end_idx += end_tag_match.end()

        stripped_content = text[match.start():end_idx]
        log_message(f"[Tool Filter] Stripped native tool call text ({len(stripped_content)} chars): {stripped_content[:80]}...")

        i = end_idx

    cleaned_text = "".join(result)
    # Secondary pass to strip any orphaned <|tool_call>, <tool_call|>, </tool_call> tags left in stream
    cleaned_text = re.sub(r'<\|?tool_call\|?>|</?\|?tool_call\|?>', '', cleaned_text)
    return cleaned_text

def _find_balanced_brace(text: str, start: int = 0) -> int:
    """Find index of the matching closing brace, skipping braces inside string literals and quotes."""
    if start >= len(text) or text[start] != '{':
        return -1
    depth = 0
    i = start
    in_tq = False     # inside """..."""
    in_tmpl = False   # inside <|"|>...<|"|>
    in_str = False    # inside standard "..."
    str_char = None
    
    while i < len(text):
        if not in_str and text[i:i+3] == '"""' and not in_tmpl:
            in_tq = not in_tq
            i += 3
            continue
        if not in_str and text[i:i+5] == '<|"|>' and not in_tq:
            in_tmpl = not in_tmpl
            i += 5
            continue
            
        if not in_tq and not in_tmpl:
            ch = text[i]
            if in_str:
                if ch == '\\':
                    i += 2  # skip escaped character
                    continue
                elif ch == str_char:
                    in_str = False
                    str_char = None
            else:
                if ch in ('"', "'"):
                    in_str = True
                    str_char = ch
                elif ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        return i
        i += 1
    return -1

def _parse_native_tool_args(args_str: str) -> dict:
    """Parse Gemma-style native tool call args with triple-quote and template-quote delimiters."""
    s = args_str.strip()
    if s.startswith('{'):
        s = s[1:]
    if s.endswith('}'):
        s = s[:-1]
    result = {}
    i = 0
    while i < len(s):
        # Skip whitespace and commas
        while i < len(s) and s[i] in ' \t\n\r,':
            i += 1
        if i >= len(s):
            break
        # Extract key
        colon_idx = s.find(':', i)
        if colon_idx == -1:
            break
        key = s[i:colon_idx].strip()
        i = colon_idx + 1
        # Skip whitespace after colon
        while i < len(s) and s[i] in ' \t\n\r':
            i += 1
        if i >= len(s):
            result[key] = ""
            break
        # Extract value based on delimiter
        if s[i:i+3] == '"""':
            i += 3
            end = s.find('"""', i)
            if end == -1:
                result[key] = s[i:]
                break
            result[key] = s[i:end]
            i = end + 3
        elif s[i:i+5] == '<|"|>':
            i += 5
            end = s.find('<|"|>', i)
            if end == -1:
                result[key] = s[i:]
                break
            result[key] = s[i:end]
            i = end + 5
        elif s[i] == '"':
            i += 1
            val_start = i
            while i < len(s) and s[i] != '"':
                if s[i] == '\\':
                    i += 2
                    continue
                i += 1
            result[key] = s[val_start:i]
            if i < len(s):
                i += 1
        elif s[i] == '{':
            brace_end = _find_balanced_brace(s, i)
            if brace_end == -1:
                result[key] = s[i:]
                break
            nested = s[i:brace_end+1]
            try:
                result[key] = json.loads(nested)
            except Exception:
                result[key] = nested
            i = brace_end + 1
        elif s[i] == '[':
            bracket_depth = 1
            j = i + 1
            while j < len(s) and bracket_depth > 0:
                if s[j] == '[': bracket_depth += 1
                elif s[j] == ']': bracket_depth -= 1
                j += 1
            nested = s[i:j]
            try:
                result[key] = json.loads(nested)
            except Exception:
                result[key] = nested
            i = j
        else:
            val_start = i
            while i < len(s) and s[i] not in ',}\n':
                i += 1
            val = s[val_start:i].strip()
            if val.lower() == 'true':
                result[key] = True
            elif val.lower() == 'false':
                result[key] = False
            else:
                try:
                    result[key] = int(val)
                except ValueError:
                    try:
                        result[key] = float(val)
                    except ValueError:
                        result[key] = val
    return result

def _extract_ast_call_args(call_node: ast.Call, func_name: str) -> Dict[str, Any]:
    """Extracts keyword and positional arguments from an AST Call node."""
    args: Dict[str, Any] = {}
    for kw in call_node.keywords:
        if kw.arg:
            try:
                args[kw.arg] = ast.literal_eval(kw.value)
            except Exception:
                if isinstance(kw.value, ast.Constant):
                    args[kw.arg] = kw.value.value
                else:
                    args[kw.arg] = ast.unparse(kw.value)

    if call_node.args and not args:
        pos_vals = []
        for a in call_node.args:
            try:
                pos_vals.append(ast.literal_eval(a))
            except Exception:
                if isinstance(a, ast.Constant):
                    pos_vals.append(a.value)
                else:
                    pos_vals.append(ast.unparse(a))
        if func_name in ["run_command", "exec", "terminal", "bash", "sh"]:
            args["command"] = pos_vals[0] if pos_vals else ""
        elif func_name in ["read_file", "view_file", "write_file", "list_directory"]:
            args["path"] = pos_vals[0] if pos_vals else "."
            if func_name == "list_directory" and len(pos_vals) > 1:
                args["depth"] = pos_vals[1]
        elif func_name in ["get_workspace_overview", "workspace_overview"]:
            args["max_depth"] = pos_vals[0] if pos_vals else 2
        elif func_name in ["grep_search", "grep"]:
            args["query"] = pos_vals[0] if pos_vals else ""
            if len(pos_vals) > 1:
                args["path"] = pos_vals[1]
        elif func_name in ["create_or_update_plan"]:
            args["steps"] = pos_vals[0] if pos_vals else []
    return args

def _parse_python_func_call(call_str: str, extra_tools: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Safely parses a standalone Python function call into tool_name and args dict using AST."""
    try:
        parsed = ast.parse(call_str.strip(), mode='eval')
        if isinstance(parsed.body, ast.Call):
            func_node = parsed.body.func
            func_name = ""
            if isinstance(func_node, ast.Name):
                func_name = func_node.id
            elif isinstance(func_node, ast.Attribute):
                func_name = func_node.attr

            if not _is_registered_tool(func_name, extra_tools):
                return None

            args = _extract_ast_call_args(parsed.body, func_name)
            return {
                "action": "call_tool",
                "target": func_name,
                "arguments_or_instructions": args,
                "step_summary": f"PTC tool call: {func_name}",
                "reason": "Parsed from Programmatic Tool Call (PTC)"
            }
    except Exception:
        pass
    return None

def extract_json(text: str, extra_tools: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Defensively extracts and parses JSON or Programmatic Tool Calls (PTC) from visible LLM output."""
    if not text:
        return None

    # Always strip thought blocks first; never parse tool calls from internal reasoning.
    cleaned = strip_thought_blocks(text).strip()
    if not cleaned:
        return None

    decoder = json.JSONDecoder()

    # 1. Intercept XML-style <tool_call>...</tool_call> wrappers
    if "<tool_call>" in cleaned:
        xml_match = re.search(r'<tool_call>\s*([\s\S]*?)\s*(?:</tool_call>|$)', cleaned)
        if xml_match:
            inner = xml_match.group(1).strip()
            ptc_res = _parse_python_func_call(inner, extra_tools=extra_tools)
            if ptc_res:
                return ptc_res
            try:
                obj, _ = decoder.raw_decode(inner)
                norm = normalize_tool_action(obj, extra_tools=extra_tools)
                if norm:
                    return norm
            except Exception:
                pass

    # 2. Intercept native tool call syntax (<|tool_call>, <tool_call>, call:...)
    if "<|tool_call" in cleaned or "<tool_call" in cleaned or "call:" in cleaned:
        name_match = re.search(r'(?:<\|?channel\|?>)*\s*(?:<\|?tool_call\|?>?)\s*call:\s*([^\s{\(]+)\s*', cleaned)
        if name_match:
            func_name = name_match.group(1).strip()
            if _is_registered_tool(func_name, extra_tools):
                rest = cleaned[name_match.end():]
                if rest.startswith('{'):
                    brace_end = _find_balanced_brace(rest)
                    if brace_end > 0:
                        args_str = rest[:brace_end + 1]
                        args = _parse_native_tool_args(args_str)
                        return {
                            "action": "call_tool",
                            "target": func_name,
                            "arguments_or_instructions": args,
                            "step_summary": f"Native tool call: {func_name}",
                            "reason": "Parsed from native tool call"
                        }

                simple_match = re.search(r'(\{.*?\})', rest, re.DOTALL)
                if simple_match:
                    args_str = simple_match.group(1).strip()
                    cleaned_args_str = re.sub(r'<\|"\|>', '"', args_str)
                    try:
                        args = json.loads(cleaned_args_str)
                    except Exception:
                        args = cleaned_args_str
                    return {
                        "action": "call_tool",
                        "target": func_name,
                        "arguments_or_instructions": args,
                        "step_summary": f"Native tool call: {func_name}",
                        "reason": "Parsed from native tool call"
                    }

        alt_match = re.search(r'(?:<\|?channel\|?>)*\s*(?:<\|?tool_call\|?>?)\s*call:\s*([^\s{\(]+)\((.*?)\)\s*(?:<\|?tool_call\|?>?|<\|?tool_call\|?>|</tool_call>)?', cleaned, re.DOTALL)
        if alt_match:
            func_name = alt_match.group(1).strip()
            if _is_registered_tool(func_name, extra_tools):
                args_inner = alt_match.group(2).strip()
                ptc_res = _parse_python_func_call(f"{func_name}({args_inner})", extra_tools=extra_tools)
                if ptc_res:
                    return ptc_res
                return {
                    "action": "call_tool",
                    "target": func_name,
                    "arguments_or_instructions": args_inner,
                    "step_summary": f"Native tool call: {func_name}",
                    "reason": "Parsed from native tool call"
                }

    # 3. Intercept Programmatic Python function calls in fenced ```python / ```py blocks
    if "```python" in cleaned or "```py" in cleaned:
        py_blocks = re.findall(r'```(?:python|py)\s*([\s\S]*?)\s*```', cleaned)
        for block in py_blocks:
            block_stripped = block.strip()
            try:
                parsed_mod = ast.parse(block_stripped, mode='exec')
                for node in ast.walk(parsed_mod):
                    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                        call_node = node.value
                        func_name = ""
                        if isinstance(call_node.func, ast.Name):
                            func_name = call_node.func.id
                        elif isinstance(call_node.func, ast.Attribute):
                            func_name = call_node.func.attr
                        if _is_registered_tool(func_name, extra_tools):
                            args = _extract_ast_call_args(call_node, func_name)
                            return {
                                "action": "call_tool",
                                "target": func_name,
                                "arguments_or_instructions": args,
                                "step_summary": f"PTC tool call: {func_name}",
                                "reason": "Parsed from Programmatic Tool Call (PTC) - full block AST"
                            }
            except SyntaxError:
                pass
            for line in block_stripped.splitlines():
                line_s = line.strip()
                if line_s and not line_s.startswith("#"):
                    res = _parse_python_func_call(line_s, extra_tools=extra_tools)
                    if res:
                        return res

    # 4. Try to extract from fenced JSON / generic markdown code blocks
    if "```" in cleaned:
        for match in re.finditer(r'```(?:json)?\s*([\{\[].*?[\}\]])\s*```', cleaned, re.DOTALL):
            try:
                obj, _ = decoder.raw_decode(match.group(1).strip())
                norm = normalize_tool_action(obj, extra_tools=extra_tools)
                if norm:
                    return norm
            except Exception:
                pass

    # 5. Standalone single-line Python function call (line must start directly with tool_name(...) )
    for line in cleaned.splitlines():
        line_s = line.strip()
        if line_s and not line_s.startswith("#") and re.match(r'^[a-zA-Z_][a-zA-Z0-9_]*\s*\(', line_s):
            direct_ptc = _parse_python_func_call(line_s, extra_tools=extra_tools)
            if direct_ptc:
                return direct_ptc

    # 6. Iterate over '{' and '[' matches using raw_decode to parse valid tool-action JSON
    for match in re.finditer(r'[\{\[]', cleaned):
        try:
            obj, _ = decoder.raw_decode(cleaned[match.start():])
            norm = normalize_tool_action(obj, extra_tools=extra_tools)
            if norm:
                return norm
        except Exception:
            pass

    return None

def canonical_tool_fingerprint(target: str, payload: Any) -> Tuple[str, str]:
    """Builds a canonical (normalized_target, canonical_json_args) fingerprint for loop detection."""
    norm_target = normalize_tool_target(target) or (target or "").strip()
    args: Any = payload
    if isinstance(args, str):
        stripped = args.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                args = json.loads(stripped)
            except Exception:
                args = {"raw": stripped}
        else:
            args = {"raw": stripped}
    if not isinstance(args, dict):
        args = {"value": args}

    norm_args = dict(args)
    if norm_target == "mcp:filesystem:list_directory":
        raw_dir = str(norm_args.get("path") or norm_args.get("directory") or norm_args.get("dir") or ".").strip()
        if raw_dir in ("", ".", "./", ".\\"):
            raw_dir = "."
        depth = int(norm_args.get("depth", 1) or 1)
        norm_args = {"path": raw_dir, "depth": depth}

    try:
        canon_json = json.dumps(norm_args, sort_keys=True, default=str)
    except Exception:
        canon_json = str(norm_args)
    return (norm_target, canon_json)

class ToolRepeatTracker:
    """Tracks per-run tool call fingerprints and enforces hyper/lazy/off repeat detection."""
    def __init__(self, mode: str = "lazy"):
        m = (mode or "lazy").lower().strip()
        self.mode = m if m in ("hyper", "lazy", "off") else "lazy"
        self.call_counts: Dict[Tuple[str, str], int] = {}
        self.succeeded: set = set()
        self.last_fp: Optional[Tuple[str, str]] = None
        self.consecutive_same: int = 0
        self.repeat_blocks: int = 0
        self.consecutive_errors: int = 0

    def check_before_call(self, fp: Tuple[str, str]) -> bool:
        """Returns True if the call should be blocked as a duplicate."""
        if self.mode == "off":
            if fp in self.succeeded:
                log_message(f"[Loop Guard Warning] Repeat call allowed in 'off' mode: {fp[0]} {fp[1]}")
            return False
        if self.mode == "hyper":
            return self.call_counts.get(fp, 0) >= 1
        # lazy (default): allow 1 retry on error, block on repeat of succeeded call or 3rd consecutive identical call
        if fp in self.succeeded:
            return True
        if self.last_fp == fp and self.consecutive_same >= 2:
            return True
        return False

    def record_result(self, fp: Tuple[str, str], is_error: bool):
        self.call_counts[fp] = self.call_counts.get(fp, 0) + 1
        if self.last_fp == fp:
            self.consecutive_same += 1
        else:
            self.last_fp = fp
            self.consecutive_same = 1

        if is_error:
            self.consecutive_errors += 1
            global_circuit_breaker.record_failure()
        else:
            self.consecutive_errors = 0
            self.succeeded.add(fp)
            global_circuit_breaker.record_success()



def safe_parse_tool_args(payload_data: Any, expected_key: str) -> dict:
    if not payload_data:
        return {}
    if isinstance(payload_data, dict):
        return payload_data
    if isinstance(payload_data, str):
        payload_data = payload_data.strip()
        try:
            parsed = json.loads(payload_data)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        # Fallback 1: it might be double-wrapped JSON or escaped
        if (payload_data.startswith('"') and payload_data.endswith('"')) or (payload_data.startswith("'") and payload_data.endswith("'")):
            try:
                # Strip outermost quotes and unescape
                inner = json.loads(payload_data)
                if isinstance(inner, dict):
                    return inner
                parsed = json.loads(inner)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        # Fallback 2: raw value passed directly instead of dict (e.g. "filename.py")
        return {expected_key: payload_data}
    return {}

def parse_read_file_args(payload_data: Any) -> tuple[Optional[str], Optional[int], Optional[int]]:
    args = safe_parse_tool_args(payload_data, "path")
    if not isinstance(args, dict):
        return None, None, None

    file_path = args.get("path") or args.get("file") or args.get("target_file") or args.get("filepath")
    if not file_path or not isinstance(file_path, str):
        return None, None, None

    file_path = file_path.strip()

    start_line = args.get("start_line") or args.get("start") or args.get("startLine") or args.get("from_line") or args.get("from")
    end_line = args.get("end_line") or args.get("end") or args.get("endLine") or args.get("to_line") or args.get("to")
    line_val = args.get("line") or args.get("target_line") or args.get("around_line") or args.get("line_number")
    range_val = args.get("range")

    s_num, e_num = None, None

    if isinstance(range_val, (list, tuple)) and len(range_val) >= 2:
        try:
            s_num, e_num = int(range_val[0]), int(range_val[1])
        except (ValueError, TypeError):
            pass
    elif isinstance(range_val, str) and ("-" in range_val or ":" in range_val):
        m = re.split(r"[-:]", range_val.strip())
        if len(m) >= 2:
            try:
                s_num, e_num = int(m[0]), int(m[1])
            except (ValueError, TypeError):
                pass

    if start_line is not None:
        try:
            s_num = int(start_line)
        except (ValueError, TypeError):
            pass
    if end_line is not None:
        try:
            e_num = int(end_line)
        except (ValueError, TypeError):
            pass

    if line_val is not None and s_num is None:
        try:
            t = int(line_val)
            s_num = max(1, t - 50)
            e_num = t + 50
        except (ValueError, TypeError):
            pass

    # Extract path line suffixes like "file.kt:1520" or "file.kt#L1520-L1580" or "file.kt around line 1520"
    if not os.path.exists(file_path):
        match_range = re.search(r'^(.*?)[#:]L?(\d+)(?:[-:]L?(\d+))?$', file_path, re.IGNORECASE)
        if match_range:
            base_p = match_range.group(1).strip()
            if os.path.exists(base_p):
                file_path = base_p
                if s_num is None:
                    s_num = int(match_range.group(2))
                    if match_range.group(3):
                        e_num = int(match_range.group(3))
                    else:
                        e_num = s_num + 100
        else:
            match_around = re.search(r'^(.*?)\s+(?:around\s+line|lines?|L)\s*(\d+)(?:\s*-\s*(\d+))?', file_path, re.IGNORECASE)
            if match_around:
                base_p = match_around.group(1).strip()
                if os.path.exists(base_p):
                    file_path = base_p
                    if s_num is None:
                        t = int(match_around.group(2))
                        if match_around.group(3):
                            s_num = t
                            e_num = int(match_around.group(3))
                        else:
                            s_num = max(1, t - 50)
                            e_num = t + 50

    return file_path, s_num, e_num

def extract_instructions(payload: Any) -> str:
    if not payload:
        return ""
    if isinstance(payload, str):
        return payload.strip()
    if isinstance(payload, dict):
        for key in ["instructions", "instruction", "task", "prompt", "command", "text", "query"]:
            if key in payload and isinstance(payload[key], str):
                return payload[key].strip()
        if len(payload) == 1:
            val = list(payload.values())[0]
            if isinstance(val, str):
                return val.strip()
        return json.dumps(payload)
    if isinstance(payload, list):
        return "\n".join(str(item) for item in payload)
    return str(payload)
