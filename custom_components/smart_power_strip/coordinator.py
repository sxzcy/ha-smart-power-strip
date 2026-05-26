"""Coordinator for Smart Power Strip cloud state."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .protocol import DeviceState, SmartStripCloudClient, SmartStripError

_LOGGER = logging.getLogger(__name__)


class SmartStripCoordinator(DataUpdateCoordinator[DeviceState]):
    """Coordinate Smart Power Strip polling and command refreshes."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: SmartStripCloudClient,
        *,
        device_name: str,
        scan_interval: int,
    ) -> None:
        """Initialize the coordinator."""
        self.client = client
        self.device_name = device_name
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )

    async def _async_update_data(self) -> DeviceState:
        """Fetch fresh state from the cloud socket."""
        try:
            return await self.client.async_query_full_state_with_retry()
        except SmartStripError as err:
            raise UpdateFailed(str(err)) from err

    async def async_set_relay(self, relay_number: int, enabled: bool) -> None:
        """Set one relay and push the refreshed state into the coordinator."""
        state = await self.client.async_set_relay(relay_number, enabled)
        self.async_set_updated_data(state)

    async def async_set_sterilizer(self, enabled: bool) -> None:
        """Set the sterilizer lamp and push the refreshed state into the coordinator."""
        state = await self.client.async_set_sterilizer(enabled)
        self.async_set_updated_data(state)

    async def async_trigger_feeding(self) -> None:
        """Trigger feeding and push the refreshed state into the coordinator."""
        state = await self.client.async_trigger_feeding()
        self.async_set_updated_data(state)
