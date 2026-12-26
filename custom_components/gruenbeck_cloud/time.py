"""Platform for Grünbeck Cloud time entity."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import datetime

from homeassistant import config_entries
from homeassistant.components.time import TimeEntity, TimeEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.models import Device
from .const import DOMAIN, WEEKDAYS
from .coordinator import GruenbeckCloudCoordinator
from .models import GruenbeckCloudEntity


@dataclass(frozen=True, kw_only=True)
class GruenbeckCloudEntityDescription(TimeEntityDescription):
    """Describes a Grünbeck Cloud entity."""

    exists_fn: Callable[[Device], bool] = lambda _: True
    value_fn: Callable[[Device], datetime.time | None]
    update_fn: Callable[[Device, datetime.time], dict[str, datetime.time] | None] = (
        lambda device, value: None
    )


def _regeneration_time_description(
    day: str, slot: int
) -> GruenbeckCloudEntityDescription:
    """Describe one regeneration time slot for the specified weekday."""
    key = f"regeneration_time_{day}_{slot}"
    return GruenbeckCloudEntityDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        value_fn=lambda device: getattr(device.parameters, key),
        update_fn=lambda device, value: {key: value},
    )


# Regeneration mode configuration (disabled by default).
TIMES: tuple[GruenbeckCloudEntityDescription, ...] = tuple(
    _regeneration_time_description(day, slot) for day in WEEKDAYS for slot in (1, 2, 3)
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Set up the select platform."""
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    add_entities(
        GruenbeckCloudTimeEntity(coordinator, description)
        for description in TIMES
        if description.exists_fn(coordinator.data)
    )


class GruenbeckCloudTimeEntity(GruenbeckCloudEntity, TimeEntity):
    """Define a Grünbeck Cloud Time entity."""

    entity_description: GruenbeckCloudEntityDescription

    def __init__(
        self,
        coordinator: GruenbeckCloudCoordinator,
        description: GruenbeckCloudEntityDescription,
    ) -> None:
        """Initialize our Grünbeck entity."""
        super().__init__(coordinator=coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.data.serial_number}_{description.key}"

    @property
    def native_value(self) -> datetime.time | None:
        """Return the state of our sensor."""
        return self.entity_description.value_fn(self.coordinator.data)

    async def async_set_value(self, value: datetime.time) -> None:
        """Set new value."""
        await self._async_write_parameters(
            self.entity_description.update_fn(self.coordinator.data, value)
        )
