"""Tests for push, per-address, capability and alarm handling."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "custom_components" / "ae200"

custom_components = sys.modules.setdefault(
    "custom_components", types.ModuleType("custom_components")
)
custom_components.__path__ = [str(ROOT / "custom_components")]
ae200_package = sys.modules.setdefault(
    "custom_components.ae200", types.ModuleType("custom_components.ae200")
)
ae200_package.__path__ = [str(PACKAGE)]


def load(name: str):
    full_name = f"custom_components.ae200.{name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    spec = importlib.util.spec_from_file_location(full_name, PACKAGE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


const = load("const")
protocol = load("protocol")
models = load("models")


def P():
    """The protocol module the coordinator actually imported."""

    return sys.modules["custom_components.ae200.protocol"]


def packet(command: str, body: str) -> str:
    return (
        f"<Packet><Command>{command}</Command>"
        f"<DatabaseManager>{body}</DatabaseManager></Packet>"
    )


class RequestTests(unittest.TestCase):
    def test_status_attributes_exclude_rejected_and_blank(self):
        attrs = set(const.STATUS_ATTRIBUTES)
        self.assertIn("AirDirItem", attrs)
        for rejected in ("AirDirectionItem", "AISmartStart", "DriveStatus"):
            self.assertNotIn(rejected, attrs)
        for blank in ("OutdoorTemp", "Occupancy", "InletHumidity", "CoolMin", "HeatMax"):
            self.assertNotIn(blank, attrs)

    def test_indoor_address_request(self):
        payload = protocol.build_address_request(
            ["3", "36"], const.INDOOR_ADDRESS_ATTRIBUTES
        )
        nodes = ET.fromstring(payload).findall("./DatabaseManager/Mnet")
        self.assertEqual([n.get("Address") for n in nodes], ["3", "36"])
        self.assertEqual(nodes[0].get("ThermoStatus"), "*")
        self.assertIsNone(nodes[0].get("DefrostStatus"))
        self.assertEqual(ET.fromstring(payload).findtext("./Command"), "getRequest")

    def test_address_request_rejects_injection(self):
        with self.assertRaises(protocol.AE200ProtocolError):
            protocol.build_address_request(['1" Drive="ON'], ["ErrorSign"])
        with self.assertRaises(protocol.AE200ProtocolError):
            protocol.build_address_request(["1"], ['Bad Attr'])

    def test_all_new_requests_are_get_only(self):
        payloads = [
            protocol.build_system_data_request(),
            protocol.build_alarm_status_request(),
            protocol.build_alarm_history_request(2),
            protocol.build_ref_system_request("51"),
            protocol.build_group_kind_request(["1"]),
            protocol.build_address_request(["0"], ["Model"]),
        ]
        for payload in payloads:
            self.assertEqual(ET.fromstring(payload).findtext("./Command"), "getRequest")

    def test_alarm_requests_shape(self):
        root = ET.fromstring(protocol.build_alarm_history_request(2))
        node = root.find("./DatabaseManager/Alarm/AlarmList")
        self.assertEqual(node.get("PriorityLevel"), "2")
        root = ET.fromstring(protocol.build_ref_system_request("51"))
        self.assertEqual(
            root.find("./DatabaseManager/Mnet/RefSystemList").get("OcAddress"), "51"
        )

    def test_air_direction_write_accepts_mid_positions(self):
        _, normalised = protocol.build_set_request("1", {"AirDirection": "mid1"})
        self.assertEqual(normalised["AirDirection"], "MID1")


class ParseTests(unittest.TestCase):
    def test_notify_splits_group_and_address_frames(self):
        text = packet(
            "notifyRequest",
            '<Mnet Group="36" InletTemp="24.8" />'
            '<Mnet Address="3" ThermoStatus="ON" />'
            '<Mnet Address="36" Group="36" SaveValue="100" />',
        )
        notify = protocol.parse_notify(text)
        self.assertEqual(notify.groups, {"36": {"InletTemp": "24.8"}})
        self.assertEqual(
            notify.addresses,
            {"3": {"ThermoStatus": "ON"}, "36": {"SaveValue": "100"}},
        )

    def test_non_notify_frames_ignored(self):
        self.assertIsNone(protocol.parse_notify(packet("getResponse", "<Mnet Group='1' />")))
        self.assertIsNone(protocol.parse_notify("not xml"))

    def test_system_data(self):
        info = protocol.parse_system_data(
            packet(
                "getResponse",
                '<SystemData Version="1.00" Model="AE-200E" VersionIF="1.2" '
                'Name="Test" Number="SERIAL-002" />',
            )
        )
        self.assertEqual(info.serial, "SERIAL-002")
        self.assertEqual(info.version, "1.00")
        self.assertEqual(info.model, "AE-200E")

    def test_system_data_missing(self):
        with self.assertRaises(protocol.AE200ProtocolError):
            protocol.parse_system_data(packet("getResponse", "<Other />"))

    def test_address_status_and_units(self):
        records = protocol.parse_address_status(
            packet(
                "getResponse",
                '<Mnet Address="0" Model="SC" />'
                '<Mnet Address="1" Model="IC" Group="1" />'
                '<Mnet Address="51" Model="OC" />'
                '<Mnet Address="52" Model="NONE" />',
            )
        )
        units = protocol.build_units(records)
        self.assertEqual(sorted(units), ["0", "1", "51"])
        self.assertEqual(units["51"].model, "OC")

    def test_alarms(self):
        alarms = protocol.parse_alarms(
            packet(
                "getResponse",
                '<Mnet><AlarmStatusList>'
                '<AlarmStatusRecord Address="0" AlarmCode="6920" />'
                "</AlarmStatusList></Mnet>",
            )
        )
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0].code, "6920")
        self.assertEqual(alarms[0].text, "Communication error - No response")

    def test_ref_system(self):
        members = protocol.parse_ref_system(
            packet(
                "getResponse",
                '<Mnet><RefSystemList OcAddress="51">'
                '<RefSystemRecord OcAddress="51" Address="1" Model="IC" />'
                '<RefSystemRecord OcAddress="51" Address="2" Model="IC" />'
                "</RefSystemList></Mnet>",
            )
        )
        self.assertEqual(members, ["1", "2"])


class CapabilityTests(unittest.TestCase):
    def caps(self, **attrs):
        return models.GroupCapabilities(attrs)

    def test_unknown_capabilities_fall_back(self):
        caps = self.caps()
        self.assertFalse(caps.known)
        self.assertIsNone(caps.fan_speeds)
        self.assertIsNone(caps.temp_range("COOL"))
        self.assertEqual(
            models.hvac_mode_names(caps), ("off", "cool", "heat", "auto")
        )
        self.assertEqual(
            models.hvac_mode_names(caps, seen_raw_modes=frozenset({"DRY"}), force_fan=True),
            ("off", "cool", "heat", "auto", "dry", "fan_only"),
        )

    def test_modes_from_capabilities(self):
        caps = self.caps(AutoModeSW="DISABLE", DryModeSW="ENABLE", FanModeSW="ENABLE")
        self.assertEqual(
            models.hvac_mode_names(caps), ("off", "cool", "heat", "dry", "fan_only")
        )

    def test_fan_speeds(self):
        self.assertEqual(
            self.caps(FanSpeedSW="4STAGES", FanAutoSW="ENABLE").fan_speeds,
            ("AUTO", "LOW", "MID1", "MID2", "HIGH"),
        )
        self.assertEqual(
            self.caps(FanSpeedSW="2STAGES", FanAutoSW="DISABLE").fan_speeds,
            ("LOW", "HIGH"),
        )

    def test_current_value_always_offered(self):
        caps = self.caps(FanSpeedSW="2STAGES")
        self.assertEqual(models.fan_mode_options(caps, "MID2"), ["LOW", "HIGH", "MID2"])

    def test_air_directions(self):
        caps = self.caps(AirStageSW="5STAGES", AirAutoSW="ENABLE", SwingSW="ENABLE")
        self.assertEqual(
            caps.air_directions,
            ("AUTO", "HORIZONTAL", "MID0", "MID1", "MID2", "VERTICAL", "SWING"),
        )
        self.assertEqual(
            self.caps(AirStageSW="4STAGES", SwingSW="DISABLE").air_directions,
            ("HORIZONTAL", "MID0", "MID1", "VERTICAL"),
        )

    def test_temp_ranges(self):
        caps = self.caps(
            TempRange1Low1="19", TempRange1High1="30",
            TempRange1Low2="19", TempRange1High2="28",
            TempRange1Low3="17", TempRange1High3="28",
        )
        self.assertEqual(caps.temp_range("COOL"), (19.0, 30.0))
        self.assertEqual(caps.temp_range("HEAT"), (19.0, 28.0))
        self.assertEqual(caps.temp_range("AUTOCOOL"), (19.0, 28.0))

    def test_half_degree(self):
        self.assertIs(self.caps(TempDetail="ENABLE").half_degree, True)
        self.assertIs(self.caps(TempDetail="DISABLE").half_degree, False)
        self.assertIsNone(self.caps().half_degree)


class HvacActionTests(unittest.TestCase):
    def test_action_uses_thermostatus(self):
        f = models.hvac_action_name
        self.assertEqual(f("OFF", "COOL", "ON"), "off")
        self.assertEqual(f("ON", "COOL", "ON"), "cooling")
        self.assertEqual(f("ON", "COOL", "OFF"), "idle")
        self.assertEqual(f("ON", "HEAT", "ON"), "heating")
        self.assertEqual(f("ON", "AUTOHEAT", "ON"), "heating")
        self.assertEqual(f("ON", "AUTOCOOL", "OFF"), "idle")
        self.assertIsNone(f("ON", "AUTO", "ON"))
        self.assertEqual(f("ON", "DRY", "OFF"), "drying")
        self.assertEqual(f("ON", "FAN", "OFF"), "fan")

    def test_action_without_thermostatus_is_legacy_inference(self):
        f = models.hvac_action_name
        self.assertEqual(f("ON", "COOL", None), "cooling")
        self.assertEqual(f("ON", "AUTO", None), "idle")

    def _data(self, addresses, units=None):
        return models.AE200Data(groups={}, statuses={}, addresses=addresses, units=units or {})

    def test_thermo_lookup_by_group_attribute(self):
        data = self._data({"5": {"Group": "9", "ThermoStatus": "ON"}})
        self.assertEqual(data.thermo_status("9"), "ON")
        self.assertIsNone(data.thermo_status("5"))

    def test_thermo_lookup_falls_back_to_same_number(self):
        data = self._data({"7": {"ThermoStatus": "OFF"}})
        self.assertEqual(data.thermo_status("7"), "OFF")

    def test_outdoor_address_is_never_a_group_member(self):
        units = {"51": protocol.AE200Unit("51", "OC")}
        data = self._data({"51": {"ThermoStatus": "ON"}}, units)
        self.assertIsNone(data.thermo_status("51"))


class FakeWebSocket:
    def __init__(self, frames, sent):
        self._frames = list(frames)
        self.sent = sent

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send_str(self, text):
        self.sent.append(text)

    async def receive(self, timeout=None):
        if self._frames:
            delay, frame = self._frames.pop(0)
            await asyncio.sleep(delay)
            return frame
        # Idle: honour the timeout like aiohttp does.
        await asyncio.sleep(timeout if timeout is not None else 3600)
        raise TimeoutError


def text_frame(text):
    return types.SimpleNamespace(type=protocol.WSMsgType.TEXT, data=text)


class ListenerTests(unittest.IsolatedAsyncioTestCase):
    async def test_delivers_pushes_and_sends_keepalive_despite_traffic(self):
        sent: list[str] = []
        pushes = []
        push = packet("notifyRequest", '<Mnet Group="1" InletTemp="21.5" />')
        # Frames arrive every 0.04 s, which is faster than the keepalive.
        frames = [(0.04, text_frame(push)) for _ in range(10)]
        sockets = [FakeWebSocket(frames, sent)]
        client = types.SimpleNamespace(
            host="x", _connect=lambda receive_timeout=None: sockets.pop(0)
        )
        listener = protocol.AE200Listener(
            client, pushes.append, lambda: "PING", keepalive=0.15
        )
        task = asyncio.create_task(listener.run())
        await asyncio.sleep(0.5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertGreaterEqual(len(pushes), 5)
        self.assertEqual(pushes[0].groups, {"1": {"InletTemp": "21.5"}})
        self.assertGreaterEqual(sent.count("PING"), 2)

    async def test_reconnects_after_close(self):
        sent: list[str] = []
        closed = types.SimpleNamespace(type=protocol.WSMsgType.CLOSED, data=None)
        push = packet("notifyRequest", '<Mnet Address="3" ThermoStatus="ON" />')
        sockets = [
            FakeWebSocket([(0, closed)], sent),
            FakeWebSocket([(0, text_frame(push))], sent),
        ]
        pushes, states = [], []
        client = types.SimpleNamespace(
            host="x", _connect=lambda receive_timeout=None: sockets.pop(0)
        )
        with mock.patch.object(protocol, "LISTENER_BACKOFF_MIN", 0.01):
            listener = protocol.AE200Listener(
                client, pushes.append, lambda: None, states.append, keepalive=5
            )
            task = asyncio.create_task(listener.run())
            await asyncio.sleep(0.3)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(pushes[0].addresses, {"3": {"ThermoStatus": "ON"}})
        self.assertEqual(states[:3], [True, False, True])

    async def test_handler_errors_do_not_kill_listener(self):
        push = packet("notifyRequest", '<Mnet Group="1" Drive="ON" />')
        sockets = [FakeWebSocket([(0, text_frame(push)), (0, text_frame(push))], [])]
        calls = []

        def boom(notify):
            calls.append(notify)
            raise RuntimeError("bad handler")

        client = types.SimpleNamespace(
            host="x", _connect=lambda receive_timeout=None: sockets.pop(0)
        )
        listener = protocol.AE200Listener(client, boom, lambda: None, keepalive=5)
        task = asyncio.create_task(listener.run())
        await asyncio.sleep(0.2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(calls), 2)


class CoordinatorPushTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        try:
            from homeassistant.core import HomeAssistant  # noqa: F401
        except ImportError:
            self.skipTest("Home Assistant is not installed")
        self.coordinator_module = load("coordinator")

    async def test_push_merges_without_rescheduling_poll(self):
        from homeassistant.core import HomeAssistant

        hass = HomeAssistant("/tmp")
        entry = mock.MagicMock()
        entry.options = {}
        entry.data = {}
        client = mock.MagicMock()
        coordinator = self.coordinator_module.AE200Coordinator(hass, entry, client)
        coordinator.groups = {"1": P().AE200Group("1", "Office")}
        coordinator.units = {"1": P().AE200Unit("1", "IC")}
        coordinator.addresses = {"1": {"Group": "1", "ThermoStatus": "OFF"}}
        coordinator.data = coordinator._build_data(
            statuses={"1": {"InletTemp": "20.0", "Drive": "ON"}},
            stale_groups=frozenset({"1"}),
        )
        updates = []
        coordinator.async_add_listener(lambda: updates.append(1))

        with mock.patch.object(coordinator, "_schedule_refresh") as schedule:
            coordinator._handle_notify(
                P().AE200Notify(
                    groups={"1": {"InletTemp": "24.8"}, "99": {"InletTemp": "1"}},
                    addresses={"1": {"ThermoStatus": "ON"}, "77": {"ThermoStatus": "ON"}},
                )
            )
            schedule.assert_not_called()

        self.assertEqual(coordinator.data.statuses["1"]["InletTemp"], "24.8")
        self.assertEqual(coordinator.data.statuses["1"]["Drive"], "ON")
        self.assertNotIn("99", coordinator.data.statuses)
        self.assertNotIn("77", coordinator.addresses)
        self.assertEqual(coordinator.data.thermo_status("1"), "ON")
        self.assertEqual(coordinator.data.stale_groups, frozenset())
        self.assertTrue(updates)
        await coordinator.async_shutdown()


class FakeClient:
    """Canned controller: one indoor group, one OC, one BC, one empty slot."""

    host = "fake"

    def __init__(self):
        self.calls = []

    async def async_discover_groups(self):
        return {"1": P().AE200Group("1", "Office")}

    async def async_get_status(self, group_ids):
        return P().parse_status(
            packet("getResponse", '<Mnet Group="1" Drive="ON" Mode="COOL" InletTemp="22" />')
        )

    async def async_get_system_data(self):
        return P().AE200SystemInfo("AE-200E", "1.00", None, "Test", "SERIAL-001")

    async def async_get_group_kinds(self, group_ids):
        return {"1": {"FanSpeedSW": "3STAGES", "AutoModeSW": "DISABLE"}}

    async def async_get_addresses(self, addresses, attributes):
        addresses = list(addresses)
        self.calls.append((addresses, tuple(attributes)))
        if len(addresses) > 50:
            return P().parse_address_status(packet("getResponse", (
                '<Mnet Address="1" Model="IC" Group="1" />'
                '<Mnet Address="51" Model="OC" />'
                '<Mnet Address="60" Model="BC" />'
                '<Mnet Address="61" Model="NONE" />')))
        if "ThermoStatus" in attributes:
            assert addresses == ["1"], addresses  # indoor only
            return {"1": {"Address": "1", "ThermoStatus": "ON", "Group": "1"}}
        if "DefrostStatus" in attributes:
            assert addresses == ["51"]
            return {"51": {"Address": "51", "ErrorSign": "OFF", "DefrostStatus": "ON"}}
        assert addresses == ["60"]
        return {"60": {"Address": "60", "ErrorSign": "OFF"}}

    async def async_get_active_alarms(self):
        return [P().AE200Alarm({"Address": "0", "AlarmCode": "6920"})]

    async def async_get_alarm_history(self, level):
        if level == 0:
            return [P().AE200Alarm({"Address": "0", "AlarmCode": "6920", "StartTime": "2026-01-02"})]
        return [P().AE200Alarm({"Address": "9", "AlarmCode": "2502", "StartTime": "2026-03-04"})]

    async def async_get_ref_system(self, oc):
        return ["1"]


class CoordinatorPollTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_poll_collects_everything(self):
        try:
            from homeassistant.core import HomeAssistant
        except ImportError:
            self.skipTest("Home Assistant is not installed")
        coordinator_module = load("coordinator")
        hass = HomeAssistant("/tmp")
        entry = mock.MagicMock()
        entry.options = {}
        entry.data = {}
        coordinator = coordinator_module.AE200Coordinator(hass, entry, FakeClient())

        data = await coordinator._async_update_data()

        self.assertEqual(data.system_info.serial, "SERIAL-001")
        self.assertEqual(sorted(data.units), ["1", "51", "60"])
        self.assertEqual(data.thermo_status("1"), "ON")
        self.assertEqual(data.ref_systems, {"1": "51"})
        self.assertEqual(data.addresses["51"]["DefrostStatus"], "ON")
        self.assertEqual(data.capabilities["1"].fan_speeds, ("LOW", "MID1", "HIGH"))
        self.assertEqual(len(data.active_alarms), 1)
        self.assertEqual(data.last_alarm.code, "2502")
        entry.entry_id = "entry-1"
        self.assertEqual(coordinator.uid, "entry-1")
        entry.data = {"serial": "SERIAL-001"}
        self.assertEqual(coordinator.uid, "SERIAL-001")
        await coordinator.async_shutdown()

    async def test_extras_failure_does_not_fail_poll(self):
        try:
            from homeassistant.core import HomeAssistant
        except ImportError:
            self.skipTest("Home Assistant is not installed")
        coordinator_module = load("coordinator")
        hass = HomeAssistant("/tmp")
        entry = mock.MagicMock()
        entry.options = {}
        entry.data = {}
        client = FakeClient()

        async def fail(*args, **kwargs):
            raise P().AE200ProtocolError("nope")

        for name in ("async_get_system_data", "async_get_group_kinds",
                     "async_get_addresses", "async_get_active_alarms",
                     "async_get_alarm_history", "async_get_ref_system"):
            setattr(client, name, fail)
        coordinator = coordinator_module.AE200Coordinator(hass, entry, client)
        data = await coordinator._async_update_data()
        self.assertEqual(data.statuses["1"]["InletTemp"], "22")
        self.assertIsNone(data.system_info)
        self.assertEqual(data.units, {})
        await coordinator.async_shutdown()


class EntitySmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_entities_read_new_data(self):
        try:
            from homeassistant.core import HomeAssistant
        except ImportError:
            self.skipTest("Home Assistant is not installed")
        coordinator_module = load("coordinator")
        hass = HomeAssistant("/tmp")
        entry = mock.MagicMock()
        entry.options = {}
        entry.data = {"serial": "SERIAL-001"}
        coordinator = coordinator_module.AE200Coordinator(hass, entry, FakeClient())
        coordinator.data = await coordinator._async_update_data()
        coordinator.client.host = "192.0.2.10"

        climate = importlib.import_module("custom_components.ae200.climate")
        sensor = importlib.import_module("custom_components.ae200.sensor")
        binary = importlib.import_module("custom_components.ae200.binary_sensor")

        group = coordinator.data.groups["1"]
        entity = climate.AE200ClimateEntity(coordinator, coordinator.uid, group)
        self.assertEqual(entity.unique_id, "SERIAL-001_group_1_climate")
        self.assertEqual(entity.hvac_action.value, "cooling")
        self.assertEqual(entity.fan_modes, ["LOW", "MID1", "HIGH"])
        self.assertNotIn("auto", [m.value for m in entity.hvac_modes])
        self.assertIn("dry", [m.value for m in entity.hvac_modes])
        # No temperature ranges reported by the fake: option fallback.
        self.assertEqual((entity.min_temp, entity.max_temp), (16.0, 30.0))
        attrs = entity.extra_state_attributes
        self.assertEqual(attrs["refrigerant_system_outdoor_address"], "51")
        self.assertFalse(attrs["hvac_action_is_inferred"])

        unit = coordinator.data.units["51"]
        defrost = binary.AE200UnitDefrostSensor(coordinator, coordinator.uid, unit)
        problem = binary.AE200UnitProblemSensor(coordinator, coordinator.uid, unit)
        self.assertIs(defrost.is_on, True)
        self.assertIs(problem.is_on, False)
        self.assertEqual(defrost.unique_id, "SERIAL-001_unit_51_defrost")

        active = sensor.AE200ActiveAlarmSensor(coordinator, coordinator.uid, "T")
        last = sensor.AE200LastAlarmSensor(coordinator, coordinator.uid, "T")
        self.assertEqual(active.native_value, 1)
        self.assertEqual(active.extra_state_attributes["alarms"][0]["AlarmCode"], "6920")
        self.assertIn("2502", last.native_value)
        info = last.device_info
        self.assertEqual(info["serial_number"], "SERIAL-001")
        self.assertEqual(info["sw_version"], "1.00")

        listener = binary.AE200ListenerBinarySensor(coordinator, coordinator.uid, "T")
        self.assertIs(listener.is_on, False)
        await coordinator.async_shutdown()


if __name__ == "__main__":
    unittest.main()


class IdMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_migration_keeps_old_entity_and_drops_duplicate(self):
        try:
            from homeassistant.core import HomeAssistant
            from homeassistant.helpers import device_registry as dr
            from homeassistant.helpers import entity_registry as er
        except ImportError:
            self.skipTest("Home Assistant is not installed")
        spec = importlib.util.spec_from_file_location(
            "custom_components.ae200._setup", PACKAGE / "__init__.py"
        )
        init = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = init
        spec.loader.exec_module(init)
        hass = HomeAssistant("/tmp")
        registry = er.EntityRegistry(hass)
        await registry.async_load()
        hass.data[er.DATA_REGISTRY] = registry
        entry = mock.MagicMock()
        entry.entry_id = "entryid"
        entry.data = {}

        old = registry.async_get_or_create(
            "climate", "ae200", "entryid_group_1_climate",
            config_entry=None, suggested_object_id="office",
        )
        dup = registry.async_get_or_create(
            "climate", "ae200", "SERIAL-001_group_1_climate",
            config_entry=None, suggested_object_id="office_2",
        )
        other = registry.async_get_or_create(
            "climate", "ae200", "entryid_group_2_climate", config_entry=None,
        )
        with mock.patch.object(
            er, "async_entries_for_config_entry",
            return_value=[old, other],
        ), mock.patch.object(
            dr, "async_entries_for_config_entry", return_value=[]
        ), mock.patch.object(dr, "async_get", return_value=mock.MagicMock()):
            await init._async_migrate_ids(hass, entry, "entryid", "SERIAL-001")

        self.assertEqual(
            registry.async_get(old.entity_id).unique_id, "SERIAL-001_group_1_climate"
        )
        self.assertEqual(old.entity_id, "climate.office")
        self.assertIsNone(registry.async_get(dup.entity_id))
        self.assertEqual(
            registry.async_get(other.entity_id).unique_id, "SERIAL-001_group_2_climate"
        )
        # Running again changes nothing.
        with mock.patch.object(
            er, "async_entries_for_config_entry", return_value=[]
        ), mock.patch.object(dr, "async_entries_for_config_entry", return_value=[]), \
             mock.patch.object(dr, "async_get", return_value=mock.MagicMock()):
            await init._async_migrate_ids(hass, entry, "entryid", "SERIAL-001")
