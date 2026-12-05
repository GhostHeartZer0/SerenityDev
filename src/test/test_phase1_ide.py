"""Phase 1 regression tests: package.json schema, serenitydevserver facade, ide_build manifests, and VSCodium bundle."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

IDE_DIR = REPO_ROOT / "VSCodium-win32-x64-1.143.17232"


def test_package_json_commands_and_themes_valid():
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    commands = pkg["contributes"]["commands"]
    for cmd in commands:
        assert "configurationDefaults" not in cmd, f"Invalid nested configurationDefaults in {cmd.get('command')}"

    themes = pkg["contributes"]["themes"]
    assert len(themes) == 9
    for t in themes:
        assert (REPO_ROOT / t["path"]).is_file(), f"Missing theme file: {t['path']}"


def test_serenitydevserver_facade_exports():
    import serenitydevserver as srv

    for attr in (
        "app",
        "main",
        "LongTermMemoryManager",
        "SERENITY_CONFIG_PATH",
        "MEMORY_STORE_PATH",
        "resolve_model",
        "os",
        "subprocess",
        "signal",
    ):
        assert hasattr(srv, attr), f"Missing facade export: {attr}"
    assert callable(srv.main)


def test_ide_build_manifests_exist_and_valid():
    overlay_path = REPO_ROOT / "ide_build" / "serenityide_product_overlay.json"
    starter_path = REPO_ROOT / "ide_build" / "open_vsx_starter_pack.json"
    assert overlay_path.is_file()
    assert starter_path.is_file()

    overlay = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert overlay["product_overlay"]["nameShort"] == "SerenityIDE"
    assert overlay["product_overlay"]["telemetryLevel"] == "off"
    assert "open-vsx.org" in overlay["product_overlay"]["extensionsGallery"]["serviceUrl"]

    starter = json.loads(starter_path.read_text(encoding="utf-8"))
    ext_ids = {e["id"] for e in starter["extensions"]}
    for expected in (
        "detachhead.basedpyright",
        "charliermarsh.ruff",
        "llvm-vs-code-extensions.vscode-clangd",
        "jeanp413.open-remote-ssh",
        "rust-lang.rust-analyzer",
    ):
        assert expected in ext_ids


@pytest.mark.skipif(not IDE_DIR.is_dir(), reason="Local VSCodium-win32-x64-1.143.17232 directory not present")
def test_vscodium_serenityide_bootstrap_and_cli():
    product = json.loads((IDE_DIR / "resources" / "app" / "product.json").read_text(encoding="utf-8"))
    assert product["nameShort"] == "SerenityIDE"
    assert product["nameLong"] == "SerenityIDE"
    assert product["telemetryLevel"] == "off"
    assert "open-vsx.org" in product["extensionsGallery"]["serviceUrl"]
    assert product["configurationDefaults"]["workbench.colorTheme"] == "Serenity Apex"
    for forbidden in ("defaultChatAgent", "chatParticipantRegistry", "aiConfig", "tasConfig"):
        assert forbidden not in product
    for ext_id in product.get("extensionEnabledApiProposals", {}):
        assert not ext_id.startswith("GitHub.copilot")

    ext_root = IDE_DIR / "resources" / "app" / "extensions"
    serenity_ext = ext_root / "serenity-dev"
    assert (serenity_ext / "dist" / "extension.js").is_file()
    assert (serenity_ext / "serenitydevserver.py").is_file()
    assert (serenity_ext / "serenity_core" / "api" / "routes.py").is_file()

    theme_ext = ext_root / "theme-serenity"
    theme_pkg = json.loads((theme_ext / "package.json").read_text(encoding="utf-8"))
    assert len(theme_pkg["contributes"]["themes"]) == 9

    leaked = [
        p
        for p in ext_root.rglob("*")
        if p.is_file() and (p.name == ".env" or p.suffix.lower() in {".key", ".pem", ".crt", ".log"})
    ]
    assert not leaked, f"Sensitive files leaked into built-in extensions: {leaked}"

    cli_cmd = IDE_DIR / "bin" / "serenityide.cmd"
    assert cli_cmd.is_file()
    res = subprocess.run([str(cli_cmd), "--version"], capture_output=True, text=True, timeout=15)
    assert res.returncode == 0
    assert "1.143.17232" in res.stdout
    assert "x64" in res.stdout
