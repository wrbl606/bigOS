#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Create and minisign-sign a bigOS update-channel manifest for a release.

Artifacts are signed individually and listed in a schema-1 manifest compatible
with bigos/updater.py. The generated manifest is validated with the same parser
the on-device updater uses and all signatures are verified before exit.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from bigos import updater  # noqa: E402


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"make-update-release: {message}", file=sys.stderr)
    raise SystemExit(1)


def minisign_run(tool: str, args: list[str]) -> None:
    res = subprocess.run([tool, *args], capture_output=True, text=True)
    if res.returncode != 0:
        fail(f"minisign {' '.join(args)} failed: {res.stderr.strip() or res.stdout.strip()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--channel", default="stable")
    parser.add_argument("--target", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repository", required=True, help="owner/repo")
    parser.add_argument("--min-version", default="")
    parser.add_argument("--notes", default="")
    parser.add_argument("--notes-file")
    parser.add_argument("--artifact", action="append", default=[],
                        help="KIND:NAME:PATH (KIND package|boot)")
    parser.add_argument("--manifest-name", default="")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--signing-key", required=True)
    parser.add_argument("--public-key", required=True)
    parser.add_argument("--minisign", default="minisign")
    parser.add_argument("--no-reboot-required", action="store_true")
    ns = parser.parse_args(argv)

    out_dir = Path(ns.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tool = shutil.which(ns.minisign) or ns.minisign
    if not Path(tool).exists():
        fail(f"minisign not found: {ns.minisign}")
    key = Path(ns.signing_key)
    pub = Path(ns.public_key)
    if not key.is_file():
        fail(f"signing key not found: {key}")
    if not pub.is_file():
        fail(f"public key not found: {pub}")

    notes = ns.notes
    if ns.notes_file:
        notes = Path(ns.notes_file).read_text()
    manifest_name = ns.manifest_name or f"bigos-update-{ns.target}.json"
    if not manifest_name.endswith(".json") or "/" in manifest_name:
        fail("manifest name must be a plain .json filename")

    artifacts = []
    signed_files: list[Path] = []
    for spec in ns.artifact:
        parts = spec.split(":", 2)
        if len(parts) != 3:
            fail(f"bad --artifact {spec!r} (expected KIND:NAME:PATH)")
        kind, name, source = parts
        src = Path(source)
        if not src.is_file():
            fail(f"artifact not found: {src}")
        dest = out_dir / src.name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        signed_files.append(dest)
        artifacts.append({
            "kind": kind,
            "name": name,
            "url": f"https://github.com/{ns.repository}/releases/download/{ns.tag}/{dest.name}",
            "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
            "size": dest.stat().st_size,
            "filename": dest.name,
        })

    if not artifacts:
        fail("at least one --artifact is required")

    manifest = {
        "schema": 1,
        "target": ns.target,
        "channel": ns.channel,
        "version": ns.version,
        "min_version": ns.min_version,
        "notes": notes.strip(),
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "reboot_required": not ns.no_reboot_required,
        "artifacts": artifacts,
    }
    # Validate with the exact strongly-typed parser used on the device.
    try:
        release = updater.parse_release(manifest, target=ns.target)
    except Exception as exc:  # noqa: BLE001
        fail(f"generated manifest is invalid: {exc}")

    # Sign artifacts, then the manifest.
    for path in signed_files:
        sig = path.with_name(path.name + ".minisig")
        minisign_run(tool, ["-S", "-W", "-s", str(key), "-m", str(path), "-x", str(sig)])
        minisign_run(tool, ["-V", "-q", "-m", str(path), "-p", str(pub)])

    manifest_path = out_dir / manifest_name
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    minisign_run(tool, ["-S", "-W", "-s", str(key), "-m", str(manifest_path),
                        "-x", str(manifest_path.with_name(manifest_path.name + ".minisig"))])
    minisign_run(tool, ["-V", "-q", "-m", str(manifest_path), "-p", str(pub)])

    print(json.dumps({"manifest": str(manifest_path),
                      "version": release.version,
                      "artifacts": [a.filename for a in release.artifacts]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
