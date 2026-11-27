"""Switch platform for Smart Power Strip."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, TIMER_CHANNELS, TIMER_MODE_AUTO_RECOVERY
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import SmartStripError


@dataclass(frozen=True, kw_only=True)
class SmartStripSwitchDescription(SwitchEntityDescription):
    """Describes a smart strip switch entity."""

    relay_number: int | None = None
    is_heater_power: bool = False
    is_feeding_mode: bool = False
    is_temperature_alarm: bool = False
    auto_recovery_channel: int | None = None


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
        key="heater_power",
        translation_key="heater_power",
        is_heater_power=True,
        icon="mdi:radiator",
    ),
)

EXTENDED_SWITCHES: tuple[SmartStripSwitchDescription, ...] = (
    SmartStripSwitchDescription(
        key="feeding_mode",
        translation_key="feeding_mode",
        is_feeding_mode=True,
        icon="mdi:fish",
    ),
    SmartStripSwitchDescription(
        key="temperature_alarm",
        translation_key="temperature_alarm",
        is_temperature_alarm=True,
        entity_category=EntityCategory.CONFIG,
        icon="mdi:bell-alert-outline",
    ),
    *(
        SmartStripSwitchDescription(
            key=f"auto_recovery_ch{ch}",
            translation_key=f"auto_recovery_ch{ch}",
            auto_recovery_channel=ch,
            entity_category=EntityCategory.CONFIG,
            icon="mdi:backup-restore",
        )
        for ch in TIMER_CHANNELS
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
        SmartStripSwitch(coordinator, description)
        for description in (*SWITCHES, *EXTENDED_SWITCHES)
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
        if self.entity_description.is_heater_power:
            # SW10 Six_4F channel 7 wire semantics (verified via APK res/Pv.xml & live hardware):
            # onoff7 == 0 -> HEAT mode (watertemp_hot, heater energized when water < target)
            # onoff7 == 1 -> COOL mode (watertemp_cold, heater de-energized when water < target)
            return not state.heating_relay
        if self.entity_description.is_feeding_mode:
            return state.feed_enabled
        if self.entity_description.is_temperature_alarm:
            return state.warning_enabled
        if self.entity_description.auto_recovery_channel is not None:
            ch = self.entity_description.auto_recovery_channel
            mode = state.channel_timer_modes.get(ch)
            if mode is None:
                return None
            return mode == TIMER_MODE_AUTO_RECOVERY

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
            if self.entity_description.is_heater_power:
                # enabled=True -> HEAT mode (wire value 0); enabled=False -> COOL/cut-off (wire value 1)
                await self.coordinator.async_set_relay(7, not enabled)
            elif self.entity_description.is_feeding_mode:
                await self.coordinator.async_trigger_feeding(enabled=enabled)
            elif self.entity_description.is_temperature_alarm:
                await self.coordinator.async_set_temperature_alarm(enabled)
            elif self.entity_description.auto_recovery_channel is not None:
                await self.coordinator.async_set_auto_recovery(
                    self.entity_description.auto_recovery_channel,
                    enabled,
                )
            else:
                await self.coordinator.async_set_relay(
                    self.entity_description.relay_number or 0,
                    enabled,
                )
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
