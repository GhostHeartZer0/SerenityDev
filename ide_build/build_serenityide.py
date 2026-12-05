"""Reproducible SerenityIDE Phase 1 bootstrap: VSCodium product.json scrub, themes, and native extension bundling."""

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

VSCODIUM_VERSION = "1.143.17232"
VSCODIUM_COMMIT = "c072cf642cbbadabefa22f39c58cc902a8b7427f"

REPO_ROOT = Path(__file__).resolve().parent.parent
IDE_BUILD_DIR = Path(__file__).resolve().parent
DEFAULT_IDE_DIR = REPO_ROOT / f"VSCodium-win32-x64-{VSCODIUM_VERSION}"

STARTER_PACK_EXTENSIONS = [
    "detachhead.basedpyright",
    "charliermarsh.ruff",
    "llvm-vs-code-extensions.vscode-clangd",
    "jeanp413.open-remote-ssh",
    "rust-lang.rust-analyzer",
]

SERENITY_THEMES = [
    {"id": "serenity-apex", "label": "Serenity Apex", "file": "serenity-apex-color-theme.json"},
    {"id": "serenity-obsidian-dark", "label": "Serenity Obsidian Dark", "file": "serenity-obsidian-dark-color-theme.json"},
    {"id": "serenity-crystal-cavern", "label": "Serenity Crystal Cavern", "file": "serenity-crystal-cavern-color-theme.json"},
    {"id": "serenity-matrix", "label": "Serenity Matrix", "file": "serenity-matrix-color-theme.json"},
    {"id": "serenity-cecilia", "label": "Serenity Cecilia", "file": "serenity-cecilia-color-theme.json"},
    {"id": "serenity-goth", "label": "Serenity Goth", "file": "serenity-goth-color-theme.json"},
    {"id": "serenity-natural", "label": "Serenity Natural", "file": "serenity-natural-color-theme.json"},
    {"id": "serenity-persona", "label": "Serenity Persona", "file": "serenity-persona-color-theme.json"},
    {"id": "serenity-yellow-blacket", "label": "Serenity Yellow Blacket", "file": "serenity-yellow-blacket-color-theme.json"},
]

COPILOT_AND_TELEMETRY_KEYS = (
    "defaultChatAgent",
    "chatParticipantRegistry",
    "aiConfig",
    "tasConfig",
    "chatWelcomeView",
)

PROPOSAL_STRIP_PREFIXES = (
    "GitHub.copilot",
    "ms-toolsai.vscode-ai",
    "Microsoft.foundry",
    "FoundryLocal.",
    "ms-windows-ai-studio.",
)

EXCLUDED_DIR_NAMES = {"__pycache__", ".git", ".pytest_cache", ".venv", ".serenity_cache", "node_modules"}
EXCLUDED_FILE_SUFFIXES = (".pyc", ".pyo", ".key", ".pem", ".crt", ".log")
EXCLUDED_FILE_NAMES = {".env"}


def build_product_overlay() -> Dict[str, Any]:
    """Return the deterministic SerenityIDE product.json overlay."""
    return {
        "nameShort": "SerenityIDE",
        "nameLong": "SerenityIDE",
        "applicationName": "serenityide",
        "dataFolderName": ".serenityide-data",
        "sharedDataFolderName": ".serenityide-shared",
        "win32DirName": "SerenityIDE",
        "win32NameVersion": "SerenityIDE",
        "win32AppUserModelId": "SerenityIDE.SerenityIDE",
        "win32MutexName": "serenityide",
        "win32ShellNameShort": "SerenityIDE",
        "urlProtocol": "serenityide",
        "darwinBundleIdentifier": "com.serenityide",
        "linuxIconName": "serenityide",
        "telemetryLevel": "off",
        "enableTelemetry": False,
        "extensionsGallery": {
            "serviceUrl": "https://open-vsx.org/vscode/gallery",
            "itemUrl": "https://open-vsx.org/vscode/item",
            "latestUrlTemplate": "https://open-vsx.org/vscode/gallery/{publisher}/{name}/latest",
            "controlUrl": "https://raw.githubusercontent.com/EclipseFdn/publish-extensions/refs/heads/master/extension-control/extensions.json",
        },
        "configurationDefaults": {
            "workbench.colorTheme": "Serenity Apex",
            "telemetry.telemetryLevel": "off",
            "telemetry.enableCrashReporter": False,
            "update.mode": "none",
        },
        "starterPackExtensions": list(STARTER_PACK_EXTENSIONS),
        "onboardingThemes": [
            {
                "id": t["id"],
                "label": t["label"],
                "themeId": t["label"],
                "type": "dark",
            }
            for t in SERENITY_THEMES
        ],
    }


