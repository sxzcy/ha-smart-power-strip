"""Binary sensor platform for Smart Power Strip."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity


@dataclass(frozen=True, kw_only=True)
class SmartStripBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a Smart Power Strip binary sensor."""

    value_fn: Callable[[SmartStripCoordinator], bool | None]
    always_available_in_local: bool = False


def _temperature_alarm_active(coordinator: SmartStripCoordinator) -> bool | None:
    state = coordinator.data
    if state is None:
        return None
    if not state.warning_enabled:
        return False
    return (
        state.water_temperature_c <= state.warning_low_temperature_c
        or state.water_temperature_c >= state.warning_high_temperature_c
    )


def _local_connected(coordinator: SmartStripCoordinator) -> bool | None:
    if coordinator.is_local:
        return coordinator.is_local_connected
    if coordinator.data is None:
        return None
    return bool(coordinator.last_update_success)


BINARY_SENSORS: tuple[SmartStripBinarySensorDescription, ...] = (
    SmartStripBinarySensorDescription(
        key="heating_active",
        translation_key="heating_active",
        device_class=BinarySensorDeviceClass.RUNNING,
        icon="mdi:radiator",
        value_fn=lambda coord: (
            bool(coord.data.heating_relay and coord.data.heating_status)
            if coord.data is not None
            else None
        ),
    ),
    SmartStripBinarySensorDescription(
        key="temperature_alarm_active",
        translation_key="temperature_alarm_active",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:thermometer-alert",
        value_fn=_temperature_alarm_active,
    ),
    SmartStripBinarySensorDescription(
        key="local_connected",
        translation_key="local_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_local_connected,
        always_available_in_local=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip binary sensor entities."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        SmartStripBinarySensor(coordinator, description)
        for description in BINARY_SENSORS
    )


class SmartStripBinarySensor(SmartStripEntity, BinarySensorEntity):
    """Representation of a Smart Power Strip binary sensor."""

    entity_description: SmartStripBinarySensorDescription

    def __init__(
        self,
        coordinator: SmartStripCoordinator,
        description: SmartStripBinarySensorDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.client.mac}_{description.key}"

    @property
    def available(self) -> bool:
        """Keep local connectivity sensor available so offline state is visible."""
        if (
            self.entity_description.always_available_in_local
            and self.coordinator.is_local
        ):
            return True
        return super().available

    @property
    def is_on(self) -> bool | None:
        """Return the binary sensor state."""
        return self.entity_description.value_fn(self.coordinator)
