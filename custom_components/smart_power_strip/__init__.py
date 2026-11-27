"""The Smart Power Strip integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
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
    FEED_MAX_MINUTES,
    FEED_MIN_MINUTES,
    HUBS_DATA_KEY,
    MAX_SCHEDULE_SLOTS,
    PLATFORMS,
    PROVISION_LOCAL_UDP_PORT,
    PROVISION_UDP_PORT,
    SERVICES_REGISTERED_KEY,
    TIMER_CHANNELS,
)
from .coordinator import SmartStripCoordinator
from .local_server import SmartStripLocalClient, SmartStripLocalHub
from .protocol import (
    SmartStripCloudClient,
    SmartStripError,
    async_provision_local_server,
    encode_feed_channel_mask,
    normalize_mac,
)

_LOGGER = logging.getLogger(__name__)

REMOVED_UNIQUE_ID_SUFFIXES = ("relay_2", "relay_5", "relay_7")

SERVICE_SET_FEEDING_CONFIG = "set_feeding_config"
SERVICE_CALIBRATE_TEMPERATURE = "calibrate_temperature"
SERVICE_SET_CHANNEL_SCHEDULE = "set_channel_schedule"
SERVICE_SET_CHANNEL_CYCLE = "set_channel_cycle"
SERVICE_SET_AUTO_RECOVERY = "set_auto_recovery"
SERVICE_REFRESH_EXTENDED_STATE = "refresh_extended_state"
SERVICE_PROVISION_LOCAL_SERVER = "provision_local_server"

ALL_SERVICES: tuple[str, ...] = (
    SERVICE_SET_FEEDING_CONFIG,
    SERVICE_CALIBRATE_TEMPERATURE,
    SERVICE_SET_CHANNEL_SCHEDULE,
    SERVICE_SET_CHANNEL_CYCLE,
    SERVICE_SET_AUTO_RECOVERY,
    SERVICE_REFRESH_EXTENDED_STATE,
    SERVICE_PROVISION_LOCAL_SERVER,
)

_TARGET_FIELDS = {
    vol.Optional("entry_id"): str,
    vol.Optional("mac"): str,
}

SCHEMA_SET_FEEDING_CONFIG = vol.Schema(
    {
        **_TARGET_FIELDS,
        vol.Required("duration_minutes"): vol.All(
            vol.Coerce(int),
            vol.Range(min=FEED_MIN_MINUTES, max=FEED_MAX_MINUTES),
        ),
        vol.Optional("select_channels"): list,
        vol.Optional("turn_on_channels"): list,
    }
)

SCHEMA_CALIBRATE_TEMPERATURE = vol.Schema(
    {
        **_TARGET_FIELDS,
        vol.Optional("standard_temperature"): vol.Coerce(float),
        vol.Optional("reset", default=False): bool,
    }
)

SCHEMA_SET_CHANNEL_SCHEDULE = vol.Schema(
    {
        **_TARGET_FIELDS,
        vol.Required("channel"): vol.All(vol.Coerce(int), vol.Range(min=1, max=6)),
        vol.Required("slot"): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_SCHEDULE_SLOTS)
        ),
        vol.Optional("enabled", default=True): bool,
        vol.Optional("start_time", default="00:00"): str,
        vol.Optional("end_time", default="00:00"): str,
        vol.Optional("clear", default=False): bool,
    }
)

SCHEMA_SET_CHANNEL_CYCLE = vol.Schema(
    {
        **_TARGET_FIELDS,
        vol.Required("channel"): vol.All(vol.Coerce(int), vol.Range(min=1, max=6)),
        vol.Optional("open_duration", default="00:00:00"): str,
        vol.Optional("close_duration", default="00:00:00"): str,
        vol.Optional("disable", default=False): bool,
    }
)

SCHEMA_SET_AUTO_RECOVERY = vol.Schema(
    {
        **_TARGET_FIELDS,
        vol.Required("channel"): vol.All(vol.Coerce(int), vol.Range(min=1, max=6)),
        vol.Required("enabled"): bool,
    }
)

SCHEMA_REFRESH_EXTENDED_STATE = vol.Schema({**_TARGET_FIELDS})

SCHEMA_PROVISION_LOCAL_SERVER = vol.Schema(
    {
        vol.Required("device_ip"): str,
        vol.Required("server_host"): str,
        vol.Optional("target_port", default=PROVISION_UDP_PORT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=65535)
        ),
        vol.Optional("local_port", default=PROVISION_LOCAL_UDP_PORT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=65535)
        ),
    }
)


def _parse_hhmm(value: str, field_name: str) -> tuple[int, int]:
    """Parse 'HH:MM' (or 'HH:MM:SS') time strings into (hour, minute)."""
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        raise HomeAssistantError(f"Invalid {field_name} format {value!r}; expected HH:MM")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as err:
        raise HomeAssistantError(f"Invalid {field_name} value {value!r}") from err
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise HomeAssistantError(f"{field_name} out of range: {value!r}")
    return (hour, minute)


def _parse_hhmmss(value: str, field_name: str) -> tuple[int, int, int]:
    """Parse 'HH:MM:SS' (or 'HH:MM') duration strings into (hour, minute, second)."""
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        raise HomeAssistantError(
            f"Invalid {field_name} format {value!r}; expected HH:MM:SS"
        )
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError as err:
        raise HomeAssistantError(f"Invalid {field_name} value {value!r}") from err
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        raise HomeAssistantError(f"{field_name} out of range: {value!r}")
    return (hour, minute, second)


def _resolve_coordinator(
    hass: HomeAssistant,
    data: dict[str, Any],
) -> SmartStripCoordinator:
    """Resolve target SmartStripCoordinator from entry_id, mac, or single entry."""
    entries: dict[str, SmartStripCoordinator] = hass.data.get(DOMAIN, {})
    if not entries:
        raise HomeAssistantError("No Smart Power Strip integration entries loaded")

    entry_id = data.get("entry_id")
    if entry_id:
        coord = entries.get(str(entry_id))
        if coord is None:
            raise HomeAssistantError(f"Unknown Smart Power Strip entry_id: {entry_id}")
        return coord

    mac = data.get("mac")
    if mac:
        try:
            norm_mac = normalize_mac(str(mac))
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        for coord in entries.values():
            if coord.client.mac == norm_mac:
                return coord
        raise HomeAssistantError("No Smart Power Strip found matching the given MAC")

    if len(entries) == 1:
        return next(iter(entries.values()))

    raise HomeAssistantError(
        "Multiple Smart Power Strip devices configured; specify entry_id or mac"
    )


def _parse_channel_list(raw: Any, field_name: str) -> list[int]:
    if not isinstance(raw, (list, tuple, set)):
        raise HomeAssistantError(f"{field_name} must be a list of channel numbers 1..6")
    channels: list[int] = []
    for item in raw:
        try:
            ch = int(item)
        except (TypeError, ValueError) as err:
            raise HomeAssistantError(f"Invalid channel in {field_name}: {item!r}") from err
        if ch not in TIMER_CHANNELS:
            raise HomeAssistantError(
                f"Channel {ch} in {field_name} out of range (1..6)"
            )
        channels.append(ch)
    return channels


def _async_register_services(hass: HomeAssistant) -> None:
    """Register domain services once across all loaded entries."""
    if hass.data.get(SERVICES_REGISTERED_KEY):
        return
    if not hasattr(hass, "services"):
        return

    async def _handle_set_feeding_config(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data)
        duration = int(call.data["duration_minutes"])
        if "select_channels" in call.data:
            sel_chs = _parse_channel_list(call.data["select_channels"], "select_channels")
            select_mask = encode_feed_channel_mask({ch: True for ch in sel_chs})
        elif coord.data is not None and coord.data.feed_select_mask is not None:
            select_mask = coord.data.feed_select_mask
        else:
            raise HomeAssistantError(
                "select_channels is required when current feed mask is unavailable"
            )

        if "turn_on_channels" in call.data:
            on_chs = _parse_channel_list(call.data["turn_on_channels"], "turn_on_channels")
            status_mask = encode_feed_channel_mask({ch: True for ch in on_chs})
        else:
            status_mask = 0

        try:
            await coord.async_set_feeding_config(
                duration_minutes=duration,
                select_mask=select_mask,
                status_mask=status_mask,
            )
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _handle_calibrate_temperature(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data)
        reset = bool(call.data.get("reset", False))
        standard_temp = call.data.get("standard_temperature")
        if reset:
            target: float | None = None
        else:
            if standard_temp is None:
                raise HomeAssistantError(
                    "Provide standard_temperature or set reset: true"
                )
            target = float(standard_temp)

        try:
            await coord.async_set_temperature_calibration(target)
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _handle_set_channel_schedule(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data)
        channel = int(call.data["channel"])
        slot = int(call.data["slot"])
        clear = bool(call.data.get("clear", False))
        if clear:
            enabled = False
            sh, sm, eh, em = 0, 0, 0, 0
        else:
            enabled = bool(call.data.get("enabled", True))
            sh, sm = _parse_hhmm(str(call.data.get("start_time", "00:00")), "start_time")
            eh, em = _parse_hhmm(str(call.data.get("end_time", "00:00")), "end_time")

        try:
            await coord.async_set_channel_schedule(
                channel=channel,
                slot=slot,
                enabled=enabled,
                start_hour=sh,
                start_minute=sm,
                end_hour=eh,
                end_minute=em,
            )
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _handle_set_channel_cycle(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data)
        channel = int(call.data["channel"])
        disable = bool(call.data.get("disable", False))
        if disable:
            oh = om = os_ = ch_ = cm = cs = 0
        else:
            oh, om, os_ = _parse_hhmmss(
                str(call.data.get("open_duration", "00:00:00")),
                "open_duration",
            )
            ch_, cm, cs = _parse_hhmmss(
                str(call.data.get("close_duration", "00:00:00")),
                "close_duration",
            )

        try:
            await coord.async_set_channel_cycle(
                channel=channel,
                open_hour=oh,
                open_minute=om,
                open_second=os_,
                close_hour=ch_,
                close_minute=cm,
                close_second=cs,
            )
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _handle_set_auto_recovery(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data)
        channel = int(call.data["channel"])
        enabled = bool(call.data["enabled"])
        try:
            await coord.async_set_auto_recovery(channel, enabled)
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _handle_refresh_extended_state(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data)
        try:
            await coord.async_refresh_extended_state()
        except (SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _handle_provision_local_server(call: ServiceCall) -> None:
        device_ip = str(call.data["device_ip"]).strip()
        server_host = str(call.data["server_host"]).strip()
        target_port = int(call.data.get("target_port", PROVISION_UDP_PORT))
        local_port = int(call.data.get("local_port", PROVISION_LOCAL_UDP_PORT))
        try:
            result = await async_provision_local_server(
                device_ip=device_ip,
                server_host=server_host,
                target_port=target_port,
                local_port=local_port,
            )
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

        if not result.success:
            raise HomeAssistantError(
                f"Device rejected UDP 0x07 server repoint (status={result.status})"
            )
        _LOGGER.info(
            "Smart Power Strip (...%s) confirmed UDP 0x07 server repoint to %s "
            "(vendor=0x%02X, hw=0x%02X)",
            result.mac[-4:],
            server_host,
            result.vendor,
            result.hardware_type,
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_FEEDING_CONFIG,
        _handle_set_feeding_config,
        schema=SCHEMA_SET_FEEDING_CONFIG,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CALIBRATE_TEMPERATURE,
        _handle_calibrate_temperature,
        schema=SCHEMA_CALIBRATE_TEMPERATURE,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_CHANNEL_SCHEDULE,
        _handle_set_channel_schedule,
        schema=SCHEMA_SET_CHANNEL_SCHEDULE,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_CHANNEL_CYCLE,
        _handle_set_channel_cycle,
        schema=SCHEMA_SET_CHANNEL_CYCLE,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_AUTO_RECOVERY,
        _handle_set_auto_recovery,
        schema=SCHEMA_SET_AUTO_RECOVERY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_REFRESH_EXTENDED_STATE,
        _handle_refresh_extended_state,
        schema=SCHEMA_REFRESH_EXTENDED_STATE,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_PROVISION_LOCAL_SERVER,
        _handle_provision_local_server,
        schema=SCHEMA_PROVISION_LOCAL_SERVER,
    )
    hass.data[SERVICES_REGISTERED_KEY] = True


def _async_unregister_services_if_empty(hass: HomeAssistant) -> None:
    """Remove domain services once the last config entry is unloaded."""
    if hass.data.get(DOMAIN):
        return
    if not hass.data.pop(SERVICES_REGISTERED_KEY, False):
        return
    if not hasattr(hass, "services"):
        return
    for service_name in ALL_SERVICES:
        hass.services.async_remove(DOMAIN, service_name)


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
        _async_register_services(hass)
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
    _async_register_services(hass)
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
        _async_unregister_services_if_empty(hass)
    return unload_ok


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries."""
    mac = entry.data[CONF_MAC]
    if entry.version < 2:
        _remove_deprecated_entities(hass, mac)
        hass.config_entries.async_update_entry(entry, version=2)
    if entry.version < 3:
        _remove_v1_0_1_deprecated_entities(hass, mac)
        hass.config_entries.async_update_entry(entry, version=3)
    if entry.version < 4:
        _remove_v1_0_2_deprecated_entities(hass, mac)
        hass.config_entries.async_update_entry(entry, version=4)

    return True


