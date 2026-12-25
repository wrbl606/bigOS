import hashlib
import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bigos import accounts, appctl, manifest as app_manifest, sandbox, updater, updater_daemon


def _fake_minisign(path: Path, rc: int = 0) -> Path:
    path.write_text("#!/bin/sh\n"
                    "case \"$*\" in *-Vm*) ;; *) exit 9;; esac\n"
                    f"exit {rc}\n")
    path.chmod(0o755)
    return path


class UpdaterTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.keys = self.root / "keys"
        self.keys.mkdir()
        (self.keys / "update.pub").write_text("untrusted comment: test\nAAAA\n")
        self.good_sign = _fake_minisign(self.root / "minisign-good", 0)
        self.bad_sign = _fake_minisign(self.root / "minisign-bad", 1)
        self.version_file = self.root / "version"
        self.version_file.write_text("0.2.3-BETA-1.3\n")
        self.state_dir = self.root / "state"
        self.staged_dir = self.state_dir / "staged"
        self.log_file = self.root / "update.log"

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, manifest_url: str, *, minisign: Path | None = None,
               target: str = "samsung-starlte", version: str = "0.2.3-BETA-1.3",
               boot_device: str = "") -> updater.UpdateConfig:
        return updater.UpdateConfig(
            root=str(self.root),
            channel_url=manifest_url,
            target=target,
            pubkey_dir=str(self.keys),
            current_version=version,
            state_dir=str(self.state_dir),
            staging_dir=str(self.staged_dir),
            log_file=str(self.log_file),
            version_file=str(self.version_file),
            boot_device=boot_device,
            pacman="pacman",
            minisign=str(minisign or self.good_sign),
        )

    def make_channel(self, *, version="0.2.4", target="samsung-starlte",
                     artifacts=None, notes="Signed release", reboot_required=False,
                     min_version="0.2.0", sign_rc=0):
        channel = self.root / "channel"
        channel.mkdir(exist_ok=True)
        arts = artifacts or []
        manifest = {
            "schema": 1,
            "target": target,
            "channel": "stable",
            "version": version,
            "min_version": min_version,
            "notes": notes,
            "created_at": "2026-12-25T10:00:00Z",
            "reboot_required": reboot_required,
            "artifacts": arts,
        }
        path = channel / "manifest.json"
        path.write_text(json.dumps(manifest))
        (channel / "manifest.json.minisig").write_text("signature")
        return path.as_uri()

    def add_artifact(self, name="bigos-demo-0.2.4-1-aarch64.pkg.tar.zst",
                     content=b"package-bytes", kind="package", **over):
        channel = self.root / "channel"
        channel.mkdir(exist_ok=True)
        (channel / name).write_bytes(content)
        art = {
            "kind": kind,
            "name": name,
            "url": name,
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content),
            "filename": name,
        }
        art.update(over)
        return art


class ManifestTests(UpdaterTestBase):
    def test_parse_release_valid_and_rejections(self):
        art = {"kind": "package", "name": "pkg", "url": "pkg.pkg.tar.zst",
               "sha256": "a" * 64, "size": 10,
               "filename": "pkg-1-1-aarch64.pkg.tar.zst"}
        obj = {"schema": 1, "target": "samsung-starlte", "channel": "stable",
               "version": "0.2.4", "notes": "n", "artifacts": [art]}
        release = updater.parse_release(obj, target="samsung-starlte")
        self.assertEqual(release.version, "0.2.4")
        self.assertEqual(release.artifacts[0].kind, "package")
        bad_cases = [
            {**obj, "schema": 2},
            {**obj, "target": "qemu-virt"},
            {**obj, "version": "../evil"},
            {**obj, "artifacts": [{**art, "kind": "script"}]},
            {**obj, "artifacts": [{**art, "name": "../evil"}]},
            {**obj, "artifacts": [{**art, "sha256": "xyz"}]},
            {**obj, "artifacts": [{**art, "size": 0}]},
            {**obj, "artifacts": [{**art, "filename": "x.sh"}]},
            {**obj, "artifacts": [{**art, "name": "boot", "kind": "boot",
                                   "filename": "boot.bin"}]},
            {**obj, "artifacts": [art, art]},
        ]
        for bad in bad_cases:
            with self.assertRaises(updater.ManifestError, msg=str(bad)):
                updater.parse_release(bad, target="samsung-starlte")

    def test_wrong_target_rejected_by_parse(self):
        obj = {"schema": 1, "target": "qemu-virt", "version": "0.2.4"}
        with self.assertRaises(updater.ManifestError):
            updater.parse_release(obj, target="samsung-starlte")


