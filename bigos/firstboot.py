# SPDX-License-Identifier: GPL-3.0-or-later
"""First-boot provisioning wizard: force passcode creation before normal shell.

The image contains no default password.  Until /var/lib/bigos/provisioned
exists, greetd's session is ordered behind bigos-firstboot.service.  The
wizard sets the lock-screen passcode through zrn-passcode (stdin only), then
writes the root-only marker.  A root-only seed file supports automated QEMU
CI images built with --profile=dev; prod images never carry it.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import paths, profile

WEAK_PIN = {"0000", "1111", "1234", "4321", "2222", "9999", "1212", "0123"}
PIN_RE = re.compile(r"^[0-9]{4,16}$")
ALNUM_RE = re.compile(r"^[\x21-\x7e]{4,64}$")


class ProvisionError(ValueError):
    pass


def validate_passcode(passcode: str, kind: str = "pin") -> None:
    if kind == "pin":
        if not PIN_RE.fullmatch(passcode):
            raise ProvisionError("PIN must be 4 to 16 digits")
        if passcode in WEAK_PIN or len(set(passcode)) == 1:
            raise ProvisionError("that PIN is too easy to guess")
    elif kind == "alnum":
        if not ALNUM_RE.fullmatch(passcode):
            raise ProvisionError("passphrase must be 4 to 64 printable characters")
        if passcode.lower() in {"password", "toor", "alarm", "zerone"}:
            raise ProvisionError("that passphrase is a known default")
    else:
        raise ProvisionError("kind must be pin or alnum")


def needs_provisioning(root: str | Path = "/") -> bool:
    return not paths.under(root, paths.FIRSTBOOT_MARKER).exists()


def read_seed(root: str | Path = "/") -> tuple[str, str] | None:
    """Read a root-only CI seed (dev profile only) and remove it after use."""
    seed = paths.under(root, paths.FIRSTBOOT_SEED)
    if not seed.is_file():
        return None
    if profile.current_profile(root) != profile.DEV and os.environ.get("BIGOS_ALLOW_SEED") != "1":
        raise ProvisionError("firstboot seed is only accepted in the dev profile")
    mode = seed.stat().st_mode & 0o777
    if os.geteuid() == 0 and seed.stat().st_uid != 0:
        raise ProvisionError("firstboot seed must be owned by root")
    if os.geteuid() == 0 and mode & 0o077:
        raise ProvisionError("firstboot seed must be mode 0600")
    lines = seed.read_text().splitlines()
    if not lines:
        raise ProvisionError("empty firstboot seed")
    kind, value = (lines[0].split(":", 1) + ["pin"])[:2] if ":" in lines[0] else ("pin", lines[0])
    validate_passcode(value, kind)
    return kind, value


def write_marker(root: str | Path = "/") -> Path:
    marker = paths.under(root, paths.FIRSTBOOT_MARKER)
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker.with_suffix(".tmp")
    tmp.write_text("provisioned\n")
    os.chmod(tmp, 0o600)
    tmp.replace(marker)
    return marker


def provision(passcode: str, kind: str = "pin", root: str | Path = "/",
              passcode_cmd: list[str] | None = None, runner=subprocess.run,
              consume_seed: bool = False) -> None:
    validate_passcode(passcode, kind)
    cmd = passcode_cmd or ["/usr/local/sbin/zrn-passcode", "set", kind]
    res = runner(cmd, input=(passcode + "\n").encode(), capture_output=True, check=False)
    if res.returncode != 0:
        raise ProvisionError(f"setting passcode failed: {getattr(res, 'stderr', b'').decode(errors='replace').strip()}")
    write_marker(root)
    if consume_seed:
        try:
            paths.under(root, paths.FIRSTBOOT_SEED).unlink()
        except FileNotFoundError:
            pass


def _open_console(tty: str | None = None) -> tuple[str | None, int | None]:
    """Pick the first usable input console: USB serial on a phone, then tty1
    (QEMU's virtual keyboard and a physical keyboard)."""
    candidates = []
    for path in (tty, os.environ.get("BIGOS_FIRSTBOOT_TTY"), "/dev/ttyGS0", "/dev/tty1"):
        if path and path not in candidates:
            candidates.append(path)
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        except OSError:
            continue
        if os.isatty(fd):
            return path, fd
        os.close(fd)
    return None, None


def _write_console(fd: int, text: str) -> None:
    data = text.encode("utf-8", "replace")
    while data:
        n = os.write(fd, data)
        data = data[n:]


def _announce_other_console(path: str) -> None:
    """On a phone the PIN is typed over USB serial; tell the phone's screen
    where to type it."""
    if path != "/dev/ttyGS0":
        return
    try:
        fd = os.open("/dev/tty1", os.O_WRONLY | os.O_NOCTTY)
    except OSError:
        return
    try:
        _write_console(fd, "\nbigOS first boot: enter the lock-screen PIN on the USB serial console "
                           "(host /dev/ttyACM0)\n")
    except OSError:
        pass
    finally:
        os.close(fd)


def _read_secret(fd: int, prompt: str) -> str:
    import termios
    _write_console(fd, prompt)
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ECHO | termios.ECHONL)
    try:
        termios.tcsetattr(fd, termios.TCSANOW, new)
        data = bytearray()
        while b"\n" not in data and b"\r" not in data:
            chunk = os.read(fd, 128)
            if not chunk:
                break
            data.extend(chunk)
        line = bytes(data).split(b"\n", 1)[0].split(b"\r", 1)[0].decode("utf-8", "replace")
        _write_console(fd, "\n")
        return line
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


