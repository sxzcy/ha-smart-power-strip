"""Comprehensive unit tests for Smart Power Strip v1.0.0 full-local features."""

from __future__ import annotations

import asyncio
import importlib
import json
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import test_fixes  # noqa: E402, F401
from homeassistant.components.climate import HVACAction, HVACMode  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.const import ATTR_TEMPERATURE, CONF_MAC, CONF_NAME, CONF_SCAN_INTERVAL  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

sps_init = importlib.import_module("custom_components.smart_power_strip")
sps_binary = importlib.import_module("custom_components.smart_power_strip.binary_sensor")
sps_const = importlib.import_module("custom_components.smart_power_strip.const")
sps_coordinator = importlib.import_module("custom_components.smart_power_strip.coordinator")
sps_diagnostics = importlib.import_module("custom_components.smart_power_strip.diagnostics")
sps_local = importlib.import_module("custom_components.smart_power_strip.local_server")
sps_number = importlib.import_module("custom_components.smart_power_strip.number")
sps_protocol = importlib.import_module("custom_components.smart_power_strip.protocol")
sps_sensor = importlib.import_module("custom_components.smart_power_strip.sensor")
sps_switch = importlib.import_module("custom_components.smart_power_strip.switch")

TEST_MAC = "AABBCCDDEEFF"
TEST_MAC_BYTES = bytes.fromhex(TEST_MAC)


def _make_base_state(mac: str = TEST_MAC) -> sps_protocol.DeviceState:
    return sps_protocol.DeviceState(
        mac=mac,
        channels={1: True, 2: False, 3: True, 4: True, 5: False, 6: True, 7: True},
        heating_status=True,
        heating_relay=True,
        water_temperature_c=26.5,
        heat_target_temperature_c=26.0,
        sterilizer_on=False,
        feed_summary_raw=0,
        power_w=0.0,
        warning_enabled=True,
        warning_low_temperature_c=20.0,
        warning_high_temperature_c=30.0,
        feed_enabled=False,
        feed_duration_minutes=10,
        feed_select_mask=0x10,
        feed_status_mask=0x00,
        raw_water_temperature_c=26.5,
        temp_calibration_offset_c=0.0,
        channel_timer_modes={
            1: sps_const.TIMER_MODE_MANUAL,
            2: sps_const.TIMER_MODE_MANUAL,
            3: sps_const.TIMER_MODE_MANUAL,
            4: sps_const.TIMER_MODE_AUTO_RECOVERY,
            5: sps_const.TIMER_MODE_SCHEDULE,
            6: sps_const.TIMER_MODE_MANUAL,
        },
        channel_timer_mode_raw={1: 0, 2: 0, 3: 0, 4: 1, 5: 8, 6: 0},
        channel_schedules={
            5: [sps_protocol.ScheduleSlot(1, False, 0, 0, 2, 30)],
        },
        channel_cycles={
            3: sps_protocol.CycleTimerConfig(0, 10, 0, 0, 20, 0),
        },
    )


