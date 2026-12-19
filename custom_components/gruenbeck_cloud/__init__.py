"""The Grünbeck Cloud integration."""
from __future__ import annotations

import asyncio
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import GruenbeckCloudCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Supported Platforms
PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.SELECT,
    Platform.TEXT,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.TIME,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions once for the integration, independent of entry setup."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Grünbeck Cloud from a config entry."""
    setup_options = dict(entry.options)
    coordinator: GruenbeckCloudCoordinator = GruenbeckCloudCoordinator(
        hass, config_entry=entry
    )
    published = False
    try:
        await coordinator.async_config_entry_first_refresh()
        # Existing installs may lack unique_id (single-device path was broken before).
        if entry.unique_id is None and coordinator.data is not None:
            hass.config_entries.async_update_entry(
                entry, unique_id=coordinator.data.serial_number
            )

        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
        published = True
        # Wait for sibling platforms before rolling back a failed setup.
        results = await asyncio.gather(
            *(
                hass.config_entries.async_forward_entry_setups(entry, [platform])
                for platform in PLATFORMS
            ),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

        # Reload entry when its updated
        entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    except (Exception, asyncio.CancelledError):
        entries = hass.data.get(DOMAIN, {})
        if published and entries.get(entry.entry_id) is coordinator:
            try:
                if not await hass.config_entries.async_unload_platforms(
                    entry, PLATFORMS
                ):
                    _LOGGER.warning(
                        "Some platforms could not be unloaded during setup rollback"
                    )
            # Preserve the original setup failure even if cleanup fails.
            # pylint: disable-next=broad-exception-caught
            except (Exception, asyncio.CancelledError):
                _LOGGER.warning("Platform cleanup failed during setup rollback")
            if entries.get(entry.entry_id) is coordinator:
                del entries[entry.entry_id]
        try:
            await coordinator.disconnect()
        # Preserve the original setup failure even if cleanup fails.
        # pylint: disable-next=broad-exception-caught
        except (Exception, asyncio.CancelledError):
            _LOGGER.warning("Coordinator cleanup failed during setup rollback")
        raise

    # Options saved during the initial poll or platform setup predate the listener.
    if entry.options != setup_options:
        _LOGGER.debug("Options changed during setup; scheduling config entry reload")
        hass.async_create_task(async_reload_entry(hass, entry))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        coordinator: GruenbeckCloudCoordinator | None = hass.data[DOMAIN].pop(
            entry.entry_id, None
        )

        if isinstance(coordinator, GruenbeckCloudCoordinator):
            # Disconnect open connections
            await coordinator.disconnect()

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the config entry when it changed."""
    await hass.config_entries.async_reload(entry.entry_id)
