import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bigos import usb_agent, usbmode

ROOT = Path(__file__).resolve().parents[1]


class FakeNotifier:
    def __init__(self):
        self.on_action = None
        self.on_closed = None
        self.notifications = []
        self.closed = []
        self._next_id = 40

    def set_callbacks(self, on_action, on_closed):
        self.on_action = on_action
        self.on_closed = on_closed

    def notify(self, summary, body, actions, *, expire_timeout=30000):
        self._next_id += 1
        self.notifications.append({
            "id": self._next_id,
            "summary": summary,
            "body": body,
            "actions": list(actions),
            "expire_timeout": expire_timeout,
        })
        return self._next_id

    def close(self, notification_id):
        self.closed.append(int(notification_id))


class FakeClock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


class UsbAgentTests(unittest.TestCase):
    def setUp(self):
        self.notifier = FakeNotifier()
        self.clock = FakeClock()
        self.status = {"ok": True, "connection": {"vbus": False, "host": False},
                       "current": "default"}
        self.applied = []
        self.locked = False
        self.agent = usb_agent.UsbAgent(
            self.notifier,
            status_fn=lambda: self.status,
            set_profile_fn=lambda profile: (self.applied.append(profile) or True),
            is_locked=lambda: self.locked,
            clock=self.clock,
            poll_interval=0.01,
            suppress_seconds=15.0,
        )

    def _set_host(self, host: bool):
        self.status["connection"] = {"vbus": host, "host": host, "charger_type": 1 if host else 0}

    def test_attach_sends_notification_with_profile_actions(self):
        self.agent.poll_once()
        self.assertEqual(self.notifier.notifications, [])
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        notices = self.notifier.notifications
        self.assertEqual(len(notices), 1)
        notice = notices[0]
        self.assertEqual(notice["summary"], "USB connected")
        keys = [key for key, _label in notice["actions"]]
        self.assertEqual(keys, ["default", "mtp", "rescue", "keep"])
        # Repeated polls for the same attach do not duplicate the prompt.
        self.assertFalse(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 1)

        # Tapping an action applies the profile through the daemon socket.
        self.assertTrue(self.agent.handle_action(notice["id"], "mtp"))
        self.assertEqual(self.applied, ["mtp"])
        self.assertIn(notice["id"], self.notifier.closed)

        # The gadget re-enumerates after switching; do not prompt again while
        # the suppression window is active for the same cable.
        self._set_host(False)
        self.agent.poll_once()
        self._set_host(True)
        self.assertFalse(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 1)

        # After the suppression window a new attach can prompt again.
        self.clock.value += 20.0
        self.assertTrue(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 2)

    def test_locked_session_waits_and_rejects_actions(self):
        self.locked = True
        self._set_host(True)
        self.assertFalse(self.agent.poll_once())
        self.assertEqual(self.notifier.notifications, [])

        self.locked = False
        self.assertTrue(self.agent.poll_once())
        notice = self.notifier.notifications[0]
        self.locked = True
        self.assertFalse(self.agent.handle_action(notice["id"], "mtp"))
        self.assertEqual(self.applied, [])

        # Unlocking again re-offers the prompt for the same attach.
        self.locked = False
        self.assertTrue(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 2)

    def test_disconnect_closes_prompt_and_reconnect_prompts_again(self):
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        nid = self.notifier.notifications[0]["id"]
        self._set_host(False)
        self.agent.poll_once()
        self.assertIn(nid, self.notifier.closed)
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 2)

    def test_dismissing_notification_does_not_reprompt_same_attach(self):
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        nid = self.notifier.notifications[0]["id"]
        self.agent.handle_closed(nid, 2)
        self.assertFalse(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 1)

        # A fresh cable attachment resets that state.
        self._set_host(False)
        self.agent.poll_once()
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        self.assertEqual(len(self.notifier.notifications), 2)

    def test_keep_action_does_not_switch_profile(self):
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        nid = self.notifier.notifications[0]["id"]
        self.assertFalse(self.agent.handle_action(nid, "keep"))
        self.assertEqual(self.applied, [])
        self.assertIn(nid, self.notifier.closed)

    def test_unknown_action_is_ignored(self):
        self._set_host(True)
        self.assertTrue(self.agent.poll_once())
        nid = self.notifier.notifications[0]["id"]
        self.assertFalse(self.agent.handle_action(nid, "bogus"))
        self.assertEqual(self.applied, [])

    def test_status_connection_is_part_of_daemon_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "configfs/usb_gadget").mkdir(parents=True)
            (tmp / "udc/dummy").mkdir(parents=True)
            manager = usbmode.UsbGadgetManager(
                root=tmp / "root", configfs_root=tmp / "configfs",
                udc_dir=tmp / "udc", dev_root=tmp / "dev",
                run_root=tmp / "run", state_file=tmp / "state",
                hold_path=tmp / "run/hold",
                connection_reader=lambda: {"vbus": True, "charger_type": 1, "host": True},
                build_profile="prod", unlocked_fn=lambda: True,
            )
            status = manager.status()
            self.assertEqual(status["connection"],
                             {"vbus": True, "charger_type": 1, "host": True})

    def test_session_locked_marker_and_fail_closed(self):
        from bigos import session_lock
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            with mock.patch.object(session_lock, "HAVE_GIO", False):
                # Unknown logind state is treated as locked (fail closed).
                self.assertTrue(usb_agent.session_locked(runtime))
                (runtime / "bigos-locked").write_text("")
                self.assertTrue(usb_agent.session_locked(runtime))
            with mock.patch.object(session_lock, "shell_session_unlocked", return_value=False):
                self.assertFalse(session_lock.shell_session_unlocked(tmp))


class UsbAgentIntegrationTests(unittest.TestCase):
    def test_wrapper_user_unit_and_packaging_are_wired(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-usb-agent"
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        self.assertIn("python3 -m bigos.usb_agent", wrapper.read_text())
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        subprocess.run(["python3", "-m", "py_compile",
                        str(ROOT / "bigos/usb_agent.py")], check=True)

        unit = (ROOT / "rootfs/overlay/etc/systemd/user/bigos-usb-agent.service").read_text()
        self.assertIn("ExecStart=/usr/local/bin/bigos-usb-agent", unit)
        self.assertIn("NoNewPrivileges=yes", unit)

        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("for unit in bigos-mediad ztos-soundd; do", build)
        self.assertIn("for unit in bigos-usb-agent; do", build)

        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        for needle in ("usb_agent.py", "bigos-usb-agent"):
            self.assertIn(needle, dev)

        docs = (ROOT / "docs/USB_MODES.md").read_text()
        self.assertIn("bigos-usb-agent", docs)
        self.assertIn("org.freedesktop.Notifications", docs)


if __name__ == "__main__":
    unittest.main()