class TestV1ProtocolCodecs(unittest.TestCase):
    """Verify all v1.0.0 binary frame builders, parsers, and safety clamps."""

    def test_feeding_channel_bitmasks_msb_mapping(self) -> None:
        self.assertEqual(sps_protocol.channel_bit_mask(1), 0x80)
        self.assertEqual(sps_protocol.channel_bit_mask(4), 0x10)
        self.assertEqual(sps_protocol.channel_bit_mask(6), 0x04)
        mask = sps_protocol.encode_feed_channel_mask({1: True, 4: True, 6: False})
        self.assertEqual(mask, 0x90)
        decoded = sps_protocol.decode_feed_channel_mask(mask)
        self.assertEqual(
            decoded,
            {1: True, 2: False, 3: False, 4: True, 5: False, 6: False},
        )
        with self.assertRaises(ValueError):
            sps_protocol.channel_bit_mask(7)

    def test_hot_water_frame_and_safety_clamp(self) -> None:
        frame = sps_protocol.build_hot_water_frame(TEST_MAC_BYTES, 26.5)
        self.assertEqual(len(frame), 19)
        self.assertEqual(frame[0:2], b"\x00\x0e")
        self.assertEqual(frame[14], 19)
        self.assertEqual(struct.unpack(">H", frame[15:17])[0], 265)
        with self.assertRaises(ValueError):
            sps_protocol.build_hot_water_frame(TEST_MAC_BYTES, 14.5)
        with self.assertRaises(ValueError):
            sps_protocol.build_hot_water_frame(TEST_MAC_BYTES, 34.5)

    def test_warning_frame_modes_and_validation(self) -> None:
        on_frame = sps_protocol.build_warning_frame(TEST_MAC_BYTES, mode=1)
        self.assertEqual(len(on_frame), 22)
        self.assertEqual(on_frame[15:20], b"\x01\x00\x00\x00\x00")

        thr_frame = sps_protocol.build_warning_frame(
            TEST_MAC_BYTES, mode=2, low_temp_c=22.5, high_temp_c=29.5
        )
        self.assertEqual(len(thr_frame), 22)
        mode, low, high = struct.unpack(">BHH", thr_frame[15:20])
        self.assertEqual((mode, low, high), (2, 225, 295))

        with self.assertRaises(ValueError):
            sps_protocol.build_warning_frame(
                TEST_MAC_BYTES, mode=2, low_temp_c=28.0, high_temp_c=27.0
            )

    def test_feed_trigger_on_and_off(self) -> None:
        on_f = sps_protocol.build_feed_trigger_frame(TEST_MAC_BYTES, enabled=True)
        off_f = sps_protocol.build_feed_trigger_frame(TEST_MAC_BYTES, enabled=False)
        self.assertEqual(on_f[15], 1)
        self.assertEqual(off_f[15], 0)
        self.assertEqual(len(off_f), 18)

    def test_feed_config_write_frame(self) -> None:
        frame = sps_protocol.build_feed_config_set_frame(
            TEST_MAC_BYTES, duration_minutes=15, select_mask=0x10, status_mask=0x00
        )
        self.assertEqual(len(frame), 24)
        self.assertEqual(frame[0:2], b"\x00\x15")
        self.assertEqual(frame[15:22], bytes([0x09, 15, 0x10, 0x00, 0, 0, 0]))
        with self.assertRaises(ValueError):
            sps_protocol.build_feed_config_set_frame(
                TEST_MAC_BYTES, duration_minutes=0, select_mask=0x10, status_mask=0
            )

    def test_temp_calibration_build_and_parse(self) -> None:
        set_frame = sps_protocol.build_temp_calibration_set_frame(
            TEST_MAC_BYTES, 26.2, raw_temp_c=26.5
        )
        self.assertEqual(len(set_frame), 24)
        self.assertEqual(set_frame[15], 0x0B)
        self.assertEqual(struct.unpack(">H", set_frame[16:18])[0], 262)
        self.assertEqual(set_frame[18:22], b"0000")

        reset_frame = sps_protocol.build_temp_calibration_set_frame(TEST_MAC_BYTES, None)
        self.assertEqual(struct.unpack(">H", reset_frame[16:18])[0], 0)
        self.assertEqual(reset_frame[18:22], b"0000")

        with self.assertRaises(ValueError):
            sps_protocol.build_temp_calibration_set_frame(
                TEST_MAC_BYTES, 32.0, raw_temp_c=26.5
            )

        # Parse negative offset reply (-0.3°C, raw 26.5°C)
        state = _make_base_state()
        reply = (
            bytes([0x01, 0x16])
            + TEST_MAC_BYTES * 2
            + bytes([25, 0x0B, 0x00, 3, 0x01, 0x09, 0, 0, 0, 0, 0])
        )
        updated = sps_protocol.apply_ext_reply_frame(state, reply)
        self.assertEqual(updated.temp_calibration_offset_c, -0.3)
        self.assertEqual(updated.raw_water_temperature_c, 26.5)

        # Parse positive offset reply (+0.4°C, raw 26.1°C)
        reply_pos = (
            bytes([0x01, 0x16])
            + TEST_MAC_BYTES * 2
            + bytes([25, 0x0B, 0x01, 4, 0x01, 0x05, 0, 0, 0, 0, 0])
        )
        updated_pos = sps_protocol.apply_ext_reply_frame(state, reply_pos)
        self.assertEqual(updated_pos.temp_calibration_offset_c, 0.4)
        self.assertEqual(updated_pos.raw_water_temperature_c, 26.1)

    def test_energy_placeholder_detection_and_real_values(self) -> None:
        state = _make_base_state()
        # Placeholder frame observed on live SW10 without metering IC
        placeholder_frame = (
            bytes([0x01, 0x16])
            + TEST_MAC_BYTES * 2
            + bytes([25, 0x08])
            + sps_protocol.ENERGY_PLACEHOLDER_BYTES
            + b"\x00\x00"
        )
        parsed_ph = sps_protocol.apply_ext_reply_frame(state, placeholder_frame)
        self.assertTrue(parsed_ph.energy_unsupported_placeholder)
        self.assertIsNone(parsed_ph.energy_today_kwh)
        self.assertIsNone(parsed_ph.energy_month_kwh)

        # Real metering frame: today=1.2 kWh, month=34.5 kWh, power=56.0 W
        real_frame = (
            bytes([0x01, 0x16])
            + TEST_MAC_BYTES * 2
            + bytes([25, 0x08])
            + struct.pack(">HHH", 12, 345, 560)
            + b"\x00\x00\x00"
        )
        parsed_real = sps_protocol.apply_ext_reply_frame(state, real_frame)
        self.assertFalse(parsed_real.energy_unsupported_placeholder)
        self.assertEqual(parsed_real.energy_today_kwh, 1.2)
        self.assertEqual(parsed_real.energy_month_kwh, 34.5)
        self.assertEqual(parsed_real.energy_power_w, 56.0)

    def test_hardware_timer_frames_and_parsers(self) -> None:
        state = _make_base_state()
        # Channel mode 0xF4 -> auto_recovery (0x01)
        mode_reply = (
            bytes([0x01, 0x16]) + TEST_MAC_BYTES * 2 + bytes([19, 0xF4, 0x01, 0, 0])
        )
        state = sps_protocol.apply_ext_reply_frame(state, mode_reply)
        self.assertEqual(state.channel_timer_modes[4], sps_const.TIMER_MODE_AUTO_RECOVERY)

        # Schedule list on ch5 (exact byte format observed on live SW10)
        sched_reply = (
            bytes([0x01, 0x16])
            + TEST_MAC_BYTES * 2
            + bytes([25, 0x05, 0x01, 0x01, 0x00, 0x00, 0x00, 0x02, 0x1E, 0, 0])
        )
        state = sps_protocol.apply_ext_reply_frame(state, sched_reply)
        self.assertEqual(len(state.channel_schedules[5]), 1)
        self.assertEqual(state.channel_schedules[5][0].window, "00:00-02:30")
        self.assertFalse(state.channel_schedules[5][0].enabled)

        # Cycle timer on ch3
        cycle_reply = (
            bytes([0x01, 0x16])
            + TEST_MAC_BYTES * 2
            + bytes([24, 0xE3, 0, 15, 30, 1, 0, 0, 0, 0])
        )
        state = sps_protocol.apply_ext_reply_frame(state, cycle_reply)
        self.assertEqual(state.channel_cycles[3].open_duration_str, "00:15:30")
        self.assertEqual(state.channel_cycles[3].close_duration_str, "01:00:00")

        # Builders
        auto_f = sps_protocol.build_auto_recovery_set_frame(TEST_MAC_BYTES, 4, True)
        self.assertEqual(auto_f[15:22], bytes([0xF4, 0, 1, 0, 0, 0, 0]))

        sched_f = sps_protocol.build_schedule_set_frame(
            TEST_MAC_BYTES,
            channel=2,
            slot=1,
            enabled=True,
            start_hour=8,
            start_minute=30,
            end_hour=18,
            end_minute=0,
        )
        self.assertEqual(sched_f[15:22], bytes([2, 1, 1, 8, 30, 18, 0]))

        cycle_f = sps_protocol.build_cycle_set_frame(
            TEST_MAC_BYTES, channel=3, open_minute=10, close_minute=20
        )
        self.assertEqual(cycle_f[15:22], bytes([0xE3, 0, 10, 0, 0, 20, 0]))

    def test_udp_provision_0x07_build_and_parse(self) -> None:
        frame = sps_protocol.build_provision_server_frame("192.0.2.2")
        self.assertEqual(len(frame), 39)
        self.assertEqual(frame[0:2], b"\x00\x07")
        self.assertEqual(frame[14], 39)
        self.assertEqual(frame[15:35], b"192.0.2.2".ljust(20, b"\x00"))
        self.assertEqual(frame[35:37], b"\xbb\xbb")

        with self.assertRaises(ValueError):
            sps_protocol.build_provision_server_frame("a" * 21)

        reply = (
            bytes([0x01, 0x07])
            + TEST_MAC_BYTES
            + b"\x00" * 6
            + bytes([20, 0x01, 0x0B, 0x4F, 0xEE, 0x3B])
        )
        parsed = sps_protocol.parse_provision_server_reply(reply)
        self.assertTrue(parsed.success)
        self.assertEqual(parsed.mac, TEST_MAC)
        self.assertEqual(parsed.vendor, 0x0B)
        self.assertEqual(parsed.hardware_type, 0x4F)


