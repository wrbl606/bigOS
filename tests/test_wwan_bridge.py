import shutil
import subprocess
import time
import unittest
from pathlib import Path

from bigos import wwan_bridge as wb

ROOT = Path(__file__).resolve().parents[1]

try:
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib
    HAVE_GI = True
except Exception:  # pragma: no cover - host without PyGObject
    HAVE_GI = False


READY = {
    "Present": True,
    "Powered": True,
    "SimState": "ready",
    "Operator": "Orange",
    "Signal": 50,
    "Technology": "4G",
    "Registration": "home",
    "DataEnabled": False,
    "DataConnected": False,
}


class WwanMappingTests(unittest.TestCase):
    def test_ready_registered_modem_maps_for_session_clients(self):
        state = wb.modem_manager_state(READY)
        self.assertTrue(state["Present"])
        self.assertEqual(state["SimPath"], wb.SIM_PATH)
        modem = state["Modem"]
        self.assertEqual(modem["Sim"], wb.SIM_PATH)
        self.assertEqual(modem["State"], wb.MM_STATE_REGISTERED)
        self.assertEqual(modem["UnlockRequired"], wb.MM_LOCK_NONE)
        self.assertEqual(modem["AccessTechnologies"], wb.MM_ACCESS_LTE)
        self.assertEqual(modem["SignalQuality"], (50, True))
        self.assertEqual(modem["PowerState"], wb.MM_POWER_ON)
        self.assertEqual(state["Modem3gpp"]["OperatorName"], "Orange")
        self.assertEqual(state["Modem3gpp"]["RegistrationState"], wb.MM_REG_HOME)

    def test_absent_modem_hides_indicator(self):
        self.assertEqual(wb.modem_manager_state({"Present": False}), {"Present": False})
        self.assertEqual(wb.modem_manager_state(None), {"Present": False})

    def test_airplane_mode_disables_radio(self):
        state = wb.modem_manager_state({**READY, "Powered": False})
        self.assertEqual(state["Modem"]["State"], wb.MM_STATE_DISABLED)
        self.assertEqual(state["Modem"]["PowerState"], wb.MM_POWER_OFF)
        self.assertFalse(state["Modem"]["SignalQuality"][1])

    def test_sim_states_map_to_lock_missing_and_failure(self):
        pinned = wb.modem_manager_state({**READY, "SimState": "pin"})
        self.assertEqual(pinned["Modem"]["State"], wb.MM_STATE_LOCKED)
        self.assertEqual(pinned["Modem"]["UnlockRequired"], wb.MM_LOCK_SIM_PIN)
        self.assertEqual(pinned["SimPath"], wb.SIM_PATH)

        puk = wb.modem_manager_state({**READY, "SimState": "puk"})
        self.assertEqual(puk["Modem"]["State"], wb.MM_STATE_LOCKED)
        self.assertEqual(puk["Modem"]["UnlockRequired"], wb.MM_LOCK_SIM_PUK)
        self.assertEqual(puk["SimPath"], wb.SIM_PATH)

        absent = wb.modem_manager_state({**READY, "SimState": "absent"})
        self.assertEqual(absent["SimPath"], "/")
        self.assertEqual(absent["Modem"]["Sim"], "/")
        self.assertEqual(absent["Modem"]["State"], wb.MM_STATE_ENABLED)

        error = wb.modem_manager_state({**READY, "SimState": "error"})
        self.assertEqual(error["SimPath"], "/")
        self.assertEqual(error["Modem"]["State"], wb.MM_STATE_FAILED)
        self.assertEqual(error["Modem"]["StateFailedReason"], wb.MM_FAILED_SIM_ERROR)
        self.assertFalse(error["Modem"]["SignalQuality"][1])

        unknown = wb.modem_manager_state({**READY, "SimState": "?"})
        self.assertEqual(unknown["Modem"]["State"], wb.MM_STATE_INITIALIZING)
        self.assertEqual(unknown["SimPath"], wb.SIM_PATH)

    def test_registration_and_data_connected(self):
        roaming = wb.modem_manager_state({
            **READY, "Registration": "roaming", "DataConnected": True,
        })
        self.assertEqual(roaming["Modem"]["State"], wb.MM_STATE_CONNECTED)
        self.assertEqual(roaming["Modem3gpp"]["RegistrationState"], wb.MM_REG_ROAMING)

        searching = wb.modem_manager_state({
            **READY, "Registration": "searching", "Operator": "", "Technology": "",
        })
        self.assertEqual(searching["Modem"]["State"], wb.MM_STATE_SEARCHING)
        self.assertEqual(searching["Modem3gpp"]["RegistrationState"], wb.MM_REG_SEARCHING)
        self.assertEqual(searching["Modem3gpp"]["OperatorName"], "")
        self.assertEqual(searching["Modem"]["AccessTechnologies"], 0)

        denied = wb.modem_manager_state({**READY, "Registration": "denied"})
        self.assertEqual(denied["Modem3gpp"]["RegistrationState"], wb.MM_REG_DENIED)

    def test_access_technology_names_and_numeric_masks(self):
        cases = {
            "4G": wb.MM_ACCESS_LTE,
            "LTE": wb.MM_ACCESS_LTE,
            "H+": wb.MM_ACCESS_HSPA_PLUS,
            "H": wb.MM_ACCESS_HSPA,
            "3G": wb.MM_ACCESS_UMTS,
            "E": wb.MM_ACCESS_EDGE,
            "G": wb.MM_ACCESS_GPRS,
            "5G": wb.MM_ACCESS_5GNR,
            str(wb.MM_ACCESS_LTE): wb.MM_ACCESS_LTE,
            "": 0,
        }
        for label, bits in cases.items():
            self.assertEqual(wb.access_technology_bits(label), bits, label)

    def test_signal_is_clamped(self):
        high = wb.modem_manager_state({**READY, "Signal": 250})
        low = wb.modem_manager_state({**READY, "Signal": -20})
        self.assertEqual(high["Modem"]["SignalQuality"][0], 100)
        self.assertEqual(low["Modem"]["SignalQuality"][0], 0)


