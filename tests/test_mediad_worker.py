import socket
import tempfile
import unittest
from pathlib import Path

from bigos import artwork, mediad, portal, worker


class MediaPolicyTests(unittest.TestCase):
    def test_player_name_exact(self):
        self.assertTrue(mediad.validate_player_name("org.mpris.MediaPlayer2.bigos.worker"))
        for bad in ("org.mpris.MediaPlayer2.*", "org.mpris.MediaPlayer2.", "org.example.Evil",
                    "org.mpris.MediaPlayer2.a/b"):
            self.assertFalse(mediad.validate_player_name(bad), bad)

    def test_lock_blocks_raise_openuri_allows_transport(self):
        pol = mediad.MediaPolicy()
        pol.set_active_player("org.mpris.MediaPlayer2.bigos.worker")
        pol.set_locked(True)
        for allowed in ("PlayPause", "Next", "Previous", "Seek"):
            self.assertTrue(pol.dispatch(allowed))
        for blocked in ("Raise", "OpenUri", "Quit", "SetPosition"):
            with self.assertRaises(PermissionError):
                pol.dispatch(blocked)
        pol.set_locked(False)
        self.assertTrue(pol.dispatch("Raise"))
        self.assertTrue(pol.dispatch("OpenUri"))

    def test_art_url_stripped_when_locked(self):
        pol = mediad.MediaPolicy()
        pol.update_player("Playing", {"xesam:title": "T", "mpris:artUrl": "file:///etc/shadow"})
        snap = pol.snapshot(art_socket="/run/bigos/art.sock")
        self.assertNotIn("mpris:artUrl", snap["metadata"])
        self.assertEqual(snap["metadata"]["artwork_socket"], "/run/bigos/art.sock")

    def test_auto_pause_on_sink_loss_and_bt_disconnect(self):
        pol = mediad.MediaPolicy()
        pol.set_active_player("org.mpris.MediaPlayer2.bigos.worker")
        pol.update_player("Playing", {"xesam:title": "Song"})
        self.assertTrue(pol.on_sink_lost("default-sink-lost"))
        self.assertEqual(pol.state.playback_status, "Paused")
        self.assertIn("default-sink-lost", pol.auto_paused)
        pol.update_player("Playing")
        self.assertTrue(pol.on_bt_disconnect())
        self.assertEqual(pol.state.playback_status, "Paused")
        # Already paused -> no duplicate event
        self.assertFalse(pol.on_bt_disconnect())

    def test_media_role_reserved_for_trusted(self):
        self.assertTrue(mediad.MediaPolicy.role_allowed("Music", 20000, 1000))
        self.assertFalse(mediad.MediaPolicy.role_allowed("Communication", 20000, 1000))
        self.assertFalse(mediad.MediaPolicy.role_allowed("Alarm", 20000, 1000))
        self.assertTrue(mediad.MediaPolicy.role_allowed("Communication", 1000, 1000))
        self.assertTrue(mediad.MediaPolicy.role_allowed("Alarm", 0, 1000))

    def test_ipc_host_only_and_lock_enforcement(self):
        pol = mediad.MediaPolicy()
        pol.set_locked(True)
        ipc = mediad.MediadIPC("/tmp/unused-bigos-test.sock", pol)
        a, b = socket.socketpair()
        try:
            # Foreign UID is denied.
            ipc.handle_client(a, 20000, 1000)
            self.assertIn(b"denied", b.recv(4096))
        finally:
            a.close(); b.close()
        a, b = socket.socketpair()
        try:
            b.sendall(b'{"cmd":"Raise"}\n')
            b.shutdown(socket.SHUT_WR)
            ipc.handle_client(a, 1000, 1000)
            response = b.recv(4096)
            self.assertIn(b'"ok": false', response)
        finally:
            a.close(); b.close()


