"""Switch platform for Smart Power Strip."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import SmartStripError


@dataclass(frozen=True, kw_only=True)
class SmartStripSwitchDescription(SwitchEntityDescription):
    """Describes a smart strip switch entity."""

    relay_number: int | None = None
    is_sterilizer: bool = False


SWITCHES: tuple[SmartStripSwitchDescription, ...] = (
    SmartStripSwitchDescription(
        key="relay_1",
        translation_key="relay_1",
        relay_number=1,
        icon="mdi:power-socket-au",
    ),
    SmartStripSwitchDescription(
        key="relay_3",
        translation_key="relay_3",
        relay_number=3,
        icon="mdi:power-socket-au",
    ),
    SmartStripSwitchDescription(
        key="relay_4",
        translation_key="relay_4",
        relay_number=4,
        icon="mdi:power-socket-au",
    ),
    SmartStripSwitchDescription(
        key="relay_6",
        translation_key="relay_6",
        relay_number=6,
        icon="mdi:power-socket-au",
    ),
    SmartStripSwitchDescription(
        key="sterilizer_lamp",
        translation_key="sterilizer_lamp",
        is_sterilizer=True,
        icon="mdi:lightbulb-outline",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip switch entities."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        SmartStripSwitch(coordinator, description) for description in SWITCHES
    )


class SmartStripSwitch(SmartStripEntity, SwitchEntity):
    """Representation of one smart strip controllable switch."""

    entity_description: SmartStripSwitchDescription

    def __init__(
        self,
        coordinator: SmartStripCoordinator,
        description: SmartStripSwitchDescription,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.client.mac}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        """Return the current switch state."""
        state = self.coordinator.data
        if state is None:
            return None
        if self.entity_description.is_sterilizer:
            return state.sterilizer_on

        relay_number = self.entity_description.relay_number
        return state.channels.get(relay_number or 0, False)

    async def async_turn_on(self, **kwargs) -> None:
        """Turn the switch on."""
        await self._async_set_state(True)

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the switch off."""
        await self._async_set_state(False)

    async def _async_set_state(self, enabled: bool) -> None:
        """Set the desired state through the coordinator."""
        try:
            if self.entity_description.is_sterilizer:
                await self.coordinator.async_set_sterilizer(enabled)
            else:
                await self.coordinator.async_set_relay(
                    self.entity_description.relay_number or 0,
                    enabled,
                )
        except (SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