class EngineTests(UpdaterTestBase):
    def test_check_available_then_download_and_apply_package(self):
        art = self.add_artifact(content=b"hello-package")
        url = self.make_channel(version="0.2.4", artifacts=[art], reboot_required=True)
        engine = updater.UpdateEngine(self.config(url))
        status = engine.status()
        self.assertEqual(status["phase"], "idle")
        status = engine.check()
        self.assertEqual(status["phase"], "update_available")
        self.assertFalse(status["busy"])
        self.assertEqual(status["channel"], "stable")
        self.assertEqual(status["available"]["version"], "0.2.4")
        self.assertEqual(status["available"]["notes"], "Signed release")
        self.assertIsNotNone(status["last_checked"])
        status = engine.download()
        self.assertEqual(status["phase"], "staged")
        self.assertFalse(status["busy"])
        self.assertEqual(status["progress"], 1.0)
        self.assertEqual(status["staged"]["version"], "0.2.4")
        staged = self.staged_dir / "0.2.4" / art["filename"]
        self.assertEqual(staged.read_bytes(), b"hello-package")
        calls = []

        def runner(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return SimpleNamespace(returncode=0, stdout="installed", stderr="")

        engine.runner = runner
        status = engine.apply()
        self.assertEqual(status["phase"], "installed")
        self.assertEqual(status["current_version"], "0.2.4")
        self.assertEqual(status["installed_version"], "0.2.4")
        self.assertTrue(status["reboot_required"])
        self.assertEqual(self.version_file.read_text().strip(), "0.2.4")
        self.assertEqual(calls[0][0][0], "pacman")
        self.assertIn("-U", calls[0][0])
        self.assertIn(str(staged), calls[0][0])
        self.assertFalse(staged.exists())

    def test_tampered_download_hash_fails_closed(self):
        art = self.add_artifact(content=b"good")
        url = self.make_channel(version="0.2.4", artifacts=[art])
        (self.root / "channel" / art["name"]).write_bytes(b"evil")
        engine = updater.UpdateEngine(self.config(url))
        engine.check()
        status = engine.download()
        self.assertEqual(status["phase"], "error")
        self.assertIn("sha256 mismatch", status["error"])
        self.assertFalse((self.staged_dir / "0.2.4" / art["filename"]).exists())

    def test_bad_signature_wrong_target_and_older_release_fail(self):
        url = self.make_channel(version="0.2.4")
        engine = updater.UpdateEngine(self.config(url, minisign=self.bad_sign))
        status = engine.check()
        self.assertEqual(status["phase"], "error")
        self.assertIn("signature", status["error"].lower())

        url_wrong = self.make_channel(version="0.2.4", target="qemu-virt")
        engine = updater.UpdateEngine(self.config(url_wrong))
        status = engine.check()
        self.assertEqual(status["phase"], "error")
        self.assertIn("target", status["error"])

        url_old = self.make_channel(version="0.2.2")
        engine = updater.UpdateEngine(self.config(url_old))
        status = engine.check()
        self.assertEqual(status["phase"], "error")
        self.assertIn("downgrade", status["error"])

    def test_same_version_is_up_to_date_and_min_version_enforced(self):
        url = self.make_channel(version="0.2.3-BETA-1.3")
        engine = updater.UpdateEngine(self.config(url))
        status = engine.check()
        self.assertEqual(status["phase"], "up_to_date")
        self.assertIsNone(status["available"])

        url_min = self.make_channel(version="0.2.4", min_version="0.2.9")
        engine = updater.UpdateEngine(self.config(url_min))
        status = engine.check()
        self.assertEqual(status["phase"], "error")
        self.assertIn("requires at least", status["error"])

    def test_apply_package_failure_keeps_version_and_stage(self):
        art = self.add_artifact(content=b"pkg")
        url = self.make_channel(version="0.2.4", artifacts=[art])
        engine = updater.UpdateEngine(self.config(url))
        engine.check()
        engine.download()
        engine.runner = lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="boom")
        status = engine.apply()
        self.assertEqual(status["phase"], "error")
        self.assertIn("package installation failed", status["error"])
        self.assertEqual(self.version_file.read_text().strip(), "0.2.3-BETA-1.3")
        self.assertTrue((self.staged_dir / "0.2.4" / art["filename"]).exists())

    def test_boot_artifact_requires_device_and_writes_when_configured(self):
        boot = self.add_artifact(name="boot.img", content=b"BOOTIMAGE", kind="boot")
        url = self.make_channel(version="0.2.4", artifacts=[boot])
        engine = updater.UpdateEngine(self.config(url))
        engine.check()
        engine.download()
        status = engine.apply()
        self.assertEqual(status["phase"], "error")
        self.assertIn("boot_device", status["error"])

        device = self.root / "boot-partition"
        device.write_bytes(b"\0" * 16)
        engine2 = updater.UpdateEngine(self.config(url, boot_device=str(device)))
        engine2.check()
        engine2.download()
        status = engine2.apply()
        self.assertEqual(status["phase"], "installed")
        self.assertTrue(status["reboot_required"])
        self.assertEqual(device.read_bytes()[:9], b"BOOTIMAGE")

    def test_state_persists_and_interrupted_phase_is_recovered(self):
        url = self.make_channel(version="0.2.4")
        engine = updater.UpdateEngine(self.config(url))
        engine.check()
        engine2 = updater.UpdateEngine(self.config(url))
        self.assertEqual(engine2.status()["phase"], "update_available")
        state = json.loads((self.state_dir / "state.json").read_text())
        state["phase"] = "downloading"
        (self.state_dir / "state.json").write_text(json.dumps(state))
        engine3 = updater.UpdateEngine(self.config(url))
        self.assertEqual(engine3.status()["phase"], "error")
        self.assertIn("interrupted", engine3.status()["error"])

    def test_unconfigured_channel_is_reported(self):
        engine = updater.UpdateEngine(self.config(""))
        self.assertEqual(engine.status()["phase"], "not_configured")
        status = engine.check()
        self.assertEqual(status["phase"], "not_configured")
        self.assertIn("No update channel", status["message"])


