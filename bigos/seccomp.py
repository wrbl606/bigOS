# SPDX-License-Identifier: GPL-3.0-or-later
"""Mandatory baseline seccomp-BPF filter for bigOS sandboxes.

Blocks kernel keyrings and nested user namespaces (plus a small set of
high-risk syscalls).  Returns raw classic-BPF instructions suitable for
bubblewrap's --seccomp FD interface or for a pre-opened memfd.
"""
from __future__ import annotations

import errno
import os
import platform
import struct
from typing import Iterable

# BPF instruction fields
BPF_LD = 0x00
BPF_W = 0x00
BPF_ABS = 0x20
BPF_JMP = 0x05
BPF_JEQ = 0x10
BPF_K = 0x00
BPF_ALU = 0x04
BPF_AND = 0x50
BPF_RET = 0x06

SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_KILL_PROCESS = 0x80000000

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_AARCH64 = 0xC00000B7
CLONE_NEWUSER = 0x10000000

SYSCALLS = {
    "x86_64": {
        "add_key": 248, "request_key": 249, "keyctl": 250,
        "unshare": 272, "setns": 308, "clone": 56, "clone3": 435,
        "mount": 165, "umount2": 166, "pivot_root": 155,
        "ptrace": 101, "bpf": 321, "perf_event_open": 298,
        "kexec_load": 246, "kexec_file_load": 320,
        "init_module": 175, "finit_module": 313, "delete_module": 176,
        "open_by_handle_at": 304, "name_to_handle_at": 303,
        "process_vm_readv": 310, "process_vm_writev": 311,
        "userfaultfd": 323,
    },
    "aarch64": {
        "add_key": 217, "request_key": 218, "keyctl": 219,
        "unshare": 97, "setns": 268, "clone": 220, "clone3": 435,
        "mount": 40, "umount2": 39, "pivot_root": 41,
        "ptrace": 117, "bpf": 280, "perf_event_open": 241,
        "kexec_load": 104, "kexec_file_load": 294,
        "init_module": 105, "finit_module": 273, "delete_module": 106,
        "open_by_handle_at": 265, "name_to_handle_at": 264,
        "process_vm_readv": 270, "process_vm_writev": 271,
        "userfaultfd": 282,
    },
}
ARCH_AUDIT = {"x86_64": AUDIT_ARCH_X86_64, "aarch64": AUDIT_ARCH_AARCH64}

# Syscalls denied with EPERM (keyrings, nested userns, kernel attack surface).
DENY_NAMES = (
    "add_key", "request_key", "keyctl", "unshare", "setns", "clone",
    "mount", "umount2", "pivot_root", "ptrace", "bpf", "perf_event_open",
    "kexec_load", "kexec_file_load", "init_module", "finit_module",
    "delete_module", "open_by_handle_at", "name_to_handle_at",
    "process_vm_readv", "process_vm_writev", "userfaultfd",
)


def host_arch() -> str:
    machine = platform.machine()
    if machine in ("aarch64", "arm64"):
        return "aarch64"
    return "x86_64"


def _insn(code: int, jt: int = 0, jf: int = 0, k: int = 0) -> bytes:
    return struct.pack("<HBBI", code, jt, jf, k)


def _ld_abs(offset: int) -> bytes:
    return _insn(BPF_LD | BPF_W | BPF_ABS, k=offset)


def _jeq(value: int, jt: int, jf: int) -> bytes:
    return _insn(BPF_JMP | BPF_JEQ | BPF_K, jt=jt, jf=jf, k=value)


def _and(value: int) -> bytes:
    return _insn(BPF_ALU | BPF_AND | BPF_K, k=value)


def _ret(value: int) -> bytes:
    return _insn(BPF_RET | BPF_K, k=value)


def build_filter(arch: str | None = None, extra_deny: Iterable[str] = ()) -> bytes:
    """Return a classic BPF program enforcing the mandatory baseline.

    Filter order:
      arch check -> kill if unexpected
      for each denied syscall: jeq -> ret EPERM, else continue
      clone: load args[0], if (args[0] & CLONE_NEWUSER) -> EPERM
      clone3: ENOSYS (forces fallback to filtered clone)
      default: ALLOW
    """
    arch = arch or host_arch()
    if arch not in SYSCALLS:
        raise ValueError(f"unsupported seccomp arch {arch}")
    nums = SYSCALLS[arch]
    deny = _insn(BPF_RET | BPF_K, k=SECCOMP_RET_ERRNO | errno.EPERM)
    enosys = _insn(BPF_RET | BPF_K, k=SECCOMP_RET_ERRNO | errno.ENOSYS)
    kill = _insn(BPF_RET | BPF_K, k=SECCOMP_RET_KILL_PROCESS)
    allow = _insn(BPF_RET | BPF_K, k=SECCOMP_RET_ALLOW)

    code = bytearray()
    code += _ld_abs(4)
    code += _jeq(ARCH_AUDIT[arch], 1, 0)
    code += kill
    code += _ld_abs(0)  # syscall nr

    for name in tuple(DENY_NAMES) + tuple(extra_deny):
        if name not in nums:
            continue
        if name == "clone":
            # jeq clone: match -> check flags; no match -> jump over 4 insns
            code += _jeq(nums["clone"], 0, 4)
            code += _ld_abs(16)             # seccomp_data.args[0] low 32 bits
            code += _and(CLONE_NEWUSER)
            code += _jeq(0, 1, 0)           # no NEWUSER -> skip deny
            code += deny
        else:
            code += _jeq(nums[name], 0, 1)
            code += deny

    if "clone3" in nums:
        code += _jeq(nums["clone3"], 0, 1)
        code += enosys
    code += allow
    return bytes(code)


def write_filter(fd: int, arch: str | None = None) -> int:
    data = build_filter(arch)
    return os.write(fd, data)


def memfd_filter(arch: str | None = None) -> int:
    fd = os.memfd_create("bigos-seccomp", os.MFD_CLOEXEC)
    try:
        write_filter(fd, arch)
        os.lseek(fd, 0, os.SEEK_SET)
    except Exception:
        os.close(fd)
        raise
    return fd


def decode(data: bytes) -> list[tuple[int, int, int, int]]:
    if len(data) % 8:
        raise ValueError("BPF length must be a multiple of 8")
    return [struct.unpack_from("<HBBI", data, i) for i in range(0, len(data), 8)]
