import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bigos import accounts, appfiles, appctl, launcher, manifest, sandbox

ROOT = Path(__file__).resolve().parents[1]


def make_root(tmp: Path) -> Path:
    root = tmp / "root"
    (root / "etc").mkdir(parents=True)
    (root / "usr/bin").mkdir(parents=True)
    (root / "var/lib/bigos/apps").mkdir(parents=True)
    (root / "usr/bin/nologin").write_text("")
    (root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
    (root / "etc/group").write_text("root:x:0:\n")
    (root / "etc/shadow").write_text("root:!::0:::::\n")
    (root / "etc/gshadow").write_text("root:!::\n")
    return root


def install_test_manifest(root: Path, app_id="com.bigos.music", files=None, caps=None):
    bundle = root / "usr/lib/bigos/apps" / app_id
    bundle.mkdir(parents=True, exist_ok=True)
    obj = {
        "app_id": app_id,
        "version": "0.1.0",
        "entrypoint": "main.py",
        "capabilities": caps if caps is not None else ["display.window", "audio.playback"],
        "files": files if files is not None else [{
            "id": "music",
            "directory": "/music",
            "access": "read-only",
            "accept": ["audio/*", ".mp3", ".flac", ".ogg", ".opus", ".wav"],
        }],
    }
    (bundle / "main.py").write_text("#!/bin/sh\n")
    (bundle / "manifest.json").write_text(json.dumps(obj))
    accounts.allocate_app_uid(app_id, root)
    return bundle


def write_audio(path: Path, data=b"OggS" + b"\x00" * 32 + b"\x01vorbis") -> Path:
    path.write_bytes(data)
    path.chmod(0o644)
    return path


class FileSlotManifestTests(unittest.TestCase):
    def test_valid_slot_and_accept_rules(self):
        man = manifest.parse_manifest({
            "app_id": "com.bigos.music", "version": "1", "entrypoint": "run",
            "files": [{
                "id": "music", "directory": "/music", "access": "read-only",
                "accept": ["audio/*", ".mp3", "*.flac"],
            }],
        })
        self.assertEqual(len(man.files), 1)
        slot = man.files[0]
        self.assertEqual((slot.id, slot.directory, slot.access), ("music", "/music", "read-only"))
        self.assertTrue(slot.accepts("song.ogg", "audio/ogg"))
        self.assertTrue(slot.accepts("song.mp3", None))
        self.assertTrue(slot.accepts("song.flac", "application/octet-stream"))
        self.assertTrue(slot.accepts("song.opus", "audio/opus"))
        self.assertFalse(slot.accepts("notes.txt", "text/plain"))

    def test_invalid_slot_declarations_rejected(self):
        base = {
            "app_id": "com.bigos.music", "version": "1", "entrypoint": "run",
            "files": [{"id": "music", "directory": "/music",
                       "access": "read-only", "accept": ["audio/*"]}],
        }
        bads = [
            {"directory": "music"},
            {"directory": "/data/Music"},
            {"directory": "/usr/share/music"},
            {"directory": "/music/../evil"},
            {"directory": "/music/"},
            {"directory": "/"},
            {"id": "Bad ID"},
            {"access": "read-write"},
            {"accept": []},
            {"accept": "audio/*"},
            {"unknown": 1},
        ]
        for change in bads:
            obj = json.loads(json.dumps(base))
            obj["files"] = [{**obj["files"][0], **change}]
            with self.assertRaises(manifest.ManifestError, msg=str(change)):
                manifest.parse_manifest(obj)
        obj = json.loads(json.dumps(base))
        obj["files"] = [base["files"][0], dict(base["files"][0])]
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_manifest(obj)
        obj = json.loads(json.dumps(base))
        obj["files"] = [base["files"][0], {**base["files"][0], "id": "other"}]
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_manifest(obj)

    def test_sandbox_plan_mounts_slot_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            slot = root / "var/lib/bigos/app-files/com.bigos.music/music"
            slot.mkdir(parents=True)
            (slot / "song.ogg").write_bytes(b"OggS")
            man = manifest.parse_manifest({
                "app_id": "com.bigos.music", "version": "1", "entrypoint": "run",
                "capabilities": ["display.window", "audio.playback"],
                "files": [{"id": "music", "directory": "/music",
                           "access": "read-only", "accept": ["audio/*"]}],
            })
            plan = sandbox.plan_sandbox(
                man, app_uid=20000, root=root,
                bundle=root / "bundle", state=root / "state",
                app_runtime_dir="/run/bigos-app-com.bigos.music",
            )
            argv = plan.bwrap_argv()
            joined = " ".join(argv)
            self.assertIn(f"--ro-bind {slot} /music", joined)
            self.assertNotIn(f"--bind {slot} /music", joined)
            self.assertIn("--bind " + str(root / "state") + " /data", joined)
            # Missing host directory still exposes an empty /music directory.
            import shutil
            shutil.rmtree(slot)
            plan2 = sandbox.plan_sandbox(
                man, app_uid=20000, root=root,
                bundle=root / "bundle", state=root / "state",
                app_runtime_dir="/run/bigos-app-com.bigos.music",
            )
            self.assertIn("--dir /music", " ".join(plan2.bwrap_argv()))


class AppFilesTests(unittest.TestCase):
    def test_install_creates_slot_directory_and_preserves_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(Path(tmp))
            bundle = root / "bundle"
            (bundle / "share/applications").mkdir(parents=True)
            (bundle / "main.py").write_text("#!/bin/sh\n")
            (bundle / "manifest.json").write_text(json.dumps({
                "app_id": "com.bigos.music", "version": "1", "entrypoint": "main.py",
                "capabilities": ["display.window", "audio.playback"],
                "files": [{"id": "music", "directory": "/music",
                           "access": "read-only", "accept": ["audio/*"]}],
            }))
            with mock.patch("bigos.appctl.os.geteuid", return_value=0), \
                 mock.patch("bigos.appctl.os.chown"):
                result = appctl.install_bundle(bundle, None, root / "keys", root=root, verify=False)
            slot = root / "var/lib/bigos/app-files/com.bigos.music/music"
            self.assertTrue(slot.is_dir())
            self.assertEqual(result["app_id"], "com.bigos.music")
            dropin = (root / "etc/systemd/system/bigos-app@com.bigos.music.service.d/user.conf").read_text()
            self.assertIn("RuntimeDirectory=bigos-app-com.bigos.music", dropin)
            self.assertIn(
                "BindPaths=/run/user/1000/wayland-0:/run/bigos-app-com.bigos.music/wayland-0",
                dropin,
            )
            self.assertIn(
                "BindPaths=/run/user/1000/pipewire-0:/run/bigos-app-com.bigos.music/pipewire-0",
                dropin,
            )
            self.assertNotIn("bigos-dbus-proxy", dropin)
            keeper = slot / "keep.ogg"
            keeper.write_bytes(b"OggS")
            # The root-owner chmod 0555 bundle would be removable by real root;
            # the test runs unprivileged, so open it up before reinstalling.
            dest = root / "usr/lib/bigos/apps/com.bigos.music"
            for path in [dest, *dest.rglob("*")]:
                path.chmod(0o755 if path.is_dir() else 0o644)
            with mock.patch("bigos.appctl.os.geteuid", return_value=0), \
                 mock.patch("bigos.appctl.os.chown"):
                appctl.install_bundle(bundle, None, root / "keys", root=root, verify=False)
            self.assertEqual(keeper.read_bytes(), b"OggS")

    def test_add_copy_link_list_remove_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_root(base)
            install_test_manifest(root)
            slot_dir = root / "var/lib/bigos/app-files/com.bigos.music/music"
            src1 = write_audio(base / "one.ogg")
            src2 = write_audio(base / "two.flac", b"fLaC" + b"\x00" * 24)
            res = appfiles.add_files("com.bigos.music", [str(src1), str(src2)],
                                     root=root, verify=False)
            self.assertEqual(res["slot"], "music")
            self.assertEqual([f["name"] for f in res["files"]], ["one.ogg", "two.flac"])
            self.assertEqual(res["files"][0]["sandbox_path"], "/music/one.ogg")
            dst1 = slot_dir / "one.ogg"
            self.assertEqual(dst1.read_bytes(), src1.read_bytes())
            self.assertEqual(stat.S_IMODE(dst1.stat().st_mode), 0o444)
            self.assertEqual(dst1.stat().st_nlink, 1)

            # Unsupported content and symlinks fail before writing.
            txt = base / "notes.txt"
            txt.write_text("hello")
            with self.assertRaises(appfiles.FileImportError):
                appfiles.add_files("com.bigos.music", [str(txt)], root=root, verify=False)
            link = base / "alias.ogg"
            link.symlink_to(src1)
            with self.assertRaises(appfiles.FileImportError):
                appfiles.add_files("com.bigos.music", [str(link)], root=root, verify=False)
            self.assertFalse((slot_dir / "notes.txt").exists())

            # Collision requires replace, and replace overwrites atomically.
            alt = base / "one.ogg"
            alt.write_bytes(b"OggS" + b"new" * 8)
            with self.assertRaises(appfiles.FileImportError):
                appfiles.add_files("com.bigos.music", [str(alt)], root=root, verify=False)
            appfiles.add_files("com.bigos.music", [str(alt)], replace=True, root=root, verify=False)
            self.assertEqual((slot_dir / "one.ogg").read_bytes(), alt.read_bytes())
            self.assertEqual(stat.S_IMODE((slot_dir / "one.ogg").stat().st_mode), 0o444)

            # Hard-link mode shares the source inode and requires world-read.
            src3 = write_audio(base / "three.wav", b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 8)
            res_link = appfiles.add_files("com.bigos.music", [str(src3)], mode="link",
                                          root=root, verify=False)
            dst3 = slot_dir / "three.wav"
            self.assertEqual(res_link["files"][0]["mode"], "link")
            self.assertEqual(dst3.stat().st_ino, src3.stat().st_ino)
            self.assertGreaterEqual(dst3.stat().st_nlink, 2)
            private = write_audio(base / "private.ogg")
            private.chmod(0o600)
            with self.assertRaises(appfiles.FileImportError):
                appfiles.add_files("com.bigos.music", [str(private)], mode="link",
                                   root=root, verify=False)
            appfiles.add_files("com.bigos.music", [str(private)], mode="copy",
                               root=root, verify=False)
            self.assertEqual((slot_dir / "private.ogg").read_bytes(), private.read_bytes())

            listing = appfiles.list_files("com.bigos.music", root=root, verify=False)
            names = [f["name"] for f in listing["slots"][0]["files"]]
            self.assertEqual(names, ["one.ogg", "private.ogg", "three.wav", "two.flac"])
            removed = appfiles.remove_files("com.bigos.music", ["two.flac", "missing.ogg"],
                                            root=root, verify=False)
            self.assertEqual(removed["removed"], ["two.flac"])
            self.assertEqual(removed["missing"], ["missing.ogg"])


class AudioSandboxTests(unittest.TestCase):
    def test_launcher_uses_bound_private_pipewire_socket(self):
        from bigos import launcher
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_root(base)
            install_test_manifest(root)
            bundle = root / "usr/lib/bigos/apps/com.bigos.music"
            (bundle / "main.py").chmod(0o755)
            private = base / "run-app"
            private.mkdir()
            (private / "wayland-0").write_text("")
            (private / "pipewire-0").write_text("")
            with mock.patch.dict(os.environ, {"RUNTIME_DIRECTORY": str(private)}):
                man, plan, uid = launcher.plan_for_app("com.bigos.music", root=root, verify=False)
            self.assertEqual(uid, 20000)
            joined = " ".join(plan.bwrap_argv())
            self.assertIn(f"--bind {private}/wayland-0 /run/user/0/wayland-0", joined)
            self.assertIn(f"--bind {private}/pipewire-0 /run/pipewire/pipewire-0", joined)
            self.assertEqual(plan.env["PIPEWIRE_RUNTIME_DIR"], "/run/pipewire")

    def test_mpris_app_gets_systemd_proxy_socket_and_filtered_bus(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_root(base)
            install_test_manifest(root, caps=["display.window", "audio.playback", "media.player"])
            bundle = root / "usr/lib/bigos/apps/com.bigos.music"
            (bundle / "main.py").chmod(0o755)
            with mock.patch("bigos.appctl.os.geteuid", return_value=0), \
                 mock.patch("bigos.appctl.os.chown"):
                appctl.install_bundle(bundle, None, root / "keys", root=root, verify=False)
            dropin = (root / "etc/systemd/system/bigos-app@com.bigos.music.service.d/user.conf").read_text()
            self.assertIn("Requires=bigos-dbus-proxy@com.bigos.music.service", dropin)
            self.assertIn("After=bigos-dbus-proxy@com.bigos.music.service", dropin)
            self.assertIn(
                "BindPaths=/run/bigos-proxy-com.bigos.music/session.sock:"
                "/run/bigos-app-com.bigos.music/xdg-session.sock",
                dropin,
            )
            private = base / "run-app"
            private.mkdir()
            (private / "wayland-0").write_text("")
            (private / "pipewire-0").write_text("")
            (private / "xdg-session.sock").write_text("")
            with mock.patch.dict(os.environ, {"RUNTIME_DIRECTORY": str(private)}):
                _man, plan, _uid = launcher.plan_for_app("com.bigos.music", root=root, verify=False)
            self.assertTrue(plan.session_proxy_managed)
            self.assertIn("--own=org.mpris.MediaPlayer2.com.bigos.music", plan.session_proxy_argv)
            self.assertIn("DBUS_SESSION_BUS_ADDRESS", plan.env)
            joined = " ".join(plan.bwrap_argv())
            self.assertIn("--bind " + str(private / "xdg-session.sock") + " /run/bigos/bus", joined)


class AppFilesCliAndSourceTests(unittest.TestCase):
    def test_cli_files_exist_and_scripts_compile(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-app-files"
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        self.assertIn("python3 -m bigos.appfiles", wrapper.read_text())
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "bigos/appfiles.py")], check=True)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("appfiles.py", dev)
        self.assertIn("bigos-app-files", dev)
        docs = (ROOT / "docs/SANDBOX_FILES.md").read_text()
        for needle in ("files", "read-only", "bigos-app-files", "--mode link", "/music"):
            self.assertIn(needle, docs)


