"""Local direct TCP server hub and client for the smart power strip."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .const import LOCAL_OFFLINE_TIMEOUT, TIMER_CHANNELS
from .protocol import (
    CHECK_DEVICE_REGISTER,
    CHECK_EXT_QUERY,
    CHECK_HEARTBEAT,
    CHECK_QUERY,
    CHECK_TELEMETRY,
    MAIN_STATE_FRAME_LENGTH,
    MAX_FRAME_LENGTH,
    MIN_FRAME_LENGTH,
    SUB_CYCLE_BASE,
    SUB_ENERGY,
    SUB_FEED_CONFIG,
    SUB_MODE_BASE,
    SUB_TEMP_CALIBRATION,
    SUB_TIMER_BASE,
    WARN_MODE_OFF,
    WARN_MODE_ON,
    WARN_MODE_SET_THRESHOLDS,
    CannotConnect,
    DeviceState,
    ProtocolError,
    SmartStripError,
    apply_ext_reply_frame,
    apply_feed_config_frame,
    build_auto_recovery_set_frame,
    build_cycle_set_frame,
    build_device_time_sync_frame,
    build_ext_query_frame,
    build_feed_config_set_frame,
    build_feed_query_frame,
    build_feed_trigger_frame,
    build_heartbeat_ack_frame,
    build_hot_water_frame,
    build_onoff_frame,
    build_query_frame,
    build_schedule_set_frame,
    build_sterilizer_frame,
    build_temp_calibration_set_frame,
    build_warning_frame,
    extract_frame_mac,
    normalize_mac,
    parse_main_state_frame,
)

try:
    from homeassistant.util import dt as dt_util
except ImportError:  # pragma: no cover - standalone test fallback
    dt_util = None

_LOGGER = logging.getLogger(__name__)

PushCallback = Callable[[DeviceState], None]
WaiterKey = tuple[int, int | None]


def _local_now() -> dt.datetime:
    """Return current timezone-aware local time."""
    if dt_util is not None:
        return dt_util.now()
    return dt.datetime.now().astimezone()


def _mask_mac(mac: str) -> str:
    """Return a redacted MAC identifier for safe logging."""
    clean = normalize_mac(mac)
    return f"{clean[:6]}******"


async def _safe_close_writer(writer: asyncio.StreamWriter) -> None:
    """Close a StreamWriter without raising teardown OSErrors."""
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass


@dataclass
class _DeviceSession:
    """Active TCP session for one connected smart power strip."""

    mac: str
    mac_bytes: bytes
    writer: asyncio.StreamWriter
    peer_ip: str
    connected_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    reported_ip: str | None = None
    firmware_version: int | None = None
    hardware_type: int | None = None
    frames_received: int = 0
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiters: dict[WaiterKey, list[asyncio.Future[bytes]]] = field(default_factory=dict)
    closed: bool = False

    async def async_write(self, frame: bytes) -> None:
        """Serialize frame writes onto the strip's persistent socket."""
        if self.closed or self.writer.is_closing():
            raise CannotConnect("Local strip session is closed")
        async with self.write_lock:
            if self.closed or self.writer.is_closing():
                raise CannotConnect("Local strip session is closed")
            try:
                self.writer.write(frame)
                await asyncio.wait_for(self.writer.drain(), timeout=5.0)
            except (OSError, TimeoutError) as err:
                raise CannotConnect("Failed writing to local strip session") from err

    def register_waiter(
        self,
        check_code: int,
        sub_code: int | None = None,
    ) -> asyncio.Future[bytes]:
        """Register a Future waiting for a reply matching (check_code, sub_code)."""
        key: WaiterKey = (check_code, sub_code)
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self.waiters.setdefault(key, []).append(fut)
        return fut

    def remove_waiter(
        self,
        check_code: int,
        fut: asyncio.Future[bytes],
        sub_code: int | None = None,
    ) -> None:
        """Remove a waiter Future if still registered."""
        key: WaiterKey = (check_code, sub_code)
        waiters = self.waiters.get(key)
        if not waiters:
            return
        try:
            waiters.remove(fut)
        except ValueError:
            pass
        if not waiters:
            self.waiters.pop(key, None)

    def resolve_waiters(self, check_code: int, frame: bytes) -> bool:
        """Deliver a received frame to matching (check_code, sub_code) or wildcard waiters."""
        delivered = False
        sub_code = frame[15] if len(frame) > 17 else None
        keys: list[WaiterKey] = []
        if sub_code is not None:
            keys.append((check_code, sub_code))
        keys.append((check_code, None))

        for key in keys:
            waiters = self.waiters.pop(key, None)
            if not waiters:
                continue
            for fut in waiters:
                if not fut.done():
                    fut.set_result(frame)
                    delivered = True
        return delivered

    def fail_all_waiters(self, exc: Exception) -> None:
        """Fail all pending Futures when the connection drops."""
        self.closed = True
        pending = list(self.waiters.values())
        self.waiters.clear()
        for waiter_list in pending:
            for fut in waiter_list:
                if not fut.done():
                    fut.set_exception(exc)


