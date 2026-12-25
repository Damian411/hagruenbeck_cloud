"""Platform for Grünbeck Cloud binary sensor."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import logging
import re
from typing import Any, cast

from dataclasses_json import DataClassJsonMixin

from homeassistant import config_entries
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.models import Device, DeviceError
from .const import DOMAIN
from .coordinator import GruenbeckCloudCoordinator
from .helpers import has_salt_supply_low, has_unresolved_warning, unresolved_errors
from .models import GruenbeckCloudEntity

_LOGGER = logging.getLogger(__name__)


def _error_attributes(error: DeviceError) -> dict[str, Any]:
    """Serialize with the mixin supplied by DeviceError's dataclass_json decorator."""
    return cast(DataClassJsonMixin, error).to_dict()


@dataclass(frozen=True, kw_only=True)
class GruenbeckCloudEntityDescription(BinarySensorEntityDescription):
    """Describes a Grünbeck Cloud entity."""

    exists_fn: Callable[[Device], bool] = lambda _: True
    extra_attr_fn: Callable[[Device], Mapping[str, Any] | None] = lambda _: None
    value_fn: Callable[[Device], bool | None]


BINARY_SENSORS: tuple[GruenbeckCloudEntityDescription, ...] = (
    GruenbeckCloudEntityDescription(
        key="has_error",
        translation_key="has_error",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda device: device.has_error,
        extra_attr_fn=lambda device: {
            "errors": [_error_attributes(error) for error in device.errors or []]
        },
    ),
    GruenbeckCloudEntityDescription(
        key="has_warning",
        translation_key="has_warning",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=has_unresolved_warning,
        extra_attr_fn=lambda device: {
            "warnings": [
                _error_attributes(error)
                for error in unresolved_errors(device)
                if error.type == "warning"
            ]
        },
    ),
    GruenbeckCloudEntityDescription(
        key="salt_supply_low",
        translation_key="salt_supply_low",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=has_salt_supply_low,
    ),
    GruenbeckCloudEntityDescription(
        key="salt_supply_sufficient",
        translation_key="salt_supply_sufficient",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.additional_measurements.salt_range_flag,
    ),
)


@callback
def _async_migrate_salt_supply_entity(
    hass: HomeAssistant, config_entry: config_entries.ConfigEntry, serial_number: str
) -> None:
    """Migrate the existing salt flag without replacing its registry entry."""
    registry = er.async_get(hass)
    old_id = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{serial_number}_salt_range_flag"
    )
    if old_id is None:
        return
    entry = registry.async_get(old_id)
    if entry is None or entry.config_entry_id != config_entry.entry_id:
        return
    new_unique_id = f"{serial_number}_salt_supply_sufficient"
    if registry.async_get_entity_id("binary_sensor", DOMAIN, new_unique_id) is not None:
        _LOGGER.warning(
            "Cannot migrate salt supply entity: new unique ID already exists"
        )
        return

    # Preserve the device prefix, language, and any numeric disambiguation suffix.
    # Do not overwrite an independently customized entity ID.
    new_id = old_id
    for old_suffix, new_suffix in (
        ("salt_supply_flag_raw", "salt_supply_sufficient"),
        ("salt_range_flag", "salt_supply_sufficient"),
        ("salzvorratsflag_rohwert", "salzvorrat_ausreichend"),
    ):
        candidate = re.sub(
            rf"([._]){old_suffix}(_[0-9]+)?$",
            rf"\g<1>{new_suffix}\g<2>",
            old_id,
        )
        if candidate != old_id:
            if registry.async_get(candidate) is None and hass.states.async_available(
                candidate
            ):
                new_id = candidate
            else:
                _LOGGER.warning(
                    "Keeping existing salt supply entity ID because the new ID is in use"
                )
            break

    if new_id != old_id:
        registry.async_update_entity(
            old_id, new_unique_id=new_unique_id, new_entity_id=new_id
        )
    else:
        registry.async_update_entity(old_id, new_unique_id=new_unique_id)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Set up the binary sensor platform."""
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    _async_migrate_salt_supply_entity(
        hass, config_entry, coordinator.data.serial_number
    )
    add_entities(
        GruenbeckCloudBinarySensorEntity(coordinator, description)
        for description in BINARY_SENSORS
        if description.exists_fn(coordinator.data)
    )


class GruenbeckCloudBinarySensorEntity(GruenbeckCloudEntity, BinarySensorEntity):
    """Define a Grünbeck Cloud Binary Sensor."""

    entity_description: GruenbeckCloudEntityDescription

    def __init__(
        self,
        coordinator: GruenbeckCloudCoordinator,
        description: GruenbeckCloudEntityDescription,
    ) -> None:
        """Initialize our Grünbeck Sensor entity."""
        super().__init__(coordinator=coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.data.serial_number}_{description.key}"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Avoid reporting cached binary sensor values after a parameter write."""
        if self._parameter_update_is_unchanged(
            self.entity_description.value_fn, self.entity_description.extra_attr_fn
        ):
            return
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return the state of our sensor."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        return self.entity_description.extra_attr_fn(self.coordinator.data)
