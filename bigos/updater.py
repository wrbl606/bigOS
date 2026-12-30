# SPDX-License-Identifier: GPL-3.0-or-later
"""bigOS signed update channel: manifests, staging, and the update engine.

The shell user and sandboxed apps never run pacman or touch boot partitions.
A root daemon (bigos/updater_daemon.py) owns the update transaction: fetch a
minisign-verified release manifest for this channel and device, verify and
stage every artifact, then install packages / boot artifacts and record the
new version.  This module keeps the parsing, verification and state machine
free of socket/DBus concerns so it is unit-testable on the host.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import accounts, manifest as app_manifest, paths
from .version import vercmp

PROTOCOL_VERSION = 1
DEFAULT_SOCKET = "/run/bigos-updates/updates.sock"
DEFAULT_CONFIG = "etc/bigos/update.conf"
DEFAULT_KEYS_DIR = "etc/bigos/update-keys"
DEFAULT_DEVICE_FILE = "etc/bigos/device"
DEFAULT_VERSION_FILE = "etc/bigos/version"
DEFAULT_STATE_DIR = "var/lib/bigos/updates"
DEFAULT_LOG_FILE = "var/log/bigos-update.log"
DEFAULT_STAGING_DIR = "var/lib/bigos/updates/staged"

CAPABILITY = "updates.control"
TRANSIENT_PHASES = ("checking", "downloading", "installing")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~^:-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,127}$")
KINDS = ("package", "boot")
MAX_MANIFEST_BYTES = 256 * 1024
MAX_SIGNATURE_BYTES = 16 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024 * 1024
FETCH_TIMEOUT_S = 30


class UpdateError(RuntimeError):
    pass


class ManifestError(UpdateError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class UpdateConfig:
    root: str = "/"
    channel_url: str = ""
    target: str = ""
    pubkey_dir: str = ""
    current_version: str = ""
    state_dir: str = ""
    staging_dir: str = ""
    log_file: str = ""
    version_file: str = ""
    boot_device: str = ""
    pacman: str = "pacman"
    minisign: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.channel_url.strip())

    @property
    def channel(self) -> str:
        url = self.channel_url.strip()
        if not url:
            return ""
        parsed = urllib.parse.urlparse(url)
        parts = [p for p in parsed.path.split("/") if p]
        # .../<channel>/manifest.json or .../<channel>/<target>/manifest.json
        return parts[-2] if len(parts) >= 2 and parts[-1].startswith("manifest") else (parts[-1] if parts else "")


def _under(root: str, path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() and root == "/" else Path(root) / path.lstrip("/")


def _read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return default


def _parse_conf(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if re.fullmatch(r"[a-z][a-z0-9_]*", key):
            values[key] = value
    return values


_LEGACY_TARGETS = {"starlte": "samsung-starlte", "qemu": "qemu-virt"}


def _target_from_root(root: Path, conf: dict[str, str]) -> str:
    if conf.get("target"):
        return conf["target"]
    value = _read_text(root / DEFAULT_DEVICE_FILE)
    if not value:
        value = _read_text(root / "etc/ztos/target")
    return _LEGACY_TARGETS.get(value, value)


def load_update_config(root: str | Path = "/", env: dict[str, str] | None = None) -> UpdateConfig:
    """Read /etc/bigos/update.conf plus build/device identity files."""
    env = dict(os.environ if env is None else env)
    rootp = Path(root)
    conf = _parse_conf(rootp / DEFAULT_CONFIG)
    current_version = (
        env.get("BIGOS_UPDATE_VERSION")
        or conf.get("current_version")
        or _read_text(rootp / DEFAULT_VERSION_FILE)
    )
    if not current_version:
        current_version = _read_text(rootp / "etc/ztos/version") or _read_text(rootp / "VERSION") or "0.0.0"
    channel_url = env.get("BIGOS_UPDATE_URL") or conf.get("channel_url", "")
    target = env.get("BIGOS_UPDATE_TARGET") or _target_from_root(rootp, conf)
    pubkey_dir = env.get("BIGOS_UPDATE_KEYS") or conf.get("pubkey_dir") or str(rootp / DEFAULT_KEYS_DIR)
    state_dir = env.get("BIGOS_UPDATE_STATE") or conf.get("state_dir") or str(rootp / DEFAULT_STATE_DIR)
    staging_dir = conf.get("staging_dir") or str(Path(state_dir) / "staged")
    log_file = env.get("BIGOS_UPDATE_LOG") or conf.get("log_file") or str(rootp / DEFAULT_LOG_FILE)
    version_file = conf.get("version_file") or str(rootp / DEFAULT_VERSION_FILE)
    boot_device = conf.get("boot_device", "")
    pacman = env.get("BIGOS_PACMAN") or conf.get("pacman") or "pacman"
    minisign = env.get("MINISIGN") or None
    return UpdateConfig(
        root=str(rootp),
        channel_url=channel_url,
        target=target,
        pubkey_dir=pubkey_dir,
        current_version=current_version,
        state_dir=state_dir,
        staging_dir=staging_dir,
        log_file=log_file,
        version_file=version_file,
        boot_device=boot_device,
        pacman=pacman,
        minisign=minisign,
    )


@dataclass(frozen=True)
class Artifact:
    kind: str
    name: str
    url: str
    sha256: str
    size: int
    filename: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "url": self.url,
            "sha256": self.sha256,
            "size": self.size,
            "filename": self.filename,
        }


@dataclass(frozen=True)
class Release:
    schema: int
    target: str
    channel: str
    version: str
    min_version: str = ""
    notes: str = ""
    created_at: str = ""
    reboot_required: bool = False
    artifacts: tuple[Artifact, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "target": self.target,
            "channel": self.channel,
            "version": self.version,
            "min_version": self.min_version,
            "notes": self.notes,
            "created_at": self.created_at,
            "reboot_required": self.reboot_required,
            "artifacts": [a.to_dict() for a in self.artifacts],
        }


def _safe_filename(name: str) -> bool:
    return bool(NAME_RE.fullmatch(name)) and name not in (".", "..") and "/" not in name and "\\" not in name


def parse_release(obj: Any, *, target: str | None = None) -> Release:
    if not isinstance(obj, dict):
        raise ManifestError("manifest must be a JSON object")
    if obj.get("schema") != 1:
        raise ManifestError("unsupported update manifest schema (expected 1)")
    rtarget = obj.get("target")
    if not isinstance(rtarget, str) or not rtarget or not _safe_filename(rtarget):
        raise ManifestError("manifest target is missing or invalid")
    if target and rtarget != target:
        raise ManifestError(f"manifest is for target {rtarget!r}, this device is {target!r}")
    channel = obj.get("channel", "")
    if not isinstance(channel, str) or (channel and not _safe_filename(channel)):
        raise ManifestError("manifest channel is invalid")
    version = obj.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ManifestError("manifest version is missing or invalid")
    min_version = obj.get("min_version", "")
    if min_version and (not isinstance(min_version, str) or not VERSION_RE.fullmatch(min_version)):
        raise ManifestError("manifest min_version is invalid")
    notes = obj.get("notes", "")
    if not isinstance(notes, str):
        raise ManifestError("manifest notes must be a string")
    if len(notes) > 16000:
        raise ManifestError("manifest notes are too long")
    created_at = obj.get("created_at", "")
    if not isinstance(created_at, str):
        raise ManifestError("manifest created_at must be a string")
    reboot_required = obj.get("reboot_required", False)
    if not isinstance(reboot_required, bool):
        raise ManifestError("manifest reboot_required must be a boolean")
    raw_artifacts = obj.get("artifacts", [])
    if not isinstance(raw_artifacts, list) or len(raw_artifacts) > 64:
        raise ManifestError("manifest artifacts must be a list (max 64)")
    artifacts: list[Artifact] = []
    seen_names: set[str] = set()
    for i, item in enumerate(raw_artifacts):
        if not isinstance(item, dict):
            raise ManifestError(f"artifact {i} must be an object")
        kind = item.get("kind")
        if kind not in KINDS:
            raise ManifestError(f"artifact {i}: unsupported kind {kind!r}")
        name = item.get("name")
        if not isinstance(name, str) or not _safe_filename(name) or name in seen_names:
            raise ManifestError(f"artifact {i}: invalid or duplicate name")
        filename = item.get("filename", name)
        if not isinstance(filename, str) or not _safe_filename(filename):
            raise ManifestError(f"artifact {i}: invalid filename")
        if kind == "package" and not filename.endswith((".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz")):
            raise ManifestError(f"artifact {name!r}: package artifacts must be Arch package files")
        if kind == "boot" and not filename.endswith(".img"):
            raise ManifestError(f"artifact {name!r}: boot artifacts must be .img images")
        url = item.get("url")
        if not isinstance(url, str) or not url or any(ch.isspace() for ch in url) or len(url) > 2048:
            raise ManifestError(f"artifact {name!r}: invalid url")
        sha256 = item.get("sha256")
        if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256.lower()):
            raise ManifestError(f"artifact {name!r}: sha256 must be 64 hex characters")
        size = item.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0 or size > MAX_ARTIFACT_BYTES:
            raise ManifestError(f"artifact {name!r}: size is invalid")
        seen_names.add(name)
        artifacts.append(Artifact(kind=kind, name=name, url=url, sha256=sha256.lower(),
                                  size=size, filename=filename))
    return Release(schema=1, target=rtarget, channel=channel, version=version,
                   min_version=min_version, notes=notes, created_at=created_at,
                   reboot_required=reboot_required, artifacts=tuple(artifacts))


def _check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http", "file"):
        raise UpdateError(f"unsupported update URL scheme {parsed.scheme!r} (use https or file for local testing)")
    if parsed.scheme in ("http", "https") and not parsed.netloc:
        raise UpdateError("update URL has no host")


def _fetch_limited(url: str, limit: int, timeout: int = FETCH_TIMEOUT_S) -> bytes:
    _check_url(url)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = resp.read(limit + 1)
    except Exception as exc:  # noqa: BLE001 - urllib raises several types
        raise UpdateError(f"could not fetch {url}: {exc}") from exc
    if len(data) > limit:
        raise UpdateError(f"response from {url} exceeds {limit} bytes")
    return data


def _download_to(url: str, dest: Path, expected_size: int, expected_sha256: str,
                 progress: Callable[[int], None] | None = None,
                 timeout: int = FETCH_TIMEOUT_S) -> tuple[int, str]:
    _check_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    part = dest.with_name(dest.name + ".part")
    try:
        part.unlink()
    except FileNotFoundError:
        pass
    digest = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp, open(part, "wb") as out:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    raise UpdateError(f"artifact at {url} is larger than manifest size {expected_size}")
                digest.update(chunk)
                out.write(chunk)
                if progress:
                    progress(total)
            out.flush()
            os.fsync(out.fileno())
        if total != expected_size:
            raise UpdateError(f"artifact size mismatch for {url}: got {total}, expected {expected_size}")
        actual = digest.hexdigest()
        if actual != expected_sha256:
            raise UpdateError(f"sha256 mismatch for {url}: got {actual}, expected {expected_sha256}")
        os.chmod(part, 0o644)
        os.replace(part, dest)
    except Exception:
        try:
            part.unlink()
        except FileNotFoundError:
            pass
        raise
    return total, actual


def resolve_artifact_url(manifest_url: str, artifact_url: str) -> str:
    return urllib.parse.urljoin(manifest_url, artifact_url)


def verify_update_manifest(manifest_bytes: bytes, signature_bytes: bytes,
                           pubkey_dir: str | Path, minisign: str | None = None) -> Path:
    """Write the pair to a private directory and verify with minisign.

    Reuses bigos.manifest.verify_signature so both app and update signing
    fail closed (no keys or no verifier is an error). Returns the key used.
    """
    key_dir = Path(pubkey_dir)
    if not key_dir.is_dir():
        raise UpdateError(f"update key directory does not exist: {key_dir}")
    with tempfile.TemporaryDirectory(prefix="bigos-update-verify-") as tmp:
        p = Path(tmp)
        m = p / "manifest.json"
        s = p / "manifest.json.minisig"
        m.write_bytes(manifest_bytes)
        s.write_bytes(signature_bytes)
        try:
            return app_manifest.verify_signature(m, key_dir, minisign=minisign)
        except app_manifest.SignatureError as exc:
            raise UpdateError(str(exc)) from exc


def fetch_release(config: UpdateConfig) -> tuple[Release, dict[str, Any], str]:
    if not config.configured:
        raise UpdateError("no update channel is configured")
    manifest_url = config.channel_url.strip()
    _check_url(manifest_url)
    if not urllib.parse.urlparse(manifest_url).path.endswith(".json"):
        raise UpdateError("update channel URL must point to a .json manifest")
    manifest_bytes = _fetch_limited(manifest_url, MAX_MANIFEST_BYTES)
    signature_bytes = _fetch_limited(manifest_url + ".minisig", MAX_SIGNATURE_BYTES)
    verify_update_manifest(manifest_bytes, signature_bytes, config.pubkey_dir, config.minisign)
    try:
        obj = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
    release = parse_release(obj, target=config.target or None)
    if config.current_version and release.min_version:
        if vercmp(config.current_version, release.min_version) < 0:
            raise ManifestError(
                f"release {release.version} requires at least {release.min_version}; "
                f"installed version is {config.current_version}"
            )
    return release, obj, manifest_url


def _state_defaults(config: UpdateConfig) -> dict[str, Any]:
    return {
        "phase": "idle" if config.configured else "not_configured",
        "current_version": config.current_version,
        "installed_version": None,
        "target": config.target,
        "channel": config.channel,
        "channel_url": config.channel_url if config.configured else "",
        "available": None,
        "manifest_url": None,
        "staged": None,
        "progress": None,
        "error": None,
        "message": "" if config.configured else "No update channel is configured on this device.",
        "last_checked": None,
        "last_updated": _utc_now(),
        "reboot_required": False,
    }


class UpdateEngine:
    """State machine behind bigos-updated; one operation at a time."""

    def __init__(self, config: UpdateConfig, *,
                 runner: Callable[..., Any] = subprocess.run,
                 clock: Callable[[], float] = time.time) -> None:
        self.config = config
        self.runner = runner
        self.clock = clock
        self._op_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self.state_dir = Path(config.state_dir)
        self.staging_dir = Path(config.staging_dir)
        self.log_file = Path(config.log_file)
        self.state_file = self.state_dir / "state.json"
        self.state = _state_defaults(config)
        self._load_state()
        with self._state_lock:
            self.state["current_version"] = config.current_version
            self.state["target"] = config.target
            self.state["channel"] = config.channel
            self.state["channel_url"] = config.channel_url if config.configured else ""
            if self.state.get("phase") in TRANSIENT_PHASES:
                self.state["phase"] = "error"
                self.state["error"] = "previous update operation was interrupted"
                self.state["progress"] = None
            if not config.configured and self.state.get("phase") in ("idle", "up_to_date"):
                self.state["phase"] = "not_configured"
                self.state["message"] = "No update channel is configured on this device."
            self.state["last_updated"] = _utc_now()
            self._save_state_locked()

    # ---- state persistence ------------------------------------------------
    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_file.read_text())
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        base = _state_defaults(self.config)
        base.update({k: v for k, v in data.items() if k in base})
        self.state = base

    def _save_state_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
            tmp = self.state_file.with_name(".state.json.new")
            data = json.dumps(self.state, indent=2, sort_keys=True) + "\n"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o644)
            with os.fdopen(fd, "w") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, self.state_file)
        except OSError:
            # Status remains available in memory even if the disk is full/RO.
            pass

    def _update(self, **changes: Any) -> None:
        with self._state_lock:
            self.state.update(changes)
            self.state["last_updated"] = _utc_now()
            self._save_state_locked()

    def _log(self, message: str) -> None:
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            stamp = _utc_now()
            with open(self.log_file, "a", encoding="utf-8") as out:
                for line in message.rstrip("\n").splitlines() or [""]:
                    out.write(f"{stamp} {line}\n")
        except OSError:
            pass

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            out = copy.deepcopy(self.state)
        out["protocol"] = PROTOCOL_VERSION
        out["busy"] = self._op_lock.locked() and out.get("phase") in TRANSIENT_PHASES
        out["channel_configured"] = self.config.configured
        return out

    def _fail(self, message: str) -> dict[str, Any]:
        self._log(f"error: {message}")
        self._update(phase="error", error=message, progress=None)
        return self.status()

    # ---- check ------------------------------------------------------------
    def check(self) -> dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            return self._fail("an update operation is already running")
        try:
            if not self.config.configured:
                self._update(phase="not_configured", error=None,
                             message="No update channel is configured on this device.",
                             last_checked=_utc_now())
                return self.status()
            self._update(phase="checking", progress=None, error=None, message="Checking for updates…",
                         available=None, last_checked=_utc_now())
            try:
                release, manifest_dict, manifest_url = fetch_release(self.config)
            except Exception as exc:  # noqa: BLE001
                return self._fail(str(exc))
            current = self.config.current_version or self.state.get("current_version") or "0.0.0"
            cmp = vercmp(release.version, current)
            if cmp < 0:
                return self._fail(
                    f"channel release {release.version} is older than installed version {current}; refusing downgrade"
                )
            if cmp == 0:
                self._log(f"check: up to date at {current}")
                self._update(phase="up_to_date", error=None, available=None,
                             channel=release.channel or self.state.get("channel", ""),
                             message=f"bigOS {current} is up to date.",
                             staged=self.state.get("staged") if (
                                 isinstance(self.state.get("staged"), dict) and
                                 self.state["staged"].get("version") == release.version) else None)
                return self.status()
            self._log(f"check: {release.version} available (installed {current})")
            staged = self.state.get("staged")
            if isinstance(staged, dict) and staged.get("version") != release.version:
                staged = None
            self._update(phase="update_available", error=None,
                         available=release.to_dict(), manifest_url=manifest_url,
                         channel=release.channel or self.state.get("channel", ""),
                         message=f"Version {release.version} is available.",
                         staged=staged)
            return self.status()
        finally:
            self._op_lock.release()

    # ---- download / stage -------------------------------------------------
    def download(self) -> dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            return self._fail("an update operation is already running")
        try:
            available = self.state.get("available")
            if not isinstance(available, dict):
                return self._fail("no update is available; check for updates first")
            try:
                release = parse_release(available, target=self.config.target or None)
            except Exception as exc:  # noqa: BLE001
                return self._fail(str(exc))
            manifest_url = self.state.get("manifest_url") or self.config.channel_url
            if not manifest_url:
                return self._fail("no manifest URL is recorded for this release")
            staged = self.state.get("staged")
            stage_dir = self.staging_dir / release.version
            if (isinstance(staged, dict) and staged.get("version") == release.version and
                    self._staged_files_ok(release, stage_dir)):
                self._update(phase="staged", progress=1.0, error=None,
                             message=f"Version {release.version} is ready to install.")
                return self.status()
            self._update(phase="downloading", progress=0.0, error=None,
                         message=f"Downloading {release.version}…")
            try:
                if stage_dir.exists():
                    shutil.rmtree(stage_dir)
                stage_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
                total_expected = sum(a.size for a in release.artifacts)
                total_done = 0
                last_saved = 0.0
                for artifact in release.artifacts:
                    url = resolve_artifact_url(manifest_url, artifact.url)
                    dest = stage_dir / artifact.filename
                    self._log(f"download {artifact.name} from {url} -> {dest}")

                    def progress(n: int, _a=artifact) -> None:
                        nonlocal total_done, last_saved
                        done = total_done + n
                        if total_expected > 0:
                            pct = max(0.0, min(1.0, done / total_expected))
                        else:
                            pct = 0.0
                        now = self.clock()
                        with self._state_lock:
                            self.state["progress"] = pct
                        if now - last_saved >= 0.25 or n >= _a.size:
                            last_saved = now
                            with self._state_lock:
                                self._save_state_locked()

                    size, _digest = _download_to(url, dest, artifact.size, artifact.sha256, progress)
                    total_done += size
                    with self._state_lock:
                        self.state["progress"] = (total_done / total_expected
                                                  if total_expected > 0 else 0.0)
                        self._save_state_locked()
                staged_state = {
                    "version": release.version,
                    "artifacts": [
                        {"name": a.name, "kind": a.kind, "filename": a.filename,
                         "sha256": a.sha256, "size": a.size}
                        for a in release.artifacts
                    ],
                }
                self._log(f"staged {release.version}: {len(release.artifacts)} artifact(s)")
                self._update(phase="staged", progress=1.0, error=None,
                             staged=staged_state,
                             message=f"Version {release.version} is ready to install.")
            except Exception as exc:  # noqa: BLE001
                return self._fail(str(exc))
            return self.status()
        finally:
            self._op_lock.release()

    def _staged_files_ok(self, release: Release, stage_dir: Path) -> bool:
        if not stage_dir.is_dir():
            return False
        for artifact in release.artifacts:
            path = stage_dir / artifact.filename
            try:
                st = path.stat()
            except OSError:
                return False
            if not stat.S_ISREG(st.st_mode) or st.st_size != artifact.size:
                return False
        return True

    def _verify_staged_digests(self, release: Release, stage_dir: Path) -> list[Path]:
        paths_out: list[Path] = []
        for artifact in release.artifacts:
            path = stage_dir / artifact.filename
            if path.is_symlink() or not path.is_file():
                raise UpdateError(f"staged artifact missing: {artifact.name}")
            h = hashlib.sha256()
            size = 0
            with open(path, "rb") as src:
                while True:
                    chunk = src.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    h.update(chunk)
            if size != artifact.size or h.hexdigest() != artifact.sha256:
                raise UpdateError(f"staged artifact {artifact.name} no longer matches its manifest hash")
            paths_out.append(path)
        return paths_out

    # ---- apply ------------------------------------------------------------
    def apply(self) -> dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            return self._fail("an update operation is already running")
        try:
            staged = self.state.get("staged")
            available = self.state.get("available")
            if not isinstance(staged, dict) or not isinstance(available, dict):
                return self._fail("no staged update; download an update first")
            if self.state.get("phase") != "staged":
                return self._fail("update is not fully staged")
            try:
                release = parse_release(available, target=self.config.target or None)
            except Exception as exc:  # noqa: BLE001
                return self._fail(str(exc))
            if staged.get("version") != release.version:
                return self._fail("staged release does not match the available release")
            stage_dir = self.staging_dir / release.version
            self._update(phase="installing", progress=0.0, error=None,
                         message=f"Installing {release.version}…")
            try:
                staged_paths = self._verify_staged_digests(release, stage_dir)
                packages = [p for a, p in zip(release.artifacts, staged_paths) if a.kind == "package"]
                boots = [p for a, p in zip(release.artifacts, staged_paths) if a.kind == "boot"]
                if boots and not self.config.boot_device:
                    raise UpdateError("release contains a boot image but no boot_device is configured")
                if packages:
                    cmd = [self.config.pacman, "-U", "--noconfirm", "--needed", *[str(p) for p in packages]]
                    self._log("apply packages: " + " ".join(cmd))
                    result = self.runner(cmd, capture_output=True, text=True, timeout=1800)
                    output = (getattr(result, "stdout", "") or "") + (getattr(result, "stderr", "") or "")
                    if output:
                        self._log(output)
                    if getattr(result, "returncode", 1) != 0:
                        tail = " | ".join(output.strip().splitlines()[-3:])
                        raise UpdateError(f"package installation failed (exit {result.returncode}): {tail}")
                for boot in boots:
                    self._log(f"write boot image {boot} -> {self.config.boot_device}")
                    with open(boot, "rb") as src:
                        fd = os.open(self.config.boot_device, os.O_WRONLY | os.O_SYNC)
                        try:
                            while True:
                                chunk = src.read(1024 * 1024)
                                if not chunk:
                                    break
                                os.write(fd, chunk)
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                # Record the new version only after every step succeeded.
                try:
                    Path(self.config.version_file).parent.mkdir(parents=True, exist_ok=True)
                    tmp = Path(self.config.version_file + ".new")
                    tmp.write_text(release.version + "\n")
                    os.chmod(tmp, 0o644)
                    os.replace(tmp, self.config.version_file)
                except OSError as exc:
                    raise UpdateError(f"could not record new version: {exc}") from exc
                reboot_required = bool(release.reboot_required or boots)
                self._log(f"installed {release.version} (reboot_required={reboot_required})")
                self._update(phase="installed", progress=1.0, error=None,
                             current_version=release.version, installed_version=release.version,
                             available=None, staged=None, reboot_required=reboot_required,
                             message=(f"Version {release.version} installed. Restart to use it."
                                      if reboot_required else f"Version {release.version} installed."))
                try:
                    shutil.rmtree(stage_dir)
                except OSError:
                    pass
            except Exception as exc:  # noqa: BLE001
                return self._fail(str(exc))
            return self.status()
        finally:
            self._op_lock.release()

    def reboot(self) -> dict[str, Any]:
        if not self.state.get("reboot_required"):
            return self._fail("a restart is not required")
        self._update(phase="rebooting", message="Restarting the device…")
        try:
            self.runner(["systemctl", "reboot"], check=False)
        except Exception as exc:  # noqa: BLE001
            return self._fail(f"could not request reboot: {exc}")
        return self.status()

    # ---- housekeeping -----------------------------------------------------
    def cleanup_staged(self, keep_current: bool = True) -> None:
        """Remove staged releases other than the one currently prepared."""
        current = None
        staged = self.state.get("staged")
        if keep_current and isinstance(staged, dict):
            current = staged.get("version")
        try:
            for child in self.staging_dir.iterdir():
                if child.is_dir() and child.name != current:
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass


# ---- authentication and protocol ---------------------------------------------

def authorize_peer(uid: int, root: str | Path = "/") -> dict[str, Any] | None:
    """Resolve a socket peer UID to a supported role or deny it.

    Shell user UID 1000 is the trusted session user (Denial / maintenance CLI);
    sandboxed app UIDs are allowed only when installed with the explicit
    updates.control capability.  An arbitrary UID claiming the app's name is
    never trusted.
    """
    rootp = Path(root)
    uid = int(uid)
    if uid == 0:
        return {"role": "root", "app_id": None, "uid": uid}
    shell_uid = accounts.shell_uid(rootp)
    if uid == shell_uid:
        return {"role": "shell", "app_id": None, "uid": uid}
    app_id = accounts.app_id_for_uid(uid, rootp)
    if not app_id:
        return None
    man_path = rootp / f"{paths.APP_BUNDLES}/{app_id}/manifest.json"
    try:
        obj = json.loads(man_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    caps = obj.get("capabilities", [])
    if not isinstance(caps, list) or CAPABILITY not in caps:
        return None
    return {"role": "app", "app_id": app_id, "uid": uid, "capabilities": list(caps)}


def _response(ok: bool, **fields: Any) -> dict[str, Any]:
    return {"protocol": PROTOCOL_VERSION, "ok": bool(ok), **fields}


def dispatch_request(request: Any, engine: UpdateEngine,
                     auth: dict[str, Any]) -> dict[str, Any]:
    """Pure request dispatcher (one JSON object in, one out)."""
    if not isinstance(request, dict):
        return _response(False, error="bad-request")
    cmd = request.get("cmd")
    if not isinstance(cmd, str):
        return _response(False, error="bad-request")
    if cmd == "hello":
        return _response(True, role=auth.get("role"), app_id=auth.get("app_id"),
                         capabilities=auth.get("capabilities", []),
                         commands=["hello", "status", "check", "download", "apply", "reboot"])
    if cmd == "status":
        return _response(True, status=engine.status())
    if cmd == "check":
        status = engine.check()
        return _response(status.get("phase") not in ("error", "not_configured"),
                         status=status, error=status.get("error"))
    if cmd == "download":
        status = engine.download()
        return _response(status.get("phase") == "staged", status=status, error=status.get("error"))
    if cmd == "apply":
        status = engine.apply()
        return _response(status.get("phase") == "installed", status=status, error=status.get("error"))
    if cmd == "reboot":
        status = engine.reboot()
        return _response(status.get("phase") == "rebooting", status=status, error=status.get("error"))
    return _response(False, error="unknown-command")
