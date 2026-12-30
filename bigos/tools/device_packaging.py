#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate postmarketOS/Nura-style device packaging under devices/<codename>/.

Checks metadata agreement (device.toml vs deviceinfo), numbered patch queue
format and headers, canonical kernel config symbols, boot-image manifest
offsets/partitions/fallback, and licence/provenance rules.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bigos import device as bigos_device  # noqa: E402

# Standard opening deviceinfo keys (pmOS/Nura). Anything else is a custom
# bigOS key and belongs in device.toml or boot/boot-image.json instead.
DEVICEINFO_KEYS = {
    "deviceinfo_format_version", "deviceinfo_name", "deviceinfo_manufacturer",
    "deviceinfo_codename", "deviceinfo_year", "deviceinfo_arch",
    "deviceinfo_chassis", "deviceinfo_external_storage", "deviceinfo_screen_width",
    "deviceinfo_screen_height", "deviceinfo_drm", "deviceinfo_flash_method",
    "deviceinfo_generate_bootimg", "deviceinfo_bootimg_qcdt",
    "deviceinfo_bootimg_qcdt_type", "deviceinfo_flash_pagesize",
    "deviceinfo_flash_offset_base", "deviceinfo_flash_offset_kernel",
    "deviceinfo_flash_offset_ramdisk", "deviceinfo_flash_offset_tags",
    "deviceinfo_flash_heimdall_partition_kernel", "deviceinfo_flash_sparse",
    "deviceinfo_dtb", "deviceinfo_gpu", "deviceinfo_mainline",
    "deviceinfo_flash_heimdall_partition_initfs",
    "deviceinfo_flash_heimdall_partition_dtbo",
    "deviceinfo_kernel_cmdline", "deviceinfo_screen_density",
    "deviceinfo_external_storage", "deviceinfo_append_dtb",
    "deviceinfo_bootimg_cmdline",
    "deviceinfo_bootimg_append_seandroidenforce",
}

PATCH_NAME_RE = re.compile(r"^([0-9]{4})-([A-Za-z0-9][A-Za-z0-9._-]*)\.patch$")

KERNEL_SYMBOLS = {
    "samsung-starlte": [
        "CONFIG_DRM_S9P_DECON=y",
        "CONFIG_DRM_PANFROST=y",
        "CONFIG_SCSI_UFS_EXYNOS9810=y",
        "CONFIG_SCSI_UFSHCD=y",
        "CONFIG_USB_GADGET=y",
        "CONFIG_USB_CONFIGFS=y",
        "CONFIG_USB_CONFIGFS_F_FS=y",
        "CONFIG_USB_F_FS=y",
        "CONFIG_TOUCHSCREEN_S6SY761=y",
        "CONFIG_EXT4_FS=y",
        "CONFIG_FS_ENCRYPTION=y",
    ],
    "qemu-virt": [
        "CONFIG_DRM=y",
        "CONFIG_EXT4_FS=y",
    ],
}

FORBIDDEN_DEVICE_SUFFIXES = {
    ".ko", ".bin", ".img", ".key", ".pem", ".p12", ".pfx", ".minisig",
    ".so", ".elf", ".zst", ".xz",
}

PATCH_HEADER_FIELDS = ("From:", "Subject:")


def parse_deviceinfo(path: Path) -> dict[str, str]:
    """Parse a shell deviceinfo file without executing it."""
    result: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"{path}:{lineno}: expected key=value")
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        try:
            parts = shlex.split(value, posix=True)
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: {exc}") from exc
        if len(parts) > 1:
            raise ValueError(f"{path}:{lineno}: multiple values")
        result[key] = parts[0] if parts else ""
    return result


def _device_dir(value: str, repo_root: Path) -> Path:
    path = Path(value)
    if path.is_dir() and (path / "device.toml").exists():
        return path.resolve()
    if path.is_absolute():
        return path
    return repo_root / "devices" / value


def _load_device(device_dir: Path) -> dict[str, Any]:
    return bigos_device.load_device(device_dir / "device.toml", repo_root=device_dir.parents[1])


def _require_ref(device_dir: Path, rel: str, errors: list[str], label: str) -> Path | None:
    if not rel:
        errors.append(f"{label} is empty")
        return None
    path = Path(rel)
    if not path.is_absolute():
        path = device_dir / path
    if not path.exists():
        errors.append(f"{label} {rel!r} does not exist")
        return None
    return path


