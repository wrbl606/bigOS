# SPDX-License-Identifier: GPL-3.0-or-later
"""Add files to manifest-declared sandbox read-only directories.

An installed app's signed manifest may declare one or more ``files`` slots:

    "files": [{
      "id": "music",
      "directory": "/music",
      "access": "read-only",
      "accept": ["audio/*", ".mp3", ".flac", ".ogg", ".oga", ".opus", ".wav"]
    }]

bigOS keeps the host-side copies/links in a root-owned directory outside the
app's writable ``/data`` state tree; ``plan_sandbox()`` mounts each slot
read-only at its declared in-sandbox path.  This CLI is the first interface
for populating those slots; portals and cross-app sharing can build on the
same storage and manifest contract later.
"""
from __future__ import annotations

import argparse
import errno
import json
import mimetypes
import os
import secrets
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from . import accounts, manifest as manifest_mod, paths

DEFAULT_PUBKEY_DIR = paths.TRUSTED_KEYS_DIR


class FileImportError(RuntimeError):
    pass


def load_installed_manifest(
    app_id: str,
    root: str | Path = "/",
    *,
    verify: bool = True,
    pubkey_dir: str | Path | None = None,
    minisign: str | None = None,
) -> manifest_mod.Manifest:
    if not accounts.valid_app_id(app_id):
        raise FileImportError(f"invalid app id {app_id!r}")
    bundle = paths.under(root, f"{paths.APP_BUNDLES}/{app_id}")
    mp = bundle / "manifest.json"
    if not mp.is_file():
        raise FileImportError(f"app {app_id!r} is not installed ({mp} missing)")
    try:
        if verify:
            keys = Path(pubkey_dir) if pubkey_dir else paths.under(root, DEFAULT_PUBKEY_DIR)
            man = manifest_mod.load_verified_manifest(mp, keys, bundle_dir=bundle, minisign=minisign)
        else:
            man = manifest_mod.load_manifest(mp, bundle_dir=bundle)
    except (manifest_mod.ManifestError, OSError) as exc:
        raise FileImportError(str(exc)) from exc
    if man.app_id != app_id:
        raise FileImportError(f"manifest app_id {man.app_id!r} != {app_id!r}")
    return man


def select_slot(man: manifest_mod.Manifest, slot_id: str | None = None) -> manifest_mod.FileSlot:
    slots = man.files
    if not slots:
        raise FileImportError(f"app {man.app_id!r} declares no file slots")
    if slot_id is None:
        if len(slots) == 1:
            return slots[0]
        names = ", ".join(slot.id for slot in slots)
        raise FileImportError(f"app {man.app_id!r} has several file slots; choose --slot ({names})")
    for slot in slots:
        if slot.id == slot_id:
            return slot
    names = ", ".join(slot.id for slot in slots)
    raise FileImportError(f"unknown file slot {slot_id!r} for {man.app_id!r} (available: {names})")


def slot_host_dir(app_id: str, slot_id: str, root: str | Path = "/") -> Path:
    if not accounts.valid_app_id(app_id):
        raise FileImportError(f"invalid app id {app_id!r}")
    if not manifest_mod.FILE_SLOT_ID_RE.fullmatch(slot_id):
        raise FileImportError(f"invalid file slot id {slot_id!r}")
    return paths.under(root, f"{paths.APP_FILES}/{app_id}/{slot_id}")


