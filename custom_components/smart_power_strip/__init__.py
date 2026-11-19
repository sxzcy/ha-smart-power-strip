"""The Smart Power Strip integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_CONNECTION_MODE,
    CONF_LISTEN_HOST,
    CONF_LISTEN_PORT,
    CONNECTION_MODE_LOCAL,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_HOST,
    DEFAULT_LISTEN_HOST,
    DEFAULT_LISTEN_PORT,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    HUBS_DATA_KEY,
    PLATFORMS,
)
from .coordinator import SmartStripCoordinator
from .local_server import SmartStripLocalClient, SmartStripLocalHub
from .protocol import SmartStripCloudClient

_LOGGER = logging.getLogger(__name__)

REMOVED_UNIQUE_ID_SUFFIXES = ("relay_2", "relay_5", "relay_7")


def _entry_connection_mode(entry: ConfigEntry) -> str:
    """Resolve active connection mode for a config entry."""
    return str(
        entry.options.get(
            CONF_CONNECTION_MODE,
            entry.data.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
        )
    )


def _entry_listen_target(entry: ConfigEntry) -> tuple[str, int]:
    """Resolve local TCP server bind (host, port)."""
    listen_host = str(
        entry.options.get(
            CONF_LISTEN_HOST,
            entry.data.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST),
        )
    ).strip() or DEFAULT_LISTEN_HOST
    listen_port = int(
        entry.options.get(
            CONF_LISTEN_PORT,
            entry.data.get(CONF_LISTEN_PORT, DEFAULT_LISTEN_PORT),
        )
    )
    return (listen_host, listen_port)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Smart Power Strip from a config entry."""
    connection_mode = _entry_connection_mode(entry)
    scan_interval = int(
        entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
    )
    device_name = entry.data.get(CONF_NAME) or entry.title

    if connection_mode == CONNECTION_MODE_LOCAL:
        listen_host, listen_port = _entry_listen_target(entry)
        hubs: dict[tuple[str, int], SmartStripLocalHub] = hass.data.setdefault(
            HUBS_DATA_KEY,
            {},
        )
        hub_key = (listen_host, listen_port)
        hub = hubs.get(hub_key)
        created_hub = False
        if hub is None:
            hub = SmartStripLocalHub(listen_host, listen_port)
            created_hub = True

        try:
            await hub.async_start()
        except OSError as err:
            if created_hub:
                await hub.async_stop()
            raise ConfigEntryNotReady(
                f"Cannot bind Smart Power Strip local server on {listen_host}:{listen_port}: {err}"
            ) from err

        if created_hub:
            hubs[hub_key] = hub

        client = SmartStripLocalClient(hub=hub, mac=entry.data[CONF_MAC])
        coordinator = SmartStripCoordinator(
            hass,
            client,
            device_name=device_name,
            scan_interval=scan_interval,
            connection_mode=CONNECTION_MODE_LOCAL,
        )
        client.set_push_callback(coordinator.handle_local_push)
        hub.register_client(client)

        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        _LOGGER.info(
            "Smart Power Strip %s running in local direct mode on %s:%s",
            entry.title,
            listen_host,
            listen_port,
        )
        return True

    cloud_client = SmartStripCloudClient(
        host=entry.options.get(CONF_HOST, entry.data.get(CONF_HOST, DEFAULT_HOST)),
        port=int(entry.options.get(CONF_PORT, entry.data.get(CONF_PORT, DEFAULT_PORT))),
        mac=entry.data[CONF_MAC],
    )
    coordinator = SmartStripCoordinator(
        hass,
        cloud_client,
        device_name=device_name,
        scan_interval=scan_interval,
        connection_mode=connection_mode,
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: SmartStripCoordinator | None = hass.data.get(DOMAIN, {}).pop(
            entry.entry_id,
            None,
        )
        if coordinator is not None and isinstance(
            coordinator.client, SmartStripLocalClient
        ):
            coordinator.client.set_push_callback(None)
            hubs: dict[tuple[str, int], SmartStripLocalHub] = hass.data.get(
                HUBS_DATA_KEY,
                {},
            )
            for hub_key, hub in list(hubs.items()):
                await hub.async_unregister_client(coordinator.client.mac)
                if hub.client_count == 0:
                    await hub.async_stop()
                    hubs.pop(hub_key, None)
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
