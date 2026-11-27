"""Constants for the Smart Power Strip integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "smart_power_strip"
HUBS_DATA_KEY = f"{DOMAIN}_hubs"
SERVICES_REGISTERED_KEY = f"{DOMAIN}_services_registered"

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

PROVISION_UDP_PORT = 333
PROVISION_LOCAL_UDP_PORT = 9955

# Safety & protocol bounds
HEATER_MIN_TEMP_C = 15.0
HEATER_MAX_TEMP_C = 34.0
HEATER_TEMP_STEP_C = 0.5

WARN_LOW_MIN_TEMP_C = 10.0
WARN_LOW_MAX_TEMP_C = 35.0
WARN_HIGH_MIN_TEMP_C = 15.0
WARN_HIGH_MAX_TEMP_C = 40.0
WARN_TEMP_STEP_C = 0.5

FEED_MIN_MINUTES = 1
FEED_MAX_MINUTES = 60

TEMP_CALIBRATION_MAX_DELTA_C = 5.0
TEMP_CALIBRATION_STEP_C = 0.1

TIMER_CHANNELS: tuple[int, ...] = (1, 2, 3, 4, 5, 6)
MAX_SCHEDULE_SLOTS = 10

TIMER_MODE_MANUAL = "manual"
TIMER_MODE_AUTO_RECOVERY = "auto_recovery"
TIMER_MODE_CYCLE = "cycle"
TIMER_MODE_SCHEDULE = "schedule"

MANUFACTURER = "Custom"
MODEL = "Smart Strip"

PLATFORMS: tuple[Platform, ...] = (
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
)