def validate_deviceinfo(
    codename: str,
    dev: dict[str, Any],
    device_dir: Path,
    errors: list[str],
    warnings: list[str],
) -> dict[str, str]:
    pkg_dir = device_dir / f"device-{codename}"
    info_path = pkg_dir / "deviceinfo"
    if not info_path.exists():
        warnings.append(f"{codename}: legacy layout (no {pkg_dir.name}/deviceinfo)")
        return {}
    for required in ("APKBUILD", "deviceinfo", "modules-initfs"):
        if not (pkg_dir / required).exists():
            errors.append(f"{codename}: missing {pkg_dir.name}/{required}")
    try:
        info = parse_deviceinfo(info_path)
    except ValueError as exc:
        errors.append(f"{codename}: invalid deviceinfo: {exc}")
        return {}
    for key in info:
        if key not in DEVICEINFO_KEYS:
            errors.append(f"{codename}: non-standard deviceinfo key {key!r} (put bigOS quirks in device.toml/boot-image.json)")
    if info.get("deviceinfo_format_version") != "0":
        errors.append(f"{codename}: deviceinfo_format_version must be 0")
    for key in ("deviceinfo_name", "deviceinfo_manufacturer", "deviceinfo_codename", "deviceinfo_arch"):
        if not info.get(key):
            errors.append(f"{codename}: deviceinfo missing {key}")

    dev_meta = dev.get("device", {})
    if info.get("deviceinfo_codename") != codename or info.get("deviceinfo_codename") != dev_meta.get("codename"):
        errors.append(f"{codename}: deviceinfo_codename mismatch with folder/device.toml")
    if info.get("deviceinfo_arch") != dev_meta.get("arch"):
        errors.append(f"{codename}: deviceinfo_arch {info.get('deviceinfo_arch')!r} != device.toml arch {dev_meta.get('arch')!r}")

    # Screen size must agree with device.toml.
    for key, field in (("deviceinfo_screen_width", "screen_width"),
                       ("deviceinfo_screen_height", "screen_height")):
        want = dev_meta.get(field)
        if want is None:
            want = dev.get("display", {}).get(field)
        if want is None:
            errors.append(f"{codename}: device.toml missing [device].{field} for deviceinfo check")
        elif str(want) != str(info.get(key)):
            errors.append(f"{codename}: {key} {info.get(key)!r} != device.toml {want!r}")

    # Kernel refs from device.toml must exist and agree with flavor/config layout.
    kernel = dev.get("kernel", {})
    flavor = kernel.get("pmos_flavor")
    if not flavor:
        errors.append(f"{codename}: [kernel].pmos_flavor is required")
    else:
        if not kernel.get("pmos_config", "").endswith(f"config-{flavor}.{dev_meta.get('arch')}"):
            errors.append(f"{codename}: [kernel].pmos_config does not match config-{flavor}.{dev_meta.get('arch')}")
        apkbuild = device_dir / "kernel" / "APKBUILD"
        if apkbuild.exists():
            text = apkbuild.read_text()
            if f"pkgname=linux-{flavor}" not in text:
                errors.append(f"{codename}: kernel/APKBUILD pkgname must be linux-{flavor}")
    cfg = kernel.get("pmos_config")
    if cfg:
        _require_ref(device_dir, cfg, errors, f"{codename}: [kernel].pmos_config")
    if kernel.get("config_additions"):
        _require_ref(device_dir, kernel["config_additions"], errors, f"{codename}: [kernel].config_additions")
    pat = kernel.get("patches")
    if not pat:
        errors.append(f"{codename}: [kernel].patches is required")
    else:
        p = _require_ref(device_dir, pat, errors, f"{codename}: [kernel].patches")
        if p and not p.is_dir():
            errors.append(f"{codename}: [kernel].patches must be a directory")
    if kernel.get("modules_manifest"):
        _require_ref(device_dir, kernel["modules_manifest"], errors, f"{codename}: [kernel].modules_manifest")

    # DTB metadata must correspond to a real DTS/DTB in the device kernel build.
    dtb = info.get("deviceinfo_dtb")
    generate = info.get("deviceinfo_generate_bootimg") == "true"
    if generate and not dtb:
        errors.append(f"{codename}: deviceinfo_generate_bootimg=true requires deviceinfo_dtb")
    if dtb:
        dts_rel = f"arch/arm64/boot/dts/{dtb}.dts"
        base = Path(dtb).name
        boot_dtb = dev.get("boot", {}).get("dtb", "")
        if boot_dtb and Path(boot_dtb).name != base:
            errors.append(f"{codename}: deviceinfo_dtb {dtb!r} disagrees with [boot].dtb {boot_dtb!r}")
        found = False
        dts_dir = device_dir / "kernel" / "dts"
        if dts_dir.is_dir():
            for dts in dts_dir.rglob("*.dts"):
                text = dts.read_text(errors="replace")
                if f"compatible = \"samsung,{base.replace('exynos9810-', '')}\"" in text or base in dts.name or "starlte" in text:
                    found = True
                    break
        patches_dir = device_dir / "kernel" / "patches"
        if not found and patches_dir.is_dir():
            needle = f"b/{dts_rel}"
            for patch in sorted(patches_dir.glob("*.patch")):
                if needle in patch.read_text(errors="replace"):
                    found = True
                    break
        if not found:
            errors.append(f"{codename}: deviceinfo_dtb {dtb!r} has no matching DTS/patch ({dts_rel})")

    # Boot manifest and install metadata references.
    boot = dev.get("boot", {})
    if boot.get("manifest"):
        manifest_path = _require_ref(device_dir, boot["manifest"], errors, f"{codename}: [boot].manifest")
        if manifest_path:
            validate_boot_manifest(codename, dev, info, device_dir, manifest_path, errors)
    elif generate:
        errors.append(f"{codename}: [boot].manifest is required when deviceinfo_generate_bootimg=true")
    if boot.get("install_metadata"):
        _require_ref(device_dir, boot["install_metadata"], errors, f"{codename}: [boot].install_metadata")
    return info


