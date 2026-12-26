import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


class PhoshDefaultSessionTests(unittest.TestCase):
    def test_phosh_packages_are_default_and_ztmetro_is_not_installed(self):
        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn('OS / "packages" / "phosh-apps"', build)
        self.assertIn('make -j"$(nproc)" install-system', build)
        self.assertNotIn("make -j\"$(nproc)\" && make install", build)
        self.assertIn("Phosh is the shell", build)
        self.assertNotIn("phosh --unlocked", build)
        self.assertNotIn("mobi.phosh.Shell.service.d/10-bigos-dev.conf", build)
        phosh_pkgs = (ROOT / "os/packages/phosh").read_text()
        for name in ("phosh", "phoc", "phosh-mobile-settings", "stevia",
                     "xdg-desktop-portal-phosh", "gnome-session"):
            self.assertIn(name, phosh_pkgs)
        apps = (ROOT / "os/packages/phosh-apps").read_text()
        for name in ("gnome-text-editor", "gnome-calculator", "gnome-clocks",
                     "gnome-weather", "loupe"):
            self.assertIn(name, apps)
        for removed in ("gnome-console", "gnome-calendar", "gnome-maps",
                        "gnome-music", "gnome-system-monitor"):
            self.assertNotIn(removed, apps)
        dev = (ROOT / "os/packages/dev").read_text()
        self.assertIn("gnome-console", dev)
        common = (ROOT / "os/packages/common").read_text()
        self.assertIn("gtk4", common)
        for removed in ("gnome-terminal", "mpv"):
            self.assertNotIn(removed, common)
        for hidden in ("cmake-gui.desktop", "qv4l2.desktop", "qvidcap.desktop",
                       "lstopo.desktop", "vim.desktop",
                       "org.freedesktop.IBus.Setup.desktop"):
            text = (ROOT / "rootfs/overlay/usr/local/share/applications" / hidden).read_text()
            self.assertIn("NoDisplay=true", text)
        # Both greetd templates start Denial by default, not ztmetro-session.
        for path in (
            "rootfs/overlay/usr/lib/ztos/user-templates/etc/greetd/config.toml",
            "os/overlay/usr/lib/ztos/user-templates/etc/greetd/config.toml",
        ):
            text = (ROOT / path).read_text()
            self.assertIn('command = "/usr/local/bin/bigos-denial-session"', text)
            self.assertNotIn("/usr/local/bin/ztmetro-session", text)

    def test_session_wrapper_and_phoc_config(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-phosh-session"
        self.assertTrue(wrapper.exists())
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        text = wrapper.read_text()
        self.assertIn("/usr/bin/phosh-session", text)
        self.assertIn("WLR_RENDERER:=gles2", text)
        self.assertIn("PAN_MAX_AFBC_PACKING_RATIO:=0", text)
        self.assertIn("/run/ztos-splash/done", text)
        self.assertIn("phosh.log", text)
        self.assertNotIn("--unlocked", text)
        self.assertNotIn("lock-enabled false", text)
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        ini = (ROOT / "devices/samsung-starlte/overlay/etc/phosh/phoc.ini").read_text()
        self.assertIn("[output:DSI-1]", ini)
        self.assertIn("scale = 4", ini)
        self.assertIn("xwayland=false", ini)

    def test_zboot_session_supports_denial_and_phosh(self):
        script = ROOT / "rootfs/overlay/usr/local/sbin/zboot-session"
        text = script.read_text()
        self.assertIn("CMD=/usr/local/bin/bigos-denial-session", text)
        self.assertIn("CMD=/usr/local/bin/bigos-phosh-session", text)
        self.assertIn("/usr/lib/ztos/user-templates/etc/greetd/config.toml", text)
        self.assertIn("zboot-session-reset", text)
        self.assertNotIn("ztmetro-session", text)
        self.assertNotIn("ztmetro)", text)
        subprocess.run(["sh", "-n", str(script)], check=True)

    def test_pam_bridge_uses_passcode_vault_for_denial_and_phosh(self):
        for name in ("denial", "phosh"):
            pam = (ROOT / f"rootfs/overlay/etc/pam.d/{name}").read_text()
            self.assertIn("auth requisite pam_zrnpasscode.so", pam)
            self.assertIn("account sufficient pam_zrnpasscode.so", pam)
        dropin = (ROOT / "rootfs/overlay/etc/systemd/system/"
                  "zrn-passcoded.service.d/10-denial.conf").read_text()
        self.assertIn("--allow-exe /usr/bin/deniald", dropin)
        module = (ROOT / "ztmetro/passcoded/pam_zrnpasscode.c").read_text()
        self.assertIn("pc_request", module)
        self.assertIn('"verify"', module)
        daemon = (ROOT / "ztmetro/passcoded/zrn-passcoded.c").read_text()
        self.assertIn('allow_exe[8][256] = { "/usr/lib/phosh/phosh" }', daemon)
        self.assertNotIn('"/usr/local/bin/ztmetro"', daemon)
        makefile = (ROOT / "ztmetro/Makefile").read_text()
        self.assertIn("pam_zrnpasscode.so", makefile)
        self.assertIn("install-system:", makefile)
        self.assertIn("SYSTEM = perfd/zrnperfd", makefile)
        self.assertNotIn("auth/ztos-polkit-agent", makefile.split("SYSTEM =", 1)[1].splitlines()[0])
        self.assertFalse((ROOT / "os/overlay/usr/local/bin/ztmetro-session").exists())

    def test_image_build_uses_phosh_fork_and_dev_tools(self):
        build = (ROOT / "installer/ztos_installer/build.py").read_text()
        self.assertIn("third_party", build)
        self.assertIn("phosh_source", build)
        self.assertIn("BIGOS_PHOSH_SRC", build)
        self.assertIn('step "building Phosh from the bigOS fork"', build)
        self.assertIn("$PHOSH_SRC", build)
        self.assertIn("meson setup build --prefix=/usr --libexecdir=/usr/lib/phosh", build)
        self.assertIn("--buildtype=debugoptimized", build)
        self.assertIn("meson compile -C build", build)
        self.assertIn("meson install -C build", build)
        self.assertIn("glib-compile-schemas", build)
        modules = (ROOT / ".gitmodules").read_text()
        self.assertIn("third_party/phosh", modules)
        self.assertIn("https://github.com/wrbl606/phosh.git", modules)
        phosh_pkgs = (ROOT / "os/packages/phosh").read_text().splitlines()
        dev_pkgs = (ROOT / "os/packages/dev").read_text().splitlines()
        for name in ("meson", "glib2-devel"):
            self.assertIn(name, phosh_pkgs)
        for name in ("gdb", "perf", "strace", "sysprof", "libinput-tools", "evtest", "evemu"):
            self.assertIn(name, dev_pkgs)
        sys.path.insert(0, str(ROOT / "installer"))
        try:
            from ztos_installer import build as zbuild
        finally:
            sys.path.pop(0)
        prod = zbuild.packages("starlte", "prod")
        dev = zbuild.packages("starlte", "dev")
        for name in ("gdb", "perf", "strace", "sysprof", "libinput-tools", "evtest", "evemu"):
            self.assertNotIn(name, prod)
            self.assertIn(name, dev)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BIGOS_PHOSH_SRC", None)
            self.assertEqual(zbuild.phosh_source(), ROOT / "third_party" / "phosh")
        with mock.patch.dict(os.environ, {"BIGOS_PHOSH_SRC": str(ROOT.parent / "phosh")}):
            self.assertEqual(zbuild.phosh_source(), (ROOT.parent / "phosh").resolve())

    def test_phosh_iteration_and_profile_scripts(self):
        push = ROOT / "scripts/dev/phone-push-phosh.sh"
        profile = ROOT / "scripts/dev/phone-profile-phosh.sh"
        telemetry = ROOT / "scripts/dev/phosh-telemetry.py"
        for script in (push, profile):
            self.assertTrue(script.stat().st_mode & 0o111)
            subprocess.run(["bash", "-n", str(script)], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(telemetry)], check=True)
        push_text = push.read_text()
        for needle in ("PHOSH_SRC", "ninja -C build", "meson install", "debugoptimized",
                       "glib-compile-schemas", "zboot-session phosh"):
            self.assertIn(needle, push_text)
        profile_text = profile.read_text()
        for needle in ("perf record", "perf report", "libinput record",
                       "libinput debug-events", "phosh-telemetry.py", "gdb",
                       "journalctl", "telemetry.json", "phosh-profile-report.py"):
            self.assertIn(needle, profile_text)
        report = ROOT / "scripts/dev/phosh-profile-report.py"
        self.assertTrue(report.stat().st_mode & 0o111)
        subprocess.run(["python3", "-m", "py_compile", str(report)], check=True)
        report_text = report.read_text()
        for needle in ("telemetry.json", "report.html", "cpuChart", "touchPath"):
            self.assertIn(needle, report_text)
        telemetry_text = telemetry.read_text()
        for needle in ("GPU", "max_freq", "trans_stat", "DRM clients", "phosh", "phoc"):
            self.assertIn(needle, telemetry_text)
        docs = (ROOT / "docs/PHOSH.md").read_text()
        for needle in ("third_party/phosh", "phone-push-phosh.sh",
                       "phone-profile-phosh.sh", "libinput debug-events"):
            self.assertIn(needle, docs)

    def test_plan_and_dev_image_script_reference_phosh(self):
        plan = (ROOT / "docs/PHOSH.md").read_text()
        self.assertIn("Denial is the default bigOS session", plan)
        self.assertIn("Phosh remains installed as a\nfallback", plan)
        self.assertIn("pam_zrnpasscode", plan)
        self.assertNotIn("ztMETRO remains the default", plan)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("bigos-phosh-session", dev)
        self.assertIn("etc/phosh/phoc.ini", dev)
        self.assertNotIn("phosh --unlocked", dev)


if __name__ == "__main__":
    unittest.main()
