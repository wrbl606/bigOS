# SPDX-License-Identifier: GPL-3.0-or-later
"""Device contract loader / validator (devices/<id>/device.toml).

Hardware quirks belong in the device layer and are exposed as capability slots;
core components consume these slots instead of probing S9 paths.
"""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from . import paths

REQUIRED_SECTIONS = ("device", "kernel", "boot", "display", "power", "audio", "storage", "ial", "android")
BACKLIGHT_MODES = {"sysfs", "compositor-quad"}
TONE_MODES = {"gamma", "shader"}
SUSPEND_MODES = {"c2-idle", "s2idle", "mem"}


class DeviceError(ValueError):
    pass


def device_path(codename: str, repo_root: str | Path | None = None) -> Path:
    base = Path(repo_root) if repo_root else paths.REPO
    return base / "devices" / codename / "device.toml"


def load_device(path_or_codename: str | Path, repo_root: str | Path | None = None) -> dict[str, Any]:
    path = Path(path_or_codename)
    if not path.exists() and "/" not in str(path_or_codename):
        path = device_path(str(path_or_codename), repo_root)
    with open(path, "rb") as stream:
        data = tomllib.load(stream)
    validate_device(data)
    data["_path"] = str(path)
    data["_dir"] = str(path.parent)
    # devices/<codename>/device.toml -> repository root (three levels up).
    resolved = path.resolve()
    root = repo_root if repo_root else (resolved.parents[2] if len(resolved.parents) >= 3 else resolved.parent)
    data["_root"] = str(root)
    return data


def validate_device(data: dict[str, Any]) -> None:
    for key in REQUIRED_SECTIONS:
        if key not in data:
            raise DeviceError(f"missing section [{key}]")
    dev = data["device"]
    for field in ("codename", "name", "arch", "status", "origin"):
        if not dev.get(field):
            raise DeviceError(f"[device].{field} is required")
    display = data["display"]
    if display.get("backlight_mode") not in BACKLIGHT_MODES:
        raise DeviceError("[display].backlight_mode must be sysfs or compositor-quad")
    if display.get("color_tone_mode") not in TONE_MODES:
        raise DeviceError("[display].color_tone_mode must be gamma or shader")
    power = data["power"]
    if power.get("suspend_mode") not in SUSPEND_MODES:
        raise DeviceError("[power].suspend_mode must be c2-idle, s2idle or mem")
    for field in ("has_persistent_rtc", "hotplug_requires_helper"):
        if not isinstance(power.get(field), bool):
            raise DeviceError(f"[power].{field} must be a boolean")
    audio = data["audio"]
    if not isinstance(audio.get("max_safe_gain_db"), (int, float)):
        raise DeviceError("[audio].max_safe_gain_db must be a number")
    if not audio.get("jack_detect_mode"):
        raise DeviceError("[audio].jack_detect_mode is required")
    storage = data["storage"]
    if not isinstance(storage.get("fscrypt"), bool):
        raise DeviceError("[storage].fscrypt must be a boolean")
    if not storage.get("security_tier"):
        raise DeviceError("[storage].security_tier is required")
    vendor = data.get("vendor", {})
    if vendor.get("template") != "bigos-vendor-daemon@.service":
        raise DeviceError("[vendor].template must be bigos-vendor-daemon@.service")
    ial = data["ial"]
    if not isinstance(ial, dict) or "Display1" not in ial or "Power1" not in ial:
        raise DeviceError("[ial] must describe at least Device1's required Display1/Power1")


def load_quirks_env(path: str | Path) -> dict[str, str]:
    """Parse a device graphics-quirks.env without executing shell."""
    result: dict[str, str] = {}
    for raw in Path(path).read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, sep, value = line.partition("=")
        if not sep or not key.replace("_", "").isalnum():
            raise DeviceError(f"invalid quirk env line: {raw!r}")
        result[key.strip()] = value.strip().strip('"\'')
    return result


def graphics_quirks(device: dict[str, Any]) -> dict[str, str]:
    rel = device.get("graphics", {}).get("quirks_env")
    if not rel:
        return {}
    path = Path(device.get("_dir", "")) / rel
    return load_quirks_env(path)


def device_ref_path(device: dict[str, Any], rel: str) -> Path:
    """Resolve a path from device.toml relative to the device directory."""
    path = Path(rel)
    if path.is_absolute():
        return path
    return Path(device.get("_dir", ".")) / path


def kernel_patch_queue(device: dict[str, Any]) -> list[str]:
    """Return the active kernel patch queue in application order.

    New layout: [kernel].patches points at a directory of ordered
    NNNN-name.patch files. Legacy layout: [kernel].patches_queue names a
    text file, or [kernel.patches].queue lists entries directly. The returned
    entries are repository-relative when possible so callers can open them
    from the checkout root.
    """
    kernel = device.get("kernel", {})
    root = Path(device.get("_root", "."))
    patches_cfg = kernel.get("patches")
    rel = patches_cfg if isinstance(patches_cfg, str) else None
    if rel:
        path = device_ref_path(device, rel)
        if path.is_dir():
            files = sorted(p for p in path.iterdir() if p.is_file() and p.suffix == ".patch")
            result = []
            for p in files:
                try:
                    result.append(str(p.resolve().relative_to(root.resolve())))
                except ValueError:
                    result.append(str(p))
            return result
        if path.is_file():
            lines = [line.strip() for line in path.read_text().splitlines()
                     if line.strip() and not line.lstrip().startswith("#")]
            return lines
    legacy = kernel.get("patches_queue")
    if legacy:
        path = device_ref_path(device, legacy)
        out = []
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(line)
        return out
    if isinstance(patches_cfg, dict):
        return list(patches_cfg.get("queue", []))
    return []


def load_driver_guards(device: dict[str, Any], repo_root: str | Path | None = None) -> dict[str, Any] | None:
    rel = device.get("hwguard", {}).get("driver_guards")
    if not rel:
        return None
    path = Path(rel)
    if not path.is_absolute():
        path = Path(device.get("_dir", ".")) / rel
    with open(path, "rb") as stream:
        data = tomllib.load(stream)
    validate_driver_guards(data)
    data["_path"] = str(path)
    return data


def validate_driver_guards(data: dict[str, Any]) -> None:
    policy = data.get("policy", {})
    if policy.get("never_rmmod") is not True:
        raise DeviceError("[policy].never_rmmod must be true")
    guards = data.get("guards", {})
    if not guards:
        raise DeviceError("driver-guards.toml needs at least one [guards.*]")
    for name, guard in guards.items():
        if not guard.get("mark") or not guard.get("module"):
            raise DeviceError(f"guard {name!r} needs mark and module")