class TestV1EntitiesAndServices(unittest.IsolatedAsyncioTestCase):
    """Verify climate, number, binary_sensor, extended switch/sensor, and domain services."""

    def _make_coord(self, *, is_local: bool = True, connected: bool = True):
        hass = HomeAssistant()
        client = MagicMock()
        client.mac = TEST_MAC
        client.is_connected = connected
        coord = sps_coordinator.SmartStripCoordinator(
            hass,
            client,
            device_name="Test Strip",
            scan_interval=30,
            connection_mode=(
                sps_const.CONNECTION_MODE_LOCAL
                if is_local
                else sps_const.CONNECTION_MODE_CLOUD
            ),
        )
        coord.data = _make_base_state()
        return hass, coord

    async def test_heater_power_switch_inverted_wire_semantics(self) -> None:
        _, coord = self._make_coord()
        coord.async_set_relay = AsyncMock()

        heater_desc = next(d for d in sps_switch.SWITCHES if d.key == "heater_power")
        heater = sps_switch.SmartStripSwitch(coord, heater_desc)
        self.assertEqual(heater._attr_unique_id, f"{TEST_MAC}_heater_power")

        # Raw wire heating_relay=False (0 = HEAT mode) -> switch is_on=True
        coord.data.heating_relay = False
        self.assertTrue(heater.is_on)

        # Raw wire heating_relay=True (1 = COOL mode / cut-off) -> switch is_on=False
        coord.data.heating_relay = True
        self.assertFalse(heater.is_on)

        # turn_on sends relay 7 = False (wire 0); turn_off sends relay 7 = True (wire 1)
        await heater.async_turn_on()
        coord.async_set_relay.assert_awaited_once_with(7, False)

        coord.async_set_relay.reset_mock()
        await heater.async_turn_off()
        coord.async_set_relay.assert_awaited_once_with(7, True)

    async def test_number_entities_validation_and_writes(self) -> None:
        _, coord = self._make_coord()
        coord.async_set_heat_target_temperature = AsyncMock()
        coord.async_set_temperature_alarm_thresholds = AsyncMock()
        coord.async_set_feeding_config = AsyncMock()
        coord.async_set_temperature_calibration = AsyncMock()

        numbers = {
            d.key: sps_number.SmartStripNumber(coord, d) for d in sps_number.NUMBERS
        }
        await numbers["heat_target_temperature_set"].async_set_native_value(26.5)
        coord.async_set_heat_target_temperature.assert_awaited_once_with(26.5)

        await numbers["warning_low_temperature_set"].async_set_native_value(22.0)
        coord.async_set_temperature_alarm_thresholds.assert_awaited_once_with(22.0, 30.0)

        with self.assertRaises(HomeAssistantError):
            await numbers["warning_low_temperature_set"].async_set_native_value(31.0)

        await numbers["feed_duration_set"].async_set_native_value(15)
        coord.async_set_feeding_config.assert_awaited_once_with(
            duration_minutes=15, select_mask=0x10, status_mask=0x00
        )

        # Calibration offset +0.5 on raw 26.5 -> standard 27.0
        await numbers["temperature_calibration"].async_set_native_value(0.5)
        coord.async_set_temperature_calibration.assert_awaited_once_with(27.0)

        # Calibration offset 0.0 -> reset (None)
        coord.async_set_temperature_calibration.reset_mock()
        await numbers["temperature_calibration"].async_set_native_value(0.0)
        coord.async_set_temperature_calibration.assert_awaited_once_with(None)

    async def test_binary_sensors_and_local_offline_visibility(self) -> None:
        _, coord = self._make_coord(is_local=True, connected=False)
        coord.data = None

        bs = {
            d.key: sps_binary.SmartStripBinarySensor(coord, d)
            for d in sps_binary.BINARY_SENSORS
        }
        # local_connected stays available=True and reports is_on=False when offline
        self.assertTrue(bs["local_connected"].available)
        self.assertFalse(bs["local_connected"].is_on)
        self.assertFalse(bs["heating_active"].available)

        coord.client.is_connected = True
        coord.data = _make_base_state()
        self.assertTrue(bs["local_connected"].is_on)
        self.assertTrue(bs["heating_active"].is_on)
        self.assertFalse(bs["temperature_alarm_active"].is_on)

        coord.data.water_temperature_c = 31.0
        self.assertTrue(bs["temperature_alarm_active"].is_on)

        # heating_active directly reflects firmware heatStatus (energized when onoff7=0 and water < target)
        coord.data.heating_relay = False
        coord.data.heating_status = True
        self.assertTrue(bs["heating_active"].is_on)
        coord.data.heating_status = False
        self.assertFalse(bs["heating_active"].is_on)

    async def test_extended_switches_and_sensors(self) -> None:
        _, coord = self._make_coord()
        coord.async_trigger_feeding = AsyncMock()
        coord.async_set_temperature_alarm = AsyncMock()
        coord.async_set_auto_recovery = AsyncMock()

        ext_sw = {
            d.key: sps_switch.SmartStripSwitch(coord, d)
            for d in sps_switch.EXTENDED_SWITCHES
        }
        self.assertFalse(ext_sw["feeding_mode"].is_on)
        await ext_sw["feeding_mode"].async_turn_off()
        coord.async_trigger_feeding.assert_awaited_once_with(enabled=False)

        self.assertTrue(ext_sw["temperature_alarm"].is_on)
        await ext_sw["temperature_alarm"].async_turn_off()
        coord.async_set_temperature_alarm.assert_awaited_once_with(False)

        self.assertTrue(ext_sw["auto_recovery_ch4"].is_on)
        self.assertFalse(ext_sw["auto_recovery_ch1"].is_on)
        await ext_sw["auto_recovery_ch4"].async_turn_off()
        coord.async_set_auto_recovery.assert_awaited_once_with(4, False)

        ext_sen = {
            d.key: sps_sensor.SmartStripSensor(coord, d)
            for d in sps_sensor.EXTENDED_SENSORS
        }
        self.assertFalse(ext_sen["energy_today"]._attr_entity_registry_enabled_default)
        self.assertFalse(ext_sen["energy_month"]._attr_entity_registry_enabled_default)
        self.assertEqual(ext_sen["raw_water_temperature"].native_value, 26.5)
        # ch4=auto_recovery, ch5=schedule -> 2 active timer channels
        self.assertEqual(ext_sen["hardware_timers"].native_value, 2)
        attrs = ext_sen["hardware_timers"].extra_state_attributes
        self.assertEqual(attrs["feed_select_channels"], [4])
        self.assertEqual(attrs["channels"]["ch5"]["schedules"][0]["window"], "00:00-02:30")

    async def test_domain_services_registration_execution_and_cleanup(self) -> None:
        hass, coord = self._make_coord()
        coord.async_set_feeding_config = AsyncMock()
        coord.async_set_temperature_calibration = AsyncMock()
        coord.async_set_channel_schedule = AsyncMock()
        coord.async_set_channel_cycle = AsyncMock()
        coord.async_set_auto_recovery = AsyncMock()
        coord.async_refresh_extended_state = AsyncMock()

        hass.data.setdefault(sps_const.DOMAIN, {})["e1"] = coord
        sps_init._async_register_services(hass)
        for svc in sps_init.ALL_SERVICES:
            self.assertTrue(hass.services.has_service(sps_const.DOMAIN, svc))

        await hass.services.async_call(
            sps_const.DOMAIN,
            "set_feeding_config",
            {"duration_minutes": 12, "select_channels": [4, 6]},
        )
        coord.async_set_feeding_config.assert_awaited_once_with(
            duration_minutes=12, select_mask=0x14, status_mask=0x00
        )

        await hass.services.async_call(
            sps_const.DOMAIN,
            "calibrate_temperature",
            {"standard_temperature": 26.0},
        )
        coord.async_set_temperature_calibration.assert_awaited_once_with(26.0)

        await hass.services.async_call(
            sps_const.DOMAIN,
            "set_channel_schedule",
            {
                "channel": 5,
                "slot": 1,
                "enabled": True,
                "start_time": "08:30",
                "end_time": "17:45",
            },
        )
        coord.async_set_channel_schedule.assert_awaited_once_with(
            channel=5,
            slot=1,
            enabled=True,
            start_hour=8,
            start_minute=30,
            end_hour=17,
            end_minute=45,
        )

        await hass.services.async_call(
            sps_const.DOMAIN,
            "set_channel_cycle",
            {"channel": 3, "open_duration": "00:05:30", "close_duration": "00:10:00"},
        )
        coord.async_set_channel_cycle.assert_awaited_once_with(
            channel=3,
            open_hour=0,
            open_minute=5,
            open_second=30,
            close_hour=0,
            close_minute=10,
            close_second=0,
        )

        await hass.services.async_call(
            sps_const.DOMAIN,
            "set_auto_recovery",
            {"channel": 4, "enabled": True},
        )
        coord.async_set_auto_recovery.assert_awaited_once_with(4, True)

        await hass.services.async_call(
            sps_const.DOMAIN,
            "refresh_extended_state",
            {},
        )
        coord.async_refresh_extended_state.assert_awaited_once()

        with patch.object(
            sps_init,
            "async_provision_local_server",
            AsyncMock(
                return_value=sps_protocol.ProvisionResult(
                    mac=TEST_MAC, status=1, vendor=0x0B, hardware_type=0x4F
                )
            ),
        ) as mock_prov:
            await hass.services.async_call(
                sps_const.DOMAIN,
                "provision_local_server",
                {"device_ip": "192.0.2.10", "server_host": "192.0.2.2"},
            )
            mock_prov.assert_awaited_once()

        # Unregister when empty
        hass.data[sps_const.DOMAIN].clear()
        sps_init._async_unregister_services_if_empty(hass)
        for svc in sps_init.ALL_SERVICES:
            self.assertFalse(hass.services.has_service(sps_const.DOMAIN, svc))


