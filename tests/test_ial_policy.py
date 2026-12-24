import json
import tempfile
import unittest
from pathlib import Path

from bigos import accounts


def load_ial_policy():
    import sys
    ial_path = str(Path(__file__).resolve().parents[1] / "ial")
    if ial_path not in sys.path:
        sys.path.insert(0, ial_path)
    from ztos_ial.policy import PeerPolicy
    return PeerPolicy


class IalPeerPolicyTests(unittest.TestCase):
    def setUp(self):
        PeerPolicy = load_ial_policy()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        (root / "etc/bigos").mkdir(parents=True)
        (root / "etc/bigos/accounts.toml").write_text(accounts.render_accounts_toml())
        uid = accounts.allocate_app_uid("com.example.app", root)
        self.uid = uid
        appdir = root / "usr/lib/bigos/apps/com.example.app"
        appdir.mkdir(parents=True)
        (appdir / "manifest.json").write_text(json.dumps({
            "app_id": "com.example.app", "version": "1", "entrypoint": "run",
            "capabilities": ["ial.Power1.read", "ial.Display1.write"],
        }))
        self.Policy = PeerPolicy

    def tearDown(self):
        self.tmp.cleanup()

    def policy(self, require_cgroup=False):
        root = self.root
        return self.Policy(
            accounts=str(root / "etc/bigos/accounts.toml"),
            apps_registry=str(root / "etc/bigos/apps.toml"),
            apps_root=str(root / "usr/lib/bigos/apps"),
            user_conf=str(root / "etc/ztos/user.conf"),
            require_cgroup=require_cgroup,
        )

    def test_only_delegated_interface_and_direction_for_app(self):
        pol = self.policy()
        self.assertEqual(self.uid, 20000)
        self.assertTrue(pol.authorize(self.uid, "Power1", "Capacity", is_property=True))
        self.assertFalse(pol.authorize(self.uid, "Power1", "SetChargeLimit", is_property=False))
        self.assertTrue(pol.authorize(self.uid, "Display1", "SetBrightness", is_property=False))
        self.assertTrue(pol.authorize(self.uid, "Display1", "Brightness", is_property=True))
        # Undeclared interface denied
        self.assertFalse(pol.authorize(self.uid, "Modem1", "RadioPower", is_property=False))
        self.assertFalse(pol.authorize(self.uid, "Modem1", "State", is_property=True))

    def test_root_shell_trusted_and_unknown_denied(self):
        pol = self.policy()
        self.assertTrue(pol.authorize(0, "Modem1", "SendSms", is_property=False))
        self.assertTrue(pol.authorize(1000, "Modem1", "SendSms", is_property=False))
        self.assertFalse(pol.authorize(20001, "Power1", "Capacity", is_property=True))
        self.assertFalse(pol.authorize(1001, "Power1", "Capacity", is_property=True))
        self.assertFalse(pol.authorize(1500, "Power1", "Capacity", is_property=True))

    def test_cgroup_tag_required_for_app_when_enabled(self):
        pol = self.policy(require_cgroup=True)
        self.assertTrue(pol.authorize(self.uid, "Power1", "Capacity", is_property=True,
                                      cgroup="0::/system.slice/bigos-app@com.example.app.service"))
        self.assertFalse(pol.authorize(self.uid, "Power1", "Capacity", is_property=True,
                                       cgroup="0::/user.slice/user-1000.slice/session-1.scope"))
        self.assertFalse(pol.authorize(self.uid, "Power1", "Capacity", is_property=True, cgroup=None))

    def test_service_checks_are_wired_on_get_and_method(self):
        service_src = (Path(__file__).resolve().parents[1] / "ial/ztos_ial/service.py").read_text()
        self.assertIn("authorize_sender", service_src)
        self.assertIn("is_property=True", service_src)
        self.assertIn("is_property=False", service_src)
        self.assertIn("PermissionDenied", service_src)
        self.assertIn("self.policy = policy or PeerPolicy()", service_src)


if __name__ == "__main__":
    unittest.main()
