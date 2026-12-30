import json
import os
import stat
import struct
import subprocess
import tempfile
import unittest
from collections import deque
from pathlib import Path

from bigos import accounts, mtp

ROOT = Path(__file__).resolve().parents[1]


def make_root(tmp: Path) -> Path:
    root = tmp / "root"
    (root / "etc").mkdir(parents=True)
    (root / "usr/bin").mkdir(parents=True)
    (root / "usr/bin/nologin").write_text("")
    (root / "var/lib/bigos/apps").mkdir(parents=True)
    (root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
    (root / "etc/group").write_text("root:x:0:\n")
    (root / "etc/shadow").write_text("root:!::0:::::\n")
    (root / "etc/gshadow").write_text("root:!::\n")
    return root


def install_app(root: Path, app_id="com.bigos.music", name="Music", files=None) -> Path:
    bundle = root / "usr/lib/bigos/apps" / app_id
    bundle.mkdir(parents=True, exist_ok=True)
    obj = {
        "app_id": app_id,
        "name": name,
        "version": "0.1.0",
        "entrypoint": "main.py",
        "capabilities": ["display.window", "audio.playback"],
        "files": files if files is not None else [{
            "id": "music",
            "directory": "/music",
            "access": "read-only",
            "accept": ["audio/*", ".mp3", ".flac", ".ogg", ".opus", ".wav"],
        }],
    }
    (bundle / "main.py").write_text("#!/bin/sh\n")
    (bundle / "manifest.json").write_text(json.dumps(obj))
    accounts.allocate_app_uid(app_id, root)
    return bundle


def write_audio(path: Path, data=b"OggS" + b"\x00" * 24 + b"\x01vorbis") -> Path:
    path.write_bytes(data)
    path.chmod(0o644)
    return path


def object_info_payload(filename: str, size: int = 0, fmt: int = mtp.FMT_UNDEFINED) -> bytes:
    return b"".join([
        struct.pack("<I", mtp.STORAGE_ID),
        struct.pack("<H", fmt),
        struct.pack("<H", 0),
        struct.pack("<I", size),
        struct.pack("<H", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<H", 0),
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        mtp.encode_ptp_string(filename),
        mtp.encode_ptp_string(""),
        mtp.encode_ptp_string(""),
        mtp.encode_ptp_string(""),
    ])


class MemoryTransport:
    def __init__(self):
        self.incoming = deque()
        self.sent = []
        self.events = []
        self._current = b""

    def queue_command(self, code: int, params=(), txid: int = 1):
        payload = b"".join(struct.pack("<I", p) for p in params)
        self.incoming.append(mtp.ContainerHeader(12 + len(payload), mtp.TYPE_COMMAND, code, txid))
        self.incoming[-1] = (self.incoming[-1], payload)

    def queue_data(self, payload: bytes, code: int = 0, txid: int = 1):
        self.incoming.append((mtp.ContainerHeader(12 + len(payload), mtp.TYPE_DATA, code, txid), payload))

    def read_header(self):
        if not self.incoming:
            return None
        header, self._current = self.incoming.popleft()
        return header

    def iter_payload(self, length: int):
        data = self._current
        self._current = b""
        # Deliberately split small chunks to exercise streamed transfers.
        for offset in range(0, len(data), 3):
            yield data[offset:offset + 3]

    def send_container(self, ctype, code, txid, payload, payload_length=None):
        if isinstance(payload, (bytes, bytearray, memoryview)):
            data = bytes(payload)
            if payload_length is not None and payload_length != len(data):
                raise AssertionError(f"payload length {payload_length} != {len(data)}")
        else:
            data = b"".join(payload)
            if payload_length != len(data):
                raise AssertionError(f"streamed payload length {payload_length} != {len(data)}")
        self.sent.append(mtp.ContainerHeader(12 + len(data), ctype, code, txid))
        self.sent[-1] = (self.sent[-1], data)

    def send_event(self, code, params=()):
        self.events.append((code, tuple(params)))

    def responses(self):
        return [(h.code, struct.unpack("<" + "I" * (len(p) // 4), p) if p else ())
                for h, p in self.sent if h.type == mtp.TYPE_RESPONSE]

    def data(self):
        return [(h.code, p) for h, p in self.sent if h.type == mtp.TYPE_DATA]


class VirtualTreeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_root(self.tmp)
        self.downloads = self.root / "home/bigos/Downloads"
        (self.downloads / "sub").mkdir(parents=True)
        (self.downloads / "note.txt").write_text("hello")
        (self.downloads / "sub" / "photo.png").write_bytes(b"\x89PNG")
        outside = self.tmp / "secret.txt"
        outside.write_text("secret")
        (self.downloads / "escape.txt").symlink_to(outside)
        install_app(self.root)
        self.slot_dir = self.root / "var/lib/bigos/app-files/com.bigos.music/music"
        self.slot_dir.mkdir(parents=True)
        write_audio(self.slot_dir / "existing.ogg")
        self.responder = mtp.MtpResponder(
            root=self.root, downloads_dir=self.downloads, verify=False,
        )
        self.responder.tree.refresh()

    def tearDown(self):
        self._tmp.cleanup()

    def test_virtual_tree_has_downloads_and_manifest_apps(self):
        tree = self.responder.tree
        roots = [tree.get(h).name for h in tree.roots()]
        self.assertEqual(sorted(roots), ["Apps", "Downloads"])
        apps = tree.find_key(("apps",))
        self.assertIsNotNone(apps)
        children = [tree.get(h) for h in tree.children(apps.handle)]
        self.assertEqual([(n.name, n.kind) for n in children], [("Music", "app")])
        slot = tree.find_key(("slot", "com.bigos.music", "music"))
        self.assertIsNotNone(slot)
        slot_children = [tree.get(h).name for h in tree.children(slot.handle)]
        self.assertEqual(slot_children, ["existing.ogg"])

        downloads = tree.find_key(("downloads",))
        download_names = [tree.get(h).name for h in tree.children(downloads.handle)]
        self.assertIn("note.txt", download_names)
        self.assertIn("sub", download_names)
        self.assertNotIn("escape.txt", download_names)
        self.assertIsNone(tree.find_key(("downloads", "escape.txt")))
        sub = tree.find_key(("downloads", "sub", "photo.png"))
        self.assertIsNotNone(sub)
        self.assertEqual(sub.size, 4)

    def test_manifest_slots_are_isolated_and_bad_apps_skipped(self):
        # A bundle without a valid manifest must not become an MTP folder.
        bad = self.root / "usr/lib/bigos/apps/com.example.broken"
        bad.mkdir(parents=True)
        (bad / "manifest.json").write_text("{not json")
        tree = self.responder.tree
        tree.refresh()
        apps = tree.find_key(("apps",))
        names = [tree.get(h).name for h in tree.children(apps.handle)]
        self.assertEqual(names, ["Music"])


class MtpProtocolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = make_root(self.tmp)
        self.downloads = self.root / "home/bigos/Downloads"
        self.downloads.mkdir(parents=True)
        install_app(self.root)
        self.slot_dir = self.root / "var/lib/bigos/app-files/com.bigos.music/music"
        self.slot_dir.mkdir(parents=True)
        self.existing = write_audio(self.slot_dir / "existing.ogg")
        self.responder = mtp.MtpResponder(
            root=self.root, downloads_dir=self.downloads, verify=False,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _serve(self, transport):
        self.responder.serve_forever(transport)

    def test_device_session_storage_listing_and_reads(self):
        t = MemoryTransport()
        t.queue_command(mtp.OP_GET_DEVICE_INFO, txid=0)
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_GET_STORAGE_IDS, txid=2)
        t.queue_command(mtp.OP_GET_STORAGE_INFO, (mtp.STORAGE_ID,), txid=3)
        t.queue_command(mtp.OP_GET_OBJECT_HANDLES, (mtp.STORAGE_ID, 0, 0), txid=4)
        self._serve(t)
        responses = t.responses()
        self.assertEqual(responses[0][0], mtp.RESP_OK)
        self.assertEqual([r[0] for r in responses], [mtp.RESP_OK] * 5)
        info = dict(t.data())[mtp.OP_GET_DEVICE_INFO]
        self.assertEqual(struct.unpack_from("<H", info)[0], 100)
        storage_ids = dict(t.data())[mtp.OP_GET_STORAGE_IDS]
        self.assertEqual(struct.unpack("<II", storage_ids), (1, mtp.STORAGE_ID))
        storage_info = dict(t.data())[mtp.OP_GET_STORAGE_INFO]
        desc, _ = mtp.decode_ptp_string(storage_info, 26)
        self.assertEqual(desc, "Internal storage")
        root_handles_data = [p for h, p in t.data() if h == mtp.OP_GET_OBJECT_HANDLES][0]
        count = struct.unpack_from("<I", root_handles_data)[0]
        self.assertEqual(count, 2)
        root_handles = list(struct.unpack_from("<II", root_handles_data, 4))

        tree = self.responder.tree
        tree.refresh()
        apps = tree.find_key(("apps",))
        slot = tree.find_key(("slot", "com.bigos.music", "music"))
        existing = tree.find_key(("slotfile", "com.bigos.music", "music", "existing.ogg"))
        self.assertIn(apps.handle, root_handles)

        # libmtp requests root children with parent 0xffffffff.
        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_GET_OBJECT_HANDLES, (mtp.STORAGE_ID, 0, 0xFFFFFFFF), txid=2)
        self._serve(t)
        self.assertEqual([r[0] for r in t.responses()], [mtp.RESP_OK] * 2)
        root_alias = [p for h, p in t.data() if h == mtp.OP_GET_OBJECT_HANDLES][0]
        self.assertEqual(struct.unpack_from("<I", root_alias)[0], 2)

        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_GET_OBJECT_HANDLES, (mtp.STORAGE_ID, 0, apps.handle), txid=2)
        t.queue_command(mtp.OP_GET_OBJECT_HANDLES, (mtp.STORAGE_ID, 0, slot.handle), txid=3)
        t.queue_command(mtp.OP_GET_OBJECT_INFO, (slot.handle,), txid=4)
        t.queue_command(mtp.OP_GET_OBJECT, (existing.handle,), txid=5)
        t.queue_command(mtp.OP_GET_PARTIAL_OBJECT, (existing.handle, 2, 4), txid=6)
        self._serve(t)
        self.assertEqual([r[0] for r in t.responses()], [mtp.RESP_OK] * 6)
        data = t.data()
        app_handles = [p for h, p in data if h == mtp.OP_GET_OBJECT_HANDLES][0]
        self.assertEqual(struct.unpack_from("<I", app_handles)[0], 1)
        slot_info = [p for h, p in data if h == mtp.OP_GET_OBJECT_INFO][0]
        fmt = struct.unpack_from("<H", slot_info, 4)[0]
        self.assertEqual(fmt, mtp.FMT_ASSOCIATION)
        name, _ = mtp.decode_ptp_string(slot_info, 52)
        self.assertEqual(name, "music")
        file_data = [p for h, p in data if h == mtp.OP_GET_OBJECT][0]
        self.assertEqual(file_data, self.existing.read_bytes())
        partial = [p for h, p in data if h == mtp.OP_GET_PARTIAL_OBJECT][0]
        self.assertEqual(partial, self.existing.read_bytes()[2:6])

    def test_upload_to_virtual_app_slot_uses_manifest_contract(self):
        self.responder.tree.refresh()
        slot = self.responder.tree.find_key(("slot", "com.bigos.music", "music"))
        audio = b"OggS" + b"\x01" * 64 + b"\x01vorbis"
        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_SEND_OBJECT_INFO,
                        (mtp.STORAGE_ID, slot.handle, 0), txid=2)
        t.queue_data(object_info_payload("new.ogg", len(audio), mtp.FMT_OGG),
                     code=mtp.OP_SEND_OBJECT_INFO, txid=2)
        t.queue_command(mtp.OP_SEND_OBJECT, txid=3)
        t.queue_data(audio, code=mtp.OP_SEND_OBJECT, txid=3)
        t.queue_command(mtp.OP_GET_OBJECT_HANDLES,
                        (mtp.STORAGE_ID, 0, slot.handle), txid=4)
        self._serve(t)
        responses = t.responses()
        self.assertEqual(responses[1][0], mtp.RESP_OK)
        self.assertEqual(responses[1][1][:2], (mtp.STORAGE_ID, slot.handle))
        reserved_handle = responses[1][1][2]
        self.assertNotEqual(reserved_handle, 0)
        self.assertEqual(responses[2][0], mtp.RESP_OK)
        self.responder.tree.refresh()
        new_node = self.responder.tree.find_key(
            ("slotfile", "com.bigos.music", "music", "new.ogg"))
        self.assertEqual(reserved_handle, new_node.handle)
        dest = self.slot_dir / "new.ogg"
        self.assertTrue(dest.is_file())
        self.assertEqual(dest.read_bytes(), audio)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o444)
        self.assertFalse((self.downloads / "new.ogg").exists())
        # The host sees the newly imported file (and gets an ObjectAdded event).
        handles = [p for h, p in t.data() if h == mtp.OP_GET_OBJECT_HANDLES][0]
        self.assertEqual(struct.unpack_from("<I", handles)[0], 2)
        self.assertEqual(t.events[0][0], mtp.EVENT_OBJECT_ADDED)

    def test_upload_rejects_content_not_accepted_by_manifest(self):
        self.responder.tree.refresh()
        slot = self.responder.tree.find_key(("slot", "com.bigos.music", "music"))
        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_SEND_OBJECT_INFO,
                        (mtp.STORAGE_ID, slot.handle, 0), txid=2)
        t.queue_data(object_info_payload("notes.txt", 5, mtp.FMT_TEXT),
                     code=mtp.OP_SEND_OBJECT_INFO, txid=2)
        t.queue_command(mtp.OP_SEND_OBJECT, txid=3)
        t.queue_data(b"hello", code=mtp.OP_SEND_OBJECT, txid=3)
        t.queue_command(mtp.OP_GET_STORAGE_IDS, txid=4)
        self._serve(t)
        responses = t.responses()
        self.assertEqual(responses[1][0], mtp.RESP_OK)
        self.assertEqual(responses[2][0], mtp.RESP_ACCESS_DENIED)
        self.assertFalse((self.slot_dir / "notes.txt").exists())
        # Stream stayed framed after the rejected upload.
        self.assertEqual(responses[3][0], mtp.RESP_OK)

    def test_upload_to_downloads_is_writable_and_scoped(self):
        self.responder.tree.refresh()
        downloads = self.responder.tree.find_key(("downloads",))
        payload = b"ID3" + b"x" * 80
        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_SEND_OBJECT_INFO,
                        (mtp.STORAGE_ID, downloads.handle, 0), txid=2)
        t.queue_data(object_info_payload("song.mp3", len(payload), mtp.FMT_MP3),
                     code=mtp.OP_SEND_OBJECT_INFO, txid=2)
        t.queue_command(mtp.OP_SEND_OBJECT, txid=3)
        t.queue_data(payload, code=mtp.OP_SEND_OBJECT, txid=3)
        t.queue_command(mtp.OP_GET_OBJECT_HANDLES,
                        (mtp.STORAGE_ID, 0, downloads.handle), txid=4)
        self._serve(t)
        self.assertEqual(t.responses()[2][0], mtp.RESP_OK)
        dest = self.downloads / "song.mp3"
        self.assertEqual(dest.read_bytes(), payload)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o644)
        handles = [p for h, p in t.data() if h == mtp.OP_GET_OBJECT_HANDLES][0]
        self.assertEqual(struct.unpack_from("<I", handles)[0], 1)

    def test_rejects_unsafe_names_and_does_not_escape_downloads(self):
        self.responder.tree.refresh()
        downloads = self.responder.tree.find_key(("downloads",))
        for bad_name in ("../escape.ogg", "sub/escape.ogg", "", ".hidden"):
            t = MemoryTransport()
            t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
            t.queue_command(mtp.OP_SEND_OBJECT_INFO,
                            (mtp.STORAGE_ID, downloads.handle, 0), txid=2)
            t.queue_data(object_info_payload(bad_name, 4, mtp.FMT_OGG),
                         code=mtp.OP_SEND_OBJECT_INFO, txid=2)
            t.queue_command(mtp.OP_GET_STORAGE_IDS, txid=3)
            self._serve(t)
            self.assertEqual(t.responses()[1][0], mtp.RESP_PARAMETER_NOT_SUPPORTED, bad_name)
            self.assertEqual(t.responses()[2][0], mtp.RESP_OK)
        self.assertFalse((self.root / "home/bigos/escape.ogg").exists())

    def test_delete_object_and_properties(self):
        self.responder.tree.refresh()
        tree = self.responder.tree
        slot = tree.find_key(("slot", "com.bigos.music", "music"))
        existing = tree.find_key(("slotfile", "com.bigos.music", "music", "existing.ogg"))
        existing_size = len(self.existing.read_bytes())
        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_GET_OBJECT_PROP_VALUE,
                        (existing.handle, mtp.PROP_OBJECT_SIZE), txid=2)
        t.queue_command(mtp.OP_GET_OBJECT_PROP_LIST, (slot.handle, 0, 0, 0, 0), txid=3)
        t.queue_command(mtp.OP_GET_OBJECT_PROPS_SUPPORTED, (0,), txid=4)
        t.queue_command(mtp.OP_GET_OBJECT_PROP_DESC,
                        (mtp.PROP_OBJECT_FILENAME,), txid=5)
        t.queue_command(mtp.OP_GET_DEVICE_PROP_DESC,
                        (mtp.DEVPROP_MANUFACTURER,), txid=6)
        t.queue_command(mtp.OP_GET_DEVICE_PROP_VALUE,
                        (mtp.DEVPROP_MANUFACTURER,), txid=7)
        t.queue_command(mtp.OP_DELETE_OBJECT, (existing.handle,), txid=8)
        self._serve(t)
        self.assertEqual([r[0] for r in t.responses()], [mtp.RESP_OK] * 8)
        data = t.data()
        size = [p for h, p in data if h == mtp.OP_GET_OBJECT_PROP_VALUE][0]
        self.assertEqual(struct.unpack("<I", size)[0], existing_size)
        prop_list = [p for h, p in data if h == mtp.OP_GET_OBJECT_PROP_LIST][0]
        self.assertGreater(struct.unpack_from("<I", prop_list)[0], 0)
        supported = [p for h, p in data if h == mtp.OP_GET_OBJECT_PROPS_SUPPORTED][0]
        codes = struct.unpack_from("<" + "H" * struct.unpack_from("<H", supported)[0], supported, 2)
        self.assertIn(mtp.PROP_OBJECT_FILENAME, codes)
        desc = [p for h, p in data if h == mtp.OP_GET_OBJECT_PROP_DESC][0]
        self.assertEqual(struct.unpack_from("<H", desc, 0)[0], mtp.PROP_OBJECT_FILENAME)
        dev_desc = [p for h, p in data if h == mtp.OP_GET_DEVICE_PROP_DESC][0]
        self.assertEqual(struct.unpack_from("<H", dev_desc, 0)[0], mtp.DEVPROP_MANUFACTURER)
        manufacturer = [p for h, p in data if h == mtp.OP_GET_DEVICE_PROP_VALUE][0]
        text, _ = mtp.decode_ptp_string(manufacturer, 0)
        self.assertEqual(text, "bigOS")
        self.assertFalse(self.existing.exists())
        self.assertEqual(t.events[0][0], mtp.EVENT_OBJECT_REMOVED)

    def test_proplist_wildcard_all_objects(self):
        t = MemoryTransport()
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=1)
        t.queue_command(mtp.OP_GET_OBJECT_PROP_LIST,
                        (0xFFFFFFFF, 0, 0, 0, 0), txid=2)
        self._serve(t)
        self.assertEqual([r[0] for r in t.responses()], [mtp.RESP_OK] * 2)
        prop_list = [p for h, p in t.data() if h == mtp.OP_GET_OBJECT_PROP_LIST][0]
        self.assertGreater(struct.unpack_from("<I", prop_list)[0], 0)

    def test_close_session_requires_open(self):
        t = MemoryTransport()
        t.queue_command(mtp.OP_GET_STORAGE_IDS, txid=1)
        t.queue_command(mtp.OP_OPEN_SESSION, (1,), txid=2)
        t.queue_command(mtp.OP_CLOSE_SESSION, txid=3)
        t.queue_command(mtp.OP_GET_STORAGE_IDS, txid=4)
        self._serve(t)
        self.assertEqual([r[0] for r in t.responses()],
                         [mtp.RESP_SESSION_NOT_OPEN, mtp.RESP_OK,
                          mtp.RESP_OK, mtp.RESP_SESSION_NOT_OPEN])