class PortalTests(unittest.TestCase):
    def test_revoke_call_spec(self):
        spec = portal.revoke_call_spec(b"\x01\x02\x03\x04")
        self.assertEqual(spec["interface"], "org.freedesktop.portal.Documents")
        self.assertEqual(spec["method"], "RevokePermissions")
        self.assertEqual(spec["signature"], "(ays)")
        self.assertEqual(spec["args"], [b"\x01\x02\x03\x04", "read,write"])
        with self.assertRaises(ValueError):
            portal.revoke_call_spec(b"")
        with self.assertRaises(ValueError):
            portal.revoke_call_spec(b"x", "root")

    def test_gdbus_argv_direct_revoke(self):
        argv = portal._gdbus_argv(b"\xaa\xbb", "read", None)
        self.assertIn("--session", argv)
        self.assertIn("org.freedesktop.portal.Documents.RevokePermissions", argv)
        self.assertIn("[0xaa, 0xbb]", argv)
        self.assertIn("read", argv)

    def test_portals_conf_blocks_sensitive_backends(self):
        conf = portal.render_portals_conf()
        self.assertIn("ScreenCast=none", conf)
        self.assertIn("RemoteDesktop=none", conf)
        self.assertIn("InputCapture=none", conf)


class ArtworkTests(unittest.TestCase):
    def test_validate_rejects_escape_and_non_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "cover.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            self.assertEqual(artwork.validate_art_url("file://" + str(img), (str(root),)), img.resolve())
            outside = Path(tmp).parent / "outside-bigos-test.png"
            outside.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            try:
                with self.assertRaises(artwork.ArtworkError):
                    artwork.validate_art_url("file://" + str(outside), (str(root),))
                with self.assertRaises(artwork.ArtworkError):
                    artwork.validate_art_url("https://example.com/a.png", (str(root),))
                text = root / "not-image.txt"
                text.write_text("hello")
                with self.assertRaises(artwork.ArtworkError):
                    artwork.validate_art_url("file://" + str(text), (str(root),))
                # symlink escape
                link = root / "link.png"
                link.symlink_to(outside)
                with self.assertRaises(artwork.ArtworkError):
                    artwork.validate_art_url("file://" + str(link), (str(root),))
            finally:
                outside.unlink(missing_ok=True)

    def test_sealed_memfd_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "cover.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 128)
            fd = artwork.make_sealed_art(img, allowed_roots=(str(root),))
            try:
                self.assertEqual(fd >= 0, True)
                data = b""
                while True:
                    chunk = __import__("os").read(fd, 256)
                    if not chunk:
                        break
                    data += chunk
                self.assertEqual(data, img.read_bytes())
                # Sealed: write on the memfd must fail.
                with self.assertRaises(OSError):
                    __import__("os").write(fd, b"x")
            finally:
                __import__("os").close(fd)


class WorkerTests(unittest.TestCase):
    def test_queue_persists_without_ui(self):
        calls = []
        engine = worker.WorkerEngine(lambda cmd, payload: calls.append((cmd, payload)))
        r = engine.handle({"cmd": "play", "tracks": [
            {"uri": "file:/a.flac", "title": "A"}, {"uri": "file:/b.flac", "title": "B"},
        ]})
        self.assertTrue(r["ok"])
        self.assertEqual(r["state"]["state"], "Playing")
        r = engine.handle({"cmd": "next"})
        self.assertEqual(r["state"]["index"], 1)
        self.assertEqual(r["state"]["track"]["title"], "B")
        r = engine.handle({"cmd": "pause"})
        self.assertEqual(r["state"]["state"], "Paused")
        r = engine.handle({"cmd": "volume", "level": 150})
        self.assertEqual(r["state"]["volume"], 100)
        self.assertEqual([c[0] for c in calls], ["play", "play", "pause", "volume"])

    def test_enqueue_and_bad_commands(self):
        engine = worker.WorkerEngine()
        self.assertFalse(engine.handle({"cmd": "play"})["ok"])
        engine.handle({"cmd": "enqueue", "tracks": [{"uri": "file:/a"}]})
        self.assertFalse(engine.handle({"cmd": "repeat", "mode": "bogus"})["ok"])
        self.assertTrue(engine.handle({"cmd": "repeat", "mode": "one"})["ok"])
        self.assertTrue(engine.handle({"cmd": "get"})["ok"])


if __name__ == "__main__":
    unittest.main()
