"""Regression contracts for the unified device model and partial decoding."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from unittest.mock import AsyncMock, Mock

from marshmallow import ValidationError
import pytest

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.exceptions import (
    ParameterWriteError,
    ResponseError,
)
from custom_components.gruenbeck_cloud.api.models import (
    DailyUsageEntry,
    Device,
    DeviceError,
    DeviceParameters,
    DeviceRealtimeInfo,
)


@pytest.fixture(params=sorted({*DEVICE_SERIES.values(), "softliQ.ME"}))
def device(request: pytest.FixtureRequest) -> Device:
    """Create an independent synthetic device with all cached data sources."""
    device = Device(
        type=121,
        has_error=True,
        id="test-device",
        series=request.param,
        serial_number="test-serial",
        name="Test device",
        register=False,
        water=[DailyUsageEntry(123, date(2026, 1, 1))],
        salt=[DailyUsageEntry(0, date(2026, 1, 1))],
        errors=[
            DeviceError(
                is_resolved=False,
                message="Synthetic alert",
                description="Synthetic description",
                type="warning",
                error_code=7,
                date=datetime(2026, 1, 1, tzinfo=UTC),
            )
        ],
        parameters=DeviceParameters(
            raw_water_hardness=20,
            soft_water_hardness=7,
            regeneration_time_monday_1=time(6, 30),
        ),
        realtime=DeviceRealtimeInfo(
            current_flow_rate=1.5, last_regeneration_exchanger=time(10, 20)
        ),
    )
    device = device.update_from_dict(
        {
            "startup": "2025-08-29",
            "startUp": "2025.08.29",
            "timeZone": "+0100",
            "regMo1": "2026-01-02T06:30:00",
            "nextRegeneration": "2026-01-02T06:30:00",
            "installedOn": "2025-08-29",
        }
    )
    device.update_from_http_response({"mlime": 37})
    return device


def test_partial_detail_skips_cached_decoders(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep typed history and alarms without serializing them or re-decoding them."""
    for model in (
        Device,
        DeviceParameters,
        DeviceRealtimeInfo,
        DailyUsageEntry,
        DeviceError,
    ):
        monkeypatch.setattr(model, "to_dict", Mock(side_effect=AssertionError))
    monkeypatch.setattr(DailyUsageEntry, "schema", Mock(side_effect=AssertionError))
    monkeypatch.setattr(DeviceError, "schema", Mock(side_effect=AssertionError))
    payload = {"name": "New name", "unknownField": 123}
    result = device.update_from_dict(payload)
    assert result is not device
    assert result.name == "New name"
    assert device.name == "Test device"
    assert result.water is device.water
    assert result.salt is device.salt
    assert result.errors is device.errors
    assert result.parameters is device.parameters
    assert result.realtime is device.realtime
    assert result.logger is device.logger
    assert result.startup == date(2025, 8, 29)
    assert result.time_zone == timezone(timedelta(hours=1))
    assert result.scheduled_regeneration == datetime(
        2026, 1, 2, 6, 30, tzinfo=timezone(timedelta(hours=1))
    )
    assert result.additional_measurements.installed_on == date(2025, 8, 29)
    assert result.additional_measurements.lime_retained == 37
    assert payload == {"name": "New name", "unknownField": 123}


def test_explicit_detail_values_replace_only_present_fields(device: Device) -> None:
    """An explicitly empty list or null is not treated as an omitted field."""
    result = device.update_from_dict(
        {"water": [{"date": "2026-01-03", "value": 42}], "salt": [], "errors": None}
    )
    assert result.water == [DailyUsageEntry(42, date(2026, 1, 3))]
    assert result.salt == []
    assert result.errors is None
    assert device.water == [DailyUsageEntry(123, date(2026, 1, 1))]
    assert device.salt == [DailyUsageEntry(0, date(2026, 1, 1))]
    assert device.errors is not None
    assert result.update_from_dict({"water": None}).water is None


def test_nested_delta_and_snapshot_isolation(device: Device) -> None:
    """Partial nested data uses the existing typed fields without modifying the input."""
    payload = {"realtime": {"mflow1": 0}, "parameters": {"psetsoft": None}}
    result = device.update_from_dict(payload)
    assert result.realtime.current_flow_rate == 0
    assert result.realtime.last_regeneration_exchanger == time(10, 20)
    assert result.parameters.raw_water_hardness == 20
    assert result.parameters.soft_water_hardness is None
    assert result.parameters.regeneration_time_monday_1 == time(6, 30)
    assert device.realtime.current_flow_rate == 1.5
    assert device.parameters.soft_water_hardness == 7
    assert payload == {"realtime": {"mflow1": 0}, "parameters": {"psetsoft": None}}


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"water": [{"date": "invalid", "value": 1}]}, ValidationError),
        ({"startUp": "invalid"}, ValueError),
        ({"realtime": None}, ResponseError),
        ({"parameters": []}, ResponseError),
    ],
)
def test_invalid_detail_is_atomic(
    device: Device, payload: dict[str, object], error: type[Exception]
) -> None:
    """Malformed detail responses do not destroy any previously decoded data."""
    before = (
        device.water,
        device.salt,
        device.errors,
        device.realtime,
        device.parameters,
    )
    with pytest.raises(error):
        device.update_from_dict({"name": "Changed", **payload})
    assert device.name == "Test device"
    assert (
        device.water,
        device.salt,
        device.errors,
        device.realtime,
        device.parameters,
    ) == before


