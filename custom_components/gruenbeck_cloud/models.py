"""Models for the Grünbeck Cloud integration."""
from collections.abc import Callable, Mapping
import logging
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.models import Device
from .const import DOMAIN, MANUFACTURER
from .coordinator import GruenbeckCloudCoordinator

_LOGGER = logging.getLogger(__name__)


class GruenbeckCloudEntity(CoordinatorEntity[GruenbeckCloudCoordinator]):
    """Base Grünbeck Cloud Entity class."""

    _attr_has_entity_name = True

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information for our Grünbeck Device."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.data.id)},
            name=self.coordinator.data.id,
            manufacturer=MANUFACTURER,
            serial_number=self.coordinator.data.serial_number,
            model=self.coordinator.data.series,
            hw_version=self.coordinator.data.hardware_version,
            sw_version=self.coordinator.data.software_version,
        )

    async def _async_write_parameters(self, values: dict[str, Any] | None) -> None:
        """Submit entity parameters through the shared validation and update path."""
        if values is None:
            _LOGGER.warning(
                "Entity %s can currently not be updated through the integration",
                self.entity_id,
            )
            return
        await self.coordinator.update_device_infos_parameters(values)

    def _parameter_update_is_unchanged(
        self,
        value_fn: Callable[[Device], Any],
        extra_attr_fn: Callable[[Device], Mapping[str, Any] | None],
    ) -> bool:
        """Identify cached sensor readings during a parameter-only notification."""
        previous = self.coordinator.parameter_update_previous_data
        current = self.coordinator.data
        return (
            previous is not None
            and value_fn(previous) == value_fn(current)
            and extra_attr_fn(previous) == extra_attr_fn(current)
        )
