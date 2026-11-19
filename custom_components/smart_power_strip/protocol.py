"""Async protocol primitives and cloud client for the smart power strip."""

from __future__ import annotations

import asyncio
import datetime as dt
import struct
import time
from dataclasses import dataclass, replace


CHECK_LOGIN = 0x00
CHECK_DEVICE_REGISTER = 0x01
CHECK_ONOFF = 0x03
CHECK_QUERY = 0x06
CHECK_HEARTBEAT = 0x08
CHECK_FEED_TRIGGER = 0x0C
CHECK_STERILIZER = 0x0D
CHECK_TELEMETRY = 0x11
CHECK_FEED_QUERY = 0x16

MAX_FRAME_LENGTH = 256
MIN_FRAME_LENGTH = 17
MAIN_STATE_FRAME_LENGTH = 46
FEED_CONFIG_FRAME_LENGTH = 21


class SmartStripError(Exception):
    """Base protocol error."""


class CannotConnect(SmartStripError):
    """Raised when the strip or cloud socket cannot be reached."""


class ProtocolError(SmartStripError):
    """Raised when a reply is malformed or unexpected."""


@dataclass(slots=True)
class DeviceState:
    """Parsed device state."""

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


def normalize_mac(mac: str) -> str:
    """Normalize MAC strings to 12 uppercase hex digits."""
    clean = "".join(ch for ch in mac if ch.isalnum()).upper()
    if len(clean) != 12 or any(ch not in "0123456789ABCDEF" for ch in clean):
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return clean


def build_frame(
    mac_bytes: bytes,
    check_code: int,
    *,
    payload: bytes,
    remote_len: int | None = None,
    direction: int = 0x00,
    src_mac_bytes: bytes | None = None,
) -> bytes:
    """Build one binary protocol frame."""
    src = mac_bytes if src_mac_bytes is None else src_mac_bytes
    frame_len = (17 + len(payload)) if remote_len is None else remote_len
    return (
        bytes([direction, check_code])
        + src
        + mac_bytes
        + bytes([frame_len])
        + payload
        + b"\x00\x00"
    )


def build_query_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x06 main state query frame."""
    return build_frame(mac_bytes, CHECK_QUERY, payload=b"", remote_len=17)


def build_onoff_frame(mac_bytes: bytes, relay_number: int, enabled: bool) -> bytes:
    """Build the 0x03 relay control frame."""
    if relay_number < 1 or relay_number > 7:
        raise ValueError(f"Relay number out of range: {relay_number}")
    return build_frame(
        mac_bytes,
        CHECK_ONOFF,
        payload=bytes([relay_number, 1 if enabled else 0]),
        remote_len=19,
    )


def build_sterilizer_frame(mac_bytes: bytes, enabled: bool) -> bytes:
    """Build the 0x0D sterilizer lamp control frame."""
    return build_frame(
        mac_bytes,
        CHECK_STERILIZER,
        payload=bytes([1 if enabled else 0]),
        remote_len=18,
    )


def build_feed_query_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x16 feed configuration query frame."""
    return build_frame(mac_bytes, CHECK_FEED_QUERY, payload=bytes([9]), remote_len=18)


def build_feed_trigger_frame(mac_bytes: bytes) -> bytes:
    """Build the 0x0C one-key feeding trigger frame."""
    return build_frame(mac_bytes, CHECK_FEED_TRIGGER, payload=bytes([1]), remote_len=18)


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
        )
    return state


def apply_feed_config_frame(
    state: DeviceState,
    frame: bytes,
    mac_bytes: bytes | None = None,
) -> DeviceState:
    """Merge a 21-byte 0x16 feed-config frame into a DeviceState."""
    if len(frame) != FEED_CONFIG_FRAME_LENGTH:
        raise ProtocolError(f"Unexpected feed reply length: {len(frame)}")
    if frame[1] != CHECK_FEED_QUERY:
        raise ProtocolError(f"Unexpected feed reply check code: 0x{frame[1]:02X}")

    expected_mac_bytes = bytes.fromhex(state.mac) if mac_bytes is None else mac_bytes
    validate_frame_mac(frame, expected_mac_bytes)

    payload = frame[15:-2]
    if not payload or payload[0] != 9:
        raise ProtocolError(f"Unexpected feed reply payload: {payload.hex().upper()}")

    return replace(
        state,
        feed_duration_minutes=payload[1],
        feed_select_mask=payload[2] if len(payload) > 2 else None,
        feed_status_mask=payload[3] if len(payload) > 3 else None,
        raw_feed_hex=frame.hex().upper(),
    )


class SmartStripCloudClient:
    """Minimal cloud client based on the reversed smart strip socket protocol."""

    _LOGIN_CHECK = CHECK_LOGIN
    _QUERY_CHECK = CHECK_QUERY
    _ONOFF_CHECK = CHECK_ONOFF
    _STERILIZER_CHECK = CHECK_STERILIZER
    _FEED_QUERY_CHECK = CHECK_FEED_QUERY

    def __init__(self, host: str, port: int, mac: str) -> None:
        """Initialize the client."""
        self._host = host
        self._port = port
        self._mac = normalize_mac(mac)
        self._mac_bytes = bytes.fromhex(self._mac)
        self._request_lock = asyncio.Lock()

    @property
    def mac(self) -> str:
        """Return the normalized MAC."""
        return self._mac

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
            )
        finally:
            await self._async_close_writer(writer)

        state = self._parse_main_state(main_frame)
        return self._apply_feed_config(state, feed_frame)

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

    async def async_trigger_feeding(self) -> DeviceState:
        """Trigger the one-key feeding command and return a refreshed state."""
        async with self._request_lock:
            await self._async_send_command(
                self._build_feed_trigger_frame(),
            )
            await asyncio.sleep(1.1)
            return await self._async_query_full_state_with_retry_unlocked()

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

    async def _async_open_connection(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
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
    ) -> bytes:
        """Send one frame and return the last reply with the expected check code."""
        await self._async_write_frame(writer, frame)

        replies = await self._async_read_frames(reader, idle_timeout=1.5, max_frames=8)
        for reply in reversed(replies):
            if reply[0] == 0x01 and reply[1] == expected_check:
                self._validate_reply_mac(reply)
                return reply

        raise ProtocolError(
            f"No reply with check code 0x{expected_check:02X}; "
            f"got {[frame[1] for frame in replies]}"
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

    def _build_feed_trigger_frame(self) -> bytes:
        return build_feed_trigger_frame(self._mac_bytes)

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
