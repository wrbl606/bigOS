# SPDX-License-Identifier: GPL-3.0-or-later
"""MTP responder for the phone's FunctionFS USB gadget.

The gadget exposes one MTP storage ("Internal storage") with two top-level
virtual directories:

    Downloads/                  <shell user's ~/Downloads, read-write>
    Apps/<App name>/<slot id>/  one directory per signed manifest file slot

Files uploaded to an Apps slot go through the same manifest verification,
``accept`` filtering and atomic 0444 import used by ``bigos-app-files``.  The
sandbox still sees only its read-only bind mount; MTP never gets a raw
filesystem path to it.

The responder runs over FunctionFS (configfs function ``ffs.mtp``) with three
endpoints: Bulk IN, Bulk OUT and Interrupt IN for MTP events.  It is a small,
deliberately focused MTP 1.0 responder: read/list/upload/delete, object
properties and the device identity/property operations desktop hosts probe.
"""
from __future__ import annotations

import argparse
import errno
import logging
import os
import shutil
import stat
import struct
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from . import accounts, appfiles, manifest as manifest_mod, paths

log = logging.getLogger("bigos-mtpd")

# --------------------------------------------------------------------------
# MTP / PTP constants
# --------------------------------------------------------------------------

STORAGE_ID = 0x00010001

TYPE_COMMAND = 1
TYPE_DATA = 2
TYPE_RESPONSE = 3
TYPE_EVENT = 4

# Operation codes
OP_GET_DEVICE_INFO = 0x1001
OP_OPEN_SESSION = 0x1002
OP_CLOSE_SESSION = 0x1003
OP_GET_STORAGE_IDS = 0x1004
OP_GET_STORAGE_INFO = 0x1005
OP_GET_NUM_OBJECTS = 0x1006
OP_GET_OBJECT_HANDLES = 0x1007
OP_GET_OBJECT_INFO = 0x1008
OP_GET_OBJECT = 0x1009
OP_GET_THUMB = 0x100A
OP_DELETE_OBJECT = 0x100B
OP_SEND_OBJECT_INFO = 0x100C
OP_SEND_OBJECT = 0x100D
OP_RESET_DEVICE = 0x1010
OP_GET_DEVICE_PROP_DESC = 0x1014
OP_GET_DEVICE_PROP_VALUE = 0x1015
OP_SET_DEVICE_PROP_VALUE = 0x1016
OP_GET_PARTIAL_OBJECT = 0x101B
OP_GET_OBJECT_PROPS_SUPPORTED = 0x9801
OP_GET_OBJECT_PROP_DESC = 0x9802
OP_GET_OBJECT_PROP_VALUE = 0x9803
OP_SET_OBJECT_PROP_VALUE = 0x9804
OP_GET_OBJECT_PROP_LIST = 0x9805
OP_SET_OBJECT_PROP_LIST = 0x9806
OP_SEND_OBJECT_PROP_LIST = 0x9808
OP_GET_OBJECT_REFERENCES = 0x9810
OP_SET_OBJECT_REFERENCES = 0x9811

# Response codes
RESP_OK = 0x2001
RESP_GENERAL_ERROR = 0x2002
RESP_SESSION_NOT_OPEN = 0x2003
RESP_INVALID_TRANSACTION_ID = 0x2004
RESP_OPERATION_NOT_SUPPORTED = 0x2005
RESP_PARAMETER_NOT_SUPPORTED = 0x2006
RESP_INCOMPLETE_TRANSFER = 0x2007
RESP_INVALID_STORAGE_ID = 0x2008
RESP_INVALID_OBJECT_HANDLE = 0x2009
RESP_DEVICE_PROP_NOT_SUPPORTED = 0x200A
RESP_INVALID_OBJECT_FORMAT = 0x200B
RESP_STORE_FULL = 0x200C
RESP_OBJECT_WRITE_PROTECTED = 0x200D
RESP_STORE_READ_ONLY = 0x200E
RESP_ACCESS_DENIED = 0x200F
RESP_NO_THUMBNAIL_PRESENT = 0x2010
RESP_INVALID_PARENT_OBJECT = 0x201A
RESP_INVALID_OBJECT_PROP_CODE = 0x2020
RESP_OBJECT_TOO_LARGE = 0x2021

# Events
EVENT_OBJECT_ADDED = 0x4002
EVENT_OBJECT_REMOVED = 0x4003
EVENT_OBJECT_DELETED = 0x4004

# Object formats
FMT_UNDEFINED = 0x3000
FMT_ASSOCIATION = 0x3001
FMT_TEXT = 0x3004
FMT_WAV = 0x3008
FMT_MP3 = 0x3009
FMT_AVI = 0x300A
FMT_MPEG = 0x300B
FMT_EXIF_JPEG = 0x3801
FMT_PNG = 0x380B
FMT_FLAC = 0xB901
FMT_OGG = 0xB902
FMT_OPUS = 0xB903

# MTP data types
DT_INT8 = 0x0001
DT_UINT8 = 0x0002
DT_INT16 = 0x0003
DT_UINT16 = 0x0004
DT_INT32 = 0x0005
DT_UINT32 = 0x0006
DT_INT64 = 0x0007
DT_UINT64 = 0x0008
DT_INT128 = 0x0009
DT_UINT128 = 0x000A
DT_AINT8 = 0x4001
DT_AUINT8 = 0x4002
DT_AINT16 = 0x4003
DT_AUINT16 = 0x4004
DT_AINT32 = 0x4005
DT_AUINT32 = 0x4006
DT_AINT64 = 0x4007
DT_AUINT64 = 0x4008
DT_AINT128 = 0x4009
DT_AUINT128 = 0x400A
DT_STRING = 0xFFFF

# Object properties
PROP_STORAGE_ID = 0xDC01
PROP_OBJECT_FORMAT = 0xDC02
PROP_PROTECTION_STATUS = 0xDC03
PROP_OBJECT_SIZE = 0xDC04
PROP_ASSOCIATION_TYPE = 0xDC05
PROP_ASSOCIATION_DESC = 0xDC06
PROP_OBJECT_FILENAME = 0xDC07
PROP_DATE_CREATED = 0xDC08
PROP_DATE_MODIFIED = 0xDC09
PROP_KEYWORDS = 0xDC0A
PROP_PARENT_OBJECT = 0xDC0B

# Device properties
DEVPROP_BATTERY_LEVEL = 0x5001
DEVPROP_MANUFACTURER = 0x5004
DEVPROP_MODEL = 0x5005
DEVPROP_DEVICE_VERSION = 0x5006
DEVPROP_SERIAL_NUMBER = 0x5007

# Mapping for the file types a sandbox file slot is likely to accept.  Unknown
# extensions use FMT_UNDEFINED; hosts still see the filename and size.
_FORMAT_BY_EXT = {
    ".mp3": FMT_MP3,
    ".wav": FMT_WAV,
    ".flac": FMT_FLAC,
    ".ogg": FMT_OGG,
    ".oga": FMT_OGG,
    ".opus": FMT_OPUS,
    ".avi": FMT_AVI,
    ".mpeg": FMT_MPEG,
    ".mpg": FMT_MPEG,
    ".jpg": FMT_EXIF_JPEG,
    ".jpeg": FMT_EXIF_JPEG,
    ".png": FMT_PNG,
    ".txt": FMT_TEXT,
}
_FORMAT_BY_MIME = {
    "audio/mpeg": FMT_MP3,
    "audio/wav": FMT_WAV,
    "audio/x-wav": FMT_WAV,
    "audio/flac": FMT_FLAC,
    "audio/ogg": FMT_OGG,
    "audio/opus": FMT_OPUS,
    "audio/mp4": FMT_UNDEFINED,
    "video/mpeg": FMT_MPEG,
    "video/x-msvideo": FMT_AVI,
    "image/jpeg": FMT_EXIF_JPEG,
    "image/png": FMT_PNG,
    "text/plain": FMT_TEXT,
}


