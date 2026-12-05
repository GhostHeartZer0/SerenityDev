"""Git AI Workflows for SerenityIDE.
Provides hunk-scoped git operations, staged diff AI actions, and conflict resolution helpers.
"""

import os
import re
import subprocess
from typing import Any, Dict, List, Optional

import httpx

from serenity_core.inference.formatting import strip_thought_blocks
from serenity_core.orchestrator.miniboss import MiniBoss


def _run_git(args: List[str], cwd: Optional[str] = None) -> str:
    """Helper to run git commands."""
    result = subprocess.run(
        ["git"] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Git command failed: {' '.join(args)}\nError: {result.stderr}")
    return result.stdout


async def _call_local_llm(prompt: str, max_tokens: int = 512) -> Optional[str]:
    """Query warm :8081 or active :8080 llama-server if running; return None when offline."""
    routing = MiniBoss.select_slot_and_model(prompt)
    port = int(routing.get("port", 8080))
    url = f"http://127.0.0.1:{port}/v1/chat/completions"
    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code != 200:
                return None
            data = resp.json()
            text = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            cleaned = strip_thought_blocks(text).strip()
            return cleaned or None
    except Exception:
        return None


def get_staged_diff(workspace_dir: str) -> str:
    """Returns the current staged diff."""
    return _run_git(["diff", "--cached"], cwd=workspace_dir)


def generate_commit_message(workspace_dir: str) -> str:
    """Synchronous fallback commit message generator from staged diffs."""
    diff = get_staged_diff(workspace_dir)
    if not diff:
        return "No staged changes to generate commit message for."
    return f"AUTO-GENERATED COMMIT MESSAGE BASED ON:\n{diff[:500]}..."


async def generate_commit_message_ai(workspace_dir: str) -> str:
    """Generates a conventional commit message from staged diffs using local LLM with deterministic fallback."""
    diff = get_staged_diff(workspace_dir)
    if not diff.strip():
        return "No staged changes to generate commit message for."
    prompt = (
        "Write a concise Conventional Commit message (type(scope): subject, plus optional brief bullet body) "
        "for the following staged git diff. Output ONLY the commit message, no markdown fences.\n\n"
        f"{diff[:6000]}"
    )
    ai_msg = await _call_local_llm(prompt, max_tokens=200)
    if ai_msg:
        return ai_msg
    files = get_staged_files(workspace_dir)
    summary = ", ".join(files[:5]) + ("..." if len(files) > 5 else "")
    return f"chore: update {summary or 'staged files'}\n\nAUTO-GENERATED COMMIT MESSAGE BASED ON:\n{diff[:500]}..."


def review_staged_diff(workspace_dir: str) -> str:
    """Synchronous fallback staged diff review summary."""
    diff = get_staged_diff(workspace_dir)
    if not diff:
        return "No staged changes to review."
    return f"STAGED DIFF REVIEW SUMMARY:\n{diff[:500]}..."


async def review_staged_diff_ai(workspace_dir: str) -> str:
    """Reviews staged diffs for logic bugs, security issues, and unintended edits."""
    diff = get_staged_diff(workspace_dir)
    if not diff.strip():
        return "No staged changes to review."
    prompt = (
        "Review this staged git diff for bugs, edge cases, security risks, or unintended edits. "
        "Be concise and cite file/line context.\n\n"
        f"{diff[:8000]}"
    )
    ai_review = await _call_local_llm(prompt, max_tokens=600)
    return ai_review or review_staged_diff(workspace_dir)


def get_hunk_context(file_path: str, line_range: List[int], workspace_dir: str) -> str:
    """Extracts a hunk of context around a given line range from a staged file."""
    start = line_range[0]
    end = line_range[-1]
    full_content = _run_git(["show", f":{file_path}"], cwd=workspace_dir)
    lines = full_content.splitlines()
    context_start = max(0, start - 5)
    context_end = min(len(lines), end + 5)
    return "\n".join(lines[context_start:context_end])


def get_staged_files(workspace_dir: str) -> List[str]:
    """Returns a list of staged files."""
    output = _run_git(["diff", "--cached", "--name-only"], cwd=workspace_dir)
    return output.splitlines()


def get_merge_conflicts(workspace_dir: str) -> List[Dict[str, Any]]:
    """Return unmerged files and their conflict hunk ranges."""
    raw = _run_git(["diff", "--name-only", "--diff-filter=U"], cwd=workspace_dir)
    conflicts: List[Dict[str, Any]] = []
    ws_abs = os.path.abspath(workspace_dir)
    for rel in [line.strip() for line in raw.splitlines() if line.strip()]:
        full = os.path.abspath(os.path.join(ws_abs, rel))
        if not full.startswith(ws_abs) or not os.path.isfile(full):
            continue
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        hunks = re.findall(r"<<<<<<<[^\n]*\n(.*?)=======\n(.*?)>>>>>>>[^\n]*", text, flags=re.S)
        conflicts.append({"file": rel, "hunk_count": len(hunks)})
    return conflicts


async def resolve_merge_conflict_ai(file_path: str, workspace_dir: str) -> Dict[str, Any]:
    """Propose a merge-conflict resolution for DiffEditor review without mutating disk."""
    ws_abs = os.path.abspath(workspace_dir)
    target = os.path.abspath(os.path.join(ws_abs, file_path))
    if not target.startswith(ws_abs + os.sep) and target != ws_abs:
        raise ValueError("Path escapes workspace root.")
    if not os.path.isfile(target):
        raise FileNotFoundError(f"File not found: {file_path}")

    with open(target, "r", encoding="utf-8", errors="replace") as f:
        original = f.read()

    if "<<<<<<<" not in original:
        return {"file_path": file_path, "original": original, "resolved": original, "used_llm": False, "has_conflicts": False}

    prompt = (
        f"Resolve all git merge conflicts in `{file_path}`. Preserve valid logic from both sides where appropriate "
        "and remove all <<<<<<<, =======, >>>>>>> markers. Return ONLY the complete resolved file content.\n\n"
        f"{original[:10000]}"
    )
    ai_resolved = await _call_local_llm(prompt, max_tokens=2048)
    if ai_resolved and "<<<<<<<" not in ai_resolved:
        return {"file_path": file_path, "original": original, "resolved": ai_resolved, "used_llm": True, "has_conflicts": True}

    # Deterministic fallback: keep incoming/head-stripped preview only if LLM unavailable
    return {"file_path": file_path, "original": original, "resolved": original, "used_llm": False, "has_conflicts": True}


