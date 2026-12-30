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
import stat
import sys
from dataclasses import asdict
from pathlib import Path

from . import accounts, appdesktop, manifest as manifest_mod, paths


class InstallError(RuntimeError):
    pass


def _install_bundle_metadata(bundle: Path, root: str | Path) -> None:
    """Install signed app .desktop entries and icons for bigOS's app policy."""
    destinations = (
        ("share/applications", "usr/local/share/applications",
         (".desktop",)),
        ("share/icons", "usr/local/share/icons", (".svg", ".png")),
    )
    for src_rel, dst_rel, suffixes in destinations:
        src_root = bundle / src_rel
        if not src_root.is_dir():
            continue
        for src in sorted(src_root.rglob("*")):
            if not src.is_file() or src.is_symlink():
                continue
            if not any(src.name.endswith(s) for s in suffixes):
                continue
            rel = src.relative_to(src_root)
            if ".." in rel.parts:
                continue
            dst = paths.under(root, f"{dst_rel}/{rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            os.chown(dst, 0, 0)
            os.chmod(dst, 0o644)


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
    if os.geteuid() == 0:
        accounts.ensure_app_user(man.app_id, uid, root)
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
                if os.path.islink(fp):
                    continue
                os.chown(fp, 0, 0)
                mode = stat.S_IMODE(os.stat(fp).st_mode)
                # Executables (the Flutter/GTK runner, helpers) must stay
                # executable; app code otherwise ships read-only.
                os.chmod(fp, 0o555 if mode & 0o111 else 0o444)
        os.chmod(dest, 0o555)
        _install_bundle_metadata(dest, root)
        appdesktop.sync_desktop_entries(root)
    # Bind the systemd instance to this app's dedicated numeric UID/GID and
    # its private runtime directory. A Wayland client gets the socket bound
    # into that private directory because /run/user/<shell> is 0700.
    if os.geteuid() == 0:
        dropin = paths.under(root, f"etc/systemd/system/bigos-app@{man.app_id}.service.d/user.conf")
        dropin.parent.mkdir(parents=True, exist_ok=True)
        needs_bus = bool(man.dbus_session_talk or man.own_names)
        lines: list[str] = []
        if needs_bus:
            lines += [
                "[Unit]",
                f"Requires=bigos-dbus-proxy@{man.app_id}.service",
                f"After=bigos-dbus-proxy@{man.app_id}.service",
                "",
            ]
        lines += ["[Service]", f"User={uid}", f"Group={uid}",
                  f"RuntimeDirectory=bigos-app-{man.app_id}", "RuntimeDirectoryMode=0700"]
        shell_uid = accounts.shell_uid(root)
        if man.wayland:
            lines.append(
                f"BindPaths=/run/user/{shell_uid}/wayland-0:/run/bigos-app-{man.app_id}/wayland-0"
            )
        if man.pipewire:
            lines.append(
                f"BindPaths=/run/user/{shell_uid}/pipewire-0:/run/bigos-app-{man.app_id}/pipewire-0"
            )
        if needs_bus:
            # The proxy runs as the shell user (the session bus rejects other
            # UIDs); systemd bind-mounts its filtered socket into the app's
            # private runtime directory. The sandbox never sees the real bus.
            lines.append(
                f"BindPaths=/run/bigos-proxy-{man.app_id}/session.sock:"
                f"/run/bigos-app-{man.app_id}/xdg-session.sock"
            )
        dropin.write_text("\n".join(lines) + "\n")
        os.chmod(dropin, 0o644)
    state = accounts.state_dir(man.app_id, root)
    state.parent.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        # App UIDs must reach their own 0700 state dir; 0711 on the parent
        # allows traversal without listing other apps' directories.
        os.chmod(state.parent, 0o711)
    state.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(state, uid, uid)
    os.chmod(state, 0o700)
    # Root-owned import directories for manifest-declared files. They live
    # outside the app's writable /data so the sandbox can only see them via
    # the read-only bind in plan_sandbox().
    shell_uid = accounts.shell_uid(root)
    shell_gid = accounts.shell_gid(root)
    for slot in man.files:
        import_dir = paths.under(root, f"{paths.APP_FILES}/{man.app_id}/{slot.id}")
        app_files_dir = import_dir.parent.parent
        for directory in (app_files_dir, import_dir.parent, import_dir):
            directory.mkdir(parents=True, exist_ok=True)
            if os.geteuid() == 0:
                # The storage root stays root-owned so users cannot invent app
                # slots; the per-app and per-slot directories belong to the
                # shell user so bigos-app-files needs no sudo.
                if directory == app_files_dir:
                    os.chown(directory, 0, 0)
                else:
                    os.chown(directory, shell_uid, shell_gid)
            os.chmod(directory, 0o755)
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
        asdict(manifest_mod.load_manifest(ns.manifest, verify_entry=False)), indent=2)))
    ns = parser.parse_args(argv)
    try:
        ns.func(ns)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"bigos-appctl: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