class MtpError(Exception):
    """An MTP response code with an optional human-readable diagnostic."""

    def __init__(self, code: int, message: str = ""):
        super().__init__(message or f"MTP error 0x{code:04x}")
        self.code = code


# --------------------------------------------------------------------------
# PTP data encoding helpers
# --------------------------------------------------------------------------

def encode_ptp_string(value: str) -> bytes:
    """Encode a PTP/MTP string (byte count including NUL, UTF-16LE)."""
    if not value:
        return b"\x00"
    raw = value.encode("utf-16-le", "replace")
    chars = len(raw) // 2
    if chars > 254:
        raw = raw[: 254 * 2]
        chars = 254
    return bytes([chars + 1]) + raw + b"\x00\x00"


def decode_ptp_string(buf: bytes, offset: int = 0) -> tuple[str, int]:
    if offset >= len(buf):
        raise MtpError(RESP_PARAMETER_NOT_SUPPORTED, "truncated PTP string")
    count = buf[offset]
    offset += 1
    if count == 0:
        return "", offset
    total = count * 2
    if offset + total > len(buf):
        raise MtpError(RESP_PARAMETER_NOT_SUPPORTED, "truncated PTP string data")
    raw = buf[offset:offset + total]
    # The final UTF-16 code unit is the NUL terminator.
    text = raw[:-2].decode("utf-16-le", "replace")
    return text, offset + total


def encode_value(data_type: int, value) -> bytes:
    if data_type == DT_INT8:
        return struct.pack("<b", int(value))
    if data_type == DT_UINT8:
        return struct.pack("<B", int(value))
    if data_type == DT_INT16:
        return struct.pack("<h", int(value))
    if data_type == DT_UINT16:
        return struct.pack("<H", int(value))
    if data_type == DT_INT32:
        return struct.pack("<i", int(value))
    if data_type == DT_UINT32:
        return struct.pack("<I", int(value))
    if data_type == DT_INT64:
        return struct.pack("<q", int(value))
    if data_type == DT_UINT64:
        return struct.pack("<Q", int(value))
    if data_type == DT_STRING:
        return encode_ptp_string(str(value))
    if data_type in (DT_AUINT8, DT_AINT8, DT_AUINT16, DT_AINT16,
                     DT_AUINT32, DT_AINT32, DT_AUINT64, DT_AINT64):
        base = {
            DT_AUINT8: DT_UINT8, DT_AINT8: DT_INT8,
            DT_AUINT16: DT_UINT16, DT_AINT16: DT_INT16,
            DT_AUINT32: DT_UINT32, DT_AINT32: DT_INT32,
            DT_AUINT64: DT_UINT64, DT_AINT64: DT_INT64,
        }[data_type]
        items = list(value)
        return struct.pack("<I", len(items)) + b"".join(
            encode_value(base, item) for item in items
        )
    raise ValueError(f"unsupported MTP data type 0x{data_type:04x}")


def _format_for_name(name: str, is_dir: bool = False) -> int:
    if is_dir:
        return FMT_ASSOCIATION
    return _FORMAT_BY_EXT.get(Path(name).suffix.lower(), FMT_UNDEFINED)


def _format_time(mtime: float | int | None) -> str:
    if not mtime:
        return ""
    try:
        return time.strftime("%Y%m%dT%H%M%S", time.gmtime(int(mtime)))
    except (OverflowError, OSError, ValueError):
        return ""


def _is_folder_kind(kind: str) -> bool:
    return kind in ("downloads", "apps", "app", "slot", "dir")


def _safe_upload_name(name: str) -> bool:
    return bool(
        name
        and name not in (".", "..")
        and "\x00" not in name
        and "/" not in name
        and "\\" not in name
        and not name.startswith(".")
        and len(name.encode("utf-8", "replace")) <= 255
    )


# --------------------------------------------------------------------------
# FunctionFS descriptors and transport
# --------------------------------------------------------------------------

def ffs_descriptors() -> bytes:
    """FunctionFS descriptors for the MTP interface (FS + HS)."""
    intf = struct.pack(
        "<BBBBBBBBB", 9, 0x04, 0x00, 0x00, 0x03,
        0x06, 0x01, 0x01, 1,  # Still Image / Still Image Capture / PIMA
    )

    def ep(addr: int, attrs: int, max_packet: int, interval: int) -> bytes:
        return struct.pack("<BBBBHB", 7, 0x05, addr, attrs,
                           max_packet, interval)

    # Descriptor order defines the FunctionFS endpoint file names:
    # ep1 = Bulk IN, ep2 = Bulk OUT, ep3 = Interrupt IN.
    fs = intf + ep(0x81, 0x02, 64, 0) + ep(0x02, 0x02, 64, 0) + ep(0x83, 0x03, 16, 10)
    hs = intf + ep(0x81, 0x02, 512, 0) + ep(0x02, 0x02, 512, 0) + ep(0x83, 0x03, 16, 9)
    flags = 0x01 | 0x02  # HAS_FS_DESC | HAS_HS_DESC
    length = 20 + len(fs) + len(hs)
    head = struct.pack("<IIIII", 3, length, flags, 4, 4)
    return head + fs + hs


def ffs_strings(interface_name: str = "bigOS MTP") -> bytes:
    body = struct.pack("<H", 0x0409) + interface_name.encode("utf-8") + b"\x00"
    length = 16 + len(body)
    return struct.pack("<IIII", 2, length, 1, 1) + body


@dataclass
class ContainerHeader:
    length: int
    type: int
    code: int
    txid: int


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        try:
            written = os.write(fd, view)
        except InterruptedError:
            continue
        if written <= 0:
            raise OSError(errno.EIO, "short write to FunctionFS endpoint")
        view = view[written:]


