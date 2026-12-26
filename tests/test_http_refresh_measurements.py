"""Preserve refresh samples and their reporting semantics."""
import asyncio
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from zoneinfo import ZoneInfo

from custom_components.gruenbeck_cloud import coordinator as cloud, realtime
from custom_components.gruenbeck_cloud.api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.sensor import SENSORS, GruenbeckCloudSensorEntity
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory, UnitOfMass, UnitOfTime, UnitOfVolume

_RAW = {
    "hwaterusage0": 89,
    "hlime0": 32,
    "hsaltusage0": 0,
    "maverage": 316,
    "mstddev": 52,
    "minspect": 37,
    "mcountregservice": 0,
    "mregpercent1": 100,
}
_REFRESH = {
    **_RAW,
    "mhardsoftw": 5.0,
    "mflowmax": 2.32,
    "mendreg1": "10:20",
    "mendreg2": "00:00",
    "mcountwater2": 0,
    "mflowmax1reg2": 0.0,
    "mflowmax2reg1": 0.0,
    "mlifeadsorb": 0,
    "mrescapa1": 1178.0,
    "isncu": "private",
    "iothub-enqueuedtime": "0001-01-01T00:00:00",
}


@pytest.fixture(params=sorted(DEVICE_SERIES.values()))
def device(request: pytest.FixtureRequest) -> Device:
    """Exercise the shared model on each supported series."""
    return Device(
        type=121,
        has_error=False,
        id="test-device",
        series=request.param,
        serial_number="test-serial",
        name="test",
        register=False,
    )


def _assert_capture_cleared(device: Device) -> None:
    """Check the post-session state without retaining earlier type narrowing."""
    assert device.http_refresh_sample is None
    assert device.http_refresh_sample_date is None
    assert device.http_update_sample_date is None
    assert device.websocket_sample is None


