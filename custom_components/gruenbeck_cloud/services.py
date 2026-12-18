"""Services for Grünbeck Cloud integration."""
from __future__ import annotations

import asyncio
import logging

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, SupportsResponse, callback

from .const import (
    DOMAIN,
    SERVICE_GET_SALT_MEASUREMENTS,
    SERVICE_GET_WATER_MEASUREMENTS,
    SERVICE_REGENERATE,
    SERVICE_UPDATE_DEVICE_PARAMETERS,
    SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA,
)
from .coordinator import GruenbeckCloudCoordinator

_LOGGER = logging.getLogger(__name__)


@callback
def register_services(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
) -> None:
    """Register integration services."""
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    registry = hass.services
    get_services = getattr(registry, "async_services_for_domain", None)
    previous = (
        get_services(DOMAIN)
        if get_services
        else registry.async_services().get(DOMAIN, {})
    )
    try:
        _register_services(hass, coordinator)
    except (Exception, asyncio.CancelledError):
        # Registration is synchronous. Restore only handlers changed by this call.
        current = (
            get_services(DOMAIN)
            if get_services
            else registry.async_services().get(DOMAIN, {})
        )
        for name, service in current.items():
            old = previous.get(name)
            if old is service:
                continue
            try:
                if old is None:
                    registry.async_remove(DOMAIN, name)
                else:
                    registry.async_register(
                        DOMAIN,
                        name,
                        old.job.target,
                        schema=old.schema,
                        supports_response=old.supports_response,
                    )
            # Preserve the original setup failure even if cleanup fails.
            # pylint: disable-next=broad-exception-caught
            except (Exception, asyncio.CancelledError):
                _LOGGER.warning("Could not restore a service during setup rollback")
        raise


def _register_services(
    hass: HomeAssistant, coordinator: GruenbeckCloudCoordinator
) -> None:
    """Bind the services to the new coordinator."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_DEVICE_PARAMETERS,
        coordinator.service_change_settings,
        schema=SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_REGENERATE,
        coordinator.service_regenerate,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SALT_MEASUREMENTS,
        coordinator.service_get_device_salt_measurements,
        supports_response=SupportsResponse.ONLY,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_WATER_MEASUREMENTS,
        coordinator.service_get_device_water_measurements,
        supports_response=SupportsResponse.ONLY,
    )
