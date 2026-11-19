"""Light platform for Smart Power Strip relay-backed lights."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.light import ColorMode, LightEntity, LightEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import SmartStripError


@dataclass(frozen=True, kw_only=True)
class SmartStripLightDescription(LightEntityDescription):
    """Describes a relay-backed light entity."""

    relay_number: int


LIGHTS: tuple[SmartStripLightDescription, ...] = (
    SmartStripLightDescription(
        key="deng_1",
        translation_key="outlet_2_light",
        relay_number=2,
    ),
    SmartStripLightDescription(
        key="di_wu_tong_dao",
        translation_key="outlet_5_light",
        relay_number=5,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip light entities."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        SmartStripRelayLight(coordinator, description) for description in LIGHTS
    )


class SmartStripRelayLight(SmartStripEntity, LightEntity):
    """Representation of one relay-backed light."""

    entity_description: SmartStripLightDescription
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def __init__(
        self,
        coordinator: SmartStripCoordinator,
        description: SmartStripLightDescription,
    ) -> None:
        """Initialize the light."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.client.mac}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        """Return the current light state."""
        state = self.coordinator.data
        if state is None:
            return None
        return state.channels.get(
            self.entity_description.relay_number,
            False,
        )

    async def async_turn_on(self, **kwargs) -> None:
        """Turn the light on."""
        await self._async_set_state(True)

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the light off."""
        await self._async_set_state(False)

    async def _async_set_state(self, enabled: bool) -> None:
        """Set the desired state through the coordinator."""
        try:
            await self.coordinator.async_set_relay(
                self.entity_description.relay_number,
                enabled,
            )
        except (SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
