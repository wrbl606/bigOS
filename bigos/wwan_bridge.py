# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal ModemManager1 D-Bus facade for Phosh's cellular indicators.

Phosh's WWAN backend (libmm-glib, ``wwan-backend=modemmanager``) reads modem
state from the system bus name ``org.freedesktop.ModemManager1``.  bigOS does
not run ModemManager on the S9; the modem is owned by ztoscorenetworkingd and
exposed through ztOSIAL's generic/vendor ``Modem1`` interface.

This service polls IAL ``Modem1`` and exports just enough of ModemManager's
ObjectManager/Modem/Modem3gpp interfaces for Phosh to show presence, SIM,
lock, signal strength, access technology, operator and radio enabled/disabled
in the top panel and quick settings.  The Modem.Sim property carries the SIM
object path but no SIM object is exported yet.  It is deliberately read-only:
data, calls and SMS stay on their existing bigOS paths.
"""
from __future__ import annotations

import os
import signal
import sys
import traceback

MM_BUS_NAME = "org.freedesktop.ModemManager1"
MM_PATH = "/org/freedesktop/ModemManager1"
MODEM_PATH = MM_PATH + "/Modem/0"
SIM_PATH = MM_PATH + "/SIM/0"

MM_MANAGER_IFACE = "org.freedesktop.ModemManager1"
OBJECT_MANAGER_IFACE = "org.freedesktop.DBus.ObjectManager"
MODEM_IFACE = "org.freedesktop.ModemManager1.Modem"
MODEM3GPP_IFACE = "org.freedesktop.ModemManager1.Modem.Modem3gpp"

IAL_BUS_NAME = "org.ztos.ial"
IAL_MODEM_PATH = "/org/ztos/ial/Modem"
IAL_MODEM_IFACE = "org.ztos.ial.Modem1"

# MMModemState
MM_STATE_FAILED = -1
MM_STATE_UNKNOWN = 0
MM_STATE_INITIALIZING = 1
MM_STATE_LOCKED = 2
MM_STATE_DISABLED = 3
MM_STATE_ENABLED = 6
MM_STATE_SEARCHING = 7
MM_STATE_REGISTERED = 8
MM_STATE_CONNECTED = 11

# MMModemLock
MM_LOCK_UNKNOWN = 0
MM_LOCK_NONE = 1
MM_LOCK_SIM_PIN = 2
MM_LOCK_SIM_PUK = 4

# MMModemStateFailedReason
MM_FAILED_NONE = 0
MM_FAILED_SIM_ERROR = 3

# MMModemPowerState
MM_POWER_UNKNOWN = 0
MM_POWER_OFF = 1
MM_POWER_ON = 3

# MMModemAccessTechnology
MM_ACCESS_UNKNOWN = 0
MM_ACCESS_GSM = 1 << 1
MM_ACCESS_GPRS = 1 << 3
MM_ACCESS_EDGE = 1 << 4
MM_ACCESS_UMTS = 1 << 5
MM_ACCESS_HSDPA = 1 << 6
MM_ACCESS_HSUPA = 1 << 7
MM_ACCESS_HSPA = 1 << 8
MM_ACCESS_HSPA_PLUS = 1 << 9
MM_ACCESS_LTE = 1 << 14
MM_ACCESS_5GNR = 1 << 15

# MMModemCapability: GSM/UMTS + LTE
MM_CAPABILITY_GSM_UMTS = 1 << 2
MM_CAPABILITY_LTE = 1 << 3
MM_CAPABILITIES = MM_CAPABILITY_GSM_UMTS | MM_CAPABILITY_LTE

# MMModem3gppRegistrationState
MM_REG_IDLE = 0
MM_REG_HOME = 1
MM_REG_SEARCHING = 2
MM_REG_DENIED = 3
MM_REG_UNKNOWN = 4
MM_REG_ROAMING = 5

# Property signatures of the subset we export.
MODEM_PROPERTIES = {
    "Sim": "o",
    "SimSlots": "ao",
    "PrimarySimSlot": "u",
    "Bearers": "ao",
    "SupportedCapabilities": "au",
    "CurrentCapabilities": "u",
    "MaxBearers": "u",
    "MaxActiveBearers": "u",
    "MaxActiveMultiplexedBearers": "u",
    "Manufacturer": "s",
    "Model": "s",
    "Revision": "s",
    "Drivers": "as",
    "Plugin": "s",
    "PrimaryPort": "s",
    "Ports": "a(su)",
    "EquipmentIdentifier": "s",
    "UnlockRequired": "u",
    "UnlockRetries": "a{uu}",
    "State": "i",
    "StateFailedReason": "u",
    "AccessTechnologies": "u",
    "SignalQuality": "(ub)",
    "OwnNumbers": "as",
    "PowerState": "u",
    "SupportedModes": "a(uu)",
    "CurrentModes": "(uu)",
    "SupportedBands": "au",
    "CurrentBands": "au",
    "SupportedIpFamilies": "u",
}

MODEM3GPP_PROPERTIES = {
    "Imei": "s",
    "RegistrationState": "u",
    "OperatorCode": "s",
    "OperatorName": "s",
    "EnabledFacilityLocks": "u",
    "NetworkRejection": "a{sv}",
}

MANAGER_XML = """
<node>
  <interface name="org.freedesktop.ModemManager1">
    <method name="ScanDevices"/>
    <method name="SetLogging">
      <arg name="level" type="s" direction="in"/>
    </method>
    <property name="Version" type="s" access="read"/>
  </interface>
  <interface name="org.freedesktop.DBus.ObjectManager">
    <method name="GetManagedObjects">
      <arg name="objects" type="a{oa{sa{sv}}}" direction="out"/>
    </method>
    <signal name="InterfacesAdded">
      <arg name="object_path" type="o"/>
      <arg name="interfaces_and_properties" type="a{sa{sv}}"/>
    </signal>
    <signal name="InterfacesRemoved">
      <arg name="object_path" type="o"/>
      <arg name="interfaces" type="as"/>
    </signal>
  </interface>