class SmartStripLocalHub:
    """Shared local TCP server accepting direct strip connections on one bind address."""

    def __init__(
        self,
        listen_host: str,
        listen_port: int,
        *,
        idle_timeout: float = LOCAL_OFFLINE_TIMEOUT,
    ) -> None:
        """Initialize the local hub."""
        self.listen_host = listen_host
        self.listen_port = listen_port
        self._idle_timeout = idle_timeout
        self._server: asyncio.AbstractServer | None = None
        self._clients: dict[str, SmartStripLocalClient] = {}
        self._sessions: dict[str, _DeviceSession] = {}
        self._connection_tasks: set[asyncio.Task[Any]] = set()
        self._sync_tasks: set[asyncio.Task[Any]] = set()
        self._start_lock = asyncio.Lock()

    @property
    def client_count(self) -> int:
        """Return number of registered device clients."""
        return len(self._clients)

    @property
    def is_listening(self) -> bool:
        """Return True if the TCP server socket is active."""
        return self._server is not None and self._server.is_serving()

    @property
    def bound_port(self) -> int:
        """Return the actual bound port (useful when binding to port 0 in tests)."""
        if self._server is not None and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self.listen_port

    async def async_start(self) -> None:
        """Start listening on the configured TCP host and port."""
        async with self._start_lock:
            if self._server is not None and self._server.is_serving():
                return
            self._server = await asyncio.start_server(
                self._handle_connection,
                host=self.listen_host,
                port=self.listen_port,
                reuse_address=True,
            )
            _LOGGER.info(
                "Smart Power Strip local server listening on %s:%s",
                self.listen_host,
                self.bound_port,
            )

    async def async_stop(self) -> None:
        """Stop the server and cleanly close all active strip sessions."""
        async with self._start_lock:
            server = self._server
            self._server = None
            if server is not None:
                server.close()

            for task in list(self._sync_tasks):
                task.cancel()
            self._sync_tasks.clear()

            sessions = list(self._sessions.values())
            self._sessions.clear()
            for session in sessions:
                session.fail_all_waiters(CannotConnect("Local server stopped"))
                await _safe_close_writer(session.writer)

            tasks = list(self._connection_tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._connection_tasks.clear()

            if server is not None:
                try:
                    await server.wait_closed()
                except OSError:
                    pass

    def register_client(self, client: SmartStripLocalClient) -> None:
        """Register an allowed device client by MAC."""
        self._clients[client.mac] = client

    async def async_unregister_client(self, mac: str) -> None:
        """Unregister a device client and close its active session if present."""
        norm_mac = normalize_mac(mac)
        self._clients.pop(norm_mac, None)
        session = self._sessions.pop(norm_mac, None)
        if session is not None:
            session.fail_all_waiters(CannotConnect("Device unregistered"))
            await _safe_close_writer(session.writer)

    def get_session(self, mac: str) -> _DeviceSession | None:
        """Return the active session for a device if alive and fresh."""
        session = self._sessions.get(normalize_mac(mac))
        if session is None or session.closed or session.writer.is_closing():
            return None
        if (time.monotonic() - session.last_seen) > self._idle_timeout:
            return None
        return session

    def get_device_diagnostics(self, mac: str) -> dict[str, Any]:
        """Return safe diagnostics metadata for one device."""
        session = self._sessions.get(normalize_mac(mac))
        if session is None:
            return {
                "listening": self.is_listening,
                "listen_host": self.listen_host,
                "listen_port": self.bound_port,
                "connected": False,
                "peer_ip": None,
                "reported_ip": None,
                "hardware_type": None,
                "firmware_version": None,
                "last_seen_age_seconds": None,
                "frames_received": 0,
            }
        now = time.monotonic()
        age = round(max(0.0, now - session.last_seen), 1)
        return {
            "listening": self.is_listening,
            "listen_host": self.listen_host,
            "listen_port": self.bound_port,
            "connected": not session.closed and age <= self._idle_timeout,
            "peer_ip": session.peer_ip,
            "reported_ip": session.reported_ip,
            "hardware_type": (
                f"0x{session.hardware_type:02X}"
                if session.hardware_type is not None
                else None
            ),
            "firmware_version": session.firmware_version,
            "last_seen_age_seconds": age,
            "frames_received": session.frames_received,
        }

    def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Track and run one incoming strip TCP connection."""
        task = asyncio.create_task(self._async_connection_loop(reader, writer))
        self._connection_tasks.add(task)
        task.add_done_callback(self._connection_tasks.discard)

    async def _async_connection_loop(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Handle binary framing and protocol dispatch for one TCP connection."""
        peer = writer.get_extra_info("peername")
        peer_ip = str(peer[0]) if isinstance(peer, tuple) and peer else "unknown"

        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            except OSError:
                pass

        buffer = bytearray()
        session: _DeviceSession | None = None

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        reader.read(1024),
                        timeout=self._idle_timeout,
                    )
                except TimeoutError:
                    if session is not None:
                        _LOGGER.debug(
                            "Local strip %s (%s) timed out after %.0fs idle",
                            _mask_mac(session.mac),
                            peer_ip,
                            self._idle_timeout,
                        )
                    break
                except OSError as err:
                    _LOGGER.debug("Local strip read error from %s: %s", peer_ip, err)
                    break

                if not chunk:
                    break

                buffer.extend(chunk)
                if len(buffer) > MAX_FRAME_LENGTH * 8:
                    _LOGGER.warning(
                        "Dropping local connection from %s due to oversized buffer",
                        peer_ip,
                    )
                    break

                while len(buffer) >= 15:
                    frame_len = buffer[14]
                    if frame_len < MIN_FRAME_LENGTH or frame_len > MAX_FRAME_LENGTH:
                        _LOGGER.warning(
                            "Invalid frame length %s from %s; closing connection",
                            frame_len,
                            peer_ip,
                        )
                        return
                    if len(buffer) < frame_len:
                        break

                    frame = bytes(buffer[:frame_len])
                    del buffer[:frame_len]

                    session = await self._async_dispatch_frame(
                        frame,
                        session,
                        writer,
                        peer_ip,
                    )
                    if session is None:
                        return
        except asyncio.CancelledError:
            raise
        finally:
            if session is not None:
                if self._sessions.get(session.mac) is session:
                    self._sessions.pop(session.mac, None)
                session.fail_all_waiters(CannotConnect("Local strip disconnected"))
            await _safe_close_writer(writer)

    async def _async_dispatch_frame(
        self,
        frame: bytes,
        session: _DeviceSession | None,
        writer: asyncio.StreamWriter,
        peer_ip: str,
    ) -> _DeviceSession | None:
        """Validate MAC, bind session, reply to protocol frames, and update state."""
        try:
            frame_mac = extract_frame_mac(frame)
        except ProtocolError as err:
            _LOGGER.warning("Ignoring malformed frame from %s: %s", peer_ip, err)
            return None

        client = self._clients.get(frame_mac)
        if client is None:
            _LOGGER.warning(
                "Rejected unregistered strip MAC %s from %s",
                _mask_mac(frame_mac),
                peer_ip,
            )
            return None

        if session is None:
            session = _DeviceSession(
                mac=frame_mac,
                mac_bytes=bytes.fromhex(frame_mac),
                writer=writer,
                peer_ip=peer_ip,
            )
            old_session = self._sessions.get(frame_mac)
            self._sessions[frame_mac] = session
            if old_session is not None and old_session is not session:
                old_session.fail_all_waiters(
                    CannotConnect("Replaced by newer strip connection")
                )
                await _safe_close_writer(old_session.writer)
            _LOGGER.info(
                "Smart Power Strip %s connected locally from %s",
                _mask_mac(frame_mac),
                peer_ip,
            )
        elif session.mac != frame_mac:
            _LOGGER.warning(
                "Mismatched MAC on existing local session from %s; closing",
                peer_ip,
            )
            return None

        session.last_seen = time.monotonic()
        session.frames_received += 1

        direction = frame[0]
        check_code = frame[1]

        # 0x00 0x01: Device registration / clock-sync request
        if direction == 0x00 and check_code == CHECK_DEVICE_REGISTER:
            if len(frame) >= 22:
                session.hardware_type = frame[16]
                session.firmware_version = frame[17]
                try:
                    session.reported_ip = socket.inet_ntoa(frame[18:22])
                except OSError:
                    pass
            sync_frame = build_device_time_sync_frame(session.mac_bytes, _local_now())
            await session.async_write(sync_frame)
            self._schedule_initial_sync(client, session)
            return session

        # 0x00 0x11: Periodic/boot telemetry frame (cloud sends TCP ACK only)
        if direction == 0x00 and check_code == CHECK_TELEMETRY:
            _LOGGER.debug(
                "Received telemetry frame (0x11, %dB) from %s",
                len(frame),
                _mask_mac(frame_mac),
            )
            return session

        # 0x01 0x08: 10s device heartbeat + full 46B main state push
        if direction == 0x01 and check_code == CHECK_HEARTBEAT:
            await session.async_write(build_heartbeat_ack_frame(session.mac_bytes))
            if len(frame) == MAIN_STATE_FRAME_LENGTH:
                try:
                    state = parse_main_state_frame(
                        frame,
                        frame_mac,
                        expected_checks=(CHECK_HEARTBEAT,),
                        preserve_feed_from=client.last_state,
                    )
                except ProtocolError as err:
                    _LOGGER.debug("Failed to parse 0x08 push frame: %s", err)
                else:
                    client.handle_push_state(state)
                    if state.feed_duration_minutes is None:
                        self._schedule_feed_sync(client, session)
            return session

        # 0x01 <check_code>: Response to server query/command
        if direction == 0x01:
            await session.async_write(build_heartbeat_ack_frame(session.mac_bytes))
            session.resolve_waiters(check_code, frame)
            if check_code == CHECK_QUERY and len(frame) == MAIN_STATE_FRAME_LENGTH:
                try:
                    state = parse_main_state_frame(
                        frame,
                        frame_mac,
                        expected_checks=(CHECK_QUERY,),
                        preserve_feed_from=client.last_state,
                    )
                except ProtocolError:
                    pass
                else:
                    client.handle_push_state(state)
            elif check_code == CHECK_EXT_QUERY and client.last_state is not None:
                try:
                    merged = apply_ext_reply_frame(
                        client.last_state, frame, session.mac_bytes
                    )
                except ProtocolError:
                    pass
                else:
                    client.handle_push_state(merged)
            return session

        _LOGGER.debug(
            "Ignored unhandled frame dir=0x%02X check=0x%02X len=%d from %s",
            direction,
            check_code,
            len(frame),
            _mask_mac(frame_mac),
        )
        return session

    def _schedule_initial_sync(
        self,
        client: SmartStripLocalClient,
        session: _DeviceSession,
    ) -> None:
        """Query main + extended state shortly after a strip connects."""

        async def _sync() -> None:
            await asyncio.sleep(0.5)
            if self._sessions.get(session.mac) is not session or session.closed:
                return
            try:
                state = await client.async_refresh_extended_state()
            except SmartStripError as err:
                _LOGGER.debug(
                    "Post-register sync for %s deferred: %s",
                    _mask_mac(session.mac),
                    err,
                )
            else:
                client.handle_push_state(state)

        task = asyncio.create_task(_sync())
        self._sync_tasks.add(task)
        task.add_done_callback(self._sync_tasks.discard)

    def _schedule_feed_sync(
        self,
        client: SmartStripLocalClient,
        session: _DeviceSession,
    ) -> None:
        """Fetch feed & extended configuration once when cached state lacks them."""

        async def _sync_feed() -> None:
            if self._sessions.get(session.mac) is not session or session.closed:
                return
            try:
                await client.async_refresh_feed_config()
            except SmartStripError as err:
                _LOGGER.debug(
                    "Feed config sync for %s failed: %s",
                    _mask_mac(session.mac),
                    err,
                )

        task = asyncio.create_task(_sync_feed())
        self._sync_tasks.add(task)
        task.add_done_callback(self._sync_tasks.discard)


