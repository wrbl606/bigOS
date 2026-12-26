# SPDX-License-Identifier: GPL-3.0-or-later
"""Signed bigOS app manifests and symbolic capability enums.

Manifest format: manifest.json + manifest.json.minisig.  Manifests never carry
raw D-Bus --talk/--call strings or filesystem bind specs; they name symbolic
capabilities which the launcher maps to fixed, reviewed sandbox/portal rules.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import accounts

IAL_INTERFACES = (
    "Device1", "Display1", "Power1", "Perf1", "Sleep1", "Sensors1", "Haptics1",
    "Lights1", "Modem1", "CallAudio1", "AudioDevice1", "Accel1", "Android1",
)

# Symbolic capability -> fixed policy. Never accept raw bus names from a manifest.
CAPABILITIES: dict[str, dict[str, Any]] = {
    "display.window": {"wayland": True},
    "audio.playback": {"pipewire": "playback"},
    "audio.capture": {"pipewire": "capture"},
    "microphone": {"pipewire": "capture"},
    "network.client": {"network": True},
    "notifications": {"session_talk": ["org.freedesktop.Notifications"]},
    "portal.filechooser": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "portal.documents": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "filesystem.document.read": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "filesystem.document.write": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "camera": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "location": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "clipboard": {"session_talk": ["org.freedesktop.portal.Desktop"], "portal": True},
    "media.control": {"session_talk": ["org.mpris.MediaPlayer2.bigos.mediad"]},
    "media.player": {"own_mpris": True},
    "updates.control": {"updates_socket": True},
    "contacts.read": {"system_talk": ["org.bigos.Contacts1"]},
    "sms.send": {"system_talk": ["org.bigos.Sms1"]},
    "call.logs.read": {"system_talk": ["org.bigos.CallLogs1"]},
}

# Interfaces a sandboxed app may request through default-deny D-Bus policy.
for _iface in IAL_INTERFACES:
    CAPABILITIES[f"ial.{_iface}.read"] = {"system_talk": ["org.ztos.ial"], "ial_read": [_iface]}
    CAPABILITIES[f"ial.{_iface}.write"] = {"system_talk": ["org.ztos.ial"], "ial_write": [_iface]}

# These are always denied by default for sandboxed applications, even if a
# capability map is later edited by mistake.
FORBIDDEN_BUS_NAMES = {
    "org.freedesktop.systemd1",
    "org.freedesktop.NetworkManager",
    "org.freedesktop.impl.portal.PermissionStore",
    "org.freedesktop.PolicyKit1",
    "org.freedesktop.login1",
}
FORBIDDEN_CAPABILITY_TEXT = ("--talk=", "--call=", "--own=", "--system-bus", "--filter")
APP_ID_RE = accounts.APP_ID_RE

# Manifest-declared in-sandbox file directories. The system layer creates a
# root-owned read-only import directory for each slot; the CLI copies or links
# only files matching `accept` into it.
FILE_SLOT_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{0,31}$")
FILE_ACCESS_MODES = ("read-only",)
FILE_SLOT_KEYS = frozenset({"id", "directory", "access", "accept"})
RESERVED_SANDBOX_PATHS = (
    "/app", "/usr", "/lib", "/lib64", "/bin", "/etc", "/proc", "/dev",
    "/sys", "/tmp", "/run", "/data",
)


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class FileSlot:
    """One manifest-declared read-only file landing directory in a sandbox."""
    id: str
    directory: str
    access: str
    accept: tuple[str, ...]

    def accepts(self, filename: str, mime_type: str | None) -> bool:
        name = filename.lower()
        mime = (mime_type or "").lower()
        for raw in self.accept:
            pattern = raw.lower()
            if "/" in pattern:
                if mime and fnmatch.fnmatch(mime, pattern):
                    return True
            elif pattern.startswith("."):
                if name.endswith(pattern):
                    return True
            elif fnmatch.fnmatch(name, pattern):
                return True
        return False


def _parse_file_slots(obj: dict[str, Any]) -> tuple[FileSlot, ...]:
    raw = obj.get("files")
    if raw is None:
        return ()
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        raise ManifestError("manifest.files must be a list of file slots")
    slots: list[FileSlot] = []
    seen_ids: set[str] = set()
    seen_dirs: set[str] = set()
    for index, item in enumerate(raw):
        where = f"manifest.files[{index}]"
        if not isinstance(item, dict):
            raise ManifestError(f"{where} must be an object")
        unknown = set(item) - FILE_SLOT_KEYS
        if unknown:
            raise ManifestError(f"{where} has unknown fields: {', '.join(sorted(unknown))}")
        slot_id = item.get("id")
        if not isinstance(slot_id, str) or not FILE_SLOT_ID_RE.fullmatch(slot_id):
            raise ManifestError(f"{where}.id is missing or invalid")
        if slot_id in seen_ids:
            raise ManifestError(f"duplicate file slot id {slot_id!r}")
        seen_ids.add(slot_id)
        directory = item.get("directory")
        if not isinstance(directory, str) or not directory or any(c in directory for c in "\n\r\0"):
            raise ManifestError(f"{where}.directory is missing or invalid")
        if not directory.startswith("/") or len(directory) > 128:
            raise ManifestError(f"{where}.directory must be a short absolute sandbox path")
        path = PurePosixPath(directory)
        if str(path) != directory or path == PurePosixPath("/") or ".." in path.parts:
            raise ManifestError(f"{where}.directory must be a normalized absolute path")
        for reserved in RESERVED_SANDBOX_PATHS:
            if directory == reserved or directory.startswith(reserved + "/"):
                raise ManifestError(f"{where}.directory may not overlap sandbox path {reserved}")
        if directory in seen_dirs:
            raise ManifestError(f"duplicate file slot directory {directory!r}")
        seen_dirs.add(directory)
        access = item.get("access")
        if access not in FILE_ACCESS_MODES:
            raise ManifestError(
                f"{where}.access must be one of {', '.join(FILE_ACCESS_MODES)}"
            )
        accept = item.get("accept")
        if not isinstance(accept, list) or not accept or any(
            not isinstance(pattern, str) or not pattern or len(pattern) > 64
            or any(c in pattern for c in "\n\r\0")
            for pattern in accept
        ):
            raise ManifestError(f"{where}.accept must be a non-empty list of MIME/extension patterns")
        slots.append(FileSlot(
            id=slot_id,
            directory=directory,
            access=access,
            accept=tuple(dict.fromkeys(p.lower() for p in accept)),
        ))
    return tuple(slots)


class SignatureError(ManifestError):
    pass


@dataclass(frozen=True)
class Manifest:
    app_id: str
    version: str
    entrypoint: str
    bundle: str
    capabilities: tuple[str, ...] = field(default_factory=tuple)
    name: str = ""
    description: str = ""
    worker: bool = False
    files: tuple[FileSlot, ...] = field(default_factory=tuple)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def network(self) -> bool:
        return "network.client" in self.capabilities

    @property
    def dbus_session_talk(self) -> tuple[str, ...]:
        names: list[str] = []
        for cap in self.capabilities:
            for name in CAPABILITIES[cap].get("session_talk", []):
                if name not in names:
                    names.append(name)
        return tuple(names)

    @property
    def dbus_system_talk(self) -> tuple[str, ...]:
        names: list[str] = []
        for cap in self.capabilities:
            for name in CAPABILITIES[cap].get("system_talk", []):
                if name not in names:
                    names.append(name)
        return tuple(names)

    @property
    def own_names(self) -> tuple[str, ...]:
        names: list[str] = []
        if "media.player" in self.capabilities:
            # Exact ownership only; never a wildcard.
            names.append(f"org.mpris.MediaPlayer2.{self.app_id}")
        return tuple(names)

    @property
    def wayland(self) -> bool:
        return "display.window" in self.capabilities

    @property
    def pipewire(self) -> str | None:
        if "audio.capture" in self.capabilities or "microphone" in self.capabilities:
            return "capture"
        if "audio.playback" in self.capabilities:
            return "playback"
        return None

    @property
    def updates_control(self) -> bool:
        return "updates.control" in self.capabilities

    def ial_permissions(self) -> dict[str, set[str]]:
        perms: dict[str, set[str]] = {}
        for cap in self.capabilities:
            for iface in CAPABILITIES[cap].get("ial_read", []):
                perms.setdefault(iface, set()).add("read")
            for iface in CAPABILITIES[cap].get("ial_write", []):
                perms.setdefault(iface, set()).add("write")
        return perms


def _check_no_raw_dbus(value: Any, where: str) -> None:
    if isinstance(value, str):
        low = value.lower()
        for token in FORBIDDEN_CAPABILITY_TEXT:
            if token in value or token in low:
                raise ManifestError(f"{where}: raw sandbox/D-Bus switches are forbidden ({token})")
        if re.match(r"^(unix|tcp|systemd):", low):
            raise ManifestError(f"{where}: raw bus address is forbidden")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_no_raw_dbus(k, f"{where}.key")
            _check_no_raw_dbus(v, f"{where}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _check_no_raw_dbus(v, f"{where}[{i}]")


def parse_manifest(obj: Any, bundle_dir: str | Path | None = None) -> Manifest:
    if not isinstance(obj, dict):
        raise ManifestError("manifest must be a JSON object")
    _check_no_raw_dbus(obj, "manifest")
    app_id = obj.get("app_id") or obj.get("id")
    if not isinstance(app_id, str) or not APP_ID_RE.fullmatch(app_id) or ".." in app_id:
        raise ManifestError("manifest.app_id is missing or invalid")
    version = obj.get("version")
    if not isinstance(version, str) or not version:
        raise ManifestError("manifest.version is required")
    entry = obj.get("entrypoint")
    if not isinstance(entry, str) or not entry or entry.startswith("/") or ".." in Path(entry).parts:
        raise ManifestError("manifest.entrypoint must be a relative path inside the bundle")
    bundle = obj.get("bundle", ".")
    if not isinstance(bundle, str) or bundle.startswith("/") or ".." in Path(bundle).parts:
        raise ManifestError("manifest.bundle must stay inside the app bundle")
    caps = obj.get("capabilities", [])
    if not isinstance(caps, list) or any(not isinstance(c, str) for c in caps):
        raise ManifestError("manifest.capabilities must be a list of symbolic names")
    for cap in caps:
        if cap not in CAPABILITIES:
            raise ManifestError(f"unknown capability {cap!r}: manifests use symbolic enums only")
    # Ensure the mapping itself cannot have drifted to a forbidden target.
    for cap in caps:
        for name in CAPABILITIES[cap].get("session_talk", []) + CAPABILITIES[cap].get("system_talk", []):
            if name in FORBIDDEN_BUS_NAMES:
                raise ManifestError(f"capability {cap!r} would expose forbidden bus name {name}")
        for name in CAPABILITIES[cap].get("own_mpris", []) if isinstance(CAPABILITIES[cap].get("own_mpris"), list) else []:
            if name in FORBIDDEN_BUS_NAMES:
                raise ManifestError(f"capability {cap!r} would own forbidden name {name}")
    if bundle_dir is not None:
        base = Path(bundle_dir).resolve()
        target = (base / bundle / entry).resolve()
        if not target.is_relative_to(base):
            raise ManifestError("entrypoint escapes the app bundle")
    manifest = Manifest(
        app_id=app_id,
        version=version,
        entrypoint=entry,
        bundle=bundle,
        capabilities=tuple(dict.fromkeys(caps)),
        name=str(obj.get("name", "")),
        description=str(obj.get("description", "")),
        worker=bool(obj.get("worker", False)),
        files=_parse_file_slots(obj),
        extra={k: v for k, v in obj.items() if k not in {
            "app_id", "id", "version", "entrypoint", "bundle", "capabilities",
            "name", "description", "worker", "files",
        }},
    )
    return manifest


def load_manifest(path: str | Path, bundle_dir: str | Path | None = None, verify_entry: bool = True) -> Manifest:
    path = Path(path)
    try:
        obj = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read manifest {path}: {exc}") from exc
    bundle = Path(bundle_dir) if bundle_dir is not None else (path.parent if verify_entry else None)
    return parse_manifest(obj, bundle)


def signature_path(manifest_path: str | Path) -> Path:
    path = Path(manifest_path)
    return path.with_name(path.name + ".minisig")


def verify_signature(manifest_path: str | Path, pubkey_dir: str | Path,
                     minisign: str | None = None) -> Path:
    """Verify manifest.json.minisig against at least one trusted public key."""
    manifest_path = Path(manifest_path)
    sig = signature_path(manifest_path)
    if not sig.is_file():
        raise SignatureError(f"missing signature {sig.name}")
    key_dir = Path(pubkey_dir)
    keys = sorted(key_dir.glob("*.pub")) if key_dir.is_dir() else []
    if not keys:
        raise SignatureError(f"no trusted signing keys in {key_dir}")
    tool = minisign or os.environ.get("MINISIGN") or shutil.which("minisign")
    if not tool:
        # Fail closed: never run an unsigned manifest just because the verifier is absent.
        raise SignatureError("minisign is not installed; refusing to launch an unverified app")
    for key in keys:
        try:
            res = subprocess.run([tool, "-Vm", str(manifest_path), "-p", str(key)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0:
            return key
    raise SignatureError("manifest signature did not verify with any trusted key")


def load_verified_manifest(manifest_path: str | Path, pubkey_dir: str | Path,
                           bundle_dir: str | Path | None = None,
                           minisign: str | None = None) -> Manifest:
    verify_signature(manifest_path, pubkey_dir, minisign=minisign)
    return load_manifest(manifest_path, bundle_dir=bundle_dir)
