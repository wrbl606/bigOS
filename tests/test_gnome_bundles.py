import subprocess
import unittest
from pathlib import Path

from bigos import manifest

ROOT = Path(__file__).resolve().parents[1]

APPS = {
    "calculator": ("com.bigos.gnome.calculator", "org.gnome.Calculator",
                   ["display.window"]),
    "clocks": ("com.bigos.gnome.clocks", "org.gnome.clocks",
               ["display.window"]),
    "text-editor": ("com.bigos.gnome.text-editor", "org.gnome.TextEditor",
                    ["display.window"]),
    "loupe": ("com.bigos.gnome.loupe", "org.gnome.Loupe",
              ["display.window"]),
    "weather": ("com.bigos.gnome.weather", "org.gnome.Weather",
                ["display.window", "network.client"]),
}


class GnomeBundlePilotTests(unittest.TestCase):
    def test_bundles_are_valid_signed_ready_sources(self):
        for slug, (app_id, upstream, caps) in APPS.items():
            base = ROOT / "apps/gnome" / slug
            man = manifest.load_manifest(base / "manifest.json", bundle_dir=base)
            self.assertEqual(man.app_id, app_id)
            self.assertEqual(list(man.capabilities), caps)
            self.assertEqual(man.entrypoint, "bin/launch")
            self.assertTrue((base / "bin/launch").stat().st_mode & 0o111)
            subprocess.run(["sh", "-n", str(base / "bin/launch")], check=True)
            desktop = (base / f"share/applications/{upstream}.desktop").read_text()
            self.assertIn(f"Exec=/usr/local/bin/bigos-app-launch {app_id}", desktop)
            self.assertIn("TryExec=/usr/local/bin/bigos-app-launch", desktop)
            self.assertIn("DBusActivatable=false", desktop)
            self.assertIn(f"Icon={upstream}", desktop)

    def test_wrappers_use_private_state_settings(self):
        for slug in APPS:
            launch = (ROOT / "apps/gnome" / slug / "bin/launch").read_text()
            self.assertIn("GSETTINGS_BACKEND=keyfile", launch)
            self.assertIn("exec /app/bin/", launch if slug != "clocks" else "exec /app/bin/")
        clocks = (ROOT / "apps/gnome/clocks/bin/launch").read_text()
        self.assertIn("dbus-run-session -- /app/bin/gnome-clocks", clocks)

    def test_sandbox_has_ids_and_wayland_socket_is_accessible(self):
        sandbox = (ROOT / "bigos/sandbox.py").read_text()
        for line in ('"/etc/machine-id"', '"/etc/passwd"', '"/etc/group"',
                     '"/etc/nsswitch.conf"'):
            self.assertIn(line, sandbox)
        wrapper = (ROOT / "rootfs/overlay/usr/local/bin/bigos-denial-session").read_text()
        self.assertIn('chmod 0777 "$s"', wrapper)
        self.assertIn("wayland-0", wrapper)

    def test_builder_script_maps_all_pilot_apps(self):
        script = ROOT / "scripts/dev/build-gnome-bundles.sh"
        self.assertTrue(script.stat().st_mode & 0o111)
        text = script.read_text()
        for slug, (_, binary, _) in {
            "calculator": ("", "gnome-calculator", ""),
            "clocks": ("", "gnome-clocks", ""),
            "text-editor": ("", "gnome-text-editor", ""),
            "loupe": ("", "loupe", ""),
            "weather": ("", "gnome-weather", ""),
        }.items():
            self.assertIn(f"{slug}:{binary}", text)
        self.assertIn("manifest.json.minisig", text)


if __name__ == "__main__":
    unittest.main()