</node>
"""

MODEM_XML = """
<node>
  <interface name="org.freedesktop.ModemManager1.Modem">
    <method name="Enable">
      <arg name="enable" type="b" direction="in"/>
    </method>
    <method name="ListBearers">
      <arg name="bearers" type="ao" direction="out"/>
    </method>
    <signal name="StateChanged">
      <arg name="old" type="i"/>
      <arg name="new" type="i"/>
      <arg name="reason" type="u"/>
    </signal>
    <property name="Sim" type="o" access="read"/>
    <property name="SimSlots" type="ao" access="read"/>
    <property name="PrimarySimSlot" type="u" access="read"/>
    <property name="Bearers" type="ao" access="read"/>
    <property name="SupportedCapabilities" type="au" access="read"/>
    <property name="CurrentCapabilities" type="u" access="read"/>
    <property name="MaxBearers" type="u" access="read"/>
    <property name="MaxActiveBearers" type="u" access="read"/>
    <property name="MaxActiveMultiplexedBearers" type="u" access="read"/>
    <property name="Manufacturer" type="s" access="read"/>
    <property name="Model" type="s" access="read"/>
    <property name="Revision" type="s" access="read"/>
    <property name="Drivers" type="as" access="read"/>
    <property name="Plugin" type="s" access="read"/>
    <property name="PrimaryPort" type="s" access="read"/>
    <property name="Ports" type="a(su)" access="read"/>
    <property name="EquipmentIdentifier" type="s" access="read"/>
    <property name="UnlockRequired" type="u" access="read"/>
    <property name="UnlockRetries" type="a{uu}" access="read"/>
    <property name="State" type="i" access="read"/>
    <property name="StateFailedReason" type="u" access="read"/>
    <property name="AccessTechnologies" type="u" access="read"/>
    <property name="SignalQuality" type="(ub)" access="read"/>
    <property name="OwnNumbers" type="as" access="read"/>
    <property name="PowerState" type="u" access="read"/>
    <property name="SupportedModes" type="a(uu)" access="read"/>
    <property name="CurrentModes" type="(uu)" access="read"/>
    <property name="SupportedBands" type="au" access="read"/>
    <property name="CurrentBands" type="au" access="read"/>
    <property name="SupportedIpFamilies" type="u" access="read"/>
  </interface>
  <interface name="org.freedesktop.ModemManager1.Modem.Modem3gpp">
    <property name="Imei" type="s" access="read"/>
    <property name="RegistrationState" type="u" access="read"/>
    <property name="OperatorCode" type="s" access="read"/>
    <property name="OperatorName" type="s" access="read"/>
    <property name="EnabledFacilityLocks" type="u" access="read"/>
    <property name="NetworkRejection" type="a{sv}" access="read"/>
  </interface>
