"""Regression tests for device selection and the first coordinator poll."""
from datetime import UTC, date, datetime, timedelta
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components import gruenbeck_cloud as integration
from custom_components.gruenbeck_cloud import coordinator as cloud
from custom_components.gruenbeck_cloud.api.const import DEVICE_SERIES
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    RequestTimeoutError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.const import DOMAIN
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed


@pytest.fixture(params=[True, False], ids=["http-realtime", "http-websocket"])
def coordinator(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Mock:
    """Use the actual device API and isolate the two realtime session managers."""
    api = cloud._GruenbeckCloudApi(username="test-user", password="test-password")
    monkeypatch.setattr(
        api, "_get_web_access_token", AsyncMock(return_value="test-token")
    )
    monkeypatch.setattr(api, "_http_request", AsyncMock())
    result = Mock(
        api=api,
        http_only=request.param,
        _device_id="test-device",
        _poll_interval=timedelta(minutes=15),
        _next_parameter_refresh=0.0,
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
        _history_values_fallback_date=None,
        unsub=None,
    )
    result._refresh_measurement_history = partial(
        cloud.GruenbeckCloudCoordinator._refresh_measurement_history, result
    )
    result._http_realtime_session.refresh = AsyncMock(return_value=True)
    result._http_realtime_session.close = AsyncMock()
    result._refresh_websocket_realtime = AsyncMock(return_value=True)
    result._realtime_session.reset = AsyncMock()
    result._realtime_session.close = AsyncMock()
    return result


def discovery(series: str = "softliQ.SE") -> dict[str, object]:
    """Return a synthetic discovery record with no device details."""
    return {
        "type": 121,
        "hasError": False,
        "id": "test-device",
        "series": series,
        "serialNumber": "test-serial",
        "name": "Discovered device",
        "register": True,
    }


def request_paths(request: AsyncMock) -> list[str]:
    """Return the requested paths in order, without credentials or headers."""
    return [call.kwargs["url"].path for call in request.await_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "series",
    [
        DEVICE_SERIES["SOFTLIQSC"],
        DEVICE_SERIES["SOFTLIQSD"],
        DEVICE_SERIES["SOFTLIQSE"],
        DEVICE_SERIES["SOFTLIQLB"],
        "softliQ.ME",
    ],
)
async def test_initial_and_scheduled_poll(
    coordinator: Mock, series: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the initialized device once, then fetch fresh details on every poll."""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(cloud, "monotonic", clock)
    monkeypatch.setattr(
        cloud.dt_util, "now", lambda: datetime(2026, 1, 1, 12, tzinfo=UTC)
    )
    record = discovery(series)
    request = coordinator.api._http_request
    combined = coordinator.http_only
    history: list[object]
    if combined:
        history = [
            {
                "values": {
                    "days": {
                        "2025-12-31T00:00:00": {
                            "waterUsage": 123,
                            "saltUsage": 45,
                            "limeRetained": 12,
                        },
                    },
                    "months": {},
                    "years": {},
                },
            },
        ]
        history_paths = ["/api/devices/test-device/measurements/history-values"]
    else:
        history = [
            [{"date": "2025-12-31", "value": 123}],
            [{"date": "2025-12-31", "value": 45}],
        ]
        history_paths = [
            "/api/devices/test-device/measurements/water",
            "/api/devices/test-device/measurements/salt",
        ]
    request.side_effect = [
        [record],
        {
            "id": "test-device",
            "name": "Initial details",
            "installedOn": "2025-08-29",
            "estatus": 26,
            "calcRegMo1": "18:00",
        },
        {"prawhard": 20},
        *history,
        {"id": "test-device", "name": "Updated details"},
    ]
    flags = iter((False, True))
    observed_flags = []

    async def refresh_measurements(*_args: object) -> bool:
        """Publish the current poll's decoded salt flag."""
        device = coordinator.api.device
        assert device is not None
        device.update_from_http_response({"msaltrange": next(flags)})
        return True

    if combined:
        coordinator._http_realtime_session.refresh.side_effect = refresh_measurements
    else:
        coordinator._refresh_websocket_realtime.side_effect = refresh_measurements
    coordinator._async_sync_alarm_notification.side_effect = (
        lambda device: observed_flags.append(
            device.additional_measurements.salt_range_flag
        )
    )
    poll = partial(cloud.GruenbeckCloudCoordinator._async_poll_data, coordinator)
    first = await poll()
    assert isinstance(first, Device)
    assert first is coordinator.api.device
    assert first.name == "Initial details"
    assert first.parameters.raw_water_hardness == 20
    assert request_paths(request) == [
        "/api/devices",
        "/api/devices/test-device/",
        "/api/devices/test-device/parameters",
        *history_paths,
    ]
    clock.return_value += 900.0
    second = await poll()
    assert second is coordinator.api.device
    assert observed_flags == [False, True]
    assert second.name == "Updated details"
    assert second.parameters.raw_water_hardness == 20
    assert second.additional_measurements.installed_on == date(2025, 8, 29)
    assert second.additional_measurements.device_status_code == 26
    assert second.additional_measurements.calculated_regeneration_time == "18:00"
    assert second.water == first.water
    assert second.salt == first.salt
    assert second.history_values == first.history_values
    assert (second.history_values is not None) == combined
    assert second.water is not None
    assert second.salt is not None
    assert [(entry.date, entry.value) for entry in second.water] == [
        (date(2025, 12, 31), 123)
    ]
    assert [(entry.date, entry.value) for entry in second.salt] == [
        (date(2025, 12, 31), 45)
    ]
    assert request.await_count == (5 if combined else 6)
    assert request_paths(request)[-1] == "/api/devices/test-device/"
    assert coordinator.update_interval == timedelta(minutes=15)
    if coordinator.http_only:
        assert coordinator._http_realtime_session.refresh.await_count == 2
        coordinator._refresh_websocket_realtime.assert_not_awaited()
    else:
        coordinator._refresh_websocket_realtime.assert_awaited_with(second)
        assert coordinator._refresh_websocket_realtime.await_count == 2
        coordinator._http_realtime_session.refresh.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("device_id", "responses", "message", "paths"),
    [
        (None, [], "No configured device ID", []),
        ("", [], "No configured device ID", []),
        ("unknown", [[discovery()]], "Configured device not found", ["/api/devices"]),
        (
            "test-device",
            [[discovery()], []],
            "Unable to initialize configured device",
            ["/api/devices", "/api/devices/test-device/"],
        ),
        (
            "test-device",
            [[discovery()], {"id": "wrong-device"}],
            "Unable to initialize configured device",
            ["/api/devices", "/api/devices/test-device/"],
        ),
    ],
)
async def test_initial_poll_failure(
    coordinator: Mock,
    device_id: str | None,
    responses: list,
    message: str,
    paths: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop failed setup before additional cloud requests and release resources."""
    coordinator._device_id = device_id
    request = coordinator.api._http_request
    request.side_effect = responses
    coordinator.async_config_entry_first_refresh = partial(
        cloud.GruenbeckCloudCoordinator._async_poll_data, coordinator
    )
    coordinator.disconnect = AsyncMock(
        side_effect=partial(cloud.GruenbeckCloudCoordinator.disconnect, coordinator)
    )
    close = AsyncMock()
    monkeypatch.setattr(coordinator.api, "close", close)
    monkeypatch.setattr(
        integration, "GruenbeckCloudCoordinator", Mock(return_value=coordinator)
    )
    register = Mock()
    monkeypatch.setattr(integration, "async_setup_services", register)
    hass = Mock(data={})
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    entry = Mock(entry_id="entry", options={}, unique_id="serial")

    # The first-refresh boundary is isolated; Home Assistant wraps UpdateFailed
    # as ConfigEntryNotReady during real setup (covered in test_lifecycle.py).
    with pytest.raises(UpdateFailed, match=message):
        await integration.async_setup_entry(hass, entry)

    assert request_paths(request) == paths
    coordinator._async_sync_alarm_notification.assert_not_called()
    coordinator._http_realtime_session.refresh.assert_not_awaited()
    coordinator._refresh_websocket_realtime.assert_not_awaited()
    coordinator.disconnect.assert_awaited_once()
    close.assert_awaited_once()
    if coordinator.http_only:
        coordinator._http_realtime_session.close.assert_awaited_once()
        coordinator._realtime_session.reset.assert_not_awaited()
    else:
        coordinator._realtime_session.reset.assert_awaited_once()
        coordinator._realtime_session.close.assert_awaited_once()
    assert DOMAIN not in hass.data
    hass.config_entries.async_forward_entry_setups.assert_not_awaited()
    register.assert_not_called()


@pytest.mark.asyncio
async def test_initial_selection_auth_failure(coordinator: Mock) -> None:
    """Preserve reauthentication instead of treating it as missing details."""
    request = coordinator.api._http_request
    request.side_effect = [[discovery()], AuthenticationError()]
    with pytest.raises(ConfigEntryAuthFailed):
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert request_paths(request) == ["/api/devices", "/api/devices/test-device/"]
    coordinator._http_realtime_session.refresh.assert_not_awaited()
    coordinator._refresh_websocket_realtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_selection_without_device(
    coordinator: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject an inconsistent successful selection without a device object."""
    select = AsyncMock(return_value=True)
    monkeypatch.setattr(coordinator.api, "set_device_from_id", select)
    with pytest.raises(UpdateFailed, match="Configured device details unavailable"):
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    select.assert_awaited_once_with("test-device")
    coordinator.api._http_request.assert_not_awaited()
    coordinator._http_realtime_session.refresh.assert_not_awaited()
    coordinator._refresh_websocket_realtime.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [("water",), ("salt",), ("water", "salt")])
@pytest.mark.parametrize("poll_minutes", [6, 15])
async def test_history_retries_are_independent(
    coordinator: Mock,
    failed: tuple[str, ...],
    poll_minutes: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry only failed histories, retain values and preserve the local rollover."""
    coordinator._poll_interval = timedelta(minutes=poll_minutes)
    interval = coordinator._poll_interval.total_seconds()
    clock = Mock(return_value=100.0)
    local_now = Mock(return_value=datetime(2026, 1, 1, 12, tzinfo=UTC))
    monkeypatch.setattr(cloud, "monotonic", clock)
    monkeypatch.setattr(cloud.dt_util, "now", local_now)
    request = coordinator.api._http_request
    poll = partial(cloud.GruenbeckCloudCoordinator._async_poll_data, coordinator)
    kinds = ("water", "salt")
    details_path = "/api/devices/test-device/"
    history_paths = {kind: f"{details_path}measurements/{kind}" for kind in kinds}

    def history(value: int) -> list[dict[str, object]]:
        return [{"date": "2026-01-01", "value": value}]

    async def run_poll(at: float, responses: list, expected_paths: list[str]) -> Device:
        clock.return_value = at
        request.reset_mock()
        request.side_effect = responses
        device = await poll()
        assert request_paths(request) == expected_paths
        return device

    details = {"id": "test-device"}
    # HTTP + Realtime can use the legacy retry policy after a P11 fallback.
    fallback = [ResponseStatusError(status=404)] if coordinator.http_only else []
    fallback_path = (
        [details_path + "measurements/history-values"] if coordinator.http_only else []
    )
    await run_poll(
        100.0,
        [[discovery()], details, {}, *fallback, history(10), history(20)],
        [
            "/api/devices",
            details_path,
            details_path + "parameters",
            *fallback_path,
            *history_paths.values(),
        ],
    )
    before = {kind: getattr(coordinator.api.device, kind) for kind in kinds}

    device = await run_poll(
        3700.0,
        [details, {}]
        + [RequestTimeoutError() if kind in failed else history(30) for kind in kinds],
        [details_path, details_path + "parameters", *history_paths.values()],
    )
    for kind in kinds:
        if kind in failed:
            assert getattr(device, kind) == before[kind]
        else:
            assert getattr(device, kind)[0].value == 30

    # Even an early poll must not retry before the configured interval.
    await run_poll(3700.0 + interval - 1, [details], [details_path])
    device = await run_poll(
        3700.0 + interval,
        [details, *[history(40) for _ in failed]],
        [details_path, *[history_paths[kind] for kind in failed]],
    )
    for kind in kinds:
        assert getattr(device, kind)[0].value == (40 if kind in failed else 30)

    # The successful history keeps its original hourly deadline; the recovered
    # history is due one hour after its successful retry.
    successful = [kind for kind in kinds if kind not in failed]
    await run_poll(
        7300.0,
        [details, {}, *[history(50) for _ in successful]],
        [
            details_path,
            details_path + "parameters",
            *[history_paths[kind] for kind in successful],
        ],
    )
    await run_poll(
        7300.0 + interval,
        [details, *[history(60) for _ in failed]],
        [details_path, *[history_paths[kind] for kind in failed]],
    )

    # A new local date still forces both histories even if neither is due.
    local_now.return_value = datetime(2026, 1, 2, 0, tzinfo=UTC)
    await run_poll(
        7300.0 + 2 * interval,
        [details, *fallback, history(70), history(80)],
        [details_path, *fallback_path, *history_paths.values()],
    )
