"""Regression tests for HTTP polling and realtime without WebSocket."""
import asyncio
from datetime import UTC, date, datetime, time, timedelta
import logging
from unittest.mock import AsyncMock, Mock, call

import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud, realtime
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import DEVICE_SERIES
from custom_components.gruenbeck_cloud.api.exceptions import (
    ConnectionFailure,
    RequestTimeoutError,
)
from custom_components.gruenbeck_cloud.api.history import HistoryEntry, HistoryValues
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.const import resolve_poll_minutes
from custom_components.gruenbeck_cloud.sensor import (
    _async_remove_legacy_temperature_entity,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed


@pytest.fixture(params=sorted(DEVICE_SERIES.values()))
def device(request: pytest.FixtureRequest) -> Device:
    """Exercise the actual shared device model for every supported series."""
    return Device(
        type=121,
        has_error=False,
        id="test-device",
        series=request.param,
        serial_number="test-serial",
        name="test",
        register=False,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 30),
        ("default", 30),
        ("6", 6),
        (6, 6),
        ("15", 15),
        (15, 15),
        ("30", 30),
        (30, 30),
        ("60", 60),
        (60, 60),
        (5, 30),
        (10, 10),
        ("23", 23),
        (23.0, 23),
        (10.5, 30),
        (61, 61),
        (720, 720),
        (1440, 1440),
        ("1440", 1440),
        (1441, 30),
        (True, 30),
        (float("nan"), 30),
        (float("inf"), 30),
        ("bad", 30),
    ],
)
def test_poll_interval(value: object, expected: int) -> None:
    """Use supported intervals and one default independent of mode."""
    assert resolve_poll_minutes(value) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"startup": ""}, {"startup": None}),
        ({"startUp": ""}, {"startUp": None}),
        (
            {"startup": "2025-01-01", "startUp": "2025.01.01"},
            {"startup": "2025-01-01", "startUp": "2025.01.01"},
        ),
        ({}, {}),
    ],
)
async def test_empty_startup_dates(
    device: Device,
    payload: dict[str, str],
    expected: dict[str, str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normalize both date keys irrespective of device series."""
    original = payload.copy()
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(PyGruenbeckCloud, "_get_device_infos_request", request)
    api = cloud._GruenbeckCloudApi(username="test", password="test")
    assert await api._get_device_infos_request(device) == expected
    assert payload == original
    request.assert_awaited_once_with(device, "")


@pytest.mark.parametrize(
    ("entity_id", "owner", "remove"),
    [
        (None, None, False),
        ("sensor.renamed_temperature", None, False),
        ("sensor.renamed_temperature", "another-entry", False),
        ("sensor.renamed_temperature", "test-entry", True),
    ],
)
def test_retired_temperature_registry(
    entity_id: str | None,
    owner: str | None,
    remove: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Remove a renamed legacy sensor only if it belongs to this entry."""
    registry = Mock()
    registry.async_get_entity_id.return_value = entity_id
    registry.async_get.return_value = Mock(config_entry_id=owner) if owner else None
    monkeypatch.setattr(
        "custom_components.gruenbeck_cloud.sensor.er.async_get",
        Mock(return_value=registry),
    )
    _async_remove_legacy_temperature_entity(
        Mock(), Mock(entry_id="test-entry"), "serial"
    )
    registry.async_get_entity_id.assert_called_once_with(
        "sensor", "gruenbeck_cloud", "serial_water_temperature"
    )
    if remove:
        registry.async_remove.assert_called_once_with(entity_id)
    else:
        registry.async_remove.assert_not_called()


def test_other_device_measurements() -> None:
    """Decode additional fields declared by the shared library model."""
    result = cloud._realtime_from_update(
        {
            "mcountwater2": 120,
            "msaltrange": 7,
            "mlifeadsorb": 12,
            "mendreg1": "03:24",
            "mendreg2": "bad",
            "mcurrent": 3,
        }
    )
    assert result.soft_water_quantity_2 == 120
    assert result.salt_range == 7
    assert result.exhausted_percentage == 12
    assert result.last_regeneration_exchanger == time(3, 24)
    assert result.last_regeneration_exchanger_2 is None
    assert result.current_chlorine == 3


def test_decode_http_update() -> None:
    """Decode known fields, preserving raw units and ignoring metadata."""
    result = cloud._realtime_from_update(
        {
            "mresidcap1": 38,
            "mcountwater1": 108,
            "msaltusage": 77.0,
            "mrescapa1": 282.0,
            "mregstatus": 0,
            "mtemp": -9.0,
            "id": "test",
        }
    )
    assert result.remaining_capacity_percentage == 38
    assert result.soft_water_quantity == 108
    assert result.salt_consumption == 77.0
    assert result.remaining_capacity_volume == 282.0
    assert result.regeneration_step == 0


def test_missing_or_invalid_measurements() -> None:
    """Do not invent values, or retain an old sample for an omitted field."""
    assert cloud._realtime_from_update(None).soft_water_quantity is None
    result = cloud._realtime_from_update(
        {"mcountwater1": 0, "msaltusage": True, "mresidcap1": float("nan")}
    )
    assert result.soft_water_quantity == 0
    assert result.salt_consumption is None
    assert result.remaining_capacity_percentage is None


@pytest.mark.asyncio
async def test_single_update_request(device: Device) -> None:
    """Use exactly one HTTP update request for measurements."""
    api = Mock()
    api._get_device_infos_request = AsyncMock(return_value={"mresidcap1": 38})
    result = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)
    api._get_device_infos_request.assert_awaited_once_with(device, "update")
    assert result.remaining_capacity_percentage == 38


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
async def test_poll_paths(
    http_only: bool, device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP + Realtime requests one sample without opening a WebSocket."""
    api = Mock(
        device=device,
        connected=False,
        get_device_infos=AsyncMock(return_value=device),
        get_device_infos_parameters=AsyncMock(return_value=device),
        read_http_update=AsyncMock(return_value={"mresidcap1": 38}),
        get_water_temperature=AsyncMock(return_value=-9.0),
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(return_value=True),
        realtime_off=AsyncMock(),
        leave_sd=AsyncMock(),
        connect=AsyncMock(),
    )
    coordinator = Mock()
    coordinator.api = api
    coordinator.http_only = http_only
    coordinator._poll_interval = timedelta(minutes=15 if http_only else 30)
    coordinator._next_parameter_refresh = 0
    coordinator._next_history_refresh = {"water": 0.0, "salt": 0.0}
    coordinator._history_date = None
    coordinator._refresh_measurement_history = AsyncMock()
    coordinator._refresh_websocket_realtime = AsyncMock(return_value=True)
    coordinator._http_realtime_session = realtime.HttpRealtimeSession(api)
    coordinator._read_http_update = lambda dev: (
        cloud.GruenbeckCloudCoordinator._read_http_update(coordinator, dev)
    )
    coordinator._apply_http_update = lambda dev, data: (
        cloud.GruenbeckCloudCoordinator._apply_http_update(coordinator, dev, data)
    )
    wait = AsyncMock()
    monkeypatch.setattr(realtime, "monotonic", lambda: 100.0)
    monkeypatch.setattr(realtime, "sleep", wait)
    api.attach_mock(wait, "wait")
    monkeypatch.setattr(cloud, "monotonic", lambda: 100.0)
    result = await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert result is device
    api.get_device_infos_parameters.assert_awaited_once()
    coordinator._refresh_measurement_history.assert_awaited_once()
    assert coordinator._next_parameter_refresh == 3700
    if http_only:
        assert result.realtime.remaining_capacity_percentage == 38
        api.read_http_update.assert_awaited_once_with(device)
        assert api.mock_calls == [
            call.get_device_infos(),
            call.get_device_infos_parameters(),
            call.refresh_sd(),
            call.wait(10),
            call.read_http_update(device),
            call.wait(1),
            call.leave_sd(),
        ]
        coordinator._debug_poll_result.assert_called_once_with(
            device, 100.0, "HTTP + Realtime"
        )
        api.connect.assert_not_awaited()
        coordinator._refresh_websocket_realtime.assert_not_awaited()
    else:
        assert coordinator.update_interval == timedelta(minutes=30)
        coordinator._refresh_websocket_realtime.assert_awaited_once_with(device)
        api.read_http_update.assert_not_awaited()
        api.enter_sd.assert_not_awaited()
        api.refresh_sd.assert_not_awaited()
        api.realtime_off.assert_not_awaited()
        api.leave_sd.assert_not_awaited()
        wait.assert_not_awaited()
    api.get_water_temperature.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [TimeoutError, RequestTimeoutError],
)
async def test_http_failure_clears_previous_sample(
    failure: type[Exception], device: Device
) -> None:
    """Keep other HTTP data usable when the update request fails."""
    device.realtime = cloud._realtime_from_update({"mresidcap1": 77})
    coordinator = Mock()
    coordinator.api.get_http_realtime = AsyncMock(side_effect=failure)
    await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(coordinator, device)
    assert device.realtime.remaining_capacity_percentage is None
    coordinator._realtime_session.reset.assert_not_called()


@pytest.mark.asyncio
async def test_history_schedule_and_no_websocket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use daily P11 even for a series not normally assigned HTTP + Realtime."""
    device = Device(
        121, False, "test-device", "softliQ.C", "test-serial", "test", False
    )
    api = Mock()
    api.device = device
    api.connected = False
    api.get_device_infos = AsyncMock(return_value=device)
    api.get_device_infos_parameters = AsyncMock(return_value=device)
    api.read_http_update = AsyncMock(return_value={})
    api.get_device_water_measurements = AsyncMock(return_value=device)
    api.get_device_salt_measurements = AsyncMock(return_value=device)
    api.refresh_device_history_values = AsyncMock(
        return_value=HistoryValues(
            days=(HistoryEntry(date(2026, 12, 9), 23, 0, 8),), months=(), years=()
        )
    )
    api.enter_sd = AsyncMock()
    api.refresh_sd = AsyncMock(return_value=True)
    api.realtime_off = AsyncMock()
    api.leave_sd = AsyncMock()
    api.connect = AsyncMock()
    api.close = AsyncMock()
    coordinator = Mock()
    coordinator.api = api
    coordinator.http_only = True
    coordinator.unsub = None
    coordinator._poll_interval = timedelta(minutes=15)
    coordinator._next_parameter_refresh = 0
    coordinator._next_history_refresh = {"water": 0.0, "salt": 0.0}
    coordinator._history_date = None
    coordinator._history_values_fallback_date = None
    coordinator._http_realtime_session = realtime.HttpRealtimeSession(api)
    coordinator._read_http_update = lambda dev: (
        cloud.GruenbeckCloudCoordinator._read_http_update(coordinator, dev)
    )
    coordinator._apply_http_update = lambda dev, data: (
        cloud.GruenbeckCloudCoordinator._apply_http_update(coordinator, dev, data)
    )
    monkeypatch.setattr(realtime, "sleep", AsyncMock())
    coordinator._refresh_measurement_history = lambda now, today: (
        cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
            coordinator, now, today
        )
    )
    clock = Mock(return_value=100.0)
    local_now = Mock(return_value=datetime(2026, 12, 10, 22, 45, tzinfo=UTC))
    monkeypatch.setattr(cloud, "monotonic", clock)
    monkeypatch.setattr(cloud.dt_util, "now", local_now)
    await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    clock.return_value = 1000.0
    await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert api.get_device_infos.await_count == 2
    assert api.read_http_update.await_count == 2
    api.get_device_infos_parameters.assert_awaited_once()
    api.refresh_device_history_values.assert_awaited_once()
    api.get_device_water_measurements.assert_not_awaited()
    api.get_device_salt_measurements.assert_not_awaited()
    clock.return_value = 3700.0
    local_now.return_value = datetime(2026, 12, 10, 23, 45, tzinfo=UTC)
    await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert api.get_device_infos_parameters.await_count == 2
    api.refresh_device_history_values.assert_awaited_once()
    clock.return_value = 4600.0
    local_now.return_value = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
    api.refresh_device_history_values.return_value = HistoryValues(
        days=(HistoryEntry(date(2026, 12, 10), 23, 0, 8),), months=(), years=()
    )
    await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert api.get_device_infos_parameters.await_count == 2
    assert api.refresh_device_history_values.await_count == 2
    api.get_device_water_measurements.assert_not_awaited()
    api.get_device_salt_measurements.assert_not_awaited()
    assert coordinator.update_interval == timedelta(minutes=15)
    coordinator._refresh_websocket_realtime.assert_not_called()
    api.enter_sd.assert_not_awaited()
    assert api.refresh_sd.await_count == 4
    api.realtime_off.assert_not_awaited()
    assert api.leave_sd.await_count == 4
    assert api.read_http_update.await_count == 4
    api.connect.assert_not_awaited()
    await cloud.GruenbeckCloudCoordinator.disconnect(coordinator)
    api.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_http_connection_failure_aborts_poll() -> None:
    """Preserve the existing hard connection failure rather than soft fallback."""
    device = Mock()
    coordinator = Mock()
    coordinator.api.get_http_realtime = AsyncMock(side_effect=ConnectionFailure)
    with pytest.raises(ConnectionFailure):
        await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(
            coordinator, device
        )
    coordinator.api.get_http_realtime.assert_awaited_once_with(device)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("http_only", "durations", "expected_starts"),
    [
        (True, [11.6, 23.8, 12.1], [100.25, 1900.25, 3700.25, 5500.25]),
        (True, [1805, 11], [100.25, 3700.25, 5500.25]),
        (False, [11, 23], [100.25, 1911.25, 3734.25]),
    ],
)
async def test_poll_start_cadence(
    http_only: bool,
    durations: list[float],
    expected_starts: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check actual HA scheduling with changing durations and an overrun."""
    coordinator = cloud.GruenbeckCloudCoordinator.__new__(
        cloud.GruenbeckCloudCoordinator
    )
    hass = Mock(is_stopping=False)
    clock = Mock(return_value=expected_starts[0])
    hass.loop.time = clock
    monkeypatch.setattr(cloud, "monotonic", clock)
    DataUpdateCoordinator.__init__(
        coordinator,
        hass,
        logging.getLogger(__name__),
        config_entry=None,
        name="test",
        update_interval=timedelta(minutes=30),
    )
    coordinator.http_only = http_only
    coordinator._poll_started_at = None
    coordinator._device_update_lock = asyncio.Lock()
    coordinator._microsecond = 0.25

    for index, duration in enumerate(durations):
        assert clock.return_value == expected_starts[index]

        async def poll(elapsed: float = duration, fail: bool = index == 1) -> Mock:
            clock.return_value += elapsed
            if fail:
                raise UpdateFailed("test")
            return Mock()

        monkeypatch.setattr(coordinator, "_async_poll_data", poll)
        if index == 0:
            await coordinator.async_refresh()
            coordinator.async_add_listener(Mock())
        else:
            await coordinator._handle_refresh_interval()
        next_start = hass.loop.call_at.call_args.args[0]
        assert next_start == expected_starts[index + 1]
        assert coordinator.update_interval == timedelta(minutes=30)
        clock.return_value = next_start

    # Retain Home Assistant's explicit server retry delay and polling toggle.
    coordinator._retry_after = 42
    coordinator._schedule_refresh()
    assert hass.loop.call_at.call_args.args[0] == int(clock.return_value) + 42.25
    assert coordinator.update_interval == timedelta(minutes=30)
    hass.loop.call_at.reset_mock()
    coordinator.config_entry = Mock(pref_disable_polling=True)
    coordinator._schedule_refresh()
    hass.loop.call_at.assert_not_called()