@pytest.mark.asyncio
async def test_same_poll_refresh_sample(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep current exclusive fields and prefer the later HTTP update."""
    api = Mock(
        device=device,
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
        off=AsyncMock(),
        leave_sd=AsyncMock(),
        connect=AsyncMock(),
        _get_device_infos_request=AsyncMock(return_value={"mrescapa1": 1177.0}),
    )
    # The upstream library merges refresh into its previous realtime model.
    # Capture the actual response instead, and don't copy that merged cache.
    device.realtime = cloud._realtime_from_update({"mflow1": 4, "mflowmax": 9})
    payload = _REFRESH.copy()

    def populated_refresh() -> bool:
        device.update_from_http_response(payload)
        return True

    api.refresh_sd.side_effect = populated_refresh
    monkeypatch.setattr(realtime, "sleep", AsyncMock())
    session = realtime.HttpRealtimeSession(api)

    async def read_update() -> None:
        assert device.http_refresh_sample is not None
        assert set(device.http_refresh_sample) == set(_REFRESH) - {
            "mrescapa1",
            "isncu",
            "iothub-enqueuedtime",
        }
        device.realtime = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)

    assert await session.refresh(read_update)
    _assert_capture_cleared(device)
    initial_realtime = device.realtime
    assert initial_realtime.remaining_capacity_volume == 1177.0
    assert initial_realtime.current_flow_rate is None
    assert initial_realtime.actual_value_soft_water_hardness == 5
    assert initial_realtime.flow_rate_peak_value == 2.32
    assert initial_realtime.last_regeneration_exchanger == time(10, 20)
    assert initial_realtime.last_regeneration_exchanger_2 == time(0, 0)
    assert initial_realtime.soft_water_quantity_2 == 0
    assert initial_realtime.exchanger_peak_value == 0
    assert initial_realtime.exchanger_peak_value_2 == 0
    assert initial_realtime.exhausted_percentage == 0
    for key, value in _RAW.items():
        assert getattr(device.additional_measurements, f"refresh_{key}") == value
    assert payload == _REFRESH
    api._get_device_infos_request.assert_awaited_once_with(device, "update")
    api.connect.assert_not_awaited()

    # An empty refresh is not evidence that the earlier sample is still current.
    def empty_refresh() -> bool:
        device.update_from_http_response({})
        return False

    api.refresh_sd.side_effect = empty_refresh

    async def read_empty() -> None:
        assert device.http_refresh_sample == {}
        device.realtime = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)

    assert await session.refresh(read_empty)
    _assert_capture_cleared(device)
    assert device.realtime.flow_rate_peak_value is None
    assert device.realtime.last_regeneration_exchanger is None
    for key, value in _RAW.items():
        expected = None if key in {"mcountregservice", "mregpercent1"} else value
        assert getattr(device.additional_measurements, f"refresh_{key}") == expected
    assert api._get_device_infos_request.await_count == 2


@pytest.mark.asyncio
async def test_update_presence_wins(device: Device) -> None:
    """Explicit null/invalid values do not fall back to earlier refresh values."""
    device.http_refresh_sample = {
        "mflowmax": 2.32,
        "mhardsoftw": 5,
        "mcountwater2": 0,
        "hwaterusage0": 89,
        "maverage": 316,
    }
    device.http_refresh_sample_date = cloud.dt_util.now().date()
    update = {
        "mflowmax": None,
        "mhardsoftw": True,
        "hwaterusage0": 91,
        "maverage": "invalid",
    }
    api = Mock(_get_device_infos_request=AsyncMock(return_value=update))
    result = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)
    assert result.flow_rate_peak_value is None
    assert result.actual_value_soft_water_hardness is None
    assert result.soft_water_quantity_2 == 0
    assert device.additional_measurements.refresh_hwaterusage0 == 91
    assert device.additional_measurements.refresh_maverage is None
    assert "mcountwater2" not in update


@pytest.mark.parametrize(
    "value", [None, True, False, "89", [], float("nan"), float("inf")]
)
def test_invalid_raw_values(device: Device, value: object) -> None:
    """Reject nonnumeric and nonfinite raw values without coercion."""
    extras = device.additional_measurements.with_refresh_raw({"hwaterusage0": value})
    assert extras.refresh_hwaterusage0 is None


@pytest.mark.asyncio
async def test_unavailable_update_preserves_refresh(device: Device) -> None:
    """Keep actual refresh data even if the subsequent update is unavailable."""
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        _RAW
    )
    device.http_refresh_sample = _REFRESH.copy()
    device.http_refresh_sample_date = cloud.dt_util.now().date()
    api = Mock(get_http_realtime=AsyncMock(side_effect=TimeoutError))
    await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(Mock(api=api), device)
    assert device.realtime.flow_rate_peak_value is None
    assert device.additional_measurements.refresh_hwaterusage0 == 89
    assert device.additional_measurements.refresh_maverage == 316
    assert not device.additional_measurements.refresh_unchanged_fields


@pytest.mark.asyncio
async def test_unavailable_update_without_refresh(device: Device) -> None:
    """A recoverable HTTP failure does not report a retained reading again."""
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        _RAW, sample_date=cloud.dt_util.now().date()
    )
    device.http_refresh_sample = {}
    api = Mock(get_http_realtime=AsyncMock(side_effect=TimeoutError))
    await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(Mock(api=api), device)
    assert device.additional_measurements.refresh_maverage == 316
    assert "refresh_maverage" in device.additional_measurements.refresh_unchanged_fields
    assert device.additional_measurements.refresh_mregpercent1 is None


@pytest.mark.asyncio
async def test_outside_http_session(device: Device) -> None:
    """Do not capture refresh data or supplement the existing WS fallback."""
    device.update_from_http_response(_REFRESH)
    assert device.http_refresh_sample is None
    api = Mock(_get_device_infos_request=AsyncMock(return_value={}))
    result = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)
    assert result.flow_rate_peak_value is None
    assert device.additional_measurements.refresh_hwaterusage0 is None


@pytest.mark.asyncio
async def test_first_refresh_failure_clears_capture(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reset an old capture before a session and clear it after the read."""
    device.http_refresh_sample = {"hwaterusage0": 89}
    device.http_refresh_sample_date = date(2026, 12, 19)
    device.http_update_sample_date = date(2026, 12, 19)
    monkeypatch.setattr(realtime, "sleep", AsyncMock())
    api = Mock(
        device=device,
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(side_effect=TimeoutError),
        off=AsyncMock(),
        leave_sd=AsyncMock(),
    )

    async def read_update() -> None:
        assert device.http_refresh_sample == {}
        assert device.http_refresh_sample_date is None
        assert device.http_update_sample_date is None

    session = realtime.HttpRealtimeSession(api)
    assert not await session.refresh(read_update)
    _assert_capture_cleared(device)
    api.refresh_sd.assert_awaited_once()
    api.enter_sd.assert_not_awaited()
    api.off.assert_not_awaited()
    api.leave_sd.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_session_clears_capture(device: Device) -> None:
    """Never retain the in-flight response when the poll is cancelled."""
    api = Mock(
        device=device,
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(side_effect=asyncio.CancelledError),
        off=AsyncMock(),
        leave_sd=AsyncMock(),
    )
    read_update = AsyncMock()
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(asyncio.CancelledError):
        await session.refresh(read_update)
    _assert_capture_cleared(device)
    api.enter_sd.assert_not_awaited()
    api.off.assert_not_awaited()
    api.leave_sd.assert_not_awaited()
    read_update.assert_not_awaited()


def test_other_device_payload_not_captured(device: Device) -> None:
    """Do not use a response with an explicitly mismatched device ID."""
    device.http_refresh_sample = {}
    device.update_from_http_response({"id": "other-device", "hwaterusage0": 89})
    assert device.http_refresh_sample == {}


def test_numeric_raw_values_are_not_reinterpreted(device: Device) -> None:
    """Keep zero and finite signed values without guessing their units or meaning."""
    extras = device.additional_measurements.with_refresh_raw(
        {"hwaterusage0": 0, "minspect": -1, "maverage": 2.5}
    )
    assert extras.refresh_hwaterusage0 == 0
    assert extras.refresh_minspect == -1
    assert extras.refresh_maverage == 2.5


def test_refresh_sensor_descriptions(device: Device) -> None:
    """Assign units only to interpreted refresh fields."""
    descriptions = {desc.key: desc for desc in SENSORS}
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        _RAW
    )
    for key, value in _RAW.items():
        desc = descriptions[f"refresh_{key}"]
        assert desc.value_fn(device) == value
        assert desc.entity_registry_enabled_default == (
            key not in {"mcountregservice", "mregpercent1"}
        )
        assert desc.entity_category == EntityCategory.DIAGNOSTIC
        assert desc.translation_key == desc.key
        if key == "hwaterusage0":
            assert desc.native_unit_of_measurement == UnitOfVolume.LITERS
            assert desc.device_class == SensorDeviceClass.WATER
        elif key in {"maverage", "mstddev"}:
            assert desc.native_unit_of_measurement == UnitOfVolume.LITERS
            assert desc.suggested_unit_of_measurement == UnitOfVolume.LITERS
            assert desc.device_class == SensorDeviceClass.VOLUME
        elif key == "minspect":
            assert desc.native_unit_of_measurement == UnitOfTime.DAYS
            assert desc.device_class == SensorDeviceClass.DURATION
        elif key in {"hlime0", "hsaltusage0"}:
            assert desc.native_unit_of_measurement == UnitOfMass.GRAMS
            assert desc.device_class == SensorDeviceClass.WEIGHT
        else:
            assert desc.native_unit_of_measurement is None
            assert desc.device_class is None
        assert desc.state_class is None