class MtpIntegrationTests(unittest.TestCase):
    def test_functionfs_descriptors_and_strings(self):
        desc = mtp.ffs_descriptors()
        magic, length, flags, fs_count, hs_count = struct.unpack_from("<IIIII", desc)
        self.assertEqual(magic, 3)
        self.assertEqual(length, len(desc))
        self.assertEqual(flags, 3)
        self.assertEqual((fs_count, hs_count), (4, 4))
        # Interface class/subclass/protocol are MTP/PIMA.
        intf = desc[20:29]
        self.assertEqual(intf[0], 9)
        self.assertEqual(intf[1], 0x04)
        self.assertEqual(struct.unpack_from("<BBB", intf, 5), (6, 1, 1))
        self.assertEqual(len(mtp.ffs_strings()), 16 + 2 + len("bigOS MTP") + 1)

    def test_wrapper_service_gadget_and_docs_are_wired(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-mtpd"
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        self.assertIn("python3 -m bigos.mtp", wrapper.read_text())
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "bigos/mtp.py")], check=True)

        # MTP is now a function managed by bigos-usbd; its responder is still
        # started through the bigos-mtpd module with FunctionFS readiness.
        usbmode = (ROOT / "bigos/usbmode.py").read_text()
        for needle in ("ffs.mtp", "bigos-mtpd.ready", "functionfs", "mtp"):
            self.assertIn(needle, usbmode)
        unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-usbd.service").read_text()
        self.assertIn("ExecStart=/usr/local/bin/bigos-usbd", unit)
        self.assertIn("Requires=sys-kernel-config.mount", unit)

        gadget = (ROOT / "rootfs/overlay/usr/local/sbin/zboot-usb-gadget").read_text()
        subprocess.run(["sh", "-n", str(ROOT / "rootfs/overlay/usr/local/sbin/zboot-usb-gadget")],
                       check=True)
        self.assertIn("bigos-usb-mode set", gadget)

        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        for needle in ("mtp.py", "usbmode.py", "bigos-mtpd", "bigos-usbd"):
            self.assertIn(needle, dev)

        docs = (ROOT / "docs/SANDBOX_FILES.md").read_text()
        self.assertIn("MTP", docs)
        self.assertIn("Apps/Music/music", docs)
        modes = (ROOT / "docs/USB_MODES.md").read_text()
        self.assertIn("bigos-usb-mode set", modes)


if __name__ == "__main__":
    unittest.main()
