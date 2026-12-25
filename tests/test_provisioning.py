import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bigos import accounts, firstboot, profile
from installer.ztos_installer.build import Fail, Settings, floors_env


class FirstbootTests(unittest.TestCase):
    def test_requires_provisioning_until_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(firstboot.needs_provisioning(root))
            firstboot.write_marker(root)
            self.assertFalse(firstboot.needs_provisioning(root))
            self.assertTrue((root / "var/lib/bigos/provisioned").exists())

    def test_passcode_validation_rejects_weak(self):
        firstboot.validate_passcode("7391")
        firstboot.validate_passcode("correct-horse", "alnum")
        for bad in ("12", "abcd", "1111", "1234", "000000"):
            with self.assertRaises(firstboot.ProvisionError):
                firstboot.validate_passcode(bad)
        with self.assertRaises(firstboot.ProvisionError):
            firstboot.validate_passcode("toor", "alnum")

    def test_provision_sends_secret_on_stdin_and_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def runner(cmd, input=None, capture_output=None, check=False):
                calls.append((cmd, input))
                return SimpleNamespace(returncode=0, stderr=b"")

            firstboot.provision("7391", "pin", root=root, runner=runner)
            self.assertEqual(calls[0][0], ["/usr/local/sbin/zrn-passcode", "set", "pin"])
            self.assertEqual(calls[0][1], b"7391\n")
            self.assertNotIn("7391", " ".join(calls[0][0]))
            self.assertTrue((root / "var/lib/bigos/provisioned").exists())

    def test_provision_failure_does_not_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = lambda *a, **k: SimpleNamespace(returncode=1, stderr=b"denied")
            with self.assertRaises(firstboot.ProvisionError):
                firstboot.provision("7391", root=root, runner=runner)
            self.assertTrue(firstboot.needs_provisioning(root))

    def test_prompt_consumes_seed_as_kind_and_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/bigos").mkdir(parents=True)
            (root / "etc/bigos/profile").write_text("dev\n")
            seed = root / "etc/bigos/firstboot.seed"
            seed.write_text("pin:7391\n")
            seed.chmod(0o600)
            with mock.patch.object(firstboot, "provision") as prov:
                firstboot.prompt_and_provision(root)
            prov.assert_called_once_with("7391", "pin", root=root, consume_seed=True)

    def test_prompt_uses_touch_pinpad_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen = []
            with mock.patch.object(firstboot, "_touch_pinpad", return_value="7391"), \
                 mock.patch.object(firstboot, "provision",
                                   side_effect=lambda p, kind="pin", root="/", **k: seen.append((p, kind, root))):
                firstboot.prompt_and_provision(root)
            self.assertEqual(seen, [("7391", "pin", root)])

    def test_touch_pinpad_falls_back_without_hardware(self):
        with mock.patch.object(firstboot.os.path, "exists", return_value=False):
            self.assertIsNone(firstboot._touch_pinpad())

    def test_prompt_reads_from_selected_console(self):
        import pty
        master, slave = pty.openpty()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                seen = []
                with mock.patch.object(
                    firstboot, "provision",
                    side_effect=lambda p, kind="pin", root="/", **k: seen.append((p, kind, root)),
                ):
                    os.write(master, b"7391\n7391\n")
                    firstboot.prompt_and_provision(root, tty=os.ttyname(slave))
                self.assertEqual(seen, [("7391", "pin", root)])
        finally:
            os.close(master)
            os.close(slave)

    def test_seed_only_allowed_in_dev_profile(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                os.environ, {"BIGOS_PROFILE": "prod"}, clear=False):
            root = Path(tmp)
            seed = root / "etc/bigos/firstboot.seed"
            seed.parent.mkdir(parents=True)
            seed.write_text("pin:7391\n")
            seed.chmod(0o600)
            with self.assertRaises(firstboot.ProvisionError):
                firstboot.read_seed(root)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                os.environ, {"BIGOS_PROFILE": "dev"}, clear=False):
            root = Path(tmp)
            seed = root / "etc/bigos/firstboot.seed"
            seed.parent.mkdir(parents=True)
            seed.write_text("pin:7391\n")
            seed.chmod(0o600)
            self.assertEqual(firstboot.read_seed(root), ("pin", "7391"))
            calls = []
            runner = lambda cmd, input=None, **k: (calls.append(input), SimpleNamespace(returncode=0, stderr=b""))[1]
            firstboot.provision("7391", root=root, runner=runner, consume_seed=True)
            self.assertFalse(seed.exists())


class SettingsTests(unittest.TestCase):
    def test_defaults_have_no_credentials(self):
        s = Settings()
        self.assertEqual(s.profile, "prod")
        self.assertEqual(s.user, "bigos")
        self.assertIsNone(s.password)
        self.assertEqual(s.admin_user, "admin")
        s.validate()

    def test_rejects_default_and_weak_credentials(self):
        for user in ("zerone", "alarm", "root", "toor"):
            with self.assertRaises(Fail):
                Settings(user=user).validate()
        with self.assertRaises(Fail):
            Settings(profile="prod", password="something-long").validate()
        with self.assertRaises(Fail):
            Settings(profile="dev", password="toor").validate()
        with self.assertRaises(Fail):
            Settings(profile="dev", password="short").validate()
        Settings(profile="dev", password="a-strong-dev-password").validate()

    def test_admin_key_validation(self):
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample admin@host"
        Settings(profile="dev", admin_key=key).validate()
        with self.assertRaises(Fail):
            Settings(profile="dev", admin_key="-----BEGIN OPENSSH PRIVATE KEY-----").validate()
        with self.assertRaises(Fail):
            Settings(profile="dev", admin_key="not-a-key").validate()

    def test_profile_and_seed_gates(self):
        with self.assertRaises(Fail):
            Settings(profile="nope").validate()
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "seed"
            seed.write_text("pin:7391")
            with self.assertRaises(Fail):
                Settings(profile="prod", firstboot_seed=str(seed)).validate()
            Settings(profile="dev", firstboot_seed=str(seed)).validate()

    def test_floors_env_lists_cve_floor_packages(self):
        env = floors_env()
        for name in ("xdg-dbus-proxy", "xdg-desktop-portal", "pipewire", "wlroots0.20"):
            self.assertIn(name, env)
        self.assertIn("xdg-dbus-proxy 0.1.9", env)
        self.assertIn("pipewire 1.6.6", env)


if __name__ == "__main__":
    unittest.main()
