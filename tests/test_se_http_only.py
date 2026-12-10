"""Regression tests for the experimental HTTP-only polling path."""
from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, Mock

from pygruenbeck_cloud.models import DeviceRealtimeInfo
import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud
from custom_components.gruenbeck_cloud.const import resolve_poll_minutes
from custom_components.gruenbeck_cloud.sensor import (
    _async_remove_legacy_temperature_entity,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 6),
        ("default", 6),
        ("6", 6),
        (6, 6),
        ("15", 15),
        (15, 15),
        ("30", 30),
        (30, 30),
        ("60", 60),
        (60, 60),
        (5, 6),
        (10, 6),
        ("bad", 6),
    ],
)
def test_poll_interval(value: object, expected: int) -> None:
    """Use supported intervals and one default independent of mode."""
    assert resolve_poll_minutes(value) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("series", ["softliQ.SE", "softliQ.D"])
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
    series: str,
    payload: dict[str, str],
    expected: dict[str, str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normalize both date keys irrespective of device series."""
    device = Mock(water=None, salt=None)
    device.is_softliq_se.return_value = series == "softliQ.SE"
    original = payload.copy()
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(cloud.PyGruenbeckCloud, "_get_device_infos_request", request)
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


def test_decode_se_update() -> None:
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
async def test_single_update_request() -> None:
    """Use exactly one HTTP update request for measurements."""
    device = Mock()
    api = Mock()
    api._get_device_infos_request = AsyncMock(return_value={"mresidcap1": 38})
    result = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)
    api._get_device_infos_request.assert_awaited_once_with(device, "update")
    assert result.remaining_capacity_percentage == 38


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
@pytest.mark.parametrize(
    "series",
    [
        "softliQ.SE",
        "softliQ.SD",
        "softliQ.C",
        "softliQ.LB",
        "exaliQ",
        "pureliQ",
        "spaliQ",
    ],
)
async def test_poll_paths(
    http_only: bool, series: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP-only returns current data without opening a realtime session."""
    device = Mock()
    device.is_softliq_se.return_value = series == "softliQ.SE"
    device.realtime = DeviceRealtimeInfo()
    api = Mock(
        device=device,
        connected=True,
        get_device_infos=AsyncMock(return_value=device),
        get_device_infos_parameters=AsyncMock(return_value=device),
        get_http_realtime=AsyncMock(
            return_value=cloud._realtime_from_update({"mresidcap1": 38})
        ),
        get_water_temperature=AsyncMock(return_value=-9.0),
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
        leave_sd=AsyncMock(),
        connect=AsyncMock(),
    )
    coordinator = Mock()
    coordinator.api = api
    coordinator.http_only = http_only
    coordinator._poll_interval = timedelta(minutes=15 if http_only else 30)
    coordinator._next_parameter_refresh = 0
    coordinator._next_history_refresh = 0
    coordinator._history_date = None
    coordinator._refresh_measurement_history = AsyncMock()
    coordinator._refresh_http_realtime = lambda dev: (
        cloud.GruenbeckCloudCoordinator._refresh_http_realtime(coordinator, dev)
    )
    monkeypatch.setattr(cloud, "monotonic", lambda: 100.0)
    result = await cloud.GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert result is device
    api.get_device_infos_parameters.assert_awaited_once()
    coordinator._refresh_measurement_history.assert_awaited_once()
    assert coordinator._next_parameter_refresh == 100 + (3600 if http_only else 1800)
    if http_only:
        assert result.realtime.remaining_capacity_percentage == 38
        api.get_http_realtime.assert_awaited_once_with(device)
        api.enter_sd.assert_not_awaited()
        api.refresh_sd.assert_not_awaited()
        api.leave_sd.assert_not_awaited()
        api.connect.assert_not_awaited()
        coordinator._listen_websocket.assert_not_called()
    else:
        assert coordinator.update_interval == timedelta(minutes=30)
        api.enter_sd.assert_awaited_once()
        api.refresh_sd.assert_awaited_once()
        api.get_http_realtime.assert_not_awaited()
    api.get_water_temperature.assert_not_awaited()


@pytest.mark.asyncio
async def test_http_failure_clears_previous_sample() -> None:
    """Keep other HTTP data usable when the update request fails."""
    device = Mock()
    device.realtime = cloud._realtime_from_update({"mresidcap1": 77})
    coordinator = Mock()
    coordinator.api.get_http_realtime = AsyncMock(side_effect=TimeoutError)
    await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(coordinator, device)
    assert device.realtime.remaining_capacity_percentage is None
    coordinator._reset_websocket.assert_not_called()


@pytest.mark.asyncio
async def test_history_schedule_and_no_websocket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Poll details each cycle, history hourly and on the next local date."""
    device = Mock()
    api = Mock()
    api.device = device
    api.connected = False
    api.get_device_infos = AsyncMock(return_value=device)
    api.get_device_infos_parameters = AsyncMock(return_value=device)
    api.get_http_realtime = AsyncMock(return_value=DeviceRealtimeInfo())
    api.get_device_water_measurements = AsyncMock(return_value=device)
    api.get_device_salt_measurements = AsyncMock(return_value=device)
    api.enter_sd = AsyncMock()
    api.refresh_sd = AsyncMock()
    api.close = AsyncMock()
    coordinator = Mock()
    coordinator.api = api
    coordinator.http_only = True
    coordinator.unsub = None
    coordinator._poll_interval = timedelta(minutes=15)
    coordinator._next_parameter_refresh = 0
    coordinator._next_history_refresh = 0
    coordinator._history_date = None
    coordinator._refresh_http_realtime = lambda dev: (
        cloud.GruenbeckCloudCoordinator._refresh_http_realtime(coordinator, dev)
    )
    coordinator._refresh_measurement_history = lambda now, today: (
        cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
            coordinator, now, today
        )
    )
    clock = Mock(return_value=100.0)
    local_now = Mock(return_value=datetime(2026, 12, 10, 23, 0, tzinfo=UTC))
    monkeypatch.setattr(cloud, "monotonic", clock)
    monkeypatch.setattr(cloud.dt_util, "now", local_now)
    await cloud.GruenbeckCloudCoordinator._async_update_data(coordinator)
    clock.return_value = 1000.0
    await cloud.GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert api.get_device_infos.await_count == 2
    assert api.get_http_realtime.await_count == 2
    api.get_device_infos_parameters.assert_awaited_once()
    api.get_device_water_measurements.assert_awaited_once()
    api.get_device_salt_measurements.assert_awaited_once()
    clock.return_value = 3700.0
    await cloud.GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert api.get_device_infos_parameters.await_count == 2
    assert api.get_device_water_measurements.await_count == 2
    clock.return_value = 4600.0
    local_now.return_value = datetime(2026, 12, 11, 0, 15, tzinfo=UTC)
    await cloud.GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert api.get_device_infos_parameters.await_count == 2
    assert api.get_device_water_measurements.await_count == 3
    assert api.get_device_salt_measurements.await_count == 3
    assert coordinator.update_interval == timedelta(minutes=15)
    coordinator._listen_websocket.assert_not_called()
    api.enter_sd.assert_not_awaited()
    api.refresh_sd.assert_not_awaited()
    await cloud.GruenbeckCloudCoordinator.disconnect(coordinator)
    api.close.assert_awaited_once()


def test_push_restores_selected_interval() -> None:
    """A WebSocket message must not reset a custom polling interval to six minutes."""
    coordinator = Mock()
    coordinator._poll_interval = timedelta(minutes=30)
    cloud.GruenbeckCloudCoordinator.async_set_updated_data(coordinator, Mock())
    assert coordinator.update_interval == timedelta(minutes=30)
