import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PhoshParallelSessionTests(unittest.TestCase):
    def test_phosh_packages_are_dev_only(self):
        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("def packages(target: str, profile: str = \"prod\")", build)
        self.assertIn('if profile == "dev":', build)
        self.assertIn('paths.append(OS / "packages" / "phosh")', build)
        self.assertIn('" ".join(packages(s.target, s.profile))', build)
        self.assertIn("dev keeps the parallel Phosh session", build)
        phosh_pkgs = (ROOT / "os/packages/phosh").read_text()
        for name in ("phosh", "phoc", "phosh-mobile-settings", "stevia",
                     "xdg-desktop-portal-phosh", "gnome-session"):
            self.assertIn(name, phosh_pkgs)
        # The default session remains ztMETRO.
        for path in (
            "rootfs/overlay/usr/lib/ztos/user-templates/etc/greetd/config.toml",
            "os/overlay/usr/lib/ztos/user-templates/etc/greetd/config.toml",
        ):
            text = (ROOT / path).read_text()
            self.assertIn("/usr/local/bin/ztmetro-session", text)
            self.assertNotIn("bigos-phosh-session", text)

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
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        ini = (ROOT / "devices/samsung-starlte/overlay/etc/phosh/phoc.ini").read_text()
        self.assertIn("[output:DSI-1]", ini)
        self.assertIn("scale = 2.5", ini)
        self.assertIn("xwayland=false", ini)
        desktop = (ROOT / "rootfs/overlay/usr/share/wayland-sessions/phosh.desktop").read_text()
        self.assertIn("Exec=/usr/local/bin/bigos-phosh-session", desktop)

    def test_zboot_session_supports_parallel_phosh_dev_session(self):
        script = ROOT / "rootfs/overlay/usr/local/sbin/zboot-session"
        text = script.read_text()
        self.assertIn("ztmetro|phosh", text)
        self.assertIn("/usr/local/bin/bigos-phosh-session", text)
        self.assertIn("/usr/local/bin/ztmetro-session", text)
        self.assertIn("Phosh session is dev-only", text)
        self.assertIn("/usr/lib/ztos/user-templates/etc/greetd/config.toml", text)
        self.assertIn("zboot-session-reset", text)
        subprocess.run(["sh", "-n", str(script)], check=True)

    def test_plan_and_dev_image_script_reference_phosh(self):
        plan = (ROOT / "docs/PHOSH.md").read_text()
        self.assertIn("Phase 1", plan)
        self.assertIn("Phase 2", plan)
        self.assertIn("bigos-phosh-session", plan)
        self.assertIn("height 0", plan)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("bigos-phosh-session", dev)
        self.assertIn("etc/phosh/phoc.ini", dev)


if __name__ == "__main__":
    unittest.main()
