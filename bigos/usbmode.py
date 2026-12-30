# SPDX-License-Identifier: GPL-3.0-or-later
"""USB gadget profile manager for the S9 (NCM/ACM/MTP).

One root daemon (``bigos-usbd``) owns the configfs gadget and the UDC.  The
unprivileged shell user (or a future Settings UI using the same socket) asks
for a named, allowlisted profile through the user CLI ``bigos-usb-mode``; it
never writes configfs directly.

Profiles are declarative function sets:

    rescue   NCM + ACM          (network + serial console only)
    default  NCM + ACM + MTP    (current boot default)
    mtp      ACM + MTP          (file transfer without NCM)
    tether   NCM + ACM          (network only, no MTP)

Changing a profile unbinds the UDC, stops FunctionFS consumers, rebuilds the
gadget, waits for FunctionFS daemons to become ready, then binds the UDC.
Every failure falls back to ``rescue`` so the phone stays reachable.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import accounts, profile as profile_mod, session_lock

log = logging.getLogger("bigos-usbd")

DEFAULT_PROFILE = "default"
SAFE_PROFILE = "rescue"
GADGET_NAME = "zboot"
SOCKET_PATH = "/run/bigos-usb/control.sock"
STATE_FILE = "/var/lib/bigos/usb-mode"
HOLD_PATH = "/run/zboot.hold"

NCM_DEV_ADDR = "02:5a:42:00:00:01"
NCM_HOST_ADDR = "02:5a:42:00:00:02"
UDC_VENDOR = "0x1d6b"
UDC_PRODUCT = "0x0104"
UDC_MANUFACTURER = "zboot"
UDC_PRODUCT_NAME = "Galaxy S9 Arch Linux ARM"
UDC_SERIAL = "starlte"


@dataclass(frozen=True)
class FunctionSpec:
    key: str
    label: str
    configfs_name: str
    daemon: str | None = None
    mount_instance: str | None = None
    requires_unlocked: bool = False


FUNCTIONS: dict[str, FunctionSpec] = {
    "ncm": FunctionSpec("ncm", "ncm", "ncm.usb0"),
    "acm": FunctionSpec("acm", "acm", "acm.GS0"),
    "mtp": FunctionSpec(
        "mtp", "mtp", "ffs.mtp",
        daemon="mtp", mount_instance="mtp",
        requires_unlocked=True,
    ),
}

PROFILES: dict[str, tuple[str, ...]] = {
    "rescue": ("ncm", "acm"),
    "default": ("ncm", "acm", "mtp"),
    "mtp": ("acm", "mtp"),
    "tether": ("ncm", "acm"),
}

PROFILE_DESCRIPTIONS: dict[str, str] = {
    "rescue": "NCM network + ACM serial console (safe fallback)",
    "default": "NCM network + ACM serial console + MTP file transfer",
    "mtp": "ACM serial console + MTP file transfer (no NCM)",
    "tether": "NCM network + ACM serial console (network-focused)",
}

# Build-profile gate for future dev-only gadget modes (adb, raw mass storage,
# telnet/bridge helpers).  Prod (the release default) only exposes profiles
# whose requirement is "prod".
PROFILE_REQUIRES_BUILD: dict[str, str] = {
    "rescue": "prod",
    "default": "prod",
    "mtp": "prod",
    "tether": "prod",
}


class UsbModeError(RuntimeError):
    pass


class ProfileError(UsbModeError):
    pass


class ProfileSwitchError(UsbModeError):
    def __init__(self, message: str, *, fallback: str | None = None,
                 fallback_error: Exception | None = None):
        super().__init__(message)
        self.fallback = fallback
        self.fallback_error = fallback_error


def valid_profile(name: str) -> bool:
    return name in PROFILES


def profile_functions(name: str) -> tuple[FunctionSpec, ...]:
    if name not in PROFILES:
        raise ProfileError(f"unknown USB profile {name!r} (available: {', '.join(PROFILES)})")
    return tuple(FUNCTIONS[key] for key in PROFILES[name])


def profile_allowed(name: str, build_profile: str) -> bool:
    """Whether a profile is available in the image's dev/prod build profile."""
    if name not in PROFILES:
        return False
    required = PROFILE_REQUIRES_BUILD.get(name, "prod")
    if required not in ("prod", "dev"):
        return False
    return build_profile == "dev" or required == "prod"


