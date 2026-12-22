"""Manual HTTP diagnostics for Grünbeck devices."""
from __future__ import annotations

import asyncio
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

from .api.exceptions import ApiError
from .const import DOMAIN
from .coordinator import GruenbeckCloudCoordinator
from .models import GruenbeckCloudEntity
from .realtime import HTTP_REALTIME_REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)
_DEBUG_DISABLED_OPTION = "debug_disabled"
_RealtimeCommand = Literal["enter", "refresh", "update", "off", "leave"]
_ICONS: dict[_RealtimeCommand, str] = {
    "enter": "mdi:led-on",
    "refresh": "mdi:refresh",
    "update": "mdi:download",
    "off": "mdi:led-off",
    "leave": "mdi:exit-to-app",
}


@callback
def _remove_legacy_debug_settings(
    registry: er.EntityRegistry, entry_id: str, serial_number: str
) -> None:
    """Remove obsolete debug visibility and ownership, preserving enablement."""
    for command in _ICONS:
        entity_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{serial_number}_realtime_{command}"
        )
        if entity_id is None:
            continue
        entry = registry.async_get(entity_id)
        if entry is None or entry.config_entry_id != entry_id:
            continue

        # Disabled entities stay disabled; users can now enable them directly.
        if entry.hidden_by == er.RegistryEntryHider.INTEGRATION:
            registry.async_update_entity(entity_id, hidden_by=None)
        options = dict(entry.options.get(DOMAIN, {}))
        if _DEBUG_DISABLED_OPTION in options:
            options.pop(_DEBUG_DISABLED_OPTION)
            registry.async_update_entity_options(entity_id, DOMAIN, options or None)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Expose independent manual diagnostic commands for all configured devices."""
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    _remove_legacy_debug_settings(
        er.async_get(hass), config_entry.entry_id, coordinator.data.serial_number
    )
    add_entities(
        [
            GruenbeckCloudRealtimeButton(coordinator, "enter"),
            GruenbeckCloudRealtimeButton(coordinator, "refresh"),
            GruenbeckCloudRealtimeButton(coordinator, "update"),
            GruenbeckCloudRealtimeOffButton(coordinator),
            GruenbeckCloudRealtimeButton(coordinator, "leave"),
            GruenbeckCloudHistoryValuesButton(coordinator),
        ]
    )


class GruenbeckCloudRealtimeButton(GruenbeckCloudEntity, ButtonEntity):
    """Send exactly one selected HTTP command, without a coordinator poll."""

    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: GruenbeckCloudCoordinator, command: _RealtimeCommand
    ) -> None:
        """Associate a command with the configured device."""
        super().__init__(coordinator=coordinator)
        self._command = command
        self._attr_translation_key = f"realtime_{command}"
        self._attr_icon = _ICONS[command]
        self._attr_unique_id = f"{coordinator.data.serial_number}_realtime_{command}"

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
        _LOGGER.debug("Manual HTTP realtime %s started", self._command)
        try:
            async with asyncio.timeout(HTTP_REALTIME_REQUEST_TIMEOUT):
                await self._send_command()
        except (
            ClientError,
            ApiError,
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


class GruenbeckCloudHistoryValuesButton(GruenbeckCloudEntity, ButtonEntity):
    """Read the combined history without triggering a coordinator update."""

    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "history_values"
    _attr_icon = "mdi:chart-timeline"

    def __init__(self, coordinator: GruenbeckCloudCoordinator) -> None:
        """Associate the diagnostic button with any configured device."""
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.data.serial_number}_history_values"

    async def async_press(self) -> None:
        """Issue only the selected read, using the existing sanitized API log."""
        _LOGGER.debug("Manual HTTP history-values request started")
        try:
            async with asyncio.timeout(HTTP_REALTIME_REQUEST_TIMEOUT):
                await self.coordinator.api.get_device_history_values()
        except (
            ClientError,
            ApiError,
            TimeoutError,
            ValidationError,
            ValueError,
            TypeError,
        ) as err:
            _LOGGER.warning(
                "Manual HTTP history-values request failed: %s", type(err).__name__
            )
            raise HomeAssistantError(
                "Could not read history-values. See the integration log."
            ) from None
        _LOGGER.debug("Manual HTTP history-values request succeeded")
