"""Test entry setup, cleanup and coordinator failures without cloud requests."""
import asyncio
from datetime import UTC, date, datetime, timedelta
import json
from unittest.mock import AsyncMock, Mock, call

from aiohttp import WSMsgType
import pytest

from custom_components import gruenbeck_cloud as integration
from custom_components.gruenbeck_cloud import coordinator as cloud, realtime
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import Device, DeviceRealtimeInfo
from custom_components.gruenbeck_cloud.const import (
    CONF_ALARM_NOTIFICATIONS,
    DOMAIN,
    EVENT_DEVICE_ALERT,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed


@pytest.mark.asyncio
@pytest.mark.parametrize("unique_id", [None, "existing-id"])
async def test_setup_entry(
    unique_id: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backfill only missing unique IDs and register all platforms and services."""
    hass = Mock(data={})
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    entry = Mock(entry_id="entry", unique_id=unique_id, options={})
    coordinator = Mock(
        data=Mock(serial_number="serial"),
        async_config_entry_first_refresh=AsyncMock(),
        disconnect=AsyncMock(),
    )
    factory = Mock(return_value=coordinator)
    register = Mock()
    monkeypatch.setattr(integration, "GruenbeckCloudCoordinator", factory)
    monkeypatch.setattr(integration, "async_setup_services", register)
    assert await integration.async_setup(hass, {}) is True
    assert await integration.async_setup_entry(hass, entry) is True
    factory.assert_called_once_with(hass, config_entry=entry)
    coordinator.async_config_entry_first_refresh.assert_awaited_once_with()
    assert hass.data[DOMAIN][entry.entry_id] is coordinator
    if unique_id is None:
        hass.config_entries.async_update_entry.assert_called_once_with(
            entry, unique_id="serial"
        )
    else:
        hass.config_entries.async_update_entry.assert_not_called()
    forward = hass.config_entries.async_forward_entry_setups
    assert forward.await_count == len(integration.PLATFORMS)
    forward.assert_has_awaits(
        [call(entry, [platform]) for platform in integration.PLATFORMS],
        any_order=True,
    )
    entry.add_update_listener.assert_called_once_with(integration.async_reload_entry)
    entry.async_on_unload.assert_called_once_with(
        entry.add_update_listener.return_value
    )
    register.assert_called_once_with(hass)
    coordinator.disconnect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [ConfigEntryNotReady, ConfigEntryAuthFailed])
async def test_failed_first_refresh(
    error_type: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Release the coordinator before propagating a failed initial refresh."""
    hass = Mock(data={})
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    entry = Mock(entry_id="entry", options={})
    error = error_type("test failure")
    coordinator = Mock(
        async_config_entry_first_refresh=AsyncMock(side_effect=error),
        disconnect=AsyncMock(),
    )
    register = Mock()
    monkeypatch.setattr(
        integration, "GruenbeckCloudCoordinator", Mock(return_value=coordinator)
    )
    monkeypatch.setattr(integration, "async_setup_services", register)
    with pytest.raises(error_type) as exc:
        await integration.async_setup_entry(hass, entry)
    assert exc.value is error
    coordinator.disconnect.assert_awaited_once_with()
    assert DOMAIN not in hass.data
    hass.config_entries.async_forward_entry_setups.assert_not_awaited()
    register.assert_not_called()
    entry.add_update_listener.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("unload_ok", [True, False])
async def test_unload_entry(unload_ok: bool) -> None:
    """Only disconnect and remove the entry after all platforms unload."""
    coordinator = Mock(spec=cloud.GruenbeckCloudCoordinator, disconnect=AsyncMock())
    entry = Mock(entry_id="entry")
    other = Mock()
    hass = Mock(data={DOMAIN: {entry.entry_id: coordinator, "other": other}})
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=unload_ok)
    assert await integration.async_unload_entry(hass, entry) is unload_ok
    hass.config_entries.async_unload_platforms.assert_awaited_once_with(
        entry, integration.PLATFORMS
    )
    if unload_ok:
        coordinator.disconnect.assert_awaited_once_with()
        assert entry.entry_id not in hass.data[DOMAIN]
    else:
        coordinator.disconnect.assert_not_awaited()
        assert hass.data[DOMAIN][entry.entry_id] is coordinator
    assert hass.data[DOMAIN]["other"] is other


@pytest.mark.asyncio
async def test_reload_entry() -> None:
    """Reload only the entry whose options were changed."""
    hass = Mock()
    hass.config_entries.async_reload = AsyncMock()
    await integration.async_reload_entry(hass, Mock(entry_id="entry"))
    hass.config_entries.async_reload.assert_awaited_once_with("entry")


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
async def test_disconnect_order(http_only: bool) -> None:
    """Remove the shutdown listener and close owned resources in order."""
    coordinator = Mock(http_only=http_only)
    coordinator.unsub = Mock()
    coordinator._http_realtime_session.close = AsyncMock()
    coordinator._realtime_session.close = AsyncMock()
    coordinator.api.close = AsyncMock()
    await cloud.GruenbeckCloudCoordinator.disconnect(coordinator)
    expected = [call.unsub()]
    if http_only:
        expected.append(call._http_realtime_session.close())
    else:
        expected.append(call._realtime_session.close())
    expected.append(call.api.close())
    assert coordinator.mock_calls == expected
    assert coordinator.unsub is None
    coordinator.api.close.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
@pytest.mark.parametrize(
    ("error_type", "expected"),
    [
        (AuthenticationError, ConfigEntryAuthFailed),
        (ResponseStatusError, UpdateFailed),
        (TimeoutError, UpdateFailed),
    ],
)
async def test_poll_failure(
    http_only: bool, error_type: type[Exception], expected: type[Exception]
) -> None:
    """Translate auth and request failures without exposing raw error text."""
    api = Mock(
        device=Mock(), get_device_infos=AsyncMock(side_effect=error_type("secret"))
    )
    coordinator = Mock(http_only=http_only, api=api)
    coordinator._realtime_session.reset = AsyncMock()
    with pytest.raises(expected) as exc:
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert "secret" not in str(exc.value)
    api.get_device_infos.assert_awaited_once_with()
    if http_only:
        coordinator._realtime_session.reset.assert_not_awaited()
    elif expected is UpdateFailed:
        coordinator._realtime_session.reset.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
async def test_token_login_rejection_triggers_reauth(
    http_only: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve reauthentication when automatic login is rejected."""
    api = cloud._GruenbeckCloudApi("user", "password")
    api._device = Mock()
    login = AsyncMock(side_effect=AuthenticationError("Cloud login rejected"))
    request = AsyncMock(side_effect=AssertionError)
    monkeypatch.setattr(api, "login", login)
    monkeypatch.setattr(api, "_http_request", request)
    coordinator = Mock(http_only=http_only, api=api)
    with pytest.raises(ConfigEntryAuthFailed) as exc:
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert exc.value.__suppress_context__
    assert isinstance(exc.value.__context__, AuthenticationError)
    login.assert_awaited_once_with()
    request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", ["water", "salt"])
async def test_history_failure(failed: str) -> None:
    """A history failure must not prevent the other fetch or cause a tight retry."""
    api = Mock(
        get_device_water_measurements=AsyncMock(),
        get_device_salt_measurements=AsyncMock(),
    )
    getattr(api, f"get_device_{failed}_measurements").side_effect = TimeoutError
    coordinator = Mock(
        api=api,
        http_only=False,
        _poll_interval=timedelta(minutes=15),
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
    )
    today = date(2026, 12, 13)
    await cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
        coordinator, 100.0, today
    )
    api.get_device_water_measurements.assert_awaited_once_with()
    api.get_device_salt_measurements.assert_awaited_once_with()
    assert coordinator._history_date == today
    assert coordinator._next_history_refresh == {
        kind: 1000.0 if kind == failed else 3700.0 for kind in ("water", "salt")
    }
    coordinator.logger.debug.assert_called_once_with(
        "Daily measurements unavailable: %s (%s)",
        "TimeoutError",
        f"get_device_{failed}_measurements",
    )


def test_alarm_events() -> None:
    """Do not replay startup or resolved warnings; emit a new active warning once."""
    coordinator = Mock(
        _alerts_initialized=False, _known_alert_keys=set(), _pending_alerts=[]
    )
    old = Mock(
        error_code=26,
        date=datetime(2026, 12, 12, tzinfo=UTC),
        message="old",
        is_resolved=False,
    )
    new = Mock(
        error_code=26,
        date=datetime(2026, 12, 13, tzinfo=UTC),
        message="new",
        description="warning",
        type="warning",
        is_resolved=False,
    )
    resolved = Mock(is_resolved=True)
    device = Mock(id="device", serial_number="serial", errors=[old, resolved])
    cloud.GruenbeckCloudCoordinator._process_device_alerts(coordinator, device)
    coordinator.hass.bus.async_fire.assert_not_called()
    device.errors = [old, new, resolved]
    for _ in range(2):
        cloud.GruenbeckCloudCoordinator._process_device_alerts(coordinator, device)
    coordinator.hass.bus.async_fire.assert_called_once_with(
        EVENT_DEVICE_ALERT,
        {
            "device_id": "device",
            "serial_number": "serial",
            "error_code": 26,
            "type": "warning",
            "message": "new",
            "description": "warning",
            "date": new.date.isoformat(),
        },
    )
    assert cloud.GruenbeckCloudCoordinator.consume_pending_alerts(coordinator) == [new]
    assert cloud.GruenbeckCloudCoordinator.consume_pending_alerts(coordinator) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
async def test_partial_http_fallback(series: str) -> None:
    """Keep old missing values but never overwrite newly received zero or false."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    device.realtime = DeviceRealtimeInfo(
        soft_water_quantity=123, remaining_capacity_volume=45
    )
    device.additional_measurements = device.additional_measurements.with_realtime(
        {"mlime": 37, "msaltrange": True, "mstep1": True}, partial=False
    )

    async def refresh(dev: Device) -> None:
        """Simulate a valid but incomplete HTTP sample."""
        dev.realtime = DeviceRealtimeInfo(remaining_capacity_volume=0)
        dev.additional_measurements = dev.additional_measurements.with_realtime(
            {"mlime": 0, "msaltrange": False}, partial=False
        )

    coordinator = Mock(
        unsub=Mock(),
        _realtime_session=Mock(refresh=AsyncMock(return_value=False)),
        _refresh_http_realtime=AsyncMock(side_effect=refresh),
    )
    assert not await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
        coordinator, device
    )
    coordinator._refresh_http_realtime.assert_awaited_once_with(device)
    assert device.realtime.soft_water_quantity == 123
    assert device.realtime.remaining_capacity_volume == 0
    assert device.additional_measurements.lime_retained == 0
    assert device.additional_measurements.salt_range_flag is False
    assert device.additional_measurements.step1_flag is True


