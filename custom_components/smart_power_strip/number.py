"""Number platform for Smart Power Strip configuration parameters."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    FEED_MAX_MINUTES,
    FEED_MIN_MINUTES,
    HEATER_MAX_TEMP_C,
    HEATER_MIN_TEMP_C,
    HEATER_TEMP_STEP_C,
    TEMP_CALIBRATION_MAX_DELTA_C,
    TEMP_CALIBRATION_STEP_C,
    WARN_HIGH_MAX_TEMP_C,
    WARN_HIGH_MIN_TEMP_C,
    WARN_LOW_MAX_TEMP_C,
    WARN_LOW_MIN_TEMP_C,
    WARN_TEMP_STEP_C,
)
from .coordinator import SmartStripCoordinator
from .entity import SmartStripEntity
from .protocol import DeviceState, SmartStripError


@dataclass(frozen=True, kw_only=True)
class SmartStripNumberDescription(NumberEntityDescription):
    """Describes a Smart Power Strip writable configuration number."""

    value_fn: Callable[[DeviceState], float | None]
    set_fn: Callable[[SmartStripCoordinator, DeviceState, float], Awaitable[None]]


async def _set_warning_low(
    coordinator: SmartStripCoordinator,
    state: DeviceState,
    value: float,
) -> None:
    high = state.warning_high_temperature_c
    if value >= high:
        raise ValueError(
            f"Low alarm threshold ({value}°C) must be below high threshold ({high}°C)"
        )
    await coordinator.async_set_temperature_alarm_thresholds(value, high)


async def _set_warning_high(
    coordinator: SmartStripCoordinator,
    state: DeviceState,
    value: float,
) -> None:
    low = state.warning_low_temperature_c
    if low >= value:
        raise ValueError(
            f"High alarm threshold ({value}°C) must be above low threshold ({low}°C)"
        )
    await coordinator.async_set_temperature_alarm_thresholds(low, value)


async def _set_feed_duration(
    coordinator: SmartStripCoordinator,
    state: DeviceState,
    value: float,
) -> None:
    if state.feed_select_mask is None:
        raise ValueError(
            "Feeding channel mask is not loaded yet; call refresh_extended_state first"
        )
    await coordinator.async_set_feeding_config(
        duration_minutes=int(round(value)),
        select_mask=state.feed_select_mask,
        status_mask=state.feed_status_mask or 0,
    )


async def _set_temp_calibration_offset(
    coordinator: SmartStripCoordinator,
    state: DeviceState,
    value: float,
) -> None:
    if abs(value) < 0.05:
        await coordinator.async_set_temperature_calibration(None)
        return
    base_raw = (
        state.raw_water_temperature_c
        if state.raw_water_temperature_c is not None
        else state.water_temperature_c
    )
    standard_temp = round(base_raw + value, 1)
    await coordinator.async_set_temperature_calibration(standard_temp)


async def _set_heat_target(
    coordinator: SmartStripCoordinator,
    _state: DeviceState,
    value: float,
) -> None:
    await coordinator.async_set_heat_target_temperature(value)


NUMBERS: tuple[SmartStripNumberDescription, ...] = (
    SmartStripNumberDescription(
        key="heat_target_temperature_set",
        translation_key="heat_target_temperature_set",
        native_min_value=HEATER_MIN_TEMP_C,
        native_max_value=HEATER_MAX_TEMP_C,
        native_step=HEATER_TEMP_STEP_C,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        icon="mdi:thermometer-auto",
        value_fn=lambda state: state.heat_target_temperature_c,
        set_fn=_set_heat_target,
    ),
    SmartStripNumberDescription(
        key="warning_low_temperature_set",
        translation_key="warning_low_temperature_set",
        native_min_value=WARN_LOW_MIN_TEMP_C,
        native_max_value=WARN_LOW_MAX_TEMP_C,
        native_step=WARN_TEMP_STEP_C,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        icon="mdi:thermometer-chevron-down",
        value_fn=lambda state: state.warning_low_temperature_c,
        set_fn=_set_warning_low,
    ),
    SmartStripNumberDescription(
        key="warning_high_temperature_set",
        translation_key="warning_high_temperature_set",
        native_min_value=WARN_HIGH_MIN_TEMP_C,
        native_max_value=WARN_HIGH_MAX_TEMP_C,
        native_step=WARN_TEMP_STEP_C,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        icon="mdi:thermometer-chevron-up",
        value_fn=lambda state: state.warning_high_temperature_c,
        set_fn=_set_warning_high,
    ),
    SmartStripNumberDescription(
        key="feed_duration_set",
        translation_key="feed_duration_set",
        native_min_value=FEED_MIN_MINUTES,
        native_max_value=FEED_MAX_MINUTES,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        icon="mdi:timer-cog-outline",
        value_fn=lambda state: (
            float(state.feed_duration_minutes)
            if state.feed_duration_minutes is not None
            else None
        ),
        set_fn=_set_feed_duration,
    ),
    SmartStripNumberDescription(
        key="temperature_calibration",
        translation_key="temperature_calibration",
        native_min_value=-TEMP_CALIBRATION_MAX_DELTA_C,
        native_max_value=TEMP_CALIBRATION_MAX_DELTA_C,
        native_step=TEMP_CALIBRATION_STEP_C,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        icon="mdi:thermometer-lines",
        value_fn=lambda state: state.temp_calibration_offset_c,
        set_fn=_set_temp_calibration_offset,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up smart strip number entities."""
    coordinator: SmartStripCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        SmartStripNumber(coordinator, description) for description in NUMBERS
    )


class SmartStripNumber(SmartStripEntity, NumberEntity):
    """Representation of a Smart Power Strip configuration number."""

    entity_description: SmartStripNumberDescription

    def __init__(
        self,
        coordinator: SmartStripCoordinator,
        description: SmartStripNumberDescription,
    ) -> None:
        """Initialize the number entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.client.mac}_{description.key}"

    @property
    def native_value(self) -> float | None:
        """Return the current parameter value."""
        state = self.coordinator.data
        if state is None:
            return None
        return self.entity_description.value_fn(state)

    async def async_set_native_value(self, value: float) -> None:
        """Write a new parameter value to the device."""
        state = self.coordinator.data
        if state is None:
            raise HomeAssistantError("Device state is not available yet")
        try:
            await self.entity_description.set_fn(self.coordinator, state, float(value))
        except (ValueError, SmartStripError, OSError, TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