class WwanBridgeSourceTests(unittest.TestCase):
    def test_service_files_and_platform_enablement(self):
        wrapper = ROOT / "rootfs/overlay/usr/local/bin/bigos-wwan-bridge"
        self.assertTrue(wrapper.stat().st_mode & 0o111)
        self.assertIn("python3 -m bigos.wwan_bridge", wrapper.read_text())
        unit = (ROOT / "rootfs/overlay/etc/systemd/system/bigos-wwan-bridge.service").read_text()
        self.assertIn("ExecStart=/usr/local/bin/bigos-wwan-bridge", unit)
        self.assertIn("After=dbus.service ztos-iald.service", unit)
        self.assertIn("Before=greetd.service", unit)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", unit)
        policy = (ROOT / "rootfs/overlay/usr/share/dbus-1/system.d/"
                  "org.freedesktop.ModemManager1.conf").read_text()
        self.assertIn('<allow own="org.freedesktop.ModemManager1"/>', policy)
        self.assertIn('<allow send_destination="org.freedesktop.ModemManager1"/>', policy)
        layer = (ROOT / "devices/samsung-starlte/layer.sh").read_text()
        self.assertIn("ztoscorenetworking bigos-wwan-bridge", layer)
        dev = (ROOT / "scripts/dev/make-starlte-dev-image.sh").read_text()
        self.assertIn("wwan_bridge.py", dev)
        self.assertIn("bigos-wwan-bridge.service", dev)
        self.assertIn("org.freedesktop.ModemManager1.conf", dev)
        docs = (ROOT / "docs/IMPLEMENTATION.md").read_text()
        self.assertIn("bigos-wwan-bridge", docs)

    def test_script_is_valid_python_and_shell(self):
        subprocess.run(["sh", "-n", str(ROOT / "rootfs/overlay/usr/local/bin/bigos-wwan-bridge")], check=True)
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "bigos/wwan_bridge.py")], check=True)


@unittest.skipUnless(HAVE_GI and shutil.which("dbus-daemon"),
                     "PyGObject or dbus-daemon is not installed")