@pytest.mark.asyncio
@pytest.mark.parametrize("received", [False, True])
async def test_failed_leave_closes_connection(received: bool) -> None:
    """Close an owned socket after leave fails and never retry in that poll."""
    api = Mock(
        device=Mock(serial_number="serial"),
        connected=False,
        _ws_session=None,
        _ws_client=None,
        leave_sd=AsyncMock(side_effect=ResponseStatusError("500")),
    )
    entry = Mock()
    entry.async_create_background_task.side_effect = (
        lambda hass, coro, name: asyncio.create_task(coro)
    )
    session = realtime.RealtimeSession(api, Mock(), entry)
    owned = Mock(closed=False, close=AsyncMock())

    async def connect(prepare: Mock) -> None:
        """Simulate the socket opening and either a complete sample or EOF."""
        api._ws_session = owned
        queue: asyncio.Queue[Mock] = asyncio.Queue()
        queue.put_nowait(Mock(type=WSMsgType.TEXT, data="{}\x1e"))
        api._ws_client = Mock(closed=False, receive=queue.get)
        api.connected = True
        await prepare()
        if received:
            for kind in ("Current", "CurrSlow"):
                session._handle_frame(
                    json.dumps(
                        {
                            "type": API_WS_RESPONSE_TYPE_DATA,
                            "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
                            "arguments": [
                                {"id": "serial", "type": kind, "mcountwater1": 0}
                            ],
                        }
                    )
                )

        session._done.set()

    api.connect_with_listener = AsyncMock(side_effect=connect)
    api.websocket_messages = lambda: PyGruenbeckCloud.websocket_messages(api)
    api.close_websocket = lambda: PyGruenbeckCloud.close_websocket(api)
    try:
        assert await session.refresh() is received
        api.connect_with_listener.assert_awaited_once()
        api.leave_sd.assert_awaited_once_with()
        owned.close.assert_awaited_once_with()
        assert api._ws_session is None
        assert api._ws_client is None
        assert session._task is None
    finally:
        await session.close()
    assert not await session.refresh()
    api.connect_with_listener.assert_awaited_once()


