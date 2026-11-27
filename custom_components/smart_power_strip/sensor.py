"""Sensor platform for Smart Power Strip."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, TIMER_CHANNELS, TIMER_MODE_MANUAL
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import DeviceState, decode_feed_channel_mask


@dataclass(frozen=True, kw_only=True)
class SmartStripSensorDescription(SensorEntityDescription):
    """Describe a smart strip sensor."""

    value_fn: Callable[[DeviceState], Any]
    enabled_default: bool = True


def _active_timer_channel_count(state: DeviceState) -> int:
    """Count channels 1..6 currently in a non-manual hardware timer mode."""
    return sum(
        1
        for ch in TIMER_CHANNELS
        if state.channel_timer_modes.get(ch, TIMER_MODE_MANUAL) != TIMER_MODE_MANUAL
    )


SENSORS: tuple[SmartStripSensorDescription, ...] = (
    SmartStripSensorDescription(
        key="water_temperature",
        translation_key="water_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.water_temperature_c,
    ),
    SmartStripSensorDescription(
        key="heat_target_temperature",
        translation_key="heat_target_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.heat_target_temperature_c,
    ),
    SmartStripSensorDescription(
        key="power",
        translation_key="power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.power_w,
    ),
    SmartStripSensorDescription(
        key="warning_low_temperature",
        translation_key="warning_low_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.warning_low_temperature_c,
    ),
    SmartStripSensorDescription(
        key="warning_high_temperature",
        translation_key="warning_high_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.warning_high_temperature_c,
    ),
    SmartStripSensorDescription(
        key="feed_duration",
        translation_key="feed_duration",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.feed_duration_minutes,
    ),
    SmartStripSensorDescription(
        key="feed_select_mask",
        translation_key="feed_select_mask",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.feed_select_mask,
        enabled_default=False,
    ),
    SmartStripSensorDescription(
        key="feed_status_mask",
        translation_key="feed_status_mask",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.feed_status_mask,
        enabled_default=False,
    ),
    SmartStripSensorDescription(
        key="feed_summary_raw",
        translation_key="feed_summary_raw",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.feed_summary_raw,
        enabled_default=False,
    ),
)

EXTENDED_SENSORS: tuple[SmartStripSensorDescription, ...] = (
    SmartStripSensorDescription(
        key="raw_water_temperature",
        translation_key="raw_water_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.raw_water_temperature_c,
    ),
    SmartStripSensorDescription(
        key="energy_today",
        translation_key="energy_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda state: state.energy_today_kwh,
        enabled_default=False,
    ),
    SmartStripSensorDescription(
        key="energy_month",
        translation_key="energy_month",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda state: state.energy_month_kwh,
        enabled_default=False,
    ),
    SmartStripSensorDescription(
        key="hardware_timers",
        translation_key="hardware_timers",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:calendar-clock",
        value_fn=_active_timer_channel_count,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip sensor entities."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        SmartStripSensor(coordinator, description)
        for description in (*SENSORS, *EXTENDED_SENSORS)
    )


class SmartStripSensor(SmartStripEntity, SensorEntity):
    """Representation of a smart strip sensor."""

    entity_description: SmartStripSensorDescription

    def __init__(
        self,
        coordinator: SmartStripCoordinator,
        description: SmartStripSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.client.mac}_{description.key}"
        self._attr_entity_registry_enabled_default = description.enabled_default

    @property
    def native_value(self) -> Any:
        """Return the sensor value."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose protocol diagnostics and structured hardware timer summaries."""
        state: DeviceState | None = self.coordinator.data
        if state is None:
            return None

        if self.entity_description.key == "feed_summary_raw":
            return {
                "heating_status": state.heating_status,
                "heating_relay": state.heating_relay,
                "warning_enabled": state.warning_enabled,
                "feed_enabled": state.feed_enabled,
                "energy_unsupported_placeholder": state.energy_unsupported_placeholder,
                "raw_main_length": len(state.raw_main_hex or "") // 2,
                "raw_feed_length": len(state.raw_feed_hex or "") // 2,
            }

        if self.entity_description.key == "hardware_timers":
            select_map = decode_feed_channel_mask(state.feed_select_mask)
            status_map = decode_feed_channel_mask(state.feed_status_mask)
            channels_info: dict[str, Any] = {}
            for ch in TIMER_CHANNELS:
                schedules = [
                    slot.as_dict() for slot in state.channel_schedules.get(ch, [])
                ]
                cycle = state.channel_cycles.get(ch)
                channels_info[f"ch{ch}"] = {
                    "mode": state.channel_timer_modes.get(ch, "unknown"),
                    "mode_raw": state.channel_timer_mode_raw.get(ch),
                    "schedules": schedules,
                    "cycle": cycle.as_dict() if cycle is not None else None,
                }
            return {
                "channels": channels_info,
                "feed_select_channels": [ch for ch, on in select_map.items() if on],
                "feed_turn_on_channels": [ch for ch, on in status_map.items() if on],
            }

        return None
