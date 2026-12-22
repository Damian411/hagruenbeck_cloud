"""Regression coverage for additional fields in the shared device model."""
from datetime import date
from unittest.mock import Mock

import pytest

from custom_components.gruenbeck_cloud.api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.measurements import ExtraMeasurements
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.sensor import SENSORS, GruenbeckCloudSensorEntity


@pytest.mark.parametrize(
    "value", [None, True, False, "37", -1, float("nan"), float("inf")]
)
def test_invalid_lime(value: object) -> None:
    """Never turn missing or invalid values into zero kilograms."""
    assert (
        ExtraMeasurements().with_realtime({"mlime": value}, partial=False).lime_retained
        is None
    )


@pytest.mark.parametrize("value", [0, 37, 37.5])
def test_lime(value: int | float) -> None:
    """Keep the cloud number unchanged, including zero."""
    assert (
        ExtraMeasurements().with_realtime({"mlime": value}, partial=False).lime_retained
        == value
    )


def test_complete_sample_and_partial_delta() -> None:
    """A complete missing sample clears fields; partial pushes preserve them."""
    previous = ExtraMeasurements(installed_on=date(2025, 8, 29)).with_realtime(
        {"mlime": 37, "msaltrange": False, "mstep1": True, "mstep2": False},
        partial=False,
    )
    assert previous.with_realtime({}, partial=True) == previous
    assert previous.with_realtime(None, partial=False) == ExtraMeasurements(
        installed_on=date(2025, 8, 29)
    )
    changed = previous.with_realtime(
        {"msaltrange": 15, "mstep2": None, "mlime": 0}, partial=True
    )
    assert changed.salt_range_flag is None
    assert changed.step2_flag is None
    assert changed.step1_flag is True
    assert changed.lime_retained == 0


@pytest.fixture(params=sorted(DEVICE_SERIES.values()))
def device(request: pytest.FixtureRequest) -> Device:
    """Create the unified device model for every known series."""
    plain = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=request.param,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    assert plain.additional_measurements == ExtraMeasurements()
    return plain


def test_http_refresh(device: Device) -> None:
    """HTTP refresh preserves flags and does not change numeric units."""
    payload = {
        "mlime": 37,
        "msaltrange": False,
        "mstep2": True,
        "mcountwater1": 108,
        "msaltusage": 77,
    }
    assert device.update_from_http_response(payload) is device
    assert device.realtime.soft_water_quantity == 108
    assert device.realtime.salt_consumption == 77
    assert device.realtime.salt_range is None
    before = device.additional_measurements
    assert before.lime_retained == 37
    assert before.salt_range_flag is False
    assert before.step2_flag is True
    assert payload["msaltrange"] is False
    device.update_from_http_response({"msaltrange": 15})
    assert device.realtime.salt_range == 15
    after = device.additional_measurements
    assert after.salt_range_flag is None
    assert after.lime_retained == 37