</node>
"""


def _text(value, default=""):
    if value is None:
        return default
    return str(value)


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def access_technology_bits(value):
    """Map IAL Modem1.Technology (or a numeric MM bitmask) to MM access bits."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value) & 0xFFFFFFFF
    text = _text(value).strip().upper()
    if not text:
        return MM_ACCESS_UNKNOWN
    if text.isdigit():
        return int(text) & 0xFFFFFFFF
    table = {
        "5G": MM_ACCESS_5GNR,
        "5GNR": MM_ACCESS_5GNR,
        "NR": MM_ACCESS_5GNR,
        "4G": MM_ACCESS_LTE,
        "LTE": MM_ACCESS_LTE,
        "H+": MM_ACCESS_HSPA_PLUS,
        "HSPA+": MM_ACCESS_HSPA_PLUS,
        "HSPA_PLUS": MM_ACCESS_HSPA_PLUS,
        "H": MM_ACCESS_HSPA,
        "HSPA": MM_ACCESS_HSPA,
        "3.5G": MM_ACCESS_HSPA,
        "3.75G": MM_ACCESS_HSPA_PLUS,
        "3G": MM_ACCESS_UMTS,
        "UMTS": MM_ACCESS_UMTS,
        "HSDPA": MM_ACCESS_HSDPA,
        "HSUPA": MM_ACCESS_HSUPA,
        "E": MM_ACCESS_EDGE,
        "EDGE": MM_ACCESS_EDGE,
        "2.75G": MM_ACCESS_EDGE,
        "G": MM_ACCESS_GPRS,
        "GPRS": MM_ACCESS_GPRS,
        "2.5G": MM_ACCESS_GPRS,
        "GSM": MM_ACCESS_GSM,
        "2G": MM_ACCESS_GSM,
    }
    return table.get(text, MM_ACCESS_UNKNOWN)


def registration_state(value):
    text = _text(value).strip().lower()
    if text in ("home", "connected"):
        return MM_REG_HOME
    if text == "roaming":
        return MM_REG_ROAMING
    if text == "searching":
        return MM_REG_SEARCHING
    if text == "denied":
        return MM_REG_DENIED
    if text in ("", "none"):
        return MM_REG_IDLE
    return MM_REG_UNKNOWN


