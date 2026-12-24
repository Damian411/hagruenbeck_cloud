"""Regression coverage for combined cloud history polling."""
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from zoneinfo import ZoneInfo

from custom_components.gruenbeck_cloud import coordinator as cloud
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ConnectionFailure,
    RequestTimeoutError,
    ResponseError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.history import (
    HistoryPayloadError,
    HistoryValues,
)
from custom_components.gruenbeck_cloud.api.models import DailyUsageEntry, Device
from custom_components.gruenbeck_cloud.sensor import SENSORS


def _payload(day: date) -> dict:
    """Build synthetic and intentionally different daily and aggregate values."""
    return {
        "values": {
            "days": {
                f"{day.isoformat()}T00:00:00": {
                    "saltUsage": 0,
                    "waterUsage": 23,
                    "limeRetained": 8,
                },
            },
            "months": {
                f"{day.replace(day=1).isoformat()}T00:00:00": {
                    "saltUsage": 400,
                    "waterUsage": 500,
                    "limeRetained": 150,
                },
            },
            "years": {
                f"{day.replace(month=1, day=1).isoformat()}T00:00:00": {
                    "saltUsage": 5000,
                    "waterUsage": 9000,
                    "limeRetained": 3000,
                },
            },
        },
    }


@pytest.fixture
def coordinator(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Exercise the actual P11 reader with synthetic, offline transport."""
    api = cloud._GruenbeckCloudApi("user", "password")
    api._device = Device(121, False, "device", "softliQ.SE", "serial", "Test", False)
    monkeypatch.setattr(api, "get_device_history_values", AsyncMock())
    monkeypatch.setattr(api, "get_device_water_measurements", AsyncMock())
    monkeypatch.setattr(api, "get_device_salt_measurements", AsyncMock())
    return Mock(
        api=api,
        http_only=True,
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
        _history_values_fallback_date=None,
        _poll_interval=timedelta(minutes=15),
    )


async def _refresh(coordinator: Mock, now: float, today: date) -> None:
    """Invoke the real scheduler."""
    await cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
        coordinator, now, today
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("http_only", "series", "combined"),
    [
        (True, "softliQ.SE", True),
        (True, "SoftliQ:ME", True),
        (True, " softliQ.LB ", True),
        (True, "softliQ.C", True),
        (True, "softliQ.D", True),
        (False, "softliQ.SE", False),
        (False, "softliQ.ME", False),
        (False, "softliQ.LB", False),
        (False, "softliQ.C", False),
        (False, "softliQ.D", False),
    ],
)
async def test_history_routing(
    coordinator: Mock, http_only: bool, series: str, combined: bool
) -> None:
    """Route automatic P11 by communication mode alone."""
    coordinator.http_only = http_only
    api = coordinator.api
    api.device.series = series
    api.get_device_history_values.return_value = _payload(date(2026, 12, 21))
    await _refresh(coordinator, 100, date(2026, 12, 22))
    assert api.get_device_history_values.await_count == int(combined)
    assert api.get_device_water_measurements.await_count == int(not combined)
    assert api.get_device_salt_measurements.await_count == int(not combined)
    assert (api.device.history_values is not None) == combined


@pytest.mark.asyncio
async def test_daily_schedule_and_dst(
    coordinator: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Schedule local midnight over a 23-hour DST day and skip hourly requests."""
    tz = ZoneInfo("Europe/Berlin")
    today = date(2026, 3, 29)
    clock = Mock(return_value=100.0)
    local_now = Mock(return_value=datetime(2026, 3, 29, 0, 0, tzinfo=tz))
    monkeypatch.setattr(cloud, "monotonic", clock)
    monkeypatch.setattr(cloud.dt_util, "now", local_now)
    api = coordinator.api
    api.get_device_history_values.return_value = _payload(today - timedelta(days=1))
    await _refresh(coordinator, 100, today)
    midnight = 100 + 23 * 60 * 60
    assert coordinator._next_history_refresh == {"water": midnight, "salt": midnight}
    await _refresh(coordinator, 3700, today)
    await _refresh(coordinator, midnight - 1, today)
    api.get_device_history_values.assert_awaited_once()

    next_day = today + timedelta(days=1)
    local_now.return_value = datetime(2026, 3, 30, 0, 0, tzinfo=tz)
    clock.return_value = midnight
    api.get_device_history_values.return_value = _payload(today)
    await _refresh(coordinator, midnight, next_day)
    assert api.get_device_history_values.await_count == 2
    api.get_device_water_measurements.assert_not_awaited()
    api.get_device_salt_measurements.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("poll_minutes", [6, 15, 30, 60, 1440])
async def test_delayed_yesterday(
    coordinator: Mock, monkeypatch: pytest.MonkeyPatch, poll_minutes: int
) -> None:
    """Retry at each regular poll, then wait until local midnight."""
    coordinator._poll_interval = timedelta(minutes=poll_minutes)
    api = coordinator.api
    today = date(2026, 12, 22)
    # Keep the clock on the same local date for the missing-day retry.
    # A 24-hour interval normally crosses midnight; test the due decision
    # directly here, with date rollover covered by the dedicated DST test.
    local_now = datetime(2026, 12, 22, 1, tzinfo=ZoneInfo("Europe/Berlin"))
    monkeypatch.setattr(cloud.dt_util, "now", lambda: local_now)
    start = 100.0
    interval = coordinator._poll_interval.total_seconds()
    # A fixed-cadence poll may start slightly early.
    second = start + interval - 0.5
    third = second + interval
    monkeypatch.setattr(cloud, "monotonic", lambda: third)
    api.get_device_history_values.return_value = _payload(date(2026, 12, 20))
    await _refresh(coordinator, start, today)
    assert coordinator._next_history_refresh == {"water": start, "salt": start}
    await _refresh(coordinator, second, today)
    assert api.get_device_history_values.await_count == 2
    assert coordinator._next_history_refresh == {"water": second, "salt": second}
    api.get_device_history_values.return_value = _payload(date(2026, 12, 21))
    await _refresh(coordinator, third, today)
    assert api.get_device_history_values.await_count == 3
    assert api.device.water == [DailyUsageEntry(23, date(2026, 12, 21))]
    midnight = third + 23 * 60 * 60
    assert coordinator._next_history_refresh == {"water": midnight, "salt": midnight}
    await _refresh(coordinator, midnight - 1, today)
    assert api.get_device_history_values.await_count == 3
    api.get_device_water_measurements.assert_not_awaited()
    api.get_device_salt_measurements.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RequestTimeoutError(), ResponseStatusError(status=429), ResponseError()],
)
async def test_transient_failure(coordinator: Mock, failure: Exception) -> None:
    """Keep the previous snapshot, retry only P11 and never send legacy calls."""
    api = coordinator.api
    before = HistoryValues.from_payload(_payload(date(2026, 12, 20)))
    api.device.history_values = before
    api.device.water = [DailyUsageEntry(23, date(2026, 12, 20))]
    api.get_device_history_values.side_effect = failure
    today = date(2026, 12, 22)
    await _refresh(coordinator, 100, today)
    assert api.device.history_values is before
    assert api.device.water == [DailyUsageEntry(23, date(2026, 12, 20))]
    assert coordinator._next_history_refresh == {"water": 1000, "salt": 1000}
    await _refresh(coordinator, 999, today)
    api.get_device_history_values.assert_awaited_once()
    api.get_device_history_values.side_effect = None
    api.get_device_history_values.return_value = _payload(date(2026, 12, 21))
    await _refresh(coordinator, 1000, today)
    assert api.get_device_history_values.await_count == 2
    api.get_device_water_measurements.assert_not_awaited()
    api.get_device_salt_measurements.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [AuthenticationError(), ConnectionFailure()])
