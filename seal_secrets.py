#!/usr/bin/env python3
"""
seal_secrets.py
SerenityDev Secret Sealer Utility
Encrypts a raw secret into a DPAPI-bound pqc_v2:... blob for .env
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def seal_secret(raw_text: str) -> str:
    """Encrypts raw secret into pqc_v2 format bound to the OS DPAPI master key."""
    from serenity_core.security.vault import SerenityKeyVault

    return SerenityKeyVault.encrypt(raw_text)


def unseal_secret(blob: str) -> str:
    """Decrypts a pqc_v2 (or legacy read-only pqc_v1) secret."""
    from serenity_core.security.vault import SerenityKeyVault

    return SerenityKeyVault.unlock(blob)

def update_env_file(sealed_key: str, env_path: str | None = None):
    """Updates or creates LOCAL_API_KEY in .env file."""
    if not env_path:
        data_dir = os.environ.get("SERENITY_DATA_DIR")
        if data_dir:
            env_path = os.path.join(os.path.abspath(data_dir), ".env")
        else:
            env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    os.makedirs(os.path.dirname(env_path), exist_ok=True)
    lines = []
    found = False
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("LOCAL_API_KEY=") or line.strip().startswith("LOCALAPI_KEY=") or line.strip().startswith("LOCALAPIKEY="):
                    lines.append(f"LOCAL_API_KEY={sealed_key}\n")
                    found = True
                else:
                    lines.append(line)
    if not found:
        lines.insert(0, f"LOCAL_API_KEY={sealed_key}\n")

    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    print(f"[+] Successfully written to {env_path}")

def main():
    print("--- SerenityDev Secret Sealer ---")
    auto_write = "--write-env" in sys.argv or "-w" in sys.argv
    args = [a for a in sys.argv[1:] if a not in ("--write-env", "-w")]

    if len(args) > 0:
        secret_to_hide = args[0].strip()
    else:
        secret_to_hide = input("Enter the secret string (API Key, etc.): ").strip()

    if not secret_to_hide:
        print("Error: Empty secret provided.")
        sys.exit(1)

    sealed = seal_secret(secret_to_hide)
    print("\nCopy this into your .env file:")
    print("-" * 40)
    print(f"LOCAL_API_KEY={sealed}")
    print("-" * 40 + "\n")

    if auto_write or input("Update .env file automatically? [Y/n]: ").strip().lower() in ("y", "yes", ""):
        update_env_file(sealed)

if __name__ == "__main__":
    main()

