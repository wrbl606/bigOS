#!/usr/bin/env python3
"""Host-side smoke test for the C FFI shim (no Flutter/Dart required)."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src" / "bigos_update.c"


def _compiler() -> list[str] | None:
    cc = os.environ.get("CC")
    if cc:
        return cc.split()
    for candidate in (["cc"], ["gcc"], ["clang"]):
        if shutil.which(candidate[0]):
            return candidate
    zig = os.environ.get("ZIG")
    if zig and Path(zig).exists():
        return [zig, "cc"]
    for candidate in (Path.home() / ".local/share/mise/installs/zig/0.16.0/zig",):
        if candidate.exists():
            return [str(candidate), "cc"]
    return None


@unittest.skipUnless(_compiler(), "no C compiler for native FFI shim test")
class NativeShimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.lib_path = Path(cls.tmp.name) / "libbigos_update.so"
        compiler = _compiler()
        assert compiler is not None
        cmd = list(compiler)
        subprocess.run([*cmd, "-shared", "-fPIC", "-O2", "-o", str(cls.lib_path), str(SRC)],
                       check=True, timeout=60)
        cls.lib = ctypes.CDLL(str(cls.lib_path))
        cls.lib.bigos_update_abi_version.restype = ctypes.c_int
        cls.lib.bigos_update_request.restype = ctypes.c_void_p
        cls.lib.bigos_update_request.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        cls.lib.bigos_update_string_free.argtypes = [ctypes.c_void_p]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _call(self, socket_path: str, request: str, timeout_ms: int = 2000) -> dict:
        ptr = self.lib.bigos_update_request(socket_path.encode(), request.encode(), timeout_ms)
        self.assertTrue(ptr)
        try:
            raw = ctypes.string_at(ptr).decode()
        finally:
            self.lib.bigos_update_string_free(ptr)
        return json.loads(raw)

    def test_socket_roundtrip_and_errors(self):
        self.assertEqual(self.lib.bigos_update_abi_version(), 1)
        sock_path = Path(self.tmp.name) / "native-test.sock"
        got = {}
        ready = threading.Event()

        def server():
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(1)
            ready.set()
            conn, _ = srv.accept()
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                got["request"] = json.loads(data.decode())
                conn.sendall(b'{"protocol":1,"ok":true,"status":{"phase":"up_to_date"}}\n')
            srv.close()

        thread = threading.Thread(target=server, daemon=True)
        thread.start()
        self.assertTrue(ready.wait(timeout=2))
        response = self._call(str(sock_path), '{"protocol":1,"cmd":"status"}')
        thread.join(timeout=2)
        self.assertEqual(got["request"], {"protocol": 1, "cmd": "status"})
        self.assertTrue(response["ok"])
        self.assertEqual(response["status"]["phase"], "up_to_date")

        # Missing socket -> JSON error (Dart can decode without exceptions).
        missing = self._call(str(Path(self.tmp.name) / "absent.sock"), '{"cmd":"status"}')
        self.assertFalse(missing["ok"])
        self.assertIn("connect", missing["error"])
        # Actual newlines are rejected before framing.
        bad = self._call(str(sock_path), '{"cmd":"status"}\n{"cmd":"apply"}')
        self.assertFalse(bad["ok"])
        self.assertIn("newline", bad["error"])


if __name__ == "__main__":
    unittest.main()