def test_runtime_state_not_accepted_from_cloud(device: Device) -> None:
    """Keep capture state local, including when a payload mimics internal keys."""
    payload = {
        "additionalMeasurements": {"limeRetained": 99},
        "httpRefreshSample": {"mlime": 99},
        "httpRefreshSampleDate": "2026-12-20",
        "http_update_sample_date": "2026-12-20",
        "websocket_sample": {"mlime": 99},
    }
    result = device.update_from_dict(payload)
    assert result.additional_measurements.lime_retained == 37
    assert result.http_refresh_sample is None
    assert result.http_refresh_sample_date is None
    assert result.http_update_sample_date is None
    assert result.websocket_sample is None
    encoded = result.to_dict()  # type: ignore[attr-defined]
    assert (
        not {
            "additionalMeasurements",
            "httpRefreshSample",
            "httpRefreshSampleDate",
            "httpUpdateSampleDate",
            "websocketSample",
        }
        & encoded.keys()
    )


def _frame(*arguments: dict[str, object]) -> dict[str, object]:
    """Build a synthetic accepted SignalR frame."""
    return {
        "type": API_WS_RESPONSE_TYPE_DATA,
        "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
        "arguments": list(arguments),
    }


def test_realtime_deltas_and_source_isolation(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retain omitted typed values and separate the two current-poll captures."""
    monkeypatch.setattr(DeviceRealtimeInfo, "to_dict", Mock(side_effect=AssertionError))
    device.http_refresh_sample = {}
    device.websocket_sample = {}
    device.update_from_http_response(
        {"mflowmax": 2.32, "mflow1": 0, "msaltrange": False}
    )
    device.update_from_ws_response(
        _frame({"id": device.serial_number, "mflowmax": 3.2, "mlime": 42})
    )
    assert device.realtime.current_flow_rate == 0
    assert device.realtime.last_regeneration_exchanger == time(10, 20)
    assert device.realtime.salt_range is None
    assert device.additional_measurements.salt_range_flag is False
    assert device.additional_measurements.lime_retained == 42
    assert device.http_refresh_sample == {"mflowmax": 2.32}
    assert device.websocket_sample == {"mflowmax": 3.2}
    device.update_from_http_response(
        {"id": "other-device", "mflow1": 99, "mflowmax": 99}
    )
    assert device.realtime.current_flow_rate == 0
    assert device.http_refresh_sample == {"mflowmax": 2.32}
    updated = device.update_from_ws_response(
        _frame({"id": device.serial_number, "mflow1": None})
    )
    assert updated.realtime.current_flow_rate is None
    assert updated.realtime.last_regeneration_exchanger == time(10, 20)


@pytest.mark.parametrize(
    ("invalid_message", "error"),
    [
        ({"id": "other-device"}, ResponseError),
        ({"id": "test-serial", "mflow1": "invalid"}, ValueError),
    ],
)
def test_invalid_multimessage_frame_is_atomic(
    device: Device, invalid_message: dict[str, object], error: type[Exception]
) -> None:
    """Do not publish the first delta if another delta in the frame is rejected."""
    device.websocket_sample = {}
    previous_realtime = device.realtime
    previous_extras = device.additional_measurements
    with pytest.raises(error):
        device.update_from_ws_response(
            _frame(
                {"id": device.serial_number, "mflowmax": 42, "mlime": 99},
                invalid_message,
            )
        )
    assert device.realtime is previous_realtime
    assert device.additional_measurements is previous_extras
    assert device.websocket_sample == {}


@pytest.mark.asyncio
async def test_parameter_read_and_partial_write(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retain omitted confirmed settings on writes but keep full-read semantics."""
    api = PyGruenbeckCloud("test-user", "test-password")
    await api.set_device(device, init=False)
    request = AsyncMock(
        side_effect=[
            {"prawhard": 20, "psetsoft": 7, "pinspect": 180, "phdist": 24},
            {"psetsoft": 8, "pinspect": None},
            {"prawhard": 21},
            {"psetsoft": 8},
        ]
    )
    monkeypatch.setattr(
        api, "_get_web_access_token", AsyncMock(return_value="test-token")
    )
    monkeypatch.setattr(api, "_http_request", request)
    await api.get_device_infos_parameters()
    before = device.parameters
    first_write = await api.update_device_infos_parameters({"soft_water_hardness": 8})
    assert before.soft_water_hardness == 7
    assert first_write.parameters.raw_water_hardness == 20
    assert first_write.parameters.soft_water_hardness == 8
    assert first_write.additional_measurements.inspection_parameter is None
    assert first_write.additional_measurements.hygiene_interval_parameter == 24
    second_write = await api.update_device_infos_parameters({"raw_water_hardness": 21})
    assert second_write.parameters.raw_water_hardness == 21
    assert second_write.parameters.soft_water_hardness == 8
    full_read = await api.get_device_infos_parameters()
    assert full_read.parameters.raw_water_hardness is None
    assert full_read.additional_measurements.hygiene_interval_parameter is None
    with pytest.raises(ParameterWriteError):
        await api.update_device_infos_parameters({"raw_water_hardness": 22})
    assert request.await_count == 4
    assert device.water == [DailyUsageEntry(123, date(2026, 1, 1))]
    assert device.salt == [DailyUsageEntry(0, date(2026, 1, 1))]


def test_poll_capture_does_not_leak_between_devices_or_detail_polls(
    device: Device,
) -> None:
    """Keep transient samples instance-local and start each detail poll without them."""
    other = Device(
        121, False, "other-device", device.series, "other-serial", "Other", False
    )
    device.http_refresh_sample = {}
    device.websocket_sample = {}
    device.update_from_http_response({"maverage": 42})
    updated = device.update_from_dict({"name": "Changed"})
    assert device.http_refresh_sample == {"maverage": 42}
    assert device.websocket_sample == {}
    assert updated.http_refresh_sample is None
    assert updated.websocket_sample is None
    assert other.http_refresh_sample is None
    assert other.websocket_sample is None
    assert other.additional_measurements.lime_retained is None
