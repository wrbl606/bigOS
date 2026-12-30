import hashlib
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DenialDefaultShellTests(unittest.TestCase):
    def test_denial_session_wrapper_is_locked_and_sandbox_ready(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-denial-session"
        self.assertTrue(wrapper.is_file())
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        text = wrapper.read_text()
        self.assertIn("denial-session --start-locked", text)
        self.assertIn("DENIAL_SHELL_PROFILE", text)
        self.assertIn("DENIAL_PAM_SERVICE", text)
        self.assertIn("PAN_MAX_AFBC_PACKING_RATIO", text)
        self.assertIn("wayland-0", text)
        self.assertIn("/run/ztos-splash/done", text)
        self.assertNotIn("fallback", text.lower())
        subprocess.run(["sh", "-n", str(wrapper)], check=True)

    def test_denial_defaults_use_solid_opaque_surfaces(self):
        path = ROOT / "os/overlay/etc/xdg/denial/settings.json"
        data = json.loads(path.read_text())
        self.assertEqual(data["appearance"]["transparencyMode"], "off")
        self.assertFalse(data["appearance"]["appsRealGlass"])
        self.assertEqual(data["lockScreen"]["blurRadius"], 0)
        self.assertNotIn("backdropBlurLevel", data["appearance"])

    def test_denial_output_scale_for_starlte(self):
        path = ROOT / "devices/samsung-starlte/overlay/etc/denial/outputs.conf"
        text = path.read_text()
        self.assertIn("DSI-1=0,0", text)
        self.assertIn("scale=DSI-1,3", text)
        self.assertIn("mode=DSI-1,1440,2960,59986", text)

    def test_denial_prebuilts_are_pinned_and_installed_by_device_layer(self):
        folder = ROOT / "prebuilts/denial"
        sums = {}
        for line in (folder / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split()
            sums[name] = digest
            path = folder / name
            self.assertTrue(path.is_file(), path)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertIn("denial-flutter-engine-1.0.7.12-1-aarch64.pkg.tar.zst", sums)
        self.assertIn("denial-0.7.12-1-aarch64.pkg.tar.zst", sums)
        layer = (ROOT / "devices/samsung-starlte/layer.sh").read_text()
        self.assertIn("prebuilts/denial", layer)
        self.assertIn("sha256sum -c SHA256SUMS", layer)
        self.assertIn("pacman --disable-sandbox --noconfirm -U", layer)
        pkgs = (ROOT / "devices/samsung-starlte/packages.txt").read_text()
        for name in ("vulkan-panfrost", "vulkan-icd-loader",
                     "adobe-source-han-sans-cn-fonts", "ddcutil", "xorg-xwayland"):
            self.assertIn(name, pkgs)
        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn('OS / "packages" / "gnome-apps"', build)
        self.assertIn('cpin "$SRC/services/system"', build)

    def test_denial_pam_and_passcode_allowlist(self):
        pam = (ROOT / "rootfs/overlay/etc/pam.d/denial").read_text()
        self.assertIn("auth requisite pam_zrnpasscode.so", pam)
        self.assertIn("account sufficient pam_zrnpasscode.so", pam)
        dropin = (ROOT / "rootfs/overlay/etc/systemd/system/"
                  "zrn-passcoded.service.d/10-denial.conf").read_text()
        self.assertIn("ExecStart=", dropin)
        self.assertIn("--allow-exe /usr/bin/deniald", dropin)


if __name__ == "__main__":
    unittest.main()
