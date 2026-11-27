"""Async protocol primitives, frame codecs, UDP provisioner, and cloud client."""

from __future__ import annotations

import asyncio
import datetime as dt
import socket
import struct
import time
from dataclasses import dataclass, field, replace
from typing import Any

from .const import (
    FEED_MAX_MINUTES,
    FEED_MIN_MINUTES,
    HEATER_MAX_TEMP_C,
    HEATER_MIN_TEMP_C,
    MAX_SCHEDULE_SLOTS,
    PROVISION_LOCAL_UDP_PORT,
    PROVISION_UDP_PORT,
    TEMP_CALIBRATION_MAX_DELTA_C,
    TIMER_CHANNELS,
    TIMER_MODE_AUTO_RECOVERY,
    TIMER_MODE_CYCLE,
    TIMER_MODE_MANUAL,
    TIMER_MODE_SCHEDULE,
    WARN_HIGH_MAX_TEMP_C,
    WARN_LOW_MIN_TEMP_C,
)

CHECK_LOGIN = 0x00
CHECK_DEVICE_REGISTER = 0x01
CHECK_ONOFF = 0x03
CHECK_WARN = 0x05
CHECK_QUERY = 0x06
CHECK_PROVISION_SERVER = 0x07
CHECK_HEARTBEAT = 0x08
CHECK_FEED_TRIGGER = 0x0C
CHECK_STERILIZER = 0x0D
CHECK_HOT_WATER = 0x0E
CHECK_TELEMETRY = 0x11
CHECK_EXT_SET = 0x15
CHECK_EXT_QUERY = 0x16
CHECK_FEED_QUERY = CHECK_EXT_QUERY  # backward-compatible alias

SUB_ENERGY = 0x08
SUB_FEED_CONFIG = 0x09
SUB_TEMP_CALIBRATION = 0x0B
SUB_TIMER_BASE = 0x00  # 0x01..0x06
SUB_CYCLE_BASE = 0xE0  # 0xE1..0xE6
SUB_MODE_BASE = 0xF0  # 0xF1..0xF6

WARN_MODE_OFF = 0
WARN_MODE_ON = 1
WARN_MODE_SET_THRESHOLDS = 2

MAX_FRAME_LENGTH = 256
MIN_FRAME_LENGTH = 17
MAIN_STATE_FRAME_LENGTH = 46
FEED_CONFIG_FRAME_LENGTH = 21
PROVISION_FRAME_LENGTH = 39
PROVISION_REPLY_LENGTH = 20

# Placeholder byte sequence observed on hardware revisions without a real energy meter IC
ENERGY_PLACEHOLDER_BYTES = b"\x01\x02\x05\x03\x06\x04\x07"


class SmartStripError(Exception):
    """Base protocol error."""


class CannotConnect(SmartStripError):
    """Raised when the strip or cloud socket cannot be reached."""


class ProtocolError(SmartStripError):
    """Raised when a reply is malformed or unexpected."""


@dataclass(slots=True, frozen=True)
class ScheduleSlot:
    """One hardware time-window schedule slot (1..10) on channels 1..6."""

    slot: int
    enabled: bool
    start_hour: int
    start_minute: int
    end_hour: int
    end_minute: int

    @property
    def window(self) -> str:
        """Return formatted HH:MM-HH:MM window."""
        return (
            f"{self.start_hour:02d}:{self.start_minute:02d}"
            f"-{self.end_hour:02d}:{self.end_minute:02d}"
        )

    def as_dict(self) -> dict[str, Any]:
        """Return JSON-serializable dict representation."""
        return {
            "slot": self.slot,
            "enabled": self.enabled,
            "window": self.window,
            "start_hour": self.start_hour,
            "start_minute": self.start_minute,
            "end_hour": self.end_hour,
            "end_minute": self.end_minute,
        }


@dataclass(slots=True, frozen=True)
class CycleTimerConfig:
    """Hardware cyclic ON/OFF timer configuration for one channel (1..6)."""

    open_hour: int = 0
    open_minute: int = 0
    open_second: int = 0
    close_hour: int = 0
    close_minute: int = 0
    close_second: int = 0

    @property
    def is_configured(self) -> bool:
        """Return True if any non-zero duration is configured."""
        return any(
            (
                self.open_hour,
                self.open_minute,
                self.open_second,
                self.close_hour,
                self.close_minute,
                self.close_second,
            )
        )

    @property
    def open_duration_str(self) -> str:
        """Return HH:MM:SS formatted ON duration."""
        return f"{self.open_hour:02d}:{self.open_minute:02d}:{self.open_second:02d}"

    @property
    def close_duration_str(self) -> str:
        """Return HH:MM:SS formatted OFF duration."""
        return f"{self.close_hour:02d}:{self.close_minute:02d}:{self.close_second:02d}"

    def as_dict(self) -> dict[str, Any]:
        """Return JSON-serializable dict representation."""
        return {
            "configured": self.is_configured,
            "open": self.open_duration_str,
            "close": self.close_duration_str,
        }


@dataclass(slots=True, frozen=True)
class ProvisionResult:
    """Parsed 20-byte UDP 0x07 server-repoint acknowledgement."""

    mac: str
    status: int
    vendor: int
    hardware_type: int

    @property
    def success(self) -> bool:
        """Return True when the device confirmed the new server address."""
        return self.status == 1


@dataclass(slots=True)
class DeviceState:
    """Parsed device state (main frame + optional extended 0x16 configs)."""

    mac: str
    channels: dict[int, bool]
    heating_status: bool
    heating_relay: bool
    water_temperature_c: float
    heat_target_temperature_c: float
    sterilizer_on: bool
    feed_summary_raw: int
    power_w: float
    warning_enabled: bool
    warning_low_temperature_c: float
    warning_high_temperature_c: float
    feed_enabled: bool
    feed_duration_minutes: int | None = None
    feed_select_mask: int | None = None
    feed_status_mask: int | None = None
    raw_main_hex: str | None = None
    raw_feed_hex: str | None = None
    # Extended 0x16 state (populated on initial connect / explicit refresh / write)
    raw_water_temperature_c: float | None = None
    temp_calibration_offset_c: float | None = None
    energy_today_kwh: float | None = None
    energy_month_kwh: float | None = None
    energy_power_w: float | None = None
    energy_unsupported_placeholder: bool = False
    channel_timer_modes: dict[int, str] = field(default_factory=dict)
    channel_timer_mode_raw: dict[int, int] = field(default_factory=dict)
    channel_schedules: dict[int, list[ScheduleSlot]] = field(default_factory=dict)
    channel_cycles: dict[int, CycleTimerConfig] = field(default_factory=dict)


