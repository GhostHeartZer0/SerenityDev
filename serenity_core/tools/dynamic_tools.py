"""Dynamic Tooling Framework for SerenityDev.
Provides an AST-inspected registry and isolated subprocess sandbox for user-proposed workspace-local tools.
"""

import ast
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from serenity_core.security import pqc_crypto
from serenity_core.security.vault import load_or_create_server_identity
from serenity_core.tools.executor import get_primary_workspace_dir
from serenity_core.tools.approval import global_approval_broker

_MAX_INSIGHT_OUTPUT_CHARS = 1000
_SAFE_ENV_KEYS = frozenset({
    "PATH", "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP",
    "HOME", "LANG", "LC_ALL",
})
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_RESULT_MARKER = "__SERENITY_RESULT__:"

# Maps absolute tool file path -> last user-approved SHA-256 hex digest
_approved_tool_hashes: Dict[str, str] = {}

_SUBPROCESS_RUNNER = """
import asyncio, importlib.util, json, sys, time
repo_root, file_path, tool_name, ws_dir, args_json = sys.argv[1:6]
sys.path.insert(0, repo_root)
args = json.loads(args_json)
spec = importlib.util.spec_from_file_location("serenity_dynamic_tool", file_path)
if not spec or not spec.loader:
    raise RuntimeError(f"Cannot load tool module: {file_path}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
cls = getattr(mod, tool_name, None)
if cls is None:
    raise LookupError(f"Tool class '{tool_name}' not found in {file_path}")
inst = cls({"workspace_dir": ws_dir, "args": args, "timestamp": time.time()})
res = asyncio.run(inst.run(**args))
print("__SERENITY_RESULT__:" + json.dumps(res, default=str))
""".strip()


def _compute_file_hash(file_path: str) -> str:
    """Return SHA-256 hex digest of a dynamic tool file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest_path(tools_dir: str) -> str:
    return os.path.join(tools_dir, "manifest.pqc.json")


def _load_verified_manifest(tools_dir: str) -> Tuple[Dict[str, str], bool, str]:
    """Loads and verifies .serenity/tools/manifest.pqc.json (CTX_MANIFEST)."""
    mpath = _manifest_path(tools_dir)
    if not os.path.isfile(mpath):
        return {}, True, "no_manifest"
    try:
        with open(mpath, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        if not isinstance(data, dict):
            return {}, False, "manifest_invalid_format"
        if data.get("v") != 2 or data.get("alg") != "Ed25519-MLDSA65" or data.get("ctx") != pqc_crypto.CTX_MANIFEST:
            return {}, False, "manifest_unsupported_header"
        sig_b64 = data.get("sig", "")
        if not sig_b64:
            return {}, False, "manifest_unsigned"
        server_pub = load_or_create_server_identity().public_identity()
        if data.get("kid") != server_pub.fingerprint():
            return {}, False, "manifest_kid_mismatch"
        body = {k: v for k, v in data.items() if k != "sig"}
        if not pqc_crypto.hybrid_verify(
            server_pub,
            pqc_crypto.CTX_MANIFEST,
            pqc_crypto.canonical_json(body),
            pqc_crypto.b64u_decode(sig_b64),
        ):
            return {}, False, "manifest_signature_invalid"
        hashes = data.get("hashes")
        if not isinstance(hashes, dict):
            return {}, False, "manifest_missing_hashes"
        return {str(k): str(v) for k, v in hashes.items()}, True, "ok"
    except Exception as e:
        return {}, False, f"manifest_error: {e}"


def _save_signed_manifest(tools_dir: str, hashes: Dict[str, str]) -> None:
    """Signs and atomically writes .serenity/tools/manifest.pqc.json with CTX_MANIFEST."""
    server_priv = load_or_create_server_identity()
    body = {
        "v": 2,
        "alg": "Ed25519-MLDSA65",
        "kid": server_priv.public_identity().fingerprint(),
        "ctx": pqc_crypto.CTX_MANIFEST,
        "hashes": {str(k): str(v) for k, v in sorted(hashes.items())},
    }
    sig_v2 = pqc_crypto.hybrid_sign(
        server_priv,
        pqc_crypto.CTX_MANIFEST,
        pqc_crypto.canonical_json(body),
    )
    body["sig"] = pqc_crypto.b64u_encode(sig_v2)
    pqc_crypto._atomic_write_bytes(_manifest_path(tools_dir), json.dumps(body, indent=2).encode("utf-8"))


def _sanitized_env() -> Dict[str, str]:
    """Return a minimal environment stripped of API keys and IDE secrets."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _cap_text(text: Any, limit: int = _MAX_INSIGHT_OUTPUT_CHARS) -> str:
    s = str(text or "")
    return s if len(s) <= limit else s[:limit] + "... [truncated]"