def test_alarm_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep an active warning until resolved and avoid duplicate notifications."""
    create = Mock()
    dismiss = Mock()
    monkeypatch.setattr(cloud.persistent_notification, "async_create", create)
    monkeypatch.setattr(cloud.persistent_notification, "async_dismiss", dismiss)
    coordinator = Mock(
        config_entry=Mock(options={CONF_ALARM_NOTIFICATIONS: True}),
        _alarm_notification_id="test-alert",
        _alarm_notification_message=None,
        _notification_alerts=None,
        _salt_notification_active=False,
        _low_salt_message=cloud._LOW_SALT_MESSAGE,
    )
    warning = Mock(
        error_code=26,
        date=datetime(2026, 12, 13, tzinfo=UTC),
        message="Low salt",
        description="Refill",
        is_resolved=False,
    )
    device = Mock(errors=[warning])
    device.additional_measurements.salt_range_flag = None
    device.name = "device"
    for _ in range(2):
        cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification(
            coordinator, device
        )
    create.assert_called_once_with(
        coordinator.hass,
        "**Low salt (Code 26)**\n\nRefill",
        title="device",
        notification_id="test-alert",
    )
    device.errors = None
    cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification(coordinator, device)
    dismiss.assert_not_called()
    warning.is_resolved = True
    device.errors = [warning]
    cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification(coordinator, device)
    dismiss.assert_called_once_with(coordinator.hass, "test-alert")
    assert coordinator._alarm_notification_message is None


@pytest.fixture
def notification_mocks(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    """Mock Home Assistant's local notification functions."""
    create = Mock()
    dismiss = Mock()
    monkeypatch.setattr(cloud.persistent_notification, "async_create", create)
    monkeypatch.setattr(cloud.persistent_notification, "async_dismiss", dismiss)
    return create, dismiss