def normalize_mac(mac: str) -> str:
    """Normalize MAC strings to 12 uppercase hex digits."""
    clean = "".join(ch for ch in mac if ch.isalnum()).upper()
    if len(clean) != 12 or any(ch not in "0123456789ABCDEF" for ch in clean):
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return clean


def channel_bit_mask(channel: int) -> int:
    """Return the bit weight for channel 1..6 in 0x09 feeding bitmasks.

    Verified from APK ModelCodec.decodexuanduo_six_4f_feedfish & live SW10:
    ch1=0x80, ch2=0x40, ch3=0x20, ch4=0x10, ch5=0x08, ch6=0x04.
    """
    if channel not in TIMER_CHANNELS:
        raise ValueError(f"Channel out of range (1..6): {channel}")
    return 1 << (8 - channel)


def encode_feed_channel_mask(channel_map: dict[int, bool]) -> int:
    """Encode a {channel(1..6): bool} mapping into the 1-byte feeding mask."""
    mask = 0
    for channel, flag in channel_map.items():
        if channel not in TIMER_CHANNELS:
            raise ValueError(f"Channel out of range (1..6): {channel}")
        if flag:
            mask |= channel_bit_mask(channel)
    return mask


def decode_feed_channel_mask(mask: int | None) -> dict[int, bool]:
    """Decode a 1-byte feeding mask into {channel(1..6): bool}."""
    if mask is None:
        return {}
    return {ch: bool(mask & channel_bit_mask(ch)) for ch in TIMER_CHANNELS}


def decode_timer_mode(raw_style: int) -> str:
    """Decode 0x16 sub=0xF1..F6 dingshi_style byte into semantic mode name."""
    if raw_style == 0x08:
        return TIMER_MODE_SCHEDULE
    if raw_style == 0x04:
        return TIMER_MODE_CYCLE
    if raw_style in (0x01, 0x02):
        return TIMER_MODE_AUTO_RECOVERY
    return TIMER_MODE_MANUAL


def _validate_channel_1_6(channel: int) -> None:
    if channel not in TIMER_CHANNELS:
        raise ValueError(f"Channel out of range (1..6): {channel}")


def build_frame(
    mac_bytes: bytes,
    check_code: int,
    *,
    payload: bytes,
    remote_len: int | None = None,
    direction: int = 0x00,
    src_mac_bytes: bytes | None = None,
    dst_mac_bytes: bytes | None = None,
) -> bytes:
    """Build one binary protocol frame."""
    src = mac_bytes if src_mac_bytes is None else src_mac_bytes
    dst = mac_bytes if dst_mac_bytes is None else dst_mac_bytes
    frame_len = (17 + len(payload)) if remote_len is None else remote_len
    return (
        bytes([direction, check_code])
        + src
        + dst
        + bytes([frame_len])
        + payload
        + b"\x00\x00"
    )


def build_query_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x06 main state query frame."""
    return build_frame(mac_bytes, CHECK_QUERY, payload=b"", remote_len=17)


def build_onoff_frame(mac_bytes: bytes, relay_number: int, enabled: bool) -> bytes:
    """Build the 0x03 relay control frame (channels 1..7)."""
    if relay_number < 1 or relay_number > 7:
        raise ValueError(f"Relay number out of range: {relay_number}")
    return build_frame(
        mac_bytes,
        CHECK_ONOFF,
        payload=bytes([relay_number, 1 if enabled else 0]),
        remote_len=19,
    )


def build_sterilizer_frame(mac_bytes: bytes, enabled: bool) -> bytes:
    """Build the 0x0D sterilizer/auxiliary lamp control frame."""
    return build_frame(
        mac_bytes,
        CHECK_STERILIZER,
        payload=bytes([1 if enabled else 0]),
        remote_len=18,
    )


def build_ext_query_frame(mac_bytes: bytes, sub_code: int) -> bytes:
    """Build an 18-byte 0x16 extended query frame for a given sub-code."""
    if not 0 <= sub_code <= 0xFF:
        raise ValueError(f"Sub-code out of range: {sub_code}")
    return build_frame(
        mac_bytes,
        CHECK_EXT_QUERY,
        payload=bytes([sub_code]),
        remote_len=18,
    )


def build_feed_query_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x16 sub=0x09 feed configuration query frame."""
    return build_ext_query_frame(mac_bytes, SUB_FEED_CONFIG)


def build_energy_query_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x16 sub=0x08 energy & power statistics query frame."""
    return build_ext_query_frame(mac_bytes, SUB_ENERGY)


def build_temp_calibration_query_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x16 sub=0x0B water temperature calibration query frame."""
    return build_ext_query_frame(mac_bytes, SUB_TEMP_CALIBRATION)


def build_channel_mode_query_frame(mac_bytes: bytes, channel: int) -> bytes:
    """Build the 0x16 sub=0xF1..0xF6 timer-mode query frame."""
    _validate_channel_1_6(channel)
    return build_ext_query_frame(mac_bytes, SUB_MODE_BASE + channel)


def build_channel_schedule_query_frame(mac_bytes: bytes, channel: int) -> bytes:
    """Build the 0x16 sub=0x01..0x06 schedule list query frame."""
    _validate_channel_1_6(channel)
    return build_ext_query_frame(mac_bytes, SUB_TIMER_BASE + channel)


def build_channel_cycle_query_frame(mac_bytes: bytes, channel: int) -> bytes:
    """Build the 0x16 sub=0xE1..0xE6 cycle timer query frame."""
    _validate_channel_1_6(channel)
    return build_ext_query_frame(mac_bytes, SUB_CYCLE_BASE + channel)


