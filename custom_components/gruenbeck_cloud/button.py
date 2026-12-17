"""Manual HTTP realtime diagnostics for Grünbeck softliQ:SE devices."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Literal

from aiohttp import ClientError
from marshmallow import ValidationError

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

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
_DEBUG_LOGGER = logging.getLogger(__package__)
_VISIBILITY_INTERVAL = timedelta(seconds=2)
_RealtimeCommand = Literal["enter", "refresh", "update", "off", "leave"]
_ICONS: dict[_RealtimeCommand, str] = {
    "enter": "mdi:led-on",
    "refresh": "mdi:refresh",
    "update": "mdi:download",
    "off": "mdi:led-off",
    "leave": "mdi:exit-to-app",
}


def _debug_enabled() -> bool:
    """Match the effective log level of the integration's root logger."""
    return _DEBUG_LOGGER.isEnabledFor(logging.DEBUG)


@callback
def _sync_debug_visibility(
    registry: er.EntityRegistry, entry_id: str, serial_number: str
) -> None:
    """Hide or show only our own diagnostic entities, preserving user hides."""
    debug = _debug_enabled()
    for command in _ICONS:
        entity_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{serial_number}_realtime_{command}"
        )
        if entity_id is None:
            continue
        entry = registry.async_get(entity_id)
        if entry is None or entry.config_entry_id != entry_id:
            continue
        if debug and entry.hidden_by == er.RegistryEntryHider.INTEGRATION:
            registry.async_update_entity(entity_id, hidden_by=None)
        elif not debug and entry.hidden_by is None:
            registry.async_update_entity(
                entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION
            )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Expose independent HTTP commands on the investigated SE series."""
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    if coordinator.data.is_softliq_se():
        registry = er.async_get(hass)
        serial_number = coordinator.data.serial_number

        @callback
        def sync_visibility(_now: datetime | None = None) -> None:
            """React to logger level changes without reloading the entry."""
            _sync_debug_visibility(registry, config_entry.entry_id, serial_number)

        # Existing registry entries may have been visible in an older build.
        sync_visibility()
        config_entry.async_on_unload(
            async_track_time_interval(hass, sync_visibility, _VISIBILITY_INTERVAL)
        )
        add_entities(
            [
                GruenbeckCloudRealtimeButton(coordinator, "enter"),
                GruenbeckCloudRealtimeButton(coordinator, "refresh"),
                GruenbeckCloudRealtimeButton(coordinator, "update"),
                GruenbeckCloudRealtimeOffButton(coordinator),
                GruenbeckCloudRealtimeButton(coordinator, "leave"),
            ]
        )


class GruenbeckCloudRealtimeButton(GruenbeckCloudEntity, ButtonEntity):
    """Send exactly one selected HTTP command, without a coordinator poll."""

    def __init__(
        self, coordinator: GruenbeckCloudCoordinator, command: _RealtimeCommand
    ) -> None:
        """Associate a command with the configured device."""
        super().__init__(coordinator=coordinator)
        self._command = command
        self._attr_translation_key = f"realtime_{command}"
        self._attr_icon = _ICONS[command]
        self._attr_unique_id = f"{coordinator.data.serial_number}_realtime_{command}"

    @property
    def entity_registry_visible_default(self) -> bool:
        """Register new buttons hidden when integration debug is inactive."""
        return _debug_enabled()

    async def _send_command(self) -> None:
        """Use the existing authenticated transport, without chaining commands."""
        api = self.coordinator.api
        match self._command:
            case "enter":
                await api.enter_sd()
            case "refresh":
                await api.refresh_sd()
            case "update":
                await api.read_manual_update()
            case "off":
                await api.realtime_off()
            case "leave":
                await api.leave_sd()

    async def async_press(self) -> None:
        """Execute only the selected command with the existing request deadline."""
        # Hidden entities can still be targeted explicitly by entity ID.
        if not _debug_enabled():
            raise HomeAssistantError(
                "Enable Grünbeck Cloud debug logging before using realtime buttons."
            )
        _LOGGER.debug("Manual HTTP realtime %s started", self._command)
        try:
            async with asyncio.timeout(HTTP_REALTIME_REQUEST_TIMEOUT):
                await self._send_command()
        except (
            ClientError,
            PyGruenbeckCloudConnectionError,
            PyGruenbeckCloudError,
            PyGruenbeckCloudMissingAuthTokenError,
            PyGruenbeckCloudResponseError,
            PyGruenbeckCloudResponseStatusError,
            TimeoutError,
            ValidationError,
            ValueError,
            TypeError,
        ) as err:
            _LOGGER.warning(
                "Manual HTTP realtime %s failed: %s",
                self._command,
                type(err).__name__,
            )
            raise HomeAssistantError(
                f"Could not send realtime {self._command} command. "
                "See the integration log."
            ) from None
        _LOGGER.debug("Manual HTTP realtime %s succeeded", self._command)


class GruenbeckCloudRealtimeOffButton(GruenbeckCloudRealtimeButton):
    """Preserve the existing LED-off entity and its unique ID."""

    def __init__(self, coordinator: GruenbeckCloudCoordinator) -> None:
        """Use the original off command and entity registry identity."""
        super().__init__(coordinator, "off")
