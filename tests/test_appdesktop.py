import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bigos import appdesktop, appfiles, accounts

ROOT = Path(__file__).resolve().parents[1]


def write_desktop(path: Path, name: str, exec_line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={name}\n"
        f"Exec={exec_line}\n"
    )


def install_manifest(root: Path, app_id="com.bigos.music", desktop_name="org.gnome.Music.desktop",
                     desktop_exec="/usr/local/bin/bigos-app-launch com.bigos.music"):
    bundle = root / "usr/lib/bigos/apps" / app_id
    write_desktop(bundle / "share/applications" / desktop_name, "Music", desktop_exec)
    (bundle / "main.py").write_text("#!/bin/sh\n")
    (bundle / "manifest.json").write_text(json.dumps({
        "app_id": app_id, "version": "0.1.0", "entrypoint": "main.py",
        "capabilities": ["display.window", "audio.playback"],
        "files": [{"id": "music", "directory": "/music", "access": "read-only",
                   "accept": ["audio/*"]}],
    }))
    accounts.allocate_app_uid(app_id, root)
    return bundle


class DesktopPolicyTests(unittest.TestCase):
    def _root(self, tmp: Path, profile="prod"):
        root = tmp / "root"
        (root / "etc/bigos").mkdir(parents=True)
        (root / "etc/bigos/profile").write_text(profile + "\n")
        (root / "var/lib/bigos/apps").mkdir(parents=True)
        (root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
        (root / "etc/group").write_text("root:x:0:\n")
        (root / "etc/shadow").write_text("root:!::0:::::\n")
        (root / "etc/gshadow").write_text("root:!::\n")
        (root / "usr/bin").mkdir(parents=True, exist_ok=True)
        (root / "usr/bin/nologin").write_text("")
        install_manifest(root)
        sys_apps = root / "usr/share/applications"
        write_desktop(sys_apps / "org.gnome.Music.desktop", "Music", "gnome-music")
        write_desktop(sys_apps / "org.gnome.Console.desktop", "Console", "/usr/bin/kgx")
        write_desktop(sys_apps / "org.denialwm.Settings.desktop", "Settings", "/usr/lib/denial-apps/settings")
        write_desktop(sys_apps / "mpv.desktop", "mpv", "mpv %U")
        local_apps = root / "usr/local/share/applications"
        write_desktop(local_apps / "superscan.desktop", "Superscan", "superscan")
        return root

    def test_prod_shows_only_bundle_and_hides_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(Path(tmp), "prod")
            result = appdesktop.sync_desktop_entries(root)
            self.assertIn("org.gnome.Music.desktop", result["visible"])
            self.assertNotIn("org.gnome.Console.desktop", result["visible"])
            local = root / "usr/local/share/applications"
            music = (local / "org.gnome.Music.desktop").read_text()
            self.assertIn("Exec=/usr/local/bin/bigos-app-launch com.bigos.music", music)
            self.assertNotIn("NoDisplay=true", music)
            console = (local / "org.gnome.Console.desktop").read_text()
            self.assertIn("Exec=/usr/bin/kgx", console)
            self.assertIn("NoDisplay=true", console)
            settings = (local / "org.denialwm.Settings.desktop").read_text()
            self.assertIn("Exec=/usr/lib/denial-apps/settings", settings)
            self.assertIn("NoDisplay=true", settings)
            self.assertIn("NoDisplay=true", (local / "mpv.desktop").read_text())
            self.assertIn("NoDisplay=true", (local / "superscan.desktop").read_text())

    def test_dev_shows_bundle_and_terminal_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(Path(tmp), "dev")
            # Sync once as prod to leave a hidden terminal override behind.
            appdesktop.sync_desktop_entries(root, profile_name="prod")
            local = root / "usr/local/share/applications"
            self.assertTrue((local / "org.gnome.Console.desktop").exists())
            result = appdesktop.sync_desktop_entries(root, profile_name="dev")
            self.assertIn("org.gnome.Music.desktop", result["visible"])
            self.assertIn("org.gnome.Console.desktop", result["visible"])
            self.assertFalse((local / "org.gnome.Console.desktop").exists())
            self.assertTrue((root / "usr/share/applications/org.gnome.Console.desktop").exists())
            self.assertIn("NoDisplay=true", (local / "mpv.desktop").read_text())
            self.assertIn("NoDisplay=true", (local / "org.denialwm.Settings.desktop").read_text())

    def test_sync_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(Path(tmp), "dev")
            first = appdesktop.sync_desktop_entries(root)
            second = appdesktop.sync_desktop_entries(root)
            self.assertEqual(first, second)
            console_local = root / "usr/local/share/applications/org.gnome.Console.desktop"
            self.assertFalse(console_local.exists())
            settings = (root / "usr/local/share/applications/org.denialwm.Settings.desktop").read_text()
            self.assertEqual(settings.count("NoDisplay=true"), 1)

    def test_hide_text_preserves_desktop_actions(self):
        text = (
            "[Desktop Entry]\nType=Application\nName=X\nExec=x\n\n"
            "[Desktop Action new]\nName=New\nExec=x --new\n"
        )
        hidden = appdesktop.hide_desktop_text(text)
        self.assertIn("[Desktop Entry]\n", hidden)
        self.assertIn("NoDisplay=true\n", hidden)
        self.assertIn("[Desktop Action new]\nName=New\nExec=x --new\n", hidden)
        self.assertEqual(hidden.count("NoDisplay=true"), 1)


class AppPolicySourceTests(unittest.TestCase):
    def test_wrapper_service_build_and_docs(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-app-policy"
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        self.assertIn("python3 -m bigos.appdesktop", wrapper.read_text())
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "bigos/appdesktop.py")], check=True)
        unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-app-policy.service").read_text()
        self.assertIn("ExecStart=/usr/local/bin/bigos-app-policy sync", unit)
        self.assertIn("Before=greetd.service", unit)
        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("bigos-app-policy", build)
        self.assertIn("bigos-app-policy sync --root /", build)
        self.assertNotIn("make install-browser", build)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("appdesktop.py", dev)
        self.assertIn("bigos-app-policy.service", dev)
        docs = (ROOT / "docs/APP_POLICY.md").read_text()
        self.assertIn("signed sandboxed bigOS application bundles", docs)
        self.assertIn("org.gnome.Console.desktop", docs)

    def test_package_lists_remove_unsandboxed_user_apps(self):
        import sys
        sys.path.insert(0, str(ROOT / "installer"))
        try:
            from ztos_installer import build as zbuild
        finally:
            sys.path.pop(0)
        prod = zbuild.packages("starlte", "prod")
        dev = zbuild.packages("starlte", "dev")
        for name in ("gnome-calendar", "gnome-maps", "gnome-music",
                     "gnome-system-monitor", "gnome-terminal", "mpv"):
            self.assertNotIn(name, prod, name)
            self.assertNotIn(name, dev, name)
        self.assertNotIn("gnome-console", prod)
        self.assertIn("gnome-console", dev)
        self.assertIn("gtk4", prod)
        for asset_pkg in ("gnome-calculator", "gnome-clocks", "gnome-text-editor",
                          "gnome-weather", "loupe"):
            self.assertIn(asset_pkg, prod)


