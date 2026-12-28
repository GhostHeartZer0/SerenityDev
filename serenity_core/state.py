"""Shared runtime state, configuration persistence, logging, and facade sync for SerenityCore."""

import asyncio
import datetime
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

# Repo root directory (parent of serenity_core/)
workspace_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def setup_localized_environment(data_dir: Optional[str] = None) -> str:
    """Create and configure local writable cache/temp directories for Smart App Control & portable hygiene."""
    base_cache = os.path.abspath(
        data_dir
        or os.environ.get("SERENITY_DATA_DIR")
        or os.path.join(workspace_dir, ".serenity_cache")
    )
    subdirs = {
        "TEMP": os.path.join(base_cache, "temp"),
        "TMP": os.path.join(base_cache, "temp"),
        "CUDA_CACHE_PATH": os.path.join(base_cache, "cuda_cache"),
        "TRITON_CACHE_DIR": os.path.join(base_cache, "triton_cache"),
        "TORCH_EXTENSIONS_DIR": os.path.join(base_cache, "torch_extensions"),
        "PIP_CACHE_DIR": os.path.join(base_cache, "pip_cache"),
        "PYTHONPYCACHEPREFIX": os.path.join(base_cache, "pycache"),
    }
    for _path in set(subdirs.values()):
        os.makedirs(_path, exist_ok=True)
    os.makedirs(os.path.join(base_cache, "logs"), exist_ok=True)
    for _env_var, _path in subdirs.items():
        os.environ[_env_var] = _path
    try:
        sys.pycache_prefix = subdirs["PYTHONPYCACHEPREFIX"]
    except Exception:
        pass
    return base_cache


cache_dir = setup_localized_environment()

SERENITY_PORT = int(os.environ.get("SERENITY_PORT", "8002"))
LLAMA_SERVER_BASE = os.environ.get("LLAMA_SERVER_BASE", "http://127.0.0.1:8080")
LLAMA_SERVER_URL = f"{LLAMA_SERVER_BASE}/v1/completions"
LLAMA_SERVER_CHAT_URL = f"{LLAMA_SERVER_BASE}/v1/chat/completions"

LLAMA_FIM_PORT = int(os.environ.get("LLAMA_FIM_PORT", "8081"))
LLAMA_FIM_BASE = os.environ.get("LLAMA_FIM_BASE", f"http://127.0.0.1:{LLAMA_FIM_PORT}")
LLAMA_FIM_URL = f"{LLAMA_FIM_BASE}/v1/completions"

llama_server_process: Any = None
active_llama_server_model_name: Optional[str] = None
fim_llama_server_process: Any = None
active_fim_model_name: Optional[str] = None
fim_slot_status: str = "idle"
dual_slot_enabled: bool = True
active_llama_model: Any = None
active_llama_model_name: Optional[str] = None
llama_cpp_available: bool = False

SUPERVISOR_LOW_MODEL = "gemma-4-E4B-it-qat-UD-Q4_K_XL"
SUPERVISOR_HIGH_MODEL = "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL"
ORCHESTRATOR_TURBO_MODEL = "NVIDIA-Nemotron-3.5-Lightning-30B-A3B-MXFP4_MOE"
SUPERVISOR_MODEL = "gemma-4-26B-A4B"
W1_MODEL = "Qwen3.8-27B-UD-Q4_K_XL"  # Reasoning & Architecture
W2_MODEL = "codegemma-7b-it"  # Heavy Code Synthesis
W3_MODEL = "gemma-4-E4B-it-Coder.Q4_K_M"  # Fast Utilities / Scripting / Explanations
W4_MODEL = "gemma4-v2-Q4_K_M"  # Specialized worker
FIM_MODEL = "codegemma-2b"  # Inline Autocomplete

auto_continue_enabled: bool = False
AUTOSWAP_TIMEOUT = 240.0
CONTEXT_WINDOW = int(os.environ.get("SERENITY_CONTEXT_WINDOW", "16384"))
MAX_RESPONSE_TOKENS = CONTEXT_WINDOW // 4
MAX_RESPONSE_LENGTH = MAX_RESPONSE_TOKENS * 4

cache_type_k = "f16"
cache_type_v = "f16"
gpu_layers_override: Optional[int] = None
CURRENT_MODEL = SUPERVISOR_MODEL

