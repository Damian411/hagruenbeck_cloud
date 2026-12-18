"""Exercise the exported diagnostics and the pinned library cache."""
import base64
from copy import deepcopy
import json
import logging
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call

import attr
import pytest
from yarl import URL

from custom_components.gruenbeck_cloud import api_debug, diagnostics
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_HOST,
    API_SCHEME,
    DEVICE_SERIES,
)
from custom_components.gruenbeck_cloud.api.exceptions import (
    PyGruenbeckCloudResponseError,
)
from custom_components.gruenbeck_cloud.const import CONF_DEVICE_ID, DOMAIN
from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

_SERIAL = "test-serial-123"


@attr.define
class RegistryDevice:
    """Minimal attrs-based registry record for the real diagnostics exporter."""

    id: str = "registry-device"
    serial_number: str = _SERIAL


@attr.define
class RegistryEntity:
    """Representative registry entity, including a serial-bearing unique ID."""

    entity_id: str = "sensor.test"
    unique_id: str = f"{_SERIAL}_water"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_state", [True, False])
async def test_export_redacts_registry_data(
    with_state: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Redact credentials and nested serial strings without altering cached data."""
    entry_data = {
        CONF_USERNAME: "secret-user",
        CONF_PASSWORD: "secret-password",
        CONF_DEVICE_ID: f"series/{_SERIAL}",
    }
    entry_before = deepcopy(entry_data)
    entry = Mock(entry_id="entry", unique_id=_SERIAL, data=entry_data)
    entry.as_dict.return_value = {"data": deepcopy(entry_data), "unique_id": _SERIAL}
    cached = [{"status": "200", "nested": [{"note": _SERIAL.upper(), "value": 0}]}]
    original = deepcopy(cached)
    api = Mock(get_diagnostics=AsyncMock(return_value=cached))
    hass = Mock(data={DOMAIN: {"entry": Mock(api=api)}})
    registry = Mock()
    registry.async_get_device.return_value = RegistryDevice()
    monkeypatch.setattr(diagnostics.dr, "async_get", Mock(return_value=registry))
    monkeypatch.setattr(diagnostics.er, "async_get", Mock())
    monkeypatch.setattr(
        diagnostics.er,
        "async_entries_for_device",
        Mock(return_value=[RegistryEntity()]),
    )
    state = Mock()
    state.as_dict.return_value = {
        "entity_id": "sensor.test",
        "state": "0",
        "attributes": {f"key-{_SERIAL}": _SERIAL.upper()},
    }
    hass.states.get.return_value = state if with_state else None
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    serialized = json.dumps(result).lower()
    assert "secret-user" not in serialized
    assert "secret-password" not in serialized
    assert _SERIAL not in serialized
    assert result["entry"]["data"][CONF_USERNAME] == REDACTED
    assert result["entry"]["data"][CONF_PASSWORD] == REDACTED
    coordinator_data = cast(list[dict[str, Any]], result["coordinator"])
    assert coordinator_data[0]["nested"][0]["value"] == 0
    entity = result["device"]["entities"]["sensor.test"]
    assert entity["unique_id"] == f"{REDACTED}_water"
    if with_state:
        assert entity["state"]["state"] == "0"
        assert entity["state"]["attributes"] == {f"key-{REDACTED}": REDACTED}
        assert "entity_id" not in entity["state"]
    else:
        assert entity["state"] is None
    assert cached == original
    assert entry.data == entry_before
    api.get_diagnostics.assert_awaited_once_with()
    assert api.mock_calls == [call.get_diagnostics()]
    registry.async_get_device.assert_called_once_with(
        identifiers={(DOMAIN, entry_data[CONF_DEVICE_ID])}
    )


@pytest.mark.asyncio
async def test_export_without_registry_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return cached diagnostics and redact credentials without a registry device."""
    entry = Mock(entry_id="entry", unique_id=None, data={CONF_DEVICE_ID: "device"})
    entry.as_dict.return_value = {
        "data": {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}
    }
    api = Mock(get_diagnostics=AsyncMock(return_value=[]))
    hass = Mock(data={DOMAIN: {"entry": Mock(api=api)}})
    registry = Mock()
    registry.async_get_device.return_value = None
    monkeypatch.setattr(diagnostics.dr, "async_get", Mock(return_value=registry))
    monkeypatch.setattr(diagnostics.er, "async_get", Mock())
    entities = Mock()
    monkeypatch.setattr(diagnostics.er, "async_entries_for_device", entities)
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert result == {
        "entry": {"data": {CONF_USERNAME: REDACTED, CONF_PASSWORD: REDACTED}},
        "coordinator": [],
    }
    api.get_diagnostics.assert_awaited_once_with()
    entities.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("unique_id", [_SERIAL, None, "", " "])
@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
async def test_redact_identifiers_without_registry_device(
    unique_id: str | None, series: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Protect current and legacy entries even when the registry device is absent."""
    device_id = f"{series}/{_SERIAL}"
    entry_data = {
        CONF_USERNAME: "secret-user",
        CONF_PASSWORD: "secret-password",
        CONF_DEVICE_ID: device_id,
    }
    entry = Mock(entry_id="entry", unique_id=unique_id, data=entry_data)
    entry.as_dict.return_value = {
        "data": deepcopy(entry_data),
        "unique_id": unique_id,
        "title": device_id.upper(),
    }
    cached = [
        {
            "status": "200",
            "nested": {
                f"none-{_SERIAL.upper()}": None,
                f"empty-{_SERIAL}": "",
                "values": [0, False, _SERIAL.upper(), (_SERIAL,), {_SERIAL}],
            },
            "response": base64.b64encode(
                json.dumps(
                    {"note": _SERIAL.upper(), "id": device_id, "value": 0}
                ).encode()
            ),
        }
    ]
    before = deepcopy(cached)
    entry_before = deepcopy(entry.as_dict.return_value)
    api = Mock(device=None, get_diagnostics=AsyncMock(return_value=cached))
    hass = Mock(data={DOMAIN: {"entry": Mock(api=api, data=None)}})
    registry = Mock()
    registry.async_get_device.return_value = None
    monkeypatch.setattr(diagnostics.dr, "async_get", Mock(return_value=registry))
    entities = Mock()
    monkeypatch.setattr(diagnostics.er, "async_entries_for_device", entities)

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    assert "device" not in result
    assert _SERIAL not in repr(result).lower()
    assert "secret-user" not in repr(result)
    assert "secret-password" not in repr(result)
    assert result["entry"]["data"][CONF_DEVICE_ID] == REDACTED
    assert result["entry"]["title"] == REDACTED
    assert result["entry"]["unique_id"] == (
        REDACTED if unique_id == _SERIAL else unique_id
    )
    record = result["coordinator"][0]
    assert record["status"] == "200"
    assert record["nested"] == {
        f"none-{REDACTED}": None,
        f"empty-{REDACTED}": "",
        "values": [0, False, REDACTED, (REDACTED,), {REDACTED}],
    }
    assert json.loads(base64.b64decode(record["response"])) == {
        "note": REDACTED,
        "id": REDACTED,
        "value": 0,
    }
    assert cached == before
    assert entry.as_dict.return_value == entry_before
    api.get_diagnostics.assert_awaited_once_with()
    assert api.mock_calls == [call.get_diagnostics()]
    entities.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["coordinator", "api", "registry"])
async def test_legacy_serial_from_local_data(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use a known serial from local models or the registry, not a cloud query."""
    device_id = "opaque-device-456"
    entry = Mock(entry_id="entry", unique_id=None, data={CONF_DEVICE_ID: device_id})
    entry.as_dict.return_value = {"data": dict(entry.data), "unique_id": None}
    model = Mock(id=device_id, serial_number=_SERIAL)
    api = Mock(
        device=model if source == "api" else None,
        get_diagnostics=AsyncMock(return_value=[{"note": _SERIAL.upper()}]),
    )
    coordinator = Mock(api=api, data=model if source == "coordinator" else None)
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    registry = Mock()
    registry.async_get_device.return_value = (
        RegistryDevice() if source == "registry" else None
    )
    monkeypatch.setattr(diagnostics.dr, "async_get", Mock(return_value=registry))
    monkeypatch.setattr(diagnostics.er, "async_get", Mock())
    monkeypatch.setattr(
        diagnostics.er, "async_entries_for_device", Mock(return_value=[])
    )

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    assert result["entry"]["unique_id"] is None
    assert result["entry"]["data"][CONF_DEVICE_ID] == REDACTED
    assert result["coordinator"] == [{"note": REDACTED}]
    assert _SERIAL not in repr(result).lower()
    assert device_id not in repr(result)
    if source == "registry":
        assert result["device"]["serial_number"] == REDACTED
    else:
        assert "device" not in result
    assert api.mock_calls == [call.get_diagnostics()]


@pytest.mark.asyncio
async def test_missing_identifiers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Handle incomplete legacy entries without an empty replacement pattern."""
    entry = Mock(entry_id="entry", unique_id="", data={})
    entry.as_dict.return_value = {
        "data": {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        "unique_id": "",
    }
    cached = [{"status": "200", "value": 0}]
    api = Mock(device=None, get_diagnostics=AsyncMock(return_value=cached))
    hass = Mock(data={DOMAIN: {"entry": Mock(api=api, data=None)}})
    registry = Mock()
    monkeypatch.setattr(diagnostics.dr, "async_get", registry)

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    assert result == {
        "entry": {
            "data": {CONF_USERNAME: REDACTED, CONF_PASSWORD: REDACTED},
            "unique_id": "",
        },
        "coordinator": cached,
    }
    registry.assert_not_called()
    assert api.mock_calls == [call.get_diagnostics()]


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [b"not base64!", base64.b64encode(b"\xff")])
async def test_invalid_cached_response(
    response: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not export a cached response that cannot be inspected for identifiers."""
    entry = Mock(entry_id="entry", unique_id=_SERIAL, data={CONF_DEVICE_ID: _SERIAL})
    entry.as_dict.return_value = {"data": dict(entry.data), "unique_id": _SERIAL}
    cached = [{"status": "200", "response": response}]
    api = Mock(device=None, get_diagnostics=AsyncMock(return_value=cached))
    hass = Mock(data={DOMAIN: {"entry": Mock(api=api, data=None)}})
    registry = Mock()
    registry.async_get_device.return_value = None
    monkeypatch.setattr(diagnostics.dr, "async_get", Mock(return_value=registry))
    monkeypatch.setattr(diagnostics.er, "async_get", Mock())

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    assert result["coordinator"] == [{"status": "200", "response": REDACTED}]
    assert cached == [{"status": "200", "response": response}]
    assert api.mock_calls == [call.get_diagnostics()]


@pytest.mark.asyncio
async def test_library_cached_diagnostics(caplog: pytest.LogCaptureFixture) -> None:
    """Check the real retention boundary, logs and decoded export."""
    api = PyGruenbeckCloud(username="secret-user", password="secret-password")
    response = Mock(status=200, headers={"Set-Cookie": "secret-cookie"})
    response.json = AsyncMock(return_value={"access_token": "secret-token"})
    session = MagicMock()
    session.request.return_value.__aenter__.return_value = response
    api.session = session
    url = URL.build(
        scheme=API_SCHEME,
        host=API_HOST,
        path="/api/devices/secret-device/parameters",
        query={"code": "secret-code"},
    )
    headers = {"Authorization": "secret-header"}
    values = [False, 0, 1.5, None, {"password": "secret-password", "flow": 12}]
    request: dict[str, Any] = {"values": values, "pRegMo1": "08:00"}
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        await api._http_request(
            url=url.with_path("/login"), headers=headers, data={"pwd": "secret-form"}
        )
        assert not api._response_log
        response.json.side_effect = ValueError("secret-malformed")
        with pytest.raises(PyGruenbeckCloudResponseError) as error:
            await api._http_request(url=url, headers=headers)
        assert "secret-" not in str(error.value)
        assert not api._response_log
        response.json.side_effect = None
        response.json.return_value = "secret-malformed"
        await api._http_request(url=url, headers=headers)
        assert "secret-" not in repr(api._response_log)
        for index in range(26):
            payload = {"index": index, "values": values, "extra": "secret-text"}
            response.json.return_value = payload
            result_payload = await api._http_request(
                url=url, headers=headers, method="PATCH", json_data=request
            )
            assert result_payload is payload

    assert "secret-" not in caplog.text
    assert "secret-" not in repr(api._response_log)
    assert request["values"][-1]["password"] == "secret-password"
    original = deepcopy(api._response_log)
    result = await api.get_diagnostics()
    assert session.request.call_count == 29
    assert len(result) == 25
    assert "secret-" not in repr(result)
    decoded = [json.loads(base64.b64decode(item["response"])) for item in result]
    assert "secret-" not in repr(decoded)
    assert [item["index"] for item in decoded] == list(range(1, 26))
    safe = result[0]["req_json_data"]
    assert safe["pRegMo1"] == "08:00"
    assert safe["values"] == decoded[0]["values"]
    assert safe["values"][:4] == [False, 0, 1.5, None]
    assert safe["values"][-1]["flow"] == 12
    safe["values"].clear()
    assert api._response_log == original
