"""End-to-end runtime enforcement test for the bigOS app sandbox.

Unlike the plan/argv unit tests, this actually launches a statically linked
probe binary through bubblewrap with the sandbox's real seccomp BPF filter and
verifies that the kernel enforces:
  - denied syscalls (unshare, clone3, keyring/ptrace/bpf/etc.)
  - normal clone/thread creation still works (clone3 ENOSYS fallback)
  - filesystem isolation (no /home or /etc/shadow, read-only /usr and file
    slots, writable /data and /tmp)
  - capability dropping and scrubbed environment
  - network isolation when network.client is not granted

The probe is compiled as a static binary so it runs inside the minimal sandbox
root even on CI hosts whose /lib64 layout differs from the target device.

The test is skipped on hosts without a usable bubblewrap user namespace or
static C compiler unless BIGOS_REQUIRE_SANDBOX_RUNTIME=1 is set; the CI
runtime gate sets it so it can never silently skip there.
"""
from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bigos import manifest, sandbox, seccomp  # noqa: E402

REQUIRE = os.environ.get("BIGOS_REQUIRE_SANDBOX_RUNTIME") == "1"

PROBE_C = r'''
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <unistd.h>

static long raw(long nr, long a, long b, long c, long d, long e, long f) {
    errno = 0;
    long r = syscall(nr, a, b, c, d, e, f);
    return r;
}

static int err_of(long r) { return r == -1 ? errno : 0; }

static int write_file(const char *path, const char *data) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0) return errno;
    ssize_t n = write(fd, data, strlen(data));
    int e = n < 0 ? errno : 0;
    close(fd);
    return e;
}

static void *thread_fn(void *arg) {
    *(int *)arg = 1;
    return NULL;
}

static void emit(const char *key, long value) {
    printf("%s=%ld\n", key, value);
}

static void emit_s(const char *key, const char *value) {
    printf("%s=%s\n", key, value ? value : "");
}

int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "probe") == 0) return 0;

    char cwd[1024];
    if (!getcwd(cwd, sizeof(cwd))) strcpy(cwd, "?");
    emit("uid", getuid());
    emit("gid", getgid());
    emit_s("cwd", cwd);

    emit("unshare_zero_rc", raw(S9PY_unshare, 0, 0, 0, 0, 0, 0));
    emit("unshare_zero_errno", errno);
    errno = 0;
    long r = raw(S9PY_unshare, 0x10000000L, 0, 0, 0, 0, 0);
    emit("unshare_userns_rc", r);
    emit("unshare_userns_errno", errno);
    errno = 0;
    r = raw(S9PY_clone3, 0, 0, 0, 0, 0, 0);
    emit("clone3_rc", r);
    emit("clone3_errno", errno);
    errno = 0; r = raw(S9PY_keyctl, 0, 0, 0, 0, 0, 0);
    emit("keyctl_errno", err_of(r));
    errno = 0; r = raw(S9PY_add_key, 0, 0, 0, 0, 0, 0);
    emit("add_key_errno", err_of(r));
    errno = 0; r = raw(S9PY_mount, 0, 0, 0, 0, 0, 0);
    emit("mount_errno", err_of(r));
    errno = 0; r = raw(S9PY_ptrace, 0, 0, 0, 0, 0, 0);
    emit("ptrace_errno", err_of(r));
    errno = 0; r = raw(S9PY_bpf, 0, 0, 0, 0, 0, 0);
    emit("bpf_errno", err_of(r));

    int threaded = 0;
    pthread_t tid;
    if (pthread_create(&tid, NULL, thread_fn, &threaded) == 0)
        pthread_join(tid, NULL);
    emit("thread_ok", threaded);

    struct stat st;
    emit("app_exists", stat("/app", &st) == 0 && S_ISDIR(st.st_mode));
    emit("data_writable", write_file("/data/probe", "x") == 0);
    emit("tmp_writable", write_file("/tmp/probe", "x") == 0);
    emit("usr_write_errno", write_file("/usr/bigos-probe", "x"));
    emit("shadow_visible", stat("/etc/shadow", &st) == 0);
    emit("home_visible", stat("/home", &st) == 0);
    emit("slot_exists", stat("/music/song.ogg", &st) == 0);
    int fd = open("/music/song.ogg", O_RDONLY);
    if (fd >= 0) {
        char buf[32] = {0};
        ssize_t n = read(fd, buf, sizeof(buf) - 1);
        close(fd);
        emit_s("slot_read", n >= 0 ? buf : "");
    } else {
        emit_s("slot_read", "");
    }
    emit("slot_write_errno", write_file("/music/hack", "x"));

    emit_s("env_sandbox", getenv("BIGOS_SANDBOX"));
    emit_s("env_app_id", getenv("BIGOS_APP_ID"));
    emit_s("env_home", getenv("HOME"));
    emit_s("env_path", getenv("PATH"));
    emit_s("env_pulse", getenv("PULSE_SERVER"));
    emit_s("env_display", getenv("DISPLAY"));
    emit_s("env_leak", getenv("BIGOS_LEAK_TEST"));

    FILE *f = fopen("/proc/self/status", "r");
    char line[512];
    char cap[64] = "";
    if (f) {
        while (fgets(line, sizeof(line), f)) {
            if (strncmp(line, "CapEff:", 7) == 0) {
                sscanf(line + 7, "%63s", cap);
                break;
            }
        }
        fclose(f);
    }
    emit_s("cap_eff", cap);

    int sock = socket(AF_INET, SOCK_STREAM, 0);
    int connected = 0;
    if (sock >= 0) {
        struct sockaddr_in sa;
        memset(&sa, 0, sizeof(sa));
        sa.sin_family = AF_INET;
        sa.sin_port = htons(80);
        inet_pton(AF_INET, "1.1.1.1", &sa.sin_addr);
        connected = connect(sock, (struct sockaddr *)&sa, sizeof(sa)) == 0;
        close(sock);
    }
    emit("network_connected", connected);
    return 0;
}
'''


