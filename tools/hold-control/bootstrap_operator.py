#!/usr/bin/env python3
"""Create initial credentials in Vault only. VSO creates the Kubernetes Secret."""
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile


def run(*args, data=None):
    result = subprocess.run(args, input=data, text=True, capture_output=True)
    if result.returncode:
        raise SystemExit("Command failed: " + args[0] + " (sensitive output suppressed)")
    return result.stdout


def main():
    if not os.environ.get("VAULT_ADDR"):
        raise SystemExit("Set VAULT_ADDR and a trusted VAULT_CACERT before running.")
    if os.environ.get("VAULT_SKIP_VERIFY", "").lower() in ("1", "true"):
        raise SystemExit("TLS verification must be enabled.")
    context = run("kubectl", "config", "current-context").strip()
    print("Target context:", context, "namespace: platform")
    print("Vault:", os.environ["VAULT_ADDR"])
    if input("Type the context name to confirm: ").strip() != context:
        raise SystemExit("Cancelled")
    # --ignore-not-found differentiates absence from authorization/network errors.
    existing = run("kubectl", "-n", "platform", "get", "secret", "hold-operator",
                   "--ignore-not-found", "-o", "name").strip()
    if existing:
        raise SystemExit("hold-operator already exists; use a reviewed adoption/rotation procedure.")
    run("vault", "token", "lookup", "-format=json")
    user = input("Operator username: ").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", user):
        raise SystemExit("Invalid username")
    password = getpass.getpass("Operator password (16+ characters): ")
    if len(password) < 16 or password != getpass.getpass("Repeat password: "):
        raise SystemExit("Password mismatch or too short")
    hashed = run("openssl", "passwd", "-apr1", "-stdin", data=password + "\n").strip()
    with tempfile.TemporaryDirectory(prefix="hold-operator-") as folder:
        root = Path(folder)
        root.chmod(0o700)
        payload = root / "values.json"
        payload.write_text(json.dumps({"backend-token": secrets.token_hex(32),
                                       "htpasswd": user + ":" + hashed + "\n"}))
        payload.chmod(0o600)
        # CAS 0 never replaces existing Vault credentials or adds a new version.
        run("vault", "kv", "put", "-cas=0", "devoops/onprem/platform/hold-operator",
            "@" + str(payload))
    print("Created Vault KV devoops/onprem/platform/hold-operator.")
    print("No credentials printed; no Kubernetes Secret created. Sync gpu-vault-hold-operator next.")


if __name__ == "__main__":
    main()