def validate_boot_manifest(
    codename: str,
    dev: dict[str, Any],
    info: dict[str, str],
    device_dir: Path,
    manifest_path: Path,
    errors: list[str],
) -> None:
    try:
        manifest = json.loads(manifest_path.read_text())
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{codename}: invalid boot manifest: {exc}")
        return
    if manifest.get("codename") != codename:
        errors.append(f"{codename}: boot manifest codename mismatch")
    offsets = manifest.get("offsets", {})
    pairs = (
        ("base", "deviceinfo_flash_offset_base"),
        ("kernel", "deviceinfo_flash_offset_kernel"),
        ("ramdisk", "deviceinfo_flash_offset_ramdisk"),
        ("tags", "deviceinfo_flash_offset_tags"),
        ("pagesize", "deviceinfo_flash_pagesize"),
    )
    for mkey, ikey in pairs:
        if mkey not in offsets:
            errors.append(f"{codename}: boot manifest missing offsets.{mkey}")
            continue
        if not info.get(ikey):
            errors.append(f"{codename}: deviceinfo missing {ikey}")
            continue
        try:
            if int(str(offsets[mkey]), 0) != int(str(info[ikey]), 0):
                errors.append(f"{codename}: boot manifest offsets.{mkey} != {ikey}")
        except ValueError:
            errors.append(f"{codename}: invalid integer for offsets.{mkey}/{ikey}")
    if "sparse" in offsets and info.get("deviceinfo_flash_sparse"):
        if bool(offsets["sparse"]) != (info["deviceinfo_flash_sparse"] == "true"):
            errors.append(f"{codename}: boot manifest offsets.sparse != deviceinfo_flash_sparse")
    parts = manifest.get("partitions", {})
    kernel_part = info.get("deviceinfo_flash_heimdall_partition_kernel")
    if not parts.get("boot"):
        errors.append(f"{codename}: boot manifest partitions.boot missing")
    elif kernel_part and parts["boot"] != kernel_part:
        errors.append(f"{codename}: boot manifest partitions.boot {parts['boot']!r} != deviceinfo kernel partition {kernel_part!r}")
    if not parts.get("rootfs"):
        errors.append(f"{codename}: boot manifest partitions.rootfs missing")
    if not parts.get("fallback"):
        errors.append(f"{codename}: boot manifest partitions.fallback missing")
    written = dev.get("boot", {}).get("partitions_written", [])
    if parts.get("boot") and written and parts["boot"] not in written:
        errors.append(f"{codename}: boot manifest partitions.boot not in [boot].partitions_written")
    if parts.get("rootfs") and written and parts["rootfs"] not in written:
        errors.append(f"{codename}: boot manifest partitions.rootfs not in [boot].partitions_written")

    fallback = manifest.get("fallback_target")
    targets = manifest.get("fallback_targets", {})
    if not fallback:
        errors.append(f"{codename}: boot manifest fallback_target must be explicitly set")
    elif fallback not in targets:
        errors.append(f"{codename}: fallback_target {fallback!r} not in fallback_targets")
    else:
        try:
            int(str(targets[fallback]), 0)
        except ValueError:
            errors.append(f"{codename}: fallback_targets[{fallback!r}] is not an integer")
    if not manifest.get("fallback_targets"):
        errors.append(f"{codename}: boot manifest fallback_targets missing")
    watchdog = manifest.get("watchdog", {})
    for key in ("kernel_margin_seconds", "uniloader_timeout_seconds"):
        if not isinstance(watchdog.get(key), int) or watchdog[key] <= 0:
            errors.append(f"{codename}: boot manifest watchdog.{key} must be a positive integer")
    bootloader = manifest.get("bootloader", {})
    if not bootloader.get("type"):
        errors.append(f"{codename}: boot manifest bootloader.type missing")
    if manifest.get("kernel_image", {}).get("mode") not in {
        "built-in-initramfs", "external-ramdisk", "embedded-initramfs",
    }:
        errors.append(f"{codename}: boot manifest kernel_image.mode invalid")
    if bootloader.get("type") == "uniloader":
        src = bootloader.get("source")
        if not src:
            errors.append(f"{codename}: boot loader source missing")
        elif not (ROOT / src).exists():
            gitmodules = ROOT / ".gitmodules"
            submodule_paths: list[str] = []
            if gitmodules.exists():
                for line in gitmodules.read_text().splitlines():
                    key, sep, val = line.partition("=")
                    if sep and key.strip() == "path":
                        submodule_paths.append(val.strip().rstrip("/"))
            listed = any(
                src == sub or src.startswith(sub + "/")
                for sub in submodule_paths if sub
            )
            if not listed:
                errors.append(f"{codename}: boot loader source {src!r} does not exist")
        patches = bootloader.get("patches", [])
        if not patches:
            errors.append(f"{codename}: uniloader bootloader needs at least one patch/build input")
        for rel in patches:
            p = manifest_path.parent / rel
            if not p.exists():
                errors.append(f"{codename}: boot loader patch {rel!r} does not exist")
            elif p.suffix == ".py":
                errors.append(f"{codename}: boot loader patch {rel!r} must not be a .py mutator")
    if not manifest.get("reference_image"):
        errors.append(f"{codename}: boot manifest reference_image missing")

    # Optional built-artifact consistency check (after build-device.sh).
    out_dir = ROOT / "out" / codename
    if (out_dir / "manifest.json").exists():
        try:
            built = json.loads((out_dir / "manifest.json").read_text())
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{codename}: invalid out/{codename}/manifest.json: {exc}")
        else:
            for artifact in ("boot.img",):
                if not (out_dir / artifact).exists():
                    errors.append(f"{codename}: built artifact out/{codename}/{artifact} missing")
            if built.get("codename") not in (None, codename):
                errors.append(f"{codename}: out manifest codename mismatch")


