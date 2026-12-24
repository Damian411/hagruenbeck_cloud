"""Exercise configuration and options flows with simulated cloud authentication."""
import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientError, ClientSession, TCPConnector
from aiohttp.resolver import ThreadedResolver
from marshmallow import ValidationError
import pytest
import voluptuous as vol

from custom_components.gruenbeck_cloud import config_flow as flows
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ClientStateError,
    ConnectionFailure,
    RequestTimeoutError,
    ResponseError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.const import (
    CONF_ALARM_NOTIFICATIONS,
    CONF_DEVICE_ID,
    CONF_HTTP_ONLY,
    CONF_POLL_MINUTES,
    CONF_REALTIME_OFF_PROBE,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import AbortFlow, FlowResultType

CREDENTIALS = {CONF_USERNAME: "test-user", CONF_PASSWORD: "test-password"}


@pytest.fixture
def flow() -> flows.ConfigFlow:
    """Use actual flow methods with a simulated Home Assistant entry registry."""
    flow = flows.ConfigFlow()
    flow.hass = cast(HomeAssistant, Mock())
    flow.handler = DOMAIN
    flow.flow_id = "test-flow"
    flow.context = {"source": SOURCE_USER}
    entries = cast(Mock, flow.hass.config_entries)
    entries.flow.async_progress_by_handler.return_value = []
    entries.async_entry_for_domain_unique_id.return_value = None
    return flow


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Replace only the cloud boundary, not the integration's flow methods."""
    api = Mock(
        login=AsyncMock(return_value=None),
        get_devices=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(flows, "PyGruenbeckCloud", Mock(return_value=api))
    return api


@pytest.mark.asyncio
async def test_initial_form(flow: flows.ConfigFlow, api: Mock) -> None:
    """Do not authenticate before credentials are provided."""
    result = await flow.async_step_user()
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    assert cast(vol.Schema, result["data_schema"])(CREDENTIALS) == CREDENTIALS
    api.login.assert_not_awaited()
    api.get_devices.assert_not_awaited()
    api.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_device_selection(flow: flows.ConfigFlow, api: Mock, count: int) -> None:
    """Create the selected entry using the serial, never the selection index."""
    devices = [
        Mock(id=f"device-{i}", serial_number=f"serial-{i}") for i in range(count)
    ]
    api.get_devices.return_value = devices
    result = await flow.async_step_user(CREDENTIALS.copy())
    if count > 1:
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_device"
        choice = cast(vol.Schema, result["data_schema"])({CONF_DEVICE_ID: "1"})
        result = await flow.async_step_select_device(choice)
    selected = devices[-1]
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == selected.id
    assert result["data"] == {**CREDENTIALS, CONF_DEVICE_ID: selected.id}
    assert flow.unique_id == selected.serial_number
    api.login.assert_awaited_once_with()
    api.get_devices.assert_awaited_once_with()
    api.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_duplicate_device(flow: flows.ConfigFlow, api: Mock) -> None:
    """Reject an existing serial instead of creating a second config entry."""
    api.get_devices.return_value = [Mock(id="device", serial_number="serial")]
    entries = cast(Mock, flow.hass.config_entries)
    entries.async_entry_for_domain_unique_id.return_value = Mock(source=SOURCE_USER)
    with pytest.raises(AbortFlow) as exc:
        await flow.async_step_user(CREDENTIALS.copy())
    assert exc.value.reason == "already_configured"
    api.close.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login_ok", "failure", "expected"),
    [
        (False, None, "invalid_auth"),
        (True, None, "no_devices"),
        (True, TimeoutError, "cannot_connect_timeout"),
        (True, ConnectionRefusedError, "cannot_connect"),
        (True, KeyError, "cannot_connect"),
    ],
)
async def test_login_errors(
    flow: flows.ConfigFlow,
    api: Mock,
    login_ok: bool,
    failure: type[Exception] | None,
    expected: str,
) -> None:
    """Expose stable, translated errors for login and device discovery failures."""
    api.login.side_effect = None if login_ok else AuthenticationError
    api.get_devices.return_value = []
    api.get_devices.side_effect = failure
    result = await flow.async_step_user(CREDENTIALS.copy())
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": expected}
    api.close.assert_awaited_once_with()
    if not login_ok:
        api.get_devices.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("present", [True, False])
async def test_reauthentication(
    flow: flows.ConfigFlow, api: Mock, present: bool
) -> None:
    """Only replace credentials when the same configured device is available."""
    old_data = {**CREDENTIALS, CONF_DEVICE_ID: "device"}
    entry = Mock(entry_id="entry", data=old_data, update_listeners=[])
    entries = cast(Mock, flow.hass.config_entries)
    entries.async_get_entry.return_value = entry
    flow.context = {"source": SOURCE_REAUTH, "entry_id": "entry"}
    form = await flow.async_step_reauth(old_data)
    assert form["step_id"] == "reauth_confirm"
    api.login.assert_not_awaited()
    api.get_devices.return_value = [Mock(id="device" if present else "other-device")]
    new_credentials = {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    result = await flow.async_step_reauth_confirm(new_credentials)
    if present:
        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        entries.async_update_entry.assert_called_once()
        assert entries.async_update_entry.call_args.kwargs["data"] == {
            **new_credentials,
            CONF_DEVICE_ID: "device",
        }
        entries.async_schedule_reload.assert_called_once_with("entry")
    else:
        assert result["type"] == FlowResultType.FORM
        assert result["errors"] == {"base": "reauth_device_not_found"}
        entries.async_update_entry.assert_not_called()
        entries.async_schedule_reload.assert_not_called()
    assert entry.data == old_data
    api.close.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "mode", "interval"),
    [
        ({}, "websocket", 30),
        ({CONF_HTTP_ONLY: True}, "http_only", 30),
        ({CONF_POLL_MINUTES: "6"}, "websocket", 6),
        ({CONF_HTTP_ONLY: True, CONF_POLL_MINUTES: 6}, "http_only", 6),
        ({CONF_HTTP_ONLY: True, CONF_POLL_MINUTES: 15}, "http_only", 15),
        ({CONF_POLL_MINUTES: 15}, "websocket", 15),
        ({CONF_HTTP_ONLY: False, CONF_POLL_MINUTES: "60"}, "websocket", 60),
        ({CONF_POLL_MINUTES: "1440"}, "websocket", 1440),
        ({CONF_HTTP_ONLY: True, CONF_POLL_MINUTES: 1440}, "http_only", 1440),
        ({CONF_POLL_MINUTES: 1441}, "websocket", 30),
        ({CONF_POLL_MINUTES: 23}, "websocket", 23),
        ({CONF_POLL_MINUTES: 23.0}, "websocket", 23),
        ({CONF_POLL_MINUTES: "invalid"}, "websocket", 30),
        ({CONF_HTTP_ONLY: True, CONF_POLL_MINUTES: "invalid"}, "http_only", 30),
    ],
)
async def test_options_form(options: dict[str, Any], mode: str, interval: int) -> None:
    """Expose exactly two exclusive modes and a numeric polling interval."""
    flow = flows.GruenbeckOptionsFlow(Mock(options=options))
    result = await flow.async_step_init()
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = cast(vol.Schema, result["data_schema"])
    assert schema({}) == {
        "communication_mode": mode,
        CONF_POLL_MINUTES: interval,
    }
    selectors = {key.schema: value for key, value in schema.schema.items()}
    mode_config = selectors["communication_mode"].config
    assert mode_config["options"] == ["websocket", "http_only"]
    assert mode_config["multiple"] is False
    assert mode_config["custom_value"] is False
    assert mode_config["mode"] == "list"
    interval_config = selectors[CONF_POLL_MINUTES].config
    assert interval_config["min"] == 6
    assert interval_config["max"] == 1440
    assert interval_config["step"] == 1
    assert interval_config["mode"] == "box"
    assert interval_config["unit_of_measurement"] == "min"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["websocket", "http_only"])
