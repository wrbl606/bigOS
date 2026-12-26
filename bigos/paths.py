# SPDX-License-Identifier: GPL-3.0-or-later
"""Repository and target paths used by bigOS tools."""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# Runtime locations on the device. Tests pass a temporary sysroot where useful.
PROFILE_FILE = "etc/bigos/profile"
ACCOUNTS_FILE = "etc/bigos/accounts.toml"
APPS_REGISTRY = "etc/bigos/apps.toml"
TRUSTED_KEYS_DIR = "etc/bigos/trusted-keys"
APP_BUNDLES = "usr/lib/bigos/apps"
APP_STATE = "var/lib/bigos/apps"
APP_FILES = "var/lib/bigos/app-files"
FIRSTBOOT_MARKER = "var/lib/bigos/provisioned"
FIRSTBOOT_SEED = "etc/bigos/firstboot.seed"


def under(root: str | Path | None, path: str) -> Path:
    return Path(root or "/") / path.lstrip("/")
