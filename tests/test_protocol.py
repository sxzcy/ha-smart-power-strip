from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_PATH = ROOT / "custom_components" / "smart_power_strip" / "protocol.py"
SPEC = importlib.util.spec_from_file_location("smart_strip_protocol", PROTOCOL_PATH)
assert SPEC is not None
protocol = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = protocol
SPEC.loader.exec_module(protocol)


def _frame(mac: str, check_code: int, payload: bytes) -> bytes:
    mac_bytes = bytes.fromhex(mac)
    frame_len = 17 + len(payload)
    return (
        bytes([0x01, check_code])
        + mac_bytes
        + mac_bytes
        + bytes([frame_len])
        + payload
        + b"\x00\x00"
    )


class TestSmartStripProtocol(unittest.TestCase):
    """Protocol framing and parsing tests."""

    def test_normalize_mac_accepts_common_formats(self) -> None:
        self.assertEqual(protocol.normalize_mac("aa:bb:cc:dd:ee:ff"), "AABBCCDDEEFF")
        self.assertEqual(protocol.normalize_mac("AA-BB-CC-DD-EE-FF"), "AABBCCDDEEFF")
        self.assertEqual(protocol.normalize_mac("aabbccddeeff"), "AABBCCDDEEFF")

    def test_normalize_mac_rejects_invalid_values(self) -> None:
        with self.assertRaises(ValueError):
            protocol.normalize_mac("not-a-mac")

    def test_parse_full_state_frames(self) -> None:
        mac = "AABBCCDDEEFF"
        client = protocol.SmartStripCloudClient("example.invalid", 9955, mac)

        main_payload = bytes(
            [
                1,
                1,
                2,
                0,
                3,
                1,
                4,
                0,
                5,
                1,
                6,
                0,
                7,
                1,
                1,
            ]
        )
        main_payload += (253).to_bytes(2, "big")
        main_payload += (260).to_bytes(2, "big")
        main_payload += bytes([1, 4])
        main_payload += (1234).to_bytes(2, "big")
        main_payload += bytes([1])
        main_payload += (200).to_bytes(2, "big")
        main_payload += (300).to_bytes(2, "big")
        main_payload += bytes([1])

        state = client._parse_main_state(_frame(mac, 0x06, main_payload))
        state = client._apply_feed_config(
            state, _frame(mac, 0x16, bytes([9, 10, 5, 1]))
        )

        self.assertIs(state.channels[1], True)
        self.assertIs(state.channels[2], False)
        self.assertEqual(state.water_temperature_c, 25.3)
        self.assertEqual(state.heat_target_temperature_c, 26.0)
        self.assertEqual(state.power_w, 123.4)
        self.assertEqual(state.feed_duration_minutes, 10)
        self.assertEqual(state.feed_select_mask, 5)
        self.assertEqual(state.feed_status_mask, 1)

    def test_reply_mac_must_match_configured_device(self) -> None:
        client = protocol.SmartStripCloudClient("example.invalid", 9955, "AABBCCDDEEFF")

        with self.assertRaises(protocol.ProtocolError):
            client._parse_main_state(_frame("001122334455", 0x06, bytes(29)))


if __name__ == "__main__":
    unittest.main()
