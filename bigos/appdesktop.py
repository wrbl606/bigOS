# SPDX-License-Identifier: GPL-3.0-or-later
"""Application launcher policy: only signed bigOS app bundles are visible.

Unsandboxed package desktop entries may still exist under /usr/share so
system components and the shell can resolve them internally, but bigOS hides
them from the user's application menu with NoDisplay overrides in
/usr/local/share/applications.  Installed signed bigOS bundles (and, in the
dev profile only, the approved terminal) stay visible.

Run by bigos-app-policy.service at boot and by bigos-appctl after install.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from . import paths, profile as profile_mod

DEV_ALLOWED_UNSANDBOXED = ("org.gnome.Console.desktop",)


def installed_bundle_desktops(root: str | Path = "/") -> dict[str, Path]:
    """Map desktop-entry relative path -> source bundle file for installed apps."""
    bundles = paths.under(root, paths.APP_BUNDLES)
    found: dict[str, Path] = {}
    if not bundles.is_dir():
        return found
    for app_dir in sorted(bundles.iterdir(), key=lambda p: p.name):
        if not app_dir.is_dir() or app_dir.is_symlink():
            continue
        if not (app_dir / "manifest.json").is_file():
            continue
        applications = app_dir / "share" / "applications"
        if not applications.is_dir():
            continue
        for src in sorted(applications.rglob("*.desktop")):
            if not src.is_file() or src.is_symlink():
                continue
            rel = src.relative_to(applications)
            if ".." in rel.parts:
                continue
            found[rel.as_posix()] = src
    return found


def _desktop_files(directory: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not directory.is_dir():
        return found
    for path in sorted(directory.rglob("*.desktop")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(directory)
        if ".." in rel.parts:
            continue
        found[rel.as_posix()] = path
    return found


def hide_desktop_text(text: str) -> str:
    """Return a desktop file with NoDisplay=true in its [Desktop Entry] group."""
    lines = text.splitlines()
    out: list[str] = []
    in_main = False
    seen_main = False
    replaced = False
    for line in lines:
        if line.lstrip().startswith("["):
            if in_main and not replaced:
                out.append("NoDisplay=true")
                replaced = True
            in_main = line.strip() == "[Desktop Entry]"
            seen_main |= in_main
            out.append(line)
            continue
        if in_main and line.startswith("NoDisplay="):
            if not replaced:
                out.append("NoDisplay=true")
                replaced = True
            continue
        out.append(line)
    if in_main and not replaced:
        out.append("NoDisplay=true")
        replaced = True
    if not seen_main:
        return text
    if not replaced:
        out.insert(0, "NoDisplay=true")
    return "\n".join(out) + "\n"


def _write_atomic(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        dest.unlink()
    fd, tmp = tempfile.mkstemp(prefix=".desktop-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.geteuid() == 0:
            os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
        tmp = ""
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass


def sync_desktop_entries(
    root: str | Path = "/",
    *,
    profile_name: str | None = None,
) -> dict:
    rootp = Path(root)
    profile_name = profile_name or profile_mod.current_profile(rootp)
    if profile_name not in profile_mod.PROFILES:
        raise ValueError(f"unknown profile {profile_name!r}")
    system_dir = rootp / "usr/share/applications"
    local_dir = rootp / "usr/local/share/applications"
    local_dir.mkdir(parents=True, exist_ok=True)
    bundle_map = installed_bundle_desktops(rootp)
    allowed = set(bundle_map)
    if profile_name == profile_mod.DEV:
        allowed.update(DEV_ALLOWED_UNSANDBOXED)
    system_files = _desktop_files(system_dir)
    local_files = _desktop_files(local_dir)

    visible: list[str] = []
    hidden: list[str] = []

    # Keep every installed bigOS bundle entry visible and current.
    for rel, src in bundle_map.items():
        dest = local_dir / rel
        data = src.read_bytes()
        try:
            current = dest.read_bytes() if dest.is_file() and not dest.is_symlink() else None
        except OSError:
            current = None
        if current != data:
            _write_atomic(dest, data)
        visible.append(rel)

    # Every other desktop entry is hidden unless it is the dev terminal.
    other = (set(system_files) | set(local_files)) - set(bundle_map)
    for rel in sorted(other):
        dest = local_dir / rel
        if rel in allowed:
            # Dev terminal: make sure no local shadow hides the system entry.
            if rel in system_files and dest.exists() and not dest.is_symlink():
                dest.unlink()
            visible.append(rel)
            continue
        source = system_files.get(rel) or local_files.get(rel)
        if source is None:
            continue
        try:
            text = source.read_text()
        except OSError:
            continue
        hidden_text = hide_desktop_text(text)
        need_write = True
        if rel not in system_files and dest.is_file() and not dest.is_symlink():
            try:
                need_write = dest.read_text() != hidden_text
            except OSError:
                need_write = True
        if need_write:
            _write_atomic(dest, hidden_text.encode())
        hidden.append(rel)

    return {
        "profile": profile_name,
        "visible": sorted(visible),
        "hidden_count": len(hidden),
        "hidden": sorted(hidden),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bigos-app-policy",
        description="Apply the bigOS launcher policy (only bigOS apps, dev terminal)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_sync = sub.add_parser("sync", help="synchronize application desktop entries")
    p_sync.add_argument("--root", default="/")
    p_sync.add_argument("--profile", choices=profile_mod.PROFILES, default=None)
    ns = parser.parse_args(argv)
    try:
        if ns.cmd == "sync":
            result = sync_desktop_entries(ns.root, profile_name=ns.profile)
        else:
            parser.error("unknown command")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"bigos-app-policy: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
