"""Regression tests for additional raw cloud diagnostic entities."""
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.gruenbeck_cloud import binary_sensor
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_GET_MG_INFOS_ENDPOINT_PARAMETERS,
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.measurements import ExtraMeasurements
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.binary_sensor import BINARY_SENSORS
from custom_components.gruenbeck_cloud.const import DOMAIN
from custom_components.gruenbeck_cloud.coordinator import _GruenbeckCloudApi
from custom_components.gruenbeck_cloud.sensor import SENSORS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory, UnitOfTime


@pytest.fixture(params=sorted(DEVICE_SERIES.values()))
def device(request: pytest.FixtureRequest) -> Device:
    """Use the same diagnostic mapping for every device series."""
    return Device(
        type=121,
        has_error=False,
        id="test-device",
        series=request.param,
        serial_number="test-serial",
        name="test",
        register=False,
    )


def test_diagnostic_entities(device: Device) -> None:
    """Display interpreted units while retaining unverified diagnostic fields."""
    device.update_from_http_response(
        {"mregpercent2": 0, "msaltrange": False, "iregtrig": "9"}
    )
    device.additional_measurements = device.additional_measurements.with_parameters(
        {"pinspect": 180, "phdist": 24}
    )
    updated = device.update_from_dict({"estatus": 26, "calcRegMo1": "18:00"})
    sensors = {item.key: item for item in SENSORS}
    for key, value in (
        ("regeneration_percentage_2", 0),
        ("device_status_code", 26),
        ("calculated_regeneration_time", "18:00"),
        ("inspection_parameter", 180),
        ("hygiene_interval_parameter", 24),
        ("regeneration_trigger_code", "9"),
    ):
        description = sensors[key]
        assert description.value_fn(updated) == value
        assert description.entity_registry_enabled_default is (
            key != "regeneration_percentage_2"
        )
        assert description.entity_category == EntityCategory.DIAGNOSTIC
        assert description.translation_key == key
        if key == "inspection_parameter":
            assert description.native_unit_of_measurement == UnitOfTime.DAYS
            assert description.device_class == SensorDeviceClass.DURATION
        else:
            assert description.native_unit_of_measurement is None
            assert description.device_class is None
        assert description.state_class is None
    flags = {item.key: item for item in BINARY_SENSORS}
    flag = flags["salt_supply_sufficient"]
    assert flag.translation_key == "salt_supply_sufficient"
    assert flag.value_fn(updated) is False
    updated.update_from_http_response({"msaltrange": True})
    assert flag.value_fn(updated) is True
    updated.update_from_http_response({"msaltrange": None})
    assert flag.value_fn(updated) is None
    assert flag.entity_registry_enabled_default is True
    assert flag.device_class is None
    assert flag.entity_category == EntityCategory.DIAGNOSTIC
    assert flags["salt_supply_low"].value_fn(updated) is False


@pytest.mark.parametrize("value", [0, 180])
def test_inspection_interval_independent_of_countdown(
    device: Device, value: int
) -> None:
    """Preserve the parameter as days regardless of the realtime countdown."""
    device.additional_measurements = device.additional_measurements.with_parameters(
        {"pinspect": value}
    ).with_refresh_raw({"minspect": 34})
    sensors = {item.key: item for item in SENSORS}
    assert sensors["inspection_parameter"].value_fn(device) == value
    assert sensors["refresh_minspect"].value_fn(device) == 34
    device.additional_measurements = device.additional_measurements.with_parameters({})
    assert sensors["inspection_parameter"].value_fn(device) is None
    assert sensors["refresh_minspect"].value_fn(device) == 34


@pytest.mark.parametrize(
    ("resource", "expected"),
    [
        ("strings.json", "Inspection interval"),
        ("translations/en.json", "Inspection interval"),
        ("translations/de.json", "Inspektionsintervall"),
    ],
)
def test_inspection_interval_translation(resource: str, expected: str) -> None:
    """Use a meaningful display name without changing the translation key."""
    root = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"
    data = json.loads((root / resource).read_text(encoding="utf-8"))
    assert data["entity"]["sensor"]["inspection_parameter"]["name"] == expected


