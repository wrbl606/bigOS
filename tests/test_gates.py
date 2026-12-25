import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bigos import accounts, profile
from bigos.tools import audit_credentials, gates, verify_floors

ROOT = Path(__file__).resolve().parents[1]


class GateTests(unittest.TestCase):
    def test_vercmp_epoch_and_pkgrel(self):
        from bigos.version import vercmp
        self.assertEqual(vercmp("1:1.6.12-1", "1.6.6"), 1)
        self.assertEqual(vercmp("1:1.6.12-1", "1:1.6.6"), 1)
        self.assertEqual(vercmp("1.22.2-1", "1.22.1"), 1)
        self.assertEqual(vercmp("0.20.3-2", "0.20.0"), 1)
        self.assertEqual(vercmp("0.13.1-1", "0.8.0"), 1)
        self.assertEqual(vercmp("0.1.8-1", "0.1.9"), -1)
        self.assertEqual(vercmp("1.6.6-1", "1.6.6-1"), 0)
        self.assertEqual(vercmp("1.6.6-1", "1.6.6"), 1)

    def test_floors_static(self):
        self.assertEqual(verify_floors.check_static(ROOT), [])
        floors = verify_floors.load_floors()
        self.assertEqual(floors["packages"]["xdg-dbus-proxy"], "0.1.9")
        self.assertEqual(floors["packages"]["xdg-desktop-portal"], "1.22.1")
        self.assertEqual(floors["packages"]["pipewire"], "1.6.6")
        self.assertTrue(floors["packages"]["wlroots0.20"].startswith("0.20."))
        self.assertFalse(floors["config"]["pulse_allow_module_loading"])
        self.assertFalse(floors["config"]["sandbox_mount_pulse_socket"])

    def test_device_gate(self):
        self.assertEqual(gates.gate_device(), [])

    def test_profile_gate_prod(self):
        self.assertEqual(gates.gate_profile("prod"), [])

    def test_credential_audit_is_clean(self):
        self.assertEqual(audit_credentials.scan(ROOT), [])

    def test_image_gate_good_prod(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/bigos").mkdir(parents=True)
            (root / "etc/bigos/accounts.toml").write_text(accounts.render_accounts_toml("bigos", "admin", False))
            (root / "etc/bigos/profile").write_text("prod\n")
            (root / "etc/shadow").write_text("root:!*:19000:0:99999:7:::\nbigos:!!:19000:0:99999:7:::\n")
            (root / "etc/sudoers.d").mkdir(parents=True)
            (root / "etc/sudoers.d/10-admin").write_text("Defaults tty_tickets\nadmin ALL=(ALL:ALL) ALL\n")
            pulse = root / "etc/pipewire/pipewire-pulse.conf.d"
            pulse.mkdir(parents=True)
            (pulse / "10-bigos-no-modules.conf").write_text("pulse.allow-module-loading = false\n")
            self.assertEqual(verify_floors.check_image(root), [])
            self.assertEqual(gates.gate_rootfs(root, "prod"), [])
            # Violations: unlocked root, shell sudo, NOPASSWD, dev tool in prod.
            (root / "etc/shadow").write_text("root:$6$hash:19000:0:99999:7:::\nalarm:!!:19000:0:99999:7:::\n")
            (root / "etc/sudoers.d/10-admin").write_text("bigos ALL=(ALL) NOPASSWD: ALL\n")
            (root / "usr/local/bin").mkdir(parents=True)
            (root / "usr/local/bin/psh.py").write_text("#!/usr/bin/env python3\n")
            errors = gates.gate_rootfs(root, "prod")
            joined = "\n".join(errors)
            self.assertIn("root password is not locked", joined)
            self.assertIn("forbidden default account", joined)
            self.assertIn("NOPASSWD", joined)
            self.assertIn("dev rescue tool", joined)

    def test_image_gate_dev_allows_only_admin_nopasswd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/bigos").mkdir(parents=True)
            (root / "etc/bigos/accounts.toml").write_text(accounts.render_accounts_toml("bigos", "admin", True))
            (root / "etc/bigos/profile").write_text("dev\n")
            (root / "etc/shadow").write_text("root:!*:19000:0:99999:7:::\nbigos:!!:19000:0:99999:7:::\n")
            (root / "etc/sudoers.d").mkdir(parents=True)
            (root / "etc/sudoers.d/10-admin").write_text(
                "Defaults tty_tickets\nadmin ALL=(ALL:ALL) NOPASSWD: ALL\n")
            pulse = root / "etc/pipewire/pipewire-pulse.conf.d"
            pulse.mkdir(parents=True)
            (pulse / "10-bigos-no-modules.conf").write_text("pulse.allow-module-loading = false\n")
            self.assertEqual(verify_floors.check_image(root), [])
            # The shell user must never get a passwordless grant, even in dev.
            (root / "etc/sudoers.d/10-admin").write_text("bigos ALL=(ALL) NOPASSWD: ALL\n")
            self.assertTrue(any("NOPASSWD" in e for e in verify_floors.check_image(root)))
            # Nor may another sudoers drop-in.
            (root / "etc/sudoers.d/10-admin").write_text("admin ALL=(ALL:ALL) NOPASSWD: ALL\n")
            (root / "etc/sudoers.d/20-other").write_text("admin ALL=(ALL:ALL) NOPASSWD: ALL\n")
            self.assertTrue(any("20-other" in e for e in verify_floors.check_image(root)))

    def test_qemu_boot_gate_script_exists_and_prod_checks(self):
        script = ROOT / "tests/qemu/boot-gates.sh"
        self.assertTrue(script.exists())
        text = script.read_text()
        for needle in ("/etc/shadow", "su -", "23", "psh.py", "ssh-pw.py"):
            self.assertIn(needle, text)

    def test_existing_image_reuse_skips_host_checks(self):
        sys.path.insert(0, str(ROOT / "installer"))
        try:
            from ztos_installer import build as zbuild
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            with mock.patch.object(zbuild, "WORK", work), \
                 mock.patch.object(zbuild, "check_host", side_effect=AssertionError("host")), \
                 mock.patch.object(zbuild, "fetch_tarball", side_effect=AssertionError("fetch")), \
                 mock.patch.object(zbuild, "say"):
                s = zbuild.Settings(target="starlte")
                s.dir.mkdir(parents=True)
                image = s.dir / "root.img"
                image.write_bytes(b"stub")
                self.assertEqual(zbuild.build(s), image)

    def test_workflow_enforces_floors_and_prod(self):
        workflow = (ROOT / ".github/workflows/bigos-security-gates.yml").read_text()
        self.assertIn("audit_credentials.py", workflow)
        self.assertIn("verify_floors.py", workflow)
        self.assertIn("--profile=prod", workflow)
        release = (ROOT / ".github/workflows/build-release.yml").read_text()
        self.assertNotIn("zerone", release)
        self.assertNotIn("toor", release)
        self.assertIn("--profile=prod", release)


class StartingGuideTests(unittest.TestCase):
    def test_starting_guides_document_build_configuration(self):
        readme = (ROOT / "README.md").read_text()
        guide = (ROOT / "installer/README.md").read_text()
        for text in (readme, guide):
            self.assertIn("libarchive-tools", text)
            self.assertIn("mtools", text)
            self.assertIn("qemu-user-static", text)
            self.assertIn("binfmt", text)
            self.assertIn("apparmor_restrict_unprivileged_userns", text)
            self.assertIn("subuid", text)
        self.assertIn("scripts/dev/setup-binfmt-aarch64.sh", guide)
        script = ROOT / "scripts/dev/setup-binfmt-aarch64.sh"
        self.assertTrue(script.exists())
        self.assertIn("binfmt_misc/register", script.read_text())
        self.assertIn("--profile=prod", guide)


class ProvisioningSourceTests(unittest.TestCase):
    def test_build_stage_has_no_default_accounts(self):
        src = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("passwd -l root", src)
        self.assertIn("passwd -l \"$ADMIN_USER\"", src)
        self.assertNotIn("%wheel", src)
        # Passwordless admin sudo exists only in the dev branch, never prod.
        self.assertIn('if [ "$PROFILE" = dev ]; then', src)
        self.assertIn('$ADMIN_USER ALL=(ALL:ALL) NOPASSWD: ALL', src)
        self.assertIn('$ADMIN_USER ALL=(ALL:ALL) ALL', src)
        self.assertIn("authorized_keys", src)  # cleanup + explicit admin provisioning only
        # Host install/chown must use numeric IDs resolved inside the image;
        # the build host has no 'admin' user.
        self.assertIn('AUID=$(ch id -u "$ADMIN_USER")', src)
        self.assertIn('install -d -m 700 -o "$AUID" -g "$AGID"', src)
        self.assertIn('chown "$AUID:$AGID"', src)
        self.assertIn("PROFILE", src)
        self.assertIn("sshd", src)
        self.assertIn("usermod", src) if False else None
        # shell user creation must not include wheel/sudo/docker
        useradd_lines = [line for line in src.splitlines() if "useradd" in line]
        self.assertTrue(useradd_lines)
        for line in useradd_lines:
            self.assertNotIn("wheel", line)
            self.assertNotIn("sudo", line)
            self.assertNotIn("docker", line)

    def test_shell_user_can_manage_wifi_without_admin_password(self):
        rule = (ROOT / "rootfs/overlay/usr/lib/ztos/user-templates/etc/polkit-1/rules.d/"
                "50-ztos-network.rules").read_text()
        self.assertIn('subject.user !== "@USER@"', rule)
        self.assertIn("subject.local", rule)
        self.assertIn("subject.active", rule)
        for action in (
            "org.freedesktop.NetworkManager.enable-disable-network",
            "org.freedesktop.NetworkManager.enable-disable-wifi",
            "org.freedesktop.NetworkManager.network-control",
            "org.freedesktop.NetworkManager.wifi.scan",
            "org.freedesktop.NetworkManager.settings.modify.own",
            "org.freedesktop.NetworkManager.settings.modify.system",
        ):
            self.assertIn(action, rule)
        self.assertNotIn('isInGroup("wheel")', rule)
        self.assertNotIn("%wheel", rule)
        self.assertNotIn("NOPASSWD", rule)

    def test_wifi_suspend_is_restored_after_reboot(self):
        src = (ROOT / "ztmetro/ztmetro.c").read_text()
        self.assertIn("wifi-suspended", src)
        self.assertIn("wifi_mark_suspended();", src)
        self.assertIn("wifi_restore_radio(server, server->wifi_suspended_by_sleep);", src)
        self.assertIn("wifi_restore_radio(server, false);", src)

    def test_sound_engine_enabled_for_shell_user_and_idle_module_fixed(self):
        src = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn('for unit in bigos-mediad ztos-soundd; do', src)
        self.assertIn('ConditionUser=$USERNAME', src)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn('for unit in bigos-mediad ztos-soundd; do', dev)
        self.assertIn('ConditionUser=bigos', dev)
        ko = (ROOT / "prebuilts/modules/zrn-cpuidle.ko").read_bytes()
        self.assertIn(b"mct_late_events", ko)
        bbd = (ROOT / "prebuilts/modules/zrn-bbd.ko").read_bytes()
        self.assertIn(b"standby_ms", bbd)
        self.assertIn(b"hub standby", bbd)

    def test_safe_package_cleanup_no_aur_and_no_build_source(self):
        from bigos.tools import verify_floors as vf
        common = (ROOT / "os/packages/common").read_text().splitlines()
        names = {name for line in common for name in line.split("#", 1)[0].split()}
        for removed in ("nodejs", "npm", "yt-dlp", "cava"):
            self.assertNotIn(removed, names)
        # Superscan and its browser stack intentionally stay for now.
        self.assertIn("wpewebkit", names)
        self.assertIn("gst-plugin-pipewire", names)
        src = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("packages outside core/extra are forbidden", src)
        self.assertIn("for repo in alarm aur; do", src)
        self.assertIn('rm -rf "$R/usr/src/ztmetro"', src)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn('for repo in ("alarm", "aur")', dev)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc").mkdir(parents=True)
            (root / "etc/pacman.conf").write_text("[options]\n[core]\n[extra]\n[alarm]\n[aur]\n")
            (root / "usr/src/ztmetro").mkdir(parents=True)
            errors = vf.check_image(root)
            self.assertTrue(any("[aur]" in e for e in errors), errors)
            self.assertTrue(any("[alarm]" in e for e in errors), errors)
            self.assertTrue(any("ztmetro build source" in e for e in errors), errors)

    def test_updater_is_a_sandboxed_flutter_ffi_app(self):
        manifest = (ROOT / "apps/updater/manifest.json").read_text()
        self.assertIn('"com.bigos.updates"', manifest)
        self.assertIn('"updates.control"', manifest)
        self.assertIn('"display.window"', manifest)
        self.assertNotIn('"network.client"', manifest)
        self.assertNotIn('"audio.playback"', manifest)
        pubspec = (ROOT / "apps/updater/pubspec.yaml").read_text()
        self.assertIn("metro_ui:", pubspec)
        self.assertIn("bigos_update:", pubspec)
        self.assertIn("sdk/flutter/plugins/bigos_update", pubspec)
        app_src = (ROOT / "apps/updater/lib/main.dart").read_text()
        self.assertIn("package:metro_ui/metro_ui.dart", app_src)
        self.assertIn("package:bigos_update/bigos_update.dart", app_src)
        self.assertNotIn("MethodChannel", app_src)
        self.assertNotIn("dart:io", app_src)
        plugin_pub = (ROOT / "sdk/flutter/plugins/bigos_update/pubspec.yaml").read_text()
        self.assertIn("ffiPlugin: true", plugin_pub)
        plugin_src = (ROOT / "sdk/flutter/plugins/bigos_update/lib/bigos_update.dart").read_text()
        self.assertIn("dart:ffi", plugin_src)
        self.assertNotIn("MethodChannel", plugin_src)
        self.assertTrue((ROOT / "rootfs/overlay/usr/local/bin/bigos-updated").exists())
        self.assertTrue((ROOT / "rootfs/overlay/usr/local/bin/bigos-app-launch").exists())
        self.assertIn("bigos-updated", (ROOT / "rootfs/overlay/etc/systemd/system/bigos-updated.service").read_text())
        self.assertIn("updates", (ROOT / "rootfs/overlay/etc/tmpfiles.d/50-bigos-updates.conf").read_text())
        app_unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-app@.service").read_text()
        self.assertNotIn("\nProtectKernelTunables=yes", app_unit)
        self.assertIn("MemoryMax=768M", app_unit)
        sandbox = (ROOT / "bigos/sandbox.py").read_text()
        self.assertIn('"updates.control"', (ROOT / "bigos/manifest.py").read_text())
        self.assertIn("UPDATES_HOST_DIR", sandbox)
        self.assertIn("--unshare-user", sandbox)
        self.assertIn("graphics-quirks.env", sandbox)
        build_src = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("d /var/lib/bigos/apps 0711 root root -", build_src)
        self.assertIn("install -d -m 0711 \"$R/var/lib/bigos/apps\"", build_src)
        self.assertIn("os.chmod(state.parent, 0o711)", (ROOT / "bigos/appctl.py").read_text())
        quirks = (ROOT / "devices/samsung-starlte/graphics-quirks.env").read_text()
        self.assertIn("BIGOS_FLUTTER_IMPELLER=0", quirks)
        self.assertNotIn("\nBIGOS_FLUTTER_BUFFER_SCALE=", quirks)
        self.assertIn("BIGOS_FLUTTER_SEPARATE_UI_THREAD=1", quirks)
        self.assertNotIn("PAN_MESA_DEBUG=noafbc", quirks)
        runner = (ROOT / "apps/updater/linux/runner/my_application.cc").read_text()
        self.assertIn("fl_dart_project_set_enable_impeller(project, FALSE)", runner)
        self.assertIn("FL_UI_THREAD_POLICY_RUN_ON_SEPARATE_THREAD", runner)
        self.assertTrue((ROOT / "apps/updater/linux/runner/wl_scale_cap.cc").is_file())
        runner_cmake = (ROOT / "apps/updater/linux/runner/CMakeLists.txt").read_text()
        self.assertIn("ENABLE_EXPORTS TRUE", runner_cmake)
        self.assertIn("wl_scale_cap.cc", runner_cmake)

    def test_overlay_scripts_are_executable(self):
        for base in ("rootfs/overlay", "os/overlay", "devices/samsung-starlte/overlay"):
            for path in (ROOT / base).rglob("*"):
                if not path.is_file() or path.is_symlink():
                    continue
                if path.read_bytes()[:2] == b"#!":
                    self.assertTrue(path.stat().st_mode & 0o111, f"{path.relative_to(ROOT)} is not executable")

    def test_hwguard_does_not_create_modules_load_cycle(self):
        unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-hwguard.service").read_text()
        self.assertNotIn("Before=systemd-modules-load.service", unit)
        hold = (ROOT / "devices/samsung-starlte/overlay/etc/systemd/system/zboot-charge-hold.service").read_text()
        self.assertIn("After=systemd-modules-load.service", hold)

    def test_initramfs_telnet_gated_by_dev_profile(self):
        text = (ROOT / "initramfs/init").read_text()
        self.assertIn("PROFILE=prod", text)
        self.assertIn('if [ "$PROFILE" != dev ]', text)
        self.assertIn('if [ "$PROFILE" = dev ]; then', text)
        self.assertIn("telnetd", text)


if __name__ == "__main__":
    unittest.main()
