import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from bigos import artwork, avrcp, media_keys, mediad, mediad_daemon, portal, worker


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
        for allowed in ("PlayPause", "Play", "Pause", "Stop", "Next", "Previous", "Seek"):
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

    def test_avrcp_metadata_fields_are_bounded_and_typed(self):
        fields = mediad.avrcp_metadata_fields({
            "xesam:title": "Track",
            "xesam:artist": ["Artist", 7],
            "xesam:album": "Album",
            "xesam:genre": ["Pop"],
            "mpris:length": 123000000,
            "xesam:trackNumber": 4,
            "mpris:artUrl": "file:///etc/shadow",
            "xesam:url": "file:///secret",
        })
        self.assertEqual(fields, [
            ("xesam:title", "s", "Track"),
            ("xesam:artist", "as", ["Artist", "7"]),
            ("xesam:album", "s", "Album"),
            ("xesam:genre", "as", ["Pop"]),
            ("mpris:length", "x", 123000000),
            ("xesam:trackNumber", "i", 4),
        ])
        self.assertEqual(mediad.avrcp_metadata_fields("bad"), [])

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


class MediaKeysTests(unittest.TestCase):
    def test_linux_key_capability_bitmap(self):
        # gpio-keys on starlte: KEY_VOLUMEDOWN (114), KEY_VOLUMEUP (115),
        # KEY_POWER (116), KEY_CAMERA (212).
        bitmap = "100000 0 1c000000000000 0"
        self.assertTrue(media_keys.bitmap_has(bitmap, 114))
        self.assertTrue(media_keys.bitmap_has(bitmap, 115))
        self.assertTrue(media_keys.bitmap_has(bitmap, 116))
        self.assertTrue(media_keys.bitmap_has(bitmap, 212))
        self.assertFalse(media_keys.bitmap_has(bitmap, 113))
        self.assertFalse(media_keys.bitmap_has("", 114))

    def test_volume_inputs_need_both_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, key in (("event0", "100000 0 1c000000000000 0"), ("event1", "0")):
                cap = root / "sys/class/input" / name / "device/capabilities"
                cap.mkdir(parents=True)
                (cap / "key").write_text(key)
            paths = media_keys.volume_input_paths(root / "sys/class/input", root / "dev/input")
            self.assertEqual(paths, [str(root / "dev/input/event0")])

    def test_decode_input_events(self):
        raw = (
            media_keys.EVENT.pack(0, 0, media_keys.EV_KEY, media_keys.KEY_VOLUMEUP, 1)
            + media_keys.EVENT.pack(0, 1, 1, media_keys.KEY_VOLUMEDOWN, 0)
        )
        self.assertEqual(list(media_keys.decode_events(raw)), [
            (media_keys.EV_KEY, media_keys.KEY_VOLUMEUP, 1),
            (media_keys.EV_KEY, media_keys.KEY_VOLUMEDOWN, 0),
        ])

    def test_adjust_default_sink_matches_denial_step(self):
        calls = []
        self.assertTrue(media_keys.adjust_default_sink(1, run=calls.append))
        self.assertEqual(calls, [
            ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"],
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
        ])
        calls.clear()
        self.assertTrue(media_keys.adjust_default_sink(-1, run=calls.append))
        self.assertEqual(calls, [
            ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%-"],
        ])
        self.assertFalse(media_keys.adjust_default_sink(0, run=calls.append))

    def test_hardware_inputs_include_bixby_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, key in (
                ("event0", "100000 0 1c000000000000 0"),  # volume pair + camera
                ("event1", "100000 0 0 0"),               # camera/Bixby only
                ("event2", "0"),                          # unrelated
            ):
                cap = root / "sys/class/input" / name / "device/capabilities"
                cap.mkdir(parents=True)
                (cap / "key").write_text(key)
            sysfs = root / "sys/class/input"
            dev = root / "dev/input"
            self.assertEqual(
                media_keys.volume_input_paths(sysfs, dev),
                [str(dev / "event0")],
            )
            self.assertEqual(
                media_keys.hardware_input_paths(sysfs, dev),
                [str(dev / "event0"), str(dev / "event1")],
            )

    def test_bixby_action_choice(self):
        player = "org.mpris.MediaPlayer2.com.bigos.music"
        self.assertEqual(
            media_keys.bixby_action(None, "Stopped", False),
            media_keys.BIXBY_LAUNCH,
        )
        self.assertEqual(
            media_keys.bixby_action(player, "Stopped", False),
            media_keys.BIXBY_RAISE,
        )
        self.assertEqual(
            media_keys.bixby_action(player, "Stopped", True),
            media_keys.BIXBY_LAUNCH,
        )
        for status in ("Playing", "Paused"):
            for locked in (False, True):
                self.assertEqual(
                    media_keys.bixby_action(player, status, locked),
                    media_keys.BIXBY_PLAYPAUSE,
                )

    def test_launch_music_app_uses_sandbox_launcher(self):
        calls = []
        self.assertTrue(media_keys.launch_music_app(run=calls.append))
        self.assertEqual(calls, [[media_keys.APP_LAUNCHER, media_keys.MUSIC_APP_ID]])

    def test_watcher_adjusts_only_while_locked(self):
        read_fd, write_fd = os.pipe()
        adjusted = []
        watcher = media_keys.VolumeKeyWatcher(
            is_locked=lambda: True,
            adjust=adjusted.append,
            paths=["/dev/input/test-unused"],
        )
        try:
            with mock.patch("bigos.media_keys.os.open", return_value=read_fd):
                self.assertTrue(watcher.start())
            os.write(write_fd, media_keys.EVENT.pack(
                0, 0, media_keys.EV_KEY, media_keys.KEY_VOLUMEUP, 1
            ))
            deadline = time.time() + 2.0
            while not adjusted and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(adjusted, [1])
        finally:
            watcher.stop()
            try:
                os.close(write_fd)
            except OSError:
                pass

    def test_watcher_dispatches_bixby_regardless_of_lock(self):
        read_fd, write_fd = os.pipe()
        adjusted = []
        bixby = []
        watcher = media_keys.VolumeKeyWatcher(
            is_locked=lambda: False,
            adjust=adjusted.append,
            on_bixby=lambda: bixby.append(True),
            paths=["/dev/input/test-unused"],
        )
        try:
            with mock.patch("bigos.media_keys.os.open", return_value=read_fd):
                self.assertTrue(watcher.start())
            os.write(write_fd, media_keys.EVENT.pack(
                0, 0, media_keys.EV_KEY, media_keys.KEY_CAMERA, 1
            ))
            deadline = time.time() + 2.0
            while not bixby and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(bixby, [True])
            self.assertEqual(adjusted, [])
        finally:
            watcher.stop()
            try:
                os.close(write_fd)
            except OSError:
                pass


