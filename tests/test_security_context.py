import unittest

from bigos import security_context


class SecurityContextTests(unittest.TestCase):
    def test_host_keeps_all_globals(self):
        for name in ("zwlr_layer_shell_v1", "zwlr_screencopy_manager_v1", "wl_seat"):
            self.assertTrue(security_context.global_allowed(security_context.HOST_TAG, name))

    def test_sandbox_strips_capture_input_and_layer_shell(self):
        tag = security_context.tag_for_app("com.example.app")
        for stripped in ("wlr_screencopy_manager_v1", "zwlr_virtual_keyboard_manager_v1",
                         "zwlr_layer_shell_v1", "zwlr_export_dmabuf_manager_v1"):
            self.assertFalse(security_context.global_allowed(tag, stripped), stripped)
        for allowed in ("wl_compositor", "xdg_wm_base", "wl_seat", "wl_shm"):
            self.assertTrue(security_context.global_allowed(tag, allowed))

    def test_filter_globals(self):
        tag = security_context.tag_for_app("com.example.app")
        names = ["wl_compositor", "xdg_wm_base", "wlr_screencopy_manager_v1", "wl_seat"]
        self.assertEqual(security_context.filter_globals(tag, names),
                         ["wl_compositor", "xdg_wm_base", "wl_seat"])


if __name__ == "__main__":
    unittest.main()