def build_feed_trigger_frame(mac_bytes: bytes, enabled: bool = True) -> bytes:
    """Build the 0x0C one-key feeding start (0x01) / cancel (0x00) frame."""
    return build_frame(
        mac_bytes,
        CHECK_FEED_TRIGGER,
        payload=bytes([1 if enabled else 0]),
        remote_len=18,
    )


def build_hot_water_frame(mac_bytes: bytes, target_temp_c: float) -> bytes:
    """Build the 19-byte 0x0E heater target temperature frame (clamped 15..34°C)."""
    if not (HEATER_MIN_TEMP_C <= target_temp_c <= HEATER_MAX_TEMP_C):
        raise ValueError(
            f"Heater target temperature {target_temp_c} out of safe range "
            f"[{HEATER_MIN_TEMP_C}, {HEATER_MAX_TEMP_C}]"
        )
    tenths = int(round(target_temp_c * 10))
    return build_frame(
        mac_bytes,
        CHECK_HOT_WATER,
        payload=struct.pack(">H", tenths),
        remote_len=19,
    )


def build_warning_frame(
    mac_bytes: bytes,
    *,
    mode: int,
    low_temp_c: float = 0.0,
    high_temp_c: float = 0.0,
) -> bytes:
    """Build the 22-byte 0x05 high/low temperature alarm frame.

    mode: 0=disable alarm, 1=enable alarm, 2=update thresholds only.
    """
    if mode not in (WARN_MODE_OFF, WARN_MODE_ON, WARN_MODE_SET_THRESHOLDS):
        raise ValueError(f"Invalid warning mode: {mode}")
    if mode == WARN_MODE_SET_THRESHOLDS:
        if not (WARN_LOW_MIN_TEMP_C <= low_temp_c <= WARN_HIGH_MAX_TEMP_C):
            raise ValueError(f"Low alarm threshold out of range: {low_temp_c}")
        if not (WARN_LOW_MIN_TEMP_C <= high_temp_c <= WARN_HIGH_MAX_TEMP_C):
            raise ValueError(f"High alarm threshold out of range: {high_temp_c}")
        if low_temp_c >= high_temp_c:
            raise ValueError(
                f"Low threshold ({low_temp_c}) must be below high threshold ({high_temp_c})"
            )
        low_raw = int(round(low_temp_c * 10))
        high_raw = int(round(high_temp_c * 10))
    else:
        low_raw = 0
        high_raw = 0
    return build_frame(
        mac_bytes,
        CHECK_WARN,
        payload=struct.pack(">BHH", mode, low_raw, high_raw),
        remote_len=22,
    )


def build_feed_config_set_frame(
    mac_bytes: bytes,
    *,
    duration_minutes: int,
    select_mask: int,
    status_mask: int,
) -> bytes:
    """Build the 24-byte 0x15 sub=0x09 feeding parameter write frame."""
    if not (FEED_MIN_MINUTES <= duration_minutes <= FEED_MAX_MINUTES):
        raise ValueError(
            f"Feed duration {duration_minutes} out of range "
            f"[{FEED_MIN_MINUTES}, {FEED_MAX_MINUTES}]"
        )
    payload = bytes(
        [
            SUB_FEED_CONFIG,
            int(duration_minutes),
            int(select_mask) & 0xFC,
            int(status_mask) & 0xFC,
            0x00,
            0x00,
            0x00,
        ]
    )
    return build_frame(mac_bytes, CHECK_EXT_SET, payload=payload, remote_len=24)


def build_temp_calibration_set_frame(
    mac_bytes: bytes,
    standard_temp_c: float | None,
    *,
    raw_temp_c: float | None = None,
) -> bytes:
    """Build the 24-byte 0x15 sub=0x0B temperature calibration write frame.

    Pass standard_temp_c=None (or 0.0) to cancel calibration.
    Note: trailing 4 bytes are ASCII '0' (0x30 * 4) per vendor ModelCodec.enCode.
    """
    if standard_temp_c is None or standard_temp_c == 0.0:
        tenths = 0
    else:
        if not (0.1 <= standard_temp_c <= 60.0):
            raise ValueError(f"Standard temperature out of range: {standard_temp_c}")
        if (
            raw_temp_c is not None
            and abs(standard_temp_c - raw_temp_c) > TEMP_CALIBRATION_MAX_DELTA_C + 1e-6
        ):
            raise ValueError(
                f"Calibration delta exceeds ±{TEMP_CALIBRATION_MAX_DELTA_C}°C "
                f"(standard={standard_temp_c}, raw={raw_temp_c})"
            )
        tenths = int(round(standard_temp_c * 10))
    payload = bytes([SUB_TEMP_CALIBRATION]) + struct.pack(">H", tenths) + b"0000"
    return build_frame(mac_bytes, CHECK_EXT_SET, payload=payload, remote_len=24)


def build_auto_recovery_set_frame(
    mac_bytes: bytes,
    channel: int,
    enabled: bool,
) -> bytes:
    """Build the 24-byte 0x15 AllDayStyleModel frame (sub=0xF1..0xF6)."""
    _validate_channel_1_6(channel)
    payload = bytes(
        [
            SUB_MODE_BASE + channel,
            0x00,
            1 if enabled else 0,
            0x00,
            0x00,
            0x00,
            0x00,
        ]
    )
    return build_frame(mac_bytes, CHECK_EXT_SET, payload=payload, remote_len=24)


def build_schedule_set_frame(
    mac_bytes: bytes,
    *,
    channel: int,
    slot: int,
    enabled: bool,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
) -> bytes:
    """Build the 24-byte 0x15 OrderSetTimeModel frame (sub=0x01..0x06)."""
    _validate_channel_1_6(channel)
    if not (1 <= slot <= MAX_SCHEDULE_SLOTS):
        raise ValueError(f"Schedule slot out of range (1..{MAX_SCHEDULE_SLOTS}): {slot}")
    if not (0 <= start_hour <= 23 and 0 <= end_hour <= 23):
        raise ValueError("Hour out of range (0..23)")
    if not (0 <= start_minute <= 59 and 0 <= end_minute <= 59):
        raise ValueError("Minute out of range (0..59)")
    payload = bytes(
        [
            SUB_TIMER_BASE + channel,
            slot,
            1 if enabled else 0,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
        ]
    )
    return build_frame(mac_bytes, CHECK_EXT_SET, payload=payload, remote_len=24)