class BixbyKeyRoutingTests(unittest.TestCase):
    PLAYER = "org.mpris.MediaPlayer2.com.bigos.music"

    def _daemon(self):
        return mediad_daemon.MediadDaemon(
            socket_path="/tmp/unused-bigos-bixby.sock",
            lock_marker="/tmp/unused-bigos-lock",
        )

    def test_playing_toggles_playpause_without_launching(self):
        daemon = self._daemon()
        daemon.policy.set_active_player(self.PLAYER)
        daemon.policy.update_player("Playing", {})
        calls = []
        with mock.patch.object(
            daemon, "_call_active", side_effect=lambda method, params=None: calls.append(method) or True
        ), mock.patch("bigos.mediad_daemon.launch_music_app") as launch:
            daemon._on_bixby()
        self.assertEqual(calls, ["PlayPause"])
        launch.assert_not_called()

    def test_paused_toggles_even_when_locked(self):
        daemon = self._daemon()
        daemon.policy.set_active_player(self.PLAYER)
        daemon.policy.update_player("Paused", {})
        daemon.policy.set_locked(True)
        calls = []
        with mock.patch.object(
            daemon, "_call_active", side_effect=lambda method, params=None: calls.append(method) or True
        ), mock.patch("bigos.mediad_daemon.launch_music_app") as launch:
            daemon._on_bixby()
        self.assertEqual(calls, ["PlayPause"])
        launch.assert_not_called()

    def test_no_active_player_launches_music(self):
        daemon = self._daemon()
        with mock.patch.object(daemon, "_call_active") as call, mock.patch(
            "bigos.mediad_daemon.launch_music_app"
        ) as launch:
            daemon._on_bixby()
        call.assert_not_called()
        launch.assert_called_once()

    def test_stopped_player_raises_unlocked_and_launches_locked(self):
        daemon = self._daemon()
        daemon.policy.set_active_player(self.PLAYER)
        daemon.policy.update_player("Stopped", {})
        calls = []
        with mock.patch.object(
            daemon, "_call_active", side_effect=lambda method, params=None: calls.append(method) or True
        ), mock.patch("bigos.mediad_daemon.launch_music_app") as launch:
            daemon.policy.set_locked(False)
            daemon._on_bixby()
            launch.assert_not_called()
            daemon.policy.set_locked(True)
            daemon._on_bixby()
            launch.assert_called_once()
        self.assertEqual(calls, ["Raise"])

    def test_failed_playpause_falls_back_to_launching_music(self):
        daemon = self._daemon()
        daemon.policy.set_active_player(self.PLAYER)
        daemon.policy.update_player("Playing", {})
        with mock.patch.object(daemon, "_call_active", return_value=False), mock.patch(
            "bigos.mediad_daemon.launch_music_app"
        ) as launch:
            daemon._on_bixby()
        launch.assert_called_once()