@pytest.mark.parametrize("minutes", [*range(6, 61), 61, 120, 720, 1439, 1440])
async def test_options_preserve_existing_settings(mode: str, minutes: int) -> None:
    """Persist only the chosen mode and interval; keep unrelated settings."""
    original = {CONF_HTTP_ONLY: mode != "http_only", CONF_ALARM_NOTIFICATIONS: True}
    flow = flows.GruenbeckOptionsFlow(Mock(options=original.copy()))
    form = await flow.async_step_init()
    data = cast(vol.Schema, form["data_schema"])(
        {"communication_mode": mode, CONF_POLL_MINUTES: minutes}
    )
    result = await flow.async_step_init(data)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HTTP_ONLY: mode == "http_only",
        CONF_POLL_MINUTES: minutes,
        CONF_ALARM_NOTIFICATIONS: True,
    }
    assert flow._entry.options == original
    assert isinstance(result["data"][CONF_POLL_MINUTES], int)
    assert not isinstance(result["data"][CONF_POLL_MINUTES], bool)


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [5, 1441, 10.5, "invalid", None])
async def test_invalid_poll_interval(minutes: object) -> None:
    """Reject invalid submissions without changing stored options."""
    original = {CONF_HTTP_ONLY: True, CONF_POLL_MINUTES: "15"}
    flow = flows.GruenbeckOptionsFlow(Mock(options=original.copy()))
    result = await flow.async_step_init(
        {"communication_mode": "websocket", CONF_POLL_MINUTES: minutes}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_POLL_MINUTES: "invalid_poll_minutes"}
    assert flow._entry.options == original


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["login", "get_devices"])
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectionFailure, "cannot_connect"),
        (RequestTimeoutError, "cannot_connect_timeout"),
        (ClientStateError, "cannot_connect"),
        (ResponseError, "cannot_connect"),
        (ResponseStatusError, "cannot_connect"),
        (ClientError, "cannot_connect"),
        (ValidationError, "cannot_connect"),
        (ValueError, "cannot_connect"),
        (TimeoutError, "cannot_connect_timeout"),
        (AuthenticationError, "invalid_auth"),
        (RuntimeError, "unknown"),
    ],
)
async def test_discovery_errors_close_client(
    flow: flows.ConfigFlow,
    api: Mock,
    step: str,
    error: type[Exception],
    expected: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Close on either failure path and never log raw exception details."""
    getattr(api, step).side_effect = error("synthetic-secret-error")
    result = await flow.async_step_user(CREDENTIALS.copy())
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    api.close.assert_awaited_once_with()
    assert "synthetic-secret-error" not in caplog.text
    if step == "login":
        api.get_devices.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["login", "get_devices"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_cancelled_discovery_closes_client(
    flow: flows.ConfigFlow, api: Mock, step: str, cleanup_fails: bool
) -> None:
    """An actual task cancellation must still attempt cleanup and propagate."""
    started = asyncio.Event()
    pending = asyncio.Event()

    async def block() -> None:
        """Suspend the simulated cloud request until the flow is cancelled."""
        started.set()
        await pending.wait()

    getattr(api, step).side_effect = block
    if cleanup_fails:
        api.close.side_effect = RuntimeError("synthetic-cleanup-error")
    task = asyncio.create_task(flow.get_devices(CREDENTIALS.copy()))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        api.close.assert_awaited_once_with()
    finally:
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login_ok", "discovery_error", "expected"),
    [
        (True, None, "cannot_connect"),
        (False, None, "invalid_auth"),
        (True, TimeoutError, "cannot_connect_timeout"),
        (True, RuntimeError, "unknown"),
    ],
)
async def test_cleanup_error_preserves_primary_error(
    flow: flows.ConfigFlow,
    api: Mock,
    login_ok: bool,
    discovery_error: type[Exception] | None,
    expected: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Do not mask the primary failure or report success after failed cleanup."""
    api.login.side_effect = None if login_ok else AuthenticationError
    api.get_devices.return_value = [Mock(id="device", serial_number="serial")]
    api.get_devices.side_effect = discovery_error
    api.close.side_effect = RuntimeError("synthetic-cleanup-secret")
    result = await flow.async_step_user(CREDENTIALS.copy())
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    api.close.assert_awaited_once_with()
    assert "synthetic-cleanup-secret" not in caplog.text
    assert "Discovery client cleanup failed: RuntimeError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("login_ok", [True, False])
async def test_real_library_owned_http_session_closed(
    flow: flows.ConfigFlow, monkeypatch: pytest.MonkeyPatch, login_ok: bool
) -> None:
    """Use a real aiohttp session and the pinned client's actual close method."""
    client = PyGruenbeckCloud(username="test-user", password="test-password")
    device = Mock(id="device", serial_number="serial")
    monkeypatch.setattr(
        client,
        "login",
        AsyncMock(
            return_value=None, side_effect=None if login_ok else AuthenticationError
        ),
    )
    monkeypatch.setattr(client, "get_devices", AsyncMock(return_value=[device]))
    monkeypatch.setattr(flows, "PyGruenbeckCloud", Mock(return_value=client))
    # Model the session ownership established by the library's HTTP request.
    # The outer context guarantees cleanup even when testing the original bug.
    async with ClientSession(
        connector=TCPConnector(resolver=ThreadedResolver())
    ) as session:
        client.session = session
        client._close_session = True
        if login_ok:
            assert await flow.get_devices(CREDENTIALS.copy()) == [device]
        else:
            with pytest.raises(flows.InvalidAuth):
                await flow.get_devices(CREDENTIALS.copy())
        assert session.closed
        assert not client.connected


@pytest.mark.asyncio
@pytest.mark.parametrize("has_listener", [True, False])
@pytest.mark.parametrize("credentials_changed", [True, False])
async def test_reauth_schedules_only_one_reload(
    flow: flows.ConfigFlow,
    api: Mock,
    has_listener: bool,
    credentials_changed: bool,
) -> None:
    """Use the registered reload listener or an explicit reload, never both."""
    old_data = {**CREDENTIALS, CONF_DEVICE_ID: "device"}
    entry = Mock(
        entry_id="entry",
        data=old_data,
        update_listeners=[Mock()] if has_listener else [],
    )
    entries = cast(Mock, flow.hass.config_entries)
    entries.async_get_entry.return_value = entry
    flow.context = {"source": SOURCE_REAUTH, "entry_id": "entry"}
    await flow.async_step_reauth(old_data)
    api.get_devices.return_value = [Mock(id="device")]
    credentials = CREDENTIALS.copy()
    if credentials_changed:
        credentials[CONF_PASSWORD] = "new-password"
    # HA fires the entry listener only when async_update_entry changes data.
    entries.async_update_entry.return_value = credentials_changed
    result = await flow.async_step_reauth_confirm(credentials)
    assert result["reason"] == "reauth_successful"
    entries.async_update_entry.assert_called_once()
    assert entries.async_update_entry.call_args.kwargs["data"] == {
        **credentials,
        CONF_DEVICE_ID: "device",
    }
    if has_listener and credentials_changed:
        entries.async_schedule_reload.assert_not_called()
    else:
        entries.async_schedule_reload.assert_called_once_with("entry")
    api.close.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionFailure, RuntimeError])