@pytest.fixture
def alarm_coordinator() -> Mock:
    """Isolate local notification state from the cloud."""
    return Mock(
        config_entry=Mock(options={CONF_ALARM_NOTIFICATIONS: True}),
        _alarm_notification_id="test-alert",
        _alarm_notification_message=None,
        _notification_alerts=None,
        _salt_notification_active=False,
        _low_salt_message=cloud._LOW_SALT_MESSAGE,
    )


def test_low_salt_notification_after_acknowledgement(
    alarm_coordinator: Mock, notification_mocks: tuple[Mock, Mock]
) -> None:
    """Keep the salt alert until a valid refill and preserve other alerts."""
    salt = Mock(
        error_code=26,
        date=datetime(2026, 12, 13, tzinfo=UTC),
        message="Low salt",
        description="Refill",
        is_resolved=False,
    )
    other = Mock(
        error_code=27,
        date=datetime(2026, 12, 13, tzinfo=UTC),
        message="Other warning",
        description="Check device",
        is_resolved=False,
    )
    device = Mock(name="device", errors=[salt, other])
    device.name = "device"
    device.additional_measurements.salt_range_flag = False
    sync = cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification
    create, dismiss = notification_mocks
    other_message = "**Other warning (Code 27)**\n\nCheck device"

    sync(alarm_coordinator, device)
    assert alarm_coordinator._alarm_notification_message == (
        "**Low salt (Code 26)**\n\nRefill\n\n" + other_message
    )
    sync(alarm_coordinator, device)
    create.assert_called_once()

    salt.is_resolved = True
    sync(alarm_coordinator, device)
    assert alarm_coordinator._alarm_notification_message == (
        other_message + "\n\n" + cloud._LOW_SALT_MESSAGE
    )
    assert create.call_count == 2

    # A removed or missing warning and an unknown measurement are not a refill.
    device.errors = [other]
    sync(alarm_coordinator, device)
    device.errors = None
    device.additional_measurements.salt_range_flag = None
    sync(alarm_coordinator, device)
    assert create.call_count == 2
    dismiss.assert_not_called()

    device.additional_measurements.salt_range_flag = True
    sync(alarm_coordinator, device)
    assert alarm_coordinator._alarm_notification_message == other_message
    assert create.call_count == 3

    device.errors = []
    sync(alarm_coordinator, device)
    dismiss.assert_called_once_with(alarm_coordinator.hass, "test-alert")
    assert alarm_coordinator._alarm_notification_message is None


