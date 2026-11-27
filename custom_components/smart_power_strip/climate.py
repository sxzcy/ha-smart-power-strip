"""Climate platform for Smart Power Strip heater control."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    HEATER_MAX_TEMP_C,
    HEATER_MIN_TEMP_C,
    HEATER_TEMP_STEP_C,
)
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import SmartStripError


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip climate entity."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SmartStripHeaterClimate(coordinator)])


class SmartStripHeaterClimate(SmartStripEntity, ClimateEntity):
    """Thermostat representation for the dedicated heater outlet (channel 7)."""

    _attr_translation_key = "heater"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_min_temp = HEATER_MIN_TEMP_C
    _attr_max_temp = HEATER_MAX_TEMP_C
    _attr_target_temperature_step = HEATER_TEMP_STEP_C

    def __init__(self, coordinator: SmartStripCoordinator) -> None:
        """Initialize the heater climate entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.client.mac}_heater"

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current water temperature."""
        state = self.coordinator.data
        if state is None:
            return None
        return state.water_temperature_c

    @property
    def native_target_temperature(self) -> float | None:
        """Return the configured heater target temperature."""
        state = self.coordinator.data
        if state is None:
            return None
        return state.heat_target_temperature_c

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return HEAT when heater relay (channel 7) is enabled, else OFF."""
        state = self.coordinator.data
        if state is None:
            return None
        return HVACMode.HEAT if state.heating_relay else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return live heating action."""
        state = self.coordinator.data
        if state is None:
            return None
        if not state.heating_relay:
            return HVACAction.OFF
        if state.heating_status:
            return HVACAction.HEATING
        return HVACAction.IDLE

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Enable or disable the heater outlet (channel 7)."""
        if hvac_mode == HVACMode.HEAT:
            enabled = True
        elif hvac_mode == HVACMode.OFF:
            enabled = False
        else:
            raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")

        try:
            await self.coordinator.async_set_relay(7, enabled)
        except (SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err

    async def async_turn_on(self) -> None:
        """Turn heater outlet on."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        """Turn heater outlet off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set heater target temperature (15.0–34.0°C safety clamp)."""
        hvac_mode = kwargs.get("hvac_mode")
        if hvac_mode is not None:
            await self.async_set_hvac_mode(hvac_mode)

        target = kwargs.get(ATTR_TEMPERATURE)
        if target is None:
            return

        try:
            await self.coordinator.async_set_heat_target_temperature(float(target))
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
