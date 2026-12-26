# SPDX-License-Identifier: GPL-3.0-or-later
"""Bridge the active bigOS graphical session to zrnperfd.

zrnperfd raises the CPU and GPU clock ceilings from shell, focus and screen
hints sent to /run/zrnperfd.ctl.  The retired ztMETRO shell sent those itself;
Phosh and Denial do not.  Without them zrnperfd stays in its idle0 resting
state for the whole session: the GPU is capped at 260 MHz, the little cores at
1.15 GHz and only cpu4 stays online at 400 MHz.

This root service:

* watches the built-in panel's DRM DPMS state and forwards ``screen on/off``
  (the same state the Wi-Fi/modem/sensor sleep paths already consume);
* finds the active Phosh or Denial shell and sends its PID as ``shell``;
* selects zrnperfd's nominal screen-on floor (``base nominal``) so a desktop
  shell has the 1.5 GHz / 1.066 GHz / 572 MHz ceilings instead of idle0's
  ztMETRO Start-screen caps, before any touch;
* reads Denial's focused window from its control socket and forwards it as
  ``focus PID APP_ID`` so the dynamic boost ladder can follow app load.
"""
from __future__ import annotations

import errno
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path

ZRN_CTL = "/run/zrnperfd.ctl"
USER_CONF = "/etc/ztos/user.conf"
DRM_ROOT = "/sys/class/drm"
PROC_ROOT = "/proc"
POLL_SECONDS = 0.5

# When both are present, Denial is the active session shell; a stale Phosh
# process from the previous session must not win.
SHELL_PRIORITY = {"deniald": 0, "phosh": 1}
INTERNAL_CONNECTORS = ("DSI-", "eDP-", "LVDS-")

_SCREEN_UNKNOWN = object()
_SHELL_UNSET = -1
_FOCUS_UNSET = object()


def log(text: str) -> None:
    print(f"bigos-perf-bridge: {text}", file=sys.stderr, flush=True)


def shell_uid_from_conf(path: str | os.PathLike[str] = USER_CONF) -> int:
    """The graphical session user's UID from ztOS's user.conf (fallback 1000)."""
    try:
        for line in Path(path).read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "ZTOS_UID":
                uid = int(value.strip())
                if uid > 0:
                    return uid
    except (OSError, ValueError):
        pass
    return 1000


def list_processes(proc_root: str | os.PathLike[str] = PROC_ROOT):
    try:
        names = os.listdir(proc_root)
    except OSError:
        return
    for name in names:
        if not name.isdigit():
            continue
        path = Path(proc_root, name)
        try:
            comm = Path(path, "comm").read_text().strip()
            owner = os.stat(path).st_uid
        except OSError:
            continue
        yield int(name), comm, owner


def select_shell_pid(processes, uid: int) -> int:
    best = None
    for pid, comm, owner in processes:
        if owner != uid:
            continue
        rank = SHELL_PRIORITY.get(comm)
        if rank is None:
            continue
        if best is None or rank < best[0]:
            best = (rank, pid)
    return best[1] if best else 0


def _proc_comm(proc_root: str | os.PathLike[str], pid: int) -> str:
    try:
        return Path(proc_root, str(pid), "comm").read_text().strip()
    except OSError:
        return ""


def find_shell(uid: int, proc_root: str | os.PathLike[str] = PROC_ROOT) -> tuple[int, str]:
    """Find the active shell PID, stat'ing only processes named like a shell."""
    try:
        names = os.listdir(proc_root)
    except OSError:
        return 0, ""
    best: tuple[int, int, str] | None = None
    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        comm = _proc_comm(proc_root, pid)
        rank = SHELL_PRIORITY.get(comm)
        if rank is None:
            continue
        try:
            owner = os.stat(Path(proc_root, name)).st_uid
        except OSError:
            continue
        if owner != uid:
            continue
        if best is None or rank < best[0]:
            best = (rank, pid, comm)
    if best is None:
        return 0, ""
    return best[1], best[2]


def connected_connectors(drm_root: str | os.PathLike[str] = DRM_ROOT):
    try:
        entries = os.listdir(drm_root)
    except OSError:
        return []
    found = []
    for entry in sorted(entries):
        if "-" not in entry:
            continue
        path = Path(drm_root, entry)
        try:
            if not path.is_dir():
                continue
            status = Path(path, "status").read_text().strip()
        except OSError:
            continue
        if status != "connected":
            continue
        found.append((entry.split("-", 1)[1], path))
    return found


def screen_state(drm_root: str | os.PathLike[str] = DRM_ROOT) -> bool | None:
    """Whether the phone's display is powered, or None if no panel is known.

    Prefer a connected built-in panel (DSI/eDP/LVDS) so a monitor cannot hide
    the phone panel's real DPMS state.
    """
    connectors = connected_connectors(drm_root)
    if not connectors:
        return None
    internal = [c for c in connectors if c[0].startswith(INTERNAL_CONNECTORS)]
    _name, path = internal[0] if internal else connectors[0]
    try:
        dpms = Path(path, "dpms").read_text().strip()
    except OSError:
        return True
    return dpms != "Off"


def _clean_app_id(value: object) -> str:
    text = str(value or "app")
    cleaned = "".join(c if (c.isalnum() or c in "._-") else "_" for c in text)
    return (cleaned[:60] or "app")


