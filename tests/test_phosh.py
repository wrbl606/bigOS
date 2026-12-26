import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PhoshDefaultSessionTests(unittest.TestCase):
    def test_phosh_packages_are_default_and_ztmetro_is_not_installed(self):
        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn('OS / "packages" / "phosh-apps"', build)
        self.assertIn('make -j"$(nproc)" install-system', build)
        self.assertNotIn("make -j\"$(nproc)\" && make install", build)
        self.assertIn("Phosh is the shell", build)
        self.assertNotIn("phosh --unlocked", build)
        self.assertNotIn("mobi.phosh.Shell.service.d/10-bigos-dev.conf", build)
        phosh_pkgs = (ROOT / "os/packages/phosh").read_text()
        for name in ("phosh", "phoc", "phosh-mobile-settings", "stevia",
                     "xdg-desktop-portal-phosh", "gnome-session"):
            self.assertIn(name, phosh_pkgs)
        apps = (ROOT / "os/packages/phosh-apps").read_text()
        for name in ("gnome-text-editor", "gnome-console", "gnome-calculator",
                     "gnome-clocks", "gnome-calendar", "gnome-weather",
                     "gnome-maps", "gnome-music", "loupe", "gnome-system-monitor"):
            self.assertIn(name, apps)
        for hidden in ("cmake-gui.desktop", "qv4l2.desktop", "qvidcap.desktop",
                       "lstopo.desktop", "vim.desktop",
                       "org.freedesktop.IBus.Setup.desktop"):
            text = (ROOT / "rootfs/overlay/usr/local/share/applications" / hidden).read_text()
            self.assertIn("NoDisplay=true", text)
        # Both greetd templates start Phosh, not ztmetro-session.
        for path in (
            "rootfs/overlay/usr/lib/ztos/user-templates/etc/greetd/config.toml",
            "os/overlay/usr/lib/ztos/user-templates/etc/greetd/config.toml",
        ):
            text = (ROOT / path).read_text()
            self.assertIn('command = "/usr/local/bin/bigos-phosh-session"', text)
            self.assertNotIn("/usr/local/bin/ztmetro-session", text)

    def test_session_wrapper_and_phoc_config(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-phosh-session"
        self.assertTrue(wrapper.exists())
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        text = wrapper.read_text()
        self.assertIn("/usr/bin/phosh-session", text)
        self.assertIn("WLR_RENDERER:=gles2", text)
        self.assertIn("PAN_MAX_AFBC_PACKING_RATIO:=0", text)
        self.assertIn("/run/ztos-splash/done", text)
        self.assertIn("phosh.log", text)
        self.assertNotIn("--unlocked", text)
        self.assertNotIn("lock-enabled false", text)
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        ini = (ROOT / "devices/samsung-starlte/overlay/etc/phosh/phoc.ini").read_text()
        self.assertIn("[output:DSI-1]", ini)
        self.assertIn("scale = 4", ini)
        self.assertIn("xwayland=false", ini)

    def test_zboot_session_is_phosh_only(self):
        script = ROOT / "rootfs/overlay/usr/local/sbin/zboot-session"
        text = script.read_text()
        self.assertIn("CMD=/usr/local/bin/bigos-phosh-session", text)
        self.assertIn("/usr/lib/ztos/user-templates/etc/greetd/config.toml", text)
        self.assertIn("zboot-session-reset", text)
        self.assertNotIn("ztmetro-session", text)
        self.assertNotIn("ztmetro)", text)
        subprocess.run(["sh", "-n", str(script)], check=True)

    def test_pam_bridge_uses_passcode_vault_and_only_phosh(self):
        pam = (ROOT / "rootfs/overlay/etc/pam.d/phosh").read_text()
        self.assertIn("auth requisite pam_zrnpasscode.so", pam)
        self.assertIn("account sufficient pam_zrnpasscode.so", pam)
        module = (ROOT / "ztmetro/passcoded/pam_zrnpasscode.c").read_text()
        self.assertIn("pc_request", module)
        self.assertIn('"verify"', module)
        daemon = (ROOT / "ztmetro/passcoded/zrn-passcoded.c").read_text()
        self.assertIn('allow_exe[8][256] = { "/usr/lib/phosh/phosh" }', daemon)
        self.assertNotIn('"/usr/local/bin/ztmetro"', daemon)
        makefile = (ROOT / "ztmetro/Makefile").read_text()
        self.assertIn("pam_zrnpasscode.so", makefile)
        self.assertIn("install-system:", makefile)
        self.assertIn("SYSTEM = perfd/zrnperfd", makefile)
        self.assertNotIn("auth/ztos-polkit-agent", makefile.split("SYSTEM =", 1)[1].splitlines()[0])
        self.assertFalse((ROOT / "os/overlay/usr/local/bin/ztmetro-session").exists())

    def test_plan_and_dev_image_script_reference_phosh(self):
        plan = (ROOT / "docs/PHOSH.md").read_text()
        self.assertIn("Phosh is the default bigOS session", plan)
        self.assertIn("pam_zrnpasscode", plan)
        self.assertNotIn("ztMETRO remains the default", plan)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("bigos-phosh-session", dev)
        self.assertIn("etc/phosh/phoc.ini", dev)
        self.assertNotIn("phosh --unlocked", dev)


if __name__ == "__main__":
    unittest.main()
