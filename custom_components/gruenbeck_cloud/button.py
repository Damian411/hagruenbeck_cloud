"""Manual LED ring control for Grünbeck softliQ:SE devices."""
from __future__ import annotations

import asyncio
import logging

from aiohttp import ClientError

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.exceptions import (
    PyGruenbeckCloudConnectionError,
    PyGruenbeckCloudError,
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseError,
    PyGruenbeckCloudResponseStatusError,
)
from .const import DOMAIN
from .coordinator import GruenbeckCloudCoordinator
from .models import GruenbeckCloudEntity
from .realtime import HTTP_REALTIME_REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Expose the manual off command on the investigated SE series."""
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    if coordinator.data.is_softliq_se():
        add_entities([GruenbeckCloudRealtimeOffButton(coordinator)])


class GruenbeckCloudRealtimeOffButton(GruenbeckCloudEntity, ButtonEntity):
    """Send a single off request without starting a measurement session."""

    _attr_translation_key = "realtime_off"
    _attr_icon = "mdi:led-off"

    def __init__(self, coordinator: GruenbeckCloudCoordinator) -> None:
        """Associate the button with the configured device."""
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.data.serial_number}_realtime_off"

    async def async_press(self) -> None:
        """Send off immediately; never trigger a poll, refresh or leave."""
        _LOGGER.debug("Manual HTTP realtime off started")
        try:
            async with asyncio.timeout(HTTP_REALTIME_REQUEST_TIMEOUT):
                await self.coordinator.api.realtime_off()
        except (
            ClientError,
            PyGruenbeckCloudConnectionError,
            PyGruenbeckCloudError,
            PyGruenbeckCloudMissingAuthTokenError,
            PyGruenbeckCloudResponseError,
            PyGruenbeckCloudResponseStatusError,
            TimeoutError,
            ValueError,
        ) as err:
            _LOGGER.warning("Manual HTTP realtime off failed: %s", type(err).__name__)
            raise HomeAssistantError(
                "Could not send LED ring off command. See the integration log."
            ) from None
        _LOGGER.debug("Manual HTTP realtime off succeeded")