def focused_window_from_report(report: dict) -> tuple[int, str] | None:
    if not isinstance(report, dict) or not report.get("ok"):
        return None
    result = report.get("result")
    if not isinstance(result, dict):
        return None
    windows = result.get("windows")
    if not isinstance(windows, list):
        return None
    for window in windows:
        if not isinstance(window, dict) or not window.get("focused"):
            continue
        pid = window.get("pid")
        if isinstance(pid, int) and pid > 0:
            return pid, _clean_app_id(window.get("app_id"))
        return None
    return None


def denial_focus(socket_path: str | os.PathLike[str], timeout: float = 0.5) -> tuple[int, str] | None:
    """Ask Denial for its focused window over the control socket."""
    request = {"version": 1, "id": 1, "method": "windows.get", "params": None}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(socket_path))
            sock.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
            data = b""
            while b"\n" not in data and len(data) < 2 * 1024 * 1024:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        if not data:
            return None
        report = json.loads(data.split(b"\n", 1)[0])
    except (OSError, ValueError):
        return None
    return focused_window_from_report(report)


def write_zrnperfd(lines, ctl: str | os.PathLike[str] = ZRN_CTL) -> bool:
    payload = "".join(f"{line}\n" for line in lines).encode()
    try:
        fd = os.open(ctl, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        if exc.errno not in (errno.ENXIO, errno.ENOENT):
            log(f"could not open {ctl}: {exc}")
        return False
    try:
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                return False
            view = view[written:]
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


class PerfBridge:
    """One-shot state reconciler; ``step`` is safe to call repeatedly."""

    def __init__(
        self,
        *,
        uid: int | None = None,
        ctl: str | os.PathLike[str] = ZRN_CTL,
        drm_root: str | os.PathLike[str] = DRM_ROOT,
        proc_root: str | os.PathLike[str] = PROC_ROOT,
        user_conf: str | os.PathLike[str] = USER_CONF,
        poll: float = POLL_SECONDS,
    ):
        self.uid = uid if uid is not None else shell_uid_from_conf(user_conf)
        self.ctl = ctl
        self.drm_root = drm_root
        self.proc_root = proc_root
        self.poll = poll
        self.zrn_ctl_id: tuple[int, int] | None = None
        self.sent_screen = _SCREEN_UNKNOWN
        self.sent_shell = _SHELL_UNSET
        self.sent_base = ""
        self.sent_focus = _FOCUS_UNSET
        self.shell_pid = 0
        self.shell_name = ""
        self.shell_checked = 0.0

    def _reset_zrnperfd_state(self) -> None:
        self.sent_screen = _SCREEN_UNKNOWN
        self.sent_shell = _SHELL_UNSET
        self.sent_base = ""
        self.sent_focus = _FOCUS_UNSET

    def _current_shell(self) -> tuple[int, str]:
        now = time.monotonic()
        # Reuse the cached shell while its process name still matches; a /proc
        # walk is far too costly on the capped little cores. A session switch
        # ends the old shell first, so the mismatch triggers a fresh scan; the
        # slow periodic rescan only covers two live shells during a race.
        if (
            self.shell_pid
            and now - self.shell_checked < 30.0
            and _proc_comm(self.proc_root, self.shell_pid) == self.shell_name
        ):
            return self.shell_pid, self.shell_name
        self.shell_pid, self.shell_name = find_shell(self.uid, self.proc_root)
        self.shell_checked = now
        return self.shell_pid, self.shell_name

    def step(self) -> bool:
        """Reconcile zrnperfd with the current session; returns True if sent."""
        try:
            st = os.stat(self.ctl)
            ctl_id = (st.st_dev, st.st_ino)
        except OSError:
            ctl_id = None
        if ctl_id is not None and ctl_id != self.zrn_ctl_id:
            if self.zrn_ctl_id is not None:
                log("zrnperfd control fifo recreated")
            self.zrn_ctl_id = ctl_id
            self._reset_zrnperfd_state()

        screen = screen_state(self.drm_root)
        desired_screen = self.sent_screen if screen is None else screen

        shell_pid, shell_name = self._current_shell()
        desired_base = "nominal" if shell_pid else "idle"
        if shell_name == "deniald" and screen is not False:
            focus = denial_focus(f"/run/user/{self.uid}/denial/control.sock")
            desired_focus = focus if focus is not None else (0, "shell")
        else:
            desired_focus = (0, "shell")

        lines: list[str] = []
        if desired_screen is not _SCREEN_UNKNOWN and desired_screen != self.sent_screen:
            lines.append("screen on" if desired_screen else "screen off")
        if desired_base != self.sent_base:
            lines.append(f"base {desired_base}")
        if shell_pid and self.sent_shell != shell_pid:
            lines.append(f"shell {shell_pid}")
        if desired_focus != self.sent_focus:
            lines.append(f"focus {desired_focus[0]} {desired_focus[1]}")

        if not lines:
            return False
        if not write_zrnperfd(lines, self.ctl):
            return False
        self.sent_screen = desired_screen
        self.sent_base = desired_base
        if shell_pid:
            self.sent_shell = shell_pid
        self.sent_focus = desired_focus
        log("sent " + ", ".join(lines))
        return True


def main() -> int:
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    bridge = PerfBridge()
    log(f"watching uid {bridge.uid} for zrnperfd")
    while not stopping:
        try:
            bridge.step()
        except Exception as exc:  # keep the bridge alive on transient proc/sysfs races
            log(f"step failed: {exc}")
        time.sleep(bridge.poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