def validate_patches(
    codename: str,
    device_dir: Path,
    dev: dict[str, Any],
    errors: list[str],
    kernel_tree: Path | None = None,
) -> list[Path]:
    patches_rel = dev.get("kernel", {}).get("patches", "kernel/patches")
    pdir = Path(patches_rel)
    if not pdir.is_absolute():
        pdir = device_dir / pdir
    if not pdir.is_dir():
        return []
    files = sorted(p for p in pdir.iterdir() if not p.name.startswith("."))
    patch_files: list[Path] = []
    expected_num = 1
    for p in files:
        if p.suffix == ".py":
            errors.append(f"{codename}: Python mutation script in active patch queue: {p.name}")
            continue
        if p.is_dir():
            errors.append(f"{codename}: unexpected directory in patches/: {p.name}")
            continue
        if p.name == "README.md":
            continue
        m = PATCH_NAME_RE.match(p.name)
        if not m:
            errors.append(f"{codename}: patch file {p.name!r} does not match NNNN-name.patch")
            continue
        num = int(m.group(1))
        if num != expected_num:
            errors.append(f"{codename}: patch numbering gap/order at {p.name} (expected {expected_num:04d})")
        expected_num = num + 1
        txt = p.read_text(errors="replace")
        head = re.split(r"(?m)^(?:diff --git |--- a/)", txt, maxsplit=1)[0]
        from_line = re.search(r"(?m)^From:\s+\S+", head)
        if not from_line:
            errors.append(f"{codename}: {p.name} missing From: header")
        if not re.search(r"(?m)^Subject:\s+\S+", head):
            errors.append(f"{codename}: {p.name} missing Subject: header")
        if not re.search(r"(?m)^Source:\s+\S+", head):
            errors.append(f"{codename}: {p.name} missing Source: provenance header")
        if not re.search(r"(?im)^(?:Licence|License):\s+\S*GPL-2\.0|SPDX-License-Identifier:\s+.*GPL-2\.0", head):
            errors.append(f"{codename}: {p.name} missing GPL-2.0 licence/SPDX note")
        if "GIT binary patch" in txt or "Binary files " in txt:
            errors.append(f"{codename}: {p.name} contains a binary patch")
        patch_files.append(p)

    # The device.toml queue must not reference .py mutation scripts either.
    try:
        queue = bigos_device.kernel_patch_queue(dev)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{codename}: cannot resolve kernel patch queue: {exc}")
    else:
        for entry in queue:
            if entry.endswith(".py"):
                errors.append(f"{codename}: active kernel patch queue still uses Python mutator {entry!r}")

    if kernel_tree and patch_files:
        errors.extend(check_patch_series_apply(codename, patch_files, kernel_tree))
    return patch_files