@pytest.mark.parametrize(
    "resource", ["strings.json", "translations/en.json", "translations/de.json"]
)
def test_refresh_sensor_translations(resource: str) -> None:
    """Provide names for every diagnostic sensor in supported languages."""
    root = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"
    data = json.loads((root / resource).read_text(encoding="utf-8"))
    entities = data["entity"]["sensor"]
    german = resource == "translations/de.json"
    assert entities["refresh_hwaterusage0"]["name"] == (
        "Heute enthärtetes Wasser vor Verschneidung"
        if german
        else "Water softened today before blending"
    )
    assert entities["refresh_hlime0"]["name"] == (
        "Heute entfernter Kalk" if german else "Lime removed today"
    )
    assert entities["refresh_hsaltusage0"]["name"] == (
        "Salzverbrauch heute (Echtzeit)"
        if german
        else "Salt consumption today (realtime)"
    )
    assert entities["refresh_minspect"]["name"] == (
        "Tage bis zur Inspektion" if german else "Days until inspection"
    )
    assert entities["refresh_maverage"]["name"] == (
        "Wochentagsbezogener Wasserverbrauch (Mittelwert)"
        if german
        else "Weekday water consumption (mean)"
    )
    assert entities["refresh_mstddev"]["name"] == (
        "Wochentagsbezogener Wasserverbrauch (Standardabweichung)"
        if german
        else "Weekday water consumption (standard deviation)"
    )
    for key in _RAW.keys() - {
        "hwaterusage0",
        "hlime0",
        "hsaltusage0",
        "minspect",
        "maverage",
        "mstddev",
    }:
        assert key in entities[f"refresh_{key}"]["name"]


