"""Regression tests for sanitized cloud API logging."""
from copy import deepcopy
import json
import logging
from unittest.mock import AsyncMock, MagicMock, Mock

from aiohttp import WSMsgType
import pytest
from yarl import URL

from custom_components.gruenbeck_cloud import api_debug, coordinator as cloud
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_HOST,
    API_SCHEME,
    DEVICE_SERIES,
)


def _url(path: str) -> URL:
    """Build a device URL with deliberately sensitive path/query data."""
    return URL.build(
        scheme=API_SCHEME,
        host=API_HOST,
        path=path,
        query={"access_token": "secret-query"},
    )


def _http_log(path: str, payload: object) -> None:
    """Emit the actual payload record used by the pinned library."""
    api_debug.API_LOGGER.debug(
        "Response from URL %s with status %d was %s", _url(path), 200, payload
    )


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("/api/devices", "/devices"),
        ("/api/devices/secret-device/", "device_info"),
        ("/api/devices/secret-device/update", "/update"),
        ("/api/devices/secret-device/parameters", "/parameters"),
        ("/api/devices/secret-device/measurements/water", "/measurements/water"),
        ("/api/devices/secret-device/measurements/salt", "/measurements/salt"),
        (
            "/api/devices/secret-device/measurements/history-values",
            "/measurements/history-values",
        ),
        ("/api/devices/secret-device/realtime/enter", "/realtime/enter"),
        ("/api/devices/secret-device/realtime/refresh", "/realtime/refresh"),
        ("/api/devices/secret-device/realtime/leave", "/realtime/leave"),
        ("/api/devices/secret-device/regenerate", "/regenerate"),
        ("/api/devices/secret-device/activate-boost-mode", "/activate-boost-mode"),
    ],
)
def test_device_response_fields(
    path: str, source: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Cover device listing, parameters, histories and realtime HTTP paths."""
    data = {
        "estatus": 26,
        "hasError": False,
        "msaltrange": True,
        "unknownMeasurement": 3.75,
        "errors": [{"errorCode": 26, "isResolved": True, "type": "warning"}],
        "history": [{"date": "2026-12-11", "value": 0, "missingValue": None}],
        "serialNumber": "secret-serial",
        "name": "secret-name",
        "regMo1": "2026-12-11T03:00:00",
    }
    original = deepcopy(data)
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        _http_log(path, data)
    assert data == original
    assert len(caplog.records) == 1
    args = caplog.records[0].args
    assert isinstance(args, tuple)
    assert args[:2] == (source, 200)
    snapshot = args[2]
    assert isinstance(snapshot, dict)
    assert snapshot == {
        **data,
        "serialNumber": "<redacted>",
        "name": "<redacted>",
    }
    assert snapshot["msaltrange"] is True
    assert snapshot["hasError"] is False
    assert "secret-" not in caplog.text


@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        ("/", "device_info"),
        ("/update", "/update"),
        ("/parameters", "/parameters"),
        ("/measurements/water", "/measurements/water"),
        ("/measurements/salt", "/measurements/salt"),
        ("/measurements/history-values", "/measurements/history-values"),
        ("/realtime/enter", "/realtime/enter"),
        ("/realtime/refresh", "/realtime/refresh"),
        ("/realtime/leave", "/realtime/leave"),
        ("/regenerate", "/regenerate"),
        ("/activate-boost-mode", "/activate-boost-mode"),
    ],
)
def test_series_prefixed_device_id(
    series: str, suffix: str, source: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Log the observed series/serial ID format without exposing either ID part."""
    path = f"/api/devices/{series}/secret-device{suffix}"
    data = {
        "id": f"{series}/secret-device",
        "serialNumber": "secret-device",
        "msaltrange": False,
        "unknownMeasurement": 42,
        "errors": [{"errorCode": 26, "isResolved": True}],
    }
    original = deepcopy(data)
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        api_debug.API_LOGGER.debug(
            "Requesting URL %s with method %s", _url(path), "GET"
        )
        _http_log(path, data)
    assert data == original
    assert len(caplog.records) == 2
    assert f"API diagnostics [HTTP timing] GET {source} status=200" in caplog.text
    args = caplog.records[1].args
    assert isinstance(args, tuple)
    assert args[:2] == (source, 200)
    assert args[2] == {**data, "id": "<redacted>", "serialNumber": "<redacted>"}
    assert "secret-" not in caplog.text
    assert series not in caplog.text


@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
@pytest.mark.parametrize(
    "suffix",
    ["/unknown", "/oauth/token", "/realtime/negotiate", "/nested/update"],
)
def test_unknown_series_prefixed_endpoint(
    series: str, suffix: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Do not allow unknown endpoints just because the ID contains a slash."""
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        _http_log(f"/api/devices/{series}/secret-device{suffix}", {"value": 42})
    assert not caplog.records


@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
def test_incomplete_series_prefixed_id(
    series: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Reject incomplete IDs and ambiguous paths instead of logging their bodies."""
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        for suffix in ("", "/", "/unknown", "//update"):
            _http_log(f"/api/devices/{series}{suffix}", {"value": 42})
    assert not caplog.records


@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
def test_model_independent_payload(series: str) -> None:
    """Preserve technical series labels without branching by device model."""
    assert api_debug.redact_payload({"series": series, "newValue": 17}) == {
        "series": series,
        "newValue": 17,
    }


def test_nested_redaction() -> None:
    """Remove sensitive fields, dynamic identifiers and arbitrary text recursively."""
    data = {
        "nested": [
            {
                "ACCESS_TOKEN": "secret-token",
                "Password": "secret-password",
                "id": 123456,
                "sncu": 654321,
                "pMailAdress": "secret-mail@example.org",
                "pTelnr": 1234567,
                "pname": "secret-person",
                "purlCloud1": "https://secret-host.example.org",
                "streetAddress": ["secret-street", 23],
                "deliveryAdress": 1234567,
                "newText": "Bearer secret-unexpected",
                "errorCode": 26,
                "unknownNumber": 42,
                "numericList": [0, False, None, 1.5],
            },
            {"BS123456789": {"mflow1": 0}, "secret@example.org": 1},
        ]
    }
    original = deepcopy(data)
    safe = api_debug.redact_payload(data)
    assert data == original
    assert safe == {
        "nested": [
            {
                "ACCESS_TOKEN": "<redacted>",
                "Password": "<redacted>",
                "id": "<redacted>",
                "sncu": "<redacted>",
                "pMailAdress": "<redacted>",
                "pTelnr": "<redacted>",
                "pname": "<redacted>",
                "purlCloud1": "<redacted>",
                "streetAddress": "<redacted>",
                "deliveryAdress": "<redacted>",
                "newText": "<redacted>",
                "errorCode": 26,
                "unknownNumber": 42,
                "numericList": [0, False, None, 1.5],
            },
            {"<redacted key 0>": "<redacted>", "<redacted key 1>": "<redacted>"},
        ]
    }


def test_technical_strings_and_history() -> None:
    """Retain validated dates, times, versions and alarm categories."""
    data = [
        {"date": "2026-12-11T01:02:03.1234567Z", "value": 14},
        {
            "pdate": "2026.12.11",
            "mendreg1": "03:24",
            "swVersion": "0004.0230",
            "hwVersionCl": "00000007",
            "timeZone": "+00:00",
            "type": "warning",
            "startUp": "",
        },
    ]
    assert api_debug.redact_payload(data) == data
    assert api_debug.redact_payload({"date": "secret-date"}) == {"date": "<redacted>"}


def test_auth_and_unknown_records_are_not_forwarded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Exclude auth, negotiation, unknown endpoints and arbitrary library records."""
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        for url in (
            URL("https://login.example.org/oauth2/token?secret-query=1"),
            URL("https://signalr.example.org/client/negotiate"),
            _url("/api/negotiate"),
            _url("/api/devices/secret-device/unknown"),
            _url("/api/devices/secret-device/unknown/update"),
            _url("/api/devices/unknown-series/secret-device/update"),
        ):
            api_debug.API_LOGGER.debug(
                "Response from URL %s with status %d was %s",
                url,
                200,
                {"access_token": "secret-token"},
            )
        api_debug.API_LOGGER.debug("Requesting URL %s", "secret-url")
        api_debug.API_LOGGER.debug("Unknown message: %s", {"password": "secret"})
    assert not caplog.records


def test_library_warnings_and_errors_are_safe(caplog: pytest.LogCaptureFixture) -> None:
    """Retain known warning/status information without exposing raw records."""
    with caplog.at_level(logging.INFO, logger=api_debug.__name__):
        api_debug.API_LOGGER.error(
            "Response status code for https://example.org/secret-id is 500, "
            "we expected one of [200]."
        )
        api_debug.API_LOGGER.warning("secret-header: %s", "secret-value")
        api_debug.API_LOGGER.error("Unable to login")
    assert caplog.messages == [
        "Cloud HTTP request failed: status=500",
        "Cloud library reported a problem (raw details suppressed)",
        "Unable to login to Grünbeck Cloud",
    ]


def test_debug_disabled(caplog: pytest.LogCaptureFixture) -> None:
    """Normal logging does not emit any payload data."""
    with caplog.at_level(logging.INFO, logger=api_debug.__name__):
        _http_log("/api/devices/secret-device/update", {"mflow1": 7})
        api_debug.API_LOGGER.debug("WebSocket Message received: %s", '{"type":6}')
    assert not caplog.records


def test_non_json_and_websocket_frames(caplog: pytest.LogCaptureFixture) -> None:
    """Mask malformed data and sanitize each SignalR frame independently."""
    payload = {
        "type": 1,
        "target": "SendMessageToDevice",
        "arguments": [{"id": "secret-serial", "mflow1": 1.5, "newField": False}],
    }
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        _http_log("/api/devices/secret-device/update", "secret-text")
        api_debug.API_LOGGER.debug(
            "WebSocket Message received: %s",
            json.dumps(payload) + '\x1e{"type":6}\x1esecret-invalid\x1e',
        )
    assert len(caplog.records) == 4
    snapshot = caplog.records[1].args
    assert isinstance(snapshot, dict)
    assert snapshot == {
        "type": 1,
        "target": "SendMessageToDevice",
        "arguments": [{"id": "<redacted>", "mflow1": 1.5, "newField": False}],
    }
    assert "{'type': 6}" in caplog.text
    assert "<invalid JSON frame>" in caplog.text
    assert "<non-JSON response>" in caplog.text
    assert "secret-" not in caplog.text


@pytest.mark.parametrize("http_only", [True, False])
def test_coordinator_uses_same_safe_logger(http_only: bool) -> None:
    """Use a registered, copyable logger in both communication modes."""
    coordinator = Mock(
        http_only=http_only,
        config_entry=Mock(data={"username": "test", "password": "test"}),
    )
    api = cloud.GruenbeckCloudCoordinator._create_api(coordinator)
    assert api.logger is api_debug.API_LOGGER
    assert deepcopy(api.logger) is api.logger


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/devices/secret-device/update",
        *(
            f"/api/devices/{series}/secret-device/update"
            for series in sorted(DEVICE_SERIES.values())
        ),
    ],
)
async def test_real_library_http_request(
    path: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Log the existing library response without another network request."""
    data = {"unknownMeasurement": 13, "name": "secret-name"}
    response = Mock(status=200, json=AsyncMock(return_value=data))
    response.text = AsyncMock(return_value=json.dumps(data))
    response.headers = {}
    context = MagicMock()
    context.__aenter__.return_value = response
    session = Mock()
    session.request.return_value = context
    api = PyGruenbeckCloud(username="test", password="test")
    api.logger = api_debug.API_LOGGER
    api.session = session
    url = _url(path)
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        result = await api._http_request(url=url, headers={})
    assert result is data
    session.request.assert_called_once()
    assert "API diagnostics [HTTP timing] GET /update status=200" in caplog.text
    assert "'unknownMeasurement': 13" in caplog.text
    assert caplog.text.count("[UPDATE_SUMMARY] 0/2 changed") == 1
    assert "[NEW_CLOUD_FIELD] /update: unknownMeasurement=13" in caplog.text
    assert "secret-" not in caplog.text


@pytest.mark.asyncio
async def test_real_library_websocket_listener(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log before model decoding and preserve the original listener callback."""
    payload = {"type": 1, "arguments": [{"id": "secret-id", "newValue": 42}]}
    api = PyGruenbeckCloud(username="test", password="test")
    api.logger = api_debug.API_LOGGER
    device = Mock()
    device.update_from_ws_response.return_value = device
    await api.set_device(device, init=False)
    socket = Mock(closed=False)

    async def receive() -> Mock:
        """Return exactly one message to the existing listener."""
        socket.closed = True
        return Mock(type=WSMsgType.TEXT, data=json.dumps(payload) + "\x1e")

    socket.receive = AsyncMock(side_effect=receive)
    api._ws_client = socket
    callback = Mock()
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        await api.listen(callback=callback)
    socket.receive.assert_awaited_once()
    device.update_from_ws_response.assert_called_once_with(data=payload)
    callback.assert_called_once_with(device)
    assert "'newValue': 42" in caplog.text
    assert "secret-" not in caplog.text
    assert "secret-" not in repr(api._response_log)
    records = await api.get_diagnostics()
    assert records[0]["ws_data"]["arguments"][0]["newValue"] == 42
    assert "secret-" not in repr(records)


def test_failed_redaction_drops_record(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken diagnostic must never expose the original API record."""
    monkeypatch.setattr(
        api_debug, "redact_payload", Mock(side_effect=RuntimeError("secret-error"))
    )
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        _http_log("/api/devices/secret-device/update", {"password": "secret-value"})
    assert not caplog.records


def test_websocket_counts_and_scope(caplog: pytest.LogCaptureFixture) -> None:
    """Separate protocol pings from observed device-data frames per listener."""
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        with api_debug.observe_websocket():
            api_debug.API_LOGGER.debug("WebSocket Message received: %s", '{"type":6}')
            assert not api_debug.websocket_data_frame_observed()
            api_debug.API_LOGGER.debug(
                "WebSocket Message received: %s",
                json.dumps(
                    {
                        "type": 1,
                        "target": "SendMessageToDevice",
                        "arguments": [{"id": "secret-id", "mflow1": 0}],
                    }
                ),
            )
            assert api_debug.websocket_data_frame_observed()
        assert api_debug.websocket_data_frame_observed()
    assert "'observed_pings': 1" in caplog.text
    assert "'observed_data_frames': 1" in caplog.text
    assert "API diagnostics [WebSocket end]" in caplog.text
    assert "secret-" not in caplog.text


@pytest.mark.parametrize(
    ("payload", "marker"),
    [
        ({}, "{}"),
        ([], "[]"),
        ("", "<empty response>"),
        ("OK", "OK"),
        (False, "False"),
        (None, "None"),
        ("secret-body", "<redacted>"),
        ("{secret-invalid", "<redacted>"),
        (
            '{"active":false,"token":"secret-token"}',
            "{'active': False, 'token': '<redacted>'}",
        ),
        (
            {"data": [{"value": 0, "serialNumber": "secret-serial"}]},
            "{'data': [{'value': 0, 'serialNumber': '<redacted>'}]}",
        ),
    ],
)
def test_off_probe_diagnostics(
    payload: object, marker: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Show sanitized off responses alongside status and timing."""
    path = "/api/devices/secret-device/realtime/off"
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        api_debug.API_LOGGER.debug(
            "Requesting URL %s with method %s", _url(path), "POST"
        )
        _http_log(path, payload)
    assert "POST /realtime/off status=200 elapsed=" in caplog.text
    assert f"[HTTP /realtime/off] status=200: {marker}" in caplog.text
    assert "secret-" not in caplog.text


def test_history_values_date_keys_and_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Preserve dated usage buckets without exposing other dynamic keys or secrets."""
    path = "/api/devices/secret-device/measurements/history-values"
    payload = {
        "values": {
            "days": {
                "2026-12-22T00:00:00Z": {
                    "waterUsage": 42,
                    "saltUsage": 0,
                    "serialNumber": "secret-serial",
                },
                "123456789": {"waterUsage": 9},
            },
            "months": {"2026-12-01": {"waterUsage": 123}},
            "years": {"2026-01-01": {"saltUsage": 456}},
        },
        "2026-12-22": {"waterUsage": 999},
        "accessToken": "secret-token",
    }
    original = deepcopy(payload)
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        _http_log(path, payload)
    record = api_debug.diagnostic_record(_url(path), "GET", 200, None, payload)
    assert record is not None
    response = record["response"]
    assert isinstance(response, str)
    snapshot = json.loads(response)
    assert snapshot["values"]["days"]["2026-12-22T00:00:00Z"] == {
        "waterUsage": 42,
        "saltUsage": 0,
        "serialNumber": "<redacted>",
    }
    assert snapshot["values"]["months"]["2026-12-01"] == {"waterUsage": 123}
    assert snapshot["values"]["years"]["2026-01-01"] == {"saltUsage": 456}
    assert "123456789" not in caplog.text
    assert "secret-" not in caplog.text
    assert "2026-12-22" not in snapshot
    args = caplog.records[-1].args
    assert isinstance(args, tuple)
    assert args[2] == snapshot
    assert payload == original
    other = api_debug.safe_response("/measurements/water", payload)
    assert isinstance(other, dict)
    assert "2026-12-22T00:00:00Z" not in other["values"]["days"]


def test_history_values_unsupported_endpoint_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Expose the status of an unsupported endpoint without leaking its URL."""
    url = _url("/api/devices/secret-device/measurements/history-values")
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        api_debug.API_LOGGER.debug(
            "Response from URL %s with status %d was %s",
            url,
            404,
            {"message": "secret-device"},
        )
    assert "HTTP /measurements/history-values] status=404" in caplog.text
    assert "secret-" not in caplog.text


def test_http_measurement_summary(caplog: pytest.LogCaptureFixture) -> None:
    """Emit one summary for each response and compare only safe known fields."""
    summary = api_debug.HttpMeasurementSummary()
    refresh = _url("/api/devices/secret-device/realtime/refresh")
    update = _url("/api/devices/secret-device/update")
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(refresh, {"mflow1": 1, "mflow2": 0, "name": "secret-old"})
        summary.observe(update, {"mflow1": 10, "mflow2": 0})
        summary.observe(refresh, {})
        summary.observe(
            refresh,
            {
                "mflow1": 2,
                "mflow2": 3,
                "name": "secret-new",
                "mendreg1": "secret-text",
            },
        )
        summary.observe(update, {"mflow1": 10, "mflow2": 0})
        summary.observe(update, {"mflow1": 11, "mflow2": None})
        summary.observe(update, {"mflow2": 4})
        summary.observe(refresh, "")
        summary.observe(_url("/api/devices/secret-other/update"), {"mflow1": 99})
        summary.observe(_url("/api/devices/secret-device/parameters"), {"mflow1": 0})

    assert [record.getMessage() for record in caplog.records] == [
        "[REFRESH_SUMMARY] 0/3 changed",
        "[UPDATE_SUMMARY] 0/2 changed",
        "[REFRESH_SUMMARY] 0/0 changed",
        "[REFRESH_SUMMARY] 2/4 changed; mflow1 1 -> 2, mflow2 0 -> 3",
        "[UPDATE_SUMMARY] 0/2 changed",
        "[UPDATE_SUMMARY] 1/2 changed; mflow1 10 -> 11",
        "[UPDATE_SUMMARY] 1/1 changed; mflow2 0 -> 4",
        "[REFRESH_SUMMARY] 0/0 changed",
        "[UPDATE_SUMMARY] 0/1 changed",
    ]
    assert "secret-" not in caplog.text


def test_http_measurement_summary_debug_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Do not maintain stale diagnostic baselines when debug logging is disabled."""
    summary = api_debug.HttpMeasurementSummary()
    update = _url("/api/devices/secret-device/update")
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(update, {"mflow1": 1})
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=api_debug.__name__):
        summary.observe(update, {"mflow1": 2})
    assert not caplog.records
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(update, {"mflow1": 3})
    assert [record.getMessage() for record in caplog.records] == [
        "[UPDATE_SUMMARY] 0/1 changed"
    ]



def test_new_cloud_fields_per_device_and_source(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Discover unknown fields on first observation, even after an empty poll."""
    summary = api_debug.HttpMeasurementSummary()
    update = _url("/api/devices/secret-device/update")
    refresh = _url("/api/devices/secret-device/realtime/refresh")
    other = _url("/api/devices/secret-other/update")
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(update, {"mflow1": 1})
        summary.observe(update, {"mflow1": 2, "mpressure": 3.8})
        summary.observe(update, {})
        summary.observe(update, {"mpressure": 4.2})
        summary.observe(refresh, {"mpressure": 4.2})
        summary.observe(other, {"mpressure": 5})
        summary.observe(
            _url("/api/devices/secret-device/parameters"), {"mpressure": 6}
        )

    messages = [record.getMessage() for record in caplog.records]
    assert [m for m in messages if "[NEW_CLOUD_FIELD]" in m] == [
        "[NEW_CLOUD_FIELD] /update: mpressure=3.8",
        "[NEW_CLOUD_FIELD] /realtime/refresh: mpressure=4.2",
        "[NEW_CLOUD_FIELD] /update: mpressure=5",
    ]
    assert "[UPDATE_SUMMARY] 1/2 changed; mflow1 1 -> 2" in messages
    assert len([m for m in messages if "[UPDATE_SUMMARY]" in m]) == 5
    assert len([m for m in messages if "[REFRESH_SUMMARY]" in m]) == 1
    assert "secret-" not in caplog.text


def test_new_cloud_fields_privacy(caplog: pytest.LogCaptureFixture) -> None:
    """Keep unknown text and nested data private and skip sensitive keys."""
    summary = api_debug.HttpMeasurementSummary()
    payload = {
        "mflow1": 1,
        "isRegistered": True,
        "register": True,
        "iothub-enqueuedtime": "2026-12-11T00:00:00",
        "newNumber": 0,
        "newFlag": False,
        "newNull": None,
        "newText": "secret-text",
        "newObject": {"value": "secret-nested"},
        "newList": ["secret-list"],
        "newNaN": float("nan"),
        "futureToken": 123456,
        "serialNumber": "secret-serial",
        "BS123456789": 99,
        "secret@example.org": 42,
    }
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(_url("/api/devices/secret-device/update"), payload)

    assert [record.getMessage() for record in caplog.records] == [
        "[UPDATE_SUMMARY] 0/15 changed",
        "[NEW_CLOUD_FIELD] /update: newNumber=0",
        "[NEW_CLOUD_FIELD] /update: newFlag=False",
        "[NEW_CLOUD_FIELD] /update: newNull=None",
        "[NEW_CLOUD_FIELD] /update: newText='<redacted>'",
        "[NEW_CLOUD_FIELD] /update: newObject='<redacted>'",
        "[NEW_CLOUD_FIELD] /update: newList='<redacted>'",
        "[NEW_CLOUD_FIELD] /update: newNaN='<redacted>'",
    ]
    assert "secret-" not in caplog.text
    assert payload["newText"] == "secret-text"
    assert payload["newObject"] == {"value": "secret-nested"}


def test_new_cloud_fields_debug_only(caplog: pytest.LogCaptureFixture) -> None:
    """Keep discovery history across debug toggles, not across client instances."""
    summary = api_debug.HttpMeasurementSummary()
    update = _url("/api/devices/secret-device/update")
    with caplog.at_level(logging.INFO, logger=api_debug.__name__):
        summary.observe(update, {"newField": 1})
    assert not caplog.records
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(update, {"newField": 2})
    with caplog.at_level(logging.INFO, logger=api_debug.__name__):
        summary.observe(update, {"newField": 3})
    with caplog.at_level(logging.DEBUG, logger=api_debug.__name__):
        summary.observe(update, {"newField": 4})
        api_debug.HttpMeasurementSummary().observe(update, {"newField": 5})

    assert [
        record.getMessage()
        for record in caplog.records
        if "[NEW_CLOUD_FIELD]" in record.getMessage()
    ] == [
        "[NEW_CLOUD_FIELD] /update: newField=2",
        "[NEW_CLOUD_FIELD] /update: newField=5",
    ]