class AppBundleInstallTests(UpdaterTestBase):
    def test_install_preserves_exec_bits_and_writes_metadata_and_dropin(self):
        (self.root / "etc").mkdir()
        (self.root / "usr/bin").mkdir(parents=True)
        (self.root / "usr/bin/nologin").write_text("")
        (self.root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
        (self.root / "etc/group").write_text("root:x:0:\n")
        (self.root / "etc/shadow").write_text("root:!::0:::::\n")
        bundle = self.root / "bundle"
        (bundle / "share/applications").mkdir(parents=True)
        (bundle / "share/icons/hicolor/scalable/apps").mkdir(parents=True)
        (bundle / "runner").write_text("#!/bin/sh\n")
        (bundle / "runner").chmod(0o755)
        (bundle / "manifest.json").write_text(json.dumps({
            "app_id": "com.example.updates", "version": "1", "entrypoint": "runner",
            "capabilities": ["display.window", "updates.control"],
        }))
        (bundle / "share/applications/com.example.updates.desktop").write_text(
            "[Desktop Entry]\nName=Updates\nExec=/usr/local/bin/bigos-app-launch com.example.updates\n")
        (bundle / "share/icons/hicolor/scalable/apps/com.example.updates.svg").write_text("<svg/>")
        with mock.patch("bigos.appctl.os.geteuid", return_value=0), \
             mock.patch("bigos.appctl.os.chown"):
            result = appctl.install_bundle(bundle, None, self.keys, root=self.root, verify=False)
        self.assertEqual(result["uid"], 20000)
        dest = self.root / "usr/lib/bigos/apps/com.example.updates"
        self.assertTrue((dest / "runner").stat().st_mode & 0o111)
        self.assertFalse((dest / "manifest.json").stat().st_mode & 0o111)
        self.assertTrue((self.root / "usr/local/share/applications/com.example.updates.desktop").exists())
        self.assertTrue((self.root / "usr/local/share/icons/hicolor/scalable/apps/com.example.updates.svg").exists())
        dropin = (self.root / "etc/systemd/system/bigos-app@com.example.updates.service.d/user.conf").read_text()
        self.assertIn("User=20000", dropin)
        self.assertIn("RuntimeDirectory=bigos-app-com.example.updates", dropin)
        self.assertIn("BindPaths=/run/user/1000/wayland-0:/run/bigos-app-com.example.updates/wayland-0", dropin)
        self.assertIn("bigos-app-20000:x:20000:20000:bigOS app com.example.updates:",
                      (self.root / "etc/passwd").read_text())


class AuthAndProtocolTests(UpdaterTestBase):
    def _install_manifest(self, app_id, caps):
        path = self.root / f"usr/lib/bigos/apps/{app_id}/manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "app_id": app_id, "version": "1", "entrypoint": "run",
            "capabilities": caps,
        }))

    def test_peer_authorization_uses_installed_capability(self):
        self.assertEqual(updater.authorize_peer(0, self.root)["role"], "root")
        uid = accounts.allocate_app_uid("com.bigos.updates", self.root)
        self._install_manifest("com.bigos.updates", ["display.window", "updates.control"])
        auth = updater.authorize_peer(uid, self.root)
        self.assertEqual(auth["role"], "app")
        self.assertEqual(auth["app_id"], "com.bigos.updates")
        self.assertIsNone(updater.authorize_peer(65000, self.root))
        other = accounts.allocate_app_uid("com.example.no", self.root)
        self._install_manifest("com.example.no", ["display.window"])
        self.assertIsNone(updater.authorize_peer(other, self.root))

    def test_manifest_capability_and_sandbox_mount(self):
        man = app_manifest.parse_manifest({
            "app_id": "com.example.updates", "version": "1", "entrypoint": "run",
            "capabilities": ["display.window", "updates.control"],
        })
        self.assertTrue(man.updates_control)
        plan = sandbox.plan_sandbox(
            man, app_uid=20000, bundle="/usr/lib/bigos/apps/com.example.updates",
            state="/var/lib/bigos/apps/com.example.updates",
            app_runtime_dir="/run/bigos-app-com.example.updates",
        )
        argv = " ".join(plan.bwrap_argv())
        self.assertIn("--bind-try /run/bigos-updates /run/bigos-updates", argv)
        self.assertIn("--setenv BIGOS_UPDATER_SOCKET /run/bigos-updates/updates.sock", argv)
        self.assertNotIn("--share-net", argv)
        self.assertNotIn("/home", argv)
        self.assertFalse(plan.session_proxy_argv)
        # A capability that needs the session bus gets its proxy socket in the
        # private per-app runtime directory, not the shell's.
        portal = app_manifest.parse_manifest({
            "app_id": "com.example.updates", "version": "1", "entrypoint": "run",
            "capabilities": ["display.window", "portal.filechooser", "updates.control"],
        })
        plan2 = sandbox.plan_sandbox(
            portal, app_uid=20000, bundle="/usr/lib/bigos/apps/com.example.updates",
            state="/var/lib/bigos/apps/com.example.updates",
            app_runtime_dir="/run/bigos-app-com.example.updates",
        )
        self.assertIn("/run/bigos-app-com.example.updates/xdg-session.sock",
                      " ".join(plan2.session_proxy_argv))

    def test_socket_protocol_auth_and_errors(self):
        url = self.make_channel(version="0.2.4")
        engine = updater.UpdateEngine(self.config(url))
        daemon = updater_daemon.UpdaterDaemon(str(self.root / "updates.sock"), engine=engine, root=self.root)
        a, b = socket.socketpair()
        try:
            b.sendall(b'{"protocol":1,"cmd":"hello"}\n')
            b.shutdown(socket.SHUT_WR)
            daemon.handle_conn(a, 0)
            data = b.recv(65536).decode()
            self.assertIn('"role":"root"', data)
            self.assertIn('"protocol":1', data)
        finally:
            a.close(); b.close()
        a, b = socket.socketpair()
        try:
            b.sendall(b'{"cmd":"status"}\n')
            b.shutdown(socket.SHUT_WR)
            daemon.handle_conn(a, 65000)
            data = b.recv(4096).decode()
            self.assertIn('"error":"denied"', data)
        finally:
            a.close(); b.close()
        a, b = socket.socketpair()
        try:
            b.sendall(b'not-json\n{"cmd":"status"}\n')
            b.shutdown(socket.SHUT_WR)
            daemon.handle_conn(a, 0)
            data = b.recv(65536).decode()
            lines = [json.loads(x) for x in data.splitlines() if x.strip()]
            self.assertEqual(lines[0]["error"], "bad-json")
            self.assertTrue(lines[1]["ok"])
        finally:
            a.close(); b.close()


if __name__ == "__main__":
    unittest.main()