def export_build_manifests() -> None:
    """Write reproducible VSCodium overlay and Open VSX starter pack manifests."""
    IDE_BUILD_DIR.mkdir(parents=True, exist_ok=True)
    overlay = {
        "vscodium_version": VSCODIUM_VERSION,
        "commit": VSCODIUM_COMMIT,
        "strip_keys": list(COPILOT_AND_TELEMETRY_KEYS),
        "strip_proposal_prefixes": list(PROPOSAL_STRIP_PREFIXES),
        "product_overlay": build_product_overlay(),
    }
    (IDE_BUILD_DIR / "serenityide_product_overlay.json").write_text(
        json.dumps(overlay, indent=2) + "\n", encoding="utf-8"
    )
    starter = {
        "gallery": "https://open-vsx.org",
        "extensions": [
            {"id": ext_id, "role": "default_starter_pack"} for ext_id in STARTER_PACK_EXTENSIONS
        ],
    }
    (IDE_BUILD_DIR / "open_vsx_starter_pack.json").write_text(
        json.dumps(starter, indent=2) + "\n", encoding="utf-8"
    )


def _ignore_copy_filter(_src: str, names: List[str]) -> List[str]:
    ignored: List[str] = []
    for name in names:
        if name in EXCLUDED_DIR_NAMES or name in EXCLUDED_FILE_NAMES:
            ignored.append(name)
        elif any(name.lower().endswith(ext) for ext in EXCLUDED_FILE_SUFFIXES):
            ignored.append(name)
    return ignored


def run_npm_package() -> None:
    """Compile and bundle dist/extension.js via npm run package."""
    npm_cmd = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm_cmd:
        raise FileNotFoundError("'npm' was not found on PATH.")
    subprocess.run([npm_cmd, "run", "package"], cwd=str(REPO_ROOT), check=True)


def bundle_serenity_extension(dest_dir: Path) -> None:
    """Bundle SerenityDev extension + SerenityCore Python backend into dest_dir."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    for fname in ("package.json", "serenity_icon.png", "LICENSE.md", "README.md", "serenitydevserver.py", "startup.py", "seal_secrets.py"):
        src_file = REPO_ROOT / fname
        if src_file.is_file():
            shutil.copy2(src_file, dest_dir / fname)

    dist_src = REPO_ROOT / "dist" / "extension.js"
    if not dist_src.is_file():
        raise FileNotFoundError(f"Missing compiled extension bundle: {dist_src}")
    (dest_dir / "dist").mkdir(parents=True, exist_ok=True)
    shutil.copy2(dist_src, dest_dir / "dist" / "extension.js")

    themes_dest = dest_dir / "themes"
    themes_dest.mkdir(parents=True, exist_ok=True)
    for t in SERENITY_THEMES:
        src_theme = REPO_ROOT / "themes" / t["file"]
        if src_theme.is_file():
            shutil.copy2(src_theme, themes_dest / t["file"])

    shutil.copytree(
        REPO_ROOT / "serenity_core",
        dest_dir / "serenity_core",
        ignore=_ignore_copy_filter,
    )


def bundle_theme_extension(dest_dir: Path) -> None:
    """Bundle standalone theme-serenity built-in extension into dest_dir."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    themes_dest = dest_dir / "themes"
    themes_dest.mkdir(parents=True, exist_ok=True)

    contributed = []
    for t in SERENITY_THEMES:
        src_theme = REPO_ROOT / "themes" / t["file"]
        if src_theme.is_file():
            shutil.copy2(src_theme, themes_dest / t["file"])
            contributed.append(
                {"label": t["label"], "uiTheme": "vs-dark", "path": f"./themes/{t['file']}"}
            )

    pkg = {
        "name": "theme-serenity",
        "displayName": "Serenity Themes",
        "description": "Built-in dark themes ported from SerenityPC",
        "version": "1.7.3",
        "publisher": "GhostHeartZer0",
        "engines": {"vscode": "^1.107.0"},
        "categories": ["Themes"],
        "contributes": {"themes": contributed},
    }
    (dest_dir / "package.json").write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")


def patch_product_json(ide_dir: Path) -> None:
    """Scrub Copilot/telemetry, apply SerenityIDE branding, and recompute out/ checksums."""
    app_dir = ide_dir / "resources" / "app"
    product_path = app_dir / "product.json"
    if not product_path.is_file():
        raise FileNotFoundError(f"Missing product.json at {product_path}")

    bak_path = app_dir / "product.json.bak"
    if not bak_path.exists():
        shutil.copy2(product_path, bak_path)

    product = json.loads(product_path.read_text(encoding="utf-8"))
    for key in COPILOT_AND_TELEMETRY_KEYS:
        product.pop(key, None)

    proposals = product.get("extensionEnabledApiProposals")
    if isinstance(proposals, dict):
        for ext_id in list(proposals.keys()):
            if any(ext_id.startswith(prefix) for prefix in PROPOSAL_STRIP_PREFIXES):
                del proposals[ext_id]

    product.update(build_product_overlay())

    checksums = product.get("checksums")
    out_dir = app_dir / "out"
    if isinstance(checksums, dict) and out_dir.is_dir():
        for rel_path in list(checksums.keys()):
            target = out_dir / rel_path
            if target.is_file():
                digest = hashlib.sha256(target.read_bytes()).digest()
                checksums[rel_path] = base64.b64encode(digest).decode("ascii").rstrip("=")

    product_path.write_text(json.dumps(product, indent=2) + "\n", encoding="utf-8")