def test_salt_and_inspection_refresh(device: Device) -> None:
    """Keep inspection independent of maintenance and reject negative consumption."""
    sample = device.additional_measurements.with_refresh_raw(
        {"hsaltusage0": 231, "minspect": 34}
    )
    assert sample.refresh_hsaltusage0 == 231
    assert sample.refresh_minspect == 34
    updated = sample.with_refresh_raw({"hsaltusage0": -1, "mmaint": 34})
    assert updated.refresh_hsaltusage0 is None
    assert updated.refresh_minspect is None


def test_second_refresh_precedence(device: Device) -> None:
    """Keep missing fields, accept zero, and suppress explicitly invalid fields."""
    device.http_refresh_sample = {}
    device.update_from_http_response(_RAW.copy())
    device.update_from_http_response({})
    assert device.http_refresh_sample == _RAW
    device.update_from_http_response({"hwaterusage0": 0, "hlime0": None})
    assert device.http_refresh_sample == {
        **_RAW,
        "hlime0": None,
        "hwaterusage0": 0,
    }


@pytest.mark.parametrize(
    ("water", "lime", "expected"),
    [
        (327, 118, (327, 118)),
        (0, 0, (0, 0)),
        (-1, 0, (None, 0)),
        (1.5, -1, (1.5, None)),
        (True, "118", (None, None)),
        (None, float("nan"), (None, None)),
    ],
)
def test_daily_refresh_values(
    device: Device,
    water: object,
    lime: object,
    expected: tuple[float | None, float | None],
) -> None:
    """Keep cloud values in litres and grams and clear absent daily readings."""
    sample = device.additional_measurements.with_refresh_raw(
        {"hwaterusage0": water, "hlime0": lime}
    )
    assert (sample.refresh_hwaterusage0, sample.refresh_hlime0) == expected
    empty = sample.with_refresh_raw({})
    assert empty.refresh_hwaterusage0 is None
    assert empty.refresh_hlime0 is None


def _websocket_coordinator(update: object) -> Mock:
    """Run the actual fallback decoder against a simulated HTTP transport."""
    api = Mock(_get_device_infos_request=AsyncMock(return_value=update))
    coordinator = Mock(api=api, _realtime_session=Mock(refresh=AsyncMock()))

    async def read(device: Device) -> object:
        return await cloud._GruenbeckCloudApi.get_http_realtime(api, device)

    async def fallback(device: Device) -> None:
        await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(
            coordinator, device
        )

    api.get_http_realtime = read
    coordinator._refresh_http_realtime = fallback
    return coordinator