def _compiler() -> str | None:
    for candidate in (os.environ.get("CC"), "cc", "gcc"):
        if candidate and shutil.which(candidate):
            return candidate
    return None


def _compile_probe(out: Path) -> None:
    cc = _compiler()
    if not cc:
        raise RuntimeError("no C compiler (cc/gcc) available for static probe")
    arch = seccomp.host_arch()
    defs = [f"-DS9PY_{name}={nr}" for name, nr in seccomp.SYSCALLS[arch].items()]
    src = out.with_suffix(".c")
    src.write_text(PROBE_C)
    r = subprocess.run(
        [cc, "-static", "-O2", "-pthread", *defs, str(src), "-o", str(out)],
        capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        raise RuntimeError(f"failed to compile static sandbox probe:\n{r.stderr}")


def _probe_bwrap(probe: Path) -> tuple[bool, str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False, "bwrap not installed"
    with tempfile.TemporaryDirectory(prefix="bigos-bwrap-probe-") as tmp:
        root = Path(tmp)
        bindir = root / "app"
        bindir.mkdir()
        shutil.copy2(probe, bindir / "run")
        (bindir / "run").chmod(0o755)
        try:
            r = subprocess.run(
                [bwrap, "--die-with-parent", "--unshare-all", "--unshare-user",
                 "--disable-userns", "--cap-drop", "ALL", "--clearenv",
                 "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
                 "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
                 "--ro-bind", str(bindir), "/app", "--chdir", "/app",
                 "--tmpfs", "/tmp", "--proc", "/proc", "--dev", "/dev",
                 "--", "/app/run", "probe"],
                capture_output=True, text=True, timeout=20,
            )
        except Exception as exc:  # noqa: BLE001
            return False, f"bwrap probe failed: {exc}"
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()
        return False, f"bwrap probe failed: {detail[-1] if detail else r.returncode}"
    return True, "ok"


class SandboxRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("bwrap"):
            if REQUIRE:
                raise AssertionError("sandbox runtime test prerequisites failed: bwrap not installed")
            raise unittest.SkipTest("sandbox runtime test skipped: bwrap not installed")
        try:
            cls._tmp = tempfile.TemporaryDirectory(prefix="bigos-sandbox-probe-")
            cls.probe = Path(cls._tmp.name) / "probe"
            _compile_probe(cls.probe)
        except Exception as exc:  # noqa: BLE001
            if hasattr(cls, "_tmp"):
                cls._tmp.cleanup()
            if REQUIRE:
                raise AssertionError(f"sandbox runtime probe setup failed: {exc}")
            raise unittest.SkipTest(f"sandbox runtime test skipped: {exc}")
        ok, reason = _probe_bwrap(cls.probe)
        if not ok:
            cls._tmp.cleanup()
            if REQUIRE:
                raise AssertionError(f"sandbox runtime test prerequisites failed: {reason}")
            raise unittest.SkipTest(f"sandbox runtime test skipped: {reason}")
        cls.arch = seccomp.host_arch()

    @classmethod
    def tearDownClass(cls):
        tmp = getattr(cls, "_tmp", None)
        if tmp is not None:
            tmp.cleanup()

    def test_runtime_enforcement(self):
        with tempfile.TemporaryDirectory(prefix="bigos-sandbox-e2e-") as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            state = root / "state"
            slot = root / "var/lib/bigos/app-files/com.example.probe/music"
            bundle.mkdir(parents=True)
            state.mkdir(parents=True)
            slot.mkdir(parents=True)
            (slot / "song.ogg").write_text("OggS")
            shutil.copy2(self.probe, bundle / "run")
            (bundle / "run").chmod(0o755)
            man = manifest.parse_manifest({
                "app_id": "com.example.probe",
                "version": "1",
                "entrypoint": "run",
                "capabilities": [],
                "files": [{
                    "id": "music",
                    "directory": "/music",
                    "access": "read-only",
                    "accept": ["audio/*", ".ogg"],
                }],
            })
            plan = sandbox.plan_sandbox(
                man, app_uid=20000, bundle=bundle, state=state, root=root,
                shell_uid=1000,
            )
            fd = seccomp.memfd_filter(self.arch)
            try:
                env = dict(os.environ, BIGOS_LEAK_TEST="must-not-leak")
                proc = subprocess.run(
                    plan.bwrap_argv(fd),
                    env=env,
                    pass_fds=(fd,),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            finally:
                os.close(fd)
            self.assertEqual(
                proc.returncode, 0,
                f"sandboxed probe failed rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}",
            )
            out: dict[str, str] = {}
            for line in proc.stdout.splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    out[key] = value
            self.assertTrue(out, f"missing runtime probe output: {proc.stdout!r}\n{proc.stderr!r}")

            # Kernel-enforced seccomp denials.
            self.assertEqual(out.get("unshare_zero_errno"), str(errno.EPERM), out)
            self.assertEqual(out.get("unshare_userns_errno"), str(errno.EPERM), out)
            self.assertEqual(out.get("clone3_errno"), str(errno.ENOSYS), out)
            for name in ("keyctl", "add_key", "mount", "ptrace", "bpf"):
                self.assertEqual(out.get(f"{name}_errno"), str(errno.EPERM), f"{name}: {out}")
            # Normal threads/clone still work through the clone3 fallback.
            self.assertEqual(out.get("thread_ok"), "1", out)

            # Filesystem isolation.
            self.assertEqual(out.get("uid"), "0")
            self.assertEqual(out.get("gid"), "0")
            self.assertEqual(out.get("cwd"), "/app")
            self.assertEqual(out.get("app_exists"), "1")
            self.assertEqual(out.get("data_writable"), "1")
            self.assertEqual(out.get("tmp_writable"), "1")
            self.assertIn(int(out.get("usr_write_errno", "-1")),
                          (errno.EROFS, errno.EACCES, errno.EPERM), out)
            self.assertEqual(out.get("shadow_visible"), "0", "/etc/shadow leaked into sandbox")
            self.assertEqual(out.get("home_visible"), "0", "/home leaked into sandbox")
            self.assertEqual(out.get("slot_exists"), "1")
            self.assertEqual(out.get("slot_read"), "OggS")
            self.assertIn(int(out.get("slot_write_errno", "-1")),
                          (errno.EROFS, errno.EACCES, errno.EPERM), out)

            # Environment scrubbing and capability drop.
            self.assertEqual(out.get("env_sandbox"), "1")
            self.assertEqual(out.get("env_app_id"), "com.example.probe")
            self.assertEqual(out.get("env_home"), "/data")
            self.assertEqual(out.get("env_path"), "/usr/bin:/bin")
            self.assertEqual(out.get("env_pulse"), "")
            self.assertEqual(out.get("env_display"), "")
            self.assertEqual(out.get("env_leak"), "", "parent environment variable leaked into sandbox")
            self.assertEqual(out.get("cap_eff"), "0000000000000000", out)

            # No network.client capability.
            self.assertEqual(out.get("network_connected"), "0", out)


if __name__ == "__main__":
    unittest.main()