async def test_reauth_failure_preserves_credentials(
    flow: flows.ConfigFlow,
    api: Mock,
    error: type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failed reauthentication must neither update nor reload the entry."""
    old_data = {**CREDENTIALS, CONF_DEVICE_ID: "device"}
    entry = Mock(entry_id="entry", data=old_data, update_listeners=[])
    entries = cast(Mock, flow.hass.config_entries)
    entries.async_get_entry.return_value = entry
    flow.context = {"source": SOURCE_REAUTH, "entry_id": "entry"}
    await flow.async_step_reauth(old_data)
    api.login.side_effect = error("synthetic-reauth-secret")
    result = await flow.async_step_reauth_confirm(
        {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    )
    expected = "unknown" if error is RuntimeError else "cannot_connect"
    assert result["errors"] == {"base": expected}
    api.close.assert_awaited_once_with()
    entries.async_update_entry.assert_not_called()
    entries.async_schedule_reload.assert_not_called()
    assert entry.data == old_data
    assert "synthetic-reauth-secret" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_probe", [True, False])
async def test_legacy_off_probe_option(legacy_probe: bool) -> None:
    """Keep old stored settings without exposing the obsolete probe selector."""
    flow = flows.GruenbeckOptionsFlow(
        Mock(options={CONF_REALTIME_OFF_PROBE: legacy_probe})
    )
    form = await flow.async_step_init()
    schema = cast(vol.Schema, form["data_schema"])
    data = schema({"communication_mode": "http_only"})
    assert CONF_REALTIME_OFF_PROBE not in data
    result = await flow.async_step_init(data)
    assert result["data"][CONF_REALTIME_OFF_PROBE] is legacy_probe
    assert result["data"][CONF_HTTP_ONLY] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("series", "existing", "expected"),
    [
        ("softliQ.SE", False, True),
        ("softliQ.ME", False, True),
        ("softliQ.LB", False, True),
        ("softliQ:SE", False, True),
        ("softliQ.D", False, False),
        ("softliQ.SE", True, False),
        ("unknown", False, False),
    ],
)
async def test_first_device_mode(
    flow: flows.ConfigFlow, api: Mock, series: str, existing: bool, expected: bool
) -> None:
    """Choose the default from the selected device on first setup only."""
    entries = cast(Mock, flow.hass.config_entries)
    entries.async_entries.return_value = [Mock()] if existing else []
    api.get_devices.return_value = [
        Mock(id="other", serial_number="other", series="softliQ.D"),
        Mock(id="chosen", serial_number="chosen", series=series),
    ]
    await flow.async_step_user(CREDENTIALS.copy())
    result = await flow.async_step_select_device({CONF_DEVICE_ID: "1"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert (result.get("options") or {}).get(CONF_HTTP_ONLY, False) is expected
