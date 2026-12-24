import json
import tempfile
import unittest
from pathlib import Path

from bigos import device, hwguard, storage

ROOT = Path(__file__).resolve().parents[1]


class HWGuardTests(unittest.TestCase):
    def test_marks_prevent_retry_and_no_rmmod(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {
                "policy": {"never_rmmod": True, "reboot_instead_of_rmmod": True,
                           "load_before_offline": "zrn-hotplug"},
                "guards": {
                    "modem": {"mark": "/var/lib/ztoscorenetworking/modem-loading", "module": "zrn-modem"},
                    "hotplug": {"mark": "/var/lib/bigos/hwguard/hotplug-loaded", "module": "zrn-hotplug"},
                },
            }
            guard = hwguard.HWGuard(cfg, root=root)
            self.assertTrue(guard.request_load("zrn-modem").allowed)
            mark = guard.mark_loading("zrn-modem")
            self.assertTrue(mark.exists())
            self.assertFalse(guard.request_load("zrn-modem").allowed)
            # unload is always refused; reboot instead
            action = guard.request_unload("zrn-modem")
            self.assertFalse(action.allowed)
            self.assertEqual(action.action, "reboot-instead-of-rmmod")
            # clearing the mark explicitly allows retry
            self.assertTrue(guard.clear_mark("zrn-modem"))
            self.assertTrue(guard.request_load("zrn-modem").allowed)
            # hotplug must be loaded before offlining cores
            self.assertFalse(guard.request_offline().allowed)
            guard.mark_loading("zrn-hotplug")
            self.assertTrue(guard.request_offline().allowed)

    def test_starlte_guards_load_from_device_toml(self):
        guard = hwguard.HWGuard.from_device_toml(ROOT / "devices/samsung-starlte/device.toml")
        self.assertIn("modem", guard.guards)
        self.assertIn("sensorhub", guard.guards)
        self.assertIn("cirrus", guard.guards)
        self.assertFalse(guard.request_load("zrn-modem", ).allowed is False)  # no mark in real /
        for name, g in guard.guards.items():
            self.assertTrue(g["mark"])
        self.assertTrue(guard.policy["never_rmmod"])

    def test_policy_requires_never_rmmod(self):
        with self.assertRaises(ValueError):
            hwguard.HWGuard({"policy": {"never_rmmod": False}, "guards": {}})


class StorageTests(unittest.TestCase):
    def test_prepare_app_state_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = storage.prepare_app_state("com.example.app", 20000, root=root, fscrypt=True)
            self.assertEqual(path, root / "var/lib/bigos/apps/com.example.app")
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            meta = json.loads((path / ".bigos-state.json").read_text())
            self.assertEqual(meta["uid"], 20000)
            self.assertTrue(meta["fscrypt"])
            self.assertEqual(meta["key_source"], "passcoded vault")

    def test_device_storage_policy_and_fscrypt_plan(self):
        cfg = storage.load_device_storage(ROOT / "devices/samsung-starlte/device.toml")
        self.assertTrue(cfg["fscrypt"])
        self.assertEqual(cfg["security_tier"], "unlocked_bootloader")
        plan = storage.unlock_app_state(cfg, "/var/lib/bigos/apps/com.example.app", dry_run=True)
        self.assertTrue(plan["encrypted"])
        self.assertIn("fscrypt", plan["command"][0])
        qemu = storage.load_device_storage(ROOT / "devices/qemu-virt/device.toml")
        self.assertFalse(storage.unlock_app_state(qemu, "/tmp/x", dry_run=True)["encrypted"])


if __name__ == "__main__":
    unittest.main()
