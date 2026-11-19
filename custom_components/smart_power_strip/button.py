"""Button platform for Smart Power Strip."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import SmartStripError


FEED_BUTTON = ButtonEntityDescription(
    key="feed_now",
    translation_key="feed_now",
    icon="mdi:timer-play-outline",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip button entities."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SmartStripFeedButton(coordinator)])


class SmartStripFeedButton(SmartStripEntity, ButtonEntity):
    """Representation of the one-key feeding button."""

    entity_description = FEED_BUTTON

    def __init__(self, coordinator: SmartStripCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.client.mac}_{FEED_BUTTON.key}"

    async def async_press(self) -> None:
        """Trigger one-key feeding."""
        try:
            await self.coordinator.async_trigger_feeding()
        except (SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
