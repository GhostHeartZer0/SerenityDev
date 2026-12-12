"""Out-of-process llama-server lifecycle, fault watchdog, VRAM guard, and model registry."""

import asyncio
from collections import deque
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from serenity_core import state
from serenity_core.hardware import HardwareProfile, patch_gguf_architecture
from serenity_core.inference.formatting import get_stop_tokens

log_message = state.log_message

last_llama_stderr: deque[str] = deque(maxlen=200)
last_fim_stderr: deque[str] = deque(maxlen=200)
_COMPAT_CACHE_PATH = os.path.join(state.cache_dir, "model_compat.json")
_GGUF_INSPECT_CACHE: Dict[Tuple[str, float], Dict[str, Any]] = {}

_GGML_SPLIT_SIGNATURES = (
    "GGML_ASSERT",
    "GGML_SCHED_MAX_SPLIT_INPUTS",
    "CUDA error",
    "out of memory",
    "cudaMalloc",
    "failed to allocate",
)


def _compat_key(model_name: str, gguf_path: str) -> str:
    try:
        mtime = int(os.path.getmtime(gguf_path))
    except Exception:
        mtime = 0
    return f"{model_name}::{mtime}"


def _load_compat_profile(model_name: str, gguf_path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(_COMPAT_CACHE_PATH):
        return None
    try:
        with open(_COMPAT_CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data.get(_compat_key(model_name, gguf_path))
    except Exception:
        pass
    return None


def _save_compat_profile(model_name: str, gguf_path: str, gpu_layers: int, offload_kqv: bool, n_ctx: int) -> None:
    try:
        data: Dict[str, Any] = {}
        if os.path.exists(_COMPAT_CACHE_PATH):
            with open(_COMPAT_CACHE_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
        data[_compat_key(model_name, gguf_path)] = {
            "gpu_layers": gpu_layers,
            "offload_kqv": offload_kqv,
            "n_ctx": n_ctx,
            "updated_at": time.time(),
        }
        os.makedirs(os.path.dirname(_COMPAT_CACHE_PATH), exist_ok=True)
        with open(_COMPAT_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def clear_compat_profiles() -> bool:
    """Clears cached llama-server fallback compatibility overrides."""
    try:
        if os.path.exists(_COMPAT_CACHE_PATH):
            os.remove(_COMPAT_CACHE_PATH)
        return True
    except Exception:
        return False


def _classify_llama_failure(err_text: str) -> str:
    lower = (err_text or "").lower()
    if any(k in lower for k in ("out of memory", "cudamalloc", "failed to allocate", "vram")):
        return "oom"
    if any(k.lower() in lower for k in ("ggml_assert", "ggml_sched_max_split_inputs", "cuda error")):
        return "ggml_assert"
    return "unknown"


def kill_llama_server_processes(port: int = 8080) -> None:
    """Terminates any llama-server process listening on the given port."""
    try:
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                f"netstat -ano | findstr LISTENING | findstr :{int(port)}",
                shell=True,
                capture_output=True,
                text=True,
                creationflags=flags,
            )
            if res.returncode == 0 and res.stdout:
                for line in res.stdout.strip().splitlines():
                    parts = line.split()
                    if len(parts) >= 5 and "LISTENING" in parts:
                        pid = parts[-1]
                        if pid.isdigit() and pid != "0" and int(pid) != os.getpid():
                            subprocess.run(
                                f"taskkill /F /PID {pid}",
                                shell=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=flags,
                            )
    except Exception:
        pass


def get_candidate_model_dirs() -> List[str]:
    """Returns candidate directories to search for GGUF model files."""
    base_dir = state.workspace_dir
    dirs = [os.path.join(base_dir, "models")]
    env_paths = os.environ.get("SERENITY_MODELS_PATH") or os.environ.get("MODELS_DIR")
    if env_paths:
        for p in env_paths.replace(";", os.pathsep).split(os.pathsep):
            p = p.strip()
            if p and os.path.exists(p) and p not in dirs:
                dirs.append(p)
    for p in state.custom_models_dirs:
        if p and os.path.exists(p) and p not in dirs:
            dirs.append(p)

    dirs_file = os.path.join(base_dir, "models_dirs.json")
    if os.path.exists(dirs_file):
        try:
            with open(dirs_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
                if isinstance(saved, list):
                    for p in saved:
                        p = str(p).strip()
                        if p and os.path.exists(p) and p not in dirs:
                            dirs.append(p)
        except Exception:
            pass

    return [os.path.abspath(p) for p in dirs if os.path.isdir(p)]


def add_custom_model_dir(dir_path: str) -> bool:
    """Adds a custom folder path to search for GGUF models and updates models_dirs.json."""
    if not dir_path or not os.path.exists(dir_path):
        return False
    norm_path = os.path.abspath(dir_path)
    if norm_path not in state.custom_models_dirs:
        state.custom_models_dirs.append(norm_path)
    dirs_file = os.path.join(state.workspace_dir, "models_dirs.json")
    try:
        with open(dirs_file, "w", encoding="utf-8") as f:
            json.dump(state.custom_models_dirs, f, indent=4)
    except Exception as e:
        log_message(f"[Models] Error saving models_dirs.json: {e}")
    get_installed_models()
    return True


def sync_serenitypc_registry(serenitypc_dir: Optional[str] = None) -> Dict[str, Any]:
    """Sync model directories and offloading/KV defaults from SerenityPC / Environment M."""
    base_dir = state.workspace_dir
    dirs_file = os.path.join(base_dir, "models_dirs.json")
    existing_dirs: List[str] = []
    if os.path.exists(dirs_file):
        try:
            with open(dirs_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    existing_dirs = [os.path.normpath(str(x).strip()) for x in loaded if str(x).strip()]
        except Exception:
            pass

    target_dir = serenitypc_dir or os.environ.get("SERENITYPC_DIR")
    if not target_dir:
        sibling = os.path.join(os.path.dirname(base_dir), "SerenityPC v1.9.0")
        if os.path.isdir(sibling):
            target_dir = sibling

    added_dirs: List[str] = []
    merged_keys: List[str] = []

    if target_dir and os.path.isdir(target_dir):
        sys_cfg_path = os.path.join(target_dir, "System", "config.json")
        if os.path.isfile(sys_cfg_path):
            try:
                with open(sys_cfg_path, "r", encoding="utf-8") as f:
                    spc_cfg = json.load(f)
                model_paths = spc_cfg.get("model_paths", {})
                if isinstance(model_paths, dict):
                    for raw_p in model_paths.values():
                        if not isinstance(raw_p, str) or not raw_p.strip():
                            continue
                        parent = os.path.normpath(os.path.dirname(raw_p.strip()))
                        if os.path.isdir(parent) and parent not in existing_dirs:
                            existing_dirs.append(parent)
                            added_dirs.append(parent)
                            if parent not in state.custom_models_dirs:
                                state.custom_models_dirs.append(parent)
            except Exception as e:
                log_message(f"[Ecosystem Sync] Error reading SerenityPC config.json: {e}")

        spc_engine_path = os.path.join(target_dir, "System", "serenity_config.json")
        if os.path.isfile(spc_engine_path):
            try:
                with open(spc_engine_path, "r", encoding="utf-8") as f:
                    eng_cfg = json.load(f)
                offloading = eng_cfg.get("offloading", {})
                if isinstance(offloading, dict):
                    ot = offloading.get("override_tensors")
                    if isinstance(ot, list) and ot:
                        state.set_attr("override_tensors", [str(x).strip() for x in ot if str(x).strip()])
                        merged_keys.append("override_tensors")
                mem_cfg = eng_cfg.get("memory", {})
                if isinstance(mem_cfg, dict):
                    for k_src, k_dst in (("cache_type_k", "cache_type_k"), ("cache_type_v", "cache_type_v")):
                        val = mem_cfg.get(k_src)
                        if isinstance(val, str) and val.strip():
                            state.set_attr(k_dst, val.strip())
                            merged_keys.append(k_dst)
            except Exception as e:
                log_message(f"[Ecosystem Sync] Error reading SerenityPC serenity_config.json: {e}")

    if added_dirs:
        try:
            with open(dirs_file, "w", encoding="utf-8") as f:
                json.dump(existing_dirs, f, indent=4)
        except Exception as e:
            log_message(f"[Ecosystem Sync] Error saving models_dirs.json: {e}")

    if merged_keys:
        state.save_server_config()

    return {
        "synced": bool(target_dir and os.path.isdir(target_dir)),
        "serenitypc_dir": target_dir,
        "added_model_dirs": added_dirs,
        "models_dirs": existing_dirs,
        "merged_keys": merged_keys,
        "override_tensors": state.get_attr("override_tensors", state.override_tensors),
    }


def resolve_gguf_path(model_name: str) -> Optional[str]:
    if not model_name:
        return None

    base_dir = state.workspace_dir
    json_path = os.path.join(base_dir, "models.json")
    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                model_map = json.load(f)
                if model_name in model_map:
                    mapped_path = model_map[model_name]
                    if os.path.exists(mapped_path):
                        return mapped_path
        except Exception as e:
            log_message(f"[Models] Error loading models.json: {e}")

    if os.path.exists(model_name):
        return model_name

    target_file = f"{model_name}.gguf" if not model_name.endswith(".gguf") else model_name
    for models_dir in get_candidate_model_dirs():
        if not os.path.exists(models_dir):
            continue
        direct_match = os.path.join(models_dir, target_file)
        if os.path.exists(direct_match):
            return direct_match

        for root, _, files in os.walk(models_dir):
            if target_file in files:
                return os.path.join(root, target_file)

    return None


def unload_llama_server() -> None:
    """Stops the llama-server process to free VRAM cleanly without hanging."""
    proc = state.get_attr("llama_server_process", state.llama_server_process)
    try:
        if proc is not None:
            log_message("[Llama-Server] Stopping active llama-server process to free VRAM...")
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            log_message("[Llama-Server] Successfully terminated.")
    except Exception as e:
        log_message(f"[Llama-Server] Warning killing llama-server: {e}")
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
    finally:
        state.set_attr("llama_server_process", None)
        state.set_attr("active_llama_server_model_name", None)
        kill_llama_server_processes()


def unload_llama_model() -> None:
    model = state.get_attr("active_llama_model", state.active_llama_model)
    try:
        if model is not None:
            if hasattr(model, "close"):
                model.close()
            del model
            import gc

            gc.collect()
            log_message("[Llama-CPP] Direct model offloaded successfully.")
    except Exception as e:
        log_message(f"[Llama-CPP] Warning unloading direct model: {e}")
    finally:
        state.set_attr("active_llama_model", None)
        state.set_attr("active_llama_model_name", None)


unload_direct_llama_model = unload_llama_model


def unload_fim_server() -> None:
    """Stops the secondary FIM/Embedding llama-server process (:8081) cleanly."""
    proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
    fim_port = int(state.get_attr("LLAMA_FIM_PORT", state.LLAMA_FIM_PORT))
    try:
        if proc is not None:
            log_message("[FIM-Server] Stopping secondary llama-server process...")
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    except Exception as e:
        log_message(f"[FIM-Server] Warning killing FIM server: {e}")
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
    finally:
        state.set_attr("fim_llama_server_process", None)
        state.set_attr("active_fim_model_name", None)
        state.set_attr("fim_slot_status", "idle")
        kill_llama_server_processes(fim_port)


def unload_all_models() -> None:
    """Release model backends so a replacement cannot overlap in memory."""
    unload_llama_server()
    unload_fim_server()
    with state.direct_llama_lock:
        unload_llama_model()


def resolve_llama_server_bin() -> Optional[str]:
    """Resolves llama-server binary from config, env, PATH, or standard local install paths."""
    cfg_bin = state.get_attr("llama_server_bin", state.llama_server_bin)
    candidates = [
        cfg_bin,
        os.environ.get("LLAMA_SERVER_BIN"),
        shutil.which("llama-server"),
        shutil.which("llama-server.exe"),
        os.path.join(state.workspace_dir, "bin", "llama-server.exe"),
        os.path.join(state.workspace_dir, "bin", "llama-server"),
        os.path.expanduser(r"~\.unsloth\llama.cpp\build\bin\Release\llama-server.exe"),
        os.path.expanduser("~/.local/bin/llama-server"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def _build_llama_server_cmd(
    llama_bin: Optional[str],
    model_name: str,
    gguf_path: str,
    n_ctx: int,
    gpu_layers: int,
    offload_kqv: bool,
    port: int = 8080,
) -> List[str]:
    if llama_bin:
        cmd = [
            llama_bin,
            "-m",
            gguf_path,
            "-c",
            str(n_ctx),
            "-ngl",
            str(gpu_layers),
            "-sm",
            "none",
            "--port",
            str(port),
            "--host",
            "127.0.0.1",
            "-t",
            str(HardwareProfile.get_optimal_threads(is_draft=(port != 8080))),
            "--cache-reuse",
            "256",
            "-fa",
            "on" if offload_kqv else "off",
        ]
        if "glimmer" in model_name.lower():
            base_model_dir = os.path.dirname(gguf_path)
            chat_template_path = os.path.join(base_model_dir, "chat template.txt")
            if not os.path.exists(chat_template_path):
                tpl_dir = state.get_attr("chat_template_dir", state.chat_template_dir) or os.environ.get(
                    "SERENITY_CHAT_TEMPLATES_DIR"
                )
                if tpl_dir:
                    candidate_tpl = os.path.join(tpl_dir, "chat template.txt")
                    if os.path.exists(candidate_tpl):
                        chat_template_path = candidate_tpl
            if os.path.exists(chat_template_path):
                cmd.extend(["--chat-template-file", chat_template_path])

        cache_k = state.get_attr("cache_type_k", state.cache_type_k)
        cache_v = state.get_attr("cache_type_v", state.cache_type_v)
        server_cache_k = "q4_0" if "turbo" in (cache_k or "").lower() else cache_k
        server_cache_v = "q4_0" if "turbo" in (cache_v or "").lower() else cache_v
        if offload_kqv:
            if server_cache_k and server_cache_k != "f16":
                cmd.extend(["--cache-type-k", server_cache_k])
            if server_cache_v and server_cache_v != "f16":
                cmd.extend(["--cache-type-v", server_cache_v])
        else:
            cmd.append("-nkvo")
        if port == 8080:
            ot_list = state.get_attr("override_tensors", state.override_tensors) or []
            for ot in ot_list:
                if ot:
                    cmd.extend(["-ot", str(ot)])
        return cmd

    # Out-of-process fallback via llama_cpp.server subprocess
    if importlib.util.find_spec("llama_cpp") is not None:
        return [
            sys.executable,
            "-m",
            "llama_cpp.server",
            "--model",
            gguf_path,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--n_ctx",
            str(n_ctx),
            "--n_gpu_layers",
            str(gpu_layers),
        ]

    raise FileNotFoundError(
        "llama-server executable not found in PATH or LLAMA_SERVER_BIN, and llama_cpp.server is unavailable."
    )


async def _spawn_and_wait_llama_server(
    cmd: List[str],
    base_url: Optional[str] = None,
    state_proc_attr: str = "llama_server_process",
    stderr_buf: Optional[deque] = None,
) -> Tuple[bool, str]:
    target_buf = stderr_buf if stderr_buf is not None else last_llama_stderr
    target_buf.clear()
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=flags,
    )
    state.set_attr(state_proc_attr, proc)

    def _drain_stream(stream: Any, record_stderr: bool = False) -> None:
        try:
            for line in iter(stream.readline, ""):
                if record_stderr and line:
                    target_buf.append(line)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    if proc.stdout is not None:
        threading.Thread(target=_drain_stream, args=(proc.stdout, False), daemon=True).start()
    if proc.stderr is not None:
        threading.Thread(target=_drain_stream, args=(proc.stderr, True), daemon=True).start()

    log_message(f"[Llama-Server] Server process spawned ({state_proc_attr}). Polling health check...")
    healthy = False
    err_msg = ""
    probe_url = base_url or state.get_attr("LLAMA_SERVER_BASE", state.LLAMA_SERVER_BASE)
    async with httpx.AsyncClient(timeout=1.0) as client:
        for _ in range(45):
            await asyncio.sleep(1.0)
            if proc.poll() is not None:
                err_msg = "".join(target_buf).strip() or f"Exited with code {proc.returncode}"
                log_message(f"[Llama-Server Error] Process exited prematurely: {err_msg}")
                break
            try:
                res = await client.get(f"{probe_url}/health")
                if res.status_code == 200:
                    healthy = True
                    break
            except Exception:
                try:
                    res = await client.get(f"{probe_url}/v1/models")
                    if res.status_code == 200:
                        healthy = True
                        break
                except Exception:
                    pass

    if not healthy and not err_msg:
        if proc.poll() is not None:
            err_msg = "".join(target_buf).strip() or f"Exited with code {proc.returncode}"
        else:
            err_msg = "Health check timed out after 45 seconds"
    return healthy, err_msg


async def start_llama_server(model_name: str, n_ctx: int, force_reload: bool = False) -> None:
    """Starts the out-of-process llama-server subprocess with fault-classifier fallback."""
    n_ctx = cap_n_ctx_for_model(model_name, n_ctx)

    with state.direct_llama_lock:
        unload_llama_model()

    proc = state.get_attr("llama_server_process", state.llama_server_process)
    active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)

    if not force_reload and proc is not None and proc.poll() is None and active_name == model_name:
        return
    if force_reload or proc is None or proc.poll() is not None or active_name != model_name:
        unload_llama_server()

    gguf_path = resolve_gguf_path(model_name)
    if not gguf_path:
        raise ValueError(f"Could not resolve GGUF path for model: {model_name}")

    # Arbitrate VRAM if secondary FIM slot (:8081) is occupying GPU memory needed by Primary (:8080)
    fim_proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
    if fim_proc is not None and fim_proc.poll() is None:
        vram_now = get_vram_info(ctx_size=n_ctx)
        _, model_bytes, _ = get_model_info(model_name)
        model_mb = model_bytes / (1024 * 1024)
        if vram_now.get("free", 0.0) < model_mb + 950.0:
            log_message("[VRAM Arbitration] Reclaiming :8081 FIM slot VRAM for Primary :8080 model...")
            unload_fim_server()
            state.set_attr("fim_slot_status", "paused_vram")

    try:
        patch_gguf_architecture(gguf_path)
    except Exception as patch_err:
        log_message(f"[Llama-Server] GGUF auto-heal check skipped: {patch_err}")

    cached_profile = _load_compat_profile(model_name, gguf_path)
    if cached_profile:
        gpu_layers = int(cached_profile.get("gpu_layers", 1))
        offload_kqv = bool(cached_profile.get("offload_kqv", False))
        n_ctx = min(n_ctx, int(cached_profile.get("n_ctx", n_ctx)))
        log_message(
            f"[Llama-Server] Using cached compatibility profile for {model_name}: "
            f"n_ctx={n_ctx}, gpu_layers={gpu_layers}, offload_kqv={offload_kqv}"
        )
    else:
        try:
            gpu_layers, offload_kqv = calculate_dynamic_gpu_layers(model_name, n_ctx)
            if gpu_layers <= 0 and state.get_attr("gpu_layers_override", state.gpu_layers_override) != 0:
                gpu_layers = 1
        except Exception as e:
            log_message(f"[Llama-Server] Error calculating GPU layers: {e}. Falling back to 4 layers.")
            gpu_layers = 4
            offload_kqv = True

    llama_bin = resolve_llama_server_bin()

    # 3-step Safe-Parameter Fallback Ladder
    attempts: List[Tuple[int, bool, int]] = [(gpu_layers, offload_kqv, n_ctx)]
    step2_layers = max(0, gpu_layers // 2)
    step2_ctx = max(4096, n_ctx // 2)
    attempts.append((step2_layers, False, n_ctx))
    if step2_layers > 0:
        attempts.append((0, False, min(n_ctx, 8192)))

    last_err = ""
    for idx, (att_layers, att_kqv, att_ctx) in enumerate(attempts):
        if idx == 1:
            fault_kind = _classify_llama_failure(last_err)
            if fault_kind == "oom":
                att_ctx = step2_ctx
            log_message(
                f"[Llama-Server Watchdog] Retrying safe fallback (attempt {idx + 1}/3, fault={fault_kind}): "
                f"n_ctx={att_ctx}, gpu_layers={att_layers}, offload_kqv={att_kqv}, -fa off"
            )
        elif idx == 2:
            log_message(
                f"[Llama-Server Watchdog] Retrying full CPU fallback (attempt 3/3): "
                f"n_ctx={att_ctx}, gpu_layers=0, offload_kqv=False, -fa off"
            )
        else:
            log_message(
                f"[Llama-Server] Starting server for {model_name} from {gguf_path} "
                f"(n_ctx={att_ctx}, gpu_layers={att_layers}, offload_kqv={att_kqv})..."
            )

        try:
            cmd = _build_llama_server_cmd(llama_bin, model_name, gguf_path, att_ctx, att_layers, att_kqv)
            healthy, err_msg = await _spawn_and_wait_llama_server(cmd)
            if healthy:
                log_message("[Llama-Server] Server is healthy and responding.")
                state.set_attr("active_llama_server_model_name", model_name)
                if idx > 0:
                    _save_compat_profile(model_name, gguf_path, att_layers, att_kqv, att_ctx)
                return
            last_err = err_msg
            log_message(f"[Llama-Server Error] Startup attempt {idx + 1} failed: {err_msg}")
            unload_llama_server()
        except FileNotFoundError:
            raise
        except Exception as e:
            last_err = str(e)
            log_message(f"[Llama-Server] Attempt {idx + 1} spawn error: {e}")
            unload_llama_server()

    raise RuntimeError(f"llama-server failed to start after fallback attempts: {last_err}")


async def _llama_watchdog_loop() -> None:
    """Monitors active primary (:8080) and FIM (:8081) llama-server child processes."""
    while True:
        try:
            await asyncio.sleep(5.0)
            proc = state.get_attr("llama_server_process", state.llama_server_process)
            active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)
            if proc is not None and proc.poll() is not None:
                stderr_tail = "".join(list(last_llama_stderr)[-15:]).strip()
                log_message(
                    f"[Llama-Server Watchdog] Child process for '{active_name}' exited unexpectedly "
                    f"(code={proc.returncode}). Tail: {stderr_tail}"
                )
                state.set_attr("llama_server_process", None)
                state.set_attr("active_llama_server_model_name", None)

            fim_proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
            fim_name = state.get_attr("active_fim_model_name", state.active_fim_model_name)
            if fim_proc is not None and fim_proc.poll() is not None:
                fim_tail = "".join(list(last_fim_stderr)[-10:]).strip()
                log_message(
                    f"[FIM-Server Watchdog] Child process for '{fim_name}' exited unexpectedly "
                    f"(code={fim_proc.returncode}). Tail: {fim_tail}"
                )
                state.set_attr("fim_llama_server_process", None)
                state.set_attr("active_fim_model_name", None)
                state.set_attr("fim_slot_status", "idle")
        except asyncio.CancelledError:
            break
        except Exception as e:
            log_message(f"[Llama-Server Watchdog] Loop error: {e}")


def arbitrate_fim_vram(fim_model: str, fim_ctx: int = 4096) -> Dict[str, Any]:
    """Decide GPU, CPU-fallback, or VRAM-paused strategy for secondary :8081 FIM slot."""
    capped_ctx = min(cap_n_ctx_for_model(fim_model, fim_ctx), 4096)
    vram_info = get_vram_info(ctx_size=capped_ctx)
    _, size_bytes, _ = get_model_info(fim_model)
    fim_mb = float(size_bytes) / (1024 * 1024)
    free_mb = float(vram_info.get("free", 0.0))

    if free_mb >= fim_mb + 650.0:
        layers, offload_kqv = calculate_dynamic_gpu_layers(fim_model, capped_ctx)
        return {
            "mode": "gpu",
            "gpu_layers": layers,
            "offload_kqv": offload_kqv,
            "n_ctx": capped_ctx,
            "free_vram_mb": round(free_mb, 1),
            "required_mb": round(fim_mb + 650.0, 1),
        }

    if HardwareProfile.get_total_ram_gb() >= 12.0:
        return {
            "mode": "cpu_fallback",
            "gpu_layers": 0,
            "offload_kqv": False,
            "n_ctx": capped_ctx,
            "free_vram_mb": round(free_mb, 1),
            "required_mb": round(fim_mb + 650.0, 1),
        }

    return {
        "mode": "paused_vram",
        "gpu_layers": 0,
        "offload_kqv": False,
        "n_ctx": capped_ctx,
        "free_vram_mb": round(free_mb, 1),
        "required_mb": round(fim_mb + 650.0, 1),
    }


async def start_fim_server(model_name: str, n_ctx: int = 4096, force_reload: bool = False) -> str:
    """Start or reuse the secondary :8081 FIM/Embeddings llama-server slot."""
    proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
    active_name = state.get_attr("active_fim_model_name", state.active_fim_model_name)
    if not force_reload and proc is not None and proc.poll() is None and active_name == model_name:
        return state.get_attr("fim_slot_status", "online_gpu")

    if force_reload or proc is None or proc.poll() is not None or active_name != model_name:
        unload_fim_server()

    gguf_path = resolve_gguf_path(model_name)
    if not gguf_path:
        raise ValueError(f"Could not resolve GGUF path for FIM model: {model_name}")

    try:
        patch_gguf_architecture(gguf_path)
    except Exception:
        pass

    decision = arbitrate_fim_vram(model_name, n_ctx)
    if decision["mode"] == "paused_vram":
        state.set_attr("fim_slot_status", "paused_vram")
        log_message(f"[FIM-Server] Paused :8081 slot due to VRAM/RAM saturation (free={decision['free_vram_mb']} MiB).")
        return "paused_vram"

    llama_bin = resolve_llama_server_bin()
    fim_port = int(state.get_attr("LLAMA_FIM_PORT", state.LLAMA_FIM_PORT))
    fim_base = state.get_attr("LLAMA_FIM_BASE", state.LLAMA_FIM_BASE)
    cmd = _build_llama_server_cmd(
        llama_bin,
        model_name,
        gguf_path,
        decision["n_ctx"],
        decision["gpu_layers"],
        decision["offload_kqv"],
        port=fim_port,
    )
    healthy, err_msg = await _spawn_and_wait_llama_server(
        cmd,
        base_url=fim_base,
        state_proc_attr="fim_llama_server_process",
        stderr_buf=last_fim_stderr,
    )
    if not healthy:
        unload_fim_server()
        raise RuntimeError(f"FIM server (:8081) failed to start: {err_msg}")

    slot_status = "online_gpu" if decision["mode"] == "gpu" else "online_cpu"
    state.set_attr("active_fim_model_name", model_name)
    state.set_attr("fim_slot_status", slot_status)
    log_message(f"[FIM-Server] Ready on :{fim_port} ({slot_status}, model={model_name}).")
    return slot_status


async def generate_fim_completion(
    model_name: str,
    prompt: str,
    num_ctx: int = 4096,
    max_tokens: int = 128,
    stop: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Run FIM completion against secondary :8081 slot without evicting Primary :8080."""
    if stop is None:
        stop = get_stop_tokens(model_name)

    status = await start_fim_server(model_name, n_ctx=num_ctx)
    if status == "paused_vram":
        return {"response": "", "paused_vram": True}

    payload = {
        "model": model_name,
        "prompt": prompt,
        "stream": False,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stop": stop,
    }
    fim_url = state.get_attr("LLAMA_FIM_URL", state.LLAMA_FIM_URL)
    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.post(fim_url, json=payload)
        res.raise_for_status()
        data = res.json()
        choices = data.get("choices") or []
        text = choices[0].get("text", "") if choices else ""
        return {"response": text}


def get_ggml_type(cache_type_str: str) -> Optional[int]:
    import llama_cpp

    mapping = {
        "f16": llama_cpp.GGML_TYPE_F16,
        "fp16": llama_cpp.GGML_TYPE_F16,
        "q8_0": llama_cpp.GGML_TYPE_Q8_0,
        "q5_1": llama_cpp.GGML_TYPE_Q5_1,
        "q5_0": llama_cpp.GGML_TYPE_Q5_0,
        "q4_0": llama_cpp.GGML_TYPE_Q4_0,
        "turbo4_tcq": 44,
        "turbo3_tcq": 45,
        "turbo2_tcq": 46,
    }
    cleaned = cache_type_str.lower().strip()
    if "q4_k" in cleaned:
        return getattr(llama_cpp, "GGML_TYPE_Q4_K", None)
    if "q8_k" in cleaned:
        return getattr(llama_cpp, "GGML_TYPE_Q8_K", None)
    return mapping.get(cleaned)


MODEL_MAX_CONTEXT_LIMITS = {
    "codegemma": 8192,
    "gemma-2": 8192,
    "gemma-2b": 8192,
    "gemma-7b": 8192,
}


def cap_n_ctx_for_model(model_name: str, requested_n_ctx: int) -> int:
    model_lower = model_name.lower()
    for key, max_limit in MODEL_MAX_CONTEXT_LIMITS.items():
        if key in model_lower:
            return min(requested_n_ctx, max_limit)
    return requested_n_ctx


def get_llama_model(model_name: str, n_ctx: int = 16384, force_reload: bool = False):
    """Legacy in-process llama_cpp loader retained only for explicit compatibility; not used by streaming."""
    n_ctx = cap_n_ctx_for_model(model_name, n_ctx)

    with state.direct_llama_lock:
        unload_llama_server()
        active_model = state.get_attr("active_llama_model", state.active_llama_model)
        active_name = state.get_attr("active_llama_model_name", state.active_llama_model_name)
        if active_model is not None and (force_reload or active_name != model_name or active_model.n_ctx() < n_ctx):
            unload_direct_llama_model()
            active_model = None

        if active_model is None:
            gguf_path = resolve_gguf_path(model_name)
            if not gguf_path:
                raise ValueError(f"Could not resolve GGUF path for model: {model_name}")

            from llama_cpp import Llama

            cache_k = state.get_attr("cache_type_k", state.cache_type_k)
            cache_v = state.get_attr("cache_type_v", state.cache_type_v)
            log_message(f"[Llama-CPP] Loading model {model_name} (n_ctx={n_ctx}, K={cache_k}, V={cache_v})...")
            layers, offload_kqv = calculate_dynamic_gpu_layers(model_name, n_ctx)

            type_k = get_ggml_type(cache_k)
            type_v = get_ggml_type(cache_v)

            kwargs: Dict[str, Any] = {
                "model_path": gguf_path,
                "n_ctx": n_ctx,
                "n_gpu_layers": layers,
                "split_mode": 0,
                "flash_attn": offload_kqv,
                "verbose": False,
            }
            if offload_kqv and type_k is not None:
                kwargs["type_k"] = type_k
            if offload_kqv and type_v is not None:
                kwargs["type_v"] = type_v
            if not offload_kqv:
                kwargs["offload_kqv"] = False

            active_model = Llama(**kwargs)
            state.set_attr("active_llama_model", active_model)

        state.set_attr("active_llama_model_name", model_name)
        return active_model


async def generate_completion_stream(
    model_name: str,
    prompt: str,
    temperature: float,
    num_ctx: int,
    max_tokens: int = -1,
    stop: Optional[List[str]] = None,
    min_p: float = 0.05,
    repeat_penalty: float = 1.05,
):
    if stop is None:
        stop = get_stop_tokens(model_name)

    proc = state.get_attr("llama_server_process", state.llama_server_process)
    active_name = state.get_attr("active_llama_server_model_name", state.active_llama_server_model_name)

    try:
        if proc is None or proc.poll() is not None or active_name != model_name:
            await start_llama_server(model_name, num_ctx)
    except Exception as server_err:
        log_message(f"[Llama-Server Startup Error] {server_err}")
        yield f"\n\n❌ **Model Error:** Failed to load model '{model_name}': {server_err}"
        return

    payload = {
        "model": model_name,
        "prompt": prompt,
        "stream": True,
        "temperature": temperature,
        "max_tokens": max_tokens if max_tokens > 0 else 2048,
        "stop": stop,
        "min_p": min_p,
        "repeat_penalty": repeat_penalty,
    }
    try:
        stream_timeout = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)
        server_url = state.get_attr("LLAMA_SERVER_URL", state.LLAMA_SERVER_URL)
        async with httpx.AsyncClient(timeout=stream_timeout) as client:
            async with client.stream("POST", server_url, json=payload) as res:
                async for line in res.aiter_lines():
                    line = line.strip()
                    if line.startswith("data: "):
                        data_str = line[6:]
                        if data_str == "[DONE]":
                            break
                        try:
                            data = json.loads(data_str)
                            if "choices" in data and len(data["choices"]) > 0:
                                chunk = data["choices"][0].get("text", "")
                                if chunk:
                                    yield chunk
                        except Exception:
                            pass
    except asyncio.CancelledError:
        log_message("[Llama-Server Stream] Stream cancelled by client connection drop.")
        raise
    except Exception as e:
        log_message(f"[Llama-Server Stream Error] {e}")
        yield f"\n\n❌ **Inference Stream Error:** {e}"


async def generate_completion(
    model_name: str,
    prompt: str,
    temperature: float,
    num_ctx: int,
    max_tokens: int = -1,
    stop: Optional[List[str]] = None,
    min_p: float = 0.05,
    repeat_penalty: float = 1.05,
) -> Dict[str, Any]:
    result = []
    try:
        async for chunk in generate_completion_stream(
            model_name, prompt, temperature, num_ctx, max_tokens, stop, min_p, repeat_penalty
        ):
            result.append(chunk)
    except asyncio.CancelledError:
        log_message(f"[Completion Cancelled] Task cancelled for model {model_name}")
        raise
    return {"response": "".join(result)}


def get_installed_models() -> List[str]:
    """Scan local models directory recursively for GGUF files, register them, and maintain models.json."""
    base_dir = state.workspace_dir
    models: List[str] = []

    json_path = os.path.join(base_dir, "models.json")
    model_map: Dict[str, str] = {}
    map_updated = False
    excluded_tags = (
        "mmproj",
        "assistant",
        "mtp",
        "glimmer",
        "gemma-3",
        "dflash",
        "diffusiongemma",
        "magpie",
        "tts",
        "whisper",
        "embedding",
        "embed",
        "rerank",
    )

    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                model_map = json.load(f)
                for model_name, path in list(model_map.items()):
                    if any(tag in model_name.lower() for tag in excluded_tags):
                        del model_map[model_name]
                        map_updated = True
                        continue
                    if os.path.exists(path):
                        models.append(model_name)
        except Exception as e:
            log_message(f"[Models] Error reading models.json: {e}")

    for models_dir in get_candidate_model_dirs():
        try:
            if not os.path.exists(models_dir):
                if models_dir == os.path.join(base_dir, "models"):
                    os.makedirs(models_dir, exist_ok=True)
                continue

            for root, _, files in os.walk(models_dir):
                for f in files:
                    if f.lower().endswith(".gguf"):
                        name = f[:-5]
                        if any(tag in name.lower() for tag in excluded_tags):
                            continue
                        abs_path = os.path.abspath(os.path.join(root, f))
                        if name not in models:
                            models.append(name)
                        if name not in model_map or model_map[name] != abs_path:
                            model_map[name] = abs_path
                            map_updated = True
        except Exception as e:
            log_message(f"[Models] Error scanning for Models in {models_dir}: {e}")

    if map_updated or not os.path.exists(json_path):
        try:
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(model_map, f, indent=4)
        except Exception as e:
            log_message(f"[Models] Error saving models.json: {e}")

    return models


def check_and_register_models() -> None:
    """Initializes active model targets by auto-discovering GGUFs."""
    log_message("[Startup] Scanning for local model files...")
    installed = get_installed_models()
    state.set_attr("active_models_list", installed)
    state.set_attr("model_registry_initialized", True)
    log_message(f"[Startup] Found models: {installed}")

    state.load_server_config()

    if installed:
        models = sorted(installed, reverse=True)
        main_models = [
            m
            for m in models
            if not any(tag in m.lower() for tag in ("mmproj", "assistant", "mtp", "glimmer", "gemma-3", "dflash", "diffusiongemma"))
        ] or models

        if not state.FIM_MODEL:
            fim_candidates = [m for m in main_models if "2b" in m.lower() or "code" in m.lower()]
            state.set_attr("FIM_MODEL", fim_candidates[-1] if fim_candidates else main_models[-1])

        if not state.W2_MODEL:
            w2_candidates = [m for m in main_models if ("7b" in m.lower() or "code" in m.lower()) and m != state.FIM_MODEL]
            state.set_attr("W2_MODEL", w2_candidates[0] if w2_candidates else main_models[0])

        if not state.SUPERVISOR_MODEL:
            super_candidates = [m for m in main_models if "a4b" in m.lower() or "35b" in m.lower() or "26b" in m.lower()]
            sup = super_candidates[0] if super_candidates else main_models[0]
            state.set_attr("SUPERVISOR_MODEL", sup)
            state.set_attr("SUPERVISOR_LOW_MODEL", sup)
            state.set_attr("SUPERVISOR_HIGH_MODEL", sup)
            state.set_attr("ORCHESTRATOR_TURBO_MODEL", sup)
            state.set_attr("W1_MODEL", sup)
            state.set_attr("W3_MODEL", super_candidates[1] if len(super_candidates) > 1 else sup)
            state.set_attr("W4_MODEL", super_candidates[2] if len(super_candidates) > 2 else sup)

        state.load_server_config()

        log_message(f"[Startup] Active Supervisor: {state.SUPERVISOR_MODEL}")
        log_message(f"[Startup] Active Agent (Code): {state.W2_MODEL}")
        log_message(f"[Startup] Active Agent (FIM): {state.FIM_MODEL}")


def get_vram_info(ctx_size: int = 16384) -> dict:
    """Queries GPU VRAM metrics: Total, Free, Used, Self, and Target Usable VRAM with Shared VRAM Guard."""
    total_mb = 0.0
    free_mb = 0.0
    used_mb = 0.0
    self_used_mb = 0.0

    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=FutureWarning)
            import pynvml

            pynvml.nvmlInit()
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
            total_mb = float(mem_info.total) / (1024 * 1024)
            free_mb = float(mem_info.free) / (1024 * 1024)
            used_mb = float(mem_info.used) / (1024 * 1024)

        target_pids = {os.getpid()}
        proc = state.get_attr("llama_server_process", state.llama_server_process)
        if proc and proc.poll() is None:
            target_pids.add(proc.pid)
        fim_proc = state.get_attr("fim_llama_server_process", state.fim_llama_server_process)
        if fim_proc and fim_proc.poll() is None:
            target_pids.add(fim_proc.pid)

        procs = pynvml.nvmlDeviceGetComputeRunningProcesses(handle) + pynvml.nvmlDeviceGetGraphicsRunningProcesses(handle)
        for p in procs:
            if p.pid in target_pids and p.usedGpuMemory:
                self_used_mb += p.usedGpuMemory / (1024 * 1024)
    except Exception:
        pass

    if total_mb <= 0:
        try:
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.total,memory.free,memory.used", "--format=csv,nounits,noheader"],
                capture_output=True,
                text=True,
                check=True,
                creationflags=flags,
            )
            lines = res.stdout.strip().split("\n")
            if lines:
                parts = [float(x.strip()) for x in lines[0].split(",")]
                if len(parts) >= 3:
                    total_mb, free_mb, used_mb = parts[0], parts[1], parts[2]
        except Exception:
            pass

    if total_mb <= 0:
        total_mb = 6144.0
        free_mb = 4000.0
        used_mb = 2144.0

    usable_mb = free_mb + self_used_mb
    graph_scratch_mb = max(384.0, (ctx_size / 49152.0) * 1024.0)
    safety_headroom_mb = min(2200.0, 950.0 + graph_scratch_mb)

    target_vram = max(200.0, usable_mb - safety_headroom_mb)
    target_vram = min(target_vram, total_mb - safety_headroom_mb)

    return {
        "total": total_mb,
        "free": free_mb,
        "used": used_mb,
        "self_used": self_used_mb,
        "headroom": safety_headroom_mb,
        "available_target": target_vram,
    }


def get_target_vram_mb() -> float:
    return get_vram_info()["available_target"]


def get_model_info(model_name: str):
    """Estimate model info (layers, size, native context length) from local GGUF or fallback to defaults."""
    gguf_path = resolve_gguf_path(model_name)
    if gguf_path and os.path.exists(gguf_path):
        try:
            mtime = os.path.getmtime(gguf_path)
            cache_key = (gguf_path, mtime)
            if cache_key in state.MODEL_METADATA_CACHE:
                return state.MODEL_METADATA_CACHE[cache_key]
        except Exception:
            pass
        size = os.path.getsize(gguf_path)
        layers = None
        ctx_len = None
        try:
            with open(gguf_path, "rb") as f:
                header = f.read(128 * 1024)
                if header[:4] == b"GGUF":
                    idx_bc = header.find(b"block_count")
                    if idx_bc != -1:
                        type_offset = idx_bc + len("block_count")
                        val_type = struct.unpack("<I", header[type_offset : type_offset + 4])[0]
                        if val_type in (4, 5):
                            l_val = struct.unpack("<I" if val_type == 4 else "<i", header[type_offset + 4 : type_offset + 8])[0]
                            if 0 < l_val < 150:
                                layers = l_val

                    idx_ctx = header.find(b"context_length")
                    if idx_ctx != -1:
                        type_offset = idx_ctx + len("context_length")
                        val_type = struct.unpack("<I", header[type_offset : type_offset + 4])[0]
                        if val_type in (4, 5):
                            c_val = struct.unpack("<I" if val_type == 4 else "<i", header[type_offset + 4 : type_offset + 8])[0]
                            if c_val >= 512:
                                ctx_len = c_val
                        elif val_type in (8, 10):
                            c_val = struct.unpack("<Q" if val_type == 8 else "<q", header[type_offset + 4 : type_offset + 12])[0]
                            if c_val >= 512:
                                ctx_len = c_val
        except Exception:
            pass

        if layers is None:
            if size > 20 * 1024 * 1024 * 1024:
                layers = 60
            elif size > 10 * 1024 * 1024 * 1024:
                layers = 40
            else:
                layers = 32
        info_res = (layers, size, ctx_len)
        try:
            state.MODEL_METADATA_CACHE[(gguf_path, os.path.getmtime(gguf_path))] = info_res
        except Exception:
            pass
        return info_res
    return 32, int(7e9 * 0.55), None


_QUANT_PATTERN = re.compile(
    r"(IQ[1-4]_[A-Z0-9_]+|Q[2-8]_[A-Z0-9_]+|MXFP4_MOE|MXFP4|BF16|F16|FP16|F32)",
    re.IGNORECASE,
)


def _read_gguf_str_kv(header: bytes, key: str) -> Optional[str]:
    idx = header.find(key.encode("utf-8"))
    if idx == -1:
        return None
    pos = idx + len(key)
    if pos + 12 > len(header):
        return None
    val_type = struct.unpack("<I", header[pos : pos + 4])[0]
    if val_type != 8:
        return None
    str_len = struct.unpack("<Q", header[pos + 4 : pos + 12])[0]
    if str_len > 256 or pos + 12 + str_len > len(header):
        return None
    return header[pos + 12 : pos + 12 + str_len].decode("utf-8", errors="ignore").rstrip("\x00")


def _read_gguf_int_kv(header: bytes, key: str) -> Optional[int]:
    idx = header.find(key.encode("utf-8"))
    if idx == -1:
        return None
    pos = idx + len(key)
    if pos + 8 > len(header):
        return None
    val_type = struct.unpack("<I", header[pos : pos + 4])[0]
    if val_type in (4, 5):
        return int(struct.unpack("<I" if val_type == 4 else "<i", header[pos + 4 : pos + 8])[0])
    if val_type in (8, 10) and pos + 12 <= len(header):
        return int(struct.unpack("<Q" if val_type == 8 else "<q", header[pos + 4 : pos + 12])[0])
    return None


def inspect_gguf_metadata(model_name: str) -> Dict[str, Any]:
    """Return GGUF architecture, quantization, MoE expert counts, layers, and native context limit."""
    layers, size_bytes, native_ctx = get_model_info(model_name)
    gguf_path = resolve_gguf_path(model_name)
    m_quant = _QUANT_PATTERN.search(os.path.basename(gguf_path or model_name))
    quant_str = m_quant.group(1).upper() if m_quant else "GGUF"

    meta: Dict[str, Any] = {
        "model": model_name,
        "architecture": None,
        "quantization": quant_str,
        "layers": layers,
        "size_gib": round(float(size_bytes) / (1024.0 ** 3), 2),
        "context_length": native_ctx,
        "expert_count": None,
        "expert_used_count": None,
        "is_moe": False,
    }
    if not gguf_path or not os.path.exists(gguf_path):
        return meta

    try:
        mtime = os.path.getmtime(gguf_path)
        cache_key = (gguf_path, mtime)
        if cache_key in _GGUF_INSPECT_CACHE:
            return dict(_GGUF_INSPECT_CACHE[cache_key])
        with open(gguf_path, "rb") as f:
            header = f.read(128 * 1024)
        if header[:4] == b"GGUF":
            arch = _read_gguf_str_kv(header, "general.architecture")
            experts = _read_gguf_int_kv(header, "expert_count")
            experts_used = _read_gguf_int_kv(header, "expert_used_count")
            meta["architecture"] = arch
            meta["expert_count"] = experts
            meta["expert_used_count"] = experts_used
            meta["is_moe"] = bool((experts and experts > 1) or "moe" in (gguf_path or model_name).lower() or "a4b" in model_name.lower() or "a3b" in model_name.lower())
        _GGUF_INSPECT_CACHE[cache_key] = dict(meta)
    except Exception:
        pass
    return meta


def calculate_dynamic_gpu_layers(model_name: str, ctx_size: int) -> Tuple[int, bool]:
    """Calculates safe GPU layer offload and KV cache offloading strategy with Shared VRAM Guard."""
    vram_info = get_vram_info(ctx_size=ctx_size)
    targeted_reserve_vram_mb = vram_info["available_target"]
    total_layers, model_base_vram_bytes, _ = get_model_info(model_name)
    if total_layers == 0:
        total_layers = 32

    model_base_vram_mb = model_base_vram_bytes / (1024 * 1024)
    vram_per_layer = model_base_vram_mb / total_layers
    kv_cache_vram_mb = max(256.0, (ctx_size / 49152.0) * 3150.0)

    if (model_base_vram_mb + kv_cache_vram_mb) <= targeted_reserve_vram_mb:
        safe_layers = total_layers
        offload_kqv = True
    elif model_base_vram_mb <= targeted_reserve_vram_mb:
        safe_layers = total_layers
        offload_kqv = False
        log_message(
            f"[VRAM-GUARD] Model weights fit entirely in VRAM ({model_base_vram_mb:.1f}MB). "
            "Retaining KV Cache in RAM to guard against Shared VRAM paging."
        )
    else:
        offload_kqv = False
        available_weight_vram = targeted_reserve_vram_mb
        safe_layers = int(available_weight_vram // vram_per_layer)
        if safe_layers < 2:
            safe_layers = 1
        safe_layers = max(1, min(total_layers, safe_layers))
        log_message(
            f"[VRAM-GUARD] Partial layer offload mode ({safe_layers}/{total_layers} layers). "
            "KV Cache pinned to RAM (offload_kqv=False) to prevent GGML_SCHED_MAX_SPLIT_INPUTS graph assertion crashes."
        )

    gpu_override = state.get_attr("gpu_layers_override", state.gpu_layers_override)
    if gpu_override is not None:
        if gpu_override == 0:
            final_layers = 0
            offload_kqv = False
            log_message("[VRAM-CONFIG] Explicit CPU-only mode: 0 layers.")
        else:
            requested = gpu_override if (0 < gpu_override < 90) else safe_layers
            final_layers = min(requested, safe_layers)
            if final_layers < total_layers:
                offload_kqv = False
            log_message(
                f"[VRAM-CONFIG] User requested {gpu_override} layers. "
                f"Clamped to safe physical limit: {final_layers}/{total_layers} layers (offload_kqv={offload_kqv})."
            )
    else:
        final_layers = max(1, min(total_layers, safe_layers))

    log_message("--- SHARED VRAM GUARD REPORT ---")
    log_message(f"Model:            {model_name}")
    log_message(f"Total GPU VRAM:   {vram_info['total']:.1f} MiB")
    log_message(f"Free VRAM:        {vram_info['free']:.1f} MiB")
    log_message(f"Self VRAM:        {vram_info['self_used']:.1f} MiB")
    log_message(f"Guard Headroom:   {vram_info['headroom']:.1f} MiB")
    log_message(f"Total Layers:     {total_layers}")
    log_message(f"File Size:        {model_base_vram_mb:.1f} MiB (~{vram_per_layer:.1f} MiB/layer)")
    log_message(f"Est. KV Cache:    {kv_cache_vram_mb:.1f} MiB (Offloaded: {offload_kqv})")
    log_message(f"Target VRAM:      {targeted_reserve_vram_mb:.1f} MiB")
    log_message(f"Action:           Offloading {final_layers}/{total_layers} layers to GPU")
    log_message("--------------------------------")
    return final_layers, offload_kqv


async def resolve_model(target: str) -> str:
    """Returns the requested model if installed, or falls back to Supervisor."""
    if not state.model_registry_initialized or not state.active_models_list:
        loop = asyncio.get_event_loop()
        state.active_models_list = await loop.run_in_executor(None, get_installed_models)
        state.model_registry_initialized = True

    sup_model = state.get_attr("SUPERVISOR_MODEL", state.SUPERVISOR_MODEL)
    if not target:
        return sup_model

    role_aliases = {
        "serenity-supervisor": state.get_attr("ORCHESTRATOR_TURBO_MODEL", state.ORCHESTRATOR_TURBO_MODEL),
        "serenity-supervisor-high": state.get_attr("SUPERVISOR_HIGH_MODEL", state.SUPERVISOR_HIGH_MODEL),
        "serenity-supervisor-low": state.get_attr("SUPERVISOR_LOW_MODEL", state.SUPERVISOR_LOW_MODEL),
        "custom-model": sup_model,
        "default": sup_model,
        "copilot-chat": sup_model,
        "gpt-4": sup_model,
        "gpt-4o": sup_model,
        "gpt-4o-mini": state.get_attr("W3_MODEL", state.W3_MODEL),
        "gpt-3.5-turbo": state.get_attr("W3_MODEL", state.W3_MODEL),
        "claude-3-5-sonnet": sup_model,
    }
    target_clean = target.strip()
    requested_target = role_aliases.get(target_clean.lower(), target_clean)
    req_lower = requested_target.lower()

    for m in state.active_models_list:
        if m.lower() == req_lower:
            return m

    direct_path = resolve_gguf_path(requested_target)
    if direct_path and os.path.exists(direct_path):
        base_no_ext = os.path.splitext(os.path.basename(direct_path))[0]
        if base_no_ext in state.active_models_list:
            return base_no_ext
        return requested_target

    def extract_tokens(s: str) -> List[str]:
        return [tok for tok in re.split(r"[^a-zA-Z0-9]+", s.lower()) if tok]

    target_tokens = extract_tokens(req_lower)
    scored_candidates = []
    for model_name in state.active_models_list:
        m_lower = model_name.lower()
        if any(tag in m_lower for tag in ("mmproj", "assistant", "mtp")):
            continue
        m_tokens = extract_tokens(m_lower)
        matches = sum(
            1
            for t_tok in target_tokens
            if any(t_tok == m_tok or m_tok.startswith(t_tok) or t_tok.startswith(m_tok) for m_tok in m_tokens)
        )
        token_ratio = matches / len(target_tokens) if target_tokens else 0.0
        prefix_bonus = 1.0 if m_lower.startswith(req_lower[: min(len(req_lower), 6)]) else 0.0
        total_score = (token_ratio * 10.0) + prefix_bonus
        if token_ratio >= 0.5:
            scored_candidates.append((total_score, matches, model_name))

    if scored_candidates:
        scored_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        matched = scored_candidates[0][2]
        log_message(f"[Model Resolver] Fuzzy matched '{target}' -> '{matched}' (score: {scored_candidates[0][0]:.1f})")
        return matched

    log_message(
        f"[Fallback] Model '{target}' resolved to '{requested_target}' but was not found in active models. "
        f"Falling back to '{sup_model}'."
    )
    return sup_model


def query_nvidia_smi_sync() -> Optional[Dict[str, Any]]:
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=FutureWarning)
            import pynvml

            pynvml.nvmlInit()
            if pynvml.nvmlDeviceGetCount() > 0:
                handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                state.cached_gpu_memory = {
                    "used": round(int(mem_info.used) / (1024.0 * 1024.0 * 1024.0), 2),
                    "total": round(int(mem_info.total) / (1024.0 * 1024.0 * 1024.0), 2),
                    "unit": "GiB",
                }
                return state.cached_gpu_memory
    except Exception:
        pass

    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,nounits,noheader"],
            capture_output=True,
            text=True,
            timeout=1.5,
            creationflags=flags,
        )
        if res.returncode == 0 and res.stdout:
            parts = res.stdout.strip().split(",")
            if len(parts) == 2:
                state.cached_gpu_memory = {
                    "used": round(float(parts[0].strip()) / 1024.0, 2),
                    "total": round(float(parts[1].strip()) / 1024.0, 2),
                    "unit": "GiB",
                }
                return state.cached_gpu_memory
    except Exception:
        pass
    return state.cached_gpu_memory
