"""Coordinator for Smart Power Strip state (local push or cloud polling)."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Protocol

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONNECTION_MODE_CLOUD, CONNECTION_MODE_LOCAL, DOMAIN
from .protocol import DeviceState, SmartStripError

_LOGGER = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 300


class SmartStripClientProtocol(Protocol):
    """Protocol implemented by both cloud and local smart strip clients."""

    @property
    def mac(self) -> str: ...

    async def async_query_full_state_with_retry(self) -> DeviceState: ...

    async def async_set_relay(self, relay_number: int, enabled: bool) -> DeviceState: ...

    async def async_set_sterilizer(self, enabled: bool) -> DeviceState: ...

    async def async_trigger_feeding(self) -> DeviceState: ...


class SmartStripCoordinator(DataUpdateCoordinator[DeviceState]):
    """Coordinate Smart Power Strip updates, push events, and command refreshes."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: SmartStripClientProtocol,
        *,
        device_name: str,
        scan_interval: int,
        connection_mode: str = CONNECTION_MODE_CLOUD,
    ) -> None:
        """Initialize the coordinator."""
        self.client = client
        self.device_name = device_name
        self.connection_mode = connection_mode
        self._base_scan_interval = max(1, int(scan_interval))
        self._consecutive_failures = 0
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=self._base_scan_interval),
        )

    @property
    def is_local(self) -> bool:
        """Return True if operating in local direct server mode."""
        return self.connection_mode == CONNECTION_MODE_LOCAL

    @property
    def consecutive_failures(self) -> int:
        """Return the number of consecutive polling failures."""
        return self._consecutive_failures

    def _apply_backoff(self) -> int:
        """Increase update_interval exponentially up to the configured cap."""
        self._consecutive_failures += 1
        max_backoff = max(MAX_BACKOFF_SECONDS, self._base_scan_interval)
        exponent = min(self._consecutive_failures, 16)
        backoff_seconds = min(self._base_scan_interval * (2**exponent), max_backoff)
        self.update_interval = timedelta(seconds=backoff_seconds)
        return backoff_seconds

    def _reset_backoff(self) -> None:
        """Reset update_interval back to the configured base scan_interval."""
        if self._consecutive_failures > 0:
            _LOGGER.debug(
                "Smart Power Strip connection recovered after %d failure(s); "
                "restoring polling interval to %ds",
                self._consecutive_failures,
                self._base_scan_interval,
            )
            self._consecutive_failures = 0
        self.update_interval = timedelta(seconds=self._base_scan_interval)

    def handle_local_push(self, state: DeviceState) -> None:
        """Accept a live state push from the local TCP server."""
        self._reset_backoff()
        self.async_set_updated_data(state)

    async def _async_update_data(self) -> DeviceState:
        """Fetch fresh state from the active transport (local or cloud)."""
        try:
            state = await self.client.async_query_full_state_with_retry()
        except (SmartStripError, OSError, TimeoutError) as err:
            if self.is_local:
                # Keep regular health-check cadence in local mode so disconnect/reconnect
                # stays snappy without spamming external networks.
                self._consecutive_failures += 1
                _LOGGER.debug(
                    "Smart Power Strip local refresh failed (%d consecutive): %s",
                    self._consecutive_failures,
                    err,
                )
            else:
                backoff_seconds = self._apply_backoff()
                _LOGGER.debug(
                    "Smart Power Strip poll failed (%d consecutive); "
                    "backing off next poll to %ds: %s",
                    self._consecutive_failures,
                    backoff_seconds,
                    err,
                )
            raise UpdateFailed(str(err)) from err

        self._reset_backoff()
        return state

    async def async_set_relay(self, relay_number: int, enabled: bool) -> None:
        """Set one relay and push the refreshed state into the coordinator."""
        state = await self.client.async_set_relay(relay_number, enabled)
        self._reset_backoff()
        self.async_set_updated_data(state)

    async def async_set_sterilizer(self, enabled: bool) -> None:
        """Set the sterilizer lamp and push the refreshed state into the coordinator."""
        state = await self.client.async_set_sterilizer(enabled)
        self._reset_backoff()
        self.async_set_updated_data(state)

    async def async_trigger_feeding(self) -> None:
        """Trigger feeding and push the refreshed state into the coordinator."""
        state = await self.client.async_trigger_feeding()
        self._reset_backoff()
        self.async_set_updated_data(state)
