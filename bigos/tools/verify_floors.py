#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Static + image checks for CVE package floors and PipeWire config invariants."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

ROOT = Path(__file__).resolve().parents[2]
FLOORS = ROOT / "packaging" / "floors.toml"
COMMON_PACKAGES = ROOT / "os" / "packages" / "common"

from bigos.version import vercmp



class GateError(RuntimeError):
    pass


def package_list(path: Path = COMMON_PACKAGES) -> list[str]:
    names = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        names.extend(line.split())
    return names


def load_floors(path: Path = FLOORS) -> dict:
    return tomllib.loads(path.read_text())


def check_static(repo: Path = ROOT) -> list[str]:
    errors: list[str] = []
    floors_path = repo / "packaging" / "floors.toml"
    if not floors_path.exists():
        return ["packaging/floors.toml is missing"]
    floors = tomllib.loads(floors_path.read_text())
    pkgs = set(package_list(repo / "os" / "packages" / "common"))
    required = {
        "xdg-dbus-proxy": "0.1.9",
        "xdg-desktop-portal": "1.22.1",
        "pipewire": "1.6.6",
        "wlroots0.20": "0.20.0",
        "bubblewrap": "0.8.0",
    }
    declared = floors.get("packages", {})
    for name, minimum in required.items():
        if name not in declared:
            errors.append(f"floors.toml: missing floor entry for {name}")
        elif vercmp(str(declared[name]), minimum) < 0:
            errors.append(f"floors.toml: {name} floor {declared[name]} below required {minimum}")
        if name not in pkgs:
            errors.append(f"os/packages/common: missing required package {name}")
    # wlroots must stay on the 0.20.x series (API-breaking across minors).
    wl = str(declared.get("wlroots0.20", ""))
    if not wl.startswith("0.20."):
        errors.append(f"floors.toml: wlroots0.20 must be pinned to 0.20.x (got {wl!r})")
    config = floors.get("config", {})
    if config.get("pulse_allow_module_loading") is not False:
        errors.append("floors.toml: pulse_allow_module_loading must be false")
    if config.get("sandbox_mount_pulse_socket") is not False:
        errors.append("floors.toml: sandbox_mount_pulse_socket must be false")
    pulse_conf = repo / "rootfs/overlay/etc/pipewire/pipewire-pulse.conf.d/10-bigos-no-modules.conf"
    if not pulse_conf.exists():
        errors.append("missing pipewire-pulse config disabling module loading")
    elif "pulse.allow-module-loading = false" not in pulse_conf.read_text():
        errors.append("pipewire-pulse config does not disable pulse.allow-module-loading")
    # No PulseAudio compat socket may be referenced as a bind/mount target.
    sandbox = repo / "bigos" / "sandbox.py"
    if not sandbox.exists():
        errors.append("bigos/sandbox.py is missing")
    else:
        text = sandbox.read_text()
        for needle in ('"pulse/native"', "'pulse/native'", "PULSE_SERVER"):
            if needle in text:
                errors.append(f"bigos/sandbox.py references forbidden PulseAudio compat socket ({needle})")
    return errors