def modem_manager_state(raw):
    """Translate IAL Modem1 property values into ModemManager properties."""
    raw = raw or {}
    if not raw.get("Present", False):
        return {"Present": False}

    sim_state = _text(raw.get("SimState"), "absent").strip().lower() or "absent"
    powered = bool(raw.get("Powered", False))
    signal = _int(raw.get("Signal"), 0)
    signal = max(0, min(100, signal))
    operator = _text(raw.get("Operator"))
    technology = access_technology_bits(raw.get("Technology"))
    registration = registration_state(raw.get("Registration"))
    data_connected = bool(raw.get("DataConnected", False))

    if sim_state in ("absent", "error"):
        sim_path = "/"
    else:
        sim_path = SIM_PATH

    if sim_state == "pin":
        lock = MM_LOCK_SIM_PIN
    elif sim_state == "puk":
        lock = MM_LOCK_SIM_PUK
    elif sim_state in ("ready", "absent"):
        lock = MM_LOCK_NONE
    else:
        lock = MM_LOCK_UNKNOWN

    failed_reason = MM_FAILED_NONE
    if not powered:
        state = MM_STATE_DISABLED
        power_state = MM_POWER_OFF
    elif sim_state in ("pin", "puk"):
        state = MM_STATE_LOCKED
        power_state = MM_POWER_ON
    elif sim_state == "error":
        state = MM_STATE_FAILED
        failed_reason = MM_FAILED_SIM_ERROR
        power_state = MM_POWER_ON
    elif sim_state in ("ready", ""):
        power_state = MM_POWER_ON
        if registration in (MM_REG_HOME, MM_REG_ROAMING):
            state = MM_STATE_CONNECTED if data_connected else MM_STATE_REGISTERED
        elif registration in (MM_REG_SEARCHING, MM_REG_IDLE, MM_REG_DENIED):
            state = MM_STATE_SEARCHING
        else:
            state = MM_STATE_SEARCHING
    elif sim_state == "absent":
        power_state = MM_POWER_ON
        state = MM_STATE_ENABLED
    else:
        # Unknown/initialising SIM state: keep the indicator in the disabled
        # state until ztoscorenetworkingd reports the real value.
        power_state = MM_POWER_ON
        state = MM_STATE_INITIALIZING

    modem = {
        "Sim": sim_path,
        "SimSlots": [sim_path] if sim_path != "/" else ["/"],
        "PrimarySimSlot": 1 if sim_path != "/" else 0,
        "Bearers": [],
        "SupportedCapabilities": [MM_CAPABILITIES],
        "CurrentCapabilities": MM_CAPABILITIES,
        "MaxBearers": 1,
        "MaxActiveBearers": 1,
        "MaxActiveMultiplexedBearers": 0,
        "Manufacturer": "",
        "Model": "",
        "Revision": "",
        "Drivers": [],
        "Plugin": "bigos-wwan-bridge",
        "PrimaryPort": "",
        "Ports": [],
        "EquipmentIdentifier": "",
        "UnlockRequired": lock,
        "UnlockRetries": {},
        "State": state,
        "StateFailedReason": failed_reason,
        "AccessTechnologies": technology,
        "SignalQuality": (signal, bool(powered and sim_state not in ("absent", "error"))),
        "OwnNumbers": [],
        "PowerState": power_state,
        "SupportedModes": [],
        "CurrentModes": (0, 0),
        "SupportedBands": [],
        "CurrentBands": [],
        "SupportedIpFamilies": 3,
    }
    modem3gpp = {
        "Imei": "",
        "RegistrationState": registration,
        "OperatorCode": "",
        "OperatorName": operator,
        "EnabledFacilityLocks": 0,
        "NetworkRejection": {},
    }
    return {
        "Present": True,
        "SimPath": sim_path,
        "Modem": modem,
        "Modem3gpp": modem3gpp,
    }


def _log(text):
    print(f"bigos-wwan-bridge: {text}", file=sys.stderr, flush=True)