@pytest.mark.asyncio
async def test_websocket_refresh_fallback(device: Device) -> None:
    """Reproduce the empty first response and populated second response."""
    coordinator = _websocket_coordinator({"mrescapa1": 439.0})
    poll = cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime
    refresh = coordinator._realtime_session.refresh

    async def sample() -> bool:
        device.update_from_http_response({})
        device.update_from_http_response(
            {**_REFRESH, "hwaterusage0": 341, "hlime0": 121}
        )
        return False

    refresh.side_effect = sample
    assert not await poll(coordinator, device)
    coordinator.api._get_device_infos_request.assert_awaited_once_with(device, "update")
    assert device.realtime.remaining_capacity_volume == 439
    assert device.realtime.flow_rate_peak_value == 2.32
    assert device.realtime.actual_value_soft_water_hardness == 5
    assert device.realtime.last_regeneration_exchanger == time(10, 20)
    assert device.realtime.last_regeneration_exchanger_2 == time(0, 0)
    assert device.realtime.soft_water_quantity_2 == 0
    assert device.realtime.exchanger_peak_value == 0
    assert device.realtime.exchanger_peak_value_2 == 0
    assert device.realtime.exhausted_percentage == 0
    expected = {**_RAW, "hwaterusage0": 341, "hlime0": 121}
    for key, value in expected.items():
        assert getattr(device.additional_measurements, f"refresh_{key}") == value
    _assert_capture_cleared(device)

    refresh.side_effect = None
    refresh.return_value = False
    assert not await poll(coordinator, device)
    for name in cloud._REFRESH_ATTRIBUTES:
        assert getattr(device.realtime, name) is None
    for key, value in expected.items():
        retained = None if key in {"mcountregservice", "mregpercent1"} else value
        assert getattr(device.additional_measurements, f"refresh_{key}") == retained
    _assert_capture_cleared(device)


@pytest.mark.asyncio
async def test_websocket_push_priority(device: Device) -> None:
    """A partial push wins even when another HTTP refresh follows it."""
    coordinator = _websocket_coordinator({})

    async def sample() -> bool:
        device.update_from_http_response({"hlime0": 121, "maverage": 281})
        device.update_from_ws_response(
            {
                "type": API_WS_RESPONSE_TYPE_DATA,
                "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
                "arguments": [
                    {
                        "id": device.serial_number,
                        "type": "Current",
                        "mflowmax": 3.5,
                        "hwaterusage0": 0,
                        "mflow1": 2.0,
                    }
                ],
            }
        )
        device.update_from_http_response(
            {"mflowmax": 1.0, "hwaterusage0": 341, "maverage": 282}
        )
        return True

    coordinator._realtime_session.refresh.side_effect = sample
    assert await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
        coordinator, device
    )
    coordinator.api._get_device_infos_request.assert_not_awaited()
    first_realtime = device.realtime
    first_extras = device.additional_measurements
    assert first_realtime.current_flow_rate == 2.0
    assert first_realtime.flow_rate_peak_value == 3.5
    assert first_extras.refresh_hwaterusage0 == 0
    assert first_extras.refresh_hlime0 == 121
    assert first_extras.refresh_maverage == 282
    _assert_capture_cleared(device)

    async def partial() -> bool:
        device.update_from_ws_response(
            {
                "type": API_WS_RESPONSE_TYPE_DATA,
                "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
                "arguments": [
                    {"id": device.serial_number, "type": "Current", "mflow1": 0}
                ],
            }
        )
        return True

    coordinator._realtime_session.refresh.side_effect = partial
    assert await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
        coordinator, device
    )
    coordinator.api._get_device_infos_request.assert_not_awaited()
    assert device.realtime.current_flow_rate == 0
    assert device.realtime.flow_rate_peak_value is None
    assert device.additional_measurements.refresh_hwaterusage0 == 0
    assert device.additional_measurements.refresh_hlime0 == 121
    _assert_capture_cleared(device)


@pytest.mark.asyncio
async def test_websocket_explicit_update_values(device: Device) -> None:
    """Never revive a value rejected by the fallback decoder."""
    coordinator = _websocket_coordinator(
        {"mflowmax": None, "hlime0": "invalid", "hwaterusage0": 0}
    )

    async def sample() -> bool:
        device.update_from_http_response(_REFRESH.copy())
        return False

    coordinator._realtime_session.refresh.side_effect = sample
    assert not await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
        coordinator, device
    )
    assert device.realtime.flow_rate_peak_value is None
    assert device.additional_measurements.refresh_hlime0 is None
    assert device.additional_measurements.refresh_hwaterusage0 == 0
    _assert_capture_cleared(device)


