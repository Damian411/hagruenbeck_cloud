"""Exercise configuration and options flows with simulated cloud authentication."""
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
import voluptuous as vol

from custom_components.gruenbeck_cloud import config_flow as flows
from custom_components.gruenbeck_cloud.const import (
    CONF_ALARM_NOTIFICATIONS,
    CONF_DEVICE_ID,
    CONF_HTTP_ONLY,
    CONF_POLL_MINUTES,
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
    api = Mock(login=AsyncMock(return_value=True), get_devices=AsyncMock())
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


@pytest.mark.asyncio
async def test_duplicate_device(flow: flows.ConfigFlow, api: Mock) -> None:
    """Reject an existing serial instead of creating a second config entry."""
    api.get_devices.return_value = [Mock(id="device", serial_number="serial")]
    entries = cast(Mock, flow.hass.config_entries)
    entries.async_entry_for_domain_unique_id.return_value = Mock(source=SOURCE_USER)
    with pytest.raises(AbortFlow) as exc:
        await flow.async_step_user(CREDENTIALS.copy())
    assert exc.value.reason == "already_configured"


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
    api.login.return_value = login_ok
    api.get_devices.return_value = []
    api.get_devices.side_effect = failure
    result = await flow.async_step_user(CREDENTIALS.copy())
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": expected}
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "mode", "interval"),
    [
        ({}, "websocket", "6"),
        ({CONF_HTTP_ONLY: True, CONF_POLL_MINUTES: 15}, "http_only", "15"),
        ({CONF_HTTP_ONLY: False, CONF_POLL_MINUTES: "60"}, "websocket", "60"),
        ({CONF_POLL_MINUTES: "invalid"}, "websocket", "6"),
    ],
)
async def test_options_form(options: dict[str, Any], mode: str, interval: str) -> None:
    """Expose exactly two exclusive modes and the four allowed intervals."""
    flow = flows.GruenbeckOptionsFlow(Mock(options=options))
    result = await flow.async_step_init()
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = cast(vol.Schema, result["data_schema"])
    assert schema({}) == {"communication_mode": mode, CONF_POLL_MINUTES: interval}
    selectors = {key.schema: value for key, value in schema.schema.items()}
    for key, choices in (
        ("communication_mode", ["websocket", "http_only"]),
        (CONF_POLL_MINUTES, ["6", "15", "30", "60"]),
    ):
        assert selectors[key].config["options"] == choices
        assert selectors[key].config["multiple"] is False
        assert selectors[key].config["custom_value"] is False
        assert selectors[key].config["mode"] == "list"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["websocket", "http_only"])
@pytest.mark.parametrize("minutes", ["6", "15", "30", "60"])
async def test_options_preserve_existing_settings(mode: str, minutes: str) -> None:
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
