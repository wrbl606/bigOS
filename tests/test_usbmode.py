import io
import json
import os
import stat
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from bigos import usbmode

ROOT = Path(__file__).resolve().parents[1]


class FakeProcess:
    def __init__(self):
        self.terminated = False
        self.killed = False

    def poll(self):
        return 0 if self.terminated or self.killed else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


class FakeUsbRuntime:
    def __init__(self, fail_mount_for=None):
        self.fail_mount_for = fail_mount_for
        self.mounts = []
        self.umounts = []
        self.started = []
        self.processes = []

    def mount(self, instance, path):
        if self.fail_mount_for == instance:
            raise OSError(f"simulated mount failure for {instance}")
        self.mounts.append((instance, Path(path)))
        path.mkdir(parents=True, exist_ok=True)
        # Stand-ins for the FunctionFS endpoint files the responder creates.
        for name in ("ep0", "ep1", "ep2", "ep3"):
            (path / name).write_text("")
        return None

    def umount(self, path):
        self.umounts.append(Path(path))
        if Path(path).exists():
            for child in Path(path).iterdir():
                if child.is_file():
                    child.unlink()
            Path(path).rmdir()

    def start_daemon(self, spec, mountpoint, marker):
        self.started.append((spec.key, Path(mountpoint), Path(marker)))
        proc = FakeProcess()
        self.processes.append(proc)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("ready\n")
        return proc


class UsbModeManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "root"
        self.root.mkdir()
        (self.root / "etc/bigos").mkdir(parents=True)
        (self.root / "var/lib/bigos").mkdir(parents=True)
        self.configfs = self.tmp / "configfs"
        (self.configfs / "usb_gadget").mkdir(parents=True)
        self.udc_dir = self.tmp / "udc"
        (self.udc_dir / "10c00000.dwc3").mkdir(parents=True)
        self.dev = self.tmp / "dev"
        self.run = self.tmp / "run"
        self.run.mkdir()
        self.runtime = FakeUsbRuntime()
        self.manager = self._manager()

    def _manager(self, runtime=None):
        runtime = runtime or self.runtime
        return usbmode.UsbGadgetManager(
            root=self.root,
            configfs_root=self.configfs,
            udc_dir=self.udc_dir,
            dev_root=self.dev,
            run_root=self.run,
            state_file=self.root / "var/lib/bigos/usb-mode",
            hold_path=self.run / "zboot.hold",
            mount_fn=runtime.mount,
            umount_fn=runtime.umount,
            start_daemon=runtime.start_daemon,
            build_profile="prod",
            unlocked_fn=lambda: True,
            ready_timeout=0.5,
        )

    def tearDown(self):
        try:
            self.manager.stop()
        except Exception:
            pass
        self._tmp.cleanup()

    def _gadget(self):
        return self.configfs / "usb_gadget" / "zboot"

    def _config_links(self):
        return sorted(p.name for p in (self._gadget() / "configs/c.1").iterdir()
                      if p.is_symlink())

    def test_profiles_and_declarations(self):
        self.assertEqual(list(usbmode.PROFILES),
                         ["rescue", "default", "mtp", "tether"])
        self.assertEqual([f.key for f in usbmode.profile_functions("default")],
                         ["ncm", "acm", "mtp"])
        self.assertEqual([f.key for f in usbmode.profile_functions("mtp")],
                         ["acm", "mtp"])
        with self.assertRaises(usbmode.ProfileError):
            usbmode.profile_functions("nonexistent")

    def test_switch_profiles_rebuilds_gadget_and_persists_state(self):
        status = self.manager.set_profile("default")
        self.assertEqual(status["current"], "default")
        self.assertEqual(status["functions"], ["ncm", "acm", "mtp"])
        gadget = self._gadget()
        self.assertTrue(gadget.is_dir())
        self.assertEqual(self._config_links(), ["acm.GS0", "ffs.mtp", "ncm.usb0"])
        self.assertEqual((gadget / "UDC").read_text().strip(), "10c00000.dwc3")
        self.assertEqual((gadget / "configs/c.1/strings/0x409/configuration").read_text().strip(),
                         "ncm+acm+mtp")
        self.assertEqual((gadget / "functions/ncm.usb0/dev_addr").read_text().strip(),
                         "02:5a:42:00:00:01")
        self.assertEqual((gadget / "functions/ncm.usb0/host_addr").read_text().strip(),
                         "02:5a:42:00:00:02")
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "default\n")
        self.assertTrue((self.run / "zboot.hold").exists())
        self.assertEqual([m[0] for m in self.runtime.mounts], ["mtp"])
        self.assertEqual(self.runtime.started[0][0], "mtp")
        self.assertTrue(self.runtime.started[0][2].exists())

        # Switch to MTP: NCM disappears, MTP/ACM remain, old daemon stopped.
        old_proc = self.runtime.processes[0]
        status = self.manager.set_profile("mtp")
        self.assertEqual(status["current"], "mtp")
        self.assertEqual(status["functions"], ["acm", "mtp"])
        self.assertEqual(self._config_links(), ["acm.GS0", "ffs.mtp"])
        self.assertEqual((self._gadget() / "configs/c.1/strings/0x409/configuration").read_text().strip(),
                         "acm+mtp")
        self.assertTrue(old_proc.terminated)
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "mtp\n")
        self.assertEqual(len(self.runtime.mounts), 2)
        self.assertGreaterEqual(len(self.runtime.umounts), 1)

        # Switch to rescue: MTP daemon and mount go away, network+console stay.
        proc = self.runtime.processes[-1]
        status = self.manager.set_profile("rescue")
        self.assertEqual(status["current"], "rescue")
        self.assertEqual(status["functions"], ["ncm", "acm"])
        self.assertEqual(self._config_links(), ["acm.GS0", "ncm.usb0"])
        self.assertTrue(proc.terminated)
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "rescue\n")
        self.assertFalse((self.run / "bigos-mtpd.ready").exists())

    def test_invalid_profile_keeps_current_gadget(self):
        self.manager.set_profile("rescue")
        with self.assertRaises(usbmode.ProfileError):
            self.manager.set_profile("bogus")
        self.assertEqual(self.manager.current_profile, "rescue")
        self.assertEqual(self._config_links(), ["acm.GS0", "ncm.usb0"])
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "rescue\n")

    def test_failure_rolls_back_to_rescue_without_overwriting_saved_choice(self):
        self.runtime.fail_mount_for = "mtp"
        self.manager.set_profile("rescue")
        with self.assertRaises(usbmode.ProfileSwitchError) as ctx:
            self.manager.set_profile("default")
        self.assertEqual(ctx.exception.fallback, "rescue")
        self.assertEqual(self.manager.current_profile, "rescue")
        self.assertEqual(self.manager.active_functions, ("ncm", "acm"))
        self.assertEqual(self._config_links(), ["acm.GS0", "ncm.usb0"])
        # The failed request did not replace the saved working profile.
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "rescue\n")
        self.assertTrue((self.run / "zboot.hold").exists())

    def test_startup_reads_saved_state_and_falls_back_for_invalid_state(self):
        state = self.root / "var/lib/bigos/usb-mode"
        state.write_text("mtp\n")
        manager = self._manager()
        status = manager.startup()
        self.assertEqual(status["current"], "mtp")
        self.assertEqual(status["functions"], ["acm", "mtp"])
        manager.stop()

        state.write_text("garbage\n")
        manager2 = self._manager()
        status = manager2.startup()
        self.assertEqual(status["current"], "rescue")
        self.assertEqual(status["functions"], ["ncm", "acm"])
        manager2.stop()

    def test_tether_profile_is_network_only(self):
        status = self.manager.set_profile("tether")
        self.assertEqual(status["functions"], ["ncm", "acm"])
        self.assertEqual(self._config_links(), ["acm.GS0", "ncm.usb0"])
        self.assertEqual(self.runtime.mounts, [])

    def test_locked_session_rejects_mtp_profile_choice(self):
        unlocked = {"value": False}
        manager = usbmode.UsbGadgetManager(
            root=self.root, configfs_root=self.configfs, udc_dir=self.udc_dir,
            dev_root=self.dev, run_root=self.run,
            state_file=self.root / "var/lib/bigos/usb-mode",
            hold_path=self.run / "zboot.hold",
            mount_fn=self.runtime.mount, umount_fn=self.runtime.umount,
            start_daemon=self.runtime.start_daemon, build_profile="prod",
            unlocked_fn=lambda: unlocked["value"], ready_timeout=0.5,
        )
        manager.startup()  # no saved state -> default, but locked -> rescue
        self.assertEqual(manager.current_profile, "rescue")
        self.assertEqual(self._config_links(), ["acm.GS0", "ncm.usb0"])
        with self.assertRaises(usbmode.ProfileError):
            manager.set_profile("default")
        with self.assertRaises(usbmode.ProfileError):
            manager.set_profile("mtp")
        self.assertEqual(manager.current_profile, "rescue")
        manager.stop()

    def test_lock_state_degrades_and_restores_saved_profile(self):
        unlocked = {"value": True}
        manager = usbmode.UsbGadgetManager(
            root=self.root, configfs_root=self.configfs, udc_dir=self.udc_dir,
            dev_root=self.dev, run_root=self.run,
            state_file=self.root / "var/lib/bigos/usb-mode",
            hold_path=self.run / "zboot.hold",
            mount_fn=self.runtime.mount, umount_fn=self.runtime.umount,
            start_daemon=self.runtime.start_daemon, build_profile="prod",
            unlocked_fn=lambda: unlocked["value"], ready_timeout=0.5,
        )
        manager.set_profile("default")
        self.assertEqual(manager.active_functions, ("ncm", "acm", "mtp"))
        # Locking drops MTP back to rescue, without losing the saved choice.
        unlocked["value"] = False
        self.assertTrue(manager.sync_policy())
        self.assertEqual(manager.current_profile, "rescue")
        self.assertEqual(manager.active_functions, ("ncm", "acm"))
        self.assertEqual(self._config_links(), ["acm.GS0", "ncm.usb0"])
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "default\n")
        status = manager.status()
        self.assertFalse(status["unlocked"])
        self.assertTrue(status["degraded_for_lock"])
        # Unlocking restores the previously selected profile.
        unlocked["value"] = True
        self.assertTrue(manager.sync_policy())
        self.assertEqual(manager.current_profile, "default")
        self.assertEqual(manager.active_functions, ("ncm", "acm", "mtp"))
        self.assertEqual(self._config_links(), ["acm.GS0", "ffs.mtp", "ncm.usb0"])
        self.assertFalse(manager.status()["degraded_for_lock"])
        manager.stop()

    def test_startup_saved_mtp_while_locked_starts_rescue(self):
        state = self.root / "var/lib/bigos/usb-mode"
        state.write_text("mtp\n")
        unlocked = {"value": False}
        manager = usbmode.UsbGadgetManager(
            root=self.root, configfs_root=self.configfs, udc_dir=self.udc_dir,
            dev_root=self.dev, run_root=self.run, state_file=state,
            hold_path=self.run / "zboot.hold",
            mount_fn=self.runtime.mount, umount_fn=self.runtime.umount,
            start_daemon=self.runtime.start_daemon, build_profile="prod",
            unlocked_fn=lambda: unlocked["value"], ready_timeout=0.5,
        )
        status = manager.startup()
        self.assertEqual(status["current"], "rescue")
        self.assertEqual(status["saved"], "mtp")
        self.assertEqual(status["functions"], ["ncm", "acm"])
        self.assertEqual(state.read_text(), "mtp\n")
        unlocked["value"] = True
        self.assertTrue(manager.sync_policy())
        self.assertEqual(manager.current_profile, "mtp")
        self.assertEqual(manager.active_functions, ("acm", "mtp"))
        manager.stop()

    def test_dev_only_profile_is_rejected_in_prod_build(self):
        from unittest import mock
        with mock.patch.dict(usbmode.PROFILE_REQUIRES_BUILD, {"tether": "dev"}):
            self.assertFalse(usbmode.profile_allowed("tether", "prod"))
            self.assertTrue(usbmode.profile_allowed("tether", "dev"))
            self.manager.set_profile("rescue")
            with self.assertRaises(usbmode.ProfileError):
                self.manager.set_profile("tether")
            self.assertEqual(self.manager.current_profile, "rescue")
        with mock.patch.dict(usbmode.PROFILE_REQUIRES_BUILD, {"default": "dev"}):
            self.root.joinpath("var/lib/bigos/usb-mode").write_text("default\n")
            manager = usbmode.UsbGadgetManager(
                root=self.root, configfs_root=self.configfs, udc_dir=self.udc_dir,
                dev_root=self.dev, run_root=self.run,
                state_file=self.root / "var/lib/bigos/usb-mode",
                hold_path=self.run / "zboot.hold",
                mount_fn=self.runtime.mount, umount_fn=self.runtime.umount,
                start_daemon=self.runtime.start_daemon, build_profile="prod",
                unlocked_fn=lambda: True, ready_timeout=0.5,
            )
            status = manager.startup()
            self.assertEqual(status["current"], "rescue")
            manager.stop()


class UsbModeControlTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.runtime = FakeUsbRuntime()
        self.root = self.tmp / "root"
        self.root.mkdir()
        (self.root / "var/lib/bigos").mkdir(parents=True)
        self.configfs = self.tmp / "configfs"
        (self.configfs / "usb_gadget").mkdir(parents=True)
        self.udc = self.tmp / "udc"
        (self.udc / "dummy").mkdir(parents=True)
        self.manager = usbmode.UsbGadgetManager(
            root=self.root, configfs_root=self.configfs, udc_dir=self.udc,
            dev_root=self.tmp / "dev", run_root=self.tmp / "run",
            state_file=self.root / "var/lib/bigos/usb-mode",
            hold_path=self.tmp / "run/zboot.hold",
            mount_fn=self.runtime.mount, umount_fn=self.runtime.umount,
            start_daemon=self.runtime.start_daemon, build_profile="prod",
            unlocked_fn=lambda: True, ready_timeout=0.5,
        )
        self.manager.startup()
        self.sock = self.tmp / "control.sock"
        self.server = usbmode.UsbModeControlServer(
            self.manager, self.sock,
            allowed_uids={os.geteuid()}, group_gid=None,
        )
        self.stop = threading.Event()
        self.server.start()
        self.thread = threading.Thread(target=self.server.serve_forever, args=(self.stop,), daemon=True)
        self.thread.start()

    def tearDown(self):
        self.stop.set()
        self.thread.join(timeout=2)
        self.server.close()
        self.manager.stop()
        self._tmp.cleanup()

    def _cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = usbmode.cli_main(["--socket", str(self.sock), *args])
        return rc, json.loads(out.getvalue())

    def test_cli_get_list_set_and_error(self):
        rc, data = self._cli("get")
        self.assertEqual(rc, 0)
        self.assertEqual(data["current"], "default")
        rc, data = self._cli("list")
        self.assertEqual(rc, 0)
        self.assertEqual([p["name"] for p in data["profiles"]],
                         ["rescue", "default", "mtp", "tether"])

        rc, data = self._cli("set", "rescue")
        self.assertEqual(rc, 0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["current"], "rescue")
        self.assertEqual((self.root / "var/lib/bigos/usb-mode").read_text(), "rescue\n")

        rc, data = self._cli("set", "not-a-profile")
        self.assertEqual(rc, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(self.manager.current_profile, "rescue")

    def test_socket_permissions(self):
        mode = stat.S_IMODE(self.sock.stat().st_mode)
        self.assertEqual(mode, 0o660)


class UsbModeIntegrationTests(unittest.TestCase):
    def test_wrappers_unit_and_dev_image_are_wired(self):
        for name in ("bigos-usbd", "bigos-usb-mode"):
            path = ROOT / "rootfs/overlay/usr/local/bin" / name
            self.assertTrue(path.stat().st_mode & 0o111)
            self.assertIn("python3 -m bigos.usbmode", path.read_text())
            subprocess.run(["sh", "-n", str(path)], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "bigos/usbmode.py")], check=True)

        unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-usbd.service").read_text()
        self.assertIn("ExecStart=/usr/local/bin/bigos-usbd", unit)
        self.assertIn("Requires=sys-kernel-config.mount", unit)
        self.assertIn("Before=network-pre.target bigos-firstboot.service", unit)

        self.assertFalse((ROOT / "rootfs/overlay/etc/systemd/system/zboot-usb-gadget.service").exists())
        self.assertFalse((ROOT / "rootfs/overlay/etc/systemd/system/bigos-mtpd.service").exists())

        layer = (ROOT / "devices/samsung-starlte/layer.sh").read_text()
        self.assertIn("bigos-usbd", layer)
        firstboot = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-firstboot.service").read_text()
        self.assertIn("bigos-usbd.service", firstboot)
        reset = (ROOT / "rootfs/overlay/etc/systemd/system/ztos-fs-recovery-reset.service").read_text()
        self.assertIn("bigos-usbd.service", reset)
        arch_root = (ROOT / "scripts/build-arch-root.sh").read_text()
        self.assertIn("bigos-usbd.service", arch_root)

        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        for needle in ("usbmode.py", "bigos-usbd", "bigos-usb-mode", "bigos-usbd.service"):
            self.assertIn(needle, dev)
        modes = (ROOT / "docs/USB_MODES.md").read_text()
        for needle in ("bigos-usb-mode set", "rescue", "default", "mtp", "tether",
                       "Who switches profiles", "fail closed", "PROFILE_REQUIRES_BUILD"):
            self.assertIn(needle, modes)

        from bigos.tools import gates
        self.assertEqual(gates.gate_profile("prod"), [])


if __name__ == "__main__":
    unittest.main()