@pytest.mark.asyncio
async def test_websocket_failed_update(device: Device) -> None:
    """Keep the current refresh sample if the fallback times out."""
    coordinator = _websocket_coordinator({})
    coordinator.api._get_device_infos_request.side_effect = TimeoutError()

    async def sample() -> bool:
        device.update_from_http_response({"mflowmax": 2.32, "hlime0": 121})
        return False

    coordinator._realtime_session.refresh.side_effect = sample
    assert not await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
        coordinator, device
    )
    assert device.realtime.flow_rate_peak_value == 2.32
    assert device.additional_measurements.refresh_hlime0 == 121
    _assert_capture_cleared(device)


@pytest.mark.asyncio
async def test_websocket_cancel_clears_samples(device: Device) -> None:
    """Clear both capture buffers when a poll is interrupted."""
    coordinator = _websocket_coordinator({})

    async def cancel() -> None:
        device.update_from_http_response({"hwaterusage0": 341})
        raise asyncio.CancelledError

    coordinator._realtime_session.refresh.side_effect = cancel
    with pytest.raises(asyncio.CancelledError):
        await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
            coordinator, device
        )
    coordinator.api._get_device_infos_request.assert_not_awaited()
    _assert_capture_cleared(device)


@pytest.mark.parametrize(
    "key",
    ["maverage", "mstddev", "minspect", "hwaterusage0", "hlime0", "hsaltusage0"],
)
def test_missing_refresh_does_not_report(
    key: str, device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only received readings (including repeated values) update reporting time."""
    today = date(2026, 12, 20)
    name = f"refresh_{key}"
    coordinator = Mock(
        data=device, last_update_success=True, parameter_update_previous_data=None
    )
    description = next(desc for desc in SENSORS if desc.key == name)
    entity = GruenbeckCloudSensorEntity(coordinator, description)
    write = Mock()
    monkeypatch.setattr(entity, "async_write_ha_state", write)

    def publish(payload: dict, day: date = today) -> None:
        device.additional_measurements = (
            device.additional_measurements.with_refresh_raw(payload, sample_date=day)
        )
        entity._handle_coordinator_update()

    def assert_value(expected: int | None) -> None:
        assert entity.native_value == expected

    publish({key: 42})
    assert_value(42)
    write.assert_called_once()
    write.reset_mock()
    publish({})
    publish({})
    assert_value(42)
    write.assert_not_called()
    publish({key: 42})
    write.assert_called_once()
    write.reset_mock()
    publish({key: 0})
    assert_value(0)
    write.assert_called_once()
    write.reset_mock()
    publish({}, today + timedelta(days=1))
    if key in {"hwaterusage0", "hlime0", "hsaltusage0"}:
        assert_value(None)
        write.assert_called_once()
    else:
        assert_value(0)
        write.assert_not_called()

    write.reset_mock()
    publish({key: None})
    assert_value(None)
    write.assert_called_once()


def test_missing_refresh_reports_availability_transition(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not hide connection loss or recovery while a reading is cached."""
    today = date(2026, 12, 20)
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        {"maverage": 42}, sample_date=today
    ).with_refresh_raw({}, sample_date=today)
    coordinator = Mock(
        data=device, last_update_success=True, parameter_update_previous_data=None
    )
    description = next(desc for desc in SENSORS if desc.key == "refresh_maverage")
    entity = GruenbeckCloudSensorEntity(coordinator, description)
    write = Mock()
    monkeypatch.setattr(entity, "async_write_ha_state", write)
    entity._handle_coordinator_update()
    write.assert_not_called()
    coordinator.last_update_success = False
    entity._handle_coordinator_update()
    write.assert_called_once()
    write.reset_mock()
    coordinator.last_update_success = True
    entity._handle_coordinator_update()
    write.assert_called_once()