class WwanBridgeDBusTests(unittest.TestCase):
    def test_exports_modem_manager_objects_and_property_changes(self):
        dbus_daemon = subprocess.Popen(
            ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            address = dbus_daemon.stdout.readline().strip()
            self.assertTrue(address, "private dbus-daemon did not print an address")
            flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                     Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
            service_conn = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
            client_conn = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
            dest = service_conn.get_unique_name()
            state = dict(READY)
            bridge = wb.WwanBridge(service_conn, lambda: dict(state), poll_ms=60000,
                                   log=lambda _text: None)
            bridge.start()
            try:
                def call(path, iface, method, signature=None, args=None):
                    # Service and client share this thread's main context, so
                    # pump it instead of blocking in call_sync().
                    params = GLib.Variant(signature, args) if signature else None
                    result = {}
                    loop = GLib.MainLoop()

                    def done(conn, res):
                        try:
                            result["reply"] = conn.call_finish(res)
                        except Exception as exc:  # noqa: BLE001
                            result["error"] = exc
                        loop.quit()

                    def timeout():
                        result["timeout"] = True
                        loop.quit()
                        return GLib.SOURCE_REMOVE

                    source = GLib.timeout_add(2500, timeout)
                    client_conn.call(dest, path, iface, method, params, None,
                                     Gio.DBusCallFlags.NONE, 2000, None, done)
                    loop.run()
                    GLib.source_remove(source)
                    if "error" in result:
                        raise result["error"]
                    self.assertNotIn("timeout", result)
                    return result["reply"]

                managed = call(wb.MM_PATH, wb.OBJECT_MANAGER_IFACE,
                               "GetManagedObjects").unpack()[0]
                self.assertIn(wb.MODEM_PATH, managed)
                self.assertIn(wb.MODEM_IFACE, managed[wb.MODEM_PATH])
                self.assertIn(wb.MODEM3GPP_IFACE, managed[wb.MODEM_PATH])
                self.assertEqual(list(managed), [wb.MODEM_PATH])
                modem_props = managed[wb.MODEM_PATH][wb.MODEM_IFACE]
                self.assertEqual(modem_props["State"], wb.MM_STATE_REGISTERED)
                self.assertEqual(modem_props["AccessTechnologies"], wb.MM_ACCESS_LTE)
                self.assertEqual(modem_props["SignalQuality"], (50, True))
                self.assertEqual(
                    managed[wb.MODEM_PATH][wb.MODEM3GPP_IFACE]["OperatorName"],
                    "Orange")

                all_props = call(wb.MODEM_PATH, "org.freedesktop.DBus.Properties",
                                 "GetAll", "(s)", (wb.MODEM_IFACE,)).unpack()[0]
                self.assertEqual(all_props["Sim"], wb.SIM_PATH)
                bearers = call(wb.MODEM_PATH, wb.MODEM_IFACE,
                               "ListBearers").unpack()[0]
                self.assertEqual(bearers, [])

                seen = []
                sub_id = client_conn.signal_subscribe(
                    dest, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                    wb.MODEM_PATH, wb.MODEM_IFACE, Gio.DBusSignalFlags.NONE,
                    lambda *args: seen.append(args[5].unpack()))
                state.update({"Signal": 75, "Operator": "Vodafone",
                              "Registration": "roaming", "Technology": "H+",
                              "DataConnected": True})
                bridge._poll()
                ctx = GLib.MainContext.default()
                deadline = time.monotonic() + 2.0
                while not seen and time.monotonic() < deadline:
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.01)
                client_conn.signal_unsubscribe(sub_id)
                self.assertTrue(seen, "no PropertiesChanged signal received")
                changed = {}
                for iface, values, _invalidated in seen:
                    if iface == wb.MODEM_IFACE:
                        changed.update(values)
                self.assertEqual(changed["SignalQuality"], (75, True))
                self.assertEqual(changed["AccessTechnologies"], wb.MM_ACCESS_HSPA_PLUS)
                self.assertEqual(changed["State"], wb.MM_STATE_CONNECTED)
                modem_props = call(wb.MODEM_PATH, wb.MODEM_IFACE,
                                   "ListBearers") and call(
                    wb.MODEM_PATH, "org.freedesktop.DBus.Properties", "GetAll",
                    "(s)", (wb.MODEM_IFACE,)).unpack()[0]
                self.assertEqual(modem_props["State"], wb.MM_STATE_CONNECTED)
                g3 = call(wb.MODEM_PATH, "org.freedesktop.DBus.Properties", "Get",
                          "(ss)", (wb.MODEM3GPP_IFACE, "OperatorName")).unpack()[0]
                self.assertEqual(g3, "Vodafone")

                state["Present"] = False
                bridge._poll()
                managed = call(wb.MM_PATH, wb.OBJECT_MANAGER_IFACE,
                               "GetManagedObjects").unpack()[0]
                self.assertEqual(managed, {})
            finally:
                bridge.stop()
                service_conn.close_sync(None)
                client_conn.close_sync(None)
        finally:
            dbus_daemon.terminate()
            try:
                dbus_daemon.wait(timeout=2)
            except subprocess.TimeoutExpired:
                dbus_daemon.kill()
                dbus_daemon.wait()
            dbus_daemon.stdout.close()


if __name__ == "__main__":
    unittest.main()