def check_image(root: Path) -> list[str]:
    """Inspect a packed rootfs while it is still a directory (build-time)."""
    errors: list[str] = []
    admin_name = "admin"
    accounts = root / "etc/bigos/accounts.toml"
    if accounts.exists():
        try:
            admin_name = tomllib.loads(accounts.read_text()).get("admin", {}).get("name", "admin")
        except tomllib.TOMLDecodeError:
            pass
    shadow = root / "etc/shadow"
    if shadow.exists():
        for line in shadow.read_text().splitlines():
            if line.startswith("root:"):
                password = line.split(":")[1]
                if not password.startswith("!"):
                    errors.append("root password is not locked in /etc/shadow")
            if line.split(":", 1)[0] in ("alarm", "zerone"):
                errors.append(f"forbidden default account {line.split(':', 1)[0]} in /etc/shadow")
    accounts = root / "etc/bigos/accounts.toml"
    if accounts.exists():
        data = tomllib.loads(accounts.read_text())
        shell = data.get("shell", {})
        if shell.get("uid") != 1000:
            errors.append("shell account UID is not 1000")
        if shell.get("sudo") is not False or shell.get("wheel") not in (False, None):
            errors.append("shell account has sudo/wheel privileges")
        for group in shell.get("groups", []):
            if group in ("wheel", "sudo", "docker"):
                errors.append(f"shell account is in forbidden group {group}")
        if shell.get("password") != "locked":
            errors.append("shell account has a build-time password")
    else:
        errors.append("missing /etc/bigos/accounts.toml")
    profile_file = root / "etc/bigos/profile"
    prof = profile_file.read_text().strip() if profile_file.exists() else "prod"
    if prof == "prod":
        for forbidden in ("usr/local/bin/psh.py", "usr/local/bin/ssh-pw.py",
                          "usr/local/bin/ssh-pw", "usr/local/bin/psh"):
            if (root / forbidden).exists():
                errors.append(f"prod image contains dev rescue tool {forbidden}")
        # sshd must not be enabled in prod.
        for wants in (root / "etc/systemd/system/multi-user.target.wants",):
            if wants.is_dir() and any("sshd" in p.name for p in wants.iterdir()):
                errors.append("prod image enables sshd")
    # Production must never contain NOPASSWD or wheel grants. The dev profile
    # may let the key-only admin account run diagnostics without a password,
    # but never the shell user and never another sudoers file.
    dev_admin_rule = f"{admin_name} ALL=(ALL:ALL) NOPASSWD: ALL"
    for sudoers in (root / "etc/sudoers.d").glob("*") if (root / "etc/sudoers.d").is_dir() else []:
        text = sudoers.read_text()
        if "NOPASSWD" in text:
            allowed_dev = prof == "dev" and sudoers.name == "10-admin" and dev_admin_rule in text
            if not allowed_dev:
                errors.append(f"{sudoers.name}: NOPASSWD forbidden")
        if "%wheel" in text:
            errors.append(f"{sudoers.name}: broad wheel grant forbidden")
    # No bundled authorized_keys except the explicitly provisioned admin key.
    for path in root.rglob("authorized_keys"):
        rel = str(path.relative_to(root))
        if not rel.startswith("home/admin/.ssh/") and rel != "home/admin/.ssh/authorized_keys":
            errors.append(f"unexpected bundled authorized_keys: {rel}")
    # PulseAudio compat socket never mounted (no sandbox references) is static;
    # here check the reactive config exists.
    if not (root / "etc/pipewire/pipewire-pulse.conf.d/10-bigos-no-modules.conf").exists():
        errors.append("missing pipewire no-modules drop-in in image")
    # bigOS images use only official core/extra packages; never AUR/alarm.
    pacman_conf = root / "etc/pacman.conf"
    if pacman_conf.exists():
        for repo in ("aur", "alarm"):
            if re.search(rf"(?m)^\s*\[{repo}\]\s*$", pacman_conf.read_text()):
                errors.append(f"pacman.conf enables forbidden repository [{repo}]")
    if (root / "usr/src/bigos-services").exists():
        errors.append("image keeps bigOS service build source tree /usr/src/bigos-services")
    return errors


def check_chroot_packages(root: Path, floors: dict) -> list[str]:
    errors: list[str] = []
    if not (root / "usr/bin/pacman").exists():
        return errors
    for name, minimum in floors.get("packages", {}).items():
        try:
            res = subprocess.run(["chroot", str(root), "pacman", "-Q", name],
                                 capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"chroot package check failed for {name}: {exc}")
            break
        if res.returncode != 0:
            errors.append(f"image is missing package {name}")
            continue
        version = res.stdout.strip().split()[-1]
        if vercmp(version, str(minimum)) < 0:
            errors.append(f"{name} {version} is below CVE floor {minimum}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="verify bigOS CVE package floors")
    parser.add_argument("--root", help="packed rootfs directory to inspect")
    parser.add_argument("--chroot", action="store_true", help="also query pacman inside --root (needs root)")
    ns = parser.parse_args(argv)
    errors = check_static()
    if ns.root:
        errors += check_image(Path(ns.root))
        if ns.chroot:
            errors += check_chroot_packages(Path(ns.root), load_floors())
    if errors:
        for error in errors:
            print(f"FLOOR-GATE FAIL: {error}", file=sys.stderr)
        return 1
    print("floor gates: ok (xdg-dbus-proxy>=0.1.9, xdg-desktop-portal>=1.22.1, pipewire>=1.6.6, wlroots 0.20.x, bubblewrap)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
