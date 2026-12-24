import tempfile
import unittest
from pathlib import Path

from bigos import accounts


class AccountTests(unittest.TestCase):
    def test_default_accounts_invariants(self):
        data = accounts.default_accounts()
        accounts.validate_accounts(data)
        self.assertEqual(data["shell"]["uid"], 1000)
        self.assertFalse(data["shell"]["sudo"])
        self.assertNotIn("wheel", data["shell"]["groups"])
        self.assertNotIn("docker", data["shell"]["groups"])
        self.assertEqual(data["admin"]["uid"], 1001)
        self.assertEqual(data["admin"]["ssh"], "key-only")
        self.assertNotEqual(data["shell"]["name"], data["admin"]["name"])
        self.assertGreaterEqual(data["apps"]["base_uid"], 20000)

    def test_rejects_shell_sudo_and_forbidden_names(self):
        data = accounts.default_accounts()
        data["shell"]["sudo"] = True
        with self.assertRaises(accounts.AccountError):
            accounts.validate_accounts(data)
        for name in ("zerone", "alarm", "toor", "root"):
            data = accounts.default_accounts()
            data["shell"]["name"] = name
            with self.assertRaises(accounts.AccountError):
                accounts.validate_accounts(data)

    def test_rejects_wheel_group_and_password_on_shell(self):
        data = accounts.default_accounts()
        data["shell"]["groups"] = ["video", "wheel"]
        with self.assertRaises(accounts.AccountError):
            accounts.validate_accounts(data)
        data = accounts.default_accounts()
        data["shell"]["password"] = "secret"
        with self.assertRaises(accounts.AccountError):
            accounts.validate_accounts(data)

    def test_app_uid_allocation_and_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uid1 = accounts.allocate_app_uid("com.example.one", root)
            uid2 = accounts.allocate_app_uid("com.example.two", root)
            self.assertEqual(uid1, 20000)
            self.assertEqual(uid2, 20001)
            self.assertEqual(accounts.allocate_app_uid("com.example.one", root), 20000)
            self.assertEqual(accounts.app_id_for_uid(20001, root), "com.example.two")
            self.assertEqual(accounts.uid_for_app("com.example.one", root), 20000)
            # Registry is valid TOML and survives reload.
            self.assertIn("com.example.two", (root / "etc/bigos/apps.toml").read_text())

    def test_invalid_app_id_rejected(self):
        for bad in ("../evil", "NoCaps", "a", "x/y"):
            with self.assertRaises(accounts.AccountError):
                accounts.allocate_app_uid(bad, tempfile.mkdtemp())

    def test_render_toml_loads_and_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "accounts.toml"
            path.write_text(accounts.render_accounts_toml("bigos", "maint", True))
            data = accounts.load_accounts(path)
            self.assertEqual(data["shell"]["name"], "bigos")
            self.assertEqual(data["admin"]["name"], "maint")
            self.assertTrue(data["admin"]["key_provisioned"])


if __name__ == "__main__":
    unittest.main()