class AppFilesUserLevelCliTests(unittest.TestCase):
    def test_cli_adds_files_without_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            (root / "etc/bigos").mkdir(parents=True)
            (root / "usr/bin").mkdir(parents=True)
            (root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
            (root / "etc/group").write_text("root:x:0:\n")
            (root / "etc/shadow").write_text("root:!::0:::::\n")
            (root / "etc/gshadow").write_text("root:!::\n")
            (root / "usr/bin").mkdir(parents=True, exist_ok=True)
            (root / "usr/bin/nologin").write_text("")
            bundle = install_manifest(root)
            slot = root / "var/lib/bigos/app-files/com.bigos.music/music"
            slot.mkdir(parents=True, mode=0o755)
            sig = bundle / "manifest.json.minisig"
            sig.write_text("sig\n")
            keys = base / "keys"
            keys.mkdir()
            (keys / "trusted.pub").write_text("untrusted comment: test\nAAAAAAAA\n")
            fake = base / "minisign"
            fake.write_text("#!/bin/sh\ncase \"$*\" in *-Vm*) exit 0;; *) exit 9;; esac\n")
            fake.chmod(0o755)
            src = base / "track.ogg"
            src.write_bytes(b"OggS" + b"\x00" * 16)
            src.chmod(0o644)
            rc = appfiles.main([
                "add", "--root", str(root), "--pubkey-dir", str(keys),
                "--minisign", str(fake), "com.bigos.music", str(src),
            ])
            self.assertEqual(rc, 0)
            dest = root / "var/lib/bigos/app-files/com.bigos.music/music/track.ogg"
            self.assertTrue(dest.is_file())
            self.assertEqual(dest.stat().st_mode & 0o777, 0o444)
        self.assertNotIn("must run as root", (ROOT / "bigos/appfiles.py").read_text())


if __name__ == "__main__":
    unittest.main()
