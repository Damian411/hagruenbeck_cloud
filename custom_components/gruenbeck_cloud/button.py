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
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from .api.exceptions import ApiError
from .const import DOMAIN
from .coordinator import GruenbeckCloudCoordinator
from .models import GruenbeckCloudEntity
from .realtime import HTTP_REALTIME_REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)
_DEBUG_LOGGER = logging.getLogger(__package__)
_DEBUG_SYNC_INTERVAL = timedelta(seconds=2)
_DEBUG_DISABLED_OPTION = "debug_disabled"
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
def _set_debug_disabled_option(
    registry: er.EntityRegistry, entry: er.RegistryEntry, disabled: bool
) -> None:
    """Persist ownership of debug-related disables across config entry reloads."""
    options = dict(entry.options.get(DOMAIN, {}))
    if disabled:
        options[_DEBUG_DISABLED_OPTION] = True
    else:
        options.pop(_DEBUG_DISABLED_OPTION, None)
    registry.async_update_entity_options(entry.entity_id, DOMAIN, options or None)


@callback
def _sync_debug_entities(
    registry: er.EntityRegistry, entry_id: str, serial_number: str
) -> None:
    """Synchronize our debug buttons without overriding other disable reasons."""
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

        hidden_by = entry.hidden_by
        disabled_by = entry.disabled_by
        domain_options = entry.options.get(DOMAIN)
        owned = (
            domain_options is not None
            and domain_options.get(_DEBUG_DISABLED_OPTION) is True
        )
        debug_disabled = owned and disabled_by == er.RegistryEntryDisabler.INTEGRATION

        if debug:
            if hidden_by == er.RegistryEntryHider.INTEGRATION:
                hidden_by = None
            if debug_disabled:
                disabled_by = None
                debug_disabled = False
        else:
            if hidden_by is None:
                hidden_by = er.RegistryEntryHider.INTEGRATION
            if disabled_by is None:
                disabled_by = er.RegistryEntryDisabler.INTEGRATION
                debug_disabled = True

        # Do not mistake Home Assistant's "disable new entities" preference
        # (also INTEGRATION) or an explicit user disable for our debug disable.
        if owned != debug_disabled:
            _set_debug_disabled_option(registry, entry, debug_disabled)
        if hidden_by != entry.hidden_by or disabled_by != entry.disabled_by:
            registry.async_update_entity(
                entity_id, hidden_by=hidden_by, disabled_by=disabled_by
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
        def sync_debug(_now: datetime | None = None) -> None:
            """React to logger level changes using the entity registry lifecycle."""
            _sync_debug_entities(registry, config_entry.entry_id, serial_number)

        # Migrate existing entries before Home Assistant adds enabled entities.
        sync_debug()
        entities = [
            GruenbeckCloudRealtimeButton(coordinator, "enter"),
            GruenbeckCloudRealtimeButton(coordinator, "refresh"),
            GruenbeckCloudRealtimeButton(coordinator, "update"),
            GruenbeckCloudRealtimeOffButton(coordinator),
            GruenbeckCloudRealtimeButton(coordinator, "leave"),
        ]

        # New entries are registered disabled by default outside DEBUG. Record
        # ownership at creation, not when an existing INTEGRATION disable is seen.
        new_debug_disabled = {
            unique_id
            for entity in entities
            if (unique_id := entity.unique_id) is not None
            and not entity.entity_registry_enabled_default
            and not config_entry.pref_disable_new_entities
            and registry.async_get_entity_id("button", DOMAIN, unique_id) is None
        }

        if new_debug_disabled:

            @callback
            def is_new_entity(data: er.EventEntityRegistryUpdatedData) -> bool:
                """Only listen for newly registered entities."""
                return bool(new_debug_disabled) and data["action"] == "create"

            @callback
            def record_debug_disable(
                event: Event[er.EventEntityRegistryUpdatedData],
            ) -> None:
                """Remember debug-owned defaults before the next timer or reload."""
                entry = registry.async_get(event.data["entity_id"])
                if (
                    entry is None
                    or entry.config_entry_id != config_entry.entry_id
                    or entry.domain != "button"
                    or entry.platform != DOMAIN
                    or entry.unique_id not in new_debug_disabled
                ):
                    return
                new_debug_disabled.discard(entry.unique_id)
                if entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
                    _set_debug_disabled_option(registry, entry, True)

            config_entry.async_on_unload(
                hass.bus.async_listen(
                    er.EVENT_ENTITY_REGISTRY_UPDATED,
                    record_debug_disable,
                    event_filter=is_new_entity,
                )
            )

        config_entry.async_on_unload(
            async_track_time_interval(hass, sync_debug, _DEBUG_SYNC_INTERVAL)
        )
        add_entities(entities)


class GruenbeckCloudRealtimeButton(GruenbeckCloudEntity, ButtonEntity):
    """Send exactly one selected HTTP command, without a coordinator poll."""

    def __init__(
        self, coordinator: GruenbeckCloudCoordinator, command: _RealtimeCommand
    ) -> None:
        """Associate a command with the configured device."""
        super().__init__(coordinator=coordinator)
        self._command = command
        self._attr_entity_registry_enabled_default = _debug_enabled()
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
        # A live entity may still be targeted during a registry transition.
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