def profile_needs_unlock(name: str) -> bool:
    if name not in PROFILES:
        return False
    return any(FUNCTIONS[key].requires_unlocked for key in PROFILES[name])


def _write_attr(path: Path, value: str) -> None:
    path.write_text(str(value) + "\n")


def _safe_rmdir(path: Path) -> bool:
    try:
        path.rmdir()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


class UsbGadgetManager:
    """Owns the configfs gadget and applies profiles."""

    def __init__(
        self,
        *,
        root: str | Path = "/",
        configfs_root: str | Path = "/sys/kernel/config",
        udc_dir: str | Path = "/sys/class/udc",
        dev_root: str | Path = "/dev",
        run_root: str | Path = "/run",
        state_file: str | Path | None = None,
        hold_path: str | Path | None = None,
        mount_fn: Callable[[str, Path], None] | None = None,
        umount_fn: Callable[[Path], None] | None = None,
        start_daemon: Callable[[FunctionSpec, Path, Path], object] | None = None,
        connection_reader: Callable[[], dict] | None = None,
        build_profile: str | None = None,
        unlocked_fn: Callable[[], bool] | None = None,
        network_fn: Callable[[], None] | None = None,
        ready_timeout: float = 5.0,
    ):
        self.root = Path(root)
        self.build_profile = build_profile if build_profile in profile_mod.PROFILES else profile_mod.current_profile(self.root)
        self._unlocked_fn = unlocked_fn or (lambda: session_lock.shell_session_unlocked(self.root))
        self._degraded_for_lock = False
        self.configfs_root = Path(configfs_root)
        self.udc_dir = Path(udc_dir)
        self.dev_root = Path(dev_root)
        self.run_root = Path(run_root)
        self.state_file = Path(state_file) if state_file else (
            self.root / STATE_FILE.lstrip("/")
        )
        self.hold_path = Path(hold_path) if hold_path else (
            self.root / HOLD_PATH.lstrip("/")
        )
        self._mount = mount_fn or self._default_mount
        self._umount = umount_fn or self._default_umount
        self._start_daemon = start_daemon or self._default_start_daemon
        self._connection_reader = connection_reader
        self._network_fn = network_fn or self._default_configure_network
        self._connection_cache = {"vbus": False, "charger_type": 0, "host": False}
        self._connection_lock = threading.Lock()
        self._connection_seen_online = False
        self._ready_timeout = ready_timeout
        self._lock = threading.RLock()
        self._children: dict[str, object] = {}
        self._mounted: set[Path] = set()
        self.current_profile: str | None = None
        self.active_functions: tuple[str, ...] = ()

    @property
    def gadget_dir(self) -> Path:
        return self.configfs_root / "usb_gadget" / GADGET_NAME

    # -- platform operations ----------------------------------------------

    @staticmethod
    def _default_mount(instance: str, mountpoint: Path) -> None:
        subprocess.run(
            ["mount", "-t", "functionfs", instance, str(mountpoint)],
            check=True, capture_output=True, text=True,
        )

    @staticmethod
    def _default_umount(mountpoint: Path) -> None:
        if not mountpoint.exists():
            return
        try:
            if os.path.ismount(mountpoint):
                subprocess.run(["umount", str(mountpoint)], check=False,
                               capture_output=True, text=True)
        except OSError:
            pass

    @staticmethod
    def _default_configure_network() -> None:
        # The gadget needs its own host-side link configured even when
        # NetworkManager is not running (prod disables sshd, but the link is
        # still the rescue/dev route and the host's fixed DHCP address).
        for cmd in (
            ["ip", "link", "set", "usb0", "up"],
            ["ip", "addr", "replace", "172.16.42.1/24", "dev", "usb0"],
        ):
            try:
                subprocess.run(cmd, check=False, capture_output=True, text=True)
            except OSError:
                pass

    def _default_start_daemon(self, spec: FunctionSpec, mountpoint: Path,
                              ready_marker: Path) -> object:
        if spec.daemon != "mtp":
            raise UsbModeError(f"no daemon implementation for {spec.key}")
        module_root = str(Path(__file__).resolve().parents[1])
        env = os.environ.copy()
        old = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = module_root + (":" + old if old else "")
        cmd = [
            sys.executable, "-m", "bigos.mtp",
            "--ffs", str(mountpoint),
            "--ready-marker", str(ready_marker),
            "--root", str(self.root),
        ]
        return subprocess.Popen(cmd, env=env)

    # -- connection detection for the notification agent -------------------

    def refresh_connection(self) -> dict:
        """Read whether a USB *host* (not just a charger) is attached.

        The MAX77705 MUIC owns BC1.2 detection; its BC_STATUS register has
        VBUS in bit 7 and the charger type in bits 1:0 (1 is a computer port).
        The mainline charger driver only exposes VBUS online, so probe the
        MUIC once when VBUS appears and cache the result until unplug.
        """
        if self._connection_reader is not None:
            try:
                state = dict(self._connection_reader())
            except Exception as exc:  # noqa: BLE001
                log.debug("connection reader failed: %s", exc)
                state = {"vbus": False, "charger_type": 0, "host": False}
            state.setdefault("vbus", bool(state.get("host")))
            state.setdefault("charger_type", 1 if state.get("host") else 0)
            state.setdefault("host", bool(state.get("vbus") and state.get("charger_type") == 1))
            with self._connection_lock:
                self._connection_cache = state
            return dict(state)

        online_path = self.root / "sys/class/power_supply/max77705-charger/online"
        try:
            online = online_path.read_text().strip() == "1"
        except OSError:
            online = False
        with self._connection_lock:
            if not online:
                self._connection_cache = {"vbus": False, "charger_type": 0, "host": False}
                self._connection_seen_online = False
                return dict(self._connection_cache)
            cached = dict(self._connection_cache)
            # Once the charger type is known, keep it until VBUS disappears;
            # this avoids spawning i2cget forever while a cable is plugged in.
            if self._connection_seen_online and cached.get("charger_type", 0) != 0:
                cached["vbus"] = True
                cached["host"] = bool(cached.get("charger_type") == 1)
                self._connection_cache = cached
                return dict(cached)
            self._connection_seen_online = True
            charger_type = 0
            vbus = True
            i2cget = shutil.which("i2cget")
            if i2cget:
                try:
                    proc = subprocess.run(
                        [i2cget, "-f", "-y", "1", "0x25", "0x08"],
                        capture_output=True, text=True, timeout=1.0,
                    )
                    if proc.returncode == 0:
                        bc = int(proc.stdout.strip(), 0)
                        vbus = bool((bc >> 7) & 1)
                        charger_type = bc & 3
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            # If the MUIC probe is unavailable, fall back to the UDC state
            # (configured/attached means a host enumerated the gadget).
            host = bool(vbus and charger_type == 1)
            if charger_type == 0 and vbus and not i2cget:
                for state_path in sorted(self.udc_dir.glob("*/state")):
                    try:
                        if state_path.read_text().strip() in ("configured", "attached"):
                            host = True
                            break
                    except OSError:
                        pass
            self._connection_cache = {
                "vbus": bool(vbus),
                "charger_type": int(charger_type),
                "host": host,
            }
            return dict(self._connection_cache)

    def connection_state(self) -> dict:
        if self._connection_reader is not None:
            return self.refresh_connection()
        with self._connection_lock:
            return dict(self._connection_cache)

    def session_unlocked(self) -> bool:
        try:
            return bool(self._unlocked_fn())
        except Exception as exc:  # noqa: BLE001 - fail closed
            log.debug("session lock query failed: %s", exc)
            return False

    def _find_udc(self) -> str:
        if not self.udc_dir.is_dir():
            raise UsbModeError(f"UDC directory missing: {self.udc_dir}")
        entries = [p.name for p in sorted(self.udc_dir.iterdir(), key=lambda p: p.name) if p.name]
        if not entries:
            raise UsbModeError("no USB device controller found")
        return entries[0]

    def _marker_for(self, spec: FunctionSpec) -> Path:
        if spec.key == "mtp":
            return self.run_root / "bigos-mtpd.ready"
        return self.run_root / f"bigos-{spec.key}.ready"

    def _mountpoint_for(self, spec: FunctionSpec) -> Path:
        if spec.mount_instance:
            return self.dev_root / f"ffs-{spec.mount_instance}"
        raise UsbModeError(f"{spec.key} is not a FunctionFS function")

    # -- lifecycle ---------------------------------------------------------

    def _stop_children(self) -> None:
        for name, child in list(self._children.items()):
            self._children.pop(name, None)
            if child is None:
                continue
            try:
                if hasattr(child, "poll") and child.poll() is None and hasattr(child, "terminate"):
                    child.terminate()
            except OSError:
                pass
            try:
                if hasattr(child, "wait"):
                    child.wait(timeout=3)
            except Exception:  # noqa: BLE001 - process may ignore SIGTERM
                try:
                    if hasattr(child, "kill"):
                        child.kill()
                    if hasattr(child, "wait"):
                        child.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    pass

    def _cleanup_mounts(self) -> None:
        # Include known mountpoints even when the manager is starting fresh
        # after a crash and has no child handles left.
        known = {
            self._mountpoint_for(spec)
            for spec in FUNCTIONS.values()
            if spec.mount_instance is not None
        }
        known.update(self._mounted)
        self._mounted.clear()
        for mountpoint in known:
            try:
                self._umount(mountpoint)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not unmount %s: %s", mountpoint, exc)
            try:
                if mountpoint.is_dir():
                    _safe_rmdir(mountpoint)
            except OSError:
                pass
        for spec in FUNCTIONS.values():
            if spec.daemon:
                try:
                    self._marker_for(spec).unlink()
                except FileNotFoundError:
                    pass

    def _clear_configfs_dir(self, directory: Path) -> None:
        """Remove a configfs gadget subtree.

        On configfs, attribute files are virtual and cannot be unlinked;
        rmdir() removes the directory and its attributes.  On a normal
        filesystem (tests, or an aborted build) the files do need unlinking,
        so try it and ignore errors.  Symlinks must be removed before their
        target function/config directories are rmdir'd.
        """
        if not directory.is_dir() or directory.is_symlink():
            return
        for entry in list(directory.iterdir()):
            try:
                if entry.is_symlink():
                    entry.unlink()
                elif entry.is_dir():
                    self._clear_configfs_dir(entry)
                else:
                    try:
                        entry.unlink()
                    except OSError:
                        pass
            except OSError:
                pass
        _safe_rmdir(directory)

    def _cleanup_configfs(self, gadget: Path) -> None:
        if not gadget.exists():
            return
        # Unbind first: configfs refuses to remove a bound function/config.
        udc_file = gadget / "UDC"
        try:
            if udc_file.exists():
                udc_file.write_text("")
        except OSError as exc:
            log.warning("could not unbind UDC: %s", exc)
        # Remove config links first, then everything else bottom-up.
        configs = gadget / "configs"
        if configs.is_dir():
            for conf in list(configs.iterdir()):
                if conf.is_dir() and not conf.is_symlink():
                    for entry in list(conf.iterdir()):
                        if entry.is_symlink():
                            try:
                                entry.unlink()
                            except OSError:
                                pass
        self._clear_configfs_dir(gadget)

    def _teardown(self) -> None:
        gadget = self.gadget_dir
        if gadget.exists():
            udc_file = gadget / "UDC"
            try:
                if udc_file.exists():
                    udc_file.write_text("")
            except OSError as exc:
                log.warning("could not unbind UDC during teardown: %s", exc)
        self._stop_children()
        self._cleanup_mounts()
        self._cleanup_configfs(gadget)
        self.current_profile = None
        self.active_functions = ()

    def _wait_ready(self, child: object, marker: Path, label: str) -> None:
        deadline = time.monotonic() + self._ready_timeout
        while time.monotonic() < deadline:
            if child is not None and hasattr(child, "poll"):
                try:
                    rc = child.poll()
                except Exception:  # noqa: BLE001
                    rc = None
                if rc is not None:
                    raise UsbModeError(f"{label} responder exited early with status {rc}")
            if marker.exists():
                return
            time.sleep(0.05)
        raise UsbModeError(f"{label} responder did not become ready")

    def _prepare_function(self, gadget: Path, spec: FunctionSpec) -> None:
        functions_dir = gadget / "functions"
        func_dir = functions_dir / spec.configfs_name
        config_dir = gadget / "configs" / "c.1"
        link = config_dir / spec.configfs_name

        if spec.daemon is not None:
            # Creating functions/ffs.<name> registers the "functionfs" file
            # system (Linux 7.1 moved registration to ffs_alloc_inst), so the
            # function directory must exist before mounting FunctionFS.
            func_dir.mkdir()
            mountpoint = self._mountpoint_for(spec)
            mountpoint.mkdir(parents=True, exist_ok=True)
            # A stale mount from a previous crashed daemon is cleared first.
            try:
                self._umount(mountpoint)
            except Exception:  # noqa: BLE001
                pass
            self._mount(spec.mount_instance or spec.key, mountpoint)
            self._mounted.add(mountpoint)
            marker = self._marker_for(spec)
            try:
                marker.unlink()
            except FileNotFoundError:
                pass
            child = self._start_daemon(spec, mountpoint, marker)
            self._children[spec.key] = child
            self._wait_ready(child, marker, spec.key)
            os.symlink(str(func_dir), str(link))
            return

        func_dir.mkdir()
        if spec.key == "ncm":
            _write_attr(func_dir / "dev_addr", NCM_DEV_ADDR)
            _write_attr(func_dir / "host_addr", NCM_HOST_ADDR)
        os.symlink(str(func_dir), str(link))

    def _build(self, name: str) -> None:
        functions = profile_functions(name)
        gadget_root = self.configfs_root / "usb_gadget"
        if not gadget_root.is_dir():
            raise UsbModeError(f"configfs usb_gadget directory missing: {gadget_root}")
        if self.gadget_dir.exists():
            raise UsbModeError(f"gadget {GADGET_NAME} still exists after teardown")
        udc = self._find_udc()

        gadget = self.gadget_dir
        gadget.mkdir()
        try:
            strings = gadget / "strings" / "0x409"
            strings.mkdir(parents=True)
            config_dir = gadget / "configs" / "c.1"
            config_strings = config_dir / "strings" / "0x409"
            config_strings.mkdir(parents=True)
            # configfs creates the "functions" default group together with the
            # gadget directory; a normal filesystem (tests) does not.
            (gadget / "functions").mkdir(exist_ok=True)

            _write_attr(gadget / "idVendor", UDC_VENDOR)
            _write_attr(gadget / "idProduct", UDC_PRODUCT)
            _write_attr(strings / "manufacturer", UDC_MANUFACTURER)
            _write_attr(strings / "product", UDC_PRODUCT_NAME)
            _write_attr(strings / "serialnumber", UDC_SERIAL)
            _write_attr(config_strings / "configuration",
                        "+".join(spec.label for spec in functions))

            for spec in functions:
                self._prepare_function(gadget, spec)

            _write_attr(gadget / "UDC", udc)
            self.current_profile = name
            self.active_functions = tuple(spec.key for spec in functions)
            if "ncm" in self.active_functions:
                try:
                    self._network_fn()
                except Exception as exc:  # noqa: BLE001 - USB stays usable
                    log.warning("USB network configuration failed: %s", exc)
            try:
                self.hold_path.parent.mkdir(parents=True, exist_ok=True)
                self.hold_path.touch()
            except OSError as exc:
                log.warning("could not create %s: %s", self.hold_path, exc)
        except Exception:
            # Clean up the partial gadget; set_profile() will decide whether
            # to rebuild the safe fallback.
            self._stop_children()
            self._cleanup_mounts()
            self._cleanup_configfs(gadget)
            raise

    def _switch(self, name: str, *, save: bool, degraded: bool) -> dict:
        with self._lock:
            try:
                self._teardown()
                self._build(name)
                self._degraded_for_lock = degraded
                if save:
                    self._save_state(name)
                return self.status()
            except Exception as exc:  # noqa: BLE001 - fallback must always run
                log.error("USB profile %s failed: %s", name, exc)
                fallback: str | None = None
                fallback_error: Exception | None = None
                try:
                    self._teardown()
                except Exception as cleanup_exc:  # noqa: BLE001
                    log.error("cleanup after %s failed: %s", name, cleanup_exc)
                if name != SAFE_PROFILE:
                    try:
                        self._build(SAFE_PROFILE)
                        self._degraded_for_lock = False
                        fallback = SAFE_PROFILE
                    except Exception as rescue_exc:  # noqa: BLE001
                        fallback_error = rescue_exc
                        log.error("USB rescue profile also failed: %s", rescue_exc)
                raise ProfileSwitchError(
                    f"cannot switch USB profile to {name!r}: {exc}",
                    fallback=fallback,
                    fallback_error=fallback_error,
                ) from exc

    def set_profile(self, name: str, *, save: bool = True) -> dict:
        if not valid_profile(name):
            raise ProfileError(
                f"unknown USB profile {name!r} (available: {', '.join(PROFILES)})"
            )
        if not profile_allowed(name, self.build_profile):
            raise ProfileError(
                f"USB profile {name!r} is not available in the {self.build_profile} build profile"
            )
        if profile_needs_unlock(name) and not self.session_unlocked():
            raise ProfileError(
                f"USB profile {name!r} is unavailable while the session is locked"
            )
        return self._switch(name, save=save, degraded=False)

    def startup(self) -> dict:
        with self._lock:
            saved = self.read_state()
            if not valid_profile(saved):
                saved = SAFE_PROFILE
            if not profile_allowed(saved, self.build_profile):
                log.warning("USB profile %s is not available in the %s build profile; using %s",
                            saved, self.build_profile, SAFE_PROFILE)
                target, degraded = SAFE_PROFILE, False
            elif profile_needs_unlock(saved) and not self.session_unlocked():
                log.info("session is locked; starting %s in %s until unlock",
                         saved, SAFE_PROFILE)
                target, degraded = SAFE_PROFILE, saved != SAFE_PROFILE
            else:
                target, degraded = saved, False
            try:
                return self._switch(target, save=False, degraded=degraded)
            except ProfileSwitchError as exc:
                log.error("startup USB profile %s failed: %s", target, exc)
                # _switch has already attempted rescue. Keep the daemon running
                # so the socket can report status and accept another choice.
                return self.status()

    def sync_policy(self) -> bool:
        """Apply lock-state changes: drop locked-sensitive functions on lock
        and restore the saved profile on unlock."""
        with self._lock:
            unlocked = self.session_unlocked()
            if (not unlocked and self.current_profile is not None
                    and profile_needs_unlock(self.current_profile)
                    and not self._degraded_for_lock):
                log.info("session locked; dropping %s to %s",
                         self.current_profile, SAFE_PROFILE)
                try:
                    self._switch(SAFE_PROFILE, save=False, degraded=True)
                    return True
                except ProfileSwitchError as exc:
                    log.error("lock-state profile downgrade failed: %s", exc)
                    return False
            if unlocked and self._degraded_for_lock:
                saved = self.read_state()
                if not profile_allowed(saved, self.build_profile):
                    saved = SAFE_PROFILE
                if profile_needs_unlock(saved):
                    log.info("session unlocked; restoring USB profile %s", saved)
                    try:
                        self._switch(saved, save=False, degraded=False)
                        return True
                    except ProfileSwitchError as exc:
                        log.error("unlock-state profile restore failed: %s", exc)
                else:
                    self._degraded_for_lock = False
            return False

    def stop(self) -> None:
        with self._lock:
            self._teardown()

    # -- persisted state ---------------------------------------------------

    def read_state(self) -> str:
        try:
            value = self.state_file.read_text().strip()
        except FileNotFoundError:
            return DEFAULT_PROFILE
        except OSError as exc:
            log.warning("cannot read USB state %s: %s", self.state_file, exc)
            return SAFE_PROFILE
        if valid_profile(value):
            return value
        log.warning("invalid USB profile %r in %s; using %s",
                    value, self.state_file, SAFE_PROFILE)
        return SAFE_PROFILE

    def _save_state(self, name: str) -> None:
        if not valid_profile(name):
            raise ProfileError(f"invalid USB profile {name!r}")
        parent = self.state_file.parent
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".usb-mode-", dir=parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(name + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(tmp, 0o644)
            if os.geteuid() == 0:
                os.chown(tmp, 0, 0)
            os.replace(tmp, self.state_file)
            tmp = ""
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass

    def status(self) -> dict:
        with self._lock:
            return {
                "current": self.current_profile,
                "functions": list(self.active_functions),
                "saved": self.read_state(),
                "build_profile": self.build_profile,
                "unlocked": self.session_unlocked(),
                "degraded_for_lock": self._degraded_for_lock,
                "connection": self.connection_state(),
                "profiles": [
                    {
                        "name": name,
                        "functions": list(PROFILES[name]),
                        "description": PROFILE_DESCRIPTIONS.get(name, ""),
                        "available": profile_allowed(name, self.build_profile),
                        "requires_unlock": profile_needs_unlock(name),
                    }
                    for name in PROFILES
                ],
            }


# --------------------------------------------------------------------------
# Unix-socket control service
# --------------------------------------------------------------------------

class UsbModeControlServer:
    """Small line-delimited JSON server used by ``bigos-usb-mode``."""

    def __init__(self, manager: UsbGadgetManager, socket_path: str | Path,
                 *, allowed_uids: set[int] | None = None,
                 group_gid: int | None = None):
        self.manager = manager
        self.socket_path = Path(socket_path)
        self.allowed_uids = allowed_uids
        self.group_gid = group_gid
        self._sock: socket.socket | None = None
        self._closed = threading.Event()

    def _peer_allowed(self, conn: socket.socket) -> int | None:
        try:
            creds = conn.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            _pid, uid, _gid = struct.unpack("3i", creds)
        except OSError:
            return None
        if self.allowed_uids is not None and uid not in self.allowed_uids:
            return None
        return uid

    def _dispatch(self, request: object) -> dict:
        if not isinstance(request, dict):
            return {"ok": False, "error": "request must be a JSON object"}
        op = request.get("op")
        if op in ("get", "status", "list"):
            return {"ok": True, **self.manager.status()}
        if op == "set":
            profile = request.get("profile")
            if not isinstance(profile, str):
                return {"ok": False, "error": "missing profile name"}
            try:
                result = self.manager.set_profile(profile)
                return {"ok": True, **result}
            except ProfileSwitchError as exc:
                return {
                    "ok": False,
                    "error": str(exc),
                    "fallback": exc.fallback,
                    "current": self.manager.current_profile,
                    "functions": list(self.manager.active_functions),
                }
            except UsbModeError as exc:
                return {"ok": False, "error": str(exc),
                        "current": self.manager.current_profile,
                        "functions": list(self.manager.active_functions)}
        return {"ok": False, "error": f"unknown operation {op!r}"}

    def _handle_connection(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        if self.allowed_uids is not None and self._peer_allowed(conn) is None:
            response = {"ok": False, "error": "permission denied"}
            try:
                conn.sendall((json.dumps(response) + "\n").encode())
            except OSError:
                pass
            return
        try:
            data = bytearray()
            while len(data) < 4096:
                chunk = conn.recv(4096 - len(data))
                if not chunk:
                    break
                data.extend(chunk)
                if b"\n" in data:
                    break
            if not data:
                return
            request = json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))
            response = self._dispatch(request)
        except Exception as exc:  # noqa: BLE001 - never kill the daemon for one client
            response = {"ok": False, "error": f"bad request: {exc}"}
        try:
            conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
        except OSError:
            pass

    def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o660)
        if os.geteuid() == 0 and self.group_gid is not None:
            try:
                os.chown(self.socket_path.parent, 0, self.group_gid)
                os.chmod(self.socket_path.parent, 0o750)
                os.chown(self.socket_path, 0, self.group_gid)
            except OSError as exc:
                log.warning("could not set USB socket group: %s", exc)
        sock.listen(8)
        sock.settimeout(0.25)
        self._sock = sock

    def serve_forever(self, stop_event: threading.Event | None = None) -> None:
        if self._sock is None:
            self.start()
        stop = stop_event or self._closed
        while not stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                self._handle_connection(conn)

    def close(self) -> None:
        self._closed.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass


# --------------------------------------------------------------------------
# CLI and daemon entry points
# --------------------------------------------------------------------------

def _socket_request(socket_path: str | Path, request: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(15.0)
        sock.connect(str(socket_path))
        sock.sendall((json.dumps(request) + "\n").encode("utf-8"))
        data = bytearray()
        while b"\n" not in data and len(data) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data.extend(chunk)
    if not data:
        raise UsbModeError("USB mode daemon closed the connection without a reply")
    return json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bigos-usb-mode",
        description="Select the S9 USB gadget profile (via bigos-usbd)",
    )
    parser.add_argument("--socket", default=SOCKET_PATH,
                        help=f"control socket (default {SOCKET_PATH})")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show the current profile and available profiles")
    sub.add_parser("get", help="show the current USB profile")
    p_set = sub.add_parser("set", help="switch to a named USB profile")
    p_set.add_argument("profile", help=", ".join(PROFILES))
    ns = parser.parse_args(argv)
    request = {"op": "list"} if ns.cmd == "list" else {"op": "get"}
    if ns.cmd == "set":
        request = {"op": "set", "profile": ns.profile}
    try:
        response = _socket_request(ns.socket, request)
    except (OSError, ValueError, UsbModeError) as exc:
        print(f"bigos-usb-mode: cannot reach bigos-usbd at {ns.socket}: {exc}",
              file=sys.stderr)
        return 1
    print(json.dumps(response, indent=2, sort_keys=True))
    return 0 if response.get("ok") else 1


