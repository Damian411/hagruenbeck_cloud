"""Preserve weekday entity identities, metadata and API parameter mappings."""

from datetime import time
from types import SimpleNamespace
from typing import cast

import pytest

from custom_components.gruenbeck_cloud.api.models import Device, DeviceParameters
from custom_components.gruenbeck_cloud.api.parameter_writes import (
    prepare_parameter_write,
)
from custom_components.gruenbeck_cloud.const import UNIT_OF_M3_X_DH
from custom_components.gruenbeck_cloud.coordinator import GruenbeckCloudCoordinator
from custom_components.gruenbeck_cloud.number import NUMBERS, GruenbeckCloudNumberEntity
from custom_components.gruenbeck_cloud.select import SELECTS, GruenbeckCloudSelectEntity
from custom_components.gruenbeck_cloud.time import TIMES, GruenbeckCloudTimeEntity
from homeassistant.components.number import NumberMode
from homeassistant.const import EntityCategory

# Independent fixture for the existing entity order and wire aliases.
_DAYS = (
    ("monday", "mo"),
    ("tuesday", "tu"),
    ("wednesday", "we"),
    ("thursday", "th"),
    ("friday", "fr"),
    ("saturday", "sa"),
    ("sunday", "su"),
)


@pytest.fixture
def device() -> Device:
    """Supply a synthetic device without opening a connection."""
    return Device(
        type=121,
        has_error=False,
        id="test-device",
        series="softliQ.SE",
        serial_number="test-serial",
        name="Test device",
        register=True,
        parameters=DeviceParameters(),
    )


def test_weekday_description_order() -> None:
    """Retain the original weekday and slot order without duplicates."""
    assert [item.key for item in TIMES] == [
        f"regeneration_time_{day}_{slot}" for day, _ in _DAYS for slot in (1, 2, 3)
    ]
    assert [
        item.key for item in NUMBERS if item.key.startswith("capacity_figure_")
    ] == [f"capacity_figure_{day}" for day, _ in _DAYS]
    assert [
        item.key for item in SELECTS if item.key.startswith("mode_individual_")
    ] == [f"mode_individual_{day}" for day, _ in _DAYS]


@pytest.mark.parametrize(("day", "suffix"), _DAYS)
@pytest.mark.parametrize("slot", (1, 2, 3))
def test_regeneration_time_slot(
    device: Device, day: str, suffix: str, slot: int
) -> None:
    """Keep every time slot's identity, read value and write target."""
    key = f"regeneration_time_{day}_{slot}"
    alias = f"preg{suffix}{slot}"
    description = next(item for item in TIMES if item.key == key)
    coordinator = cast(GruenbeckCloudCoordinator, SimpleNamespace(data=device))
    entity = GruenbeckCloudTimeEntity(coordinator, description)

    assert entity.unique_id == f"test-serial_{key}"
    assert description.translation_key == key
    assert description.entity_category == EntityCategory.CONFIG
    assert description.entity_registry_enabled_default is False
    assert description.exists_fn(device)
    assert entity.native_value is None
    setattr(device.parameters, key, time(6, 30))
    assert entity.native_value == time(6, 30)
    update = description.update_fn(device, time(7, 45))
    assert update is not None
    assert update == {key: time(7, 45)}
    assert prepare_parameter_write(device.parameters, update, frozenset({alias})) == {
        alias: "07:45"
    }


@pytest.mark.parametrize(("day", "suffix"), _DAYS)
def test_weekday_capacity_figure(device: Device, day: str, suffix: str) -> None:
    """Preserve each capacity figure's configuration and API mapping."""
    key = f"capacity_figure_{day}"
    alias = f"psetcap{suffix}"
    description = next(item for item in NUMBERS if item.key == key)
    coordinator = cast(GruenbeckCloudCoordinator, SimpleNamespace(data=device))
    entity = GruenbeckCloudNumberEntity(coordinator, description)

    assert entity.unique_id == f"test-serial_{key}"
    assert description.translation_key == key
    assert description.entity_category == EntityCategory.CONFIG
    assert description.entity_registry_enabled_default is False
    assert description.native_unit_of_measurement == UNIT_OF_M3_X_DH
    assert description.mode == NumberMode.BOX
    assert description.exists_fn(device)
    assert entity.native_value is None
    setattr(device.parameters, key, 18)
    assert entity.native_value == 18
    update = description.update_fn(device, 24.0)
    assert update is not None
    assert update == {key: 24.0}
    assert prepare_parameter_write(device.parameters, update, frozenset({alias})) == {
        alias: 24
    }


@pytest.mark.parametrize(("day", "suffix"), _DAYS)
def test_weekday_individual_mode(device: Device, day: str, suffix: str) -> None:
    """Preserve mode options, read/write mappings and unsupported-value behavior."""
    key = f"mode_individual_{day}"
    alias = f"pmode{suffix}"
    description = next(item for item in SELECTS if item.key == key)
    coordinator = cast(GruenbeckCloudCoordinator, SimpleNamespace(data=device))
    entity = GruenbeckCloudSelectEntity(coordinator, description)

    assert entity.unique_id == f"test-serial_{key}"
    assert description.translation_key == key
    assert description.entity_category is None
    assert description.entity_registry_enabled_default is False
    assert description.exists_fn(device)
    options = ["Eco", "Comfort", "Power", "Individual"]
    assert description.options == options
    with pytest.raises(KeyError):
        _ = entity.current_option
    for code, option in enumerate(options, start=1):
        setattr(device.parameters, key, code)
        assert entity.current_option == option
        assert description.update_fn(device, option) == {key: code}
    update = description.update_fn(device, "Comfort")
    assert prepare_parameter_write(device.parameters, update, frozenset({alias})) == {
        alias: 2
    }