reasoning_strength: str = "medium"
limit_tier: str = "default"
repeat_detection: str = "lazy"
allow_fim_model_swap: bool = False
autonomy_level: int = 3
permission_level: str = "ask_command"
workflow_enabled: bool = False
approved_command_patterns: List[str] = []
post_edit_verify: bool = True
post_edit_verify_cmd: str = ""
offline_mode: bool = False
dynamic_params_enabled: bool = True
persist_settings: bool = False
inject_agents_md: bool = True
temperature: float = 0.2
top_p: float = 0.9
top_k: int = 40
min_p: float = 0.05
repeat_penalty: float = 1.1
max_tokens: int = MAX_RESPONSE_TOKENS
model_profiles: Dict[str, Dict[str, Any]] = {}
active_session_cancellations: Dict[str, asyncio.Event] = {}
pending_session_questions: Dict[str, Dict[str, Any]] = {}
last_inference_telemetry: Dict[str, Any] = {}
override_tensors: List[str] = []
extra_roles: Dict[str, str] = {}

_PERM_TO_AUTONOMY = {"read_only": 0, "edit": 2, "ask_command": 3, "full_auto": 7}


def _autonomy_to_perm(lvl: int) -> str:
    if lvl <= 0:
        return "read_only"
    if lvl <= 2:
        return "edit"
    if lvl <= 4:
        return "ask_command"
    return "full_auto"


def sync_permission_autonomy(
    perm: Optional[str] = None,
    autonomy: Optional[int] = None,
) -> Tuple[str, int]:
    """Normalize and synchronize permission_level and legacy autonomy_level."""
    if perm is not None:
        p = str(perm).strip().lower()
        if p in _PERM_TO_AUTONOMY:
            return p, _PERM_TO_AUTONOMY[p]
    if autonomy is not None:
        lvl = max(0, min(7, int(autonomy)))
        return _autonomy_to_perm(lvl), lvl
    return "ask_command", 3

llama_server_bin: Optional[str] = None
chat_template_dir: Optional[str] = None
allowed_workspaces: List[str] = []

SERENITY_CONFIG_PATH = os.path.join(workspace_dir, "serenity_config.json")
MEMORY_STORE_PATH = os.path.join(cache_dir, "long_term_memory.json")
SEMANTIC_VAULT_PATH = os.path.join(cache_dir, "semantic_vault.db")

inference_lock = asyncio.Lock()
direct_llama_lock = threading.RLock()
autoswap_timer_task: Optional[asyncio.Task] = None
active_models_list: List[str] = []
model_registry_initialized = False
model_registry_refresh_lock = asyncio.Lock()
MODEL_METADATA_CACHE: Dict[Tuple[str, float], Tuple[int, int, int]] = {}
custom_models_dirs: List[str] = []

orchestrator_logs: List[str] = []
independenttask_count: int = 0
file_edit_backups: Dict[str, Dict[str, Any]] = {}
sessions_history: Dict[str, List[Dict[str, str]]] = {}
active_mcp_roots: List[str] = []
server_paused = False
active_system_plan: Dict[str, Any] = {"focus": "None", "steps": []}
cached_gpu_memory: Optional[Dict[str, Any]] = None

raw_env_key: str = ""
LOCAL_API_KEY: str = ""

_TOKEN_QUERY_RE = re.compile(
    r'((?:[?&]|\b)(?:token|access_token|api_key|key)=)[^&\s"\']+',
    re.IGNORECASE,
)


def redact_tokens(text: str) -> str:
    """Redacts sensitive query-string tokens from log lines."""
    if not text:
        return ""
    return _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", text)


def get_attr(name: str, default: Any = None) -> Any:
    """Reads an attribute from the serenitydevserver facade if loaded, else local state."""
    facade = sys.modules.get("serenitydevserver")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return globals().get(name, default)


def set_attr(name: str, value: Any) -> None:
    """Updates an attribute on both local state and the serenitydevserver facade if loaded."""
    globals()[name] = value
    facade = sys.modules.get("serenitydevserver")
    if facade is not None:
        setattr(facade, name, value)


def log_message(msg: str) -> None:
    clean_msg = "".join(c for c in str(msg) if 32 <= ord(c) <= 126 or c in "\n\r\t")
    clean_msg = redact_tokens(clean_msg)
    sys.stdout.write(clean_msg + "\n")
    sys.stdout.flush()
    orchestrator_logs.append(clean_msg)
    if len(orchestrator_logs) > 60:
        orchestrator_logs.pop(0)


