"""Workspace path resolution, command rules, edit backups, and tool dispatch."""

import difflib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional

from serenity_core import state
from serenity_core.inference.manager import get_candidate_model_dirs
from serenity_core.security.vault import validate_path_containment
from serenity_core.tools.parser import (
    normalize_tool_target,
    parse_read_file_args,
    safe_parse_tool_args,
)

LongTermMemoryManager = state.LongTermMemoryManager
log_message = state.log_message
workspace_dir = state.workspace_dir

def _extra_workspace_dirs() -> List[str]:
    raw = os.environ.get("SERENITY_WORKSPACE_DIR", "")
    paths: List[str] = []
    if raw:
        paths.extend([path.strip() for path in raw.replace(";", os.pathsep).split(os.pathsep) if path.strip()])
    for c in state.get_attr("allowed_workspaces", state.allowed_workspaces) or []:
        if c and os.path.exists(c):
            abs_c = os.path.abspath(c)
            if abs_c not in paths:
                paths.append(abs_c)
    return paths


def _get_active_mcp_roots() -> List[str]:
    return state.get_attr("active_mcp_roots", state.active_mcp_roots)


def _uri_to_fs_path(uri_or_path: str) -> Optional[str]:
    """Converts a file:// URI or filesystem path to a normalized absolute path."""
    if not uri_or_path or not isinstance(uri_or_path, str):
        return None
    raw = uri_or_path.strip()
    if not raw:
        return None
    if raw.lower().startswith("file://"):
        from urllib.parse import urlparse, unquote
        parsed = urlparse(raw)
        path_part = unquote(parsed.path or "")
        if sys.platform == "win32" and len(path_part) >= 3 and path_part[0] == "/" and path_part[2] == ":":
            path_part = path_part[1:]
        raw = path_part
    return os.path.abspath(raw) if raw else None


def _update_mcp_roots_from_params(params: Dict[str, Any]):
    """Updates active_mcp_roots from MCP initialize / roots_changed params."""
    if not isinstance(params, dict):
        return
    extracted: List[str] = []
    if isinstance(params.get("roots"), list):
        for r in params["roots"]:
            uri = r.get("uri") if isinstance(r, dict) else (r if isinstance(r, str) else None)
            p = _uri_to_fs_path(uri) if uri else None
            if p and os.path.isdir(p) and p not in extracted:
                extracted.append(p)
    for key in ("rootUri", "rootPath"):
        if params.get(key):
            p = _uri_to_fs_path(str(params[key]))
            if p and os.path.isdir(p) and p not in extracted:
                extracted.append(p)
    if extracted:
        state.set_attr("active_mcp_roots", extracted)
        log_message(f"[MCP Roots] Active workspace roots set to: {extracted}")


def get_primary_workspace_dir(req_workspace: Optional[str] = None) -> str:
    """Returns the effective workspace directory: request workspace > MCP roots > SERENITY_WORKSPACE_DIR > server directory."""
    if req_workspace and isinstance(req_workspace, str) and req_workspace.strip():
        rw = os.path.abspath(req_workspace.strip())
        if os.path.exists(rw):
            return rw
    for r in _get_active_mcp_roots():
        if os.path.isdir(r):
            return os.path.abspath(r)
    extra = _extra_workspace_dirs()
    if extra:
        for d in extra:
            if os.path.exists(d):
                return os.path.abspath(d)
        return os.path.abspath(extra[0])
    return os.path.abspath(workspace_dir)


def resolve_workspace_path(path_val: Optional[str], req_workspace: Optional[str] = None) -> Optional[str]:
    """Resolves relative and absolute file/directory paths against workspace roots."""
    if not path_val or not isinstance(path_val, str):
        return None
    p = path_val.strip()
    if not p:
        return None
    if os.path.isabs(p):
        return os.path.abspath(p)

    primary = get_primary_workspace_dir(req_workspace)
    cand = os.path.abspath(os.path.join(primary, p))
    if os.path.exists(cand):
        return cand

    for root_dir in _get_active_mcp_roots():
        rc = os.path.abspath(os.path.join(root_dir, p))
        if os.path.exists(rc):
            return rc

    for extra_dir in _extra_workspace_dirs():
        extra_cand = os.path.abspath(os.path.join(extra_dir, p))
        if os.path.exists(extra_cand):
            return extra_cand

    server_cand = os.path.abspath(os.path.join(workspace_dir, p))
    if os.path.exists(server_cand):
        return server_cand

    return cand


def is_path_allowed(file_path: Optional[str], req_workspace: Optional[str] = None) -> bool:
    """Restricts filesystem tools to the workspace, MCP roots, dynamic environment paths, model directories."""
    if not file_path or not isinstance(file_path, str):
        return False
    try:
        resolved = resolve_workspace_path(file_path, req_workspace) or file_path
        abs_path = os.path.abspath(resolved)
        base_name = os.path.basename(abs_path).lower()
        if base_name == ".env" or base_name.startswith(".env.") or ".env" in base_name:
            return False

        allowed = get_candidate_model_dirs() + _extra_workspace_dirs() + list(_get_active_mcp_roots())
        if req_workspace and isinstance(req_workspace, str) and req_workspace.strip():
            allowed.append(os.path.abspath(req_workspace.strip()))

        return validate_path_containment(abs_path, workspace_dir, allowed_dirs=allowed)
    except Exception:
        return False

_TOOL_REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    "mcp:vault:semantic_search": ("query",),
    "mcp:filesystem:grep_search": ("query",),
    "mcp:filesystem:read_file": ("path",),
    "mcp:filesystem:write_file": ("path",),
    "mcp:filesystem:run_command": ("command",),
}


def validate_tool_schema(normalized_target: str, args: Any) -> Optional[str]:
    """Validates required arguments before tool execution, returning an error message if invalid."""
    req_fields = _TOOL_REQUIRED_PARAMS.get(normalized_target)
    if not req_fields:
        return None
    if not isinstance(args, dict):
        return f"Expected dict arguments for {normalized_target}."
    for field in req_fields:
        val = args.get(field)
        if val is None or (isinstance(val, str) and not val.strip()):
            # Allow common aliases handled by individual tool branches
            if field == "path" and any(args.get(k) for k in ("file", "filepath", "target_file")):
                continue
            if field == "query" and args.get("search"):
                continue
            return f"Missing required parameter '{field}' for {normalized_target}."
    return None


