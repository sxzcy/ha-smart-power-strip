"""Unit tests verifying SPS-01..SPS-05 audit fixes for Smart Power Strip."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
import types
import unittest
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "smart_power_strip"


def _install_stubs() -> None:
    """Install minimal homeassistant and voluptuous stubs when not installed."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    if "voluptuous" not in sys.modules:
        vol = types.ModuleType("voluptuous")

        class Invalid(Exception):
            pass

        class _Marker:
            def __init__(self, key: str, default: Any = None) -> None:
                self.schema = key
                self.default = default

            def __hash__(self) -> int:
                return hash((type(self).__name__, self.schema))

            def __eq__(self, other: object) -> bool:
                return (
                    isinstance(other, _Marker)
                    and type(self) is type(other)
                    and self.schema == other.schema
                )

        class Required(_Marker):
            pass

        class Optional(_Marker):
            pass

        class Coerce:
            def __init__(self, typ: type) -> None:
                self.type = typ

            def __call__(self, value: Any) -> Any:
                try:
                    return self.type(value)
                except (TypeError, ValueError) as err:
                    raise Invalid(str(err)) from err

        class Range:
            def __init__(self, min: int | None = None, max: int | None = None) -> None:
                self.min = min
                self.max = max

            def __call__(self, value: Any) -> Any:
                if self.min is not None and value < self.min:
                    raise Invalid(f"value {value} < {self.min}")
                if self.max is not None and value > self.max:
                    raise Invalid(f"value {value} > {self.max}")
                return value

        class All:
            def __init__(self, *validators: Any) -> None:
                self.validators = validators

            def __call__(self, value: Any) -> Any:
                cur = value
                for validator in self.validators:
                    if isinstance(validator, type):
                        if not isinstance(cur, validator):
                            raise Invalid(f"expected {validator}")
                    else:
                        cur = validator(cur)
                return cur

        class Schema:
            def __init__(self, schema: dict[Any, Any]) -> None:
                self.schema = schema

            def __call__(self, data: dict[str, Any]) -> dict[str, Any]:
                out = dict(data)
                for marker, validator in self.schema.items():
                    key = marker.schema if isinstance(marker, _Marker) else marker
                    if key in out:
                        if isinstance(validator, type):
                            if not isinstance(out[key], validator):
                                raise Invalid(f"invalid type for {key}")
                        elif callable(validator):
                            out[key] = validator(out[key])
                return out

        class In:
            def __init__(self, container: Any) -> None:
                self.container = container

            def __call__(self, value: Any) -> Any:
                if value not in self.container:
                    raise Invalid(f"value {value!r} not in {self.container!r}")
                return value

        vol.Invalid = Invalid
        vol.Required = Required
        vol.Optional = Optional
        vol.Coerce = Coerce
        vol.Range = Range
        vol.All = All
        vol.In = In
        vol.Schema = Schema
        sys.modules["voluptuous"] = vol

    if "homeassistant" in sys.modules:
        return

    def _pkg(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        return mod

    def _mod(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    ha = _pkg("homeassistant")
    _pkg("homeassistant.components")
    _pkg("homeassistant.helpers")

    const = _mod("homeassistant.const")
    const.ATTR_TEMPERATURE = "temperature"
    const.CONF_HOST = "host"
    const.CONF_MAC = "mac"
    const.CONF_NAME = "name"
    const.CONF_PORT = "port"
    const.CONF_SCAN_INTERVAL = "scan_interval"

    class Platform:
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        CLIMATE = "climate"
        LIGHT = "light"
        NUMBER = "number"
        SENSOR = "sensor"
        SWITCH = "switch"

    class UnitOfEnergy:
        KILO_WATT_HOUR = "kWh"

    class UnitOfPower:
        WATT = "W"

    class UnitOfTemperature:
        CELSIUS = "°C"

    class UnitOfTime:
        MINUTES = "min"

    const.Platform = Platform
    const.UnitOfEnergy = UnitOfEnergy
    const.UnitOfPower = UnitOfPower
    const.UnitOfTemperature = UnitOfTemperature
    const.UnitOfTime = UnitOfTime

    core = _mod("homeassistant.core")

    class ServiceCall:
        def __init__(self, domain: str, service: str, data: dict[str, Any] | None = None) -> None:
            self.domain = domain
            self.service = service
            self.data = data or {}

    class _ServiceRegistry:
        def __init__(self) -> None:
            self._handlers: dict[tuple[str, str], tuple[Any, Any]] = {}

        def async_register(
            self,
            domain: str,
            service: str,
            handler: Any,
            schema: Any = None,
        ) -> None:
            self._handlers[(domain, service)] = (handler, schema)

        def async_remove(self, domain: str, service: str) -> None:
            self._handlers.pop((domain, service), None)

        def has_service(self, domain: str, service: str) -> bool:
            return (domain, service) in self._handlers

        async def async_call(
            self,
            domain: str,
            service: str,
            service_data: dict[str, Any] | None = None,
            blocking: bool = True,
        ) -> None:
            handler, schema = self._handlers[(domain, service)]
            payload = dict(service_data or {})
            if schema is not None:
                payload = schema(payload)
            await handler(ServiceCall(domain, service, payload))

    class HomeAssistant:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {}
            self.services = _ServiceRegistry()

    core.HomeAssistant = HomeAssistant
    core.ServiceCall = ServiceCall
    core.callback = lambda fn: fn

    exceptions = _mod("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryNotReady(Exception):
        pass

    exceptions.HomeAssistantError = HomeAssistantError
    exceptions.ConfigEntryNotReady = ConfigEntryNotReady

    config_entries = _mod("homeassistant.config_entries")

    class ConfigEntry:
        def __init__(
            self,
            *,
            entry_id: str = "entry_1",
            title: str = "Smart Strip",
            data: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
            version: int = 2,
        ) -> None:
            self.entry_id = entry_id
            self.title = title
            self.data = data or {}
            self.options = options or {}
            self.version = version

    class ConfigFlow:
        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        async def async_set_unique_id(self, unique_id: str) -> None:
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            return None

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(
            self, *, title: str, data: dict[str, Any]
        ) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

    class OptionsFlow:
        _config_entry: ConfigEntry

        @property
        def config_entry(self) -> ConfigEntry:
            return self._config_entry

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(
            self, *, title: str, data: dict[str, Any]
        ) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

    class OptionsFlowWithReload(OptionsFlow):
        pass

    config_entries.ConfigEntry = ConfigEntry
    config_entries.ConfigFlow = ConfigFlow
    config_entries.OptionsFlow = OptionsFlow
    config_entries.OptionsFlowWithReload = OptionsFlowWithReload
    ha.config_entries = config_entries

    diagnostics = _mod("homeassistant.components.diagnostics")

    def async_redact_data(data: Any, to_redact: set[str]) -> Any:
        if isinstance(data, dict):
            return {
                key: "**REDACTED**"
                if key in to_redact
                else async_redact_data(val, to_redact)
                for key, val in data.items()
            }
        if isinstance(data, list):
            return [async_redact_data(item, to_redact) for item in data]
        return data

    diagnostics.async_redact_data = async_redact_data

    device_registry = _mod("homeassistant.helpers.device_registry")
    device_registry.DeviceInfo = lambda **kwargs: dict(kwargs)

    entity_registry = _mod("homeassistant.helpers.entity_registry")
    entity_registry.async_get = MagicMock()

    entity_mod = _mod("homeassistant.helpers.entity")

    class EntityCategory:
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    entity_mod.EntityCategory = EntityCategory

    entity_platform = _mod("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = Any

    update_coord = _mod("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, _item: Any) -> type:
            return cls

        def __init__(
            self,
            hass: HomeAssistant,
            logger: Any,
            *,
            name: str,
            update_interval: timedelta | None = None,
        ) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.data: Any = None
            self.last_update_success = True

        def async_set_updated_data(self, data: Any) -> None:
            self.data = data
            self.last_update_success = True

    class CoordinatorEntity:
        def __class_getitem__(cls, _item: Any) -> type:
            return cls

        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator

        @property
        def available(self) -> bool:
            return bool(self.coordinator.last_update_success)

    update_coord.DataUpdateCoordinator = DataUpdateCoordinator
    update_coord.CoordinatorEntity = CoordinatorEntity
    update_coord.UpdateFailed = UpdateFailed

    button_mod = _mod("homeassistant.components.button")

    @dataclass(frozen=True, kw_only=True)
    class ButtonEntityDescription:
        key: str
        translation_key: str | None = None
        icon: str | None = None

    class ButtonEntity:
        pass

    button_mod.ButtonEntity = ButtonEntity
    button_mod.ButtonEntityDescription = ButtonEntityDescription

    light_mod = _mod("homeassistant.components.light")

    class ColorMode:
        ONOFF = "onoff"

    @dataclass(frozen=True, kw_only=True)
    class LightEntityDescription:
        key: str
        translation_key: str | None = None

    class LightEntity:
        pass

    light_mod.ColorMode = ColorMode
    light_mod.LightEntity = LightEntity
    light_mod.LightEntityDescription = LightEntityDescription

    sensor_mod = _mod("homeassistant.components.sensor")

    class SensorDeviceClass:
        ENERGY = "energy"
        TEMPERATURE = "temperature"
        POWER = "power"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL_INCREASING = "total_increasing"

    @dataclass(frozen=True, kw_only=True)
    class SensorEntityDescription:
        key: str
        translation_key: str | None = None
        native_unit_of_measurement: str | None = None
        device_class: str | None = None
        state_class: str | None = None
        entity_category: str | None = None
        icon: str | None = None

    class SensorEntity:
        pass

    sensor_mod.SensorDeviceClass = SensorDeviceClass
    sensor_mod.SensorStateClass = SensorStateClass
    sensor_mod.SensorEntityDescription = SensorEntityDescription
    sensor_mod.SensorEntity = SensorEntity

    switch_mod = _mod("homeassistant.components.switch")

    @dataclass(frozen=True, kw_only=True)
    class SwitchEntityDescription:
        key: str
        translation_key: str | None = None
        icon: str | None = None
        entity_category: str | None = None

    class SwitchEntity:
        pass

    switch_mod.SwitchEntity = SwitchEntity
    switch_mod.SwitchEntityDescription = SwitchEntityDescription

    binary_sensor_mod = _mod("homeassistant.components.binary_sensor")

    class BinarySensorDeviceClass:
        CONNECTIVITY = "connectivity"
        PROBLEM = "problem"
        RUNNING = "running"

    @dataclass(frozen=True, kw_only=True)
    class BinarySensorEntityDescription:
        key: str
        translation_key: str | None = None
        device_class: str | None = None
        entity_category: str | None = None
        icon: str | None = None

    class BinarySensorEntity:
        pass

    binary_sensor_mod.BinarySensorDeviceClass = BinarySensorDeviceClass
    binary_sensor_mod.BinarySensorEntity = BinarySensorEntity
    binary_sensor_mod.BinarySensorEntityDescription = BinarySensorEntityDescription

    climate_mod = _mod("homeassistant.components.climate")

    class ClimateEntityFeature:
        TARGET_TEMPERATURE = 1
        TURN_OFF = 128
        TURN_ON = 256

    class HVACAction:
        OFF = "off"
        HEATING = "heating"
        IDLE = "idle"

    class HVACMode:
        OFF = "off"
        HEAT = "heat"

    class ClimateEntity:
        pass

    climate_mod.ClimateEntity = ClimateEntity
    climate_mod.ClimateEntityFeature = ClimateEntityFeature
    climate_mod.HVACAction = HVACAction
    climate_mod.HVACMode = HVACMode

    number_mod = _mod("homeassistant.components.number")

    class NumberDeviceClass:
        TEMPERATURE = "temperature"

    class NumberMode:
        BOX = "box"

    @dataclass(frozen=True, kw_only=True)
    class NumberEntityDescription:
        key: str
        translation_key: str | None = None
        native_min_value: float | None = None
        native_max_value: float | None = None
        native_step: float | None = None
        native_unit_of_measurement: str | None = None
        device_class: str | None = None
        mode: str | None = None
        entity_category: str | None = None
        icon: str | None = None

    class NumberEntity:
        pass

    number_mod.NumberDeviceClass = NumberDeviceClass
    number_mod.NumberMode = NumberMode
    number_mod.NumberEntity = NumberEntity
    number_mod.NumberEntityDescription = NumberEntityDescription


_install_stubs()

import voluptuous as vol  # noqa: E402
from homeassistant.config_entries import ConfigEntry, OptionsFlowWithReload  # noqa: E402
from homeassistant.const import (  # noqa: E402
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
)
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: E402

sps_init = importlib.import_module("custom_components.smart_power_strip")
sps_button = importlib.import_module("custom_components.smart_power_strip.button")
sps_config_flow = importlib.import_module(
    "custom_components.smart_power_strip.config_flow"
)
sps_const = importlib.import_module("custom_components.smart_power_strip.const")
sps_coordinator = importlib.import_module(
    "custom_components.smart_power_strip.coordinator"
)
sps_diagnostics = importlib.import_module(
    "custom_components.smart_power_strip.diagnostics"
)
sps_light = importlib.import_module("custom_components.smart_power_strip.light")
sps_protocol = importlib.import_module("custom_components.smart_power_strip.protocol")
sps_sensor = importlib.import_module("custom_components.smart_power_strip.sensor")
sps_switch = importlib.import_module("custom_components.smart_power_strip.switch")


def _sample_state(mac: str = "AABBCCDDEEFF") -> Any:
    return sps_protocol.DeviceState(
        mac=mac,
        channels={1: True, 2: False, 3: True, 4: False, 5: True, 6: False, 7: True},
        heating_status=True,
        heating_relay=True,
        water_temperature_c=25.4,
        heat_target_temperature_c=26.0,
        sterilizer_on=True,
        feed_summary_raw=4,
        power_w=120.5,
        warning_enabled=True,
        warning_low_temperature_c=20.0,
        warning_high_temperature_c=30.0,
        feed_enabled=True,
        feed_duration_minutes=10,
        feed_select_mask=5,
        feed_status_mask=1,
        raw_main_hex="0106" + mac * 2 + "2E" + "00" * 31,
        raw_feed_hex="0116" + mac * 2 + "15" + "090A05010000",
    )


class TestSPS01BackoffAndSecurityNotice(unittest.IsolatedAsyncioTestCase):
    """SPS-01: Coordinator exponential backoff and plaintext protocol security notices."""

    async def test_exponential_backoff_caps_at_300s_and_resets_on_success(self) -> None:
        client = MagicMock()
        client.mac = "AABBCCDDEEFF"
        client.async_query_full_state_with_retry = AsyncMock(
            side_effect=sps_protocol.CannotConnect("unreachable")
        )
        coord = sps_coordinator.SmartStripCoordinator(
            HomeAssistant(),
            client,
            device_name="Strip",
            scan_interval=30,
        )
        self.assertEqual(coord.update_interval, timedelta(seconds=30))
        self.assertEqual(coord.consecutive_failures, 0)

        expected_intervals = [60, 120, 240, 300, 300]
        for idx, expected_sec in enumerate(expected_intervals, start=1):
            with self.assertRaises(UpdateFailed):
                await coord._async_update_data()
            self.assertEqual(coord.consecutive_failures, idx)
            self.assertEqual(coord.update_interval, timedelta(seconds=expected_sec))

        # Recovery immediately restores base scan_interval
        state = _sample_state()
        client.async_query_full_state_with_retry = AsyncMock(return_value=state)
        result = await coord._async_update_data()
        self.assertIs(result, state)
        self.assertEqual(coord.consecutive_failures, 0)
        self.assertEqual(coord.update_interval, timedelta(seconds=30))

    async def test_backoff_never_shrinks_large_base_scan_interval(self) -> None:
        client = MagicMock()
        client.mac = "AABBCCDDEEFF"
        client.async_query_full_state_with_retry = AsyncMock(
            side_effect=sps_protocol.CannotConnect("down")
        )
        coord = sps_coordinator.SmartStripCoordinator(
            HomeAssistant(),
            client,
            device_name="Strip",
            scan_interval=600,
        )
        with self.assertRaises(UpdateFailed):
            await coord._async_update_data()
        self.assertEqual(coord.update_interval, timedelta(seconds=600))

    async def test_successful_command_resets_backoff(self) -> None:
        client = MagicMock()
        client.mac = "AABBCCDDEEFF"
        client.async_query_full_state_with_retry = AsyncMock(
            side_effect=sps_protocol.CannotConnect("down")
        )
        client.async_set_relay = AsyncMock(return_value=_sample_state())
        coord = sps_coordinator.SmartStripCoordinator(
            HomeAssistant(),
            client,
            device_name="Strip",
            scan_interval=30,
        )
        with self.assertRaises(UpdateFailed):
            await coord._async_update_data()
        self.assertEqual(coord.update_interval, timedelta(seconds=60))

        await coord.async_set_relay(1, True)
        self.assertEqual(coord.consecutive_failures, 0)
        self.assertEqual(coord.update_interval, timedelta(seconds=30))

    def test_security_notice_present_in_readme_and_translations(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("明文 TCP", readme)
        self.assertIn("MAC", readme)

        for rel in (
            "strings.json",
            "translations/en.json",
            "translations/zh-Hans.json",
        ):
            payload = json.loads((COMPONENT_DIR / rel).read_text(encoding="utf-8"))
            self.assertIn("options", payload)
            self.assertNotIn("options", payload["config"])
            self.assertIn("invalid_host", payload["config"]["error"])
            self.assertIn("invalid_host", payload["options"]["error"])
            desc = payload["config"]["step"]["user"]["description"]
            self.assertIn("TCP", desc)
            self.assertIn("MAC", desc)


class TestSPS02ConfigFlowValidation(unittest.IsolatedAsyncioTestCase):
    """SPS-02: Port range validation, host/name stripping, modern OptionsFlowWithReload."""

    def test_port_validator_bounds(self) -> None:
        self.assertEqual(sps_config_flow.PORT_VALIDATOR(1), 1)
        self.assertEqual(sps_config_flow.PORT_VALIDATOR("9955"), 9955)
        self.assertEqual(sps_config_flow.PORT_VALIDATOR(65535), 65535)
        for bad in (0, -1, 65536, "not-a-port"):
            with self.assertRaises(vol.Invalid):
                sps_config_flow.PORT_VALIDATOR(bad)

    async def test_user_step_strips_host_and_name_and_rejects_blank_host(self) -> None:
        flow = sps_config_flow.SmartStripConfigFlow()

        res_blank = await flow.async_step_user(
            {
                CONF_MAC: "aa:bb:cc:dd:ee:ff",
                CONF_NAME: "  Tank  ",
                CONF_HOST: "   ",
                CONF_PORT: 9955,
                CONF_SCAN_INTERVAL: 30,
            }
        )
        self.assertEqual(res_blank["type"], "form")
        self.assertEqual(res_blank["errors"]["base"], "invalid_host")

        with patch.object(
            sps_config_flow, "SmartStripCloudClient"
        ) as mock_client_cls:
            mock_client_cls.return_value.async_query_full_state = AsyncMock(
                return_value=_sample_state()
            )
            res_ok = await flow.async_step_user(
                {
                    CONF_MAC: "aa:bb:cc:dd:ee:ff",
                    CONF_NAME: "  Tank Strip  ",
                    CONF_HOST: "  www.ifish7.com  ",
                    CONF_PORT: 9955,
                    CONF_SCAN_INTERVAL: 30,
                }
            )
        self.assertEqual(res_ok["type"], "create_entry")
        self.assertEqual(res_ok["title"], "Tank Strip")
        self.assertEqual(res_ok["data"][CONF_HOST], "www.ifish7.com")
        self.assertEqual(res_ok["data"][CONF_NAME], "Tank Strip")
        mock_client_cls.assert_called_once_with(
            host="www.ifish7.com", port=9955, mac="AABBCCDDEEFF"
        )

    async def test_options_flow_uses_options_flow_with_reload_without_init(self) -> None:
        self.assertTrue(
            issubclass(sps_config_flow.SmartStripOptionsFlow, OptionsFlowWithReload)
        )
        self.assertNotIn("__init__", sps_config_flow.SmartStripOptionsFlow.__dict__)

        init_src = (COMPONENT_DIR / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("add_update_listener", init_src)

        entry = ConfigEntry(
            data={
                CONF_MAC: "AABBCCDDEEFF",
                CONF_HOST: "www.ifish7.com",
                CONF_PORT: 9955,
                CONF_SCAN_INTERVAL: 30,
            }
        )
        opt_flow = sps_config_flow.SmartStripConfigFlow.async_get_options_flow(entry)
        opt_flow._config_entry = entry

        with patch.object(
            sps_config_flow, "SmartStripCloudClient"
        ) as mock_client_cls:
            mock_client_cls.return_value.async_query_full_state = AsyncMock(
                return_value=_sample_state()
            )
            res = await opt_flow.async_step_init(
                {
                    CONF_HOST: "  example.com  ",
                    CONF_PORT: 9956,
                    CONF_SCAN_INTERVAL: 60,
                }
            )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(
            res["data"],
            {
                sps_const.CONF_CONNECTION_MODE: sps_const.CONNECTION_MODE_CLOUD,
                sps_const.CONF_LISTEN_HOST: sps_const.DEFAULT_LISTEN_HOST,
                sps_const.CONF_LISTEN_PORT: sps_const.DEFAULT_LISTEN_PORT,
                CONF_HOST: "example.com",
                CONF_PORT: 9956,
                CONF_SCAN_INTERVAL: 60,
            },
        )


class TestSPS03EntityGuardsAndErrors(unittest.IsolatedAsyncioTestCase):
    """SPS-03: None coordinator.data guards and HomeAssistantError on control failure."""

    def _make_coordinator(self, data: Any = None) -> Any:
        client = MagicMock()
        client.mac = "AABBCCDDEEFF"
        coord = sps_coordinator.SmartStripCoordinator(
            HomeAssistant(), client, device_name="Strip", scan_interval=30
        )
        coord.data = data
        coord.last_update_success = True
        return coord

    def test_entities_handle_none_data_safely(self) -> None:
        coord = self._make_coordinator(data=None)

        for desc in sps_sensor.SENSORS:
            ent = sps_sensor.SmartStripSensor(coord, desc)
            self.assertFalse(ent.available)
            self.assertIsNone(ent.native_value)
            self.assertIsNone(ent.extra_state_attributes)

        for desc in sps_switch.SWITCHES:
            ent = sps_switch.SmartStripSwitch(coord, desc)
            self.assertFalse(ent.available)
            self.assertIsNone(ent.is_on)

        for desc in sps_light.LIGHTS:
            ent = sps_light.SmartStripRelayLight(coord, desc)
            self.assertFalse(ent.available)
            self.assertIsNone(ent.is_on)

        btn = sps_button.SmartStripFeedButton(coord)
        self.assertFalse(btn.available)

        # Once data arrives, entities become available and return values
        coord.data = _sample_state()
        raw_sensor = sps_sensor.SmartStripSensor(coord, sps_sensor.SENSORS[-1])
        self.assertTrue(raw_sensor.available)
        self.assertEqual(raw_sensor.native_value, 4)
        self.assertIsInstance(raw_sensor.extra_state_attributes, dict)

    async def test_control_entities_raise_homeassistant_error(self) -> None:
        coord = self._make_coordinator(data=_sample_state())
        coord.async_set_relay = AsyncMock(
            side_effect=sps_protocol.CannotConnect("socket failed")
        )
        coord.async_set_sterilizer = AsyncMock(side_effect=OSError("reset"))
        coord.async_trigger_feeding = AsyncMock(side_effect=TimeoutError("timed out"))

        relay_switch = sps_switch.SmartStripSwitch(coord, sps_switch.SWITCHES[0])
        sterilizer_switch = sps_switch.SmartStripSwitch(coord, sps_switch.SWITCHES[-1])
        relay_light = sps_light.SmartStripRelayLight(coord, sps_light.LIGHTS[0])
        feed_button = sps_button.SmartStripFeedButton(coord)

        with self.assertRaises(HomeAssistantError):
            await relay_switch.async_turn_on()
        with self.assertRaises(HomeAssistantError):
            await sterilizer_switch.async_turn_off()
        with self.assertRaises(HomeAssistantError):
            await relay_light.async_turn_on()
        with self.assertRaises(HomeAssistantError):
            await feed_button.async_press()


class TestSPS04And05ProtocolAndDiagnostics(unittest.IsolatedAsyncioTestCase):
    """SPS-04: Teardown OSError safety; SPS-05: slow-drip deadline & diagnostics redaction."""

    async def test_wait_closed_oserror_does_not_mask_protocol_error(self) -> None:
        client = sps_protocol.SmartStripCloudClient("example.invalid", 9955, "AABBCCDDEEFF")
        fake_reader = MagicMock()
        fake_writer = MagicMock()
        fake_writer.close = MagicMock()
        fake_writer.wait_closed = AsyncMock(side_effect=BrokenPipeError("broken pipe"))

        with (
            patch.object(
                client,
                "_async_open_connection",
                AsyncMock(return_value=(fake_reader, fake_writer)),
            ),
            patch.object(
                client,
                "_async_login",
                AsyncMock(side_effect=sps_protocol.ProtocolError("login rejected")),
            ),
        ):
            with self.assertRaisesRegex(sps_protocol.ProtocolError, "login rejected"):
                await client._async_query_full_state_once()

        fake_writer.close.assert_called_once()
        fake_writer.wait_closed.assert_awaited_once()

        # Also test _async_send_command
        fake_writer.close.reset_mock()
        fake_writer.wait_closed.reset_mock()
        with (
            patch.object(
                client,
                "_async_open_connection",
                AsyncMock(return_value=(fake_reader, fake_writer)),
            ),
            patch.object(
                client,
                "_async_login",
                AsyncMock(side_effect=sps_protocol.ProtocolError("cmd login failed")),
            ),
        ):
            with self.assertRaisesRegex(sps_protocol.ProtocolError, "cmd login failed"):
                await client._async_send_command(b"\x00" * 18)

        fake_writer.close.assert_called_once()
        fake_writer.wait_closed.assert_awaited_once()

    async def test_read_frames_enforces_total_deadline_on_slow_drip(self) -> None:
        client = sps_protocol.SmartStripCloudClient("example.invalid", 9955, "AABBCCDDEEFF")

        class SlowDripReader:
            async def read(self, _n: int) -> bytes:
                await asyncio.sleep(0.015)
                return b"\x00"

        started = time.monotonic()
        with self.assertRaises(sps_protocol.ProtocolError):
            await client._async_read_frames(
                SlowDripReader(),  # type: ignore[arg-type]
                idle_timeout=0.05,
                max_frames=8,
                total_timeout=0.10,
            )
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5)

        # Default total_timeout = idle_timeout * 3 also terminates promptly
        started = time.monotonic()
        frames = await client._async_read_frames(
            SlowDripReader(),  # type: ignore[arg-type]
            idle_timeout=0.04,
            max_frames=8,
            allow_empty=True,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(frames, [])
        self.assertLess(elapsed, 0.5)

    async def test_diagnostics_redacts_mac_and_raw_hex(self) -> None:
        mac = "112233445566"
        hass = HomeAssistant()
        client = MagicMock()
        client.mac = mac
        coord = sps_coordinator.SmartStripCoordinator(
            hass, client, device_name="My Strip", scan_interval=30
        )
        coord.data = _sample_state(mac=mac)
        entry = ConfigEntry(
            entry_id="entry_diag",
            title=f"Strip {mac}",
            data={
                CONF_MAC: mac,
                CONF_HOST: "www.ifish7.com",
                CONF_PORT: 9955,
                CONF_SCAN_INTERVAL: 30,
            },
        )
        hass.data.setdefault(sps_const.DOMAIN, {})[entry.entry_id] = coord

        diag = await sps_diagnostics.async_get_config_entry_diagnostics(hass, entry)
        serialized = json.dumps(diag)
        self.assertEqual(diag["entry"][CONF_MAC], "**REDACTED**")
        self.assertEqual(diag["entry"]["title"], "**REDACTED**")
        self.assertNotIn(mac, serialized)
        self.assertNotIn(mac[-6:], serialized)
        self.assertEqual(diag["coordinator"]["consecutive_failures"], 0)
        self.assertEqual(diag["coordinator"]["update_interval_seconds"], 30)

    def test_manifest_version_bumped(self) -> None:
        manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.0.0")


if __name__ == "__main__":
    unittest.main()