def build_cycle_set_frame(
    mac_bytes: bytes,
    *,
    channel: int,
    open_hour: int = 0,
    open_minute: int = 0,
    open_second: int = 0,
    close_hour: int = 0,
    close_minute: int = 0,
    close_second: int = 0,
) -> bytes:
    """Build the 24-byte 0x15 SetXunHuanTimes frame (sub=0xE1..0xE6)."""
    _validate_channel_1_6(channel)
    for label, value, upper in (
        ("open_hour", open_hour, 23),
        ("close_hour", close_hour, 23),
        ("open_minute", open_minute, 59),
        ("close_minute", close_minute, 59),
        ("open_second", open_second, 59),
        ("close_second", close_second, 59),
    ):
        if not (0 <= value <= upper):
            raise ValueError(f"{label} out of range (0..{upper}): {value}")
    payload = bytes(
        [
            SUB_CYCLE_BASE + channel,
            open_hour,
            open_minute,
            open_second,
            close_hour,
            close_minute,
            close_second,
        ]
    )
    return build_frame(mac_bytes, CHECK_EXT_SET, payload=payload, remote_len=24)


def build_provision_server_frame(
    server_host: str,
    env_marker: bytes = b"\xbb\xbb",
) -> bytes:
    """Build the 39-byte UDP 0x07 frame (OrderFunctionCode7) to repoint the strip."""
    host = server_host.strip()
    if not host:
        raise ValueError("Server host cannot be empty")
    try:
        host_bytes = host.encode("ascii")
    except UnicodeEncodeError as err:
        raise ValueError("Server host must be ASCII") from err
    if len(host_bytes) > 20:
        raise ValueError(f"Server host exceeds 20-byte firmware limit: {host!r}")
    if len(env_marker) != 2:
        raise ValueError("Environment marker must be 2 bytes")

    realm_padded = host_bytes.ljust(20, b"\x00")
    return build_frame(
        b"\x00" * 6,
        CHECK_PROVISION_SERVER,
        payload=realm_padded + env_marker,
        remote_len=PROVISION_FRAME_LENGTH,
        src_mac_bytes=b"\x00" * 6,
        dst_mac_bytes=b"\x00" * 6,
    )


def parse_provision_server_reply(frame: bytes) -> ProvisionResult:
    """Parse a 20-byte UDP 0x07 acknowledgement (BackFunctionCode7_11)."""
    if len(frame) != PROVISION_REPLY_LENGTH:
        raise ProtocolError(f"Unexpected 0x07 reply length: {len(frame)}")
    if frame[0] != 0x01 or frame[1] != CHECK_PROVISION_SERVER:
        raise ProtocolError(
            f"Unexpected 0x07 reply header: 0x{frame[0]:02X} 0x{frame[1]:02X}"
        )
    mac = extract_frame_mac(frame)
    return ProvisionResult(
        mac=mac,
        status=frame[15],
        vendor=frame[16],
        hardware_type=frame[17],
    )


async def async_provision_local_server(
    device_ip: str,
    server_host: str,
    *,
    target_port: int = PROVISION_UDP_PORT,
    local_port: int = PROVISION_LOCAL_UDP_PORT,
    timeout: float = 2.5,
) -> ProvisionResult:
    """Send UDP 0x07 to repoint a LAN strip directly to a local server IP/host."""
    frame = build_provision_server_frame(server_host)

    def _send_and_recv() -> bytes:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", local_port))
            sock.settimeout(timeout)
            sock.sendto(frame, (device_ip, target_port))
            data, _addr = sock.recvfrom(256)
            return data
        except TimeoutError as err:
            raise CannotConnect(
                f"No UDP 0x07 acknowledgement from {device_ip}:{target_port}"
            ) from err
        except OSError as err:
            raise CannotConnect(
                f"UDP 0x07 provisioning failed for {device_ip}:{target_port}: {err}"
            ) from err
        finally:
            sock.close()

    reply = await asyncio.to_thread(_send_and_recv)
    return parse_provision_server_reply(reply)


def build_heartbeat_ack_frame(mac_bytes: bytes) -> bytes:
    """Build the 17-byte 0x08 heartbeat/state acknowledgement frame."""
    return build_frame(
        mac_bytes,
        CHECK_HEARTBEAT,
        payload=b"",
        remote_len=17,
        direction=0x01,
    )


def build_device_time_sync_frame(
    mac_bytes: bytes,
    now: dt.datetime | None = None,
) -> bytes:
    """Build the 25-byte 0x01 device login ACK + local clock sync frame."""
    current = dt.datetime.now().astimezone() if now is None else now
    payload = struct.pack(
        ">HBBBBBB",
        current.year,
        current.month,
        current.day,
        current.hour,
        current.minute,
        current.second,
        current.isoweekday(),
    )
    return build_frame(
        mac_bytes,
        CHECK_DEVICE_REGISTER,
        payload=payload,
        remote_len=25,
        direction=0x01,
        src_mac_bytes=b"\x00" * 6,
    )


def extract_frame_mac(frame: bytes) -> str:
    """Return the non-zero device MAC carried in bytes 2..8 or 8..14."""
    if len(frame) < 14:
        raise ProtocolError(f"Frame too short to extract MAC: {len(frame)}")
    first = frame[2:8]
    if first != b"\x00" * 6:
        return first.hex().upper()
    second = frame[8:14]
    if second != b"\x00" * 6:
        return second.hex().upper()
    raise ProtocolError("Frame contains all-zero MAC fields")


def validate_frame_mac(frame: bytes, mac_bytes: bytes) -> None:
    """Validate that a frame belongs to the expected device MAC."""
    if len(frame) < 14:
        raise ProtocolError(f"Reply too short to validate MAC: {len(frame)}")
    if mac_bytes not in (frame[2:8], frame[8:14]):
        raise ProtocolError("Reply MAC does not match the configured device")