def ensure_slot_dir(app_id: str, slot_id: str, root: str | Path = "/") -> Path:
    """Validate/create the host import directory for a slot.

    The storage root and per-app directories are created by bigos-appctl
    install.  The shell user owns the per-app/per-slot directories and can
    add or remove files without sudo; the sandbox still only sees a read-only
    bind mount.
    """
    slot_dir = slot_host_dir(app_id, slot_id, root)
    app_dir = slot_dir.parent
    app_files_dir = app_dir.parent
    euid = os.geteuid()
    shell_uid = accounts.shell_uid(root)
    shell_gid = accounts.shell_gid(root)
    for directory in (app_files_dir, app_dir, slot_dir):
        if directory.is_symlink():
            raise FileImportError(f"refusing symlink in import storage path: {directory}")
        if not directory.exists():
            try:
                directory.mkdir(mode=0o755)
            except OSError as exc:
                if directory == app_files_dir:
                    raise FileImportError(
                        f"file slot storage {app_files_dir} is missing; reinstall the app with bigos-appctl"
                    ) from exc
                raise FileImportError(f"cannot create import directory {directory}: {exc}") from exc
        if not directory.is_dir():
            raise FileImportError(f"import storage path is not a directory: {directory}")
        if euid == 0:
            if directory == app_files_dir:
                os.chown(directory, 0, 0)
            else:
                os.chown(directory, shell_uid, shell_gid)
            os.chmod(directory, 0o755)
        elif directory.stat().st_uid == euid:
            os.chmod(directory, 0o755)
    if euid != 0 and not os.access(slot_dir, os.W_OK):
        raise FileImportError(
            f"slot directory is not writable by the current user: {slot_dir}; "
            "reinstall the app with bigos-appctl"
        )
    return slot_dir