def test_complete_realtime_and_delta(device: Device) -> None:
    """Preserve other fields on pushes and clear missing full-sample values."""
    device.additional_measurements = device.additional_measurements.with_parameters(
        {"pinspect": 180, "phdist": 24}
    )
    updated = device.update_from_dict({"estatus": 0, "calcRegMo1": "10:00"})
    updated.update_from_http_response({"mregpercent2": 0, "iregtrig": "0"})
    updated.update_from_ws_response(
        {
            "type": API_WS_RESPONSE_TYPE_DATA,
            "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
            "arguments": [
                {"id": updated.serial_number, "iregtrig": "1", "msaltrange": True}
            ],
        }
    )
    sample = updated.additional_measurements
    assert sample.regeneration_percentage_2 == 0
    assert sample.regeneration_trigger_code == "1"
    assert sample.salt_range_flag is True
    cleared = sample.with_realtime(None, partial=False)
    assert cleared.regeneration_percentage_2 is None
    assert cleared.regeneration_trigger_code is None
    assert cleared.salt_range_flag is None
    assert cleared.inspection_parameter == 180
    assert cleared.hygiene_interval_parameter == 24
    assert cleared.device_status_code == 0
    assert cleared.calculated_regeneration_time == "10:00"


@pytest.mark.parametrize("value", [None, True, -1, "bad", float("nan")])
def test_invalid_raw_values(value: object) -> None:
    """Reject invalid values instead of fabricating zero or a valid code."""
    sample = ExtraMeasurements().with_realtime(
        {"mregpercent2": value, "iregtrig": value}, partial=False
    )
    assert sample.regeneration_percentage_2 is None
    assert sample.regeneration_trigger_code is None
    sample = sample.with_parameters({"pinspect": value, "phdist": value})
    assert sample.inspection_parameter is None
    assert sample.hygiene_interval_parameter is None


def test_missing_details_and_parameters(device: Device) -> None:
    """Complete detail/parameter samples clear missing fields, not other sources."""
    updated = device.update_from_dict({"estatus": 26, "calcRegMo1": "18:00"})
    updated.additional_measurements = updated.additional_measurements.with_parameters(
        {"pinspect": 180, "phdist": 24}
    )
    missing = updated.update_from_dict({"calcRegMo1": "25:00", "estatus": True})
    assert missing.additional_measurements.device_status_code is None
    assert missing.additional_measurements.calculated_regeneration_time is None
    assert missing.additional_measurements.inspection_parameter == 180
    sample = missing.additional_measurements.with_parameters({})
    assert sample.inspection_parameter is None
    assert sample.hygiene_interval_parameter is None