@pytest.mark.parametrize("errors", [None, []])
def test_low_salt_notification_on_startup(
    alarm_coordinator: Mock, errors: list | None, notification_mocks: tuple[Mock, Mock]
) -> None:
    """Report low salt even when no active Cloud warning is returned."""
    create, dismiss = notification_mocks
    device = Mock(errors=errors)
    device.name = "device"
    device.additional_measurements.salt_range_flag = False
    sync = cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification
    sync(alarm_coordinator, device)
    create.assert_called_once_with(
        alarm_coordinator.hass,
        cloud._LOW_SALT_MESSAGE,
        title="device",
        notification_id="test-alert",
    )
    device.additional_measurements.salt_range_flag = True
    sync(alarm_coordinator, device)
    dismiss.assert_called_once_with(alarm_coordinator.hass, "test-alert")


@pytest.mark.parametrize("flag", [None, True, 0, 1, 15])
def test_unknown_or_sufficient_salt_does_not_notify(
    alarm_coordinator: Mock,
    flag: bool | int | None,
    notification_mocks: tuple[Mock, Mock],
) -> None:
    """Only explicit False starts a measurement-based salt notification."""
    create, _ = notification_mocks
    device = Mock(errors=[])
    device.additional_measurements.salt_range_flag = flag
    cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification(
        alarm_coordinator, device
    )
    create.assert_not_called()


def test_low_salt_notification_switch(
    alarm_coordinator: Mock, notification_mocks: tuple[Mock, Mock]
) -> None:
    """Disable the local warning without losing the last confirmed salt status."""
    create, dismiss = notification_mocks
    device = Mock(errors=[])
    device.name = "device"
    device.additional_measurements.salt_range_flag = False
    sync = cloud.GruenbeckCloudCoordinator._async_sync_alarm_notification
    set_enabled = cloud.GruenbeckCloudCoordinator.async_set_alarm_notifications
    alarm_coordinator.config_entry.options = {CONF_ALARM_NOTIFICATIONS: False}
    sync(alarm_coordinator, device)
    create.assert_not_called()

    alarm_coordinator.config_entry.options = {CONF_ALARM_NOTIFICATIONS: True}
    sync(alarm_coordinator, device)
    create.assert_called_once()

    set_enabled(alarm_coordinator, False)
    alarm_coordinator.config_entry.options = {CONF_ALARM_NOTIFICATIONS: False}
    device.additional_measurements.salt_range_flag = None
    sync(alarm_coordinator, device)
    dismiss.assert_called_once_with(alarm_coordinator.hass, "test-alert")
    assert alarm_coordinator._alarm_notification_message is None
    assert create.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("translations", "expected"),
    [
        ({}, cloud._LOW_SALT_MESSAGE),
        (
            {
                "component.gruenbeck_cloud.common.low_salt_notification": (
                    "Salzvorrat gering"
                )
            },
            "Salzvorrat gering",
        ),
    ],
)
async def test_low_salt_notification_translation(
    alarm_coordinator: Mock,
    translations: dict[str, str],
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use Home Assistant's local translation with an English fallback."""
    alarm_coordinator.hass.config.language = "de"
    translate = AsyncMock(return_value=translations)
    monkeypatch.setattr(cloud, "async_get_translations", translate)
    await cloud.GruenbeckCloudCoordinator._async_setup(alarm_coordinator)
    translate.assert_awaited_once_with(alarm_coordinator.hass, "de", "common", {DOMAIN})
    assert alarm_coordinator._low_salt_message == expected