def detect_mime_type(path: str | Path) -> str | None:
    """Sniff common audio headers, then fall back to filename MIME mapping."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(64)
    except OSError:
        head = b""
    if head.startswith(b"fLaC"):
        return "audio/flac"
    if head.startswith(b"OggS"):
        if b"OpusHead" in head:
            return "audio/opus"
        return "audio/ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio/wav"
    if head.startswith(b"ID3") or (
        len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
    ):
        return "audio/mpeg"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "audio/mp4"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "audio/webm"
    return mimetypes.guess_type(str(path))[0]


def _preflight_source(src: Path, slot: manifest_mod.FileSlot, slot_dir: Path,
                      mode: str, replace: bool, seen: set[str]):
    name = src.name
    if not name or name in (".", "..") or "/" in name:
        raise FileImportError(f"invalid file name: {src}")
    if name in seen:
        raise FileImportError(f"duplicate destination file name in request: {name!r}")
    try:
        st = os.lstat(src)
    except OSError as exc:
        raise FileImportError(f"cannot access source {src}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise FileImportError(f"refusing symlink source: {src}")
    if not stat.S_ISREG(st.st_mode):
        raise FileImportError(f"source is not a regular file: {src}")
    mime = detect_mime_type(src)
    if not slot.accepts(name, mime):
        accepted = ", ".join(slot.accept)
        raise FileImportError(
            f"{src} is not accepted by slot {slot.id!r} "
            f"(detected {mime or 'unknown type'}; accepts {accepted})"
        )
    if mode == "link" and not (st.st_mode & stat.S_IROTH):
        raise FileImportError(
            f"{src} is not readable by the sandbox UID (mode {stat.S_IMODE(st.st_mode):04o}); "
            "use --mode copy"
        )
    dest = slot_dir / name
    if dest.exists() or dest.is_symlink():
        if not replace:
            raise FileImportError(f"destination already exists: {dest} (use --replace to overwrite)")
        try:
            if os.path.samefile(src, dest):
                raise FileImportError(f"source is already the destination: {src}")
        except OSError:
            pass
    seen.add(name)
    return name, dest, st, mime


def _atomic_copy_readonly(src: Path, dest: Path, slot_dir: Path, owner: tuple[int, int] | None = None) -> int:
    try:
        src_fd = os.open(src, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as exc:
        raise FileImportError(f"cannot open source {src}: {exc}") from exc
    tmp_name = None
    try:
        st = os.fstat(src_fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileImportError(f"source is no longer a regular file: {src}")
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".import-", dir=slot_dir)
        total = 0
        with os.fdopen(src_fd, "rb", closefd=False) as reader, os.fdopen(tmp_fd, "wb") as writer:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        if os.geteuid() == 0 and owner is not None:
            os.chown(tmp_name, owner[0], owner[1])
        os.chmod(tmp_name, 0o444)
        os.replace(tmp_name, dest)
        tmp_name = None
        return total
    finally:
        try:
            os.close(src_fd)
        except OSError:
            pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass


def _atomic_hardlink(src: Path, dest: Path, slot_dir: Path, expected_stat: os.stat_result) -> int:
    for _ in range(8):
        tmp = slot_dir / f".link-{os.getpid()}-{secrets.token_hex(6)}"
        try:
            os.link(src, tmp, follow_symlinks=False)
            break
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                raise FileImportError(
                    f"cannot hard-link {src}: different filesystem; use --mode copy"
                ) from exc
            raise FileImportError(f"cannot hard-link {src}: {exc}") from exc
    else:
        raise FileImportError(f"could not allocate a temporary link name for {src}")
    try:
        now = os.lstat(src)
        if (now.st_dev, now.st_ino) != (expected_stat.st_dev, expected_stat.st_ino):
            raise FileImportError(f"source changed while importing: {src}")
        linked = os.lstat(tmp)
        if not stat.S_ISREG(linked.st_mode):
            raise FileImportError(f"hard link is not a regular file: {src}")
        os.replace(tmp, dest)
        tmp = None
        return int(expected_stat.st_size)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass


def add_files(
    app_id: str,
    sources: list[str | os.PathLike[str]],
    *,
    mode: str = "copy",
    slot_id: str | None = None,
    replace: bool = False,
    root: str | Path = "/",
    verify: bool = True,
    pubkey_dir: str | Path | None = None,
    minisign: str | None = None,
) -> dict:
    if mode not in ("copy", "link"):
        raise FileImportError("mode must be 'copy' or 'link'")
    if not sources:
        raise FileImportError("no source files given")
    man = load_installed_manifest(app_id, root, verify=verify,
                                  pubkey_dir=pubkey_dir, minisign=minisign)
    slot = select_slot(man, slot_id)
    if slot.access != "read-only":
        raise FileImportError(f"slot {slot.id!r} has unsupported access mode {slot.access!r}")
    if accounts.uid_for_app(app_id, root) is None:
        raise FileImportError(f"app {app_id!r} has no allocated UID (install it with bigos-appctl)")
    slot_dir = ensure_slot_dir(app_id, slot.id, root)

    seen: set[str] = set()
    tasks = []
    for raw in sources:
        src = Path(raw)
        name, dest, st, mime = _preflight_source(src, slot, slot_dir, mode, replace, seen)
        tasks.append((src, name, dest, st, mime))

    copy_owner = ((accounts.shell_uid(root), accounts.shell_gid(root))
                  if os.geteuid() == 0 else None)
    added = []
    for src, name, dest, st, mime in tasks:
        if mode == "copy":
            size = _atomic_copy_readonly(src, dest, slot_dir, owner=copy_owner)
        else:
            size = _atomic_hardlink(src, dest, slot_dir, st)
        added.append({
            "name": name,
            "source": str(src),
            "host_path": str(dest),
            "sandbox_path": f"{slot.directory.rstrip('/')}/{name}",
            "mode": mode,
            "bytes": size,
            "mime_type": mime,
        })
    return {"app_id": app_id, "slot": slot.id, "directory": slot.directory,
            "access": slot.access, "files": added}


def list_files(
    app_id: str,
    *,
    slot_id: str | None = None,
    root: str | Path = "/",
    verify: bool = True,
    pubkey_dir: str | Path | None = None,
    minisign: str | None = None,
) -> dict:
    man = load_installed_manifest(app_id, root, verify=verify,
                                  pubkey_dir=pubkey_dir, minisign=minisign)
    slots = man.files
    if slot_id is not None:
        slots = (select_slot(man, slot_id),)
    result = []
    for slot in slots:
        slot_dir = slot_host_dir(app_id, slot.id, root)
        files = []
        if slot_dir.is_dir() and not slot_dir.is_symlink():
            for entry in sorted(slot_dir.iterdir(), key=lambda p: p.name):
                if entry.name.startswith(".import-") or entry.name.startswith(".link-"):
                    continue
                try:
                    st = entry.lstat()
                except OSError:
                    continue
                files.append({
                    "name": entry.name,
                    "path": f"{slot.directory.rstrip('/')}/{entry.name}",
                    "bytes": st.st_size,
                    "mode": f"{stat.S_IMODE(st.st_mode):04o}",
                    "links": st.st_nlink,
                    "mime_type": detect_mime_type(entry),
                })
        result.append({
            "id": slot.id,
            "directory": slot.directory,
            "access": slot.access,
            "accept": list(slot.accept),
            "files": files,
        })
    return {"app_id": app_id, "slots": result}


def remove_files(
    app_id: str,
    names: list[str],
    *,
    slot_id: str | None = None,
    root: str | Path = "/",
    verify: bool = True,
    pubkey_dir: str | Path | None = None,
    minisign: str | None = None,
) -> dict:
    if not names:
        raise FileImportError("no file names given")
    man = load_installed_manifest(app_id, root, verify=verify,
                                  pubkey_dir=pubkey_dir, minisign=minisign)
    slot = select_slot(man, slot_id)
    slot_dir = slot_host_dir(app_id, slot.id, root)
    removed, missing = [], []
    for raw in names:
        name = Path(str(raw)).name
        if name != str(raw) or name in ("", ".", ".."):
            raise FileImportError(f"invalid file name: {raw!r}")
        dest = slot_dir / name
        if not slot_dir.is_dir() or slot_dir.is_symlink():
            missing.append(name)
            continue
        try:
            st = dest.lstat()
        except FileNotFoundError:
            missing.append(name)
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            raise FileImportError(f"refusing to remove non-file: {dest}")
        dest.unlink()
        removed.append(name)
    return {"app_id": app_id, "slot": slot.id, "directory": slot.directory,
            "removed": removed, "missing": missing}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bigos-app-files",
        description="Add copy/link files into a sandbox app's manifest-declared directory",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="copy or hard-link files into an app sandbox")
    p_add.add_argument("app_id")
    p_add.add_argument("files", nargs="+")
    p_add.add_argument("--mode", choices=("copy", "link"), default="copy")
    p_add.add_argument("--slot")
    p_add.add_argument("--replace", action="store_true")
    p_add.add_argument("--root", default="/")
    p_add.add_argument("--pubkey-dir", default=None)
    p_add.add_argument("--minisign", default=None)

    p_list = sub.add_parser("list", help="list files available to an app sandbox")
    p_list.add_argument("app_id")
    p_list.add_argument("--slot")
    p_list.add_argument("--root", default="/")
    p_list.add_argument("--pubkey-dir", default=None)
    p_list.add_argument("--minisign", default=None)

    p_rm = sub.add_parser("remove", help="remove imported files from a slot")
    p_rm.add_argument("app_id")
    p_rm.add_argument("names", nargs="+")
    p_rm.add_argument("--slot")
    p_rm.add_argument("--root", default="/")
    p_rm.add_argument("--pubkey-dir", default=None)
    p_rm.add_argument("--minisign", default=None)

    ns = parser.parse_args(argv)
    try:
        # File slots are user-level functionality: the shell user owns the
        # per-app import directories and bigos-app-files needs no sudo.
        if ns.cmd == "add":
            result = add_files(ns.app_id, ns.files, mode=ns.mode, slot_id=ns.slot,
                               replace=ns.replace, root=ns.root,
                               pubkey_dir=ns.pubkey_dir, minisign=ns.minisign)
        elif ns.cmd == "list":
            result = list_files(ns.app_id, slot_id=ns.slot, root=ns.root,
                                pubkey_dir=ns.pubkey_dir, minisign=ns.minisign)
        else:
            result = remove_files(ns.app_id, ns.names, slot_id=ns.slot, root=ns.root,
                                  pubkey_dir=ns.pubkey_dir, minisign=ns.minisign)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"bigos-app-files: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
