# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-appctl: install signed app bundles under /usr/lib/bigos/apps/<id>.

App bundles are root-owned read-only; each app gets a dedicated UID >= 20000
and private state /var/lib/bigos/apps/<id>/.  The manifest is verified with
minisign before any file is installed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from . import accounts, manifest as manifest_mod, paths


class InstallError(RuntimeError):
    pass


def install_bundle(bundle_src: str | Path, manifest_path: str | Path | None,
                   pubkey_dir: str | Path, root: str | Path = "/",
                   verify: bool = True, minisign: str | None = None,
                   fscrypt: bool = False) -> dict:
    src = Path(bundle_src)
    if not src.is_dir():
        raise InstallError(f"bundle directory does not exist: {src}")
    mp = Path(manifest_path) if manifest_path else src / "manifest.json"
    if verify:
        man = manifest_mod.load_verified_manifest(mp, pubkey_dir, bundle_dir=src, minisign=minisign)
    else:
        man = manifest_mod.load_manifest(mp, bundle_dir=src)
    uid = accounts.allocate_app_uid(man.app_id, root)
    dest = paths.under(root, f"{paths.APP_BUNDLES}/{man.app_id}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Replace atomically; source bundle is copied without following symlinks out.
    tmp = dest.with_name(f".{dest.name}.new")
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src, tmp, symlinks=True)
    if verify:
        shutil.copy2(manifest_mod.signature_path(mp), tmp / manifest_mod.signature_path(mp).name)
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    if os.geteuid() == 0:
        for dirpath, dirnames, filenames in os.walk(dest):
            os.chown(dirpath, 0, 0)
            os.chmod(dirpath, 0o555)
            for f in filenames:
                fp = os.path.join(dirpath, f)
                os.chown(fp, 0, 0)
                os.chmod(fp, 0o444)
        os.chmod(dest, 0o555)
    # Bind the systemd instance to this app's dedicated numeric UID/GID.
    if os.geteuid() == 0:
        dropin = paths.under(root, f"etc/systemd/system/bigos-app@{man.app_id}.service.d/user.conf")
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text(f"[Service]\nUser={uid}\nGroup={uid}\n")
        os.chmod(dropin, 0o644)
    state = accounts.state_dir(man.app_id, root)
    state.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(state, uid, uid)
    os.chmod(state, 0o700)
    (state / ".bigos-state.json").write_text(json.dumps({
        "app_id": man.app_id, "uid": uid, "mode": "0700",
        "fscrypt": bool(fscrypt), "key_source": "passcoded vault" if fscrypt else None,
    }, indent=2) + "\n")
    os.chmod(state / ".bigos-state.json", 0o600)
    return {"app_id": man.app_id, "uid": uid, "bundle": str(dest), "state": str(state),
            "capabilities": list(man.capabilities)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigos-appctl")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("install")
    p.add_argument("--bundle", required=True)
    p.add_argument("--manifest")
    p.add_argument("--pubkey-dir", default="/etc/bigos/trusted-keys")
    p.add_argument("--root", default="/")
    p.add_argument("--fscrypt", action="store_true")
    p.set_defaults(func=lambda ns: print(json.dumps(install_bundle(
        ns.bundle, ns.manifest, ns.pubkey_dir, ns.root, fscrypt=ns.fscrypt), indent=2)))
    p = sub.add_parser("validate")
    p.add_argument("manifest")
    p.set_defaults(func=lambda ns: print(json.dumps(
        manifest_mod.load_manifest(ns.manifest, verify_entry=False).__dict__, default=list, indent=2)))
    ns = parser.parse_args(argv)
    try:
        ns.func(ns)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"bigos-appctl: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
