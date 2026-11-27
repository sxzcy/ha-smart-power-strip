"""Diagnostics support for Smart Power Strip."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CONNECTION_MODE,
    CONF_LISTEN_HOST,
    CONF_LISTEN_PORT,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_LISTEN_HOST,
    DEFAULT_LISTEN_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    TIMER_CHANNELS,
)
from .coordinator import SmartStripCoordinator
from .local_server import SmartStripLocalClient
from .protocol import DeviceState

TO_REDACT: set[str] = {CONF_MAC, "mac", "mac_suffix", "raw_main_hex", "raw_feed_hex"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for one Smart Power Strip config entry."""
    coordinator: SmartStripCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id,
    )
    state = coordinator.data if coordinator is not None else None
    raw_mac = str(entry.data.get(CONF_MAC, ""))
    normalized_mac = "".join(ch for ch in raw_mac if ch.isalnum()).upper()

    title = entry.title
    if normalized_mac and normalized_mac in "".join(
        ch for ch in title if ch.isalnum()
    ).upper():
        title = "**REDACTED**"

    coordinator_info: dict[str, Any] | None = None
    local_server_info: dict[str, Any] | None = None
    if coordinator is not None:
        coordinator_info = {
            "connection_mode": coordinator.connection_mode,
            "is_local_connected": coordinator.is_local_connected,
            "last_update_success": coordinator.last_update_success,
            "consecutive_failures": coordinator.consecutive_failures,
            "update_interval_seconds": (
                int(coordinator.update_interval.total_seconds())
                if coordinator.update_interval is not None
                else None
            ),
        }
        if isinstance(coordinator.client, SmartStripLocalClient):
            local_server_info = coordinator.client.get_diagnostics()

    diagnostics_data: dict[str, Any] = {
        "entry": {
            "title": title,
            CONF_CONNECTION_MODE: entry.options.get(
                CONF_CONNECTION_MODE,
                entry.data.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
            ),
            CONF_LISTEN_HOST: entry.options.get(
                CONF_LISTEN_HOST,
                entry.data.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST),
            ),
            CONF_LISTEN_PORT: entry.options.get(
                CONF_LISTEN_PORT,
                entry.data.get(CONF_LISTEN_PORT, DEFAULT_LISTEN_PORT),
            ),
            "host": entry.options.get(CONF_HOST, entry.data.get(CONF_HOST)),
            "port": entry.options.get(CONF_PORT, entry.data.get(CONF_PORT)),
            "scan_interval": entry.options.get(
                CONF_SCAN_INTERVAL,
                entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ),
            CONF_MAC: raw_mac,
        },
        "coordinator": coordinator_info,
        "local_server": local_server_info,
        "state": _state_diagnostics(state),
    }
    return async_redact_data(diagnostics_data, TO_REDACT)


def _state_diagnostics(state: DeviceState | None) -> dict[str, Any] | None:
    """Return a compact, redacted view of the latest parsed state."""
    if state is None:
        return None

    return {
        "channels": state.channels,
        "heating_status": state.heating_status,
        "heating_relay": state.heating_relay,
        "water_temperature_c": state.water_temperature_c,
        "raw_water_temperature_c": state.raw_water_temperature_c,
        "temp_calibration_offset_c": state.temp_calibration_offset_c,
        "heat_target_temperature_c": state.heat_target_temperature_c,
        "sterilizer_on": state.sterilizer_on,
        "feed_summary_raw": state.feed_summary_raw,
        "power_w": state.power_w,
        "energy_today_kwh": state.energy_today_kwh,
        "energy_month_kwh": state.energy_month_kwh,
        "energy_unsupported_placeholder": state.energy_unsupported_placeholder,
        "warning_enabled": state.warning_enabled,
        "warning_low_temperature_c": state.warning_low_temperature_c,
        "warning_high_temperature_c": state.warning_high_temperature_c,
        "feed_enabled": state.feed_enabled,
        "feed_duration_minutes": state.feed_duration_minutes,
        "feed_select_mask": state.feed_select_mask,
        "feed_status_mask": state.feed_status_mask,
        "channel_timer_modes": {
            f"ch{ch}": state.channel_timer_modes.get(ch) for ch in TIMER_CHANNELS
        },
        "channel_schedules": {
            f"ch{ch}": [slot.as_dict() for slot in state.channel_schedules.get(ch, [])]
            for ch in TIMER_CHANNELS
        },
        "channel_cycles": {
            f"ch{ch}": (
                state.channel_cycles[ch].as_dict()
                if ch in state.channel_cycles
                else None
            )
            for ch in TIMER_CHANNELS
        },
        "raw_main_length": len(state.raw_main_hex or "") // 2,
        "raw_feed_length": len(state.raw_feed_hex or "") // 2,
    }
