"""The Smart Power Strip integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, PLATFORMS
from .coordinator import SmartStripCoordinator
from .protocol import SmartStripCloudClient

REMOVED_UNIQUE_ID_SUFFIXES = ("relay_2", "relay_5", "relay_7")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Smart Power Strip from a config entry."""
    client = SmartStripCloudClient(
        host=entry.options.get(CONF_HOST, entry.data[CONF_HOST]),
        port=entry.options.get(CONF_PORT, entry.data[CONF_PORT]),
        mac=entry.data[CONF_MAC],
    )
    coordinator = SmartStripCoordinator(
        hass,
        client,
        device_name=entry.data.get(CONF_NAME) or entry.title,
        scan_interval=entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        ),
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries."""
    if entry.version < 2:
        _remove_deprecated_entities(hass, entry.data[CONF_MAC])
        hass.config_entries.async_update_entry(entry, version=2)

    return True


def _remove_deprecated_entities(hass: HomeAssistant, mac: str) -> None:
    """Remove entities that are no longer provided by the integration."""
    registry = er.async_get(hass)
    for suffix in REMOVED_UNIQUE_ID_SUFFIXES:
        entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{mac}_{suffix}")
        if entity_id is not None:
            registry.async_remove(entity_id)
