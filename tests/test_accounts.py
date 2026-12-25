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

    def test_app_system_user_has_locked_passwd_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc").mkdir()
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/nologin").write_text("")
            (root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
            (root / "etc/group").write_text("root:x:0:\n")
            (root / "etc/shadow").write_text("root:!::0:::::\n")
            (root / "etc/gshadow").write_text("root:!::\n")
            uid = accounts.allocate_app_uid("com.example.app", root)
            name = accounts.ensure_app_user("com.example.app", uid, root)
            self.assertEqual(name, f"bigos-app-{uid}")
            passwd = (root / "etc/passwd").read_text()
            group = (root / "etc/group").read_text()
            shadow = (root / "etc/shadow").read_text()
            gshadow = (root / "etc/gshadow").read_text()
            self.assertIn(f"{name}:x:{uid}:{uid}:bigOS app com.example.app:", passwd)
            self.assertIn(f"{name}:x:{uid}:", group)
            self.assertIn(f"{name}:!:", shadow)
            self.assertIn(f"{name}:!::", gshadow)
            # Idempotent (repeat install does not duplicate entries), and a
            # missing gshadow line is repaired.
            (root / "etc/gshadow").write_text("root:!::\n")
            accounts.ensure_app_user("com.example.app", uid, root)
            self.assertEqual((root / "etc/passwd").read_text().count(name + ":"), 1)
            self.assertEqual((root / "etc/group").read_text().count(name + ":"), 1)
            self.assertEqual((root / "etc/gshadow").read_text().count(name + ":"), 1)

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
