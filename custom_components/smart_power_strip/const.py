"""Constants for the Smart Power Strip integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "smart_power_strip"
HUBS_DATA_KEY = f"{DOMAIN}_hubs"

CONF_CONNECTION_MODE = "connection_mode"
CONF_LISTEN_HOST = "listen_host"
CONF_LISTEN_PORT = "listen_port"

CONNECTION_MODE_CLOUD = "cloud"
CONNECTION_MODE_LOCAL = "local"
CONNECTION_MODES: tuple[str, str] = (
    CONNECTION_MODE_LOCAL,
    CONNECTION_MODE_CLOUD,
)

DEFAULT_CONNECTION_MODE = CONNECTION_MODE_CLOUD
DEFAULT_HOST = "www.ifish7.com"
DEFAULT_PORT = 9955
DEFAULT_LISTEN_HOST = "0.0.0.0"
DEFAULT_LISTEN_PORT = 9955
DEFAULT_SCAN_INTERVAL = 30

LOCAL_OFFLINE_TIMEOUT = 45.0

MANUFACTURER = "Custom"
MODEL = "Smart Strip"

PLATFORMS: tuple[Platform, ...] = (
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
)
