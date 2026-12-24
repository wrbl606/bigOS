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


def prompt_and_provision(root: str | Path = "/", tty: str = "/dev/tty1") -> None:
    seed = read_seed(root)
    if seed is not None:
        provision(seed[0], seed[1], root=root, consume_seed=True)
        return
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