def _run_coro_sync(coro):
    """Run an async coroutine from synchronous dispatch_tool_call safely."""
    import asyncio
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def dispatch_tool_call(
    target: str,
    payload_data: Any,
    mode: str = "agent",
    step_num: int = 1,
    workspace_dir: Optional[str] = None,
    command_approved: bool = False,
) -> Dict[str, Any]:
    target_raw = (target or "").strip()
    normalized_target = normalize_tool_target(target_raw) or target_raw
    autonomy_lvl = int(state.get_attr("autonomy_level", state.autonomy_level) or 0)
    raw_perm = state.get_attr("permission_level", state.permission_level)
    perm_lvl, _ = state.sync_permission_autonomy(
        perm=None if autonomy_lvl == 0 else raw_perm,
        autonomy=autonomy_lvl,
    )

    is_edit_tool = normalized_target in ["mcp:filesystem:write_file", "mcp:filesystem:insert_edit_into_file", "mcp:filesystem:replace_string_in_file", "mcp:filesystem:multi_replace_string_in_file"]        
    if (mode in ["explore", "plan"] or perm_lvl == "read_only") and is_edit_tool:
        err_msg = f"[System Tool Error: Action blocked. You are in {mode.upper()} mode (Permission: {perm_lvl}), which is read-only. Modifying files is forbidden.]"
        log_message(f"[Constraint Blocked] Blocked write tool {normalized_target} in {mode} mode (Permission={perm_lvl}).")
        return {
            "tool_context": f"\n\n{err_msg}\n",
            "raw_output": err_msg,
            "is_error": True,
            "proof_tag": None,
            "backup_id": None,
            "status": "error",
            "details": f"blocked by read-only mode ({mode})",
            "target_norm": normalized_target,
            "file_path": None
        }   

    if normalized_target == "mcp:filesystem:run_command":
        if mode in ["explore", "plan"] or perm_lvl in ("read_only", "edit"):
            err_msg = f"[System Tool Error: Command execution blocked by Permission Level '{perm_lvl}' policy.]"
            log_message(f"[Constraint Blocked] Blocked run_command under Permission={perm_lvl}.")
            return {
                "tool_context": f"\n\n{err_msg}\n",
                "raw_output": err_msg,
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Blocked by Permission {perm_lvl}",
                "target_norm": normalized_target,
                "file_path": None
            }
        try:
            from serenity_core.tools.approval import is_command_catastrophic, is_command_preapproved

            args = safe_parse_tool_args(payload_data, "command")
            command = args.get("command") if isinstance(args, dict) else (payload_data if isinstance(payload_data, str) else None)
            if command:
                if is_command_catastrophic(command) or (not command_approved and not is_command_preapproved(command)):
                    err_msg = f"[System Tool Error: Command execution blocked by security policy: '{command}']"
                    log_message(f"[Constraint Blocked] Blocked command execution: {command}")
                    return {
                        "tool_context": f"\n\n{err_msg}\n",
                        "raw_output": err_msg,
                        "is_error": True,
                        "proof_tag": None,
                        "backup_id": None,
                        "status": "error",
                        "details": "Blocked by security policy",
                        "target_norm": normalized_target,
                        "file_path": None
                    }
                sub_env = {k: v for k, v in os.environ.items() if k not in ["LOCAL_API_KEY", "OPENAI_API_KEY", "OPENAIAPI_KEY"]}
                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                cmd_cwd = get_primary_workspace_dir(workspace_dir)
                if sys.platform == "win32":
                    import base64
                    ps_script = f"$ProgressPreference = 'SilentlyContinue'; {command}"
                    encoded_cmd = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
                    cmd_argv = ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded_cmd]
                else:
                    cmd_argv = ["/bin/bash", "-lc", command]
                result = subprocess.run(cmd_argv, shell=False, capture_output=True, text=True, timeout=30, env=sub_env, cwd=cmd_cwd, creationflags=flags)
                stdout = result.stdout[:2000] if result.stdout else ""
                stderr = result.stderr[:2000] if result.stderr else ""
                is_err = result.returncode != 0
                out_text = f"Command Exited with {result.returncode}\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
                tool_ctx = f"\n\n[System Tool Response: {out_text}]\n"
                log_message(f"[Tool Success] Executed command: {command}")
                return {
                    "tool_context": tool_ctx,
                    "raw_output": stdout + stderr,
                    "is_error": is_err,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "success" if not is_err else "error",
                    "details": f"Exit {result.returncode}",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            else:
                return {
                    "tool_context": "\n\n[System Tool Error: No command provided]\n",
                    "raw_output": "Error: No command provided",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "No command provided",
                    "target_norm": normalized_target,
                    "file_path": None
                }
        except subprocess.TimeoutExpired:
            return {
                "tool_context": "\n\n[System Tool Error: Command timed out after 30 seconds]\n",
                "raw_output": "Error: Command timed out after 30 seconds",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Timed out after 30s",
                "target_norm": normalized_target,
                "file_path": None
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Command failed: {e}]\n",
                "raw_output": f"Error: Command failed: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:filesystem:list_directory":
        try:
            args = safe_parse_tool_args(payload_data, "path")
            raw_dir = (
                args.get("path") or args.get("directory") or args.get("dir") or "."
            ) if isinstance(args, dict) else (payload_data if isinstance(payload_data, str) else ".")
            dir_path = resolve_workspace_path(raw_dir, workspace_dir)

            if not dir_path or not is_path_allowed(dir_path, workspace_dir):
                return {
                    "tool_context": f"\n\n[System Tool Error: Access to '{raw_dir}' is restricted or path missing.]\n",
                    "raw_output": f"Error: Access restricted or path missing: '{raw_dir}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Access restricted",
                    "target_norm": normalized_target,
                    "file_path": raw_dir
                }
            if not os.path.exists(dir_path):
                return {
                    "tool_context": f"\n\n[System Tool Error: Directory '{raw_dir}' not found.]\n",
                    "raw_output": f"Error: Directory not found: '{raw_dir}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Directory not found",
                    "target_norm": normalized_target,
                    "file_path": raw_dir
                }
            if not os.path.isdir(dir_path):
                return {
                    "tool_context": f"\n\n[System Tool Error: '{raw_dir}' is not a directory.]\n",
                    "raw_output": f"Error: Not a directory: '{raw_dir}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Not a directory",
                    "target_norm": normalized_target,
                    "file_path": raw_dir
                }
            depth = 1
            if isinstance(args, dict) and args.get("depth") is not None:
                try:
                    depth = max(1, min(3, int(args.get("depth"))))
                except Exception:
                    depth = 1

            entries: List[str] = []
            def _walk_dir(current_dir: str, prefix: str, cur_depth: int):
                with os.scandir(current_dir) as it:
                    for entry in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
                        if entry.name.lower().startswith(".env"):
                            continue
                        if cur_depth > 1 and entry.is_dir() and entry.name in NOISE_DIRS:
                            continue
                        try:
                            if entry.is_dir():
                                entries.append(f"dir:  {prefix}{entry.name}/")
                                if cur_depth < depth and len(entries) < 200 and entry.name not in NOISE_DIRS:
                                    _walk_dir(entry.path, f"{prefix}{entry.name}/", cur_depth + 1)
                            else:
                                size = entry.stat().st_size
                                entries.append(f"file: {prefix}{entry.name} ({size} bytes)")
                        except Exception:
                            entries.append(f"unknown: {prefix}{entry.name}")
                        if len(entries) >= 200:
                            break

            _walk_dir(dir_path, "", 1)
                        
            total = len(entries)
            if total > 200:
                entries = entries[:200] + [f"... truncated, {total} total entries"]

            out = "\n".join(entries) if entries else "(empty_directory)"
            display_dir = raw_dir if raw_dir != "." else os.path.basename(dir_path) or dir_path
            tool_ctx = f"\n\n[System Tool Response: Directory listing for '{display_dir}' ({total} entries)]\n{out}\n"
            log_message(f"[Tool Success] Listed directory: {dir_path} ({total} entries)")
            return {
                "tool_context": tool_ctx,
                "raw_output": out,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"{total} entries",
                "target_norm": normalized_target,
                "file_path": dir_path
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Failed to list directory: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "List failed",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:filesystem:get_workspace_overview":
        try:
            args = safe_parse_tool_args(payload_data, "max_depth")
            max_depth = 2
            if isinstance(args, dict) and args.get("max_depth") is not None:
                try:
                    max_depth = max(1, min(4, int(args.get("max_depth"))))
                except Exception:
                    max_depth = 2
            root_ws = get_primary_workspace_dir(workspace_dir)
            tree_lines: List[str] = [f"Workspace Root: {root_ws}"]
            def _tree(cur: str, indent: str, d: int):
                if d > max_depth or len(tree_lines) >= 200:
                    return
                with os.scandir(cur) as it:
                    for entry in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
                        if entry.name.lower().startswith(".env"):
                            continue
                        if entry.is_dir():
                            if entry.name in NOISE_DIRS:
                                continue
                            tree_lines.append(f"{indent}{entry.name}/")
                            _tree(entry.path, indent + "  ", d + 1)
                        else:
                            tree_lines.append(f"{indent}{entry.name}")
                        if len(tree_lines) >= 200:
                            break
            _tree(root_ws, "  ", 1)
            out_text = "\n".join(tree_lines)
            return {
                "tool_context": f"\n\n[System Tool Response: Workspace Overview]\n{out_text}\n",
                "raw_output": out_text,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"{len(tree_lines)} entries",
                "target_norm": normalized_target,
                "file_path": root_ws
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Workspace overview failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Overview failed",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:filesystem:grep_search":
        try:
            args = safe_parse_tool_args(payload_data, "query")
            query = (args.get("query") or args.get("pattern") or args.get("search") or "") if isinstance(args, dict) else (payload_data if isinstance(payload_data, str) else "")
            raw_search = (args.get("path") or args.get("directory") or ".") if isinstance(args, dict) else "."
            search_path = resolve_workspace_path(raw_search, workspace_dir)
            if not query:
                return {
                    "tool_context": "\n\n[System Tool Error: No search query provided]\n",
                    "raw_output": "Error: Missing query",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Missing query",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            if not search_path or not is_path_allowed(search_path, workspace_dir):
                return {
                    "tool_context": f"\n\n[System Tool Error: Search path not allowed: {raw_search}]\n",
                    "raw_output": f"Error: Path not allowed: {raw_search}",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Path not allowed",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            if not os.path.exists(search_path):
                return {
                    "tool_context": f"\n\n[System Tool Error: Search path does not exist: {raw_search}]\n",
                    "raw_output": f"Error: Path does not exist: {raw_search}",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Path not found",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            matches = []
            primary_ws = get_primary_workspace_dir(workspace_dir)
            if os.path.isfile(search_path):
                try:
                    with open(search_path, "r", encoding="utf-8", errors="ignore") as f:
                        for line_idx, line in enumerate(f, start=1):
                            if query.lower() in line.lower():
                                rel_p = os.path.relpath(search_path, primary_ws)
                                matches.append(f"{rel_p}:{line_idx}: {line.strip()[:140]}")
                                if len(matches) >= 50:
                                    break
                except Exception:
                    pass
            else:
                for root, dirs, files in os.walk(search_path):
                    dirs[:] = [d for d in dirs if d not in [".git", ".serenity_cache", "node_modules", "__pycache__", ".venv", "venv"]]
                    for fname in files:
                        full_p = os.path.join(root, fname)
                        if is_path_allowed(full_p, workspace_dir):
                            try:
                                if os.path.getsize(full_p) > 2_000_000:
                                    continue
                                with open(full_p, "r", encoding="utf-8", errors="ignore") as f:
                                    for line_idx, line in enumerate(f, start=1):
                                        if query.lower() in line.lower():
                                            rel_p = os.path.relpath(full_p, primary_ws)
                                            matches.append(f"{rel_p}:{line_idx}: {line.strip()[:140]}")
                                            if len(matches) >= 50:
                                                break
                            except Exception:
                                pass
                    if len(matches) >= 50:
                        break
            out_text = "\n".join(matches) if matches else f"No matches found for '{query}'."
            tool_ctx = f"\n\n[System Tool Response: Grep search for '{query}']\n{out_text}\n"
            return {
                "tool_context": tool_ctx,
                "raw_output": out_text,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"Found {len(matches)} matches",
                "target_norm": normalized_target,
                "file_path": search_path
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Grep search failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Grep failed",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:plan:create_or_update_plan":
        try:
            args = safe_parse_tool_args(payload_data, "steps")
            steps = args.get("steps", []) if isinstance(args, dict) else []
            focus = args.get("current_focus", "In progress") if isinstance(args, dict) else "In progress"
            global active_system_plan
            active_system_plan = {"focus": focus, "steps": steps}
            plan_str = f"Plan Focus: {focus}\n" + "\n".join([f"- {s}" for s in steps])
            tool_ctx = f"\n\n[System Tool Response: Plan updated successfully]\n{plan_str}\n"
            return {
                "tool_context": tool_ctx,
                "raw_output": plan_str,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"Plan updated ({len(steps)} steps)",
                "target_norm": normalized_target,
                "file_path": None
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Plan update failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Plan error",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:filesystem:read_file":
        try:
            raw_path, start_line, end_line = parse_read_file_args(payload_data)
            file_path = resolve_workspace_path(raw_path, workspace_dir)
            if not file_path or not is_path_allowed(file_path, workspace_dir):
                return {
                    "tool_context": f"\n\n[System Tool Error: Access to '{raw_path}' is restricted or path missing.]\n",
                    "raw_output": f"Error: Access restricted or path missing: '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Access restricted",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            if not os.path.exists(file_path):
                return {
                    "tool_context": f"\n\n[System Tool Error: File '{raw_path}' was not found.]\n",
                    "raw_output": f"Error: File not found: '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "File not found",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                file_contents = f.read()

            file_lines = file_contents.splitlines()
            total_lines = len(file_lines)

            if start_line is not None and end_line is not None:
                s = max(1, int(start_line))
                e = min(total_lines, int(end_line))
                sliced_lines = [f"{idx}: {line}" for idx, line in enumerate(file_lines[s-1:e], start=s)]
                response_content = "\n".join(sliced_lines)
                tool_ctx = f"\n\n[System Tool Response: Contents of file '{raw_path}' (Lines {s}-{e} of {total_lines})]\n{response_content}\n"
            else:
                if total_lines > 150:
                    sliced_lines = [f"{idx}: {line}" for idx, line in enumerate(file_lines[:100], start=1)]
                    response_content = "\n".join(sliced_lines)
                    warn_msg = f"\n... [File too large ({total_lines} lines). Auto-truncated to first 100 lines. Use 'read_file' with 'start_line' and 'end_line' or 'grep_search' to target code.] ...\n"
                    tool_ctx = f"\n\n[System Tool Response: Contents of file '{raw_path}' (First 100 lines of {total_lines})]\n{response_content}{warn_msg}"
                else:
                    sliced_lines = [f"{idx}: {line}" for idx, line in enumerate(file_lines, start=1)]
                    response_content = "\n".join(sliced_lines)
                    tool_ctx = f"\n\n[System Tool Response: Contents of file '{raw_path}']\n{response_content}\n"

            log_message(f"[Tool Success] Read {len(file_contents)} characters from: {file_path}")
            return {
                "tool_context": tool_ctx,
                "raw_output": response_content,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"Read {total_lines} lines",
                "target_norm": normalized_target,
                "file_path": file_path
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Failed to read file: {e}]\n",
                "raw_output": f"Error: Failed to read file: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Failed to read file",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:filesystem:write_file":
        try:
            args = safe_parse_tool_args(payload_data, "path")
            raw_path = (args.get("path") or args.get("file") or args.get("filepath") or args.get("target_file")) if isinstance(args, dict) else None
            content = (args.get("content") or args.get("code") or args.get("text") or args.get("data") or args.get("body") or "") if isinstance(args, dict) else ""
            if not isinstance(content, str):
                content = str(content)
            file_path = resolve_workspace_path(raw_path, workspace_dir)
            if not file_path or not is_path_allowed(file_path, workspace_dir):
                return {
                    "tool_context": "\n\n[System Tool Error: Access restricted or path missing for write_file.]\n",
                    "raw_output": "Error: Access restricted or path missing for write_file",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Access restricted",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            b_id, old_c = create_edit_backup(file_path)
            parent_dir = os.path.dirname(file_path)
            if parent_dir and not os.path.exists(parent_dir):
                os.makedirs(parent_dir, exist_ok=True)
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(content)
            dels, adds = calculate_diff_counts(old_c, content)
            rel_name = os.path.basename(file_path)
            proof_tag = f"edited:{rel_name}-{dels}+{adds}"
            tool_ctx = f"\n\n[System Tool Response: Successfully wrote {len(content)} characters to '{raw_path}']\nPROOF: {proof_tag} (backup:{b_id})\n"
            log_message(f"[Tool Success] Wrote file: {file_path} ({proof_tag})")
            return {
                "tool_context": tool_ctx,
                "raw_output": f"Successfully wrote {len(content)} bytes to '{raw_path}'",
                "is_error": False,
                "proof_tag": proof_tag,
                "backup_id": b_id,
                "status": "success",
                "details": f"{proof_tag} (backup:{b_id})",
                "target_norm": normalized_target,
                "file_path": file_path
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Failed to write file: {e}]\n",
                "raw_output": f"Error: Failed to write file: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Failed to write file",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target in ["mcp:filesystem:insert_edit_into_file", "mcp:filesystem:replace_string_in_file"]:
        try:
            args = safe_parse_tool_args(payload_data, "path")
            raw_path = (args.get("path") or args.get("file") or args.get("filepath") or args.get("target_file")) if isinstance(args, dict) else None
            target_content = (args.get("target_content") or args.get("search_string") or args.get("search_text") or args.get("old_content") or args.get("target") or "") if isinstance(args, dict) else ""
            new_content = (args.get("new_content") or args.get("new_string") or args.get("replace_string") or args.get("code_to_insert") or args.get("replacement") or args.get("code") or "") if isinstance(args, dict) else ""
            file_path = resolve_workspace_path(raw_path, workspace_dir)
            if not file_path or not is_path_allowed(file_path, workspace_dir):
                return {
                    "tool_context": f"\n\n[System Tool Error: Access to '{raw_path}' is restricted for security.]\n",
                    "raw_output": f"Error: Path access restricted: '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Access restricted",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            if not os.path.exists(file_path):
                return {
                    "tool_context": f"\n\n[System Tool Error: File '{raw_path}' not found.]\n",
                    "raw_output": f"Error: File not found: '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "File not found",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            b_id, old_c = create_edit_backup(file_path)
            if target_content in old_c:
                if normalized_target.endswith("insert_edit_into_file"):
                    modified = old_c.replace(target_content, target_content + "\n" + new_content, 1)
                    action_word = "inserted content in"
                else:
                    modified = old_c.replace(target_content, new_content, 1)
                    action_word = "replaced content in"
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(modified)
                dels, adds = calculate_diff_counts(old_c, modified)
                rel_name = os.path.basename(file_path)
                proof_tag = f"edited:{rel_name}-{dels}+{adds}"
                tool_ctx = f"\n\n[System Tool Response: Successfully {action_word} '{raw_path}']\nPROOF: {proof_tag} (backup:{b_id})\n"
                log_message(f"[Tool Success] {action_word}: {file_path} ({proof_tag})")
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Successfully {action_word} '{raw_path}'",
                    "is_error": False,
                    "proof_tag": proof_tag,
                    "backup_id": b_id,
                    "status": "success",
                    "details": f"{proof_tag} (backup:{b_id})",
                    "target_norm": normalized_target,
                    "file_path": file_path
                }
            else:
                tool_ctx = f"\n\n[System Tool Error: target_content not found in '{raw_path}']\n"
                log_message(f"[Tool Warning] Target content not found in {file_path}")
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Error: target_content not found in '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "warning",
                    "details": "Target content not found",
                    "target_norm": normalized_target,
                    "file_path": file_path
                }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Edit failed: {e}]\n",
                "raw_output": f"Error: Edit failed: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Edit failed",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:filesystem:multi_replace_string_in_file":
        try:
            args = safe_parse_tool_args(payload_data, "path")
            raw_path = (args.get("path") or args.get("file") or args.get("filepath") or args.get("target_file")) if isinstance(args, dict) else None
            replacements = args.get("replacements", []) if isinstance(args, dict) else []
            file_path = resolve_workspace_path(raw_path, workspace_dir)
            if not file_path or not is_path_allowed(file_path, workspace_dir):
                return {
                    "tool_context": f"\n\n[System Tool Error: Access to '{raw_path}' is restricted for security.]\n",
                    "raw_output": f"Error: Path access restricted: '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Access restricted",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            if not os.path.exists(file_path):
                return {
                    "tool_context": f"\n\n[System Tool Error: File '{raw_path}' not found.]\n",
                    "raw_output": f"Error: File not found: '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "File not found",
                    "target_norm": normalized_target,
                    "file_path": raw_path
                }
            b_id, old_c = create_edit_backup(file_path)
            modified = old_c
            applied = 0
            for r in replacements:
                if isinstance(r, dict):
                    t = r.get("target_content") or r.get("search_string") or r.get("old_content") or ""
                    n = r.get("new_content") or r.get("new_string") or r.get("replace_string") or ""
                    if t and t in modified:
                        modified = modified.replace(t, n, 1)
                        applied += 1
            if applied > 0:
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(modified)
                dels, adds = calculate_diff_counts(old_c, modified)
                rel_name = os.path.basename(file_path)
                proof_tag = f"edited:{rel_name}-{dels}+{adds}"
                tool_ctx = f"\n\n[System Tool Response: Successfully applied {applied} replacements in '{raw_path}']\nPROOF: {proof_tag} (backup:{b_id})\n"
                log_message(f"[Tool Success] Multi-replaced in: {file_path} ({proof_tag})")
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Successfully applied {applied} replacements in '{raw_path}'",
                    "is_error": False,
                    "proof_tag": proof_tag,
                    "backup_id": b_id,
                    "status": "success",
                    "details": f"{proof_tag} (backup:{b_id})",
                    "target_norm": normalized_target,
                    "file_path": file_path
                }
            else:
                tool_ctx = f"\n\n[System Tool Error: No replacement targets found in '{raw_path}']\n"
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Error: No replacement targets found in '{raw_path}'",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "warning",
                    "details": "No targets matched",
                    "target_norm": normalized_target,
                    "file_path": file_path
                }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Multi-replace failed: {e}]\n",
                "raw_output": f"Error: Multi-replace failed: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": "Multi-replace failed",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:vault:semantic_search":
        try:
            from serenity_core.tools.semantic_vault import TurboVecIndex

            args = safe_parse_tool_args(payload_data, "query")
            schema_err = validate_tool_schema(normalized_target, args)
            if schema_err:
                return {
                    "tool_context": f"\n\n[System Tool Parameter Error: {schema_err}]\n",
                    "raw_output": schema_err,
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Invalid parameters",
                    "target_norm": normalized_target,
                    "file_path": None,
                }
            query_text = (args.get("query") or args.get("search") or "") if isinstance(args, dict) else str(payload_data or "")
            top_k = int(args.get("top_k", 8) or 8) if isinstance(args, dict) else 8
            ws_target = get_primary_workspace_dir(workspace_dir)
            hits = TurboVecIndex().search_workspace(ws_target, query_text, top_k=top_k)
            if not hits:
                tool_ctx = f"\n\n[System Tool Response: No semantic matches found for '{query_text}']\n"
                raw_out = "No semantic matches found."
            else:
                lines = [
                    f"- {h['path']}:{h['start_line']}-{h['end_line']} [{h['kind']} {h['symbol']}] (score={h['score']})\n  {h['preview'].splitlines()[0] if h['preview'] else ''}"
                    for h in hits
                ]
                raw_out = json.dumps(hits, indent=2)
                tool_ctx = "\n\n[System Tool Response (SemanticVault):\n" + "\n".join(lines) + "\n]\n"
            return {
                "tool_context": tool_ctx,
                "raw_output": raw_out,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"{len(hits)} semantic hit(s)",
                "target_norm": normalized_target,
                "file_path": ws_target,
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Semantic search failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None,
            }

    elif normalized_target == "mcp:diagnostics:get_diagnostics":
        try:
            from serenity_core.tools.diagnostics import global_diagnostics_store

            args = safe_parse_tool_args(payload_data, "path")
            q_path = args.get("path") if isinstance(args, dict) else None
            q_sev = args.get("severity") if isinstance(args, dict) else None
            ws_target = get_primary_workspace_dir(workspace_dir)
            items = global_diagnostics_store.get_diagnostics(ws_target, path=q_path, severity=q_sev, limit=50)
            if not items:
                raw_out = "No active diagnostics reported."
                tool_ctx = "\n\n[System Tool Response (LSP Diagnostics): No active diagnostics.]\n"
            else:
                lines = [
                    f"- [{it['severity'].upper()}] {it['path']}:{it['line']}:{it['column']} ({it.get('source', 'lsp')}): {it['message']}"
                    for it in items
                ]
                raw_out = json.dumps(items, indent=2)
                tool_ctx = "\n\n[System Tool Response (LSP Diagnostics):\n" + "\n".join(lines) + "\n]\n"
            return {
                "tool_context": tool_ctx,
                "raw_output": raw_out,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"{len(items)} diagnostic(s)",
                "target_norm": normalized_target,
                "file_path": ws_target,
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Diagnostics lookup failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None,
            }

    elif normalized_target.startswith("mcp:git:"):
        try:
            from serenity_core.tools import git_ai

            ws_target = get_primary_workspace_dir(workspace_dir)
            args = safe_parse_tool_args(payload_data, "path")
            if normalized_target == "mcp:git:get_staged_diff":
                out = git_ai.get_staged_diff(ws_target) or "No staged changes."
            elif normalized_target == "mcp:git:generate_commit_message":
                out = _run_coro_sync(git_ai.generate_commit_message_ai(ws_target))
            elif normalized_target == "mcp:git:review_staged_diff":
                out = _run_coro_sync(git_ai.review_staged_diff_ai(ws_target))
            elif normalized_target == "mcp:git:get_hunk_context":
                fp = (args.get("file_path") or args.get("path") or "") if isinstance(args, dict) else ""
                lr = args.get("line_range", [1, 20]) if isinstance(args, dict) else [1, 20]
                out = git_ai.get_hunk_context(fp, lr if isinstance(lr, list) else [1, 20], ws_target)
            elif normalized_target == "mcp:git:resolve_merge_conflict":
                fp = (args.get("file_path") or args.get("path") or "") if isinstance(args, dict) else ""
                if not fp:
                    raise ValueError("Missing file_path for resolve_merge_conflict.")
                res = _run_coro_sync(git_ai.resolve_merge_conflict_ai(fp, ws_target))
                out = json.dumps(res, indent=2)
            else:
                raise ValueError(f"Unsupported git tool: {normalized_target}")

            return {
                "tool_context": f"\n\n[System Tool Response ({normalized_target}):\n{out}\n]\n",
                "raw_output": out,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": normalized_target,
                "target_norm": normalized_target,
                "file_path": ws_target,
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: {normalized_target} failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None,
            }

    elif normalized_target.startswith("mcp:dynamic:"):
        try:
            from serenity_core.tools.dynamic_tools import (
                DynamicToolRegistry,
                execute_dynamic_tool,
                propose_dynamic_tool,
            )

            ws_target = get_primary_workspace_dir(workspace_dir)
            args = safe_parse_tool_args(payload_data, "name")
            if normalized_target == "mcp:dynamic:list_dynamic_tools":
                tools = DynamicToolRegistry(workspace_dir=ws_target).list_tools()
                out = json.dumps({"tools": tools}, indent=2)
                return {
                    "tool_context": f"\n\n[System Tool Response (Dynamic Tools):\n{out}\n]\n",
                    "raw_output": out,
                    "is_error": False,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "success",
                    "details": f"{len(tools)} dynamic tool(s)",
                    "target_norm": normalized_target,
                    "file_path": ws_target,
                }

            perm = state.get_attr("permission_level", state.permission_level)
            if perm == "read_only":
                err = "Dynamic tool authoring/execution is blocked under read_only permission level."
                return {
                    "tool_context": f"\n\n[System Tool Error: {err}]\n",
                    "raw_output": err,
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": err,
                    "target_norm": normalized_target,
                    "file_path": None,
                }

            if normalized_target == "mcp:dynamic:propose_dynamic_tool":
                t_name = str((args.get("name") if isinstance(args, dict) else "") or "").strip()
                t_code = str((args.get("code") if isinstance(args, dict) else "") or "")
                ok, msg, fpath = _run_coro_sync(propose_dynamic_tool(t_name, t_code, workspace_dir=ws_target))
                return {
                    "tool_context": f"\n\n[System Tool Response (propose_dynamic_tool): ok={ok}, msg={msg}, file={fpath}]\n",
                    "raw_output": json.dumps({"ok": ok, "message": msg, "file_path": fpath}),
                    "is_error": not ok,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "success" if ok else "error",
                    "details": msg,
                    "target_norm": normalized_target,
                    "file_path": fpath or ws_target,
                }

            if normalized_target == "mcp:dynamic:execute_dynamic_tool":
                t_name = str((args.get("name") or args.get("tool_name") if isinstance(args, dict) else "") or "").strip()
                t_args = args.get("args", {}) if isinstance(args, dict) else {}
                if not isinstance(t_args, dict):
                    t_args = {}
                res = _run_coro_sync(execute_dynamic_tool(t_name, t_args, workspace_dir=ws_target))
                out = json.dumps({
                    "success": res.success,
                    "return_value": res.return_value,
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                    "error": res.error,
                }, indent=2, default=str)
                return {
                    "tool_context": f"\n\n[System Tool Response (execute_dynamic_tool '{t_name}'):\n{out}\n]\n",
                    "raw_output": out,
                    "is_error": not res.success,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "success" if res.success else "error",
                    "details": res.error or "Executed",
                    "target_norm": normalized_target,
                    "file_path": ws_target,
                }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: {normalized_target} failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None,
            }

    elif normalized_target == "mcp:memory:store_memory":
        try:
            args = safe_parse_tool_args(payload_data, "content")
            key = args.get("key") or f"mem_{int(time.time()*1000)}"
            category = args.get("category") or "general"
            content = args.get("content") or (payload_data if isinstance(payload_data, str) else "")
            if not content:
                return {
                    "tool_context": "\n\n[System Tool Error: Missing content to store in memory]\n",
                    "raw_output": "Error: Missing content",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Missing content",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            entry = LongTermMemoryManager.store(key, category, content)
            tool_ctx = f"\n\n[System Tool Response: Stored persistent long-term memory under key '{entry['key']}' ({entry['category']})]\n"
            return {
                "tool_context": tool_ctx,
                "raw_output": f"Memory stored: {entry['key']}",
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"Stored '{entry['key']}' ({entry['category']})",
                "target_norm": normalized_target,
                "file_path": None
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Failed to store memory: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:memory:query_memory":
        try:
            args = safe_parse_tool_args(payload_data, "query")
            query_text = (args.get("query") or args.get("search") or "") if isinstance(args, dict) else (payload_data if isinstance(payload_data, str) else "")
            category = args.get("category") if isinstance(args, dict) else None
            results = LongTermMemoryManager.query(query_text, category)
            if not results:
                tool_ctx = f"\n\n[System Tool Response: No long-term memory entries found matching '{query_text}']\n"
                out_str = "No matching memories found."
            else:
                lines = [f"Found {len(results)} long-term memory entries:"]
                for it in results:
                    lines.append(f"• [{it.get('category','').upper()}] {it.get('key')}: {it.get('content')}")
                out_str = "\n".join(lines)
                tool_ctx = f"\n\n[System Tool Response: {out_str}]\n"
            return {
                "tool_context": tool_ctx,
                "raw_output": out_str,
                "is_error": False,
                "proof_tag": None,
                "backup_id": None,
                "status": "success",
                "details": f"{len(results)} memories found",
                "target_norm": normalized_target,
                "file_path": None
            }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Failed to query memory: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:memory:update_memory":
        try:
            args = safe_parse_tool_args(payload_data, "content")
            key = args.get("key") or ""
            content = args.get("content") or ""
            if not key or not content:
                return {
                    "tool_context": "\n\n[System Tool Error: Both 'key' and 'content' are required to update memory]\n",
                    "raw_output": "Error: Missing key or content",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Missing key or content",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            res = LongTermMemoryManager.update(key, content)
            if res:
                tool_ctx = f"\n\n[System Tool Response: Successfully updated memory '{key}']\n"
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Updated memory: {key}",
                    "is_error": False,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "success",
                    "details": f"Updated '{key}'",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            else:
                tool_ctx = f"\n\n[System Tool Error: Memory key '{key}' not found to update]\n"
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Memory key not found: {key}",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "warning",
                    "details": "Key not found",
                    "target_norm": normalized_target,
                    "file_path": None
                }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Update memory failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None
            }

    elif normalized_target == "mcp:memory:delete_memory":
        try:
            args = safe_parse_tool_args(payload_data, "key")
            key = (args.get("key") or (payload_data if isinstance(payload_data, str) else "")).strip()
            if not key:
                return {
                    "tool_context": "\n\n[System Tool Error: Key required to delete memory]\n",
                    "raw_output": "Error: Missing key",
                    "is_error": True,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "error",
                    "details": "Missing key",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            deleted = LongTermMemoryManager.delete(key)
            if deleted:
                tool_ctx = f"\n\n[System Tool Response: Deleted memory entry '{key}']\n"
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Deleted memory: {key}",
                    "is_error": False,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "success",
                    "details": f"Deleted '{key}'",
                    "target_norm": normalized_target,
                    "file_path": None
                }
            else:
                tool_ctx = f"\n\n[System Tool Response: Memory entry '{key}' was not found]\n"
                return {
                    "tool_context": tool_ctx,
                    "raw_output": f"Not found: {key}",
                    "is_error": False,
                    "proof_tag": None,
                    "backup_id": None,
                    "status": "warning",
                    "details": "Key not found",
                    "target_norm": normalized_target,
                    "file_path": None
                }
        except Exception as e:
            return {
                "tool_context": f"\n\n[System Tool Error: Delete memory failed: {e}]\n",
                "raw_output": f"Error: {e}",
                "is_error": True,
                "proof_tag": None,
                "backup_id": None,
                "status": "error",
                "details": f"Error: {e}",
                "target_norm": normalized_target,
                "file_path": None
            }

    else:
        err_msg = f"[System Tool Error: Tool '{target_raw}' is unknown or not supported]"
        return {
            "tool_context": f"\n\n{err_msg}\n",
            "raw_output": err_msg,
            "is_error": True,
            "proof_tag": None,
            "backup_id": None,
            "status": "error",
            "details": f"Unknown tool: {target_raw}",
            "target_norm": normalized_target,
            "file_path": None
        }


COMMAND_RULES = [
    # Blacklisted rules first (if any match, block it!)
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+log\b.*\s--output(=|\s|$)", False),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+branch\b.*\s-(d|D|m|M|-delete|-force)\b", False),
    (r"^column\b.*\s-c\s+[0-9]{4,}", False),
    (r"^date\b.*\s(-s|--set)\b", False),
    (r"^find\b.*\s-(delete|exec|execdir|fprint|fprintf|fls|ok|okdir)\b", False),
    (r"^rg\b.*\s(--pre|--hostname-bin)\b", False),
    (r"^sed\b.*\s(-[a-zA-Z]*(e|f)[a-zA-Z]*|--expression|--file)\b", False),
    (r"^sed\b.*s\/.*\/.*\/[ew]", False),
    (r"^sed\b.*;W", False),
    (r"^sort\b.*\s-(o|S)\b", False),
    (r"^tree\b.*\s-o\b", False),
    (r"^rm\b", False),
    (r"^rmdir\b", False),
    (r"^del\b", False),
    (r"^Remove-Item\b", False),
    (r"^ri\b", False),
    (r"^rd\b", False),
    (r"^erase\b", False),
    (r"^dd\b", False),
    (r"^ps\b", False),
    (r"^top\b", False),
    (r"^Stop-Process\b", False),
    (r"^spps\b", False),
    (r"^curl\b", False),
    (r"^wget\b", False),
    (r"\.env\b", False),
    (r"\b\.env", False),
    (r"^python(\.exe)?\s+-c\b", False),
    (r"^py\s+-c\b", False),
    (r"^python(\.exe)?(\s+-i\b|\s*$)", False),
    (r"^py(\s+-i\b|\s*$)", False),

    # Whitelisted rules
    (r"^cd(\s+|$)", True),
    (r"^echo(\s+|$)", True),
    (r"^ls(\s+|$)", True),
    (r"^dir(\s+|$)", True),
    (r"^pwd(\s+|$)", True),
    (r"^cat(\s+|$)", True),
    (r"^head(\s+|$)", True),
    (r"^tail(\s+|$)", True),
    (r"^findstr(\s+|$)", True),
    (r"^wc(\s+|$)", True),
    (r"^tr(\s+|$)", True),
    (r"^cut(\s+|$)", True),
    (r"^cmp(\s+|$)", True),
    (r"^which(\s+|$)", True),
    (r"^basename(\s+|$)", True),
    (r"^dirname(\s+|$)", True),
    (r"^realpath(\s+|$)", True),
    (r"^readlink(\s+|$)", True),
    (r"^stat(\s+|$)", True),
    (r"^file(\s+|$)", True),
    (r"^od(\s+|$)", True),
    (r"^du(\s+|$)", True),
    (r"^df(\s+|$)", True),
    (r"^sleep(\s+|$)", True),
    (r"^nl(\s+|$)", True),
    (r"^grep(\s+|$)", True),
    (r"^column(\s+|$)", True),
    (r"^date(\s+|$)", True),
    (r"^find(\s+|$)", True),
    (r"^rg(\s+|$)", True),
    (r"^sed(\s+|$)", True),
    (r"^sort(\s+|$)", True),
    (r"^tree(\s+|$)", True),
    (r"^xxd(\s+|$)", True),
    (r"^xxd\b(\s+-\S+)*\s+[^-\s]\\S*$", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+status\b", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+log\b", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+show\b", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+diff\b", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+ls-files\b", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+grep\b", True),
    (r"^git(\s+(-C\s+\S+|--no-pager))*\s+branch\b", True),
    (r"^docker\s+(ps|images|info|version|inspect|logs|top|stats|port|diff|search|events)\b", True),
    (r"^docker\s+(container|image|network|volume|context|system)\s+(ls|ps|inspect|history|show|df|info)\b", True),
    (r"^docker\s+compose\s+(ps|ls|top|logs|images|config|version|port|events)\b", True),
    (r"^Get-ChildItem(\s+|$)", True),
    (r"^type(\s+|$)", True),
    (r"^Get-Content(\s+|$)", True),
    (r"^Get-Date(\s+|$)", True),
    (r"^Get-Random(\s+|$)", True),
    (r"^Get-Location(\s+|$)", True),
    (r"^Set-Location(\s+|$)", True),
    (r"^Write-Host(\s+|$)", True),
    (r"^Write-Output(\s+|$)", True),
    (r"^Out-String(\s+|$)", True),
    (r"^Split-Path(\s+|$)", True),
    (r"^Join-Path(\s+|$)", True),
    (r"^Start-Sleep(\s+|$)", True),
    (r"^Where-Object(\s+|$)", True),
    (r"^Select-(Object|String|Xml)\b", True),
    (r"^Measure-(Object|Command)\b", True),
    (r"^Compare-Object\b", True),
    (r"^Format-(Table|List|Wide|Custom|String)\b", True),
    (r"^Sort-Object\b", True),
    (r"^npm\s+(ls|list|outdated|view|info|show|explain|why|root|prefix|bin|search|doctor|fund|repo|bugs|docs|home|help(-search)?)\b", True),
    (r"^npm\s+config\s+(list|get)\b", True),
    (r"^npm\s+pkg\s+get\b", True),
    (r"^npm\s+audit$", True),
    (r"^npm\s+cache\s+verify\b", True),
    (r"^yarn\s+(list|outdated|info|why|bin|help|versions)\b", True),
    (r"^yarn\s+licenses\b", True),
    (r"^yarn\s+audit\b(?!.*\bfix\b)", True),
    (r"^yarn\s+config\s+(list|get)\b", True),
    (r"^yarn\s+cache\s+dir\b", True),
    (r"^pnpm\s+(ls|list|outdated|why|root|bin|doctor)\b", True),
    (r"^pnpm\s+licenses\b", True),
    (r"^pnpm\s+audit\b(?!.*\bfix\b)", True),
    (r"^pnpm\s+config\s+(list|get)\b", True),
    (r"^npm\s+ci\b", True),
    (r"^yarn\s+install\s+--frozen-lockfile\b", True),
    (r"^pnpm\s+install\s+--frozen-lockfile\b", True),
    (r"^python(\.exe)?\s+(--version|-V)\b", True),
    (r"^py\s+(--version|-V)\b", True),
    (r"^python(\.exe)?\s+-m\s+pip\s+(list|check)\b", True),
    (r"^py\s+-m\s+pip\s+(list|check)\b", True),
    (r"^python(\.exe)?\s+[A-Za-z0-9_\-\.\/\\\\]+\.py(\s+.*)?$", True),
    (r"^py\s+[A-Za-z0-9_\-\.\/\\\\]+\.py(\s+.*)?$", True),
    (r"^python(\.exe)?\s+-m\s+[A-Za-z0-9_\-\.]+(\s+.*)?$", True),
    (r"^py\s+-m\s+[A-Za-z0-9_\-\.]+(\s+.*)?$", True),
    (r"^pytest\b", True)
]

def split_command_statements(command_line: str) -> List[str]:
    try:
        pattern = r'(".*?"|\'.*?\'|&&|\|\||;|\|)'
        parts = re.split(pattern, command_line)
        statements = []
        current = []
        for part in parts:
            if part in ["&&", "||", ";", "|"]:
                stmt = "".join(current).strip()
                if stmt:
                    statements.append(stmt)
                current = []
            else:
                current.append(part)
        stmt = "".join(current).strip()
        if stmt:
            statements.append(stmt)
        return statements
    except Exception:
        return [command_line.strip()]

def is_command_allowed(command_line: str) -> bool:
    statements = split_command_statements(command_line)
    if not statements:
        return False
    for stmt in statements:
        stmt = stmt.strip()
        if not stmt:
            continue
        for pattern, allowed in COMMAND_RULES:
            if not allowed:
                if re.search(pattern, stmt, re.I):
                    log_message(f"[Command Filter] Blocked command statement '{stmt}' by blacklist pattern '{pattern}'")
                    return False
        matched_whitelist = False
        for pattern, allowed in COMMAND_RULES:
            if allowed:
                if re.search(pattern, stmt, re.I):
                    matched_whitelist = True
                    break
        if not matched_whitelist:
            log_message(f"[Command Filter] Blocked command statement '{stmt}' (no matching whitelist pattern)")
            return False
    return True


file_edit_backups = state.file_edit_backups

def create_edit_backup(file_path: str) -> tuple:
    old_content = ""
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                old_content = f.read()
        except Exception:
            pass
    backup_id = f"bak_{uuid.uuid4().hex[:8]}"
    file_edit_backups[backup_id] = {
        "file_path": os.path.abspath(file_path),
        "content": old_content,
        "timestamp": time.time()
    }
    return backup_id, old_content

def calculate_diff_counts(old_content: str, new_content: str) -> tuple:
    old_lines = old_content.splitlines()
    new_lines = new_content.splitlines()
    diff = list(difflib.unified_diff(old_lines, new_lines, lineterm=""))
    dels = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
    adds = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
    return dels, adds
