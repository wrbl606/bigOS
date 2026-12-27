#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Shared device boot-image helper using devices/<codename>/boot/boot-image.json.

Packs the Samsung Android boot image (header v0 + dt.img section and the
SEANDROIDENFORCE trailer) from a device manifest, so scripts/build-boot.sh
and other devices share the same layout code instead of hard-coded paths.
The image header logic matches third_party/s9plus/scripts/build/mkboot.py.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import struct
import sys
from pathlib import Path

HEADER_SIZE = 1632


def load_manifest(path: str | Path) -> dict:
    return json.loads(Path(path).read_text())


def parts(blob: bytes) -> dict[str, bytes]:
    """Parse sections of the legacy Samsung Android boot image."""
    if len(blob) < 2048 or blob[:8] != b"ANDROID!":
        raise ValueError("not a Samsung Android boot image")
    page = struct.unpack_from("<I", blob, 36)[0]
    if page != 2048:
        raise ValueError(f"unsupported page size: {page}")
    offset = page
    result = {}
    for name, field in (("kernel", 8), ("ramdisk", 16), ("second", 24), ("dt", 40)):
        size = struct.unpack_from("<I", blob, field)[0]
        result[name] = blob[offset:offset + size]
        if len(result[name]) != size:
            raise ValueError(f"truncated {name}")
        offset += (size + page - 1) // page * page
    return result


def image_id(kernel: bytes, ramdisk: bytes, second: bytes, dt: bytes) -> bytes:
    """SHA1 image id stored at offset 576 (checked by Samsung sboot)."""
    sha = hashlib.sha1()
    for part in (kernel, ramdisk, second):
        sha.update(part)
        sha.update(struct.pack("<I", len(part)))
    if dt:
        sha.update(dt)
        sha.update(struct.pack("<I", len(dt)))
    return sha.digest().ljust(32, b"\0")


def pad(data: bytes, page: int) -> bytes:
    over = len(data) % page
    return data + bytes(page - over) if over else data


def _resolve_repo_root(manifest_path: Path) -> Path:
    # devices/<codename>/boot/boot-image.json
    return manifest_path.resolve().parents[3]


def fallback_inform3(manifest: dict, target: str | None = None) -> int:
    target = target or manifest.get("fallback_target")
    targets = manifest.get("fallback_targets", {})
    if not target or target not in targets:
        raise ValueError(f"fallback target {target!r} is not set in manifest fallback_targets")
    return int(str(targets[target]), 0)


def pack_boot_image(
    manifest_path: str | Path,
    kernel_path: str | Path,
    out_path: str | Path,
    ramdisk_path: str | Path | None = None,
    dt_path: str | Path | None = None,
    cmdline: str | None = None,
    ref_path: str | Path | None = None,
) -> Path:
    manifest_path = Path(manifest_path)
    manifest = load_manifest(manifest_path)
    out = Path(out_path)
    kernel = Path(kernel_path).read_bytes()
    offsets = manifest.get("offsets", {})
    num = lambda v: int(str(v), 0)  # noqa: E731
    page = num(offsets.get("pagesize", 2048))

    ref = ref_path
    if ref is None and manifest.get("reference_image"):
        candidate = _resolve_repo_root(manifest_path) / manifest["reference_image"]
        if candidate.exists():
            ref = candidate
    if ref is not None:
        ref_bytes = Path(ref).read_bytes()
        assert ref_bytes[:8] == b"ANDROID!", "reference is not an Android boot image"
        ref_page = struct.unpack_from("<I", ref_bytes, 36)[0]
        if ref_page != page:
            raise ValueError(f"reference page size {ref_page} != manifest page size {page}")
        if ramdisk_path is not None:
            ramdisk = Path(ramdisk_path).read_bytes()
        elif manifest.get("kernel_image", {}).get("ramdisk_for_uniloader") == "empty-gzip":
            ramdisk = gzip.compress(b"", compresslevel=9, mtime=0)
        else:
            ks, rs = struct.unpack_from("<I", ref_bytes, 8)[0], struct.unpack_from("<I", ref_bytes, 16)[0]
            koff = ref_page + (ks + ref_page - 1) // ref_page * ref_page
            ramdisk = ref_bytes[koff:koff + rs]
        if dt_path is not None:
            dt = Path(dt_path).read_bytes()
        else:
            dt = parts(ref_bytes)["dt"]
        hdr = bytearray(ref_bytes[:HEADER_SIZE])
    else:
        if ramdisk_path is None:
            raise ValueError("no reference image; ramdisk is required")
        ramdisk = Path(ramdisk_path).read_bytes()
        if dt_path is None:
            dt = b""
        else:
            dt = Path(dt_path).read_bytes()
        base = num(offsets.get("base", "0x10000000"))
        kernel_offset = num(offsets.get("kernel", "0x00008000"))
        ramdisk_offset = num(offsets.get("ramdisk", "0x01000000"))
        tags_offset = num(offsets.get("tags", "0x00000100"))
        second_offset = num(offsets.get("second", "0x00f00000"))
        board = str(manifest.get("board", "")).encode()
        if len(board) >= 16:
            raise ValueError("board name too long")
        hdr = bytearray(HEADER_SIZE)
        struct.pack_into(
            "<8s10I16s", hdr, 0, b"ANDROID!",
            0, base + kernel_offset,
            0, base + ramdisk_offset,
            0, base + second_offset,
            base + tags_offset, page, 0, 0, board,
        )

    struct.pack_into("<I", hdr, 8, len(kernel))
    struct.pack_into("<I", hdr, 16, len(ramdisk))
    struct.pack_into("<I", hdr, 24, 0)
    struct.pack_into("<I", hdr, 40, len(dt))
    if cmdline is None:
        cmdline = manifest.get("kernel_image", {}).get("cmdline", "")
    if cmdline:
        raw = cmdline.encode()
        if len(raw) >= 512:
            raise ValueError("cmdline too long")
        hdr[64:64 + 512] = raw + bytes(512 - len(raw))
    hdr[576:576 + 32] = image_id(kernel, ramdisk, b"", dt)

    image = (pad(bytes(hdr), page) + pad(kernel, page) +
             pad(ramdisk, page) + pad(dt, page) + b"SEANDROIDENFORCE")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(image)
    print(f"{out}: {len(image):,} bytes (kernel {len(kernel):,}, ramdisk "
          f"{len(ramdisk):,}, dt {len(dt):,}, page {page}, +SEANDROIDENFORCE)")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="boot-image")
    sub = ap.add_subparsers(dest="cmd", required=True)
    fb = sub.add_parser("fallback", help="print INFORM3 value for a fallback target")
    fb.add_argument("--manifest", required=True)
    fb.add_argument("--target")
    pack = sub.add_parser("pack", help="pack a Samsung boot image from a manifest")
    pack.add_argument("--manifest", required=True)
    pack.add_argument("--kernel", required=True)
    pack.add_argument("--ramdisk")
    pack.add_argument("--dt")
    pack.add_argument("--cmdline")
    pack.add_argument("--ref")
    pack.add_argument("-o", "--output", required=True)
    ns = ap.parse_args(argv)
    if ns.cmd == "fallback":
        manifest = load_manifest(ns.manifest)
        value = fallback_inform3(manifest, ns.target)
        print(f"{value:#x}")
        return 0
    pack_boot_image(ns.manifest, ns.kernel, ns.output, ns.ramdisk, ns.dt, ns.cmdline, ns.ref)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