class SmartStripLocalClient:
    """Device client backed by a shared SmartStripLocalHub."""

    def __init__(self, hub: SmartStripLocalHub, mac: str) -> None:
        """Initialize the local device client."""
        self._hub = hub
        self._mac = normalize_mac(mac)
        self._mac_bytes = bytes.fromhex(self._mac)
        self._request_lock = asyncio.Lock()
        self._push_callback: PushCallback | None = None
        self._last_state: DeviceState | None = None
        self._extended_synced: bool = False

    @property
    def mac(self) -> str:
        """Return the normalized device MAC."""
        return self._mac

    @property
    def last_state(self) -> DeviceState | None:
        """Return the latest parsed state."""
        return self._last_state

    @property
    def is_connected(self) -> bool:
        """Return True if the strip currently holds an active local session."""
        return self._hub.get_session(self._mac) is not None

    def set_push_callback(self, callback: PushCallback | None) -> None:
        """Register a callback invoked whenever a state push arrives."""
        self._push_callback = callback

    def handle_push_state(self, state: DeviceState) -> None:
        """Cache and forward an incoming pushed state to the coordinator."""
        self._last_state = state
        if self._push_callback is not None:
            self._push_callback(state)

    def get_diagnostics(self) -> dict[str, Any]:
        """Return safe diagnostics about this local connection."""
        return self._hub.get_device_diagnostics(self._mac)

    async def async_query_full_state(self) -> DeviceState:
        """Query both main state and feed config over the active local socket."""
        async with self._request_lock:
            return await self._async_query_full_state_unlocked()

    async def async_query_full_state_with_retry(self) -> DeviceState:
        """Query full state and retry once on transient local reply timeouts."""
        async with self._request_lock:
            try:
                state = await self._async_query_full_state_unlocked()
            except SmartStripError:
                await asyncio.sleep(0.3)
                state = await self._async_query_full_state_unlocked()
            if not self._extended_synced:
                state = await self._async_sync_extended_unlocked(state)
            return state

    async def async_refresh_extended_state(self) -> DeviceState:
        """Query main state and all extended 0x16 configs (calibration, energy, timers)."""
        async with self._request_lock:
            state = await self._async_query_full_state_unlocked()
            return await self._async_sync_extended_unlocked(state)

    async def async_refresh_feed_config(self) -> DeviceState | None:
        """Query only the 0x16 sub=0x09 feed config and merge into cached state."""
        async with self._request_lock:
            if self._last_state is None:
                return None
            session = self._require_session()
            feed_frame = await self._async_send_and_expect(
                session,
                build_feed_query_frame(self._mac_bytes),
                expected_check=CHECK_EXT_QUERY,
                expected_sub=SUB_FEED_CONFIG,
            )
            state = apply_feed_config_frame(
                self._last_state, feed_frame, self._mac_bytes
            )
            self.handle_push_state(state)
            return state

    async def async_set_relay(self, relay_number: int, enabled: bool) -> DeviceState:
        """Set a numbered relay directly over the local session."""
        frame = build_onoff_frame(self._mac_bytes, relay_number, enabled)
        async with self._request_lock:
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.25)
            return await self._async_query_full_state_unlocked()

    async def async_set_sterilizer(self, enabled: bool) -> DeviceState:
        """Set the sterilizer lamp directly over the local session."""
        frame = build_sterilizer_frame(self._mac_bytes, enabled)
        async with self._request_lock:
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.25)
            return await self._async_query_full_state_unlocked()

    async def async_trigger_feeding(self, enabled: bool = True) -> DeviceState:
        """Start (True) or cancel (False) one-key feeding over the local session."""
        frame = build_feed_trigger_frame(self._mac_bytes, enabled=enabled)
        async with self._request_lock:
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.9)
            return await self._async_query_full_state_unlocked()

    async def async_set_heat_target_temperature(self, temp_c: float) -> DeviceState:
        """Set heater target temperature (0x0E) over the local session."""
        frame = build_hot_water_frame(self._mac_bytes, temp_c)
        async with self._request_lock:
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.3)
            return await self._async_query_full_state_unlocked()

    async def async_set_temperature_alarm(self, enabled: bool) -> DeviceState:
        """Enable or disable high/low water temperature alarm (0x05)."""
        frame = build_warning_frame(
            self._mac_bytes,
            mode=WARN_MODE_ON if enabled else WARN_MODE_OFF,
        )
        async with self._request_lock:
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.3)
            return await self._async_query_full_state_unlocked()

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
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.3)
            return await self._async_query_full_state_unlocked()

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
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.35)
            return await self._async_query_full_state_unlocked()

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
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.35)
            state = await self._async_query_full_state_unlocked()
            return await self._async_query_ext_subs_unlocked(
                session, state, (SUB_TEMP_CALIBRATION,)
            )

    async def async_set_auto_recovery(self, channel: int, enabled: bool) -> DeviceState:
        """Toggle 10-minute auto-recovery mode on one channel (0x15 sub=0xF1..F6)."""
        frame = build_auto_recovery_set_frame(self._mac_bytes, channel, enabled)
        async with self._request_lock:
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.35)
            state = await self._async_query_full_state_unlocked()
            return await self._async_query_ext_subs_unlocked(
                session, state, (SUB_MODE_BASE + channel,)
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
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.35)
            state = await self._async_query_full_state_unlocked()
            return await self._async_query_ext_subs_unlocked(
                session,
                state,
                (SUB_TIMER_BASE + channel, SUB_MODE_BASE + channel),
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
            session = self._require_session()
            await session.async_write(frame)
            await asyncio.sleep(0.35)
            state = await self._async_query_full_state_unlocked()
            return await self._async_query_ext_subs_unlocked(
                session,
                state,
                (SUB_CYCLE_BASE + channel, SUB_MODE_BASE + channel),
            )

    def _require_session(self) -> _DeviceSession:
        """Return active device session or raise CannotConnect."""
        session = self._hub.get_session(self._mac)
        if session is None:
            raise CannotConnect(
                f"Smart power strip {_mask_mac(self._mac)} is not connected "
                f"to local server {self._hub.listen_host}:{self._hub.bound_port}"
            )
        return session

    async def _async_query_full_state_unlocked(self) -> DeviceState:
        """Query main state (0x06) and feed config (0x16 sub=0x09) while lock is held."""
        session = self._require_session()
        main_frame = await self._async_send_and_expect(
            session,
            build_query_frame(self._mac_bytes),
            expected_check=CHECK_QUERY,
        )
        feed_frame = await self._async_send_and_expect(
            session,
            build_feed_query_frame(self._mac_bytes),
            expected_check=CHECK_EXT_QUERY,
            expected_sub=SUB_FEED_CONFIG,
        )
        state = parse_main_state_frame(
            main_frame,
            self._mac,
            expected_checks=(CHECK_QUERY,),
            preserve_feed_from=self._last_state,
        )
        state = apply_feed_config_frame(state, feed_frame, self._mac_bytes)
        self._last_state = state
        return state

    async def _async_sync_extended_unlocked(self, state: DeviceState) -> DeviceState:
        """Query all extended 0x16 registers gently with spacing to respect ESP latency."""
        session = self._require_session()
        subs = (
            SUB_TEMP_CALIBRATION,
            SUB_ENERGY,
            *(SUB_MODE_BASE + ch for ch in TIMER_CHANNELS),
            *(SUB_TIMER_BASE + ch for ch in TIMER_CHANNELS),
            *(SUB_CYCLE_BASE + ch for ch in TIMER_CHANNELS),
        )
        updated = await self._async_query_ext_subs_unlocked(
            session,
            state,
            subs,
            ignore_timeouts=True,
            spacing_seconds=0.18,
        )
        self._extended_synced = True
        return updated

    async def _async_query_ext_subs_unlocked(
        self,
        session: _DeviceSession,
        state: DeviceState,
        sub_codes: tuple[int, ...],
        *,
        ignore_timeouts: bool = False,
        spacing_seconds: float = 0.12,
    ) -> DeviceState:
        """Query a sequence of 0x16 sub-codes and merge responses into state."""
        current = state
        for idx, sub in enumerate(sub_codes):
            if idx > 0 and spacing_seconds > 0:
                await asyncio.sleep(spacing_seconds)
            try:
                frame = await self._async_send_and_expect(
                    session,
                    build_ext_query_frame(self._mac_bytes, sub),
                    expected_check=CHECK_EXT_QUERY,
                    expected_sub=sub,
                    timeout=3.5,
                )
                current = apply_ext_reply_frame(current, frame, self._mac_bytes)
            except ProtocolError as err:
                if not ignore_timeouts:
                    raise
                _LOGGER.debug(
                    "Extended query 0x16 sub=0x%02X for %s skipped: %s",
                    sub,
                    _mask_mac(self._mac),
                    err,
                )
        self._last_state = current
        return current

    async def _async_send_and_expect(
        self,
        session: _DeviceSession,
        frame: bytes,
        *,
        expected_check: int,
        expected_sub: int | None = None,
        timeout: float = 4.0,
    ) -> bytes:
        """Write a query frame and wait for the matching response frame."""
        fut = session.register_waiter(expected_check, expected_sub)
        try:
            await session.async_write(frame)
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError as err:
            sub_info = f" sub=0x{expected_sub:02X}" if expected_sub is not None else ""
            raise ProtocolError(
                f"Timed out waiting for local reply 0x{expected_check:02X}{sub_info}"
            ) from err
        finally:
            session.remove_waiter(expected_check, fut, expected_sub)
