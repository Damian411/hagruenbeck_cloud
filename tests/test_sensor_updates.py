"""Check corrected units and state classes across device series."""
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud
from custom_components.gruenbeck_cloud.api.const import DEVICE_SERIES
from custom_components.gruenbeck_cloud.api.models import Device, DeviceParameters
from custom_components.gruenbeck_cloud.sensor import SENSORS
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    EntityCategory,
    UnitOfMass,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)


@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
def test_corrected_units_all_series(series: str) -> None:
    """Use exactly the same raw measurements and units on each series."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    device.update_from_http_response(
        {
            "mcountwater1": 108,
            "mcountwater2": 34,
            "msaltusage": 77,
            "mrescapa1": 1096,
            "mrescapa2": 1538,
            "mresidcap1": 163,
            "mlime": 37,
            "mflowreg2": 5,
        }
    )
    device = device.update_from_dict({"installedOn": "2025-08-29T16:13:50.1865038"})
    sensors = {description.key: description for description in SENSORS}
    for key, unit, value in (
        ("soft_water_quantity", UnitOfVolume.CUBIC_METERS, 108),
        ("soft_water_quantity_2", UnitOfVolume.CUBIC_METERS, 34),
        ("salt_consumption", UnitOfMass.KILOGRAMS, 77),
        ("remaining_capacity_volume", UnitOfVolume.LITERS, 1096),
        ("remaining_capacity_volume_2", UnitOfVolume.LITERS, 1538),
        ("lime_retained", UnitOfMass.KILOGRAMS, 37),
        ("regeneration_flow_rate_exchanger_2", UnitOfVolumeFlowRate.LITERS_PER_HOUR, 5),
    ):
        assert sensors[key].native_unit_of_measurement == unit
        assert sensors[key].value_fn(device) == value
    assert sensors["remaining_capacity_volume"].device_class == (
        SensorDeviceClass.VOLUME_STORAGE
    )
    assert sensors["remaining_capacity_percentage"].value_fn(device) == 163
    assert sensors["installed_on"].value_fn(device) == date(2025, 8, 29)
    assert sensors["last_regeneration_exchanger"].value_fn(device) is None
    assert sensors["last_regeneration_exchanger_2"].value_fn(device) is None
    for day in ("today", "yesterday"):
        assert sensors[f"soft_water_quantity_{day}"].native_unit_of_measurement == (
            UnitOfVolume.LITERS
        )
        assert sensors[f"salt_consumption_{day}"].native_unit_of_measurement == (
            UnitOfMass.GRAMS
        )
        assert sensors[f"salt_consumption_{day}"].value_fn(device) is None


@pytest.mark.parametrize(
    ("series", "details", "expected_hour"),
    [
        (
            DEVICE_SERIES["SOFTLIQSD"],
            {"nextRegeneration": "2026-01-03T03:00:00"},
            3,
        ),
        (
            DEVICE_SERIES["SOFTLIQSE"],
            {
                "regMo1": "2026-01-03T03:00:00",
                "nextRegeneration": "2026-01-03T06:00:00",
            },
            3,
        ),
        (
            DEVICE_SERIES["SOFTLIQSE"],
            {"nextRegeneration": "2026-01-03T06:00:00"},
            6,
        ),
        (DEVICE_SERIES["SOFTLIQSE"], {}, None),
    ],
)
def test_scheduled_regeneration(
    series: str, details: dict[str, str], expected_hour: int | None
) -> None:
    """Expose the reported schedule unchanged, even after the scheduled time."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    ).update_from_dict({"timeZone": "+0000", **details})
    sensors = {item.key: item for item in SENSORS}
    assert "next_regeneration" not in sensors
    description = sensors["scheduled_regeneration"]
    assert description.translation_key == "scheduled_regeneration"
    assert description.device_class == SensorDeviceClass.TIMESTAMP
    assert description.entity_category == EntityCategory.DIAGNOSTIC
    expected = (
        datetime(2026, 1, 3, expected_hour, tzinfo=UTC)
        if expected_hour is not None
        else None
    )
    assert description.value_fn(device) == expected


def test_suggested_display_units_and_precision() -> None:
    """Prefer the app's display units without changing native values."""
    sensors = {item.key: item for item in SENSORS}
    for key in ("soft_water_quantity", "soft_water_quantity_2"):
        assert sensors[key].suggested_unit_of_measurement == UnitOfVolume.CUBIC_METERS
    for key in ("remaining_capacity_volume", "remaining_capacity_volume_2"):
        assert sensors[key].suggested_unit_of_measurement == UnitOfVolume.LITERS
    assert sensors["lime_retained"].suggested_display_precision == 0


def test_daily_usage_default_enabled() -> None:
    """Keep yesterday enabled and allow users to opt in to today's sensors."""
    sensors = {item.key: item for item in SENSORS}
    for prefix in ("soft_water_quantity", "salt_consumption"):
        assert sensors[f"{prefix}_today"].entity_registry_enabled_default is False
        assert sensors[f"{prefix}_yesterday"].entity_registry_enabled_default is True


@pytest.mark.parametrize("interval", [None, 0, 180, 365])
def test_maintenance_interval(interval: int | None) -> None:
    """Read the configured interval, including missing and zero values."""
    device = Mock(spec=Device)
    device.parameters = DeviceParameters(maintenance_interval=interval)
    description = next(item for item in SENSORS if item.key == "maintenance_interval")
    assert description.translation_key == "maintenance_interval"
    assert description.native_unit_of_measurement == UnitOfTime.DAYS
    assert description.suggested_unit_of_measurement == UnitOfTime.DAYS
    assert description.device_class == SensorDeviceClass.DURATION
    assert description.entity_category == EntityCategory.DIAGNOSTIC
    assert description.entity_registry_enabled_default is False
    assert description.state_class is None
    assert description.value_fn(device) == interval


def test_corrected_state_classes() -> None:
    """Use corrected state classes without a statistics review option."""
    sensors = {item.key: item for item in SENSORS}
    for key in (
        "soft_water_quantity",
        "soft_water_quantity_2",
        "salt_consumption",
        "lime_retained",
        "regeneration_counter",
    ):
        assert sensors[key].state_class == SensorStateClass.TOTAL_INCREASING
    for key in (
        "remaining_capacity_volume",
        "remaining_capacity_volume_2",
        "remaining_capacity_percentage",
        "remaining_capacity_percentage_2",
        "regeneration_flow_rate_exchanger",
        "regeneration_flow_rate_exchanger_2",
        "blending_flow_rate",
        "capacity_figure",
        "raw_water",
        "soft_water",
    ):
        assert sensors[key].state_class == SensorStateClass.MEASUREMENT


@pytest.mark.asyncio
@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
async def test_http_only_extras_and_failure(series: str) -> None:
    """Use the existing update request and clear extras after a failed poll."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    api = Mock()
    api._get_device_infos_request = AsyncMock(
        return_value={"mlime": 37, "msaltrange": False, "mstep2": True}
    )
    device.realtime = await cloud._GruenbeckCloudApi.get_http_realtime(api, device)
    api._get_device_infos_request.assert_awaited_once_with(device, "update")
    before = device.additional_measurements
    assert before.lime_retained == 37
    assert before.salt_range_flag is False
    assert device.realtime.salt_range is None
    coordinator = Mock()
    coordinator.api.get_http_realtime = AsyncMock(side_effect=TimeoutError)
    await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(coordinator, device)
    after = device.additional_measurements
    assert after.lime_retained is None
    assert after.step2_flag is None
    assert after.salt_range_flag is None
    coordinator._realtime_session.reset.assert_not_called()