def parse_main_state_frame(
    frame: bytes,
    mac: str,
    *,
    expected_checks: tuple[int, ...] = (CHECK_QUERY,),
    preserve_feed_from: DeviceState | None = None,
) -> DeviceState:
    """Parse a 46-byte main state frame (0x06 reply or 0x08 device push)."""
    if len(frame) != MAIN_STATE_FRAME_LENGTH:
        raise ProtocolError(f"Unexpected main reply length: {len(frame)}")
    if frame[1] not in expected_checks:
        raise ProtocolError(f"Unexpected main reply check code: 0x{frame[1]:02X}")

    norm_mac = normalize_mac(mac)
    validate_frame_mac(frame, bytes.fromhex(norm_mac))

    payload = frame[15:-2]
    channels = {payload[i]: payload[i + 1] == 1 for i in range(0, 14, 2)}

    state = DeviceState(
        mac=norm_mac,
        channels=channels,
        heating_status=payload[14] == 1,
        heating_relay=channels.get(7, False),
        water_temperature_c=int.from_bytes(payload[15:17], "big") / 10.0,
        heat_target_temperature_c=int.from_bytes(payload[17:19], "big") / 10.0,
        sterilizer_on=payload[19] == 1,
        feed_summary_raw=payload[20],
        power_w=int.from_bytes(payload[21:23], "big") / 10.0,
        warning_enabled=payload[23] == 1,
        warning_low_temperature_c=int.from_bytes(payload[24:26], "big") / 10.0,
        warning_high_temperature_c=int.from_bytes(payload[26:28], "big") / 10.0,
        feed_enabled=payload[28] == 1,
        raw_main_hex=frame.hex().upper(),
    )
    if preserve_feed_from is not None:
        return replace(
            state,
            feed_duration_minutes=preserve_feed_from.feed_duration_minutes,
            feed_select_mask=preserve_feed_from.feed_select_mask,
            feed_status_mask=preserve_feed_from.feed_status_mask,
            raw_feed_hex=preserve_feed_from.raw_feed_hex,
            raw_water_temperature_c=preserve_feed_from.raw_water_temperature_c,
            temp_calibration_offset_c=preserve_feed_from.temp_calibration_offset_c,
            energy_today_kwh=preserve_feed_from.energy_today_kwh,
            energy_month_kwh=preserve_feed_from.energy_month_kwh,
            energy_power_w=preserve_feed_from.energy_power_w,
            energy_unsupported_placeholder=preserve_feed_from.energy_unsupported_placeholder,
            channel_timer_modes=dict(preserve_feed_from.channel_timer_modes),
            channel_timer_mode_raw=dict(preserve_feed_from.channel_timer_mode_raw),
            channel_schedules={
                k: list(v) for k, v in preserve_feed_from.channel_schedules.items()
            },
            channel_cycles=dict(preserve_feed_from.channel_cycles),
        )
    return state


def apply_feed_config_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 21-byte 0x16 sub=0x09 feed-config frame into a DeviceState."""
    if len(frame) != FEED_CONFIG_FRAME_LENGTH:
        raise ProtocolError(f"Unexpected feed reply length: {len(frame)}")
    if frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected feed reply check code: 0x{frame[1]:02X}")

    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if not payload or payload[0] != SUB_FEED_CONFIG:
        raise ProtocolError(f"Unexpected feed reply payload: {payload.hex().upper()}")

    return replace(
        state,
        feed_duration_minutes=payload[1],
        feed_select_mask=payload[2] if len(payload) > 2 else None,
        feed_status_mask=payload[3] if len(payload) > 3 else None,
        raw_feed_hex=frame.hex().upper(),
    )


def apply_energy_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 0x16 sub=0x08 energy/power reply into a DeviceState."""
    if len(frame) < 24 or frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected energy reply: len={len(frame)}")
    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if len(payload) < 7 or payload[0] != SUB_ENERGY:
        raise ProtocolError(f"Unexpected energy payload: {payload.hex().upper()}")

    data = payload[1:]
    if data == ENERGY_PLACEHOLDER_BYTES:
        return replace(
            state,
            energy_today_kwh=None,
            energy_month_kwh=None,
            energy_power_w=None,
            energy_unsupported_placeholder=True,
        )

    day_raw, month_raw, power_raw = struct.unpack_from(">HHH", data, 0)
    return replace(
        state,
        energy_today_kwh=day_raw / 10.0,
        energy_month_kwh=month_raw / 10.0,
        energy_power_w=power_raw / 10.0,
        energy_unsupported_placeholder=False,
    )


def apply_temp_calibration_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 0x16 sub=0x0B temperature calibration reply into a DeviceState."""
    if len(frame) < 22 or frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected calibration reply: len={len(frame)}")
    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if len(payload) < 5 or payload[0] != SUB_TEMP_CALIBRATION:
        raise ProtocolError(f"Unexpected calibration payload: {payload.hex().upper()}")

    arrow = payload[1]
    offset_mag = payload[2] / 10.0
    raw_temp = int.from_bytes(payload[3:5], "big") / 10.0
    if offset_mag == 0.0:
        signed_offset = 0.0
    else:
        signed_offset = offset_mag if arrow == 1 else -offset_mag

    return replace(
        state,
        raw_water_temperature_c=raw_temp,
        temp_calibration_offset_c=round(signed_offset, 1),
    )


def apply_channel_mode_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 19-byte 0x16 sub=0xF1..0xF6 channel timer mode reply."""
    if len(frame) < 19 or frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected mode reply: len={len(frame)}")
    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if len(payload) < 2 or not (0xF1 <= payload[0] <= 0xF6):
        raise ProtocolError(f"Unexpected mode payload: {payload.hex().upper()}")

    channel = payload[0] - SUB_MODE_BASE
    raw_style = payload[1]
    modes = dict(state.channel_timer_modes)
    modes[channel] = decode_timer_mode(raw_style)
    raws = dict(state.channel_timer_mode_raw)
    raws[channel] = raw_style
    return replace(state, channel_timer_modes=modes, channel_timer_mode_raw=raws)