class MusicAppTests(unittest.TestCase):
    def test_music_manifest_and_bundle_metadata(self):
        obj = json.loads((ROOT / "apps/music/manifest.json").read_text())
        man = manifest.parse_manifest(obj, bundle_dir=ROOT / "apps/music")
        self.assertEqual(man.app_id, "com.bigos.music")
        self.assertEqual(man.wayland, True)
        self.assertEqual(man.pipewire, "playback")
        self.assertFalse(man.network)
        self.assertEqual(man.dbus_session_talk, ())
        self.assertEqual(man.own_names, ("org.mpris.MediaPlayer2.com.bigos.music",))
        self.assertEqual(len(man.files), 1)
        slot = man.files[0]
        self.assertEqual((slot.id, slot.directory, slot.access), ("music", "/music", "read-only"))
        self.assertTrue(slot.accepts("sample.flac", "audio/flac"))
        self.assertTrue(slot.accepts("sample.opus", "audio/opus"))
        self.assertFalse(slot.accepts("cover.jpg", "image/jpeg"))
        desktop = (ROOT / "apps/music/share/applications/org.gnome.Music.desktop").read_text()
        self.assertIn("Exec=/usr/local/bin/bigos-app-launch com.bigos.music", desktop)
        self.assertIn("Icon=com.bigos.music", desktop)
        self.assertTrue((ROOT / "apps/music/share/icons/hicolor/scalable/apps/com.bigos.music.svg").is_file())
        main = (ROOT / "apps/music/main.py").read_text()
        compile(main, str(ROOT / "apps/music/main.py"), "exec")
        self.assertIn("pipewiresink", main)
        self.assertIn("/music", main)
        build = ROOT / "scripts/dev/build-music-bundle.sh"
        self.assertTrue(build.stat().st_mode & 0o111)
        subprocess.run(["bash", "-n", str(build)], check=True)


if __name__ == "__main__":
    unittest.main()