@dataclass
class DynamicToolExecutionResult:
    """The result of a dynamic tool execution."""
    stdout: str = ""
    stderr: str = ""
    return_value: Any = None
    error: Optional[str] = None
    success: bool = True


class DynamicToolBase:
    """Base class for all dynamic tools proposed by the agent.

    All user-proposed tools must inherit from this class and implement `run()`.
    """
    def __init__(self, context: Dict[str, Any]):
        self.context = context

    async def run(self, **kwargs) -> Any:
        raise NotImplementedError("Dynamic tools must implement async run()")


class DynamicToolRegistry:
    """AST-based registry for workspace-local dynamic tools (never imports untrusted code in-process)."""

    def __init__(self, tools_dir: str = ".serenity/tools", workspace_dir: Optional[str] = None):
        base_ws = workspace_dir or get_primary_workspace_dir("")
        self.tools_dir = os.path.abspath(os.path.join(base_ws, tools_dir))
        self._tool_files: Dict[str, str] = {}  # tool_name -> abs file_path

    def _discover_tools(self) -> None:
        """Discovers DynamicToolBase subclasses via AST without executing module code."""
        self._tool_files.clear()
        if not os.path.isdir(self.tools_dir):
            return
        for filename in sorted(os.listdir(self.tools_dir)):
            if not filename.endswith(".py") or filename == "__init__.py":
                continue
            file_path = os.path.abspath(os.path.join(self.tools_dir, filename))
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    tree = ast.parse(f.read(), filename=file_path)
                for node in tree.body:
                    if isinstance(node, ast.ClassDef):
                        base_names = {
                            b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "")
                            for b in node.bases
                        }
                        if "DynamicToolBase" in base_names:
                            self._tool_files[node.name] = file_path
            except Exception as e:
                print(f"Error inspecting dynamic tool {filename}: {e}")

    def get_tool_path(self, name: str) -> Optional[str]:
        self._discover_tools()
        return self._tool_files.get(name)

    def list_tools(self) -> List[str]:
        self._discover_tools()
        return list(self._tool_files.keys())

    def verify_manifest(self) -> Tuple[bool, str]:
        _, ok, reason = _load_verified_manifest(self.tools_dir)
        return ok, reason

    def is_file_approved(self, file_path: str) -> bool:
        abs_path = os.path.abspath(file_path)
        if not os.path.isfile(abs_path):
            return False
        hashes, ok, _ = _load_verified_manifest(self.tools_dir)
        if not ok:
            return False
        fname = os.path.basename(abs_path)
        expected = hashes.get(fname)
        if not expected:
            return False
        actual = _compute_file_hash(abs_path)
        if actual != expected:
            return False
        _approved_tool_hashes[abs_path] = expected
        return True

    async def register_tool_file(
        self,
        file_path: str,
        workspace_dir: str,
        previous_content: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Gate registration/diff-review of a .serenity/tools/*.py file via global_approval_broker."""
        abs_path = os.path.abspath(file_path)
        if not os.path.isfile(abs_path):
            return False, f"Tool file not found: {abs_path}"

        current_hash = _compute_file_hash(abs_path)
        fname = os.path.basename(abs_path)
        hashes, manifest_ok, manifest_reason = _load_verified_manifest(self.tools_dir)
        if manifest_ok and hashes.get(fname) == current_hash:
            _approved_tool_hashes[abs_path] = current_hash
            return True, "already_approved"

        if not global_approval_broker.is_ide_connected():
            return False, f"IDE is not connected; cannot request registration approval ({manifest_reason})."

        had_prior = (fname in hashes) or (abs_path in _approved_tool_hashes) or (not manifest_ok)
        action_label = "Re-review modified/unverified" if had_prior else "Register new"
        desc = f"{action_label} dynamic tool '{fname}' [sha256:{current_hash[:12]}]"
        meta = {
            "file_path": abs_path,
            "tool_name": os.path.splitext(fname)[0],
            "sha256": current_hash,
            "manifest_status": manifest_reason,
            "previous_content": previous_content or "",
        }
        approval = global_approval_broker.create_pending(
            desc,
            workspace_dir,
            workspace_dir=workspace_dir,
            kind="dynamic_tool",
            metadata=meta,
        )
        ok, msg = await global_approval_broker.wait_for_decision(approval, timeout=60.0)
        if not ok:
            return False, msg

        if _compute_file_hash(abs_path) != current_hash:
            _approved_tool_hashes.pop(abs_path, None)
            return False, "file_hash_changed_during_review"

        # If manifest was tampered/corrupted, start a fresh manifest containing only this newly approved tool
        new_hashes = dict(hashes) if manifest_ok else {}
        new_hashes[fname] = current_hash
        _save_signed_manifest(self.tools_dir, new_hashes)
        _approved_tool_hashes[abs_path] = current_hash
        return True, msg


async def propose_dynamic_tool(
    name: str,
    code: str,
    workspace_dir: Optional[str] = None,
) -> Tuple[bool, str, str]:
    """Validate, stage, and request mandatory HITL diff approval for a new dynamic tool."""
    clean_name = (name or "").strip()
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", clean_name):
        return False, f"Invalid tool name '{name}'. Must be a valid Python identifier.", ""

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return False, f"SyntaxError in proposed dynamic tool: {e}", ""

    has_subclass = any(
        isinstance(node, ast.ClassDef)
        and any(
            (b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "")) == "DynamicToolBase"
            for b in node.bases
        )
        for node in tree.body
    )
    if not has_subclass:
        return False, "Proposed tool must define a class inheriting from DynamicToolBase.", ""

    ws_abs = os.path.abspath(workspace_dir or get_primary_workspace_dir(""))
    registry = DynamicToolRegistry(workspace_dir=ws_abs)
    os.makedirs(registry.tools_dir, exist_ok=True)
    target_path = os.path.join(registry.tools_dir, f"{clean_name}.py")

    had_existing = os.path.isfile(target_path)
    previous_content = ""
    if had_existing:
        with open(target_path, "r", encoding="utf-8", errors="replace") as f:
            previous_content = f.read()

    with open(target_path, "w", encoding="utf-8") as f:
        f.write(code)

    ok, msg = await registry.register_tool_file(target_path, ws_abs, previous_content=previous_content)
    if not ok:
        if had_existing:
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(previous_content)
        elif os.path.isfile(target_path):
            os.remove(target_path)
        return False, msg, target_path

    return True, msg, target_path


async def execute_dynamic_tool(
    tool_name: str,
    args: Dict[str, Any],
    workspace_dir: Optional[str] = None,
    timeout: float = 30.0,
) -> DynamicToolExecutionResult:
    """Executes a dynamic tool in an isolated subprocess with HITL registration & execution approval."""
    workspace_dir = os.path.abspath(workspace_dir or get_primary_workspace_dir())
    registry = DynamicToolRegistry(workspace_dir=workspace_dir)
    file_path = registry.get_tool_path(tool_name)
    if not file_path:
        return DynamicToolExecutionResult(error=f"Tool '{tool_name}' not found in .serenity/tools/", success=False)

    # 1. HITL Registration / Diff-Hash Gate
    if not global_approval_broker.is_ide_connected():
        return DynamicToolExecutionResult(error="IDE is not connected; cannot request approval for dynamic tool.", success=False)

    reg_ok, reg_msg = await registry.register_tool_file(file_path, workspace_dir)
    if not reg_ok:
        return DynamicToolExecutionResult(error=f"Tool registration denied or invalid: {reg_msg}", success=False)

    # 2. HITL Execution Gate
    approved_hash = _compute_file_hash(file_path)
    command_desc = f"Execute dynamic tool '{tool_name}' [sha256:{approved_hash[:12]}] with args: {args}"
    approval = global_approval_broker.create_pending(command_desc, workspace_dir, workspace_dir=workspace_dir)
    exec_ok, decision_msg = await global_approval_broker.wait_for_decision(approval, timeout=60.0)
    if not exec_ok:
        return DynamicToolExecutionResult(error=f"Tool execution denied or timed out: {decision_msg}", success=False)

    # TOCTOU check: ensure file hash and signed manifest did not change after approval
    if _compute_file_hash(file_path) != approved_hash or not registry.is_file_approved(file_path):
        _approved_tool_hashes.pop(os.path.abspath(file_path), None)
        return DynamicToolExecutionResult(
            error="Dynamic tool file hash or signed manifest changed after approval; fresh diff review required.",
            success=False,
        )

    # 3. Isolated Subprocess Sandbox (pinned cwd, hard timeout, sanitized env)
    result: DynamicToolExecutionResult
    proc: Optional[asyncio.subprocess.Process] = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _SUBPROCESS_RUNNER,
            _REPO_ROOT,
            file_path,
            tool_name,
            workspace_dir,
            json.dumps(args, default=str),
            cwd=workspace_dir,
            env=_sanitized_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        stdout_s = stdout_b.decode("utf-8", errors="replace")
        stderr_s = stderr_b.decode("utf-8", errors="replace")

        return_val: Any = None
        clean_stdout_lines: List[str] = []
        for line in stdout_s.splitlines():
            if line.startswith(_RESULT_MARKER):
                payload = line[len(_RESULT_MARKER):]
                try:
                    return_val = json.loads(payload)
                except Exception:
                    return_val = payload
            else:
                clean_stdout_lines.append(line)
        clean_stdout = "\n".join(clean_stdout_lines)

        if proc.returncode == 0:
            result = DynamicToolExecutionResult(
                stdout=clean_stdout,
                stderr=stderr_s,
                return_value=return_val,
                success=True,
            )
        else:
            result = DynamicToolExecutionResult(
                stdout=clean_stdout,
                stderr=stderr_s,
                error=stderr_s or f"Subprocess exited with code {proc.returncode}",
                success=False,
            )
    except asyncio.TimeoutError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        result = DynamicToolExecutionResult(error=f"Execution timed out after {timeout}s", success=False)
    except Exception as e:
        result = DynamicToolExecutionResult(error=str(e), success=False)

    # 4. Record capped outcome to SemanticVault
    from serenity_core.tools.semantic_vault import SemanticVault
    vault = SemanticVault()
    summary_val = _cap_text(result.return_value if result.success else (result.error or result.stderr))
    capped_stdout = _cap_text(result.stdout, 500)
    capped_stderr = _cap_text(result.stderr, 500)
    insight_text = (
        f"Dynamic tool '{tool_name}' execution: {'Success' if result.success else 'Failed'}. "
        f"Result: {summary_val}"
    )
    if capped_stdout:
        insight_text += f" | stdout: {capped_stdout}"
    if capped_stderr:
        insight_text += f" | stderr: {capped_stderr}"
    vault.store_insight(
        insight=_cap_text(insight_text, _MAX_INSIGHT_OUTPUT_CHARS),
        world_delta={"tool": tool_name, "args": args, "success": result.success},
        importance_weight=2.0 if result.success else 4.0,
    )

    return result
