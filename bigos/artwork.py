# SPDX-License-Identifier: GPL-3.0-or-later
"""Restricted artwork helper: validate, downscale and pass a sealed memfd.

Compositor/widgets never open a raw file:// mpris:artUrl path.  The broker
asks this helper, which checks the URL is a local regular file in an allowed
directory, enforces a size cap, optionally downscales with GdkPixbuf, writes
to a memfd and seals it before passing the descriptor over SCM_RIGHTS.
"""
from __future__ import annotations

import ctypes
import os
import socket
import struct
from pathlib import Path
from urllib.parse import unquote, urlparse

MAX_ART_BYTES = 8 * 1024 * 1024
MAX_DIMENSION = 512
ALLOWED_ROOTS = ("/var/lib/bigos/art", "/run/user")
ALLOWED_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"RIFF")
MFD_CLOEXEC = 0x0001
MFD_ALLOW_SEALING = 0x0002
F_ADD_SEALS = 1033
F_SEAL_SEAL = 0x0001
F_SEAL_SHRINK = 0x0002
F_SEAL_GROW = 0x0004
F_SEAL_WRITE = 0x0008


class ArtworkError(ValueError):
    pass


def validate_art_url(url: str, allowed_roots: tuple[str, ...] = ALLOWED_ROOTS) -> Path:
    if not isinstance(url, str) or not url:
        raise ArtworkError("empty artwork URL")
    parsed = urlparse(url)
    if parsed.scheme not in ("file", ""):
        raise ArtworkError("only local artwork paths are handled by the helper")
    if parsed.netloc not in ("", "localhost"):
        raise ArtworkError("remote file host is not allowed")
    path = Path(unquote(parsed.path))
    if not path.is_absolute():
        raise ArtworkError("artwork path must be absolute")
    if ".." in path.parts:
        raise ArtworkError("path traversal in artwork path")
    # Resolve symlinks before checking the allow-list so a symlink cannot escape.
    resolved = path.resolve(strict=False)
    roots = tuple(Path(r).resolve(strict=False) for r in allowed_roots)
    if not any(resolved == r or resolved.is_relative_to(r) for r in roots):
        raise ArtworkError("artwork path is outside allowed directories")
    st = resolved.stat()
    if not resolved.is_file():
        raise ArtworkError("artwork is not a regular file")
    if st.st_size == 0 or st.st_size > MAX_ART_BYTES:
        raise ArtworkError("artwork size is outside limits")
    with open(resolved, "rb") as stream:
        magic = stream.read(12)
    if not any(magic.startswith(m) for m in ALLOWED_MAGIC):
        raise ArtworkError("unsupported artwork image format")
    return resolved


def _add_seals(fd: int, seals: int = F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.fcntl(fd, F_ADD_SEALS, ctypes.c_int(seals)) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def make_sealed_art(path: str | Path, max_dimension: int = MAX_DIMENSION,
                    allowed_roots: tuple[str, ...] = ALLOWED_ROOTS) -> int:
    """Return a read-only sealed memfd containing validated/downscaled art."""
    resolved = Path(path)
    # Re-validate any direct path through the same rules as URLs.
    resolved = validate_art_url("file://" + str(resolved), allowed_roots)
    raw = resolved.read_bytes()
    output = raw
    try:
        import gi  # type: ignore
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf  # type: ignore
        loader = GdkPixbuf.PixbufLoader()
        loader.write(raw)
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is None:
            raise ArtworkError("image could not be decoded")
        w, h = pixbuf.get_width(), pixbuf.get_height()
        scale = min(1.0, max_dimension / max(w, h))
        if scale < 1.0:
            pixbuf = pixbuf.scale_simple(max(1, int(w * scale)), max(1, int(h * scale)),
                                         GdkPixbuf.InterpType.BILINEAR)
        ok, buf = pixbuf.save_to_bufferv("png", [], [])
        if ok:
            output = bytes(buf)
    except Exception:
        # Without a decodable GdkPixbuf (or headless host) we still validated
        # magic/size and pass the raw bytes; widgets never see a raw path.
        pass
    fd = os.memfd_create("bigos-art", MFD_CLOEXEC | MFD_ALLOW_SEALING)
    try:
        os.write(fd, output)
        os.lseek(fd, 0, os.SEEK_SET)
        _add_seals(fd)
    except Exception:
        os.close(fd)
        raise
    return fd


def send_fd(sock: socket.socket, fd: int, payload: bytes = b"ok") -> None:
    sock.sendmsg([payload], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("i", fd))])


def recv_fd(sock: socket.socket) -> tuple[bytes, int]:
    fds = __import__("array").array("i")
    msg, anc, _flags, _addr = sock.recvmsg(4096, socket.CMSG_SPACE(fds.itemsize))
    for level, kind, data in anc:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds.frombytes(data[:len(data) - len(data) % fds.itemsize])
    return msg, (fds[0] if fds else -1)