def _remove_deprecated_entities(hass: HomeAssistant, mac: str) -> None:
    """Remove entities that are no longer provided by the integration."""
    registry = er.async_get(hass)
    for suffix in REMOVED_UNIQUE_ID_SUFFIXES:
        entity_id = registry.async_get_entity_id("switch", DOMAIN, f"{mac}_{suffix}")
        if entity_id is not None:
            registry.async_remove(entity_id)


def _remove_v1_0_1_deprecated_entities(hass: HomeAssistant, mac: str) -> None:
    """Remove sterilizer_lamp and climate heater entities replaced in v1.0.1."""
    registry = er.async_get(hass)
    for domain_name, suffix in (
        ("switch", "sterilizer_lamp"),
        ("climate", "heater"),
    ):
        entity_id = registry.async_get_entity_id(domain_name, DOMAIN, f"{mac}_{suffix}")
        if entity_id is not None:
            registry.async_remove(entity_id)


def _remove_v1_0_2_deprecated_entities(hass: HomeAssistant, mac: str) -> None:
    """Remove unused button, placeholder power/energy, and raw mask sensors in v1.0.2."""
    registry = er.async_get(hass)
    for domain_name, suffix in (
        ("button", "feed_now"),
        ("sensor", "power"),
        ("sensor", "energy_today"),
        ("sensor", "energy_month"),
        ("sensor", "feed_select_mask"),
        ("sensor", "feed_status_mask"),
        ("sensor", "feed_summary_raw"),
    ):
        entity_id = registry.async_get_entity_id(domain_name, DOMAIN, f"{mac}_{suffix}")
        if entity_id is not None:
            registry.async_remove(entity_id)