def test_device_details_preserve_extras(device: Device) -> None:
    """Device replacement must keep measurements and decode installedOn."""
    device.update_from_http_response({"mlime": 37})
    updated = device.update_from_dict({"installedOn": "2025-08-29T16:13:50.1865038"})
    assert isinstance(updated, Device)
    assert updated.additional_measurements.lime_retained == 37
    assert updated.additional_measurements.installed_on == date(2025, 8, 29)
    invalid = updated.update_from_dict({"installedOn": "invalid"})
    assert invalid.additional_measurements.installed_on is None


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, (date(2025, 8, 29), 26, "18:00")),
        ({"unknownField": 123}, (date(2025, 8, 29), 26, "18:00")),
        ({"estatus": 0}, (date(2025, 8, 29), 0, "18:00")),
        ({"installedOn": None}, (None, 26, "18:00")),
        ({"estatus": None}, (date(2025, 8, 29), None, "18:00")),
        ({"calcRegMo1": None}, (date(2025, 8, 29), 26, None)),
        ({"installedOn": "invalid"}, (None, 26, "18:00")),
        ({"estatus": True}, (date(2025, 8, 29), None, "18:00")),
        ({"calcRegMo1": "25:00"}, (date(2025, 8, 29), 26, None)),
        (
            {"installedOn": "2025-09-01", "estatus": 1, "calcRegMo1": "06:30"},
            (date(2025, 9, 1), 1, "06:30"),
        ),
    ],
)
def test_partial_device_details(
    device: Device,
    payload: dict[str, object],
    expected: tuple[date | None, int | None, str | None],
) -> None:
    """Retain omitted details but decode explicit values, including invalid ones."""
    original = device.update_from_dict(
        {"installedOn": "2025-08-29", "estatus": 26, "calcRegMo1": "18:00"}
    )
    original.update_from_http_response({"mlime": 37})
    original.additional_measurements = original.additional_measurements.with_parameters(
        {"pinspect": 180, "phdist": 24}
    )
    previous = original.additional_measurements

    updated = original.update_from_dict(payload)

    extras = updated.additional_measurements
    assert (
        extras.installed_on,
        extras.device_status_code,
        extras.calculated_regeneration_time,
    ) == expected
    assert extras.lime_retained == 37
    assert extras.inspection_parameter == 180
    assert extras.hygiene_interval_parameter == 24
    assert original.additional_measurements == previous


def test_websocket_preserves_flags(device: Device) -> None:
    """Use accepted data frames only, and keep pings separate from measurements."""
    payload = {
        "type": API_WS_RESPONSE_TYPE_DATA,
        "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
        "arguments": [{"id": device.serial_number, "mlime": 37, "msaltrange": False}],
    }
    assert device.update_from_ws_response(payload) is device
    assert device.additional_measurements.salt_range_flag is False
    assert device.realtime.salt_range is None
    assert device.additional_measurements.lime_retained == 37
    before = device.additional_measurements
    device.update_from_ws_response({"type": 6})
    device.update_from_ws_response({**payload, "target": "unknown"})
    assert device.additional_measurements == before
    assert payload["arguments"] == [
        {"id": device.serial_number, "mlime": 37, "msaltrange": False}
    ]


@pytest.mark.parametrize(
    ("key", "name", "raw", "value"),
    [
        ("installedOn", "installed_on", "2025-08-29", date(2025, 8, 29)),
        ("estatus", "device_status_code", 0, 0),
        ("calcRegMo1", "calculated_regeneration_time", "18:00", "18:00"),
    ],
)
def test_missing_detail_does_not_report(
    device: Device,
    key: str,
    name: str,
    raw: str | int,
    value: date | str | int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not report cached details as newly observed, even across repeated polls."""
    coordinator = Mock(
        data=device, last_update_success=True, parameter_update_previous_data=None
    )
    description = next(desc for desc in SENSORS if desc.key == name)
    entity = GruenbeckCloudSensorEntity(coordinator, description)
    write = Mock()
    monkeypatch.setattr(entity, "async_write_ha_state", write)

    def publish(payload: dict[str, object]) -> None:
        coordinator.data = coordinator.data.update_from_dict(payload)
        entity._handle_coordinator_update()

    def assert_value(expected: date | str | int | None) -> None:
        assert entity.native_value == expected

    publish({key: raw})
    assert_value(value)
    write.assert_called_once()
    write.reset_mock()
    publish({})
    publish({})
    assert_value(value)
    write.assert_not_called()
    publish({key: raw})
    write.assert_called_once()
    write.reset_mock()
    publish({})
    coordinator.last_update_success = False
    entity._handle_coordinator_update()
    write.assert_called_once()
    write.reset_mock()
    coordinator.last_update_success = True
    entity._handle_coordinator_update()
    write.assert_called_once()
    write.reset_mock()
    publish({key: None})
    assert_value(None)
    write.assert_called_once()
