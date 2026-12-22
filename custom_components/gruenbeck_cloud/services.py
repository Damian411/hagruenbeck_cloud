"""Services for Grünbeck Cloud integration."""
from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .const import (
    DOMAIN,
    SERVICE_ACTIVATE_BOOST_MODE,
    SERVICE_GET_SALT_MEASUREMENTS,
    SERVICE_GET_WATER_MEASUREMENTS,
    SERVICE_REGENERATE,
    SERVICE_UPDATE_DEVICE_PARAMETERS,
    SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA,
)
from .coordinator import GruenbeckCloudCoordinator

_LOGGER = logging.getLogger(__name__)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register integration services once, without binding a config entry."""
    registry = hass.services
    get_services = getattr(registry, "async_services_for_domain", None)
    previous = (
        get_services(DOMAIN)
        if get_services
        else registry.async_services().get(DOMAIN, {})
    )
    try:
        _register_services(hass)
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


_DEVICE_SCHEMA = vol.Schema({vol.Optional(ATTR_DEVICE_ID): vol.Any(str, [str])})


@callback
def _resolve_coordinator(
    hass: HomeAssistant, call: ServiceCall
) -> GruenbeckCloudCoordinator:
    """Resolve exactly one configured and available device without cloud I/O."""
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    target = call.data.get(ATTR_DEVICE_ID)
    device = None
    if ATTR_DEVICE_ID in call.data:
        targets = [target] if isinstance(target, str) else target
        if not isinstance(targets, list) or len(targets) != 1:
            raise ServiceValidationError(
                "Select exactly one Grünbeck device.",
                translation_domain=DOMAIN,
                translation_key="service_single_device",
            )
        device = dr.async_get(hass).async_get(targets[0])
        if device is None or device.disabled_by is not None:
            raise ServiceValidationError(
                "The selected Grünbeck device is unavailable.",
                translation_domain=DOMAIN,
                translation_key="service_device_unavailable",
            )
        entries = [
            entry for entry in entries if entry.entry_id in device.config_entries
        ]

    # Count configured entries, not just loaded coordinators: an offline or
    # reloading second installation must never redirect a targetless write.
    if len(entries) > 1:
        raise ServiceValidationError(
            "Select exactly one Grünbeck device.",
            translation_domain=DOMAIN,
            translation_key="service_single_device",
        )
    if not entries:
        raise ServiceValidationError(
            "No matching Grünbeck device is available.",
            translation_domain=DOMAIN,
            translation_key="service_device_unavailable",
        )

    entry = entries[0]
    coordinator: GruenbeckCloudCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if (
        entry.state is not ConfigEntryState.LOADED
        or entry.disabled_by is not None
        or coordinator is None
        or coordinator.config_entry is not entry
        or coordinator.data is None
        or not coordinator.last_update_success
        or (
            device is not None
            and (DOMAIN, coordinator.data.id) not in device.identifiers
        )
    ):
        raise ServiceValidationError(
            "The selected Grünbeck device is unavailable.",
            translation_domain=DOMAIN,
            translation_key="service_device_unavailable",
        )
    return coordinator


def _register_services(hass: HomeAssistant) -> None:
    """Register handlers that look up the current coordinator at call time."""

    async def change_settings(call: ServiceCall) -> None:
        await _resolve_coordinator(hass, call).service_change_settings(call)

    async def regenerate(call: ServiceCall) -> None:
        await _resolve_coordinator(hass, call).service_regenerate(call)

    async def activate_boost_mode(call: ServiceCall) -> None:
        await _resolve_coordinator(hass, call).service_activate_boost_mode(call)

    async def salt_measurements(call: ServiceCall) -> ServiceResponse:
        coordinator = _resolve_coordinator(hass, call)
        return await coordinator.service_get_device_salt_measurements(call)

    async def water_measurements(call: ServiceCall) -> ServiceResponse:
        coordinator = _resolve_coordinator(hass, call)
        return await coordinator.service_get_device_water_measurements(call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_DEVICE_PARAMETERS,
        change_settings,
        schema=SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA.extend(_DEVICE_SCHEMA.schema),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_REGENERATE,
        regenerate,
        schema=_DEVICE_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ACTIVATE_BOOST_MODE,
        activate_boost_mode,
        schema=_DEVICE_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SALT_MEASUREMENTS,
        salt_measurements,
        schema=_DEVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_WATER_MEASUREMENTS,
        water_measurements,
        schema=_DEVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