def check_patch_series_apply(codename: str, patch_files: list[Path], kernel_tree: Path) -> list[str]:
    """Verify every patch applies in order to a clean git kernel tree.

    Uses a temporary git index (GIT_INDEX_FILE) so the caller's working tree
    is never modified. The tree's HEAD must be the pinned clean baseline tag.
    """
    errors: list[str] = []
    if not (kernel_tree / ".git").exists():
        # A git worktree has a .git file instead of a directory.
        if not (kernel_tree / ".git").exists():
            return [f"{codename}: kernel tree {kernel_tree} is not a git checkout; cannot git apply --check"]
    with tempfile.TemporaryDirectory(prefix="bigos-patch-index-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        r = subprocess.run(["git", "-C", str(kernel_tree), "read-tree", "HEAD"],
                           env=env, capture_output=True, text=True)
        if r.returncode != 0:
            return [f"{codename}: cannot read clean kernel tree index: {r.stderr.strip()}"]
        for patch in patch_files:
            r = subprocess.run(["git", "-C", str(kernel_tree), "apply", "--check", "--cached", str(patch)],
                               env=env, capture_output=True, text=True)
            if r.returncode != 0:
                errors.append(f"{codename}: {patch.name} does not apply to clean kernel baseline: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'git apply failed'}")
                break
            r = subprocess.run(["git", "-C", str(kernel_tree), "apply", "--cached", str(patch)],
                               env=env, capture_output=True, text=True)
            if r.returncode != 0:
                errors.append(f"{codename}: failed to stage {patch.name} in validation index")
                break
    return errors


