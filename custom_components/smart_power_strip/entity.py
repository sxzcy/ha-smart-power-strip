"""Shared entity helpers for Smart Power Strip."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import SmartStripCoordinator


class SmartStripEntity(CoordinatorEntity[SmartStripCoordinator]):
    """Base entity for Smart Power Strip entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SmartStripCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.client.mac)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=coordinator.device_name,
        )

    @property
    def available(self) -> bool:
        """Return True if the coordinator is available and has data."""
        return super().available and self.coordinator.data is not None
