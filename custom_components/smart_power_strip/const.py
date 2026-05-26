"""Constants for the Smart Power Strip integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "smart_power_strip"

DEFAULT_HOST = "www.ifish7.com"
DEFAULT_PORT = 9955
DEFAULT_SCAN_INTERVAL = 30

MANUFACTURER = "Custom"
MODEL = "Smart Strip"

PLATFORMS: tuple[Platform, ...] = (
    Platform.BUTTON,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
)
