import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from bigos import accounts, manifest, sandbox
from bigos import seccomp


def write_fake_minisign(path: Path, rc: int = 0) -> None:
    path.write_text("#!/bin/sh\n"
                    "case \"$*\" in *-Vm*) ;; *) exit 9;; esac\n"
                    f"exit {rc}\n")
    path.chmod(0o755)


class ManifestTests(unittest.TestCase):
    def _manifest(self, tmp: Path, caps=None, **over):
        bundle = tmp / "bundle"
        bundle.mkdir(exist_ok=True)
        (bundle / "run").write_text("#!/bin/sh\n")
        obj = {
            "app_id": "com.example.player",
            "version": "1.0.0",
            "entrypoint": "run",
            "bundle": ".",
            "capabilities": caps if caps is not None else ["display.window", "audio.playback"],
        }
        obj.update(over)
        return obj, bundle

    def test_valid_manifest_and_capability_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            obj, bundle = self._manifest(Path(tmp), [
                "display.window", "audio.playback", "portal.filechooser",
                "ial.Power1.read", "media.player",
            ])
            man = manifest.parse_manifest(obj, bundle)
            self.assertTrue(man.wayland)
            self.assertEqual(man.pipewire, "playback")
            self.assertFalse(man.network)
            self.assertIn("org.freedesktop.portal.Desktop", man.dbus_session_talk)
            self.assertEqual(man.dbus_system_talk, ("org.ztos.ial",))
            self.assertEqual(man.own_names, ("org.mpris.MediaPlayer2.com.example.player",))
            self.assertEqual(man.ial_permissions(), {"Power1": {"read"}})

    def test_rejects_raw_dbus_switches_and_unknown_caps(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for bad in ("--talk=org.freedesktop.systemd1", "org.freedesktop.systemd1", "raw:call"):
                obj, bundle = self._manifest(p, [bad])
                with self.assertRaises(manifest.ManifestError):
                    manifest.parse_manifest(obj, bundle)
            obj, bundle = self._manifest(p, ["display.window"], entrypoint="../escape")
            with self.assertRaises(manifest.ManifestError):
                manifest.parse_manifest(obj, bundle)
            obj, bundle = self._manifest(p, ["display.window"], capabilities="display.window")
            with self.assertRaises(manifest.ManifestError):
                manifest.parse_manifest(obj, bundle)

    def test_capability_map_never_exposes_forbidden_system_bus(self):
        for cap, mapping in manifest.CAPABILITIES.items():
            for name in mapping.get("session_talk", []) + mapping.get("system_talk", []):
                self.assertNotIn(name, manifest.FORBIDDEN_BUS_NAMES, cap)

    def test_signature_required_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            obj, bundle = self._manifest(p)
            mp = bundle / "manifest.json"
            mp.write_text(json.dumps(obj))
            keys = p / "keys"
            keys.mkdir()
            (keys / "trusted.pub").write_text("untrusted comment: test\nAAAAAAAA\n")
            fake = p / "minisign"
            write_fake_minisign(fake, 0)
            # missing signature fails closed
            with self.assertRaises(manifest.SignatureError):
                manifest.verify_signature(mp, keys, minisign=str(fake))
            (bundle / "manifest.json.minisig").write_text("sig")
            self.assertEqual(manifest.verify_signature(mp, keys, minisign=str(fake)), keys / "trusted.pub")
            bad = p / "bad-minisign"
            write_fake_minisign(bad, 1)
            with self.assertRaises(manifest.SignatureError):
                manifest.verify_signature(mp, keys, minisign=str(bad))
            # No key dir -> fail closed
            empty = p / "empty-keys"
            empty.mkdir()
            with self.assertRaises(manifest.SignatureError):
                manifest.verify_signature(mp, empty, minisign=str(fake))
            # Missing verifier -> fail closed
            with self.assertRaises(manifest.SignatureError):
                manifest.verify_signature(mp, keys, minisign="/nonexistent/minisign")


class SandboxTests(unittest.TestCase):
    def _plan(self, caps, uid=20000, **kwargs):
        man = manifest.parse_manifest({
            "app_id": "com.example.app", "version": "1", "entrypoint": "run",
            "capabilities": caps,
        })
        return sandbox.plan_sandbox(man, app_uid=uid, bundle="/usr/lib/bigos/apps/com.example.app",
                                    state="/var/lib/bigos/apps/com.example.app", **kwargs)

    def test_mandatory_bwrap_flags_and_isolation(self):
        plan = self._plan(["display.window"])
        argv = plan.bwrap_argv(7)
        joined = " ".join(argv)
        for flag in ("--unshare-all", "--cap-drop ALL", "--disable-userns", "--die-with-parent",
                     "--new-session", "--clearenv", "--ro-bind /usr /usr",
                     "--ro-bind /usr/lib/bigos/apps/com.example.app /app",
                     "--bind /var/lib/bigos/apps/com.example.app /data",
                     "--tmpfs /tmp", "--proc /proc", "--dev /dev"):
            self.assertIn(flag, joined)
        # No host home, no session control socket, no PulseAudio compat socket.
        self.assertNotIn("/home", joined)
        self.assertNotIn("bigos-session.ctl", joined)
        self.assertNotIn("denial/control.sock", joined)
        self.assertNotIn("pulse/native", joined)
        self.assertNotIn("PULSE_SERVER", plan.env)
        self.assertNotIn("DISPLAY", plan.env)
        self.assertNotIn("--share-net", argv)
        self.assertEqual(argv[argv.index("--seccomp") + 1], "7")
        self.assertEqual(plan.security_context, "bigos-app:com.example.app")
        # seccomp filter is mandatory and blocks keyrings/userns.
        self.assertGreater(len(plan.seccomp_bytes), 0)

    def test_network_audio_and_portals_require_capabilities(self):
        plan = self._plan(["network.client"])
        self.assertIn("--share-net", plan.bwrap_argv())
        self.assertNotIn("PIPEWIRE_RUNTIME_DIR", plan.env)
        self.assertFalse(plan.session_proxy_argv)
        plan = self._plan(["audio.playback"])
        self.assertIn("PIPEWIRE_RUNTIME_DIR", plan.env)
        joined = " ".join(plan.bwrap_argv())
        self.assertIn("/run/pipewire/pipewire-0", joined)
        self.assertNotIn("pulse", joined)
        plan = self._plan(["portal.filechooser", "ial.Power1.read"])
        self.assertIn("xdg-dbus-proxy", plan.session_proxy_argv[0])
        self.assertIn("--filter", plan.session_proxy_argv)
        self.assertIn("--talk=org.freedesktop.portal.Desktop", plan.session_proxy_argv)
        self.assertNotIn("--talk=org.freedesktop.systemd1", plan.session_proxy_argv)
        self.assertIn("--talk=org.ztos.ial", plan.system_proxy_argv)
        self.assertIn("DBUS_SESSION_BUS_ADDRESS", plan.env)
        self.assertIn("DBUS_SYSTEM_BUS_ADDRESS", plan.env)

    def test_only_dedicated_app_uids(self):
        for bad_uid in (0, 1000, 1001, 19999):
            with self.assertRaises(ValueError):
                self._plan([], uid=bad_uid)

    def test_runtime_socket_device_quirks_and_private_proxy_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            quirks = root / "vendor/ztos/graphics-quirks.env"
            quirks.parent.mkdir(parents=True)
            quirks.write_text("PAN_MAX_AFBC_PACKING_RATIO=0\nBIGOS_FLUTTER_IMPELLER=0\n"
                              "BIGOS_FLUTTER_BUFFER_SCALE=2\n"
                              "BIGOS_FLUTTER_SEPARATE_UI_THREAD=1\n"
                              "HOME=/evil\nBAD KEY=1\n")
            man = manifest.parse_manifest({
                "app_id": "com.example.updates", "version": "1", "entrypoint": "run",
                "capabilities": ["display.window", "updates.control", "portal.filechooser"],
            })
            plan = sandbox.plan_sandbox(
                man, app_uid=20000, bundle="/usr/lib/bigos/apps/com.example.updates",
                state="/var/lib/bigos/apps/com.example.updates", root=root,
                app_runtime_dir="/run/bigos-app-com.example.updates",
            )
            argv = plan.bwrap_argv()
            joined = " ".join(argv)
            self.assertIn("--unshare-user", argv)
            self.assertIn("--dev-bind-try /dev/dri /dev/dri", joined)
            self.assertIn("--ro-bind /sys /sys", joined)
            self.assertIn("--tmpfs /dev/shm", joined)
            self.assertIn("--bind-try /run/bigos-updates /run/bigos-updates", joined)
            self.assertEqual(plan.env["PAN_MAX_AFBC_PACKING_RATIO"], "0")
            self.assertEqual(plan.env["BIGOS_FLUTTER_IMPELLER"], "0")
            self.assertEqual(plan.env["BIGOS_FLUTTER_BUFFER_SCALE"], "2")
            self.assertEqual(plan.env["BIGOS_FLUTTER_SEPARATE_UI_THREAD"], "1")
            self.assertEqual(plan.env["HOME"], "/data")
            self.assertNotIn("BAD KEY", plan.env)
            self.assertEqual(plan.env["BIGOS_UPDATER_SOCKET"],
                             "/run/bigos-updates/updates.sock")
            self.assertIn("/run/bigos-app-com.example.updates/xdg-session.sock",
                          " ".join(plan.session_proxy_argv))
            self.assertNotIn("/run/bigos/proxies", joined)

    def test_plan_json_serializable(self):
        plan = self._plan(["display.window"])
        data = json.loads(plan.to_json())
        self.assertEqual(data["app_id"], "com.example.app")
        self.assertEqual(data["seccomp_len"], len(seccomp.build_filter()))


if __name__ == "__main__":
    unittest.main()
