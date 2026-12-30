import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SplashTests(unittest.TestCase):
    def test_logo_is_bigos_with_bold_os_and_no_service_tree(self):
        src = (ROOT / "services/system/splash/ztos-splash.c").read_text()
        self.assertIn('pango_layout_set_markup(layout, "big<b>os</b>", -1)', src)
        self.assertNotIn('pango_layout_set_text(layout, "ztOS"', src)
        self.assertIn("paint_loading", src)
        self.assertIn("ANIM_WIDTH", src)
        self.assertIn("ANIM_WAVELENGTH", src)
        self.assertIn("cairo_pattern_create_linear", src)
        self.assertNotIn("ANIM_DOT_COUNT", src)
        self.assertNotIn("paint_row(", src)
        self.assertNotIn("paint_tree", src)

    def test_unit_and_docs_describe_bigos_loading_splash(self):
        unit = (ROOT / "rootfs/overlay/etc/systemd/system/ztos-splash.service").read_text()
        self.assertIn("Description=bigOS boot splash", unit)
        self.assertNotIn("Description=ztOS", unit)
        docs = (ROOT / "docs/bootsplash/README.md").read_text()
        self.assertIn("bigOS wordmark", docs)
        self.assertIn("loading animation", docs)
        self.assertIn("squiggly line", docs)
        self.assertIn("big", docs)
        self.assertIn("os", docs)
        self.assertIn("bigos", docs)

    def test_splash_source_is_valid_c_if_compiler_available(self):
        # Hosts without cairo/pango/systemd headers skip the compile check;
        # the phone build verifies the real binary.
        if not (shutil.which("gcc") and shutil.which("pkg-config")):
            self.skipTest("host lacks gcc or pkg-config")
        probe = subprocess.run(["pkg-config", "--exists", "cairo", "pangocairo", "libsystemd"])
        if probe.returncode != 0:
            self.skipTest("host lacks cairo/pangocairo/libsystemd development files")
        subprocess.run([
            "gcc", "-fsyntax-only", "-std=c11", "-Wall", "-Wno-unused-parameter",
            str(ROOT / "services/system/splash/ztos-splash.c"),
            *subprocess.run(["pkg-config", "--cflags", "cairo", "pangocairo", "libsystemd"],
                            capture_output=True, text=True, check=True).stdout.split(),
        ], check=True)


if __name__ == "__main__":
    unittest.main()
