#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Composite security gates for Phase 0/1 (device contracts, profiles, rootfs)."""
from __future__ import annotations

import argparse
import os
import stat
import sys
import tomllib
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bigos import accounts, device, profile
from bigos.tools import device_packaging, verify_floors

ROOT = Path(__file__).resolve().parents[2]


def gate_device() -> list[str]:
    errors: list[str] = []
    for codename in ("qemu-virt", "samsung-starlte"):
        path = ROOT / "devices" / codename / "device.toml"
        if not path.exists():
            errors.append(f"missing {path}")
            continue
        try:
            dev = device.load_device(path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{codename}: {exc}")
            continue
        if dev["device"]["codename"] != codename:
            errors.append(f"{codename}: codename mismatch")
        for slot in ("display", "graphics", "power", "audio", "storage", "ial", "android"):
            if slot not in dev:
                errors.append(f"{codename}: missing [{slot}]")
        try:
            device.graphics_quirks(dev)
            device.load_driver_guards(dev)
            device.kernel_patch_queue(dev)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{codename}: {exc}")
    # Required generalization contract values.
    starlte = device.load_device(ROOT / "devices/samsung-starlte/device.toml")
    qemu = device.load_device(ROOT / "devices/qemu-virt/device.toml")
    expect = [
        (starlte["display"]["backlight_mode"] == "compositor-quad", "starlte backlight_mode"),
        (starlte["display"]["color_tone_mode"] == "shader", "starlte color_tone_mode"),
        (starlte["power"]["suspend_mode"] == "c2-idle", "starlte suspend_mode"),
        (starlte["power"]["hotplug_requires_helper"] is True, "starlte hotplug helper"),
        (starlte["power"]["has_persistent_rtc"] is False, "starlte rtc"),
        (starlte["audio"]["max_safe_gain_db"] <= 0, "starlte safe gain cap"),
        (starlte["storage"]["verified_boot"] is False, "starlte verified_boot"),
        (qemu["display"]["backlight_mode"] == "sysfs", "qemu backlight_mode"),
        (qemu["power"]["suspend_mode"] == "s2idle", "qemu suspend_mode"),
    ]
    errors.extend(f"contract: {label} wrong" for ok, label in expect if not ok)
    quirks = device.graphics_quirks(starlte)
    if quirks.get("PAN_MAX_AFBC_PACKING_RATIO") != "0":
        errors.append("starlte graphics-quirks.env missing PAN_MAX_AFBC_PACKING_RATIO=0")
    if quirks.get("PAN_MESA_DEBUG") == "noafbc":
        errors.append("starlte graphics-quirks.env must not disable AFBC with PAN_MESA_DEBUG=noafbc")
    if "BIGOS_FLUTTER_BUFFER_SCALE" in quirks:
        errors.append("starlte BIGOS_FLUTTER_BUFFER_SCALE should stay disabled")
    if quirks.get("BIGOS_FLUTTER_SEPARATE_UI_THREAD") != "1":
        errors.append("starlte graphics-quirks.env missing BIGOS_FLUTTER_SEPARATE_UI_THREAD=1")
    guards = device.load_driver_guards(starlte)
    marks = {g["mark"] for g in guards["guards"].values()}
    for required in ("/var/lib/ztoscorenetworking/modem-loading", "/var/lib/ztoscsf-sensorhub/loading", "/var/lib/ztoscirrusaudio/loading"):
        if required not in marks:
            errors.append(f"starlte driver-guards missing mark {required}")
    if guards["policy"].get("never_rmmod") is not True:
        errors.append("starlte driver-guards must forbid rmmod")
    # postmarketOS/Nura-style packaging metadata, patch queue, config, boot
    # manifest and licence/provenance checks.
    for codename in ("qemu-virt", "samsung-starlte"):
        pkg_errors, _warnings = device_packaging.validate_device_packaging(codename, ROOT)
        errors.extend(pkg_errors)
    return errors


def gate_profile(selected: str) -> list[str]:
    errors: list[str] = []
    init = (ROOT / "initramfs/init").read_text()
    if "PROFILE=prod" not in init or 'if [ "$PROFILE" != dev ]' not in init:
        errors.append("initramfs/init does not gate USB telnet behind profile=dev")
    if "telnetd" not in init:
        errors.append("initramfs/init lost telnetd (expected only inside dev gate)")
    build = (ROOT / "installer/ztos_installer/build.py").read_text()
    for needle in ("passwd -l root", "profile", "PROFILE", "sshd"):
        if needle not in build:
            errors.append(f"build.py missing expected profile/credential logic {needle!r}")
    if "10-wheel" in build or "%wheel" in build:
        errors.append("build.py still grants broad wheel sudoers")
    if selected == "prod":
        # Any runtime file referencing password-only SDK or telnet rescue must be
        # under scripts/dev or gated; shipping rootfs must not contain them.
        for path in (ROOT / "rootfs/overlay").rglob("*"):
            if path.is_file() and path.name in ("psh.py", "ssh-pw.py"):
                errors.append(f"prod rootfs overlay contains dev rescue tool {path}")
        # Dev-only scripts must guard on BIGOS_PROFILE=dev.
        for name in ("psh.py", "ssh-pw.py"):
            p = ROOT / "scripts/dev" / name
            if p.exists() and "BIGOS_PROFILE" not in p.read_text():
                errors.append(f"scripts/dev/{name} lacks dev profile guard")
        if not (ROOT / "scripts/dev/psh.py").exists() or (ROOT / "scripts/psh.py").exists():
            errors.append("rescue scripts must live only under scripts/dev/")
        if not (ROOT / "scripts/dev/ssh-pw.py").exists() or (ROOT / "scripts/ssh-pw.py").exists():
            errors.append("password SSH script must live only under scripts/dev/")
    # USB mode profiles must distinguish consumer profiles from future
    # dev-only modes, and lock-sensitive functions must be marked as such.
    from bigos import usbmode
    for name in usbmode.PROFILES:
        required = usbmode.PROFILE_REQUIRES_BUILD.get(name)
        if required not in ("prod", "dev"):
            errors.append(f"usbmode: profile {name!r} has invalid build requirement {required!r}")
            continue
        if usbmode.profile_allowed(name, "prod") != (required == "prod"):
            errors.append(f"usbmode: profile {name!r} prod gate is inconsistent")
        if not usbmode.profile_allowed(name, "dev"):
            errors.append(f"usbmode: profile {name!r} is hidden from dev")
    if not usbmode.FUNCTIONS["mtp"].requires_unlocked:
        errors.append("usbmode: MTP function must require an unlocked session")
    if not usbmode.profile_needs_unlock("default"):
        errors.append("usbmode: default profile must be lock-gated through MTP")
    errors.extend(verify_floors.check_static(ROOT))
    return errors


def gate_rootfs(root: Path, selected: str) -> list[str]:
    errors = verify_floors.check_image(root)
    prof = profile.current_profile(root)
    if prof != selected:
        errors.append(f"image profile {prof!r} != requested {selected!r}")
    # Ensure no dev rescue scripts even if hidden elsewhere.
    for name in ("psh.py", "ssh-pw.py"):
        for found in root.rglob(name):
            errors.append(f"image contains dev-only tool {found.relative_to(root)}")
    # account/sudoers concrete checks
    passwd = root / "etc/passwd"
    if passwd.exists():
        for line in passwd.read_text().splitlines():
            fields = line.split(":")
            if len(fields) >= 7 and fields[0] == "bigos":
                if fields[3] != "1000":
                    errors.append("shell user UID is not 1000")
                if "wheel" in fields[6] or "sudo" in fields[6]:
                    errors.append("shell user is in wheel/sudo group")
    if selected == "prod":
        if (root / "etc/systemd/system/multi-user.target.wants/sshd.service").exists():
            errors.append("prod enables sshd")
        if (root / "usr/local/bin/psh.py").exists() or (root / "usr/local/bin/ssh-pw.py").exists():
            errors.append("prod exposes password/rescue helpers")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigos-gates")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("device")
    p.set_defaults(func=lambda ns: gate_device())
    p = sub.add_parser("profile")
    p.add_argument("--profile", choices=["dev", "prod"], default="prod")
    p.set_defaults(func=lambda ns: gate_profile(ns.profile))
    p = sub.add_parser("rootfs")
    p.add_argument("root")
    p.add_argument("--profile", choices=["dev", "prod"], default="prod")
    p.set_defaults(func=lambda ns: gate_rootfs(Path(ns.root), ns.profile))
    ns = parser.parse_args(argv)
    errors = ns.func(ns)
    if errors:
        for error in errors:
            print(f"GATE FAIL: {error}", file=sys.stderr)
        return 1
    print(f"bigos gate {ns.cmd}: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