def apply_channel_schedule_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 0x16 sub=0x01..0x06 schedule list reply."""
    if len(frame) < 19 or frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected schedule reply: len={len(frame)}")
    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if len(payload) < 2 or not (1 <= payload[0] <= 6):
        raise ProtocolError(f"Unexpected schedule payload: {payload.hex().upper()}")

    channel = payload[0]
    count = payload[1]
    expected_payload_len = 2 + count * 6
    if len(payload) < expected_payload_len:
        raise ProtocolError(
            f"Truncated schedule payload for ch{channel}: "
            f"expected {expected_payload_len}B, got {len(payload)}B"
        )

    slots: list[ScheduleSlot] = []
    pos = 2
    for _ in range(count):
        slot_num, onoff, sh, sm, eh, em = payload[pos : pos + 6]
        pos += 6
        slots.append(
            ScheduleSlot(
                slot=slot_num,
                enabled=onoff == 1,
                start_hour=sh,
                start_minute=sm,
                end_hour=eh,
                end_minute=em,
            )
        )

    schedules = {k: list(v) for k, v in state.channel_schedules.items()}
    schedules[channel] = slots
    return replace(state, channel_schedules=schedules)


def apply_channel_cycle_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 24-byte 0x16 sub=0xE1..0xE6 cycle timer reply."""
    if len(frame) < 24 or frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected cycle reply: len={len(frame)}")
    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if len(payload) < 7 or not (0xE1 <= payload[0] <= 0xE6):
        raise ProtocolError(f"Unexpected cycle payload: {payload.hex().upper()}")

    channel = payload[0] - SUB_CYCLE_BASE
    oh, om, os_, ch, cm, cs = payload[1:7]
    cycles = dict(state.channel_cycles)
    cycles[channel] = CycleTimerConfig(
        open_hour=oh,
        open_minute=om,
        open_second=os_,
        close_hour=ch,
        close_minute=cm,
        close_second=cs,
    )
    return replace(state, channel_cycles=cycles)


