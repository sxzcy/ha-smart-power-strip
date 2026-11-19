"""End-to-end tests for Smart Power Strip local direct TCP server mode."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import socket
import struct
import unittest
from unittest.mock import AsyncMock

# Reuse shared Home Assistant stubs from test_fixes
import sys
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import test_fixes  # noqa: E402, F401
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant

sps_init = importlib.import_module("custom_components.smart_power_strip")
sps_config_flow = importlib.import_module(
    "custom_components.smart_power_strip.config_flow"
)
sps_const = importlib.import_module("custom_components.smart_power_strip.const")
sps_coordinator = importlib.import_module(
    "custom_components.smart_power_strip.coordinator"
)
sps_diagnostics = importlib.import_module(
    "custom_components.smart_power_strip.diagnostics"
)
sps_local = importlib.import_module("custom_components.smart_power_strip.local_server")
sps_protocol = importlib.import_module("custom_components.smart_power_strip.protocol")


def _build_device_register_frame(mac: str, ip: str = "192.0.2.10") -> bytes:
    mac_bytes = bytes.fromhex(mac)
    payload = bytes([0x0B, 0x4F, 0x01]) + socket.inet_aton(ip)
    return (
        bytes([0x00, 0x01])
        + mac_bytes
        + b"\x00" * 6
        + bytes([24])
        + payload
        + b"\xAF\x6A"
    )


def _build_main_state_frame(
    mac: str,
    *,
    check_code: int = 0x08,
    zero_dst_mac: bool = False,
    relay_4: bool = True,
    sterilizer: bool = False,
    water_temp_tenths: int = 260,
    power_tenths: int = 350,
) -> bytes:
    mac_bytes = bytes.fromhex(mac)
    dst = b"\x00" * 6 if zero_dst_mac else mac_bytes
    payload = bytes(
        [
            1, 1,
            2, 0,
            3, 1,
            4, 1 if relay_4 else 0,
            5, 1,
            6, 1,
            7, 0,
            1,  # heating_status
        ]
    )
    payload += water_temp_tenths.to_bytes(2, "big")
    payload += (320).to_bytes(2, "big")
    payload += bytes([1 if sterilizer else 0, 1])
    payload += power_tenths.to_bytes(2, "big")
    payload += bytes([0])
    payload += (200).to_bytes(2, "big")
    payload += (300).to_bytes(2, "big")
    payload += bytes([0])
    return (
        bytes([0x01, check_code])
        + mac_bytes
        + dst
        + bytes([46])
        + payload
        + b"\xBA\xB6"
    )


def _build_feed_frame(mac: str, duration: int = 10, select_mask: int = 16, status_mask: int = 0) -> bytes:
    mac_bytes = bytes.fromhex(mac)
    return (
        bytes([0x01, 0x16])
        + mac_bytes
        + mac_bytes
        + bytes([21, 9, duration, select_mask, status_mask, 0x8B, 0xEB])
    )


def _build_telemetry_frame(mac: str) -> bytes:
    mac_bytes = bytes.fromhex(mac)
    return bytes([0x00, 0x11]) + mac_bytes + mac_bytes + bytes([42]) + bytes(25) + b"\xBD\xB6"


async def _read_exact_frame(reader: asyncio.StreamReader, timeout: float = 2.0) -> bytes:
    head = await asyncio.wait_for(reader.readexactly(15), timeout=timeout)
    frame_len = head[14]
    rest = await asyncio.wait_for(reader.readexactly(frame_len - 15), timeout=timeout)
    return head + rest


class TestSmartStripLocalServer(unittest.IsolatedAsyncioTestCase):
    """Verify full local TCP server handshake, push updates, commands, and lifecycle."""

    MAC = "BCFF4D112233"

    async def asyncSetUp(self) -> None:
        self.hub = sps_local.SmartStripLocalHub("127.0.0.1", 0, idle_timeout=5.0)
        await self.hub.async_start()
        self.client = sps_local.SmartStripLocalClient(self.hub, self.MAC)
        self.hub.register_client(self.client)
        self.pushed_states: list[sps_protocol.DeviceState] = []
        self.client.set_push_callback(self.pushed_states.append)

    async def asyncTearDown(self) -> None:
        await self.hub.async_stop()

    async def test_register_time_sync_heartbeat_push_telemetry_and_commands(self) -> None:
        port = self.hub.bound_port
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            # 1. Device sends 0x00 0x01 register frame
            writer.write(_build_device_register_frame(self.MAC, "192.0.2.10"))
            await writer.drain()

            sync_reply = await _read_exact_frame(reader)
            self.assertEqual(len(sync_reply), 25)
            self.assertEqual(sync_reply[0:2], b"\x01\x01")
            self.assertEqual(sync_reply[2:8], b"\x00" * 6)
            self.assertEqual(sync_reply[8:14], bytes.fromhex(self.MAC))
            self.assertEqual(sync_reply[14], 25)
            year, month, day, hour, minute, second, weekday = struct.unpack(
                ">HBBBBBB", sync_reply[15:23]
            )
            now = dt.datetime.now().astimezone()
            self.assertEqual(year, now.year)
            self.assertEqual(month, now.month)
            self.assertEqual(day, now.day)
            self.assertIn(weekday, range(1, 8))
            self.assertEqual(sync_reply[23:25], b"\x00\x00")

            diag = self.client.get_diagnostics()
            self.assertTrue(diag["connected"])
            self.assertEqual(diag["reported_ip"], "192.0.2.10")

            # 2. Device sends 0x01 0x08 heartbeat push (with zero dst MAC)
            writer.write(
                _build_main_state_frame(
                    self.MAC,
                    check_code=0x08,
                    zero_dst_mac=True,
                    relay_4=True,
                    water_temp_tenths=263,
                    power_tenths=412,
                )
            )
            await writer.drain()

            ack = await _read_exact_frame(reader)
            self.assertEqual(ack[0:2], b"\x01\x08")
            self.assertEqual(len(ack), 17)
            self.assertEqual(ack[14:17], b"\x11\x00\x00")

            # Wait briefly for push callback
            await asyncio.sleep(0.05)
            self.assertGreaterEqual(len(self.pushed_states), 1)
            self.assertEqual(self.pushed_states[-1].water_temperature_c, 26.3)
            self.assertEqual(self.pushed_states[-1].power_w, 41.2)
            self.assertIs(self.pushed_states[-1].channels[4], True)

            # 3. Device sends 0x00 0x11 telemetry frame (should be accepted silently)
            writer.write(_build_telemetry_frame(self.MAC))
            await writer.drain()
            await asyncio.sleep(0.05)
            self.assertTrue(self.client.is_connected)

            # 4. Run a relay switch command concurrently with simulated strip responder
            relay_state = {"relay_4": True, "sterilizer": False, "seen_cmds": []}

            async def _device_responder() -> None:
                while True:
                    req = await _read_exact_frame(reader, timeout=5.0)
                    cmd = req[1]
                    if req[0] == 0x00 and cmd == 0x03:
                        relay_state["seen_cmds"].append(("relay", req[15], req[16]))
                        if req[15] == 4:
                            relay_state["relay_4"] = req[16] == 1
                        writer.write(
                            bytes([0x01, 0x03])
                            + bytes.fromhex(self.MAC) * 2
                            + bytes([19, req[15], req[16], 0, 0])
                        )
                        await writer.drain()
                    elif req[0] == 0x00 and cmd == 0x0D:
                        relay_state["seen_cmds"].append(("sterilizer", req[15]))
                        relay_state["sterilizer"] = req[15] == 1
                        writer.write(
                            bytes([0x01, 0x0D])
                            + bytes.fromhex(self.MAC) * 2
                            + bytes([18, req[15], 0, 0])
                        )
                        await writer.drain()
                    elif req[0] == 0x00 and cmd == 0x06:
                        writer.write(
                            _build_main_state_frame(
                                self.MAC,
                                check_code=0x06,
                                relay_4=relay_state["relay_4"],
                                sterilizer=relay_state["sterilizer"],
                                water_temp_tenths=265,
                            )
                        )
                        await writer.drain()
                    elif req[0] == 0x00 and cmd == 0x16:
                        writer.write(_build_feed_frame(self.MAC, duration=10, select_mask=16, status_mask=0))
                        await writer.drain()

            responder_task = asyncio.create_task(_device_responder())
            try:
                new_state = await self.client.async_set_relay(4, False)
                self.assertIs(new_state.channels[4], False)
                self.assertEqual(new_state.feed_duration_minutes, 10)
                self.assertIn(("relay", 4, 0), relay_state["seen_cmds"])

                ster_state = await self.client.async_set_sterilizer(True)
                self.assertIs(ster_state.sterilizer_on, True)
                self.assertIn(("sterilizer", 1), relay_state["seen_cmds"])
            finally:
                responder_task.cancel()
                try:
                    await responder_task
                except asyncio.CancelledError:
                    pass

            # 5. Next 0x08 heartbeat push preserves cached feed_duration_minutes
            writer.write(
                _build_main_state_frame(
                    self.MAC,
                    check_code=0x08,
                    relay_4=False,
                    sterilizer=True,
                    water_temp_tenths=266,
                )
            )
            await writer.drain()
            await asyncio.sleep(0.05)
            self.assertEqual(self.pushed_states[-1].water_temperature_c, 26.6)
            self.assertEqual(self.pushed_states[-1].feed_duration_minutes, 10)
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_unknown_mac_is_rejected_and_closed(self) -> None:
        port = self.hub.bound_port
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(_build_device_register_frame("AABBCCDDEEFF"))
            await writer.drain()
            data = await asyncio.wait_for(reader.read(64), timeout=2.0)
            self.assertEqual(data, b"")
            self.assertFalse(self.client.is_connected)
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_reconnect_replaces_old_session_cleanly(self) -> None:
        port = self.hub.bound_port
        r1, w1 = await asyncio.open_connection("127.0.0.1", port)
        w1.write(_build_device_register_frame(self.MAC))
        await w1.drain()
        await _read_exact_frame(r1)
        self.assertTrue(self.client.is_connected)

        # New connection from same MAC replaces old session
        r2, w2 = await asyncio.open_connection("127.0.0.1", port)
        try:
            w2.write(_build_device_register_frame(self.MAC))
            await w2.drain()
            await _read_exact_frame(r2)
            # Old connection should be closed by hub, while new session stays active
            eof = await asyncio.wait_for(r1.read(64), timeout=2.0)
            self.assertEqual(eof, b"")
            await asyncio.sleep(0.05)
            self.assertTrue(self.client.is_connected)
        finally:
            w1.close()
            w2.close()
            await w2.wait_closed()

    async def test_offline_device_raises_cannot_connect(self) -> None:
        with self.assertRaises(sps_protocol.CannotConnect):
            await self.client.async_set_relay(1, True)

    async def test_config_flow_and_options_flow_local_mode(self) -> None:
        flow = sps_config_flow.SmartStripConfigFlow()
        res = await flow.async_step_user(
            {
                CONF_MAC: "bc:ff:4d:11:22:33",
                CONF_NAME: "Xuanduo Local",
                sps_const.CONF_CONNECTION_MODE: sps_const.CONNECTION_MODE_LOCAL,
                sps_const.CONF_LISTEN_HOST: "0.0.0.0",
                sps_const.CONF_LISTEN_PORT: 9955,
                CONF_SCAN_INTERVAL: 30,
            }
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["data"][sps_const.CONF_CONNECTION_MODE], "local")
        self.assertEqual(res["data"][sps_const.CONF_LISTEN_PORT], 9955)

        entry = ConfigEntry(
            entry_id="e_local",
            title="Xuanduo SW10",
            data={
                CONF_MAC: self.MAC,
                CONF_HOST: "www.ifish7.com",
                CONF_PORT: 9955,
                CONF_SCAN_INTERVAL: 30,
            },
        )
        opt = sps_config_flow.SmartStripConfigFlow.async_get_options_flow(entry)
        opt._config_entry = entry
        opt_res = await opt.async_step_init(
            {
                sps_const.CONF_CONNECTION_MODE: sps_const.CONNECTION_MODE_LOCAL,
                sps_const.CONF_LISTEN_HOST: "0.0.0.0",
                sps_const.CONF_LISTEN_PORT: 9955,
                CONF_SCAN_INTERVAL: 30,
            }
        )
        self.assertEqual(opt_res["type"], "create_entry")
        self.assertEqual(opt_res["data"][sps_const.CONF_CONNECTION_MODE], "local")

    async def test_setup_and_unload_local_entry_lifecycle(self) -> None:
        hass = HomeAssistant()
        hass.config_entries = type(
            "CE",
            (),
            {
                "async_forward_entry_setups": AsyncMock(return_value=None),
                "async_unload_platforms": AsyncMock(return_value=True),
            },
        )()
        entry = ConfigEntry(
            entry_id="local_entry_1",
            title="Xuanduo SW10",
            data={
                CONF_MAC: self.MAC,
                CONF_NAME: "Xuanduo SW10",
                sps_const.CONF_CONNECTION_MODE: sps_const.CONNECTION_MODE_LOCAL,
                sps_const.CONF_LISTEN_HOST: "127.0.0.1",
                sps_const.CONF_LISTEN_PORT: 0,
                CONF_SCAN_INTERVAL: 30,
            },
        )
        self.assertTrue(await sps_init.async_setup_entry(hass, entry))
        self.assertIn("local_entry_1", hass.data[sps_const.DOMAIN])
        hubs = hass.data[sps_const.HUBS_DATA_KEY]
        self.assertEqual(len(hubs), 1)
        hub = next(iter(hubs.values()))
        self.assertTrue(hub.is_listening)

        self.assertTrue(await sps_init.async_unload_entry(hass, entry))
        self.assertNotIn("local_entry_1", hass.data[sps_const.DOMAIN])
        self.assertEqual(len(hass.data[sps_const.HUBS_DATA_KEY]), 0)
        self.assertFalse(hub.is_listening)


if __name__ == "__main__":
    unittest.main()
