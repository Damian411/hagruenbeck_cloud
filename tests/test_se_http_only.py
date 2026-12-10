"""Regression tests for the experimental SE HTTP-only polling path."""
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from pygruenbeck_cloud.models import DeviceRealtimeInfo

from custom_components.gruenbeck_cloud.const import supports_se_http_only
from custom_components.gruenbeck_cloud.coordinator import (
    GruenbeckCloudCoordinator,
    _GruenbeckCloudApi,
    _se_realtime_from_update,
)


def test_se_device_id() -> None:
    """Do not enable the experiment on other device series."""
    assert supports_se_http_only("softliQ.SE/test")
    assert not supports_se_http_only("softliQ.SD/test")


def test_decode_se_update() -> None:
    """Decode known fields, preserving raw units and ignoring metadata."""
    result = _se_realtime_from_update(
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
    assert _se_realtime_from_update(None).soft_water_quantity is None
    result = _se_realtime_from_update(
        {"mcountwater1": 0, "msaltusage": True, "mresidcap1": float("nan")}
    )
    assert result.soft_water_quantity == 0
    assert result.salt_consumption is None
    assert result.remaining_capacity_percentage is None


@pytest.mark.asyncio
async def test_single_update_request() -> None:
    """Use exactly one SE update request and no temperature or push request."""
    device = Mock()
    api = Mock()
    api._get_device_infos_request = AsyncMock(return_value={"mresidcap1": 38})
    result = await _GruenbeckCloudApi.get_se_realtime(api, device)
    api._get_device_infos_request.assert_awaited_once_with(device, "update")
    assert result.remaining_capacity_percentage == 38


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
async def test_poll_paths(http_only: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP-only returns current data without opening a realtime session."""
    device = Mock()
    device.is_softliq_se.return_value = True
    device.realtime = DeviceRealtimeInfo()
    api = Mock(
        device=device,
        connected=True,
        get_device_infos=AsyncMock(return_value=device),
        get_device_infos_parameters=AsyncMock(return_value=device),
        get_se_realtime=AsyncMock(
            return_value=_se_realtime_from_update({"mresidcap1": 38})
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
    coordinator._poll_interval = timedelta(minutes=15 if http_only else 6)
    coordinator._next_parameter_refresh = 0
    coordinator._next_history_refresh = 0
    coordinator._history_date = None
    coordinator._refresh_measurement_history = AsyncMock()
    coordinator._refresh_se_realtime = lambda dev: (
        GruenbeckCloudCoordinator._refresh_se_realtime(coordinator, dev)
    )
    monkeypatch.setattr(
        "custom_components.gruenbeck_cloud.coordinator.monotonic", lambda: 100.0
    )
    result = await GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert result is device
    api.get_device_infos_parameters.assert_awaited_once()
    coordinator._refresh_measurement_history.assert_awaited_once()
    assert coordinator._next_parameter_refresh == 100 + (3600 if http_only else 1800)
    if http_only:
        assert result.realtime.remaining_capacity_percentage == 38
        api.get_se_realtime.assert_awaited_once_with(device)
        api.get_water_temperature.assert_not_awaited()
        api.enter_sd.assert_not_awaited()
        api.refresh_sd.assert_not_awaited()
        api.leave_sd.assert_not_awaited()
        api.connect.assert_not_awaited()
        coordinator._listen_websocket.assert_not_called()
        assert coordinator.water_temperature is None
    else:
        api.get_water_temperature.assert_awaited_once_with(device)
        api.enter_sd.assert_awaited_once()
        api.refresh_sd.assert_awaited_once()
        api.get_se_realtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_http_failure_clears_previous_sample() -> None:
    """Keep other HTTP data usable when the SE update request fails."""
    device = Mock()
    device.realtime = _se_realtime_from_update({"mresidcap1": 77})
    coordinator = Mock()
    coordinator.api.get_se_realtime = AsyncMock(side_effect=TimeoutError)
    await GruenbeckCloudCoordinator._refresh_se_realtime(coordinator, device)
    assert device.realtime.remaining_capacity_percentage is None
    assert coordinator.water_temperature is None
    coordinator._reset_websocket.assert_not_called()


@pytest.mark.asyncio
async def test_history_schedule_and_no_websocket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Poll details each cycle, history hourly and on the next local date."""
    device = Mock()
    device.is_softliq_se.return_value = True
    api = Mock()
    api.device = device
    api.connected = False
    api.get_device_infos = AsyncMock(return_value=device)
    api.get_device_infos_parameters = AsyncMock(return_value=device)
    api.get_se_realtime = AsyncMock(return_value=DeviceRealtimeInfo())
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
    coordinator._refresh_se_realtime = lambda dev: (
        GruenbeckCloudCoordinator._refresh_se_realtime(coordinator, dev)
    )
    coordinator._refresh_measurement_history = lambda now, today: (
        GruenbeckCloudCoordinator._refresh_measurement_history(coordinator, now, today)
    )
    clock = Mock(return_value=100.0)
    local_now = Mock(return_value=datetime(2026, 12, 10, 23, 0, tzinfo=UTC))
    monkeypatch.setattr(
        "custom_components.gruenbeck_cloud.coordinator.monotonic", clock
    )
    monkeypatch.setattr(
        "custom_components.gruenbeck_cloud.coordinator.dt_util.now", local_now
    )
    await GruenbeckCloudCoordinator._async_update_data(coordinator)
    clock.return_value = 1000.0
    await GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert api.get_device_infos.await_count == 2
    assert api.get_se_realtime.await_count == 2
    api.get_device_infos_parameters.assert_awaited_once()
    api.get_device_water_measurements.assert_awaited_once()
    api.get_device_salt_measurements.assert_awaited_once()
    clock.return_value = 3700.0
    await GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert api.get_device_infos_parameters.await_count == 2
    assert api.get_device_water_measurements.await_count == 2
    clock.return_value = 4600.0
    local_now.return_value = datetime(2026, 12, 11, 0, 15, tzinfo=UTC)
    await GruenbeckCloudCoordinator._async_update_data(coordinator)
    assert api.get_device_infos_parameters.await_count == 2
    assert api.get_device_water_measurements.await_count == 3
    assert api.get_device_salt_measurements.await_count == 3
    assert coordinator.update_interval == timedelta(minutes=15)
    coordinator._listen_websocket.assert_not_called()
    api.enter_sd.assert_not_awaited()
    api.refresh_sd.assert_not_awaited()
    await GruenbeckCloudCoordinator.disconnect(coordinator)
    api.close.assert_awaited_once()