def apply_ext_reply_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Dispatch any 0x16 extended query reply frame and merge into DeviceState."""
    if len(frame) < MIN_FRAME_LENGTH or frame[1] != CHECK_EXT_QUERY:
        raise ProtocolError(f"Unexpected 0x16 frame: len={len(frame)}")
    payload = frame[15:-2]
    if not payload:
        raise ProtocolError("Empty 0x16 reply payload")
    sub = payload[0]
    if sub == SUB_FEED_CONFIG:
        return apply_feed_config_frame(state, frame, mac_bytes)
    if sub == SUB_ENERGY:
        return apply_energy_frame(state, frame, mac_bytes)
    if sub == SUB_TEMP_CALIBRATION:
        return apply_temp_calibration_frame(state, frame, mac_bytes)
    if 0xF1 <= sub <= 0xF6:
        return apply_channel_mode_frame(state, frame, mac_bytes)
    if 0x01 <= sub <= 0x06:
        return apply_channel_schedule_frame(state, frame, mac_bytes)
    if 0xE1 <= sub <= 0xE6:
        return apply_channel_cycle_frame(state, frame, mac_bytes)
    raise ProtocolError(f"Unsupported 0x16 sub-code: 0x{sub:02X}")


class SmartStripCloudClient:
    """Cloud TCP client based on the reversed smart strip socket protocol."""

    _LOGIN_CHECK = CHECK_LOGIN
    _QUERY_CHECK = CHECK_QUERY
    _ONOFF_CHECK = CHECK_ONOFF
    _STERILIZER_CHECK = CHECK_STERILIZER
    _FEED_QUERY_CHECK = CHECK_EXT_QUERY

    def __init__(self, host: str, port: int, mac: str) -> None:
        """Initialize the client."""
        self._host = host
        self._port = port
        self._mac = normalize_mac(mac)
        self._mac_bytes = bytes.fromhex(self._mac)
        self._request_lock = asyncio.Lock()
        self._last_state: DeviceState | None = None

    @property
    def mac(self) -> str:
        """Return the normalized MAC."""
        return self._mac

    @property
    def is_connected(self) -> bool:
        """Cloud mode uses short-lived TCP sessions; return False for local link."""
        return False

    async def async_query_full_state(self) -> DeviceState:
        """Log in and fetch both the main state and the feed configuration."""
        async with self._request_lock:
            return await self._async_query_full_state_once()

    async def async_query_full_state_with_retry(self) -> DeviceState:
        """Fetch state and retry once for transient cloud socket failures."""
        async with self._request_lock:
            return await self._async_query_full_state_with_retry_unlocked()

    async def _async_query_full_state_with_retry_unlocked(self) -> DeviceState:
        """Fetch state and retry once while the request lock is already held."""
        try:
            return await self._async_query_full_state_once()
        except SmartStripError:
            await asyncio.sleep(0.4)
            return await self._async_query_full_state_once()

    async def _async_query_full_state_once(self) -> DeviceState:
        """Log in and fetch both state frames once."""
        reader, writer = await self._async_open_connection()
        try:
            await self._async_login(reader, writer)
            main_frame = await self._async_send_and_expect(
                reader,
                writer,
                self._build_query_frame(),
                expected_check=self._QUERY_CHECK,
            )
            feed_frame = await self._async_send_and_expect(
                reader,
                writer,
                self._build_feed_query_frame(),
                expected_check=self._FEED_QUERY_CHECK,
                expected_sub=SUB_FEED_CONFIG,
            )
        finally:
            await self._async_close_writer(writer)

        state = parse_main_state_frame(
            main_frame,
            self._mac,
            expected_checks=(self._QUERY_CHECK,),
            preserve_feed_from=self._last_state,
        )
        state = apply_feed_config_frame(state, feed_frame, self._mac_bytes)
        self._last_state = state
        return state

    async def async_refresh_extended_state(self) -> DeviceState:
        """Query main state plus all extended 0x16 sub-commands over cloud."""
        async with self._request_lock:
            reader, writer = await self._async_open_connection()
            try:
                await self._async_login(reader, writer)
                main_frame = await self._async_send_and_expect(
                    reader,
                    writer,
                    self._build_query_frame(),
                    expected_check=self._QUERY_CHECK,
                )
                state = parse_main_state_frame(
                    main_frame,
                    self._mac,
                    expected_checks=(self._QUERY_CHECK,),
                    preserve_feed_from=self._last_state,
                )
                subs = [
                    SUB_FEED_CONFIG,
                    SUB_TEMP_CALIBRATION,
                    SUB_ENERGY,
                    *(SUB_MODE_BASE + ch for ch in TIMER_CHANNELS),
                    *(SUB_TIMER_BASE + ch for ch in TIMER_CHANNELS),
                    *(SUB_CYCLE_BASE + ch for ch in TIMER_CHANNELS),
                ]
                for sub in subs:
                    try:
                        frame = await self._async_send_and_expect(
                            reader,
                            writer,
                            build_ext_query_frame(self._mac_bytes, sub),
                            expected_check=CHECK_EXT_QUERY,
                            expected_sub=sub,
                        )
                        state = apply_ext_reply_frame(state, frame, self._mac_bytes)
                    except ProtocolError:
                        pass
                    await asyncio.sleep(0.12)
            finally:
                await self._async_close_writer(writer)

            self._last_state = state
            return state

    async def async_set_relay(self, relay_number: int, enabled: bool) -> DeviceState:
        """Set a numbered relay and return a refreshed state."""
        if relay_number < 1 or relay_number > 7:
            raise ValueError(f"Relay number out of range: {relay_number}")

        async with self._request_lock:
            await self._async_send_command(
                self._build_onoff_frame(relay_number, enabled),
            )
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_set_sterilizer(self, enabled: bool) -> DeviceState:
        """Set the sterilizer lamp and return a refreshed state."""
        async with self._request_lock:
            await self._async_send_command(
                self._build_sterilizer_frame(enabled),
            )
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_trigger_feeding(self, enabled: bool = True) -> DeviceState:
        """Start (True) or cancel (False) one-key feeding and return refreshed state."""
        async with self._request_lock:
            await self._async_send_command(
                build_feed_trigger_frame(self._mac_bytes, enabled=enabled),
            )
            await asyncio.sleep(1.1)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_set_heat_target_temperature(self, temp_c: float) -> DeviceState:
        """Set heater target temperature (0x0E) and refresh main state."""
        frame = build_hot_water_frame(self._mac_bytes, temp_c)
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_set_temperature_alarm(self, enabled: bool) -> DeviceState:
        """Enable or disable high/low water temperature alarm (0x05)."""
        frame = build_warning_frame(
            self._mac_bytes,
            mode=WARN_MODE_ON if enabled else WARN_MODE_OFF,
        )
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_set_temperature_alarm_thresholds(
        self,
        low_temp_c: float,
        high_temp_c: float,
    ) -> DeviceState:
        """Update high/low temperature alarm thresholds (0x05 mode=2)."""
        frame = build_warning_frame(
            self._mac_bytes,
            mode=WARN_MODE_SET_THRESHOLDS,
            low_temp_c=low_temp_c,
            high_temp_c=high_temp_c,
        )
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_set_feeding_config(
        self,
        *,
        duration_minutes: int,
        select_mask: int,
        status_mask: int,
    ) -> DeviceState:
        """Write feeding pause duration and channel masks (0x15 sub=0x09)."""
        frame = build_feed_config_set_frame(
            self._mac_bytes,
            duration_minutes=duration_minutes,
            select_mask=select_mask,
            status_mask=status_mask,
        )
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_with_retry_unlocked()

    async def async_set_temperature_calibration(
        self,
        standard_temp_c: float | None,
    ) -> DeviceState:
        """Write or cancel temperature probe calibration (0x15 sub=0x0B)."""
        raw_temp = (
            self._last_state.raw_water_temperature_c
            if self._last_state is not None
            else None
        )
        frame = build_temp_calibration_set_frame(
            self._mac_bytes,
            standard_temp_c,
            raw_temp_c=raw_temp,
        )
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_ext_and_main_unlocked(
                (SUB_TEMP_CALIBRATION,)
            )

    async def async_set_auto_recovery(self, channel: int, enabled: bool) -> DeviceState:
        """Toggle 10-minute auto-recovery mode on one channel (0x15 sub=0xF1..F6)."""
        frame = build_auto_recovery_set_frame(self._mac_bytes, channel, enabled)
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_ext_and_main_unlocked(
                (SUB_MODE_BASE + channel,)
            )

    async def async_set_channel_schedule(
        self,
        *,
        channel: int,
        slot: int,
        enabled: bool,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> DeviceState:
        """Write one hardware time-window schedule slot (0x15 sub=0x01..06)."""
        frame = build_schedule_set_frame(
            self._mac_bytes,
            channel=channel,
            slot=slot,
            enabled=enabled,
            start_hour=start_hour,
            start_minute=start_minute,
            end_hour=end_hour,
            end_minute=end_minute,
        )
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_ext_and_main_unlocked(
                (SUB_TIMER_BASE + channel, SUB_MODE_BASE + channel)
            )

    async def async_set_channel_cycle(
        self,
        *,
        channel: int,
        open_hour: int = 0,
        open_minute: int = 0,
        open_second: int = 0,
        close_hour: int = 0,
        close_minute: int = 0,
        close_second: int = 0,
    ) -> DeviceState:
        """Write one hardware cyclic timer (0x15 sub=0xE1..E6)."""
        frame = build_cycle_set_frame(
            self._mac_bytes,
            channel=channel,
            open_hour=open_hour,
            open_minute=open_minute,
            open_second=open_second,
            close_hour=close_hour,
            close_minute=close_minute,
            close_second=close_second,
        )
        async with self._request_lock:
            await self._async_send_command(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_ext_and_main_unlocked(
                (SUB_CYCLE_BASE + channel, SUB_MODE_BASE + channel)
            )

    async def _async_query_ext_and_main_unlocked(
        self,
        sub_codes: tuple[int, ...],
    ) -> DeviceState:
        """Query main state plus targeted 0x16 sub-codes while lock is held."""
        reader, writer = await self._async_open_connection()
        try:
            await self._async_login(reader, writer)
            main_frame = await self._async_send_and_expect(
                reader,
                writer,
                self._build_query_frame(),
                expected_check=self._QUERY_CHECK,
            )
            state = parse_main_state_frame(
                main_frame,
                self._mac,
                expected_checks=(self._QUERY_CHECK,),
                preserve_feed_from=self._last_state,
            )
            for sub in sub_codes:
                frame = await self._async_send_and_expect(
                    reader,
                    writer,
                    build_ext_query_frame(self._mac_bytes, sub),
                    expected_check=CHECK_EXT_QUERY,
                    expected_sub=sub,
                )
                state = apply_ext_reply_frame(state, frame, self._mac_bytes)
        finally:
            await self._async_close_writer(writer)
        self._last_state = state
        return state

    async def _async_send_command(self, frame: bytes) -> None:
        """Send a command after logging in, ignoring any command ack frames."""
        reader, writer = await self._async_open_connection()
        try:
            await self._async_login(reader, writer)
            await self._async_write_frame(writer, frame)
            await self._async_read_frames(
                reader,
                idle_timeout=0.5,
                max_frames=8,
                allow_empty=True,
            )
        finally:
            await self._async_close_writer(writer)

    @staticmethod
    async def _async_close_writer(writer: asyncio.StreamWriter) -> None:
        """Close the socket writer without letting teardown OSErrors mask real failures."""
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    async def _async_write_frame(
        self,
        writer: asyncio.StreamWriter,
        frame: bytes,
    ) -> None:
        """Write one frame and drain the transport, wrapping socket errors."""
        try:
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=5)
        except (OSError, TimeoutError) as err:
            raise CannotConnect(
                f"Cannot write to {self._host}:{self._port}"
            ) from err

    async def _async_open_connection(
        self,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open the TCP connection."""
        try:
            return await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port),
                timeout=5,
            )
        except (OSError, TimeoutError) as err:
            raise CannotConnect(f"Cannot connect to {self._host}:{self._port}") from err

    async def _async_login(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Send the login frame and verify the reply."""
        reply = await self._async_send_and_expect(
            reader,
            writer,
            self._build_login_frame(),
            expected_check=self._LOGIN_CHECK,
        )
        if len(reply) != 26:
            raise ProtocolError(f"Unexpected login reply length: {len(reply)}")
        login_status = reply[15]
        if login_status != 1:
            raise ProtocolError(f"Login rejected with status {login_status}")

    async def _async_send_and_expect(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        frame: bytes,
        *,
        expected_check: int,
        expected_sub: int | None = None,
    ) -> bytes:
        """Send one frame and return the last reply with matching check/sub code."""
        await self._async_write_frame(writer, frame)

        replies = await self._async_read_frames(reader, idle_timeout=1.5, max_frames=8)
        for reply in reversed(replies):
            if reply[0] == 0x01 and reply[1] == expected_check:
                if expected_sub is not None and (
                    len(reply) <= 15 or reply[15] != expected_sub
                ):
                    continue
                self._validate_reply_mac(reply)
                return reply

        raise ProtocolError(
            f"No reply with check code 0x{expected_check:02X}"
            + (f" sub=0x{expected_sub:02X}" if expected_sub is not None else "")
            + f"; got {[f[1] for f in replies]}"
        )

    async def _async_read_frames(
        self,
        reader: asyncio.StreamReader,
        *,
        idle_timeout: float,
        max_frames: int,
        allow_empty: bool = False,
        total_timeout: float | None = None,
    ) -> list[bytes]:
        """Read and split one or more protocol frames from the stream."""
        buffer = bytearray()
        frames: list[bytes] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (
            total_timeout if total_timeout is not None else idle_timeout * 3
        )

        while len(frames) < max_frames:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break

            try:
                chunk = await asyncio.wait_for(
                    reader.read(1024),
                    timeout=min(idle_timeout, remaining),
                )
            except TimeoutError:
                break
            except OSError as err:
                raise CannotConnect(
                    f"Connection lost while reading from {self._host}:{self._port}"
                ) from err

            if not chunk:
                break

            buffer.extend(chunk)
            while True:
                if len(buffer) < 15:
                    break

                frame_len = buffer[14]
                if frame_len < MIN_FRAME_LENGTH:
                    raise ProtocolError(f"Invalid frame length byte: {frame_len}")
                if len(buffer) < frame_len:
                    break

                frames.append(bytes(buffer[:frame_len]))
                del buffer[:frame_len]
                if len(frames) >= max_frames:
                    break

        if not frames and not allow_empty:
            raise ProtocolError("No reply frames received")

        return frames

    def _validate_reply_mac(self, frame: bytes) -> None:
        """Validate that a reply belongs to the configured device."""
        validate_frame_mac(frame, self._mac_bytes)

    def _build_login_frame(self) -> bytes:
        timestamp_ms = int(time.time() * 1000)
        payload = struct.pack(">q", timestamp_ms)
        return self._build_frame(self._LOGIN_CHECK, payload=payload, remote_len=25)

    def _build_query_frame(self) -> bytes:
        return build_query_frame(self._mac_bytes)

    def _build_onoff_frame(self, relay_number: int, enabled: bool) -> bytes:
        return build_onoff_frame(self._mac_bytes, relay_number, enabled)

    def _build_sterilizer_frame(self, enabled: bool) -> bytes:
        return build_sterilizer_frame(self._mac_bytes, enabled)

    def _build_feed_query_frame(self) -> bytes:
        return build_feed_query_frame(self._mac_bytes)

    def _build_feed_trigger_frame(self, enabled: bool = True) -> bytes:
        return build_feed_trigger_frame(self._mac_bytes, enabled=enabled)

    def _build_frame(self, check_code: int, *, payload: bytes, remote_len: int) -> bytes:
        return build_frame(
            self._mac_bytes,
            check_code,
            payload=payload,
            remote_len=remote_len,
        )

    def _parse_main_state(self, frame: bytes) -> DeviceState:
        """Parse the main 46-byte query reply."""
        return parse_main_state_frame(
            frame,
            self._mac,
            expected_checks=(self._QUERY_CHECK,),
        )

    def _apply_feed_config(self, state: DeviceState, frame: bytes) -> DeviceState:
        """Merge the dedicated feed-config query into the state."""
        return apply_feed_config_frame(state, frame, self._mac_bytes)
