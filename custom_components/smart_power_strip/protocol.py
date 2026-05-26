"""Async protocol client for the cloud-connected smart power strip."""

from __future__ import annotations

import asyncio
import struct
import time
from dataclasses import dataclass, replace


class SmartStripError(Exception):
    """Base protocol error."""


class CannotConnect(SmartStripError):
    """Raised when the cloud socket cannot be reached."""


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


class SmartStripCloudClient:
    """Minimal cloud client based on the reversed smart strip socket protocol."""

    _LOGIN_CHECK = 0x00
    _QUERY_CHECK = 0x06
    _ONOFF_CHECK = 0x03
    _STERILIZER_CHECK = 0x0D
    _FEED_QUERY_CHECK = 0x16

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
            writer.close()
            await writer.wait_closed()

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
            writer.write(frame)
            await writer.drain()
            await self._async_read_frames(
                reader,
                idle_timeout=0.5,
                max_frames=8,
                allow_empty=True,
            )
        finally:
            writer.close()
            await writer.wait_closed()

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
        writer.write(frame)
        await writer.drain()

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
    ) -> list[bytes]:
        """Read and split one or more protocol frames from the stream."""
        buffer = bytearray()
        frames: list[bytes] = []

        while len(frames) < max_frames:
            try:
                chunk = await asyncio.wait_for(reader.read(1024), timeout=idle_timeout)
            except TimeoutError:
                break

            if not chunk:
                break

            buffer.extend(chunk)
            while True:
                if len(buffer) < 15:
                    break

                frame_len = buffer[14]
                if frame_len < 17:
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
        if len(frame) < 14:
            raise ProtocolError(f"Reply too short to validate MAC: {len(frame)}")
        if self._mac_bytes not in (frame[2:8], frame[8:14]):
            raise ProtocolError("Reply MAC does not match the configured device")

    def _build_login_frame(self) -> bytes:
        timestamp_ms = int(time.time() * 1000)
        payload = struct.pack(">q", timestamp_ms)
        return self._build_frame(self._LOGIN_CHECK, payload=payload, remote_len=25)

    def _build_query_frame(self) -> bytes:
        return self._build_frame(self._QUERY_CHECK, payload=b"", remote_len=17)

    def _build_onoff_frame(self, relay_number: int, enabled: bool) -> bytes:
        payload = bytes([relay_number, 1 if enabled else 0])
        return self._build_frame(self._ONOFF_CHECK, payload=payload, remote_len=19)

    def _build_sterilizer_frame(self, enabled: bool) -> bytes:
        payload = bytes([1 if enabled else 0])
        return self._build_frame(self._STERILIZER_CHECK, payload=payload, remote_len=18)

    def _build_feed_query_frame(self) -> bytes:
        payload = bytes([9])
        return self._build_frame(self._FEED_QUERY_CHECK, payload=payload, remote_len=18)

    def _build_feed_trigger_frame(self) -> bytes:
        payload = bytes([1])
        return self._build_frame(0x0C, payload=payload, remote_len=18)

    def _build_frame(self, check_code: int, *, payload: bytes, remote_len: int) -> bytes:
        return (
            bytes([0x00, check_code])
            + self._mac_bytes
            + self._mac_bytes
            + bytes([remote_len])
            + payload
            + b"\x00\x00"
        )

    def _parse_main_state(self, frame: bytes) -> DeviceState:
        """Parse the main 46-byte query reply."""
        if len(frame) != 46:
            raise ProtocolError(f"Unexpected main reply length: {len(frame)}")
        if frame[1] != self._QUERY_CHECK:
            raise ProtocolError(f"Unexpected main reply check code: 0x{frame[1]:02X}")
        self._validate_reply_mac(frame)

        payload = frame[15:-2]
        channels = {payload[i]: payload[i + 1] == 1 for i in range(0, 14, 2)}

        return DeviceState(
            mac=self._mac,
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

    def _apply_feed_config(self, state: DeviceState, frame: bytes) -> DeviceState:
        """Merge the dedicated feed-config query into the state."""
        if len(frame) != 21:
            raise ProtocolError(f"Unexpected feed reply length: {len(frame)}")
        if frame[1] != self._FEED_QUERY_CHECK:
            raise ProtocolError(f"Unexpected feed reply check code: 0x{frame[1]:02X}")
        self._validate_reply_mac(frame)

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