def validate_kernel_config(
    codename: str,
    device_dir: Path,
    dev: dict[str, Any],
    errors: list[str],
) -> None:
    kernel = dev.get("kernel", {})
    cfg_rel = kernel.get("pmos_config")
    if not cfg_rel:
        return
    cfg = device_dir / cfg_rel
    if not cfg.exists():
        return  # already reported
    cfg_text = cfg.read_text(errors="replace")
    cfg_symbols = set()
    for line in cfg_text.splitlines():
        line = line.strip()
        if line.startswith("CONFIG_") or line.startswith("# CONFIG_"):
            cfg_symbols.add(line)
    additions_rel = kernel.get("config_additions")
    if additions_rel:
        additions = device_dir / additions_rel
        if additions.exists():
            for raw in additions.read_text().splitlines():
                line = raw.strip()
                if not line:
                    continue
                if line.startswith("CONFIG_") and "=" in line:
                    if line not in cfg_symbols:
                        errors.append(f"{codename}: config-additions symbol {line} missing from {cfg_rel}")
                elif re.match(r"^# CONFIG_[A-Za-z0-9_]+ is not set$", line):
                    if line not in cfg_symbols:
                        errors.append(f"{codename}: config-additions setting {line} missing from {cfg_rel}")
    for sym in KERNEL_SYMBOLS.get(codename, ["CONFIG_DRM=y", "CONFIG_EXT4_FS=y"]):
        if sym not in cfg_symbols:
            errors.append(f"{codename}: canonical config missing required symbol {sym}")
    apk = device_dir / "kernel" / "APKBUILD"
    if apk.exists():
        apk_text = apk.read_text()
        if Path(cfg_rel).name not in apk_text:
            errors.append(f"{codename}: kernel/APKBUILD does not reference {Path(cfg_rel).name}")
        if "apply_drivers.sh" in apk_text or "patch_tree.py" in apk_text:
            errors.append(f"{codename}: kernel/APKBUILD still references legacy Python/tree mutation")


def validate_licence_and_blobs(codename: str, device_dir: Path, errors: list[str]) -> None:
    lic = ROOT / "kernel" / "LICENSE"
    if not lic.exists():
        errors.append(f"{codename}: kernel/LICENSE (GPL-2.0) is missing")
    else:
        text = lic.read_text(errors="replace")
        if "GNU GENERAL PUBLIC LICENSE" not in text or "Version 2" not in text:
            errors.append(f"{codename}: kernel/LICENSE is not GPL-2.0")
    readme = device_dir / "kernel" / "README.md"
    if readme.exists() and "GPL-2.0" not in readme.read_text(errors="replace"):
        errors.append(f"{codename}: kernel/README.md missing GPL-2.0 provenance note")
    for path in device_dir.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() in FORBIDDEN_DEVICE_SUFFIXES:
            errors.append(f"{codename}: forbidden blob/key in device folder: {path.relative_to(device_dir)}")
    pkg_dir = device_dir / f"device-{codename}"
    if pkg_dir.is_dir():
        for forbidden in ("layer.sh", "overlay", "vendor", "packages.txt"):
            if (pkg_dir / forbidden).exists():
                errors.append(f"{codename}: bigOS runtime file {forbidden} must not be copied into device package")


def validate_device_packaging(
    value: str | Path,
    repo_root: Path | None = None,
    kernel_tree: str | Path | None = None,
) -> tuple[list[str], list[str]]:
    root = (repo_root or ROOT).resolve()
    device_dir = _device_dir(str(value), root)
    errors: list[str] = []
    warnings: list[str] = []
    if not (device_dir / "device.toml").exists():
        return [f"{value}: missing device.toml"], warnings
    codename = device_dir.name
    try:
        dev = _load_device(device_dir)
    except Exception as exc:  # noqa: BLE001
        return [f"{codename}: device.toml invalid: {exc}"], warnings
    if dev.get("device", {}).get("codename") != codename:
        errors.append(f"{codename}: [device].codename mismatch with folder")
    validate_deviceinfo(codename, dev, device_dir, errors, warnings)
    validate_patches(codename, device_dir, dev, errors, Path(kernel_tree) if kernel_tree else None)
    validate_kernel_config(codename, device_dir, dev, errors)
    validate_licence_and_blobs(codename, device_dir, errors)
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigos-device-validate")
    parser.add_argument("device", help="codename or devices/<codename> directory")
    parser.add_argument("--kernel-tree", default=os.environ.get("BIGOS_KERNEL_TREE"),
                        help="clean git Linux baseline tree for git apply --check")
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--warn-only", action="store_true")
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    errors, warnings = validate_device_packaging(
        ns.device, Path(ns.repo_root), Path(ns.kernel_tree) if ns.kernel_tree else None)
    if ns.json:
        print(json.dumps({"ok": not errors, "errors": errors, "warnings": warnings}, indent=2))
    else:
        for warning in warnings:
            print(f"WARN: {warning}", file=sys.stderr)
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        if not errors:
            print(f"device packaging {ns.device}: ok")
    return 0 if (not errors or ns.warn_only) else 1


if __name__ == "__main__":
    raise SystemExit(main())
