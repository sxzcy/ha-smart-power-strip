"""Config flow for Smart Power Strip."""

from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import callback

from .const import (
    CONF_CONNECTION_MODE,
    CONF_LISTEN_HOST,
    CONF_LISTEN_PORT,
    CONNECTION_MODE_CLOUD,
    CONNECTION_MODE_LOCAL,
    CONNECTION_MODES,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_HOST,
    DEFAULT_LISTEN_HOST,
    DEFAULT_LISTEN_PORT,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .protocol import CannotConnect, ProtocolError, SmartStripCloudClient, normalize_mac


PORT_VALIDATOR = vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))
SCAN_INTERVAL_VALIDATOR = vol.All(vol.Coerce(int), vol.Range(min=5, max=3600))
CONNECTION_MODE_VALIDATOR = vol.In(CONNECTION_MODES)


STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_MAC): str,
        vol.Optional(CONF_NAME): str,
        vol.Required(
            CONF_CONNECTION_MODE, default=CONNECTION_MODE_LOCAL
        ): CONNECTION_MODE_VALIDATOR,
        vol.Required(CONF_LISTEN_HOST, default=DEFAULT_LISTEN_HOST): str,
        vol.Required(CONF_LISTEN_PORT, default=DEFAULT_LISTEN_PORT): PORT_VALIDATOR,
        vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): PORT_VALIDATOR,
        vol.Required(
            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
        ): SCAN_INTERVAL_VALIDATOR,
    }
)


def _options_schema(entry: config_entries.ConfigEntry) -> vol.Schema:
    """Return the options schema with current values as defaults."""
    return vol.Schema(
        {
            vol.Required(
                CONF_CONNECTION_MODE,
                default=entry.options.get(
                    CONF_CONNECTION_MODE,
                    entry.data.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
                ),
            ): CONNECTION_MODE_VALIDATOR,
            vol.Required(
                CONF_LISTEN_HOST,
                default=entry.options.get(
                    CONF_LISTEN_HOST,
                    entry.data.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST),
                ),
            ): str,
            vol.Required(
                CONF_LISTEN_PORT,
                default=entry.options.get(
                    CONF_LISTEN_PORT,
                    entry.data.get(CONF_LISTEN_PORT, DEFAULT_LISTEN_PORT),
                ),
            ): PORT_VALIDATOR,
            vol.Required(
                CONF_HOST,
                default=entry.options.get(
                    CONF_HOST,
                    entry.data.get(CONF_HOST, DEFAULT_HOST),
                ),
            ): str,
            vol.Required(
                CONF_PORT,
                default=entry.options.get(
                    CONF_PORT,
                    entry.data.get(CONF_PORT, DEFAULT_PORT),
                ),
            ): PORT_VALIDATOR,
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=entry.options.get(
                    CONF_SCAN_INTERVAL,
                    entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ),
            ): SCAN_INTERVAL_VALIDATOR,
        }
    )


class SmartStripConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Smart Power Strip."""

    VERSION = 3

    async def async_step_user(self, user_input: dict | None = None):
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            connection_mode = str(
                user_input.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE)
            )
            name = (user_input.get(CONF_NAME) or "").strip()
            host = str(user_input.get(CONF_HOST, DEFAULT_HOST)).strip()
            port = int(user_input.get(CONF_PORT, DEFAULT_PORT))
            listen_host = str(
                user_input.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST)
            ).strip()
            listen_port = int(user_input.get(CONF_LISTEN_PORT, DEFAULT_LISTEN_PORT))
            scan_interval = int(
                user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            )

            if connection_mode == CONNECTION_MODE_LOCAL:
                if not listen_host:
                    errors["base"] = "invalid_host"
            elif not host:
                errors["base"] = "invalid_host"

            if not errors:
                try:
                    mac = normalize_mac(user_input[CONF_MAC])
                except ValueError:
                    errors["base"] = "invalid_mac"
                else:
                    await self.async_set_unique_id(mac)
                    self._abort_if_unique_id_configured()

                    if connection_mode == CONNECTION_MODE_LOCAL:
                        title = name or f"Smart Power Strip {mac[-6:]}"
                        data = {
                            CONF_MAC: mac,
                            CONF_NAME: name,
                            CONF_CONNECTION_MODE: CONNECTION_MODE_LOCAL,
                            CONF_LISTEN_HOST: listen_host,
                            CONF_LISTEN_PORT: listen_port,
                            CONF_HOST: host or DEFAULT_HOST,
                            CONF_PORT: port,
                            CONF_SCAN_INTERVAL: scan_interval,
                        }
                        return self.async_create_entry(title=title, data=data)

                    client = SmartStripCloudClient(
                        host=host,
                        port=port,
                        mac=mac,
                    )
                    try:
                        await client.async_query_full_state()
                    except CannotConnect:
                        errors["base"] = "cannot_connect"
                    except ProtocolError:
                        errors["base"] = "invalid_response"
                    else:
                        title = name or f"Smart Power Strip {mac[-6:]}"
                        data = {
                            CONF_MAC: mac,
                            CONF_NAME: name,
                            CONF_CONNECTION_MODE: CONNECTION_MODE_CLOUD,
                            CONF_LISTEN_HOST: listen_host or DEFAULT_LISTEN_HOST,
                            CONF_LISTEN_PORT: listen_port,
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_SCAN_INTERVAL: scan_interval,
                        }
                        return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> SmartStripOptionsFlow:
        """Create the options flow."""
        return SmartStripOptionsFlow()


class SmartStripOptionsFlow(config_entries.OptionsFlowWithReload):
    """Handle Smart Power Strip options."""

    async def async_step_init(self, user_input: dict | None = None):
        """Manage connection options."""
        errors: dict[str, str] = {}
        entry = self.config_entry

        if user_input is not None:
            connection_mode = str(
                user_input.get(
                    CONF_CONNECTION_MODE,
                    entry.options.get(
                        CONF_CONNECTION_MODE,
                        entry.data.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE),
                    ),
                )
            )
            host = str(
                user_input.get(
                    CONF_HOST,
                    entry.options.get(CONF_HOST, entry.data.get(CONF_HOST, DEFAULT_HOST)),
                )
            ).strip()
            port = int(
                user_input.get(
                    CONF_PORT,
                    entry.options.get(CONF_PORT, entry.data.get(CONF_PORT, DEFAULT_PORT)),
                )
            )
            listen_host = str(
                user_input.get(
                    CONF_LISTEN_HOST,
                    entry.options.get(
                        CONF_LISTEN_HOST,
                        entry.data.get(CONF_LISTEN_HOST, DEFAULT_LISTEN_HOST),
                    ),
                )
            ).strip()
            listen_port = int(
                user_input.get(
                    CONF_LISTEN_PORT,
                    entry.options.get(
                        CONF_LISTEN_PORT,
                        entry.data.get(CONF_LISTEN_PORT, DEFAULT_LISTEN_PORT),
                    ),
                )
            )
            scan_interval = int(
                user_input.get(
                    CONF_SCAN_INTERVAL,
                    entry.options.get(
                        CONF_SCAN_INTERVAL,
                        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                    ),
                )
            )

            if connection_mode == CONNECTION_MODE_LOCAL:
                if not listen_host:
                    errors["base"] = "invalid_host"
                else:
                    return self.async_create_entry(
                        title="",
                        data={
                            CONF_CONNECTION_MODE: CONNECTION_MODE_LOCAL,
                            CONF_LISTEN_HOST: listen_host,
                            CONF_LISTEN_PORT: listen_port,
                            CONF_HOST: host or DEFAULT_HOST,
                            CONF_PORT: port,
                            CONF_SCAN_INTERVAL: scan_interval,
                        },
                    )
            elif not host:
                errors["base"] = "invalid_host"
            else:
                client = SmartStripCloudClient(
                    host=host,
                    port=port,
                    mac=entry.data[CONF_MAC],
                )
                try:
                    await client.async_query_full_state()
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except ProtocolError:
                    errors["base"] = "invalid_response"
                else:
                    return self.async_create_entry(
                        title="",
                        data={
                            CONF_CONNECTION_MODE: CONNECTION_MODE_CLOUD,
                            CONF_LISTEN_HOST: listen_host or DEFAULT_LISTEN_HOST,
                            CONF_LISTEN_PORT: listen_port,
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_SCAN_INTERVAL: scan_interval,
                        },
                    )

        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(entry),
            errors=errors,
        )
