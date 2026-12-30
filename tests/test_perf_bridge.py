import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bigos import perf_bridge as pb

ROOT = Path(__file__).resolve().parents[1]


def make_proc(root: Path, entries):
    for pid, comm, uid in entries:
        d = root / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        if uid is not None:
            os.chown(d, uid, uid)


class PerfBridgeHelpersTests(unittest.TestCase):
    def test_screen_prefers_internal_connector(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "card2-DSI-1").mkdir()
            (root / "card2-DSI-1" / "status").write_text("connected\n")
            (root / "card2-DSI-1" / "dpms").write_text("Off\n")
            (root / "card2-DP-1").mkdir()
            (root / "card2-DP-1" / "status").write_text("connected\n")
            (root / "card2-DP-1" / "dpms").write_text("On\n")
            self.assertFalse(pb.screen_state(root))
            (root / "card2-DSI-1" / "dpms").write_text("On\n")
            self.assertTrue(pb.screen_state(root))
            (root / "card2-DSI-1" / "status").write_text("disconnected\n")
            self.assertTrue(pb.screen_state(root))
            (root / "card2-DP-1" / "dpms").write_text("Off\n")
            self.assertFalse(pb.screen_state(root))
            (root / "card2-DP-1" / "status").write_text("disconnected\n")
            self.assertIsNone(pb.screen_state(root))

    def test_shell_selection_matches_denial_and_uid(self):
        entries = [
            (10, "denial-session", 1000),
            (20, "deniald", 1000),
            (30, "deniald", 1001),
            (40, "other", 1000),
        ]
        self.assertEqual(pb.select_shell_pid(entries, 1000), 20)
        self.assertEqual(pb.select_shell_pid(entries[:1], 1000), 0)
        self.assertEqual(pb.select_shell_pid(entries[2:], 1000), 0)

    def test_focused_window_report(self):
        report = {
            "version": 1,
            "id": 1,
            "ok": True,
            "result": {
                "windows": [
                    {"focused": False, "pid": 10, "app_id": "one"},
                    {"focused": True, "pid": 20, "app_id": "org.example.App"},
                ]
            },
        }
        self.assertEqual(pb.focused_window_from_report(report), (20, "org.example.App"))
        report["result"]["windows"] = [{"focused": True, "pid": None, "app_id": "x"}]
        self.assertIsNone(pb.focused_window_from_report(report))
        self.assertIsNone(pb.focused_window_from_report({"ok": False}))

    def test_denial_focus_socket_roundtrip(self):
        import socket
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "control.sock"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path))
            server.listen(1)
            seen = []

            def serve():
                conn, _ = server.accept()
                with conn:
                    data = b""
                    while b"\n" not in data:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    seen.append(data)
                    conn.sendall(b'{"version":1,"id":1,"ok":true,"result":{"windows":['
                                 b'{"focused":true,"pid":4242,"app_id":"org.example.App"}]}}\n')

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                self.assertEqual(pb.denial_focus(path), (4242, "org.example.App"))
            finally:
                thread.join(timeout=2)
                server.close()
            self.assertEqual(len(seen), 1)
            self.assertIn(b'"method":"windows.get"', seen[0])

    def test_write_zrnperfd_and_missing_ctl(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctl = Path(tmp) / "ctl"
            ctl.write_text("")
            self.assertTrue(pb.write_zrnperfd(["screen on", "base nominal"], ctl))
            self.assertEqual(ctl.read_text(), "screen on\nbase nominal\n")
            self.assertFalse(pb.write_zrnperfd(["screen off"], Path(tmp) / "missing"))


class PerfBridgeReconcileTests(unittest.TestCase):
    def test_step_forwards_session_state_and_resends_after_restart(self):
        uid = os.getuid()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            proc.mkdir()
            make_proc(proc, [
                (10, "denial-session", uid),
                (20, "deniald", uid),
                (77, "zrnperfd", uid),
            ])
            drm = root / "drm"
            (drm / "card2-DSI-1").mkdir(parents=True)
            (drm / "card2-DSI-1" / "status").write_text("connected\n")
            (drm / "card2-DSI-1" / "dpms").write_text("On\n")
            ctl = root / "ctl"
            ctl.write_text("")

            bridge = pb.PerfBridge(uid=uid, ctl=ctl, drm_root=drm, proc_root=proc)
            with mock.patch.object(pb, "denial_focus", return_value=(4242, "org.example.App")):
                self.assertTrue(bridge.step())
                self.assertEqual(
                    ctl.read_text().splitlines(),
                    ["screen on", "base nominal", "shell 20", "focus 4242 org.example.App"],
                )
                ctl.write_text("")
                self.assertFalse(bridge.step())
                self.assertEqual(ctl.read_text(), "")

                # Focus leaves the app: the windowless shell is reset to focus 0.
                with mock.patch.object(pb, "denial_focus", return_value=None):
                    self.assertTrue(bridge.step())
                self.assertEqual(ctl.read_text().splitlines(), ["focus 0 shell"])

                # Screen off and shell gone: both bits reach zrnperfd.
                ctl.write_text("")
                (drm / "card2-DSI-1" / "dpms").write_text("Off\n")
                (proc / "20" / "comm").write_text("gone\n")
                (proc / "10" / "comm").write_text("gone\n")
                with mock.patch.object(pb, "denial_focus", return_value=None):
                    self.assertTrue(bridge.step())
                self.assertEqual(ctl.read_text().splitlines(), ["screen off", "base idle"])

                # zrnperfd restart recreates its FIFO (new inode): the bridge
                # drops its cached view and resends everything.
                ctl.write_text("")
                fresh = root / "ctl.new"
                fresh.write_text("")
                os.replace(fresh, ctl)
                (proc / "20" / "comm").write_text("deniald\n")
                (drm / "card2-DSI-1" / "dpms").write_text("On\n")
                with mock.patch.object(pb, "denial_focus", return_value=(99, "app")):
                    self.assertTrue(bridge.step())
                self.assertEqual(
                    ctl.read_text().splitlines(),
                    ["screen on", "base nominal", "shell 20", "focus 99 app"],
                )


class PerfBridgeSourceTests(unittest.TestCase):
    def test_service_files_and_platform_enablement(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-perf-bridge"
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        self.assertIn("python3 -m bigos.perf_bridge", wrapper.read_text())
        unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-perf-bridge.service").read_text()
        self.assertIn("ExecStart=/usr/local/bin/bigos-perf-bridge", unit)
        self.assertIn("After=zrnperfd.service", unit)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", unit)
        # ProtectHome=yes hides /run/user too, where Denial's control socket lives.
        self.assertNotIn("ProtectHome=yes", unit)
        layer = (ROOT / "devices/samsung-starlte/layer.sh").read_text()
        self.assertIn("bigos-perf-bridge", layer)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("perf_bridge.py", dev)
        self.assertIn("bigos-perf-bridge.service", dev)
        docs = (ROOT / "docs/IMPLEMENTATION.md").read_text()
        self.assertIn("bigos-perf-bridge", docs)

    def test_zrnperfd_supports_base_floor_and_touch_hold(self):
        source = (ROOT / "services/system/perfd/zrnperfd.c").read_text()
        self.assertIn('strcmp(what, "base")', source)
        self.assertIn("shell_base_nominal", source)
        self.assertIn("boost_calm_since", source)

    def test_script_is_valid_and_compiles(self):
        subprocess.run(["sh", "-n", str(ROOT / "rootfs/overlay/usr/local/bin/bigos-perf-bridge")], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "bigos/perf_bridge.py")], check=True)


if __name__ == "__main__":
    unittest.main()