class WwanBridge:
    """Owns org.freedesktop.ModemManager1 and mirrors IAL Modem1 into it."""

    def __init__(self, connection, get_props, poll_ms=1000, log=_log):
        self.connection = connection
        self.get_props = get_props
        self.poll_ms = poll_ms
        self.log = log
        self.props = None
        self._root_ids = []
        self._object_ids = []
        self._registered = False
        self._read_failed = False
        self._timeout = None

        import gi
        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib
        self.Gio = Gio
        self.GLib = GLib
        self._root_nodes = Gio.DBusNodeInfo.new_for_xml(MANAGER_XML)
        modem_node = Gio.DBusNodeInfo.new_for_xml(MODEM_XML)
        self._modem_ifaces = {iface.name: iface for iface in modem_node.interfaces}

    # ---- variants / D-Bus property tables ----
    def _variant(self, signature, value):
        return self.GLib.Variant(signature, value)

    def _iface_variants(self, iface):
        if iface == MODEM_IFACE:
            values = self.props["Modem"]
            specs = MODEM_PROPERTIES
        elif iface == MODEM3GPP_IFACE:
            values = self.props["Modem3gpp"]
            specs = MODEM3GPP_PROPERTIES
        else:
            return {}
        return {name: self._variant(sig, values[name]) for name, sig in specs.items()}

    def _managed_objects(self):
        if not self.props or not self.props.get("Present"):
            return {}
        return {
            MODEM_PATH: {
                MODEM_IFACE: self._iface_variants(MODEM_IFACE),
                MODEM3GPP_IFACE: self._iface_variants(MODEM3GPP_IFACE),
            },
        }

    # ---- registration / dispatch ----
    def start(self):
        for iface in self._root_nodes.interfaces:
            self._root_ids.append(
                self.connection.register_object(
                    MM_PATH, iface, self._root_method, self._root_get_prop, None))
        self._poll()
        self._timeout = self.GLib.timeout_add(self.poll_ms, self._poll)

    def stop(self):
        if self._timeout is not None:
            self.GLib.source_remove(self._timeout)
            self._timeout = None
        self._unregister_objects(emit=False)
        for reg_id in self._root_ids:
            self.connection.unregister_object(reg_id)
        self._root_ids = []

    def _root_method(self, connection, sender, path, iface, method, params, invocation):
        if iface == MM_MANAGER_IFACE:
            if method in ("ScanDevices", "SetLogging"):
                invocation.return_value(None)
                return
        if iface == OBJECT_MANAGER_IFACE and method == "GetManagedObjects":
            try:
                invocation.return_value(
                    self.GLib.Variant("(a{oa{sa{sv}}})", (self._managed_objects(),)))
            except Exception as exc:  # pragma: no cover - defensive
                self.log(f"GetManagedObjects failed: {exc}")
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.Failed", str(exc))
            return
        invocation.return_dbus_error(
            "org.freedesktop.DBus.Error.UnknownMethod", method)

    def _root_get_prop(self, connection, sender, path, iface, prop):
        if iface == MM_MANAGER_IFACE and prop == "Version":
            return self._variant("s", "1.24.2")
        return None

    def _object_get_prop(self, connection, sender, path, iface, prop):
        if path == MODEM_PATH:
            if iface == MODEM_IFACE:
                return self._variant(MODEM_PROPERTIES[prop], self.props["Modem"][prop])
            if iface == MODEM3GPP_IFACE:
                return self._variant(MODEM3GPP_PROPERTIES[prop], self.props["Modem3gpp"][prop])
        return None

    def _object_method(self, connection, sender, path, iface, method, params, invocation):
        if path == MODEM_PATH and iface == MODEM_IFACE:
            if method == "ListBearers":
                invocation.return_value(self.GLib.Variant("(ao)", ([],)))
                return
            if method == "Enable":
                invocation.return_dbus_error(
                    "org.freedesktop.ModemManager1.Error.Core.Unsupported",
                    "radio control is not part of the status bridge")
                return
        invocation.return_dbus_error(
            "org.freedesktop.DBus.Error.UnknownMethod", method)

    def _register_objects(self):
        if self._registered:
            return
        for name, iface_info in self._modem_ifaces.items():
            self._object_ids.append(
                self.connection.register_object(
                    MODEM_PATH, iface_info,
                    self._object_method, self._object_get_prop, None))
        self._registered = True
        modem_ifaces = {
            MODEM_IFACE: self._iface_variants(MODEM_IFACE),
            MODEM3GPP_IFACE: self._iface_variants(MODEM3GPP_IFACE),
        }
        self.connection.emit_signal(
            None, MM_PATH, OBJECT_MANAGER_IFACE, "InterfacesAdded",
            self.GLib.Variant("(oa{sa{sv}})", (MODEM_PATH, modem_ifaces)))

    def _unregister_objects(self, emit=True):
        if not self._registered:
            return
        if emit:
            self.connection.emit_signal(
                None, MM_PATH, OBJECT_MANAGER_IFACE, "InterfacesRemoved",
                self.GLib.Variant("(oas)", (
                    MODEM_PATH, [MODEM_IFACE, MODEM3GPP_IFACE])))
        for reg_id in self._object_ids:
            self.connection.unregister_object(reg_id)
        self._object_ids = []
        self._registered = False

    def _emit_changed(self, path, iface, old, new, specs):
        changed = {}
        for name, sig in specs.items():
            if old.get(name) != new.get(name):
                changed[name] = self._variant(sig, new[name])
        if not changed:
            return
        self.connection.emit_signal(
            None, path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            self.GLib.Variant("(sa{sv}as)", (iface, changed, [])))

    def apply(self, raw):
        new = modem_manager_state(raw)
        old = self.props
        self.props = new
        if not new.get("Present"):
            self._unregister_objects()
            return
        if not self._registered or not old or not old.get("Present"):
            self._register_objects()
            return
        for path, iface, key, specs in (
            (MODEM_PATH, MODEM_IFACE, "Modem", MODEM_PROPERTIES),
            (MODEM_PATH, MODEM3GPP_IFACE, "Modem3gpp", MODEM3GPP_PROPERTIES),
        ):
            self._emit_changed(path, iface, old[key], new[key], specs)
        if old["Modem"]["State"] != new["Modem"]["State"]:
            self.connection.emit_signal(
                None, MODEM_PATH, MODEM_IFACE, "StateChanged",
                self.GLib.Variant("(iiu)", (
                    int(old["Modem"]["State"]), int(new["Modem"]["State"]), 0)))

    def _poll(self):
        try:
            raw = self.get_props()
        except Exception as exc:  # IAL may still be starting or restarting.
            if not self._read_failed:
                self.log(f"reading {IAL_BUS_NAME} {IAL_MODEM_PATH} failed: {exc}")
                self._read_failed = True
            return True
        if self._read_failed:
            self.log("ztOSIAL Modem1 is readable again")
            self._read_failed = False
        try:
            self.apply(raw)
        except Exception:  # pragma: no cover - defensive
            self.log("updating ModemManager objects failed:\n" + traceback.format_exc())
        return True