@pytest.mark.asyncio
async def test_empty_update_retains_last_observed_sample(
    device: Device,
) -> None:
    """An empty HTTP response does not imply a newly observed sample."""
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        {"maverage": 42}, sample_date=cloud.dt_util.now().date()
    )
    device.http_refresh_sample = {}
    api = Mock(_get_device_infos_request=AsyncMock(return_value=""))
    await cloud._GruenbeckCloudApi.get_http_realtime(api, device)
    assert device.additional_measurements.refresh_maverage == 42
    assert "refresh_maverage" in device.additional_measurements.refresh_unchanged_fields


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("refresh_responses", "average", "retained"),
    [
        ([{"maverage": 352, "hwaterusage0": 89}], 352, False),
        ([{}, {"maverage": 352, "hwaterusage0": 89}], 352, False),
        (["", {}, {"maverage": 352, "hwaterusage0": 89}], 352, False),
        (["", {}, {}], 316, True),
    ],
)
async def test_http_request_builder_preserves_refresh_cycle(
    device: Device,
    monkeypatch: pytest.MonkeyPatch,
    refresh_responses: list[dict[str, int] | str],
    average: int,
    retained: bool,
) -> None:
    """Exercise the real request builder, refresh decision and sample retention."""
    api = cloud._GruenbeckCloudApi("synthetic-user", "synthetic-password")
    await api.set_device(device, init=False)
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        {"maverage": 316}, sample_date=cloud.dt_util.now().date()
    )
    monkeypatch.setattr(
        api, "_get_web_access_token", AsyncMock(return_value="synthetic-token")
    )
    timeline: list[tuple[str, str | float]] = []
    update_data = {"mrescapa1": 1177, "hwaterusage0": 0}
    responses = iter([*refresh_responses, update_data, {}])
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(realtime, "monotonic", clock)

    async def request(**kwargs: Any) -> dict[str, int] | str:
        timeline.append(("request", kwargs["url"].path))
        return next(responses)

    async def delay(seconds: float) -> None:
        timeline.append(("wait", seconds))
        clock.return_value += seconds

    monkeypatch.setattr(api, "_http_request", request)
    monkeypatch.setattr(realtime, "sleep", delay)

    coordinator = Mock(api=api)

    async def read_update() -> dict[str, Any] | None:
        return await cloud.GruenbeckCloudCoordinator._read_http_update(
            coordinator, device
        )

    def apply_update(data: dict[str, Any] | None) -> None:
        cloud.GruenbeckCloudCoordinator._apply_http_update(coordinator, device, data)

    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(read_update, apply_update)
    refresh_path = f"/api/devices/{device.id}/realtime/refresh"
    update_path = f"/api/devices/{device.id}/update"
    leave_path = f"/api/devices/{device.id}/realtime/leave"
    expected: list[tuple[str, str | float]] = [("request", refresh_path)]
    elapsed = 0
    for wait_seconds in (5, 3)[: len(refresh_responses) - 1]:
        expected.extend([("wait", wait_seconds), ("request", refresh_path)])
        elapsed += wait_seconds
    expected.extend(
        [
            ("wait", 10 - elapsed),
            ("request", update_path),
            ("wait", 1),
            ("request", leave_path),
        ]
    )
    assert timeline == expected
    assert device.realtime.remaining_capacity_volume == 1177
    assert device.additional_measurements.refresh_hwaterusage0 == 0
    assert device.additional_measurements.refresh_maverage == average
    assert (
        "refresh_maverage" in device.additional_measurements.refresh_unchanged_fields
    ) is retained
    _assert_capture_cleared(device)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start_second", "refresh_payloads", "update", "expected", "sample_day"),
    [
        (55, [_REFRESH], {}, (None, None, None), 21),
        (55, [_REFRESH], {"hwaterusage0": 0, "hlime0": 5}, (0, 5, None), 21),
        (55, [_REFRESH], TimeoutError(), (None, None, None), 21),
        (
            55,
            [{}, {"hwaterusage0": 0, "hlime0": 0, "hsaltusage0": 0}],
            {},
            (0, 0, 0),
            21,
        ),
        (
            55,
            [{}, {"hwaterusage0": 0, "hlime0": 0, "hsaltusage0": 0}],
            {"hwaterusage0": None, "hlime0": "invalid"},
            (None, None, 0),
            21,
        ),
        (49, [_REFRESH], {}, (89, 32, 0), 20),
        (49, [_REFRESH], {"hwaterusage0": 5}, (5, 32, 0), 20),
        (49, [_REFRESH], TimeoutError(), (89, 32, 0), 20),
    ],
)
async def test_http_midnight_rollover(
    device: Device,
    monkeypatch: pytest.MonkeyPatch,
    start_second: int,
    refresh_payloads: list[dict[str, Any]],
    update: dict[str, Any] | Exception,
    expected: tuple[int | None, int | None, int | None],
    sample_day: int,
) -> None:
    """Compare local refresh receipt days with the update day, not the leave day."""
    start = datetime(
        2026, 12, 20, 23, 59, start_second, tzinfo=ZoneInfo("Europe/Berlin")
    )
    clock = Mock(return_value=0.0)
    monkeypatch.setattr(realtime, "monotonic", clock)
    monkeypatch.setattr(
        cloud.dt_util, "now", lambda: start + timedelta(seconds=clock())
    )
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        _RAW, sample_date=start.date()
    )
    responses = iter(refresh_payloads)

    def refresh() -> bool:
        payload = next(responses)
        device.update_from_http_response(payload)
        return bool(payload)

    async def delay(seconds: float) -> None:
        clock.return_value += seconds

    api = Mock(
        device=device,
        refresh_sd=AsyncMock(side_effect=refresh),
        read_http_update=AsyncMock(),
        leave_sd=AsyncMock(),
    )
    if isinstance(update, Exception):
        api.read_http_update.side_effect = update
    else:
        api.read_http_update.return_value = update
    monkeypatch.setattr(realtime, "sleep", delay)
    coordinator = Mock(api=api)

    async def read_update() -> dict[str, Any] | None:
        return await cloud.GruenbeckCloudCoordinator._read_http_update(
            coordinator, device
        )

    def apply_update(data: dict[str, Any] | None) -> None:
        # Even when leave crosses midnight, use the update receipt date.
        assert cloud.dt_util.now().date() == date(2026, 12, 21)
        cloud.GruenbeckCloudCoordinator._apply_http_update(coordinator, device, data)

    assert await realtime.HttpRealtimeSession(api).refresh(read_update, apply_update)
    extras = device.additional_measurements
    assert (
        extras.refresh_hwaterusage0,
        extras.refresh_hlime0,
        extras.refresh_hsaltusage0,
    ) == expected
    assert extras.refresh_sample_date == date(2026, 12, sample_day)
    assert extras.refresh_maverage == _RAW["maverage"]
    api.read_http_update.assert_awaited_once_with(device)
    api.leave_sd.assert_awaited_once()
    assert api.refresh_sd.await_count == len(refresh_payloads)
    _assert_capture_cleared(device)


@pytest.mark.parametrize("later_payload", [{}, {"hwaterusage0": 0}, {"hlime0": None}])
def test_partial_refresh_does_not_redate_daily_fields(
    device: Device, monkeypatch: pytest.MonkeyPatch, later_payload: dict[str, Any]
) -> None:
    """A later empty or partial response must not re-date earlier daily readings."""
    start = datetime(2026, 12, 20, 23, 59, 55, tzinfo=ZoneInfo("Europe/Berlin"))
    local_now = Mock(return_value=start)
    monkeypatch.setattr(cloud.dt_util, "now", local_now)
    device.http_refresh_sample = {}
    device.update_from_http_response(_REFRESH)
    local_now.return_value += timedelta(seconds=10)
    device.update_from_http_response(later_payload)
    result = device.http_refresh_for_date(local_now.return_value.date())
    assert result is not None
    assert result.get("maverage") == _RAW["maverage"]
    assert {
        key: result[key]
        for key in ("hwaterusage0", "hlime0", "hsaltusage0")
        if key in result
    } == later_payload
