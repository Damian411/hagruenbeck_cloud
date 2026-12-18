"""Regression tests for additional raw cloud diagnostic entities."""
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_GET_MG_INFOS_ENDPOINT_PARAMETERS,
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.binary_sensor import BINARY_SENSORS
from custom_components.gruenbeck_cloud.coordinator import _GruenbeckCloudApi
from custom_components.gruenbeck_cloud.extra_measurements import (
    ExtendedDevice,
    ExtraMeasurements,
)
from custom_components.gruenbeck_cloud.sensor import SENSORS
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory, UnitOfTime


@pytest.fixture(params=sorted(DEVICE_SERIES.values()))
def device(request: pytest.FixtureRequest) -> ExtendedDevice:
    """Use the same diagnostic mapping for every device series."""
    return ExtendedDevice.wrap(
        Device(
            type=121,
            has_error=False,
            id="test-device",
            series=request.param,
            serial_number="test-serial",
            name="test",
            register=False,
        )
    )


def test_diagnostic_entities(device: ExtendedDevice) -> None:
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
        assert description.entity_registry_enabled_default is True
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
    flag = flags["salt_range_flag"]
    assert flag.value_fn(updated) is False
    assert flag.entity_registry_enabled_default is True
    assert flag.device_class is None
    assert flag.entity_category == EntityCategory.DIAGNOSTIC
    assert flags["salt_supply_low"].value_fn(updated) is False


@pytest.mark.parametrize("value", [0, 180])
def test_inspection_interval_independent_of_countdown(
    device: ExtendedDevice, value: int
) -> None:
    """Preserve the parameter as days regardless of the realtime countdown."""
    device.additional_measurements = (
        device.additional_measurements.with_parameters({"pinspect": value})
        .with_refresh_raw({"minspect": 34})
    )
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


def test_complete_realtime_and_delta(device: ExtendedDevice) -> None:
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


def test_missing_details_and_parameters(device: ExtendedDevice) -> None:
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
    device: ExtendedDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Capture the existing parameter response with no extra network request."""
    payload = {"pinspect": 180, "phdist": 24}
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(PyGruenbeckCloud, "_get_device_infos_request", request)
    api = object.__new__(_GruenbeckCloudApi)
    result = await api._get_device_infos_request(
        device, API_GET_MG_INFOS_ENDPOINT_PARAMETERS
    )
    request.assert_awaited_once_with(device, API_GET_MG_INFOS_ENDPOINT_PARAMETERS)
    assert result is payload
    assert device.additional_measurements.inspection_parameter == 180
    assert device.additional_measurements.hygiene_interval_parameter == 24