@pytest.mark.asyncio
async def test_parameter_request_capture(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Capture the existing parameter response with no extra network request."""
    payload = {"pinspect": 180, "phdist": 24}
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(PyGruenbeckCloud, "_get_device_infos_request", request)
    api = _GruenbeckCloudApi("test-user", "test-password")
    await api.set_device(device, init=False)
    result = await api.get_device_infos_parameters()
    request.assert_awaited_once_with(device, API_GET_MG_INFOS_ENDPOINT_PARAMETERS)
    assert result is device
    assert device.additional_measurements.inspection_parameter == 180
    assert device.additional_measurements.hygiene_interval_parameter == 24


@pytest.mark.parametrize(
    ("resource", "name"),
    [
        ("strings.json", "Salt supply sufficient"),
        ("translations/en.json", "Salt supply sufficient"),
        ("translations/de.json", "Salzvorrat ausreichend"),
    ],
)
def test_salt_supply_translation(resource: str, name: str) -> None:
    """Expose the new name and remove the old translation key."""
    root = Path(__file__).resolve().parents[1] / "custom_components" / "gruenbeck_cloud"
    data = json.loads((root / resource).read_text(encoding="utf-8"))
    descriptions = data["entity"]["binary_sensor"]
    assert descriptions["salt_supply_sufficient"]["name"] == name
    assert "salt_range_flag" not in descriptions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old_id", "new_id"),
    [
        (
            "binary_sensor.softliq_salzvorratsflag_rohwert",
            "binary_sensor.softliq_salzvorrat_ausreichend",
        ),
        (
            "binary_sensor.softliq_salt_supply_flag_raw_2",
            "binary_sensor.softliq_salt_supply_sufficient_2",
        ),
        ("binary_sensor.salt_supply_flag_raw", "binary_sensor.salt_supply_sufficient"),
        (
            "binary_sensor.softliq_salt_range_flag",
            "binary_sensor.softliq_salt_supply_sufficient",
        ),
        ("binary_sensor.my_custom_salt", "binary_sensor.my_custom_salt"),
    ],
)
@pytest.mark.parametrize("collision", [None, "registry", "state"])
async def test_salt_supply_registry_migration(
    old_id: str, new_id: str, collision: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Migrate once before adding entities, without deleting registry settings."""
    entry = Mock(entry_id="entry")
    old_unique_id = "serial_salt_range_flag"
    new_unique_id = "serial_salt_supply_sufficient"
    registered = Mock(config_entry_id=entry.entry_id, unique_id=old_unique_id)
    registry = Mock()
    by_unique_id = {old_unique_id: old_id}
    registry.async_get_entity_id.side_effect = (
        lambda _domain, _platform, unique_id: by_unique_id.get(unique_id)
    )

    def get_entry(entity_id: str) -> Mock | None:
        if entity_id == old_id:
            return registered
        if collision == "registry":
            return Mock()
        return None

    registry.async_get.side_effect = get_entry

    def update(entity_id: str, **changes: str) -> None:
        assert entity_id == old_id
        by_unique_id.pop(old_unique_id)
        by_unique_id[changes["new_unique_id"]] = changes.get("new_entity_id", old_id)

    registry.async_update_entity.side_effect = update
    monkeypatch.setattr(binary_sensor.er, "async_get", Mock(return_value=registry))
    coordinator = Mock(data=Mock(serial_number="serial"))
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    hass.states.async_available.return_value = collision != "state"
    add_entities = Mock()

    await binary_sensor.async_setup_entry(hass, entry, add_entities)
    changes = {"new_unique_id": new_unique_id}
    if not collision and new_id != old_id:
        changes["new_entity_id"] = new_id
    registry.async_update_entity.assert_called_once_with(old_id, **changes)
    registry.async_remove.assert_not_called()
    entities = list(add_entities.call_args.args[0])
    assert sum(entity.unique_id == new_unique_id for entity in entities) == 1
    assert all(entity.unique_id != old_unique_id for entity in entities)
    assert any(entity.unique_id == "serial_salt_supply_low" for entity in entities)

    registry.reset_mock()
    await binary_sensor.async_setup_entry(hass, entry, add_entities)
    registry.async_update_entity.assert_not_called()


@pytest.mark.parametrize(
    "reason", ["new_unique_id_exists", "other_config_entry", "fresh"]
)
def test_salt_supply_migration_skips_unowned_entries(
    reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Avoid overwriting a registry entry owned by another device or migration."""
    registry = Mock()
    registry.async_get_entity_id.side_effect = [
        None if reason == "fresh" else "binary_sensor.old",
        "binary_sensor.new" if reason == "new_unique_id_exists" else None,
    ]
    registry.async_get.return_value = Mock(
        config_entry_id="other" if reason == "other_config_entry" else "entry"
    )
    monkeypatch.setattr(binary_sensor.er, "async_get", Mock(return_value=registry))
    binary_sensor._async_migrate_salt_supply_entity(
        Mock(), Mock(entry_id="entry"), "serial"
    )
    registry.async_update_entity.assert_not_called()
    registry.async_remove.assert_not_called()
