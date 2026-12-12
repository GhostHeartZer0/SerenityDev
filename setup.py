#!/usr/bin/env python3
"""
setup.py
Installer and package configuration script for SerenityDev.

Usage:
    python setup.py                # Full setup: .venv + pip + .env + npm install/compile + inference check
    python setup.py --yes          # Non-interactive (no prompts)
    python setup.py --no-venv      # Use the current interpreter; skip .venv bootstrap
    python setup.py install        # Standard setuptools installation
    pip install -e .               # Development mode installation

NOTE: this file must stay stdlib-only at import time. On Python 3.12+ fresh
venvs, setuptools is NOT preinstalled, so `from setuptools import setup` must
live inside the setuptools-command branch (see __main__ below).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
IS_WIN = os.name == "nt"
VERSION = "1.8.5"  # kept in sync with CHANGELOG.md (build_extension.py auto-syncs package.json from it)


def read_requirements():
    """Reads dependencies from requirements.txt (fallback mirrors it)."""
    reqs_path = ROOT / "requirements.txt"
    if reqs_path.exists():
        with open(reqs_path, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip() and not line.startswith("#")]
    return [
        "fastapi>=0.100.0",
        "uvicorn[standard]>=0.20.0",
        "pydantic>=2.0.0",
        "httpx>=0.24.0",
        "cryptography>=49.0.0",
        "python-dotenv>=1.0.0",
        "starlette>=0.27.0",
        "nvidia-ml-py>=13.0.0",
        "psutil>=5.9.0",
        "tree-sitter>=0.23.0",
        "tree-sitter-python>=0.23.0",
    ]


def venv_python(venv_dir: Path) -> Path:
    if IS_WIN:
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def in_venv() -> bool:
    return sys.prefix != sys.base_prefix


def ensure_venv(no_venv: bool) -> int:
    """Create .venv when needed and re-exec this script inside it (startup.py auto-detects it)."""
    if no_venv or in_venv():
        return 0
    if not VENV_DIR.exists():
        print(f"[+] Creating virtual environment: {VENV_DIR}")
        rc = subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)]).returncode
        if rc != 0:
            print(f"[!] Failed to create virtual environment (exit {rc}).")
            return rc
    py = venv_python(VENV_DIR)
    if not py.exists():
        print(f"[!] Virtual environment python not found at {py}. Delete .venv and retry.")
        return 1
    env = dict(os.environ)
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    fwd = [a for a in sys.argv[1:] if a != "--_in_venv"]
    print(f"[+] Re-running setup inside {VENV_DIR} ...")
    return subprocess.run([str(py), str(ROOT / "setup.py"), *fwd, "--_in_venv"], env=env).returncode


def setup_environment() -> bool:
    """Installer runner: Python requirements, .env template, frontend build, inference readiness."""
    print("=" * 60)
    print("           SerenityDev Setup & Dependency Installer           ")
    print("=" * 60)

    # 1. Check Python version
    py_ver = sys.version_info
    print(f"[+] Python Version: {py_ver.major}.{py_ver.minor}.{py_ver.micro}")
    if py_ver < (3, 9):
        print("[!] Warning: SerenityDev is recommended for Python 3.9+.")

    # 2. Upgrade pip and install requirements
    print("\n[1/4] Installing Python dependencies via pip...")
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "pip", "wheel"], check=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")], check=True)
        print("[OK] Python dependencies installed successfully.")
    except subprocess.CalledProcessError as e:
        print(f"[!] Error installing dependencies: {e}")
        return False

    # 3. Check / Create .env template
    print("\n[2/4] Checking environment configuration (.env)...")
    env_file = ROOT / ".env"
    if not env_file.exists():
        print("[!] .env file not found. Creating template .env file...")
        try:
            env_file.write_text(
                "# SerenityDev Environment Configuration\n"
                "# LOCAL_API_KEY must be a PQC v2 hardware-bound key: seal it with\n"
                "#   python seal_secrets.py \"your_raw_api_key\"\n"
                "# and paste the result below (format: pqc_v2:...)\n"
                "# LOCAL_API_KEY=pqc_v2:...\n"
                "# SERENITY_PORT=8002\n"
                "# SERENITY_MCP_TOKEN=\n",
                encoding="utf-8",
            )
            print("[OK] Created template .env file.")
        except Exception as e:
            print(f"[!] Could not create .env file: {e}")
    else:
        print("[OK] .env file already exists.")

    # 4. Node.js / VS Code extension build (install deps AND compile dist/extension.js)
    print("\n[3/4] Checking Node.js / Extension dependencies...")
    npm = shutil.which("npm")
    if npm and (ROOT / "package.json").exists():
        try:
            ver = subprocess.run([npm, "--version"], capture_output=True, text=True, cwd=str(ROOT))
            print(f"[+] Found npm (v{ver.stdout.strip()})")
            print("[*] Running 'npm install' for VS Code extension dependencies...")
            subprocess.run([npm, "install"], check=True, cwd=str(ROOT))
            print("[*] Running 'npm run compile' (check-types + lint + esbuild)...")
            subprocess.run([npm, "run", "compile"], check=True, cwd=str(ROOT))
            print("[OK] Extension dependencies installed and dist/extension.js built.")
        except subprocess.CalledProcessError as e:
            print(f"[!] npm step failed (exit {e.returncode}). Extension build may be incomplete.")
    else:
        print("[!] npm not found in system PATH. Skipping extension npm dependencies.")

    # 5. Inference readiness (llama-server binary or llama_cpp python module)
    print("\n[4/4] Checking inference backend readiness...")
    llama_server = shutil.which("llama-server")
    module_ok = False
    try:
        module_ok = subprocess.run(
            [sys.executable, "-c", "import llama_cpp"],
            capture_output=True, timeout=120,
        ).returncode == 0
    except Exception:
        pass
    if llama_server or module_ok:
        print(f"[OK] Inference backend available (llama-server: {'yes' if llama_server else 'no'}, "
              f"llama_cpp module: {'yes' if module_ok else 'no'}).")
    else:
        print("[!] No inference backend found. The server will start (/health responds) but every")
        print("    completion will fail until you either:")
        print("      a) place llama-server (llama.cpp build) on your PATH, or")
        print("      b) pip install llama-cpp-python  (Serenity-patched build recommended), or")
        print("      c) copy SerenityPC's engine wheel and run its setup.py.")
        print("    Then drop a .gguf model into ./models/ and select it in settings.")

    print("\n" + "=" * 60)
    print(" Setup Complete! You can now start the server using:")
    print("   python serenitydevserver.py")
    print("   OR")
    print("   python start_native_mcp.py")
    print("=" * 60)
    return True


# Standard setuptools configuration (stdlib-only at module level; setuptools
# is imported lazily in __main__ because Py 3.12+ venvs lack it preinstalled)
setup_args: dict[str, Any] = dict(
    name="SerenityDev",
    version=VERSION,
    description="Local Python Agent interface running on llama.cpp with llama-server backend",
    author="GhostHeartZer0",
    py_modules=[
        "serenitydevserver",
        "startup",
        "start_native_mcp",
        "config_guard",
        "encrypt_key",
        "seal_secrets",
        "build_extension",
    ],
    install_requires=read_requirements(),
    python_requires=">=3.9",
    extras_require={
        "dev": ["pytest>=7.0.0", "pytest-asyncio>=0.21.0"],
    },
)


def main(argv) -> int:
    no_venv = "--no-venv" in argv
    if "--_in_venv" not in argv:
        rc = ensure_venv(no_venv)
        if rc != 0:
            return rc
        return 0  # re-exec child performs the real work
    return 0 if setup_environment() else 1


if __name__ == "__main__":
    setuptools_commands = {"install", "develop", "sdist", "bdist", "bdist_wheel", "egg_info", "--help", "-h", "build"}
    if len(sys.argv) > 1 and any(cmd in sys.argv for cmd in setuptools_commands):
        from setuptools import setup, find_packages  # lazy: not preinstalled in Py 3.12+ venvs
        setup_args["packages"] = find_packages(include=["serenity_core", "serenity_core.*"])
        setup(**setup_args)
    else:
        sys.exit(main(sys.argv[1:]))