PINPAD = "/usr/local/bin/ztos-pinpad"


def _touch_pinpad() -> str | None:
    """Run the framebuffer/touchscreen PIN keypad. Returns None when the
    device has no framebuffer or touchscreen, so the caller can fall back."""
    if not os.path.exists("/dev/fb0") or not os.path.exists(PINPAD):
        return None
    res = subprocess.run([PINPAD], capture_output=True, text=True, check=False)
    if res.returncode == 2:
        return None
    if res.returncode != 0:
        raise ProvisionError("touch PIN pad failed")
    value = res.stdout.strip()
    validate_passcode(value, "pin")
    return value


def prompt_and_provision(root: str | Path = "/", tty: str | None = None) -> None:
    seed = read_seed(root)
    if seed is not None:
        # read_seed returns (kind, value); provision takes (passcode, kind)
        provision(seed[1], seed[0], root=root, consume_seed=True)
        return
    if tty is None:
        pin = _touch_pinpad()
        if pin is not None:
            provision(pin, "pin", root=root)
            return
    path, fd = _open_console(tty)
    if fd is not None:
        try:
            _announce_other_console(path or "")
            _write_console(fd, "\nbigOS first boot: set a lock-screen PIN (4-16 digits)\n")
            passcode = _read_secret(fd, "New PIN: ")
            again = _read_secret(fd, "Again: ")
        finally:
            os.close(fd)
    else:
        if not sys.stdin.isatty():
            # No console and no seed: refuse to mark provisioned; greetd stays blocked.
            raise ProvisionError("no console for first-boot passcode setup")
        print("bigOS first boot: set a lock-screen PIN (4-16 digits)", file=sys.stderr)
        import getpass
        passcode = getpass.getpass("New PIN: ")
        again = getpass.getpass("Again: ")
    if passcode != again:
        raise ProvisionError("PINs did not match")
    provision(passcode, "pin", root=root)


def main(argv: list[str] | None = None) -> int:
    root = "/"
    args = list(sys.argv[1:] if argv is None else argv)
    if "--root" in args:
        i = args.index("--root")
        root = args[i + 1]
    try:
        if not needs_provisioning(root):
            return 0
        prompt_and_provision(root)
        return 0
    except ProvisionError as exc:
        print(f"bigos-firstboot: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