class TestV1LocalHubSubCodeRouting(unittest.IsolatedAsyncioTestCase):
    """Verify (check_code, sub_code) waiter matching under interleaved traffic."""

    MAC = "AABBCC112233"

    async def test_interleaved_ext_query_routing(self) -> None:
        hub = sps_local.SmartStripLocalHub("127.0.0.1", 0, idle_timeout=5.0)
        await hub.async_start()
        client = sps_local.SmartStripLocalClient(hub, self.MAC)
        hub.register_client(client)

        mac_bytes = bytes.fromhex(self.MAC)
        reader, writer = await asyncio.open_connection("127.0.0.1", hub.bound_port)
        try:
            # Register device
            reg = (
                bytes([0x00, 0x01])
                + mac_bytes
                + b"\x00" * 6
                + bytes([24, 0x0B, 0x4F, 0x01, 192, 0, 2, 10, 0, 0])
            )
            writer.write(reg)
            await writer.drain()
            # Consume 25B register ACK
            head = await asyncio.wait_for(reader.readexactly(15), timeout=2.0)
            await asyncio.wait_for(reader.readexactly(head[14] - 15), timeout=2.0)

            async def _responder() -> None:
                while True:
                    h = await reader.readexactly(15)
                    rest = await reader.readexactly(h[14] - 15)
                    req = h + rest
                    if req[0] == 0x00 and req[1] == 0x16:
                        sub = req[15]
                        if sub == 0x0B:
                            # Inject an unrelated 0x08 push before the 0x0B reply!
                            dummy_08 = (
                                bytes([0x01, 0x08])
                                + mac_bytes
                                + b"\x00" * 6
                                + bytes([46])
                                + bytes(
                                    [1, 1, 2, 0, 3, 1, 4, 1, 5, 0, 6, 1, 7, 1, 1]
                                )
                                + (265).to_bytes(2, "big")
                                + (260).to_bytes(2, "big")
                                + bytes([0, 0, 0, 0, 1])
                                + (200).to_bytes(2, "big")
                                + (300).to_bytes(2, "big")
                                + bytes([0, 0, 0])
                            )
                            writer.write(dummy_08)
                            # Now send the real 0x0B reply
                            rep = (
                                bytes([0x01, 0x16])
                                + mac_bytes * 2
                                + bytes([25, 0x0B, 0x01, 5, 0x01, 0x04, 0, 0, 0, 0, 0])
                            )
                            writer.write(rep)
                            await writer.drain()
                        elif sub == 0x09:
                            rep = (
                                bytes([0x01, 0x16])
                                + mac_bytes * 2
                                + bytes([21, 0x09, 10, 0x10, 0x00, 0, 0])
                            )
                            writer.write(rep)
                            await writer.drain()
                        elif sub == 0x08:
                            rep = (
                                bytes([0x01, 0x16])
                                + mac_bytes * 2
                                + bytes([25, 0x08])
                                + sps_protocol.ENERGY_PLACEHOLDER_BYTES
                                + b"\x00\x00"
                            )
                            writer.write(rep)
                            await writer.drain()
                        elif 0xF1 <= sub <= 0xF6:
                            rep = (
                                bytes([0x01, 0x16])
                                + mac_bytes * 2
                                + bytes([19, sub, 0x00, 0, 0])
                            )
                            writer.write(rep)
                            await writer.drain()
                        elif 0x01 <= sub <= 0x06:
                            rep = (
                                bytes([0x01, 0x16])
                                + mac_bytes * 2
                                + bytes([19, sub, 0x00, 0, 0])
                            )
                            writer.write(rep)
                            await writer.drain()
                        elif 0xE1 <= sub <= 0xE6:
                            rep = (
                                bytes([0x01, 0x16])
                                + mac_bytes * 2
                                + bytes([24, sub, 0, 0, 0, 0, 0, 0, 0, 0])
                            )
                            writer.write(rep)
                            await writer.drain()
                    elif req[0] == 0x00 and req[1] == 0x15:
                        writer.write(
                            bytes([0x01, 0x15])
                            + mac_bytes * 2
                            + bytes([18, 0x01, 0, 0])
                        )
                        await writer.drain()
                    elif req[0] == 0x00 and req[1] == 0x06:
                        rep = (
                            bytes([0x01, 0x06])
                            + mac_bytes * 2
                            + bytes([46, 1, 1, 2, 0, 3, 1, 4, 1, 5, 0, 6, 1, 7, 1, 1])
                            + (265).to_bytes(2, "big")
                            + (260).to_bytes(2, "big")
                            + bytes([0, 0, 0, 0, 1])
                            + (200).to_bytes(2, "big")
                            + (300).to_bytes(2, "big")
                            + bytes([0, 0, 0])
                        )
                        writer.write(rep)
                        await writer.drain()

            task = asyncio.create_task(_responder())
            try:
                state = await client.async_set_temperature_calibration(26.5)
                self.assertEqual(state.temp_calibration_offset_c, 0.5)
                self.assertEqual(state.raw_water_temperature_c, 26.0)
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        finally:
            writer.close()
            await writer.wait_closed()
            await hub.async_stop()


if __name__ == "__main__":
    unittest.main()
