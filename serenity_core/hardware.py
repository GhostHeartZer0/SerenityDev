"""Headless hardware detection, telemetry, GGUF header auto-healing, and fault debugging.

Ported from Environment M System/serenity_utils.py and System/settings_ui.py
without any GUI/Tkinter dependencies.
"""

import faulthandler
import glob
import os
import struct
import sys
import time
import traceback
import warnings
from typing import Any, Dict, Optional

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

with warnings.catch_warnings():
    warnings.simplefilter("ignore", category=FutureWarning)
    try:
        import pynvml as _nvidia_ml
    except ImportError:
        _nvidia_ml = None

from serenity_core import state

_FAULT_LOG_HANDLE: Any = None


def log_uncaught_exception(exc_type: Any, exc_value: Any, exc_traceback: Any) -> None:
    """Record uncaught exceptions to .serenity_cache/logs/error_log.txt (headless)."""
    if isinstance(exc_type, type) and issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        return
    log_dir = os.path.join(state.cache_dir, "logs")
    error_log_file = os.path.join(log_dir, "error_log.txt")
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(error_log_file, "a", encoding="utf-8") as f:
            f.write("\n--- UNCAUGHT EXCEPTION ---\n")
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("".join(traceback.format_exception(exc_type, exc_value, exc_traceback)))
            f.write("--- END EXCEPTION ---\n")
    except Exception:
        pass
    traceback.print_exception(exc_type, exc_value, exc_traceback, file=sys.__stderr__)


def enable_fault_debugging(log_dir: Optional[str] = None) -> Optional[str]:
    """Enable faulthandler to capture segfaults and hard C++ crashes."""
    global _FAULT_LOG_HANDLE
    try:
        target_dir = log_dir or os.path.join(state.cache_dir, "logs")
        os.makedirs(target_dir, exist_ok=True)
        fault_path = os.path.join(target_dir, "fault_log.txt")
        _FAULT_LOG_HANDLE = open(fault_path, "a", encoding="utf-8")
        faulthandler.enable(file=_FAULT_LOG_HANDLE, all_threads=True)
        sys.excepthook = log_uncaught_exception
        return fault_path
    except Exception as e:
        state.log_message(f"[DEBUG] Failed to enable faulthandler: {e}")
        return None