class LongTermMemoryManager:
    """Persistent Long-Term Memory Database maintained by agents and users."""

    _lock = threading.Lock()

    @classmethod
    def _store_path(cls) -> str:
        return get_attr("MEMORY_STORE_PATH", MEMORY_STORE_PATH)

    @classmethod
    def _load_data(cls) -> Dict[str, Any]:
        store_path = cls._store_path()
        with cls._lock:
            if not os.path.exists(store_path):
                return {}
            try:
                with open(store_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                log_message(f"[Memory Error] Failed to read long_term_memory.json: {e}")
                return {}

    @classmethod
    def _save_data(cls, data: Dict[str, Any]) -> None:
        store_path = cls._store_path()
        with cls._lock:
            try:
                os.makedirs(os.path.dirname(store_path), exist_ok=True)
                with open(store_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
            except Exception as e:
                log_message(f"[Memory Error] Failed to save long_term_memory.json: {e}")

    @classmethod
    def store(cls, key: str, category: str, content: str, source: str = "agent") -> Dict[str, Any]:
        import time

        data = cls._load_data()
        clean_key = str(key).strip().lower().replace(" ", "_")
        entry = {
            "key": clean_key,
            "category": str(category).strip().lower() if category else "general",
            "content": str(content).strip(),
            "source": source,
            "updated_at": time.time(),
            "created_at": data.get(clean_key, {}).get("created_at", time.time()),
        }
        data[clean_key] = entry
        cls._save_data(data)
        log_message(f"[Memory] Stored persistent memory '{clean_key}' under category '{entry['category']}'")
        return entry

    @classmethod
    def query(cls, query_text: str, category: Optional[str] = None) -> List[Dict[str, Any]]:
        data = cls._load_data()
        if not data:
            return []
        q_lower = (query_text or "").strip().lower()
        cat_lower = (category or "").strip().lower() if category else None
        results: List[Any] = []
        for k, v in data.items():
            if cat_lower and v.get("category") != cat_lower:
                continue
            if not q_lower:
                results.append(v)
            else:
                score = 0
                k_match = q_lower in k
                c_match = q_lower in v.get("content", "").lower()
                cat_match = q_lower in v.get("category", "").lower()
                if k_match:
                    score += 5
                if c_match:
                    score += 3
                if cat_match:
                    score += 2
                for word in q_lower.split():
                    if len(word) > 2:
                        if word in k:
                            score += 2
                        if word in v.get("content", "").lower():
                            score += 1
                if score > 0:
                    results.append((score, v))
        if q_lower:
            results.sort(key=lambda x: x[0], reverse=True)
            return [item[1] for item in results[:15]]
        return list(data.values())

    @classmethod
    def update(cls, key: str, content: str) -> Optional[Dict[str, Any]]:
        import time

        data = cls._load_data()
        clean_key = str(key).strip().lower().replace(" ", "_")
        if clean_key not in data:
            return None
        data[clean_key]["content"] = str(content).strip()
        data[clean_key]["updated_at"] = time.time()
        cls._save_data(data)
        log_message(f"[Memory] Updated memory '{clean_key}'")
        return data[clean_key]

    @classmethod
    def delete(cls, key: str) -> bool:
        data = cls._load_data()
        clean_key = str(key).strip().lower().replace(" ", "_")
        if clean_key in data:
            del data[clean_key]
            cls._save_data(data)
            log_message(f"[Memory] Deleted memory '{clean_key}'")
            return True
        return False

    @classmethod
    def purge_all(cls) -> int:
        data = cls._load_data()
        count = len(data)
        cls._save_data({})
        log_message(f"[Memory] Purged all {count} long-term memory entries.")
        return count

    @classmethod
    def get_all(cls) -> List[Dict[str, Any]]:
        data = cls._load_data()
        return sorted(list(data.values()), key=lambda x: x.get("updated_at", 0), reverse=True)

    @classmethod
    def get_context_summary(cls, max_items: int = 6) -> str:
        """Formats top long-term memory facts for agent system prompt context injection."""
        items = cls.get_all()[:max_items]
        if not items:
            return ""
        lines = ["[Long-Term Memory / Persistent Knowledge]"]
        for it in items:
            lines.append(f"- [{it.get('category', 'general').upper()}] {it.get('key')}: {it.get('content')}")
        return "\n".join(lines)


def _sync_config_to_facade() -> None:
    facade = sys.modules.get("serenitydevserver")
    if facade is None:
        return
    for name in (
        "cache_type_k",
        "cache_type_v",
        "gpu_layers_override",
        "CONTEXT_WINDOW",
        "auto_continue_enabled",
        "CURRENT_MODEL",
        "SUPERVISOR_LOW_MODEL",
        "SUPERVISOR_HIGH_MODEL",
        "ORCHESTRATOR_TURBO_MODEL",
        "SUPERVISOR_MODEL",
        "W1_MODEL",
        "W2_MODEL",
        "W3_MODEL",
        "W4_MODEL",
        "FIM_MODEL",
        "reasoning_strength",
        "limit_tier",
        "repeat_detection",
        "allow_fim_model_swap",
        "autonomy_level",
        "permission_level",
        "workflow_enabled",
        "approved_command_patterns",
        "post_edit_verify",
        "post_edit_verify_cmd",
        "dual_slot_enabled",
        "offline_mode",
        "dynamic_params_enabled",
        "llama_server_bin",
        "chat_template_dir",
        "allowed_workspaces",
    ):
        setattr(facade, name, globals()[name])


def load_server_config() -> None:
    """Loads saved server configuration from serenity_config.json on startup."""
    global cache_type_k, cache_type_v, gpu_layers_override, CONTEXT_WINDOW, auto_continue_enabled
    global CURRENT_MODEL, SUPERVISOR_LOW_MODEL, SUPERVISOR_HIGH_MODEL, ORCHESTRATOR_TURBO_MODEL
    global SUPERVISOR_MODEL, W1_MODEL, W2_MODEL, W3_MODEL, W4_MODEL, FIM_MODEL
    global reasoning_strength, limit_tier, repeat_detection, allow_fim_model_swap
    global autonomy_level, permission_level, workflow_enabled, approved_command_patterns
    global post_edit_verify, post_edit_verify_cmd, dual_slot_enabled
    global offline_mode, dynamic_params_enabled, override_tensors, extra_roles
    global llama_server_bin, chat_template_dir, allowed_workspaces

    cfg_path = get_attr("SERENITY_CONFIG_PATH", SERENITY_CONFIG_PATH)
    if not os.path.exists(cfg_path):
        return
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        cache_type_k = cfg.get("cache_type_k", "f16")
        cache_type_v = cfg.get("cache_type_v", "f16")
        gpu_layers_override = cfg.get("gpu_layers")
        CONTEXT_WINDOW = cfg.get("context_window", 16384)
        auto_continue_enabled = cfg.get("auto_continue", False)
        CURRENT_MODEL = cfg.get("current_model", SUPERVISOR_MODEL)
        reasoning_strength = cfg.get("reasoning_strength", "medium")
        limit_tier = cfg.get("limit_tier", "default")
        rd = str(cfg.get("repeat_detection", "lazy")).lower().strip()
        repeat_detection = rd if rd in ("hyper", "lazy", "off") else "lazy"
        allow_fim_model_swap = bool(cfg.get("allow_fim_model_swap", False))
        dual_slot_enabled = bool(cfg.get("dual_slot_enabled", True))
        workflow_enabled = bool(cfg.get("workflow_enabled", False))
        post_edit_verify = bool(cfg.get("post_edit_verify", True))
        post_edit_verify_cmd = str(cfg.get("post_edit_verify_cmd", "") or "").strip()
        pats = cfg.get("approved_command_patterns")
        if isinstance(pats, list):
            approved_command_patterns = [str(x).strip() for x in pats if str(x).strip()]
        permission_level, autonomy_level = sync_permission_autonomy(
            perm=cfg.get("permission_level"),
            autonomy=cfg.get("autonomy_level"),
        )
        offline_mode = bool(cfg.get("offline_mode", False))
        dynamic_params_enabled = bool(cfg.get("dynamic_params", True))
        ot_raw = cfg.get("override_tensors")
        if isinstance(ot_raw, list):
            override_tensors = [str(x).strip() for x in ot_raw if str(x).strip()]
        try:
            from serenity_core.security.network_guard import set_offline_mode
            set_offline_mode(offline_mode)
        except Exception:
            pass
        llama_server_bin = cfg.get("llama_server_bin", llama_server_bin)
        chat_template_dir = cfg.get("chat_template_dir", chat_template_dir)
        aw = cfg.get("allowed_workspaces")
        if isinstance(aw, list):
            allowed_workspaces = [str(p).strip() for p in aw if str(p).strip()]
        roles = cfg.get("roles", {})
        SUPERVISOR_LOW_MODEL = roles.get("supervisor_low", SUPERVISOR_LOW_MODEL)
        SUPERVISOR_HIGH_MODEL = roles.get("supervisor_high", SUPERVISOR_HIGH_MODEL)
        ORCHESTRATOR_TURBO_MODEL = roles.get("orchestrator_turbo", ORCHESTRATOR_TURBO_MODEL)
        SUPERVISOR_MODEL = cfg.get("current_model", SUPERVISOR_MODEL)
        W1_MODEL = roles.get("w1_reasoning", W1_MODEL)
        W2_MODEL = roles.get("w2_code", W2_MODEL)
        W3_MODEL = roles.get("w3_fast", W3_MODEL)
        W4_MODEL = roles.get("w4_specialized", W4_MODEL)
        FIM_MODEL = roles.get("fim", FIM_MODEL)
        known_roles = {
            "supervisor_low", "supervisor_high", "orchestrator_turbo",
            "w1_reasoning", "w2_code", "w3_fast", "w4_specialized", "fim",
        }
        extra_roles = {k: str(v) for k, v in roles.items() if k not in known_roles and isinstance(v, str)}
        _sync_config_to_facade()
    except Exception as e:
        print(f"[!] Failed to load serenity_config.json: {e}")


def save_server_config(force: bool = False) -> None:
    """Persists current server configuration atomically to serenity_config.json."""
    cfg_path = get_attr("SERENITY_CONFIG_PATH", SERENITY_CONFIG_PATH)
    roles_payload = dict(get_attr("extra_roles", extra_roles) or {})
    roles_payload.update({
        "supervisor_low": get_attr("SUPERVISOR_LOW_MODEL", SUPERVISOR_LOW_MODEL),
        "supervisor_high": get_attr("SUPERVISOR_HIGH_MODEL", SUPERVISOR_HIGH_MODEL),
        "orchestrator_turbo": get_attr("ORCHESTRATOR_TURBO_MODEL", ORCHESTRATOR_TURBO_MODEL),
        "w1_reasoning": get_attr("W1_MODEL", W1_MODEL),
        "w2_code": get_attr("W2_MODEL", W2_MODEL),
        "w3_fast": get_attr("W3_MODEL", W3_MODEL),
        "w4_specialized": get_attr("W4_MODEL", W4_MODEL),
        "fim": get_attr("FIM_MODEL", FIM_MODEL),
    })
    cfg = {
        "schema_version": "4.0.0",
        "cache_type_k": get_attr("cache_type_k", cache_type_k),
        "cache_type_v": get_attr("cache_type_v", cache_type_v),
        "gpu_layers": get_attr("gpu_layers_override", gpu_layers_override),
        "context_window": get_attr("CONTEXT_WINDOW", CONTEXT_WINDOW),
        "auto_continue": get_attr("auto_continue_enabled", auto_continue_enabled),
        "current_model": get_attr("CURRENT_MODEL", CURRENT_MODEL),
        "reasoning_strength": get_attr("reasoning_strength", reasoning_strength),
        "limit_tier": get_attr("limit_tier", limit_tier),
        "repeat_detection": get_attr("repeat_detection", repeat_detection),
        "allow_fim_model_swap": get_attr("allow_fim_model_swap", allow_fim_model_swap),
        "dual_slot_enabled": get_attr("dual_slot_enabled", dual_slot_enabled),
        "workflow_enabled": get_attr("workflow_enabled", workflow_enabled),
        "post_edit_verify": get_attr("post_edit_verify", post_edit_verify),
        "post_edit_verify_cmd": get_attr("post_edit_verify_cmd", post_edit_verify_cmd),
        "approved_command_patterns": get_attr("approved_command_patterns", approved_command_patterns),
        "permission_level": get_attr("permission_level", permission_level),
        "autonomy_level": get_attr("autonomy_level", autonomy_level),
        "offline_mode": get_attr("offline_mode", offline_mode),
        "dynamic_params": get_attr("dynamic_params_enabled", dynamic_params_enabled),
        "override_tensors": get_attr("override_tensors", override_tensors),
        "llama_server_bin": get_attr("llama_server_bin", llama_server_bin),
        "chat_template_dir": get_attr("chat_template_dir", chat_template_dir),
        "allowed_workspaces": get_attr("allowed_workspaces", allowed_workspaces),
        "roles": roles_payload,
    }
    safe_save_json(cfg, cfg_path)


import time

def safe_save_json(data: Dict[str, Any], path: str):
    """Saves JSON data atomically using a temporary file and a lock."""
    temp_path = path + ".tmp"
    lock_path = path + ".lock"
    
    try:
        # Atomic lock creation
        locked = False
        for _ in range(20):  # Try for 10 seconds
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                locked = True
                break
            except FileExistsError:
                time.sleep(0.5)
        
        if not locked:
            raise RuntimeError("Could not acquire lockfile after retries")

        try:
            # Atomic write using temp file and rename
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            
            os.replace(temp_path, path)
        finally:
            # Always release lock
            if os.path.exists(lock_path):
                try:
                    os.remove(lock_path)
                except OSError:
                    pass 
    except Exception as e:
        log_message(f"[Config Error] Failed to save {path} safely: {e}")
        if os.path.exists(temp_path):
            os.remove(temp_path)