def install_electron_sidecar_entry(ide_dir: Path) -> None:
    """Install serenity-main.js ESM wrapper and wire resources/app/package.json main."""
    app_dir = ide_dir / "resources" / "app"
    out_dir = app_dir / "out"
    src_main = IDE_BUILD_DIR / "serenity_main.mjs"
    if not src_main.is_file() or not out_dir.is_dir():
        return

    shutil.copy2(src_main, out_dir / "serenity-main.js")

    pkg_path = app_dir / "package.json"
    if pkg_path.is_file():
        bak_path = app_dir / "package.json.bak"
        if not bak_path.exists():
            shutil.copy2(pkg_path, bak_path)
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        pkg["main"] = "./out/serenity-main.js"
        pkg_path.write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")


def create_launchers(ide_dir: Path) -> None:
    """Create SerenityIDE CLI and GUI launchers inside ide_dir."""
    bin_dir = ide_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    venv_py = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    py_line = f'if not defined SERENITY_PYTHON_PATH if exist "{venv_py}" set "SERENITY_PYTHON_PATH={venv_py}"\r\n'

    cmd_cli = (
        "@echo off\r\n"
        "setlocal\r\n"
        "set VSCODE_DEV=\r\n"
        "set ELECTRON_RUN_AS_NODE=1\r\n"
        + py_line
        + '"%~dp0..\\VSCodium.exe" "%~dp0..\\resources\\app\\out\\cli.js" %*\r\n'
        "IF %ERRORLEVEL% NEQ 0 EXIT /b %ERRORLEVEL%\r\n"
        "endlocal\r\n"
    )
    (bin_dir / "serenityide.cmd").write_text(cmd_cli, encoding="utf-8")

    sh_cli = (
        "#!/usr/bin/env sh\n"
        'DIR="$(cd "$(dirname "$0")/.." && pwd)"\n'
        'VSCODE_DEV= ELECTRON_RUN_AS_NODE=1 exec "$DIR/VSCodium.exe" "$DIR/resources/app/out/cli.js" "$@"\n'
    )
    (bin_dir / "serenityide").write_text(sh_cli, encoding="utf-8")

    gui_cmd = (
        "@echo off\r\n"
        "setlocal\r\n"
        + py_line
        + 'if not defined SERENITY_DATA_DIR set "SERENITY_DATA_DIR=%~dp0data\\serenity_cache"\r\n'
        + 'start "" "%~dp0VSCodium.exe" %*\r\n'
        "endlocal\r\n"
    )
    (ide_dir / "SerenityIDE.cmd").write_text(gui_cmd, encoding="utf-8")


def install_starter_pack(ide_dir: Path) -> None:
    """Optionally install Open VSX starter pack extensions via serenityide CLI."""
    cli = ide_dir / "bin" / ("serenityide.cmd" if os.name == "nt" else "serenityide")
    if not cli.is_file():
        print(f"[SerenityIDE] CLI launcher not found at {cli}; skipping starter pack install.")
        return
    for ext_id in STARTER_PACK_EXTENSIONS:
        print(f"[SerenityIDE] Installing starter pack extension: {ext_id}")
        subprocess.run([str(cli), "--install-extension", ext_id], check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build & bootstrap SerenityIDE from VSCodium.")
    parser.add_argument("--ide-dir", default=str(DEFAULT_IDE_DIR), help="Path to extracted VSCodium directory")
    parser.add_argument("--skip-npm-package", action="store_true", help="Skip running npm run package")
    parser.add_argument("--install-starter-pack", action="store_true", help="Install Open VSX starter pack extensions")
    args = parser.parse_args()

    export_build_manifests()
    if not args.skip_npm_package:
        run_npm_package()

    bundle_serenity_extension(REPO_ROOT / "extensions" / "serenity-dev")

    ide_dir = Path(args.ide_dir).resolve()
    if ide_dir.is_dir() and (ide_dir / "resources" / "app" / "product.json").is_file():
        quickstart = ide_dir / "vsc-extension-quickstart.md"
        if quickstart.is_file():
            quickstart.unlink()
        install_electron_sidecar_entry(ide_dir)
        patch_product_json(ide_dir)
        ext_root = ide_dir / "resources" / "app" / "extensions"
        bundle_serenity_extension(ext_root / "serenity-dev")
        bundle_theme_extension(ext_root / "theme-serenity")
        create_launchers(ide_dir)
        if args.install_starter_pack:
            install_starter_pack(ide_dir)
        print(f"[SerenityIDE] Bootstrapped IDE at: {ide_dir}")
    else:
        print(f"[SerenityIDE] IDE dir not found ({ide_dir}); exported manifests and extensions/serenity-dev only.")


if __name__ == "__main__":
    main()
