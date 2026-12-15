"""Regression coverage for additional fields in the shared device model."""
from datetime import date

import pytest

from custom_components.gruenbeck_cloud.api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.extra_measurements import (
    ExtendedDevice,
    ExtraMeasurements,
    extra_measurements,
)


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
def device(request: pytest.FixtureRequest) -> ExtendedDevice:
    """Create a plain library device then wrap it for every known series."""
    plain = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=request.param,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    assert extra_measurements(plain) == ExtraMeasurements()
    return ExtendedDevice.wrap(plain)


def test_http_refresh(device: ExtendedDevice) -> None:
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


def test_device_details_preserve_extras(device: ExtendedDevice) -> None:
    """Library replacement must keep measurements and decode installedOn."""
    device.update_from_http_response({"mlime": 37})
    updated = device.update_from_dict({"installedOn": "2025-08-29T16:13:50.1865038"})
    assert isinstance(updated, ExtendedDevice)
    assert updated.additional_measurements.lime_retained == 37
    assert updated.additional_measurements.installed_on == date(2025, 8, 29)
    assert ExtendedDevice.wrap(updated) is updated
    invalid = updated.update_from_dict({"installedOn": "invalid"})
    assert invalid.additional_measurements.installed_on is None


def test_websocket_preserves_flags(device: ExtendedDevice) -> None:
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
