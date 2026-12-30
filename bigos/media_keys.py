# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware volume and Bixby keys.

Denial handles media volume keys while the session is unlocked.  Its native
lock screen deliberately keeps only call/ring volume working, so when the
secure session is locked the hardware volume keys reach no media mixer.  This
watcher reads the same evdev key events independently (without grabbing the
device) and adjusts the default sink only while locked.

The Galaxy S9 Bixby key is mapped to ``KEY_CAMERA`` by the device tree.  A
press toggles PlayPause when a player is active (Playing or Paused); otherwise
it brings up the signed Music app through ``bigos-app-launch``.

The helpers here are independent of Gio so they can be unit-tested on a host
without a running desktop session.
"""
from __future__ import annotations

import os
import select
import struct
import subprocess
import threading
from pathlib import Path

EV_KEY = 1
KEY_VOLUMEDOWN = 114
KEY_VOLUMEUP = 115
KEY_CAMERA = 212
BIXBY_KEY = KEY_CAMERA
EVENT = struct.Struct("llHHi")
SYSFS_INPUT = "/sys/class/input"
DEV_INPUT = "/dev/input"
VOLUME_STEP = "5%"
MUSIC_APP_ID = "com.bigos.music"
APP_LAUNCHER = "/usr/local/bin/bigos-app-launch"
BIXBY_PLAYPAUSE = "playpause"
BIXBY_RAISE = "raise"
BIXBY_LAUNCH = "launch"


def bitmap_has(text: str, code: int) -> bool:
    """Whether a Linux sysfs ``capabilities/key`` bitmap contains ``code``.

    sysfs prints the bitmap as space-separated unsigned-long words, highest
    word first.  Linux input bitmaps are 64-bit words on every target this
    image builds for.
    """
    words = text.split()
    if not words or code < 0:
        return False
    index = len(words) - 1 - code // 64
    if index < 0:
        return False
    try:
        word = int(words[index], 16)
    except ValueError:
        return False
    return bool((word >> (code % 64)) & 1)


def _input_paths(sysfs, dev, wanted) -> list[str]:
    root = Path(sysfs)
    if not root.is_dir():
        return []
    found: list[str] = []
    for entry in sorted(root.glob("event*")):
        if not entry.name[5:].isdigit():
            continue
        try:
            keys = (entry / "device" / "capabilities" / "key").read_text()
        except OSError:
            continue
        if wanted(keys):
            found.append(str(Path(dev) / entry.name))
    return found


def volume_input_paths(
    sysfs: str | os.PathLike[str] = SYSFS_INPUT,
    dev: str | os.PathLike[str] = DEV_INPUT,
) -> list[str]:
    """evdev nodes that advertise both hardware volume keys."""
    return _input_paths(
        sysfs,
        dev,
        lambda keys: bitmap_has(keys, KEY_VOLUMEDOWN) and bitmap_has(keys, KEY_VOLUMEUP),
    )


def hardware_input_paths(
    sysfs: str | os.PathLike[str] = SYSFS_INPUT,
    dev: str | os.PathLike[str] = DEV_INPUT,
) -> list[str]:
    """evdev nodes for the volume key pair or the Bixby key."""
    return _input_paths(
        sysfs,
        dev,
        lambda keys: (
            (bitmap_has(keys, KEY_VOLUMEDOWN) and bitmap_has(keys, KEY_VOLUMEUP))
            or bitmap_has(keys, KEY_CAMERA)
        ),
    )


def decode_events(data: bytes):
    """Yield ``(type, code, value)`` from raw ``struct input_event`` bytes."""
    size = EVENT.size
    for offset in range(0, len(data) - size + 1, size):
        _, _, event_type, code, value = EVENT.unpack_from(data, offset)
        yield event_type, code, value


def _run_quiet(cmd: list[str], timeout: float = 1.5) -> str:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        ).stdout.strip()
    except Exception:
        return ""


def adjust_default_sink(delta: int, run=_run_quiet) -> bool:
    """Step the default output by Denial's 5% media step, capped at 100%.

    The caller's ``delta`` is ``+1`` for volume up and ``-1`` for down.  The
    return value says whether a command was issued, not whether PipeWire
    accepted it; a missing audio server must not interrupt the input loop.
    """
    if delta == 0:
        return False
    step = f"{VOLUME_STEP}{'+' if delta > 0 else '-'}"
    run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", step])
    if delta > 0:
        # Like Denial's PulseAudio path, raising volume also unmutes.
        run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"])
    return True


def bixby_action(active_player: str | None, playback_status: str, locked: bool) -> str:
    """Choose the Bixby key action from the broker's current player state."""
    if active_player and playback_status in ("Playing", "Paused"):
        return BIXBY_PLAYPAUSE
    if active_player and not locked:
        return BIXBY_RAISE
    return BIXBY_LAUNCH


def launch_music_app(run=_run_quiet) -> bool:
    """Ask the signed sandbox launcher to start (or focus) Music."""
    try:
        run([APP_LAUNCHER, MUSIC_APP_ID])
    except Exception:
        return False
    return True


class VolumeKeyWatcher:
    """Read hardware volume/Bixby keys and dispatch callbacks.

    The volume callback runs only while ``is_locked()`` is true; the Bixby
    callback runs on every press regardless of lock state.
    """

    def __init__(self, is_locked, adjust, on_bixby=None, paths: list[str] | None = None) -> None:
        self._is_locked = is_locked
        self._adjust = adjust
        self._on_bixby = on_bixby
        self._paths = list(paths) if paths is not None else None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fds: list[int] = []

    def start(self) -> bool:
        paths = self._paths if self._paths is not None else hardware_input_paths()
        for path in paths:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                continue
            self._fds.append(fd)
        if not self._fds:
            return False
        self._thread = threading.Thread(
            target=self._run, name="bigos-volume-keys", daemon=True
        )
        self._thread.start()
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select(self._fds, [], [], 0.5)
            except (OSError, ValueError):
                break
            for fd in ready:
                try:
                    data = os.read(fd, EVENT.size * 32)
                except (BlockingIOError, OSError):
                    continue
                if not data:
                    continue
                for event_type, code, value in decode_events(data):
                    if event_type != EV_KEY or value != 1:
                        continue
                    if code == KEY_CAMERA:
                        if self._on_bixby is not None:
                            try:
                                self._on_bixby()
                            except Exception:
                                pass
                        continue
                    if code not in (KEY_VOLUMEDOWN, KEY_VOLUMEUP):
                        continue
                    if not self._is_locked():
                        continue
                    try:
                        self._adjust(1 if code == KEY_VOLUMEUP else -1)
                    except Exception:
                        pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        for fd in self._fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds.clear()
