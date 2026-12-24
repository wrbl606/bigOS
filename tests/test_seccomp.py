import os
import struct
import unittest

from bigos import seccomp


def decode_insns(data):
    return [struct.unpack_from("<HBBI", data, i) for i in range(0, len(data), 8)]


class SeccompTests(unittest.TestCase):
    def test_filter_denies_keyrings_and_nested_userns(self):
        for arch in ("x86_64", "aarch64"):
            data = seccomp.build_filter(arch)
            insns = decode_insns(data)
            # arch check: ld arch then jeq expected arch then kill
            self.assertEqual(insns[0], (0x20, 0, 0, 4))
            self.assertEqual(insns[1][0], 0x15)
            self.assertEqual(insns[1][3], seccomp.ARCH_AUDIT[arch])
            self.assertEqual(insns[2][3], seccomp.SECCOMP_RET_KILL_PROCESS)
            # each denied syscall number is checked in the program
            values = [i[3] for i in insns]
            nums = seccomp.SYSCALLS[arch]
            for name in ("keyctl", "add_key", "request_key", "unshare", "setns", "mount", "ptrace"):
                self.assertIn(nums[name], values, f"{arch}: {name} not filtered")
            self.assertIn(nums["clone"], values)
            self.assertIn(nums["clone3"], values)
            # EPERM is returned for denied calls, ENOSYS for clone3
            self.assertIn(seccomp.SECCOMP_RET_ERRNO | 1, values)
            self.assertIn(seccomp.SECCOMP_RET_ERRNO | 38, values)
            # CLONE_NEWUSER mask is tested on args[0]
            self.assertIn(seccomp.CLONE_NEWUSER, values)
            self.assertEqual(insns[-1][3], seccomp.SECCOMP_RET_ALLOW)

    def test_clone_newuser_check_layout(self):
        insns = decode_insns(seccomp.build_filter("x86_64"))
        # find ALU AND CLONE_NEWUSER and ensure load args[0] precedes it
        idx = next(i for i, ins in enumerate(insns) if ins[0] == (0x04 | 0x50) and ins[3] == seccomp.CLONE_NEWUSER)
        self.assertEqual(insns[idx - 1], (0x20, 0, 0, 16))
        self.assertEqual(insns[idx + 1][0], 0x15)  # jeq 0 -> skip deny
        self.assertEqual(insns[idx + 2][3], seccomp.SECCOMP_RET_ERRNO | 1)

    def test_memfd_filter_contains_same_program(self):
        fd = seccomp.memfd_filter("x86_64")
        try:
            data = os.read(fd, 4096)
            self.assertEqual(data, seccomp.build_filter("x86_64"))
        finally:
            os.close(fd)

    def test_unknown_arch_rejected(self):
        with self.assertRaises(ValueError):
            seccomp.build_filter("mips")


if __name__ == "__main__":
    unittest.main()