def read_ial_modem(connection, timeout_ms=1000):
    """Read all org.ztos.ial.Modem1 properties from ztos-iald."""
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    reply = connection.call_sync(
        IAL_BUS_NAME, IAL_MODEM_PATH, "org.freedesktop.DBus.Properties",
        "GetAll", GLib.Variant("(s)", (IAL_MODEM_IFACE,)), None,
        Gio.DBusCallFlags.NONE, timeout_ms, None)
    return reply.unpack()[0]


def main(argv=None):
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    bus_type = Gio.BusType.SYSTEM
    if os.environ.get("BIGOS_WWAN_BUS") == "session":
        bus_type = Gio.BusType.SESSION
    try:
        connection = Gio.bus_get_sync(bus_type, None)
    except Exception as exc:
        _log(f"cannot connect to system bus: {exc}")
        return 1

    bridge = WwanBridge(connection, lambda: read_ial_modem(connection))
    loop = GLib.MainLoop()
    state = {"acquired": False}

    def on_name_acquired(_connection, name):
        state["acquired"] = True
        _log(f"serving {name} from {IAL_BUS_NAME} Modem1")

    def on_name_lost(_connection, name):
        _log(f"lost or could not acquire {name}")
        loop.quit()

    bridge.start()
    owner_id = Gio.bus_own_name_on_connection(
        connection, MM_BUS_NAME, Gio.BusNameOwnerFlags.NONE,
        on_name_acquired, on_name_lost)

    def quit_handler(*_):
        loop.quit()
        return GLib.SOURCE_REMOVE

    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        add_signal = GLibUnix.signal_add
    except (ImportError, ValueError):
        add_signal = GLib.unix_signal_add
    add_signal(GLib.PRIORITY_DEFAULT, signal.SIGTERM, quit_handler)
    add_signal(GLib.PRIORITY_DEFAULT, signal.SIGINT, quit_handler)
    try:
        loop.run()
    finally:
        Gio.bus_unown_name(owner_id)
        bridge.stop()
    return 0 if state["acquired"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