async def test_hard_failure(coordinator: Mock, failure: Exception) -> None:
    """Retain the existing poll failure semantics."""
    api = coordinator.api
    api.get_device_history_values.side_effect = failure
    with pytest.raises(type(failure)):
        await _refresh(coordinator, 100, date(2026, 12, 22))
    api.get_device_water_measurements.assert_not_awaited()
    api.get_device_salt_measurements.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [ResponseStatusError(status=404), HistoryPayloadError()]
)
async def test_legacy_fallback(coordinator: Mock, failure: Exception) -> None:
    """Keep legacy histories on incompatible devices and retry P11 next day."""
    api = coordinator.api
    api.get_device_history_values.side_effect = failure
    today = date(2026, 12, 22)
    await _refresh(coordinator, 100, today)
    await _refresh(coordinator, 3700, today)
    api.get_device_history_values.assert_awaited_once()
    assert api.get_device_water_measurements.await_count == 2
    assert api.get_device_salt_measurements.await_count == 2
    api.get_device_history_values.side_effect = None
    api.get_device_history_values.return_value = _payload(today)
    await _refresh(coordinator, 3800, today + timedelta(days=1))
    assert api.get_device_history_values.await_count == 2
    assert api.get_device_water_measurements.await_count == 2
    assert api.get_device_salt_measurements.await_count == 2


@pytest.mark.asyncio
async def test_atomic_history_and_attributes(coordinator: Mock) -> None:
    """Keep all raw cloud periods and preserve existing daily and cumulative data."""
    api = coordinator.api
    payload = _payload(date(2026, 12, 21))
    api.get_device_history_values.return_value = payload
    history = await api.refresh_device_history_values()
    device = api.device
    assert device.water == [DailyUsageEntry(23, date(2026, 12, 21))]
    assert device.salt == [DailyUsageEntry(0, date(2026, 12, 21))]
    assert device.history_values is history
    updated = device.update_from_dict({"name": "Updated"})
    assert updated.history_values is history
    assert updated.realtime == device.realtime
    descriptions = {desc.key: desc for desc in SENSORS}
    for key, values in (
        ("soft_water_quantity", (23, 500, 9000)),
        ("salt_consumption", (0, 400, 5000)),
        ("lime_retained", (8, 150, 3000)),
    ):
        attrs = descriptions[key].extra_attr_fn(updated)
        assert attrs == {
            "daily_usage": [{"date": "2026-12-21", "value": values[0]}],
            "monthly_usage": [{"date": "2026-12-01", "value": values[1]}],
            "yearly_usage": [{"date": "2026-01-01", "value": values[2]}],
        }
    # Even a late invalid bucket cannot partially replace the accepted history.
    payload["values"]["years"]["2026-01-01T00:00:00"]["saltUsage"] = True
    with pytest.raises(ResponseError):
        await api.refresh_device_history_values()
    assert device.history_values is history
    assert device.water == [DailyUsageEntry(23, date(2026, 12, 21))]
    assert device.salt == [DailyUsageEntry(0, date(2026, 12, 21))]


@pytest.mark.parametrize("value", [None, -1, True, 1.5, "12", float("nan")])
def test_invalid_measurement(value: object) -> None:
    """Reject invalid readings instead of inventing or coercing values."""
    payload = _payload(date(2026, 12, 21))
    payload["values"]["days"]["2026-12-21T00:00:00"]["waterUsage"] = value
    with pytest.raises(ResponseError):
        HistoryValues.from_payload(payload)