class _FakeInvocation:
    def __init__(self):
        self.value = None
        self.error = None

    def return_value(self, parameters=None):
        self.value = parameters

    def return_dbus_error(self, name, message):
        self.error = (name, message)


@unittest.skipUnless(avrcp.HAVE_GIO, "PyGObject is unavailable")
class AvrcpBridgeTests(unittest.TestCase):
    def test_only_bluez_may_call_transport_and_arguments_are_forwarded(self):
        calls = []
        bridge = avrcp.AvrcpBridge(
            None,
            lambda method, params, arg: calls.append((method, params, arg)) or True,
            lambda: {},
        )
        bridge._bluez_owner = ":1.42"
        inv = _FakeInvocation()
        bridge._on_method_call(
            None, ":1.99", avrcp.AVRCP_OBJECT_PATH, avrcp.MPRIS_PLAYER_IFACE,
            "Play", avrcp.GLib.Variant("()", ()), inv,
        )
        self.assertEqual(inv.error[0], "org.freedesktop.DBus.Error.AccessDenied")
        self.assertEqual(calls, [])

        inv = _FakeInvocation()
        bridge._on_method_call(
            None, ":1.42", avrcp.AVRCP_OBJECT_PATH, avrcp.MPRIS_PLAYER_IFACE,
            "Seek", avrcp.GLib.Variant("(x)", (-500000,)), inv,
        )
        self.assertIsNotNone(inv.value)
        self.assertEqual(calls, [
            ("Seek", avrcp.GLib.Variant("(x)", (-500000,)), -500000),
        ])

        calls.clear()
        inv = _FakeInvocation()
        bridge._on_method_call(
            None, ":1.42", avrcp.AVRCP_OBJECT_PATH, avrcp.MPRIS_PLAYER_IFACE,
            "Next", avrcp.GLib.Variant("()", ()), inv,
        )
        self.assertIsNotNone(inv.value)
        self.assertEqual(calls, [("Next", None, None)])

    def test_daemon_properties_strip_artwork_and_map_metadata(self):
        daemon = mediad_daemon.MediadDaemon(
            socket_path="/tmp/unused-bigos-avrcp.sock",
            lock_marker="/tmp/unused-bigos-lock",
        )
        daemon.policy.update_player("Playing", {
            "xesam:title": "Track",
            "xesam:artist": ["Artist"],
            "mpris:length": 5000000,
            "mpris:artUrl": "file:///etc/shadow",
        })
        props = daemon._avrcp_properties()
        self.assertEqual(props["PlaybackStatus"].unpack(), "Playing")
        meta = props["Metadata"].unpack()
        self.assertEqual(meta["xesam:title"], "Track")
        self.assertNotIn("mpris:artUrl", meta)
        self.assertTrue(props["CanControl"].unpack())
        self.assertTrue(props["CanPlay"].unpack())
        self.assertTrue(props["CanPause"].unpack())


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
