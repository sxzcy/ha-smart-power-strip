"""Diagnostics support for Smart Power Strip."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN
from .coordinator import SmartStripCoordinator
from .protocol import DeviceState


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for one Smart Power Strip config entry."""
    coordinator: SmartStripCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id,
    )
    state = coordinator.data if coordinator is not None else None

    return {
        "entry": {
            "title": entry.title,
            "host": entry.options.get(CONF_HOST, entry.data.get(CONF_HOST)),
            "port": entry.options.get(CONF_PORT, entry.data.get(CONF_PORT)),
            "scan_interval": entry.options.get(
                CONF_SCAN_INTERVAL,
                entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ),
            "mac_suffix": _mac_suffix(entry.data.get(CONF_MAC, "")),
        },
        "state": _state_diagnostics(state),
    }


def _mac_suffix(mac: str) -> str:
    """Return a short non-sensitive MAC suffix."""
    clean = "".join(ch for ch in mac if ch.isalnum()).upper()
    if len(clean) < 6:
        return ""
    return clean[-6:]


def _state_diagnostics(state: DeviceState | None) -> dict[str, Any] | None:
    """Return a compact, redacted view of the latest parsed state."""
    if state is None:
        return None

    return {
        "channels": state.channels,
        "heating_status": state.heating_status,
        "heating_relay": state.heating_relay,
        "water_temperature_c": state.water_temperature_c,
        "heat_target_temperature_c": state.heat_target_temperature_c,
        "sterilizer_on": state.sterilizer_on,
        "feed_summary_raw": state.feed_summary_raw,
        "power_w": state.power_w,
        "warning_enabled": state.warning_enabled,
        "warning_low_temperature_c": state.warning_low_temperature_c,
        "warning_high_temperature_c": state.warning_high_temperature_c,
        "feed_enabled": state.feed_enabled,
        "feed_duration_minutes": state.feed_duration_minutes,
        "feed_select_mask": state.feed_select_mask,
        "feed_status_mask": state.feed_status_mask,
        "raw_main_length": len(state.raw_main_hex or "") // 2,
        "raw_feed_length": len(state.raw_feed_hex or "") // 2,
    }
