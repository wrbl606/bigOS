# SPDX-License-Identifier: GPL-3.0-or-later
"""Build/runtime profile gating: dev rescue tools never ship in prod."""
from __future__ import annotations

import os
from pathlib import Path

DEV = "dev"
PROD = "prod"
PROFILES = (DEV, PROD)


def current_profile(root: str | Path = "/") -> str:
    """Return dev or prod. Environment overrides the image marker for tests."""
    env = os.environ.get("BIGOS_PROFILE", "").strip().lower()
    if env in PROFILES:
        return env
    marker = Path(root) / "etc/bigos/profile"
    try:
        value = marker.read_text().strip().lower()
    except OSError:
        value = ""
    return value if value in PROFILES else PROD


def is_dev(root: str | Path = "/") -> bool:
    return current_profile(root) == DEV


def require_dev(feature: str, root: str | Path = "/") -> None:
    if not is_dev(root):
        raise PermissionError(f"{feature} is disabled in the prod profile (set --profile=dev / BIGOS_PROFILE=dev)")
