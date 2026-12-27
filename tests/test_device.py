import unittest
from pathlib import Path

from bigos import device

ROOT = Path(__file__).resolve().parents[1]


class DeviceContractTests(unittest.TestCase):
    def test_qemu_device_contract(self):
        dev = device.load_device(ROOT / "devices/qemu-virt/device.toml")
        self.assertEqual(dev["device"]["codename"], "qemu-virt")
        self.assertEqual(dev["display"]["backlight_mode"], "sysfs")
        self.assertEqual(dev["display"]["color_tone_mode"], "gamma")
        self.assertEqual(dev["power"]["suspend_mode"], "s2idle")
        self.assertFalse(dev["power"]["hotplug_requires_helper"])
        self.assertTrue(dev["power"]["has_persistent_rtc"])
        self.assertTrue(dev["storage"]["verified_boot"])
        self.assertEqual(dev["vendor"]["daemons"], [])
        self.assertEqual(dev["android"]["runtimes"], [])
        self.assertIn("Display1", dev["ial"])

    def test_starlte_device_contract_section6(self):
        dev = device.load_device(ROOT / "devices/samsung-starlte/device.toml")
        self.assertEqual(dev["device"]["codename"], "samsung-starlte")
        self.assertEqual(dev["display"]["backlight_mode"], "compositor-quad")
        self.assertEqual(dev["display"]["color_tone_mode"], "shader")
        self.assertEqual(dev["power"]["suspend_mode"], "c2-idle")
        self.assertTrue(dev["power"]["hotplug_requires_helper"])
        self.assertFalse(dev["power"]["has_persistent_rtc"])
        self.assertEqual(dev["audio"]["codec"], "cs47l93")
        self.assertEqual(dev["audio"]["amp"], "max98512")
        self.assertEqual(dev["audio"]["jack_detect_mode"], "madera-hpdet")
        self.assertLessEqual(dev["audio"]["max_safe_gain_db"], 0)
        self.assertEqual(dev["vendor"]["daemons"], ["cbd", "lhd"])
        self.assertEqual(dev["vendor"]["template"], "bigos-vendor-daemon@.service")
        self.assertEqual(dev["storage"]["security_tier"], "unlocked_bootloader")
        self.assertFalse(dev["storage"]["verified_boot"])
        self.assertTrue(dev["storage"]["fscrypt"])
        self.assertEqual(dev["boot"]["partitions_written"], ["BOOT", "USERDATA"])
        self.assertIn("EFS", dev["boot"]["partitions_readonly"])
        self.assertIn("recovery", dev["boot"]["recovery_passthrough"])

    def test_starlte_quirks_and_guards(self):
        dev = device.load_device(ROOT / "devices/samsung-starlte/device.toml")
        quirks = device.graphics_quirks(dev)
        self.assertNotIn("PAN_MESA_DEBUG", quirks)
        self.assertEqual(quirks["PAN_MAX_AFBC_PACKING_RATIO"], "0")
        self.assertEqual(quirks["BIGOS_FLUTTER_IMPELLER"], "0")
        self.assertNotIn("BIGOS_FLUTTER_BUFFER_SCALE", quirks)
        self.assertEqual(quirks["BIGOS_FLUTTER_SEPARATE_UI_THREAD"], "1")
        patches = device.kernel_patch_queue(dev)
        self.assertTrue(patches)
        self.assertTrue(all(p.endswith(".patch") for p in patches))
        self.assertTrue(any("0004-drm-s9p-complete-page-flips-in-one-refresh.patch" in p for p in patches))
        self.assertEqual(dev["kernel"]["pmos_flavor"], "postmarketos-exynos9810")
        self.assertTrue((ROOT / "devices" / dev["device"]["codename"]).is_dir())
        guards = device.load_driver_guards(dev)
        self.assertTrue(guards["policy"]["never_rmmod"])
        marks = {g["mark"] for g in guards["guards"].values()}
        self.assertIn("/var/lib/ztoscorenetworking/modem-loading", marks)
        self.assertIn("/var/lib/ztoscsf-sensorhub/loading", marks)
        self.assertIn("/var/lib/ztoscirrusaudio/loading", marks)
        self.assertEqual(guards["policy"]["load_before_offline"], "zrn-hotplug")

    def test_starlte_torch_support(self):
        layer = (ROOT / "devices/samsung-starlte/layer.sh").read_text()
        self.assertIn("leds/zrn-flash.ko", layer)
        module = ROOT / "prebuilts/modules/zrn-flash.ko"
        self.assertTrue(module.is_file())
        self.assertGreater(module.stat().st_size, 0)
        self.assertTrue(
            (ROOT / "devices/samsung-starlte/overlay/etc/modules-load.d/zrn-flash.conf").is_file()
        )
        self.assertTrue(
            (ROOT / "devices/samsung-starlte/overlay/etc/udev/rules.d/90-zrn-flash.rules").is_file()
        )

    def test_starlte_install_writes_root_from_twrp_over_adb(self):
        target = (ROOT / "installer/ztos_installer/targets.py").read_text()
        self.assertIn("flash-root-adb.sh", target)
        self.assertNotIn("clearing old/partial filesystem header", target)
        self.assertNotIn("waiting for the phone to start its rescue shell", target)
        script = ROOT / "scripts/flash-root-adb.sh"
        self.assertTrue(script.is_file())
        self.assertIn("adb push", script.read_text())
        self.assertIn("/dev/block/sda25", script.read_text())
        backup = ROOT / "scripts/backup-starlte.sh"
        self.assertTrue(backup.is_file())
        self.assertIn("BOOT RECOVERY EFS", backup.read_text())

    def test_invalid_device_rejected(self):
        with self.assertRaises(device.DeviceError):
            device.validate_device({"device": {"codename": "x"}})


if __name__ == "__main__":
    unittest.main()