def daemon_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bigos-usbd",
        description="bigOS USB gadget profile manager",
    )
    parser.add_argument("--root", default="/")
    parser.add_argument("--configfs-root", default="/sys/kernel/config")
    parser.add_argument("--udc-dir", default="/sys/class/udc")
    parser.add_argument("--dev-root", default="/dev")
    parser.add_argument("--run-root", default="/run")
    parser.add_argument("--state-file", default=None)
    parser.add_argument("--hold-path", default=None)
    parser.add_argument("--socket", default=SOCKET_PATH)
    parser.add_argument("--log-level", default="INFO")
    ns = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, ns.log_level.upper(), logging.INFO),
        format="bigos-usbd: %(levelname)s %(message)s",
    )
    manager = UsbGadgetManager(
        root=ns.root, configfs_root=ns.configfs_root, udc_dir=ns.udc_dir,
        dev_root=ns.dev_root, run_root=ns.run_root,
        state_file=ns.state_file, hold_path=ns.hold_path,
    )
    manager.startup()

    shell_uid = accounts.shell_uid(ns.root)
    shell_gid = accounts.shell_gid(ns.root)
    allowed = {0, shell_uid}
    if os.geteuid() != 0:
        allowed.add(os.geteuid())
    server = UsbModeControlServer(
        manager, ns.socket, allowed_uids=allowed, group_gid=shell_gid,
    )
    stop = threading.Event()

    def _stop_handler(_signum, _frame):
        stop.set()

    def _connection_loop():
        while not stop.is_set():
            try:
                manager.refresh_connection()
            except Exception as exc:  # noqa: BLE001 - never kill the daemon
                log.debug("USB connection refresh failed: %s", exc)
            try:
                manager.sync_policy()
            except Exception as exc:  # noqa: BLE001
                log.debug("USB lock policy refresh failed: %s", exc)
            stop.wait(1.0)

    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)
    connection_thread = threading.Thread(
        target=_connection_loop, name="bigos-usbd-connection", daemon=True,
    )
    connection_thread.start()
    server.start()
    log.info("ready: profile=%s socket=%s", manager.current_profile, ns.socket)
    try:
        server.serve_forever(stop)
    finally:
        server.close()
        stop.set()
        connection_thread.join(timeout=2.0)
        manager.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "daemon":
        return daemon_main(args[1:])
    return cli_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
