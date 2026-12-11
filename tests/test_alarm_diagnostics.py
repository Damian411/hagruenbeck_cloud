"""Test the allowlisted HTTP alarm diagnostics."""
from copy import deepcopy
import logging
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.gruenbeck_cloud import (
    alarm_diagnostics as diagnostics,
    coordinator as cloud,
)


@pytest.mark.parametrize("endpoint", ["", "update"])
def test_alarm_diagnostics_fields(
    endpoint: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Preserve raw status values and omit identifying or free-text data."""
    data = {
        "estatus": 26,
        "hasError": True,
        "msaltrange": True,
        "access_token": "secret-token",
        "password": "secret-password",
        "id": "secret-device",
        "errors": [
            {
                "errorCode": 26,
                "isResolved": True,
                "type": "warning",
                "message": "secret-message",
                "description": "secret-description",
                "date": "secret-date",
            }
        ],
    }
    original = deepcopy(data)
    with caplog.at_level(logging.DEBUG, logger=diagnostics.__name__):
        diagnostics.log_alarm_diagnostics(endpoint, data)
    assert data == original
    assert len(caplog.records) == 1
    args = caplog.records[0].args
    assert isinstance(args, tuple)
    source, snapshot = args
    assert isinstance(snapshot, dict)
    assert source == ("device_info" if endpoint == "" else "/update")
    assert snapshot == {
        "estatus": 26,
        "hasError": True,
        "hasWarning": "<missing>",
        "msaltrange": True,
        "errorCode": "<missing>",
        "errors": [{"errorCode": 26, "isResolved": True, "type": "warning"}],
    }
    assert snapshot["msaltrange"] is True
    assert "secret-" not in caplog.text


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({}, "<missing>"),
        ({"errors": None}, None),
        ({"errors": []}, []),
        ({"errors": "secret-history"}, "<invalid>"),
        (
            {"errors": ["secret-entry", {"errorCode": "secret-code"}]},
            [
                "<invalid>",
                {
                    "errorCode": "<invalid>",
                    "isResolved": "<missing>",
                    "type": "<missing>",
                },
            ],
        ),
    ],
)
def test_alarm_history_states(
    data: dict[str, Any], expected: object, caplog: pytest.LogCaptureFixture
) -> None:
    """Distinguish missing, empty, null and malformed alarm lists."""
    with caplog.at_level(logging.DEBUG, logger=diagnostics.__name__):
        diagnostics.log_alarm_diagnostics("", data)
    args = caplog.records[0].args
    assert isinstance(args, tuple)
    snapshot = args[1]
    assert isinstance(snapshot, dict)
    assert snapshot["errors"] == expected
    assert "secret-" not in caplog.text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        (0, 0),
        (7, 7),
        (None, None),
        ("secret-status", "<invalid>"),
        (float("nan"), "<invalid>"),
    ],
)
def test_status_value_types(value: object, expected: object) -> None:
    """Keep Boolean, numeric and null values distinct."""
    result = diagnostics._status_value({"msaltrange": value}, "msaltrange")
    assert result == expected
    assert type(result) is type(expected)


def test_invalid_alert_type(caplog: pytest.LogCaptureFixture) -> None:
    """Unexpected alert types are never emitted verbatim."""
    data = {"errors": [{"type": "secret-type", "isResolved": False}]}
    with caplog.at_level(logging.DEBUG, logger=diagnostics.__name__):
        diagnostics.log_alarm_diagnostics("", data)
    args = caplog.records[0].args
    assert isinstance(args, tuple)
    snapshot = args[1]
    assert isinstance(snapshot, dict)
    errors = snapshot["errors"]
    assert isinstance(errors, list)
    alert = errors[0]
    assert isinstance(alert, dict)
    assert alert["type"] == "<invalid>"
    assert alert["isResolved"] is False
    assert "secret-type" not in caplog.text


def test_diagnostics_ignore_other_endpoints(caplog: pytest.LogCaptureFixture) -> None:
    """Do not log parameters, histories or arbitrary endpoint names."""
    with caplog.at_level(logging.DEBUG, logger=diagnostics.__name__):
        diagnostics.log_alarm_diagnostics("parameters", {"hasError": True})
        diagnostics.log_alarm_diagnostics("secret-endpoint", {})
    assert not caplog.records


def test_diagnostics_disabled(caplog: pytest.LogCaptureFixture) -> None:
    """Normal logging does not emit diagnostics."""
    with caplog.at_level(logging.INFO, logger=diagnostics.__name__):
        diagnostics.log_alarm_diagnostics("update", {"estatus": 26})
    assert not caplog.records


def test_invalid_response(caplog: pytest.LogCaptureFixture) -> None:
    """Do not log unexpected response bodies."""
    with caplog.at_level(logging.DEBUG, logger=diagnostics.__name__):
        diagnostics.log_alarm_diagnostics("update", "secret-response")
    assert caplog.messages == ["Alarm diagnostics [/update]: <invalid response>"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["", "update"])
async def test_existing_request_is_reused(
    endpoint: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Capture the raw response before parsing, with exactly one API call."""
    data = {"estatus": 26, "hasError": True, "msaltrange": True}
    device = Mock(water=None, salt=None)
    request = AsyncMock(return_value=data)
    monkeypatch.setattr(cloud.PyGruenbeckCloud, "_get_device_infos_request", request)
    api = cloud._GruenbeckCloudApi(username="test", password="test")
    with caplog.at_level(logging.DEBUG, logger=diagnostics.__name__):
        result = await api._get_device_infos_request(device, endpoint)
    request.assert_awaited_once_with(device, endpoint)
    assert result == data
    args = caplog.records[0].args
    assert isinstance(args, tuple)
    snapshot = args[1]
    assert isinstance(snapshot, dict)
    assert snapshot["estatus"] == 26
