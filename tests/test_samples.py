import json
import os
import unittest
from pathlib import Path

from bigos import manifest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES_DIR = ROOT / "apps" / "samples"

SAMPLES = {
    "qtquick": "com.bigos.sample.qtquick",
    "gtk4-rust": "com.bigos.sample.gtk4",
    "slint": "com.bigos.sample.slint",
    "tauri": "com.bigos.sample.tauri",
    "gpui": "com.bigos.sample.gpui",
    "egui": "com.bigos.sample.egui",
}


class SampleAppTests(unittest.TestCase):
    def test_manifests_are_valid_display_only_samples(self):
        seen = set()
        for directory, app_id in SAMPLES.items():
            with self.subTest(sample=directory):
                sample = SAMPLES_DIR / directory
                self.assertTrue(sample.is_dir())
                self.assertTrue((sample / "README.md").is_file())
                m = manifest.load_manifest(sample / "manifest.json", verify_entry=False)
                self.assertEqual(m.app_id, app_id)
                self.assertEqual(m.capabilities, ("display.window",))
                self.assertFalse(m.network)
                self.assertFalse(m.worker)
                self.assertTrue(m.entrypoint.startswith("bin/"))
                self.assertNotIn("..", Path(m.entrypoint).parts)
                self.assertEqual(m.bundle, ".")
                seen.add(m.app_id)
        self.assertEqual(seen, set(SAMPLES.values()))

    def test_desktop_entries_and_icons_use_launcher(self):
        for directory, app_id in SAMPLES.items():
            with self.subTest(sample=directory):
                sample = SAMPLES_DIR / directory
                desktop = sample / "share" / "applications" / f"{app_id}.desktop"
                icon = (
                    sample
                    / "share"
                    / "icons"
                    / "hicolor"
                    / "scalable"
                    / "apps"
                    / f"{app_id}.svg"
                )
                self.assertTrue(desktop.is_file())
                self.assertTrue(icon.is_file())
                text = desktop.read_text()
                self.assertIn("[Desktop Entry]", text)
                self.assertIn(f"Exec=/usr/local/bin/bigos-app-launch {app_id}", text)
                self.assertIn("TryExec=/usr/local/bin/bigos-app-launch", text)
                self.assertIn(f"Icon={app_id}", text)
                self.assertIn("Terminal=false", text)
                self.assertIn("<svg", icon.read_text())

    def test_build_script_covers_all_samples_and_is_executable(self):
        script = SAMPLES_DIR / "build.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(os.access(script, os.X_OK))
        text = script.read_text()
        for directory in SAMPLES:
            self.assertIn(directory, text)
        self.assertIn("bigos-appctl", text)
        self.assertIn("minisign", text)

    def test_tauri_config_matches_manifest(self):
        sample = SAMPLES_DIR / "tauri"
        config = json.loads((sample / "src-tauri" / "tauri.conf.json").read_text())
        self.assertEqual(config["identifier"], SAMPLES["tauri"])
        self.assertEqual(config["app"]["windows"][0]["decorations"], False)
        self.assertEqual(config["build"]["frontendDist"], "../src")
        self.assertFalse(config["bundle"]["active"])
        for name in ("index.html", "styles.css", "main.js"):
            self.assertTrue((sample / "src" / name).is_file())


if __name__ == "__main__":
    unittest.main()