class HardwareProfile:
    """Auto-detects CPU cores, RAM, and CUDA paths to optimize inference."""

    @staticmethod
    def initialize_gpu_acceleration() -> Optional[str]:
        """Locate the latest CUDA toolkit installation and add it to the Windows DLL search path."""
        if sys.platform != "win32":
            return None

        cuda_path = None
        base_install = r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA"
        if os.path.exists(base_install):
            versions = glob.glob(os.path.join(base_install, "v*"))
            if versions:
                cuda_path = os.path.join(sorted(versions)[-1], "bin")

        if not cuda_path:
            env_cuda = os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME")
            if env_cuda:
                cuda_path = env_cuda if env_cuda.endswith("bin") else os.path.join(env_cuda, "bin")

        if cuda_path and os.path.isdir(cuda_path) and hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(cuda_path)
                lib_path = os.path.join(os.path.dirname(cuda_path), "lib", "x64")
                if os.path.isdir(lib_path):
                    os.add_dll_directory(lib_path)
                return cuda_path
            except Exception:
                return None
        return None

    @staticmethod
    def get_cpu_info() -> Dict[str, int]:
        try:
            if psutil is not None:
                physical = psutil.cpu_count(logical=False) or 4
                logical = psutil.cpu_count(logical=True) or 8
                return {"physical": int(physical), "logical": int(logical)}
        except Exception:
            pass
        logical = os.cpu_count() or 8
        return {"physical": max(1, logical // 2), "logical": logical}

    @staticmethod
    def get_optimal_threads(is_draft: bool = False) -> int:
        info = HardwareProfile.get_cpu_info()
        physical = info["physical"]
        logical = info["logical"]
        if is_draft:
            return max(2, min(4, physical // 2 or 2))
        if physical <= 4:
            return max(1, min(physical, logical - 1 if logical > 1 else 1))
        return min(8, physical)

    @staticmethod
    def get_total_ram_gb() -> float:
        try:
            if psutil is not None:
                return float(psutil.virtual_memory().total) / (1024 ** 3)
        except Exception:
            pass
        return 8.0

    @staticmethod
    def get_dynamic_core_mask():
        try:
            if psutil is None:
                return None
            total = psutil.cpu_count(logical=True)
            if total is None:
                return None
            if total < 4:
                return list(range(total))
            if total == 4:
                return list(range(3))
            return list(range(total - 2))
        except Exception:
            return None

    @staticmethod
    def get_dynamic_e_core_mask():
        try:
            if psutil is None:
                return None
            total = psutil.cpu_count(logical=True)
            if total is None:
                return None
            if total < 4:
                return list(range(total))
            if total == 4:
                return [3]
            return [total - 2, total - 1]
        except Exception:
            return None

    @staticmethod
    def pin_to_p_cores() -> bool:
        try:
            if psutil is None:
                return False
            p = psutil.Process()
            mask = HardwareProfile.get_dynamic_core_mask()
            if mask:
                p.cpu_affinity(mask)  # type: ignore[attr-defined]
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def pin_to_e_cores() -> bool:
        try:
            if psutil is None:
                return False
            p = psutil.Process()
            mask = HardwareProfile.get_dynamic_e_core_mask()
            if mask:
                p.cpu_affinity(mask)  # type: ignore[attr-defined]
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def release_cores() -> bool:
        try:
            if psutil is None:
                return False
            p = psutil.Process()
            count = psutil.cpu_count()
            if count:
                p.cpu_affinity(list(range(count)))  # type: ignore[attr-defined]
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def set_priority(level: str = "normal") -> bool:
        try:
            if psutil is None:
                return False
            p = psutil.Process(os.getpid())
            if level == "high":
                p.nice(psutil.HIGH_PRIORITY_CLASS if os.name == "nt" else -10)
            elif level == "above_normal":
                p.nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS if os.name == "nt" else -5)
            else:
                p.nice(psutil.NORMAL_PRIORITY_CLASS if os.name == "nt" else 0)
            return True
        except Exception:
            return False


class SystemMonitor:
    """Headless CPU, RAM, and NVML GPU telemetry snapshot provider."""

    @staticmethod
    def get_snapshot() -> Dict[str, Any]:
        cpu_info = HardwareProfile.get_cpu_info()
        snap: Dict[str, Any] = {
            "cpu_percent": 0.0,
            "cpu_cores": cpu_info["logical"],
            "cpu_physical_cores": cpu_info["physical"],
            "ram_used_gb": 0.0,
            "ram_total_gb": round(HardwareProfile.get_total_ram_gb(), 2),
            "ram_percent": 0.0,
            "gpu_name": None,
            "vram_used_gib": None,
            "vram_free_gib": None,
            "vram_total_gib": None,
            "gpu_util_percent": None,
            "gpu_temp_c": None,
        }

        if psutil is not None:
            try:
                snap["cpu_percent"] = round(float(psutil.cpu_percent(interval=None)), 1)
                vm = psutil.virtual_memory()
                snap["ram_used_gb"] = round(float(vm.used) / (1024 ** 3), 2)
                snap["ram_total_gb"] = round(float(vm.total) / (1024 ** 3), 2)
                snap["ram_percent"] = round(float(vm.percent), 1)
            except Exception:
                pass

        if _nvidia_ml is not None:
            try:
                _nvidia_ml.nvmlInit()
                if _nvidia_ml.nvmlDeviceGetCount() > 0:
                    handle = _nvidia_ml.nvmlDeviceGetHandleByIndex(0)
                    raw_name = _nvidia_ml.nvmlDeviceGetName(handle)
                    snap["gpu_name"] = raw_name.decode("utf-8", errors="ignore") if isinstance(raw_name, bytes) else str(raw_name)
                    mem = _nvidia_ml.nvmlDeviceGetMemoryInfo(handle)
                    snap["vram_used_gib"] = round(int(mem.used) / (1024.0 ** 3), 2)
                    snap["vram_free_gib"] = round(int(mem.free) / (1024.0 ** 3), 2)
                    snap["vram_total_gib"] = round(int(mem.total) / (1024.0 ** 3), 2)
                    try:
                        util = _nvidia_ml.nvmlDeviceGetUtilizationRates(handle)
                        snap["gpu_util_percent"] = int(util.gpu)
                    except Exception:
                        pass
                    try:
                        snap["gpu_temp_c"] = int(
                            _nvidia_ml.nvmlDeviceGetTemperature(handle, _nvidia_ml.NVML_TEMPERATURE_GPU)
                        )
                    except Exception:
                        pass
            except Exception:
                pass

        return snap


KNOWN_NATIVE_ARCHS = {
    "llama", "gemma", "gemma2", "gemma3", "gemma3n", "gemma4", "gemma4-assistant",
    "muse", "glimmer", "muse-glimmer", "nemotron", "nemotron_h", "nemotron_h_moe",
    "gpt-oss", "olmo", "olmo2", "olmoe", "phi", "phi2", "phi3", "deepseek",
    "deepseek2", "deepseek3", "qwen", "qwen2", "qwen3", "qwen3moe", "qwen35", "qwen35moe",
    "qwen4", "qwen4exp", "qwen4exp_ple", "granite", "granitemoe",
    "granitehybrid", "command-r", "cohere2", "dbrx", "chatglm", "glm4", "glm4moe",
    "rwkv6", "rwkv7", "chameleon", "bitnet", "t5", "t5encoder", "exaone", "exaone4",
    "exaone-moe", "smollm3", "lfm2", "lfm2moe", "lfm3", "clip", "mamba", "mamba2", "jamba",
    "starcoder", "starcoder2", "internlm2", "minicpm", "minicpm3", "ricursive",
    "inkling2", "inkling2_loop",
}


def patch_gguf_architecture(
    model_path: str, new_arch: str = "llama", default_arch: Optional[str] = None
) -> bool:
    """Repair corrupted Gemma/Qwen4/pre-tokenizer metadata in-place (read-only unless repair needed)."""
    if default_arch and not new_arch:
        new_arch = default_arch
    if not model_path or not os.path.exists(model_path):
        return False

    try:
        with open(model_path, "rb") as f:
            if f.read(4) != b"GGUF":
                return False
            _version = struct.unpack("<I", f.read(4))[0]
            _tensor_count = struct.unpack("<Q", f.read(8))[0]
            kv_count = struct.unpack("<Q", f.read(8))[0]

            def read_str_meta(file_obj: Any):
                pos = file_obj.tell()
                length = struct.unpack("<Q", file_obj.read(8))[0]
                val_bytes = file_obj.read(length)
                return pos, length, val_bytes.decode("utf-8", errors="ignore")

            def skip_value(file_obj: Any, val_type: int) -> None:
                if val_type in (0, 1, 7):
                    file_obj.read(1)
                elif val_type in (2, 3):
                    file_obj.read(2)
                elif val_type in (4, 5, 6):
                    file_obj.read(4)
                elif val_type in (10, 11, 12):
                    file_obj.read(8)
                elif val_type == 8:
                    length = struct.unpack("<Q", file_obj.read(8))[0]
                    file_obj.read(length)
                elif val_type == 9:
                    item_type = struct.unpack("<I", file_obj.read(4))[0]
                    array_len = struct.unpack("<Q", file_obj.read(8))[0]
                    for _ in range(array_len):
                        skip_value(file_obj, item_type)

            kv_records = []
            arch_key_info = None

            for _ in range(kv_count):
                key_pos, key_len, key_str = read_str_meta(f)
                val_type = struct.unpack("<I", f.read(4))[0]
                val_start_pos = f.tell()

                if key_str.rstrip("\x00") == "general.architecture" and val_type == 8:
                    val_str_pos, val_str_len, val_str = read_str_meta(f)
                    arch_key_info = (val_str_pos, val_str_len, val_str.rstrip("\x00"))
                elif val_type == 8:
                    val_str_pos, val_str_len, val_str = read_str_meta(f)
                    kv_records.append(
                        (key_pos, key_len, key_str, val_start_pos, val_type, val_str_pos, val_str_len, val_str.rstrip("\x00"))
                    )
                    continue
                else:
                    skip_value(f, val_type)

                kv_records.append((key_pos, key_len, key_str, val_start_pos, val_type, None, None, None))

        if not arch_key_info:
            return False

        val_str_pos, val_str_len, orig_arch = arch_key_info
        orig_arch_clean = orig_arch.rstrip("\x00")
        detected_prefix = None
        tokenizer_model = None
        tokenizer_pre = None
        general_name = None
        has_qwen4_keys = False

        for rec in kv_records:
            k_str = rec[2].rstrip("\x00")
            val_str = rec[7].rstrip("\x00") if rec[7] else None
            if ".context_length" in k_str or ".block_count" in k_str:
                detected_prefix = k_str.split(".")[0].lower()
            if any(m in k_str for m in (".ple.layers", ".hyper_connection.", ".attention.indexer.")):
                has_qwen4_keys = True
            if k_str == "tokenizer.ggml.model" and val_str:
                tokenizer_model = val_str.lower()
            elif k_str == "tokenizer.ggml.pre" and val_str:
                tokenizer_pre = val_str.lower()
            elif k_str in ("general.name", "general.basename") and val_str:
                general_name = val_str.lower()

        orig_arch_lower = orig_arch_clean.lower()
        model_base = os.path.basename(model_path).lower()

        is_corrupted_gemma = False
        gemma_restore_arch = None
        if orig_arch_lower == "llama":
            if tokenizer_model and "gemma" in tokenizer_model:
                is_corrupted_gemma = True
                gemma_restore_arch = tokenizer_model
            elif general_name and "gemma" in general_name:
                is_corrupted_gemma = True
                gemma_restore_arch = (
                    "gemma4"
                    if ("gemma-4" in general_name or "gemma4" in general_name)
                    else ("gemma2" if ("gemma-2" in general_name or "gemma2" in general_name) else "gemma")
                )
            elif "gemma" in model_base:
                is_corrupted_gemma = True
                gemma_restore_arch = (
                    "gemma4"
                    if ("gemma-4" in model_base or "gemma4" in model_base)
                    else ("gemma2" if ("gemma-2" in model_base or "gemma2" in model_base) else "gemma")
                )

        is_corrupted_qwen4 = False
        qwen4_restore_arch = None
        if orig_arch_lower == "llama" and not is_corrupted_gemma:
            if (
                (tokenizer_pre and "qwen4" in tokenizer_pre)
                or (general_name and ("qwen4" in general_name or "qwen-4" in general_name))
                or ("qwen4" in model_base or "qwen-4" in model_base)
                or has_qwen4_keys
            ):
                is_corrupted_qwen4 = True
                if val_str_len == 12:
                    qwen4_restore_arch = "qwen4exp_ple"
                elif val_str_len >= 8:
                    qwen4_restore_arch = "qwen4exp"
                else:
                    qwen4_restore_arch = "qwen4"

        if is_corrupted_gemma and gemma_restore_arch:
            target_arch = gemma_restore_arch
        elif is_corrupted_qwen4 and qwen4_restore_arch:
            target_arch = qwen4_restore_arch
        else:
            # NEVER blindly overwrite an unknown/unlisted architecture to 'llama' (prevents irreversible GGUF corruption).
            _ = (KNOWN_NATIVE_ARCHS, new_arch, default_arch)
            target_arch = orig_arch_clean

        pending_writes = []

        if orig_arch_clean != target_arch:
            target_bytes = target_arch.encode("utf-8")
            if len(target_bytes) <= val_str_len:
                pending_writes.append((
                    val_str_pos + 8,
                    target_bytes + b"\x00" * (val_str_len - len(target_bytes)),
                    f"[GGUF PATCH] Patched general.architecture: '{orig_arch_clean}' -> '{target_arch}'",
                ))

        for rec in kv_records:
            k_str, val_str_p, val_str_l, val_s = rec[2].rstrip("\x00"), rec[5], rec[6], rec[7]
            if k_str == "tokenizer.ggml.pre" and val_s and val_str_p is not None:
                if val_s.rstrip("\x00").lower() == "minicpm5":
                    new_pre_bytes = b"default"
                    if len(new_pre_bytes) <= val_str_l:
                        pending_writes.append((
                            val_str_p + 8,
                            new_pre_bytes + b"\x00" * (val_str_l - len(new_pre_bytes)),
                            f"[GGUF PATCH] Patched tokenizer.ggml.pre: '{val_s}' -> 'default'",
                        ))

        if "gemma" in orig_arch_lower or is_corrupted_gemma:
            for rec in kv_records:
                k_str, val_str_p, val_str_l, val_s = rec[2].rstrip("\x00"), rec[5], rec[6], rec[7]
                if k_str == "tokenizer.ggml.model" and val_s and "llama" in val_s.lower() and val_str_p is not None:
                    new_val = gemma_restore_arch or ("gemma4" if val_str_l >= 6 else "gemma")
                    new_val_bytes = new_val.encode("utf-8")
                    if len(new_val_bytes) <= val_str_l:
                        pending_writes.append((
                            val_str_p + 8,
                            new_val_bytes + b"\x00" * (val_str_l - len(new_val_bytes)),
                            f"[GGUF RESTORE] Restored '{k_str}' -> '{new_val}'",
                        ))

        if detected_prefix and f"{detected_prefix}." != f"{target_arch}.":
            old_prefix = f"{detected_prefix}."
            new_prefix = f"{target_arch}."
            prefix_patched_count = 0
            for rec in kv_records:
                key_pos, key_len, key_str = rec[0], rec[1], rec[2]
                clean_key = key_str.rstrip("\x00")
                if clean_key.startswith(old_prefix):
                    new_key_str = new_prefix + clean_key[len(old_prefix):]
                    new_key_bytes = new_key_str.encode("utf-8")
                    if len(new_key_bytes) <= key_len:
                        pending_writes.append((
                            key_pos + 8,
                            new_key_bytes + b"\x00" * (key_len - len(new_key_bytes)),
                            "",
                        ))
                        prefix_patched_count += 1
            if prefix_patched_count > 0:
                pending_writes.append((
                    -1,
                    b"",
                    f"[GGUF PATCH] Patched {prefix_patched_count} KV key prefixes '{old_prefix}' -> '{new_prefix}'",
                ))

        if not pending_writes:
            return False

        with open(model_path, "r+b") as f:
            for offset, payload, msg in pending_writes:
                if offset >= 0:
                    f.seek(offset)
                    f.write(payload)
                if msg:
                    state.log_message(msg)

        return True
    except Exception as e:
        state.log_message(f"[GGUF PATCH] Skipped/failed on '{os.path.basename(model_path)}': {e}")
        return False


def run_auto_detect(
    model_name: Optional[str] = None,
    ctx_size: Optional[int] = None,
) -> Dict[str, Any]:
    """Calculate optimal GPU layers, KV cache quant, threads, and context window for this hardware."""
    from serenity_core.inference.manager import (
        calculate_dynamic_gpu_layers,
        cap_n_ctx_for_model,
        get_model_info,
        get_vram_info,
    )

    target_model = model_name or state.get_attr("CURRENT_MODEL", state.CURRENT_MODEL)
    requested_ctx = int(ctx_size or state.get_attr("CONTEXT_WINDOW", state.CONTEXT_WINDOW) or 16384)
    recommended_ctx = cap_n_ctx_for_model(target_model, requested_ctx)

    vram_info = get_vram_info(ctx_size=recommended_ctx)
    total_vram_gb = float(vram_info.get("total", 0.0)) / 1024.0
    total_layers, _size_bytes, native_ctx = get_model_info(target_model)
    if native_ctx:
        recommended_ctx = min(recommended_ctx, int(native_ctx))

    gpu_layers, offload_kqv = calculate_dynamic_gpu_layers(target_model, recommended_ctx)

    # Recommend KV cache quantization based on VRAM headroom
    if not offload_kqv or total_vram_gb <= 6.5:
        cache_k = "q8_0" if offload_kqv else "f16"
        cache_v = "q8_0" if offload_kqv else "f16"
        if total_vram_gb <= 6.5 and offload_kqv and recommended_ctx >= 32768:
            cache_k, cache_v = "q4_0", "q4_0"
    else:
        cache_k, cache_v = "f16", "f16"

    return {
        "model": target_model,
        "total_layers": total_layers,
        "gpu_layers": gpu_layers,
        "offload_kqv": offload_kqv,
        "recommended_ctx": recommended_ctx,
        "cache_type_k": cache_k,
        "cache_type_v": cache_v,
        "optimal_threads": HardwareProfile.get_optimal_threads(),
        "total_ram_gb": round(HardwareProfile.get_total_ram_gb(), 2),
        "cpu_info": HardwareProfile.get_cpu_info(),
        "vram_info": vram_info,
    }
