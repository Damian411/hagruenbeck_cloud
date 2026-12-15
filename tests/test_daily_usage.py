"""Regression coverage for bounded daily history attributes."""
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud, helpers
from custom_components.gruenbeck_cloud.api.const import DEVICE_SERIES
from custom_components.gruenbeck_cloud.api.models import DailyUsageEntry, Device
from custom_components.gruenbeck_cloud.sensor import SENSORS


def _history(count: int) -> list[DailyUsageEntry]:
    """Build unsorted history with a zero value on the most recent date."""
    latest = date(2026, 12, 11)
    rows = [
        DailyUsageEntry(date=latest - timedelta(days=i), value=i) for i in range(count)
    ]
    return rows[::2] + rows[1::2][::-1]


@pytest.mark.parametrize("count", [0, 1, 7, 8, 333, 730])
def test_recent_daily_usage(count: int) -> None:
    """Limit attributes without mutating the source or dropping zero values."""
    entries = _history(count)
    before = entries.copy()
    result = helpers.recent_daily_usage(entries)
    assert result is not None
    assert len(result) == min(count, 7)
    assert result == [
        {"date": (date(2026, 12, 11) - timedelta(days=i)).isoformat(), "value": i}
        for i in range(min(count, 7))
    ]
    assert entries == before


def test_missing_history() -> None:
    """Keep unknown history distinct from an empty list."""
    assert helpers.recent_daily_usage(None) is None
    assert helpers.recent_daily_usage([]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
async def test_history_attributes_and_services(
    series: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only sensor attributes are shortened; full histories stay accessible."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    water = _history(333)
    salt = _history(730)
    device.water = water
    device.salt = salt
    water_before = water.copy()
    salt_before = salt.copy()
    descriptions = {item.key: item for item in SENSORS}
    for key, entries in (
        ("soft_water_quantity", water),
        ("salt_consumption", salt),
    ):
        attrs = descriptions[key].extra_attr_fn(device)
        assert attrs == {"daily_usage": helpers.recent_daily_usage(entries)}
        assert attrs is not None
        assert len(attrs["daily_usage"]) == 7

    monkeypatch.setattr(
        helpers.dt_util, "now", lambda: datetime(2026, 12, 11, tzinfo=UTC)
    )
    for key in ("soft_water_quantity", "salt_consumption"):
        assert descriptions[f"{key}_today"].value_fn(device) == 0
        assert descriptions[f"{key}_yesterday"].value_fn(device) == 1

    api = Mock(
        get_device_water_measurements=AsyncMock(return_value=device),
        get_device_salt_measurements=AsyncMock(return_value=device),
    )
    coordinator = Mock(api=api)
    water_result = (
        await cloud.GruenbeckCloudCoordinator.service_get_device_water_measurements(
            coordinator, Mock()
        )
    )
    salt_result = (
        await cloud.GruenbeckCloudCoordinator.service_get_device_salt_measurements(
            coordinator, Mock()
        )
    )
    assert water_result == {
        "entries": [
            {"date": entry.date.isoformat(), "value": entry.value} for entry in water
        ]
    }
    assert salt_result == {
        "entries": [
            {"date": entry.date.isoformat(), "value": entry.value} for entry in salt
        ]
    }
    assert device.water is water
    assert device.salt is salt
    assert water == water_before
    assert salt == salt_before
    api.get_device_water_measurements.assert_awaited_once_with()
    api.get_device_salt_measurements.assert_awaited_once_with()