def _read_exact(fd: int, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        try:
            part = os.read(fd, count - len(chunks))
        except InterruptedError:
            continue
        if not part:
            if not chunks:
                return b""
            raise EOFError("short read from FunctionFS endpoint")
        chunks.extend(part)
    return bytes(chunks)


class FfsTransport:
    """FunctionFS endpoint transport.

    ep0 is the control/descriptor file; ep1 is Bulk IN (device -> host),
    ep2 is Bulk OUT (host -> device) and ep3 is Interrupt IN (events).
    """

    CHUNK = 64 * 1024

    def __init__(self, ffs_dir: str | Path = "/dev/ffs-mtp"):
        self.dir = Path(ffs_dir)
        self.ep0 = -1
        self.ep_in = -1
        self.ep_out = -1
        self.ep_int = -1
        self._rx = bytearray()
        self._write_lock = threading.Lock()
        self._closing = threading.Event()
        self._event_thread: threading.Thread | None = None

    def configure(self, ready_marker: str | Path | None = None) -> None:
        ep0_path = self.dir / "ep0"
        self.ep0 = os.open(ep0_path, os.O_RDWR)
        _write_all(self.ep0, ffs_descriptors())
        _write_all(self.ep0, ffs_strings())
        # Endpoint files appear as soon as the descriptors are accepted.
        last_error: OSError | None = None
        for _ in range(50):
            try:
                self.ep_in = os.open(self.dir / "ep1", os.O_RDWR)
                self.ep_out = os.open(self.dir / "ep2", os.O_RDWR)
                self.ep_int = os.open(self.dir / "ep3", os.O_RDWR)
                break
            except OSError as exc:
                last_error = exc
                for fd in (self.ep_in, self.ep_out, self.ep_int):
                    if fd >= 0:
                        os.close(fd)
                self.ep_in = self.ep_out = self.ep_int = -1
                time.sleep(0.1)
        if self.ep_in < 0 or self.ep_out < 0:
            raise OSError(f"FunctionFS endpoints did not appear: {last_error}")
        try:
            os.set_blocking(self.ep_int, False)
        except OSError:
            pass
        if ready_marker is not None:
            marker = Path(ready_marker)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("ready\n")
            os.chmod(marker, 0o644)
        self._event_thread = threading.Thread(
            target=self._drain_events, name="bigos-mtpd-ep0", daemon=True
        )
        self._event_thread.start()

    def _drain_events(self) -> None:
        # Reading ep0 is required so the FunctionFS event queue does not fill
        # while the host binds, resets or suspends the function.
        while not self._closing.is_set():
            try:
                data = os.read(self.ep0, 1024)
            except InterruptedError:
                continue
            except OSError:
                break
            if not data:
                break
            # struct usb_functionfs_event is 12 bytes; type is at offset 8.
            for offset in range(0, len(data) - 11, 12):
                event_type = data[offset + 8]
                if event_type == 3:  # FUNCTIONFS_DISABLE
                    log.debug("MTP function disabled by host")
                elif event_type == 2:  # FUNCTIONFS_ENABLE
                    log.debug("MTP function enabled by host")

    def _read_more(self) -> bytes:
        """Read one FunctionFS OUT transfer into the shared byte buffer.

        FunctionFS endpoint reads complete per USB transfer, not per requested
        byte count.  A command with parameters arrives as one 16+ byte packet
        and the data phase as its own packets, so a small fixed-size read would
        truncate or stall the transfer.  Keep a stream buffer and parse MTP
        containers out of it.
        """
        while True:
            try:
                return os.read(self.ep_out, self.CHUNK)
            except InterruptedError:
                continue

    def _fill(self, count: int) -> bool:
        while len(self._rx) < count:
            chunk = self._read_more()
            if not chunk:
                if not self._rx:
                    return False
                raise EOFError("short read from FunctionFS endpoint")
            self._rx.extend(chunk)
        return True

    def read_header(self) -> ContainerHeader | None:
        if not self._fill(12):
            return None
        raw = bytes(self._rx[:12])
        del self._rx[:12]
        length, ctype, code, txid = struct.unpack("<IHHI", raw)
        if length < 12:
            raise ValueError(f"invalid MTP container length {length}")
        return ContainerHeader(length=length, type=ctype, code=code, txid=txid)

    def iter_payload(self, length: int) -> Iterator[bytes]:
        remaining = max(0, length - 12)
        while remaining:
            if not self._rx:
                chunk = self._read_more()
                if not chunk:
                    raise EOFError("short MTP data transfer")
                self._rx.extend(chunk)
            take = min(len(self._rx), remaining)
            data = bytes(self._rx[:take])
            del self._rx[:take]
            remaining -= take
            yield data

    def send_container(self, ctype: int, code: int, txid: int,
                       payload: bytes | Iterable[bytes],
                       payload_length: int | None = None) -> None:
        if isinstance(payload, (bytes, bytearray, memoryview)):
            data_chunks: Iterable[bytes] = (bytes(payload),)
            if payload_length is None:
                payload_length = len(payload)
        else:
            data_chunks = payload
            if payload_length is None:
                raise ValueError("payload_length is required for streamed payloads")
        header = struct.pack("<IHHI", 12 + int(payload_length), ctype, code, txid)
        with self._write_lock:
            # Write the container header together with its first payload
            # bytes: FunctionFS sends one USB transfer per write(), and a
            # bare 12-byte header becomes a short packet that hosts may treat
            # as the end of the transfer/container.
            prefix = header
            for chunk in data_chunks:
                if not chunk:
                    continue
                _write_all(self.ep_in, prefix + bytes(chunk))
                prefix = b""
            if prefix:
                _write_all(self.ep_in, prefix)

    def send_event(self, code: int, params: tuple[int, ...] = ()) -> None:
        if self.ep_int < 0:
            return
        payload = b"".join(struct.pack("<I", p) for p in params)
        header = struct.pack("<IHHI", 12 + len(payload), TYPE_EVENT, code, 0)
        try:
            with self._write_lock:
                _write_all(self.ep_int, header + payload)
        except OSError as exc:
            # Events are advisory; a host that never reads the interrupt
            # endpoint must not break an upload or listing.
            log.debug("MTP event 0x%04x not delivered: %s", code, exc)

    def close(self) -> None:
        self._closing.set()
        for attr in ("ep_in", "ep_out", "ep_int", "ep0"):
            fd = getattr(self, attr)
            if fd >= 0:
                setattr(self, attr, -1)
                try:
                    os.close(fd)
                except OSError:
                    pass


# --------------------------------------------------------------------------
# Virtual manifest/storage tree
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SlotSpec:
    app_id: str
    app_name: str
    slot: manifest_mod.FileSlot
    manifest: manifest_mod.Manifest
    host_dir: Path


@dataclass
class VirtualNode:
    handle: int
    parent: int
    name: str
    kind: str
    key: tuple
    path: Path | None = None
    size: int = 0
    mtime: float = 0.0
    format: int = FMT_UNDEFINED
    app_id: str | None = None
    slot_id: str | None = None
    slot: manifest_mod.FileSlot | None = None
    manifest: manifest_mod.Manifest | None = None
    children: list[int] = field(default_factory=list)

    @property
    def is_folder(self) -> bool:
        return _is_folder_kind(self.kind)


def _safe_label(value: str, fallback: str) -> str:
    cleaned = "".join(
        "_" if ch in "/\\\x00\r\n" else ch for ch in (value or "")
    ).strip()
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    return cleaned[:64]


def _default_downloads_dir(root: str | Path = "/") -> Path:
    rootp = Path(root)
    home = f"/home/{accounts.default_accounts()['shell']['name']}"
    try:
        acct = accounts.load_accounts(paths.under(rootp, paths.ACCOUNTS_FILE))
        home = acct["shell"]["home"]
    except Exception:  # noqa: BLE001 - missing/invalid accounts falls back
        pass
    return rootp / home.lstrip("/") / "Downloads"


class VirtualTree:
    """The MTP-visible tree derived from manifests and the Downloads folder."""

    def __init__(self, *, root: str | Path = "/",
                 downloads_dir: str | Path | None = None,
                 verify: bool = True,
                 pubkey_dir: str | Path | None = None,
                 minisign: str | None = None):
        self.root = Path(root)
        self.downloads_dir = Path(downloads_dir) if downloads_dir is not None else _default_downloads_dir(self.root)
        self.verify = verify
        self.pubkey_dir = pubkey_dir
        self.minisign = minisign
        self.nodes: dict[int, VirtualNode] = {}
        self._by_key: dict[tuple, VirtualNode] = {}
        self._handle_by_key: dict[tuple, int] = {}
        self._next_handle = 1

    def load_specs(self) -> list[SlotSpec]:
        bundles = paths.under(self.root, paths.APP_BUNDLES)
        specs: list[SlotSpec] = []
        if not bundles.is_dir() or bundles.is_symlink():
            return specs
        used_app_names: set[str] = set()
        for app_dir in sorted(bundles.iterdir(), key=lambda p: p.name):
            if not app_dir.is_dir() or app_dir.is_symlink():
                continue
            app_id = app_dir.name
            if not accounts.valid_app_id(app_id):
                continue
            if not (app_dir / "manifest.json").is_file():
                continue
            try:
                man = appfiles.load_installed_manifest(
                    app_id, self.root, verify=self.verify,
                    pubkey_dir=self.pubkey_dir, minisign=self.minisign,
                )
            except Exception as exc:  # noqa: BLE001 - one bad app is skipped
                log.warning("skipping app %s: %s", app_id, exc)
                continue
            if not man.files:
                continue
            base_name = _safe_label(man.name or app_id, app_id)
            app_name = base_name
            suffix = 2
            while app_name in used_app_names:
                app_name = f"{base_name} ({suffix})"
                suffix += 1
            used_app_names.add(app_name)
            for slot in man.files:
                host_dir = appfiles.slot_host_dir(app_id, slot.id, self.root)
                specs.append(SlotSpec(
                    app_id=app_id, app_name=app_name, slot=slot,
                    manifest=man, host_dir=host_dir,
                ))
        return specs

    def ensure_downloads(self) -> Path:
        downloads = self.downloads_dir
        if downloads.is_symlink():
            raise MtpError(RESP_ACCESS_DENIED, "Downloads is a symlink")
        if not downloads.exists():
            downloads.mkdir(parents=True, exist_ok=True)
            if os.geteuid() == 0:
                try:
                    os.chown(downloads, accounts.shell_uid(self.root),
                             accounts.shell_gid(self.root))
                except OSError:
                    pass
        if not downloads.is_dir():
            raise MtpError(RESP_GENERAL_ERROR, "Downloads is not a directory")
        try:
            os.chmod(downloads, 0o755)
        except OSError:
            pass
        return downloads

    def _alloc_node(self, key: tuple, **kwargs) -> VirtualNode:
        if key in self._handle_by_key:
            handle = self._handle_by_key[key]
        else:
            handle = self._next_handle
            self._next_handle += 1
            self._handle_by_key[key] = handle
        node = VirtualNode(handle=handle, key=key, **kwargs)
        self.nodes[handle] = node
        self._by_key[key] = node
        return node

    def refresh(self) -> None:
        old_handles = self._handle_by_key
        self.nodes = {}
        self._by_key = {}
        self._handle_by_key = dict(old_handles)
        live_keys: set[tuple] = set()

        def add(key: tuple, **kwargs) -> VirtualNode:
            live_keys.add(key)
            return self._alloc_node(key, **kwargs)

        # Root: Downloads + Apps
        downloads = add(
            ("downloads",), parent=0, name="Downloads", kind="downloads",
            path=self.downloads_dir, format=FMT_ASSOCIATION,
        )
        apps = add(
            ("apps",), parent=0, name="Apps", kind="apps",
            format=FMT_ASSOCIATION,
        )

        # Downloads: a regular, symlink-free recursive view of ~/Downloads.
        if self.downloads_dir.exists() and self.downloads_dir.is_dir() and not self.downloads_dir.is_symlink():
            self._scan_downloads(downloads, self.downloads_dir, add)

        # Apps: virtual folders generated from each installed signed manifest.
        app_nodes: dict[str, VirtualNode] = {}
        for spec in self.load_specs():
            app_node = app_nodes.get(spec.app_id)
            if app_node is None:
                app_node = add(
                    ("app", spec.app_id), parent=apps.handle,
                    name=spec.app_name, kind="app",
                    format=FMT_ASSOCIATION, app_id=spec.app_id,
                )
                app_nodes[spec.app_id] = app_node
            slot_node = add(
                ("slot", spec.app_id, spec.slot.id), parent=app_node.handle,
                name=spec.slot.id, kind="slot", format=FMT_ASSOCIATION,
                app_id=spec.app_id, slot_id=spec.slot.id,
                slot=spec.slot, manifest=spec.manifest,
                path=spec.host_dir,
            )
            if spec.host_dir.is_dir() and not spec.host_dir.is_symlink():
                for entry in sorted(spec.host_dir.iterdir(), key=lambda p: p.name.lower()):
                    if entry.is_symlink():
                        continue
                    try:
                        st = entry.lstat()
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    add(
                        ("slotfile", spec.app_id, spec.slot.id, entry.name),
                        parent=slot_node.handle, name=entry.name,
                        kind="slot_file", path=entry,
                        size=st.st_size, mtime=st.st_mtime,
                        format=_format_for_name(entry.name),
                        app_id=spec.app_id, slot_id=spec.slot.id,
                        slot=spec.slot, manifest=spec.manifest,
                    )

        # Remove handle mappings for keys that disappeared, so a later file
        # with the same name gets a fresh handle instead of resurrecting an old
        # one the host may have cached.
        for key in list(self._handle_by_key):
            if key not in live_keys:
                del self._handle_by_key[key]

        # Build child lists sorted by display name, preserving parent order.
        for node in self.nodes.values():
            node.children = []
        for node in self.nodes.values():
            if node.parent == 0:
                continue
            parent = self.nodes.get(node.parent)
            if parent is not None:
                parent.children.append(node.handle)
        for node in self.nodes.values():
            node.children.sort(key=lambda h: self.nodes[h].name.lower())

    def _scan_downloads(self, parent: VirtualNode, directory: Path, add) -> None:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.name.startswith(".mtp-"):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            key = parent.key + (entry.name,)
            if stat.S_ISDIR(st.st_mode):
                node = add(
                    key, parent=parent.handle, name=entry.name, kind="dir",
                    path=entry, mtime=st.st_mtime, format=FMT_ASSOCIATION,
                )
                self._scan_downloads(node, entry, add)
            elif stat.S_ISREG(st.st_mode):
                add(
                    key, parent=parent.handle, name=entry.name, kind="file",
                    path=entry, size=st.st_size, mtime=st.st_mtime,
                    format=_format_for_name(entry.name),
                )

    def get(self, handle: int) -> VirtualNode:
        node = self.nodes.get(handle)
        if node is None:
            raise MtpError(RESP_INVALID_OBJECT_HANDLE, f"unknown handle {handle}")
        return node

    def reserve_handle(self, key: tuple) -> int:
        """Allocate the handle a pending upload will have once it lands."""
        handle = self._handle_by_key.get(key)
        if handle is None:
            handle = self._next_handle
            self._next_handle += 1
            self._handle_by_key[key] = handle
        return handle

    def find_key(self, key: tuple) -> VirtualNode | None:
        return self._by_key.get(key)

    def roots(self) -> list[int]:
        nodes = [n for n in self.nodes.values() if n.parent == 0]
        nodes.sort(key=lambda n: n.name.lower())
        return [n.handle for n in nodes]

    def children(self, handle: int) -> list[int]:
        # libmtp asks for root children with parent 0xffffffff
        # (PTP_GOH_ROOT_PARENT); the MTP spec root is 0.
        if handle in (0, 0xFFFFFFFF):
            return self.roots()
        return list(self.get(handle).children)

    def descendants(self, handle: int) -> list[VirtualNode]:
        result: list[VirtualNode] = []
        stack = list(self.get(handle).children)
        while stack:
            child = self.get(stack.pop())
            result.append(child)
            stack.extend(child.children)
        return result

    def all_nodes(self) -> list[VirtualNode]:
        return sorted(self.nodes.values(), key=lambda n: n.handle)


# --------------------------------------------------------------------------
# MTP responder
# --------------------------------------------------------------------------

@dataclass
class PendingUpload:
    storage_id: int
    parent_handle: int
    filename: str
    size: int
    format: int
    node: VirtualNode
    target_key: tuple


class MtpResponder:
    """MTP protocol state machine operating on a FunctionFS-like transport."""

    def __init__(self, *, root: str | Path = "/",
                 downloads_dir: str | Path | None = None,
                 verify: bool = True,
                 pubkey_dir: str | Path | None = None,
                 minisign: str | None = None,
                 serial: str = "bigos-starlte",
                 model: str = "Galaxy S9 (bigOS)",
                 version: str = "1.0"):
        self.root = Path(root)
        self.tree = VirtualTree(
            root=root, downloads_dir=downloads_dir, verify=verify,
            pubkey_dir=pubkey_dir, minisign=minisign,
        )
        self.serial = serial
        self.model = model
        self.version = version
        self.session_open = False
        self.session_id: int | None = None
        self.pending_upload: PendingUpload | None = None
        self._pending_events: list[tuple[int, tuple[int, ...]]] = []
        self.tree.ensure_downloads()
        self.tree.refresh()

    # -- transport helpers -------------------------------------------------

    @staticmethod
    def _send_response(transport, header: ContainerHeader, code: int,
                       params: tuple[int, ...] = ()) -> None:
        payload = b"".join(struct.pack("<I", p) for p in params)
        transport.send_container(TYPE_RESPONSE, code, header.txid, payload)

    def _send_data(self, transport, header: ContainerHeader,
                   data: bytes | Iterable[bytes], payload_length: int,
                   response_params: tuple[int, ...] = ()) -> None:
        transport.send_container(TYPE_DATA, header.code, header.txid,
                                 data, payload_length=payload_length)
        self._send_response(transport, header, RESP_OK, response_params)

    def _send_file(self, transport, header: ContainerHeader, path: Path,
                   offset: int = 0, count: int | None = None,
                   response_params: tuple[int, ...] = ()) -> None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError as exc:
            raise MtpError(RESP_ACCESS_DENIED, str(exc)) from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise MtpError(RESP_ACCESS_DENIED, "not a regular file")
            size = st.st_size
            start = max(0, min(int(offset), size))
            available = size - start
            length = available if count is None else max(0, min(int(count), available))
            os.lseek(fd, start, os.SEEK_SET)

            def chunks() -> Iterator[bytes]:
                remaining = length
                while remaining > 0:
                    chunk = os.read(fd, min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

            self._send_data(transport, header, chunks(), length, response_params)
        finally:
            os.close(fd)

    def _read_data_bytes(self, transport, header: ContainerHeader,
                         limit: int = 4 * 1024 * 1024) -> bytes:
        nxt = transport.read_header()
        if nxt is None:
            raise MtpError(RESP_INCOMPLETE_TRANSFER, "missing data container")
        if nxt.type != TYPE_DATA:
            raise MtpError(RESP_INCOMPLETE_TRANSFER, "expected data container")
        if nxt.length - 12 > limit:
            for _ in transport.iter_payload(nxt.length):
                pass
            raise MtpError(RESP_OBJECT_TOO_LARGE, "data container too large")
        return b"".join(transport.iter_payload(nxt.length))

    def _read_data_container(self, transport) -> tuple[ContainerHeader, Iterator[bytes]]:
        nxt = transport.read_header()
        if nxt is None:
            raise MtpError(RESP_INCOMPLETE_TRANSFER, "missing data container")
        if nxt.type != TYPE_DATA:
            raise MtpError(RESP_INCOMPLETE_TRANSFER, "expected data container")
        return nxt, transport.iter_payload(nxt.length)

    def _flush_events(self, transport) -> None:
        events, self._pending_events = self._pending_events, []
        for code, params in events:
            if hasattr(transport, "send_event"):
                transport.send_event(code, params)

    # -- datasets ----------------------------------------------------------

    @staticmethod
    def _object_info(node: VirtualNode) -> bytes:
        ce = _format_time(node.mtime)
        return b"".join([
            struct.pack("<I", STORAGE_ID),
            struct.pack("<H", node.format),
            struct.pack("<H", 0),
            struct.pack("<I", min(node.size, 0xFFFFFFFF)),
            struct.pack("<H", 0),
            struct.pack("<I", 0),
            struct.pack("<I", 0),
            struct.pack("<I", 0),
            struct.pack("<I", 0),
            struct.pack("<I", 0),
            struct.pack("<I", 0),
            struct.pack("<I", node.parent),
            struct.pack("<H", 1 if node.is_folder else 0),
            struct.pack("<I", 0),
            struct.pack("<I", 0),
            encode_ptp_string(node.name),
            encode_ptp_string(ce),
            encode_ptp_string(ce),
            encode_ptp_string(""),
        ])

    def _device_info(self) -> bytes:
        operations = [
            OP_GET_DEVICE_INFO, OP_OPEN_SESSION, OP_CLOSE_SESSION,
            OP_GET_STORAGE_IDS, OP_GET_STORAGE_INFO, OP_GET_NUM_OBJECTS,
            OP_GET_OBJECT_HANDLES, OP_GET_OBJECT_INFO, OP_GET_OBJECT,
            OP_GET_THUMB, OP_DELETE_OBJECT, OP_SEND_OBJECT_INFO,
            OP_SEND_OBJECT, OP_RESET_DEVICE, OP_GET_DEVICE_PROP_DESC,
            OP_GET_DEVICE_PROP_VALUE, OP_SET_DEVICE_PROP_VALUE,
            OP_GET_PARTIAL_OBJECT, OP_GET_OBJECT_PROPS_SUPPORTED,
            OP_GET_OBJECT_PROP_DESC, OP_GET_OBJECT_PROP_VALUE,
            OP_SET_OBJECT_PROP_VALUE, OP_GET_OBJECT_PROP_LIST,
            OP_SET_OBJECT_PROP_LIST, OP_GET_OBJECT_REFERENCES,
            OP_SET_OBJECT_REFERENCES,
        ]
        events = [EVENT_OBJECT_ADDED, EVENT_OBJECT_REMOVED, EVENT_OBJECT_DELETED]
        props = sorted(self._device_props().keys())
        playback = [FMT_ASSOCIATION, FMT_TEXT, FMT_WAV, FMT_MP3, FMT_FLAC,
                    FMT_OGG, FMT_OPUS, FMT_EXIF_JPEG, FMT_PNG, FMT_UNDEFINED]
        out = bytearray()
        out += struct.pack("<HIH", 100, 6, 100)
        out += encode_ptp_string("microsoft.com: 1.0;")
        out += struct.pack("<H", 0)
        for values in (operations, events, props, [], playback):
            out += struct.pack("<I", len(values))
            for value in values:
                out += struct.pack("<H", value)
        out += encode_ptp_string("bigOS")
        out += encode_ptp_string(self.model)
        out += encode_ptp_string(self.version)
        out += encode_ptp_string(self.serial)
        return bytes(out)

    def _storage_info(self) -> bytes:
        base = self.tree.downloads_dir if self.tree.downloads_dir.exists() else self.root
        try:
            sv = os.statvfs(base)
            total = sv.f_blocks * sv.f_frsize
            free = sv.f_bavail * sv.f_frsize
        except OSError:
            total = free = 0
        return b"".join([
            struct.pack("<HHH", 4, 2, 0),  # removable RAM, hierarchical, free
            struct.pack("<Q", total),
            struct.pack("<Q", free),
            struct.pack("<I", 1024),
            encode_ptp_string("Internal storage"),
            encode_ptp_string("bigOS"),
        ])

    def _device_props(self) -> dict[int, tuple[int, object, bool]]:
        # code -> (data type, current value, is writable)
        battery = 100
        try:
            battery = int(Path("/sys/class/power_supply/max170xx_battery/capacity").read_text().strip())
        except Exception:  # noqa: BLE001
            pass
        battery = max(0, min(100, battery))
        return {
            DEVPROP_BATTERY_LEVEL: (DT_UINT8, battery, False),
            DEVPROP_MANUFACTURER: (DT_STRING, "bigOS", False),
            DEVPROP_MODEL: (DT_STRING, self.model, False),
            DEVPROP_DEVICE_VERSION: (DT_STRING, self.version, False),
            DEVPROP_SERIAL_NUMBER: (DT_STRING, self.serial, False),
        }

    def _object_prop_values(self, node: VirtualNode) -> dict[int, tuple[int, bytes]]:
        ce = _format_time(node.mtime)
        values: dict[int, tuple[int, object]] = {
            PROP_STORAGE_ID: (DT_UINT32, STORAGE_ID),
            PROP_OBJECT_FORMAT: (DT_UINT16, node.format),
            PROP_PROTECTION_STATUS: (DT_UINT16, 0),
            PROP_OBJECT_SIZE: (DT_UINT32, min(node.size, 0xFFFFFFFF)),
            PROP_ASSOCIATION_TYPE: (DT_UINT16, 1 if node.is_folder else 0),
            PROP_ASSOCIATION_DESC: (DT_UINT32, 0),
            PROP_OBJECT_FILENAME: (DT_STRING, node.name),
            PROP_DATE_CREATED: (DT_STRING, ce),
            PROP_DATE_MODIFIED: (DT_STRING, ce),
            PROP_KEYWORDS: (DT_STRING, ""),
            PROP_PARENT_OBJECT: (DT_UINT32, node.parent),
        }
        return {
            code: (dtype, encode_value(dtype, value))
            for code, (dtype, value) in values.items()
        }

    # -- command dispatch --------------------------------------------------

    def handle_command(self, transport, header: ContainerHeader) -> None:
        try:
            if header.type != TYPE_COMMAND:
                # Data containers are consumed by their command handler.  A
                # stray one is drained to keep the stream in sync.
                for _ in transport.iter_payload(header.length):
                    pass
                return
            raw = b"".join(transport.iter_payload(header.length))
            if len(raw) % 4:
                raise MtpError(RESP_PARAMETER_NOT_SUPPORTED, "misaligned command parameters")
            params = tuple(struct.unpack("<" + "I" * (len(raw) // 4), raw)) if raw else ()
            self._dispatch(transport, header, params)
        except MtpError as exc:
            log.info("MTP %s (txid %d): %s", hex(header.code), header.txid, exc)
            try:
                self._send_response(transport, header, exc.code)
            except OSError:
                pass
        except (EOFError, BrokenPipeError, ConnectionError):
            raise
        except OSError as exc:
            log.warning("MTP %s I/O error: %s", hex(header.code), exc)
            try:
                self._send_response(transport, header, RESP_GENERAL_ERROR)
            except OSError:
                pass
        try:
            self._flush_events(transport)
        except OSError:
            pass

    def serve_forever(self, transport, *, max_containers: int | None = None) -> None:
        served = 0
        while max_containers is None or served < max_containers:
            header = transport.read_header()
            if header is None:
                return
            self.handle_command(transport, header)
            served += 1

    def _dispatch(self, transport, header: ContainerHeader,
                  params: tuple[int, ...]) -> None:
        code = header.code
        # Data-out operations must consume their data container even when the
        # request is rejected, or the bulk stream loses framing.
        if code == OP_SEND_OBJECT_INFO:
            self._handle_send_object_info(transport, header, params)
            return
        if code == OP_SEND_OBJECT:
            self._handle_send_object(transport, header, params)
            return
        if code in (OP_SEND_OBJECT_PROP_LIST, OP_SET_OBJECT_PROP_LIST):
            self._read_data_bytes(transport, header)
            raise MtpError(RESP_OPERATION_NOT_SUPPORTED, "property-list upload not supported")
        if code not in (OP_GET_DEVICE_INFO, OP_OPEN_SESSION,
                        OP_GET_DEVICE_PROP_DESC, OP_GET_DEVICE_PROP_VALUE) and not self.session_open:
            raise MtpError(RESP_SESSION_NOT_OPEN, "OpenSession first")

        if code == OP_GET_DEVICE_INFO:
            data = self._device_info()
            self._send_data(transport, header, data, len(data))
        elif code == OP_OPEN_SESSION:
            session = params[0] if params else 1
            self.session_open = True
            self.session_id = session
            self.pending_upload = None
            self.tree.refresh()
            self._send_response(transport, header, RESP_OK)
        elif code == OP_CLOSE_SESSION:
            if not self.session_open:
                raise MtpError(RESP_SESSION_NOT_OPEN)
            self.session_open = False
            self.session_id = None
            self.pending_upload = None
            self._send_response(transport, header, RESP_OK)
        elif code == OP_RESET_DEVICE:
            self.session_open = False
            self.session_id = None
            self.pending_upload = None
            self._send_response(transport, header, RESP_OK)
        elif code == OP_GET_STORAGE_IDS:
            data = struct.pack("<II", 1, STORAGE_ID)
            self._send_data(transport, header, data, len(data))
        elif code == OP_GET_STORAGE_INFO:
            storage = params[0] if params else STORAGE_ID
            if storage not in (0, STORAGE_ID):
                raise MtpError(RESP_INVALID_STORAGE_ID)
            data = self._storage_info()
            self._send_data(transport, header, data, len(data))
        elif code == OP_GET_NUM_OBJECTS:
            self._handle_get_num_objects(transport, header, params)
        elif code == OP_GET_OBJECT_HANDLES:
            self._handle_get_object_handles(transport, header, params)
        elif code == OP_GET_OBJECT_INFO:
            self._handle_get_object_info(transport, header, params)
        elif code == OP_GET_OBJECT:
            self._handle_get_object(transport, header, params)
        elif code == OP_GET_PARTIAL_OBJECT:
            self._handle_get_partial_object(transport, header, params)
        elif code == OP_GET_THUMB:
            raise MtpError(RESP_NO_THUMBNAIL_PRESENT)
        elif code == OP_DELETE_OBJECT:
            self._handle_delete_object(transport, header, params)
        elif code == OP_GET_DEVICE_PROP_DESC:
            self._handle_get_device_prop_desc(transport, header, params)
        elif code == OP_GET_DEVICE_PROP_VALUE:
            self._handle_get_device_prop_value(transport, header, params)
        elif code == OP_SET_DEVICE_PROP_VALUE:
            prop = params[0] if params else 0
            if prop in self._device_props():
                raise MtpError(RESP_DEVICE_PROP_NOT_SUPPORTED, "read-only property")
            raise MtpError(RESP_DEVICE_PROP_NOT_SUPPORTED)
        elif code == OP_GET_OBJECT_PROPS_SUPPORTED:
            self._handle_get_object_props_supported(transport, header, params)
        elif code == OP_GET_OBJECT_PROP_DESC:
            self._handle_get_object_prop_desc(transport, header, params)
        elif code == OP_GET_OBJECT_PROP_VALUE:
            self._handle_get_object_prop_value(transport, header, params)
        elif code == OP_GET_OBJECT_PROP_LIST:
            self._handle_get_object_prop_list(transport, header, params)
        elif code == OP_SET_OBJECT_PROP_VALUE:
            raise MtpError(RESP_OPERATION_NOT_SUPPORTED)
        elif code in (OP_GET_OBJECT_REFERENCES, OP_SET_OBJECT_REFERENCES):
            raise MtpError(RESP_OPERATION_NOT_SUPPORTED)
        else:
            raise MtpError(RESP_OPERATION_NOT_SUPPORTED, f"unsupported operation 0x{code:04x}")

    # -- individual operations --------------------------------------------

    def _handle_get_num_objects(self, transport, header, params) -> None:
        storage = params[0] if len(params) > 0 else 0
        fmt = params[1] if len(params) > 1 else 0
        parent = params[2] if len(params) > 2 else 0
        if storage not in (0, STORAGE_ID):
            raise MtpError(RESP_INVALID_STORAGE_ID)
        self.tree.refresh()
        handles = self.tree.children(parent)
        count = sum(1 for h in handles
                    if not fmt or self.tree.get(h).format == fmt)
        data = struct.pack("<I", count)
        self._send_data(transport, header, data, len(data))

    def _handle_get_object_handles(self, transport, header, params) -> None:
        storage = params[0] if len(params) > 0 else 0
        fmt = params[1] if len(params) > 1 else 0
        parent = params[2] if len(params) > 2 else 0
        if storage not in (0, STORAGE_ID):
            raise MtpError(RESP_INVALID_STORAGE_ID)
        self.tree.refresh()
        handles = self.tree.children(parent)
        if fmt:
            handles = [h for h in handles if self.tree.get(h).format == fmt]
        data = struct.pack("<I", len(handles)) + b"".join(
            struct.pack("<I", h) for h in handles
        )
        self._send_data(transport, header, data, len(data))

    def _handle_get_object_info(self, transport, header, params) -> None:
        if not params:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        self.tree.refresh()
        node = self.tree.get(params[0])
        data = self._object_info(node)
        self._send_data(transport, header, data, len(data))

    def _handle_get_object(self, transport, header, params) -> None:
        if not params:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        self.tree.refresh()
        node = self.tree.get(params[0])
        if node.kind not in ("file", "slot_file") or node.path is None:
            raise MtpError(RESP_INVALID_OBJECT_HANDLE, "not a file")
        self._send_file(transport, header, node.path)

    def _handle_get_partial_object(self, transport, header, params) -> None:
        if len(params) < 3:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        handle, offset, max_len = params[0], params[1], params[2]
        self.tree.refresh()
        node = self.tree.get(handle)
        if node.kind not in ("file", "slot_file") or node.path is None:
            raise MtpError(RESP_INVALID_OBJECT_HANDLE, "not a file")
        try:
            st = os.lstat(node.path)
        except OSError as exc:
            raise MtpError(RESP_INVALID_OBJECT_HANDLE, str(exc)) from exc
        if not stat.S_ISREG(st.st_mode):
            raise MtpError(RESP_ACCESS_DENIED)
        start = min(offset, st.st_size)
        count = min(max_len, st.st_size - start)
        self._send_file(transport, header, node.path, offset=start,
                        count=count, response_params=(count,))

    def _handle_send_object_info(self, transport, header, params) -> None:
        data = self._read_data_bytes(transport, header)
        if not self.session_open:
            raise MtpError(RESP_SESSION_NOT_OPEN)
        if len(data) < 52:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED, "short ObjectInfo")
        storage = params[0] if len(params) > 0 else STORAGE_ID
        parent_handle = params[1] if len(params) > 1 else 0
        if storage not in (0, STORAGE_ID):
            raise MtpError(RESP_INVALID_STORAGE_ID)
        fmt = struct.unpack_from("<H", data, 4)[0]
        size = struct.unpack_from("<I", data, 8)[0]
        filename, _ = decode_ptp_string(data, 52)
        if not _safe_upload_name(filename):
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED, f"unsafe filename {filename!r}")
        self.tree.refresh()
        parent = self.tree.get(parent_handle)
        if parent.kind in ("downloads", "dir"):
            try:
                self.tree.ensure_downloads()
                if not parent.path:
                    raise MtpError(RESP_INVALID_PARENT_OBJECT)
                parent.path.relative_to(self.tree.downloads_dir)
            except ValueError as exc:
                raise MtpError(RESP_ACCESS_DENIED) from exc
            target_key = parent.key + (filename,)
        elif parent.kind == "slot":
            target_key = ("slotfile", parent.app_id, parent.slot_id, filename)
        else:
            raise MtpError(RESP_INVALID_PARENT_OBJECT)
        reserved_handle = self.tree.reserve_handle(target_key)
        self.pending_upload = PendingUpload(
            storage_id=STORAGE_ID, parent_handle=parent_handle,
            filename=filename, size=size, format=fmt, node=parent,
            target_key=target_key,
        )
        self._send_response(transport, header, RESP_OK,
                            (STORAGE_ID, parent_handle, reserved_handle))

    def _handle_send_object(self, transport, header, params) -> None:
        _, chunks = self._read_data_container(transport)
        pending = self.pending_upload
        self.pending_upload = None
        if not self.session_open or pending is None:
            for _ in chunks:
                pass
            raise MtpError(RESP_SESSION_NOT_OPEN if not self.session_open
                           else RESP_PARAMETER_NOT_SUPPORTED,
                           "no accepted SendObjectInfo")
        node = pending.node
        filename = pending.filename
        total = 0
        stream_done = False
        try:
            if node.kind in ("downloads", "dir"):
                downloads = self.tree.ensure_downloads()
                if node.path is None:
                    raise MtpError(RESP_INVALID_PARENT_OBJECT)
                try:
                    node.path.resolve(strict=True).relative_to(downloads.resolve(strict=True))
                except (OSError, ValueError) as exc:
                    raise MtpError(RESP_ACCESS_DENIED, "parent outside Downloads") from exc
                if node.path.is_symlink() or not node.path.is_dir():
                    raise MtpError(RESP_ACCESS_DENIED, "parent is not a real directory")
                dest = node.path / filename
                if dest.exists() or dest.is_symlink():
                    st = dest.lstat()
                    if stat.S_ISLNK(st.st_mode) or stat.S_ISDIR(st.st_mode):
                        raise MtpError(RESP_ACCESS_DENIED, "refusing to replace symlink/directory")
                fd, tmp_name = tempfile.mkstemp(prefix=".mtp-", dir=node.path)
                tmp = Path(tmp_name)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        for chunk in chunks:
                            stream.write(chunk)
                            total += len(chunk)
                        stream_done = True
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.chmod(tmp, 0o644)
                    if os.geteuid() == 0:
                        os.chown(tmp, accounts.shell_uid(self.root),
                                 accounts.shell_gid(self.root))
                    os.replace(tmp, dest)
                    tmp = None
                finally:
                    if tmp is not None:
                        try:
                            tmp.unlink()
                        except FileNotFoundError:
                            pass
            elif node.kind == "slot":
                tempdir = Path(tempfile.mkdtemp(prefix="bigos-mtp-"))
                staged = tempdir / filename
                try:
                    with open(staged, "wb") as stream:
                        for chunk in chunks:
                            stream.write(chunk)
                            total += len(chunk)
                        stream_done = True
                        stream.flush()
                        os.fsync(stream.fileno())
                    try:
                        appfiles.add_files(
                            node.app_id, [str(staged)],
                            slot_id=node.slot_id, replace=True,
                            root=self.root, verify=self.tree.verify,
                            pubkey_dir=self.tree.pubkey_dir,
                            minisign=self.tree.minisign,
                        )
                    except appfiles.FileImportError as exc:
                        raise MtpError(RESP_ACCESS_DENIED, str(exc)) from exc
                finally:
                    shutil.rmtree(tempdir, ignore_errors=True)
            else:
                for _ in chunks:
                    pass
                stream_done = True
                raise MtpError(RESP_INVALID_PARENT_OBJECT)
        except OSError as exc:
            if not stream_done:
                try:
                    for _ in chunks:
                        pass
                except Exception:  # noqa: BLE001 - already failing
                    pass
            if exc.errno == errno.ENOSPC:
                raise MtpError(RESP_STORE_FULL, str(exc)) from exc
            raise
        except Exception:
            if not stream_done:
                try:
                    for _ in chunks:
                        pass
                except Exception:  # noqa: BLE001 - already failing
                    pass
            raise

        self.tree.refresh()
        new_node = self.tree.find_key(pending.target_key)
        if new_node is not None:
            self._pending_events.append((EVENT_OBJECT_ADDED, (new_node.handle,)))
        log.info("MTP upload %s/%s (%d bytes)",
                 node.app_id or "Downloads", filename, total)
        self._send_response(transport, header, RESP_OK)

    def _handle_delete_object(self, transport, header, params) -> None:
        if not params:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        handle = params[0]
        self.tree.refresh()
        node = self.tree.get(handle)
        if node.kind == "slot_file":
            if not node.app_id or not node.slot_id:
                raise MtpError(RESP_ACCESS_DENIED)
            try:
                appfiles.remove_files(
                    node.app_id, [node.name], slot_id=node.slot_id,
                    root=self.root, verify=self.tree.verify,
                    pubkey_dir=self.tree.pubkey_dir, minisign=self.tree.minisign,
                )
            except appfiles.FileImportError as exc:
                raise MtpError(RESP_ACCESS_DENIED, str(exc)) from exc
        elif node.kind == "file":
            if node.path is None:
                raise MtpError(RESP_ACCESS_DENIED)
            try:
                node.path.unlink()
            except OSError as exc:
                raise MtpError(RESP_ACCESS_DENIED, str(exc)) from exc
        elif node.kind in ("dir",):
            if node.path is None:
                raise MtpError(RESP_ACCESS_DENIED)
            try:
                node.path.rmdir()
            except OSError as exc:
                raise MtpError(RESP_ACCESS_DENIED, str(exc)) from exc
        else:
            raise MtpError(RESP_ACCESS_DENIED, "folder/slot cannot be deleted here")
        self.tree.refresh()
        self._pending_events.append((EVENT_OBJECT_REMOVED, (handle,)))
        self._send_response(transport, header, RESP_OK)

    def _handle_get_device_prop_desc(self, transport, header, params) -> None:
        if not params:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        prop = params[0]
        props = self._device_props()
        if prop not in props:
            raise MtpError(RESP_DEVICE_PROP_NOT_SUPPORTED)
        dtype, value, writable = props[prop]
        default = encode_value(dtype, 0 if dtype in (DT_UINT8, DT_UINT16, DT_UINT32, DT_UINT64) else "")
        current = encode_value(dtype, value)
        data = (struct.pack("<HHB", prop, dtype, 1 if writable else 0)
                + default + current + struct.pack("<B", 0))
        self._send_data(transport, header, data, len(data))

    def _handle_get_device_prop_value(self, transport, header, params) -> None:
        if not params:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        prop = params[0]
        props = self._device_props()
        if prop not in props:
            raise MtpError(RESP_DEVICE_PROP_NOT_SUPPORTED)
        dtype, value, _ = props[prop]
        data = encode_value(dtype, value)
        self._send_data(transport, header, data, len(data))

    def _handle_get_object_props_supported(self, transport, header, params) -> None:
        # format code param; ignore filter and advertise everything we expose.
        sample_node = VirtualNode(handle=0, parent=0, name="x", kind="file",
                                  key=("tmp",), format=FMT_UNDEFINED)
        props = sorted(self._object_prop_values(sample_node).keys())
        data = struct.pack("<I", len(props)) + b"".join(
            struct.pack("<H", p) for p in props
        )
        self._send_data(transport, header, data, len(data))

    def _handle_get_object_prop_desc(self, transport, header, params) -> None:
        if not params:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        prop = params[0]
        sample = VirtualNode(handle=0, parent=0, name="x", kind="file",
                             key=("tmp",), format=FMT_UNDEFINED)
        values = self._object_prop_values(sample)
        if prop not in values:
            raise MtpError(RESP_INVALID_OBJECT_PROP_CODE)
        dtype, _ = values[prop]
        default = encode_value(dtype, 0 if dtype in (DT_UINT16, DT_UINT32, DT_UINT64) else "")
        data = (struct.pack("<HHB", prop, dtype, 0) + default
                + struct.pack("<IB", 0, 0))
        self._send_data(transport, header, data, len(data))

    def _handle_get_object_prop_value(self, transport, header, params) -> None:
        if len(params) < 2:
            raise MtpError(RESP_PARAMETER_NOT_SUPPORTED)
        handle, prop = params[0], params[1]
        self.tree.refresh()
        node = self.tree.get(handle)
        values = self._object_prop_values(node)
        if prop not in values:
            raise MtpError(RESP_INVALID_OBJECT_PROP_CODE)
        data = values[prop][1]
        self._send_data(transport, header, data, len(data))

    def _handle_get_object_prop_list(self, transport, header, params) -> None:
        handle = params[0] if len(params) > 0 else 0
        fmt = params[1] if len(params) > 1 else 0
        prop = params[2] if len(params) > 2 else 0
        depth = params[4] if len(params) > 4 else 0
        self.tree.refresh()
        if handle in (0, 0xFFFFFFFF):
            # 0xffffffff is the MTP wildcard ("all objects") used by libmtp.
            nodes = self.tree.all_nodes()
        else:
            node = self.tree.get(handle)
            nodes = [node]
            if depth:
                nodes.extend(self.tree.descendants(handle))
        entries = bytearray()
        count = 0
        for n in nodes:
            if fmt and n.format != fmt:
                continue
            for code, (dtype, value) in sorted(self._object_prop_values(n).items()):
                if prop and code != prop:
                    continue
                entries += struct.pack("<IHH", n.handle, code, dtype)
                entries += value
                count += 1
        data = struct.pack("<I", count) + bytes(entries)
        self._send_data(transport, header, data, len(data))


# --------------------------------------------------------------------------
# Daemon entry point
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bigos-mtpd",
        description="bigOS MTP responder over FunctionFS (Downloads + virtual Apps)",
    )
    parser.add_argument("--ffs", default="/dev/ffs-mtp",
                        help="mounted FunctionFS directory (default /dev/ffs-mtp)")
    parser.add_argument("--ready-marker", default="/run/bigos-mtpd.ready",
                        help="file touched after descriptors are written")
    parser.add_argument("--root", default="/", help="target root for manifests/storage")
    parser.add_argument("--downloads", default=None,
                        help="host Downloads directory (default shell user's ~/Downloads)")
    parser.add_argument("--log-level", default="INFO")
    ns = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, ns.log_level.upper(), logging.INFO),
                        format="bigos-mtpd: %(levelname)s %(message)s")

    responder = MtpResponder(
        root=ns.root, downloads_dir=ns.downloads, verify=True,
    )
    transport = FfsTransport(ns.ffs)
    try:
        transport.configure(ns.ready_marker)
    except Exception as exc:  # noqa: BLE001
        log.error("cannot configure FunctionFS MTP: %s", exc)
        transport.close()
        return 1
    log.info("ready on %s (Downloads=%s, serial=%s)",
             ns.ffs, responder.tree.downloads_dir, responder.serial)
    try:
        responder.serve_forever(transport)
    except (EOFError, BrokenPipeError, ConnectionError):
        pass
    finally:
        transport.close()
        try:
            Path(ns.ready_marker).unlink()
        except FileNotFoundError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
