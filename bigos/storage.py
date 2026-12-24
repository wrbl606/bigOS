# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-storage: per-app private state and future fscrypt wiring (Level 7).

Every app's state is private under /var/lib/bigos/apps/<app_id>/ owned by the
dedicated app UID, mode 0700.  On devices with fscrypt enabled this helper
records the policy metadata and delegates unlocking to the passcode vault;
on QEMU it validates and prepares directories without requiring fscrypt.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from . import accounts, device, paths


class StorageError(RuntimeError):
    pass


def prepare_app_state(app_id: str, app_uid: int, root: str | Path = "/",
                      fscrypt: bool = False, key_source: str = "passcoded vault") -> Path:
    path = accounts.state_dir(app_id, root)
    path.mkdir(parents=True, exist_ok=True)
    # Pre-align for future fscrypt: private directory owned by the app UID.
    if os.geteuid() == 0:
        os.chown(path, app_uid, app_uid)
    os.chmod(path, 0o700)
    meta = path / ".bigos-state.json"
    if not meta.exists():
        tmp = path / ".bigos-state.tmp"
        tmp.write_text(json.dumps({
            "app_id": app_id, "uid": app_uid, "mode": "0700",
            "fscrypt": bool(fscrypt), "key_source": key_source if fscrypt else None,
        }, indent=2) + "\n")
        os.chmod(tmp, 0o600)
        tmp.replace(meta)
    return path


def load_device_storage(device_toml: str | Path) -> dict[str, Any]:
    dev = device.load_device(device_toml)
    return dev["storage"]


def fscrypt_command(action: str, path: str | Path) -> list[str]:
    if action == "setup":
        return ["fscrypt", "setup", "--verbose"]
    if action == "encrypt":
        return ["fscrypt", "encrypt", "--verbose", str(path)]
    if action == "unlock":
        return ["fscrypt", "unlock", "--verbose", str(path)]
    if action == "status":
        return ["fscrypt", "status", str(path)]
    raise ValueError(f"unknown fscrypt action {action!r}")


def unlock_app_state(storage_cfg: dict[str, Any], path: str | Path, dry_run: bool = False) -> dict[str, Any]:
    if not storage_cfg.get("fscrypt"):
        return {"encrypted": False, "action": "none", "path": str(path),
                "note": "fscrypt disabled on this device"}
    plan = {"encrypted": True, "path": str(path), "key_source": storage_cfg.get("fscrypt_key_source", "passcoded vault"),
            "command": fscrypt_command("unlock", path)}
    if not dry_run:
        res = subprocess.run(plan["command"], capture_output=True, text=True)
        plan["returncode"] = res.returncode
        if res.returncode != 0:
            raise StorageError(f"fscrypt unlock failed: {res.stderr.strip()}")
    return plan
