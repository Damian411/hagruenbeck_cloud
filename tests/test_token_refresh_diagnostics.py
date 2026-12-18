"""Verify authentication diagnostics without exposing authentication data."""
import asyncio
from datetime import datetime, timedelta
import json
import logging
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from custom_components.gruenbeck_cloud import (
    api_debug,
    config_flow as flows,
    coordinator as cloud,
)
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ResponseError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import GruenbeckAuthToken
from custom_components.gruenbeck_cloud.auth_diagnostics import DiagnosticGruenbeckCloud

_LOGGER = "custom_components.gruenbeck_cloud"


def _marker(label: str, status: str) -> str:
    """Build the fixed diagnostic marker used in assertions."""
    return f"Runtime diagnostics [{label}]: {{'status': '{status}'"


def _assert_status(
    caplog: pytest.LogCaptureFixture, label: str, status: str, count: int = 1
) -> None:
    """Check operation and outcome without matching unrelated diagnostics."""
    marker = _marker(label, status)
    assert sum(message.startswith(marker) for message in caplog.messages) == count


def _assert_private(caplog: pytest.LogCaptureFixture) -> None:
    """Protect tokens, tenant, cookies and raw exception messages."""
    assert "secret-" not in caplog.text
    assert "/oauth2/v2.0/token" not in caplog.text


def _payload() -> dict[str, str | int]:
    """Supply synthetic successful token response data."""
    now = datetime.now()
    return {
        "access_token": "secret-new-access",
        "refresh_token": "secret-new-refresh",
        "not_before": int(now.timestamp()),
        "expires_on": int((now + timedelta(hours=1)).timestamp()),
        "expires_in": 3600,
    }


def _client(remaining_minutes: int) -> cloud._GruenbeckCloudApi:
    """Set up a synthetic token and the production privacy filter."""
    api = cloud._GruenbeckCloudApi("secret-user", "secret-password")
    api.logger = api_debug.API_LOGGER
    now = datetime.now()
    api._auth_token = GruenbeckAuthToken(
        access_token="secret-old-access",
        refresh_token="secret-old-refresh",
        not_before=now - timedelta(hours=1),
        expires_on=now + timedelta(minutes=remaining_minutes),
        expires_in=3600,
        tenant="/secret-tenant",
    )
    return api


def _session(payload: object, status: int = 200) -> Mock:
    """Mock the transport while exercising the actual library HTTP method."""
    response = Mock(
        status=status,
        json=AsyncMock(return_value=payload),
        text=AsyncMock(return_value=json.dumps(payload)),
        headers={"Set-Cookie": "secret-cookie"},
        cookies={},
    )
    context = MagicMock()
    context.__aenter__.return_value = response
    return Mock(request=Mock(return_value=context))


def test_configuration_uses_diagnostic_client() -> None:
    """Use the same diagnostics for configuration and runtime clients."""
    assert flows.PyGruenbeckCloud is DiagnosticGruenbeckCloud
    assert isinstance(_client(30), DiagnosticGruenbeckCloud)


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining_minutes", [-1, 5, 30])
async def test_token_refresh_diagnostics(
    remaining_minutes: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Log renewal attempts and success, but not repeated cached-token reads."""
    api = _client(remaining_minutes)
    session = _session(_payload())
    api.session = session
    expected_requests = int(remaining_minutes < 10)
    expected_token = "secret-new-access" if expected_requests else "secret-old-access"
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        assert await api._get_web_access_token() == expected_token
        assert await api._get_web_access_token() == expected_token
    assert session.request.call_count == expected_requests
    _assert_status(caplog, "access token refresh", "started", expected_requests)
    _assert_status(caplog, "access token refresh", "succeeded", expected_requests)
    _assert_status(caplog, "access token refresh", "failed", 0)
    _assert_private(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "payload", "error_type"),
    [
        (401, {"error": "secret-rejected"}, ResponseStatusError),
        (200, [], ResponseError),
        (200, {}, ResponseError),
    ],
)
async def test_refresh_response_failure(
    status: int,
    payload: object,
    error_type: type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Report HTTP rejection and invalid successful HTTP responses as failures."""
    api = _client(-1)
    session = _session(payload, status)
    api.session = session
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        with pytest.raises(error_type):
            await api._get_web_access_token()
    session.request.assert_called_once()
    _assert_status(caplog, "access token refresh", "started")
    _assert_status(caplog, "access token refresh", "failed")
    _assert_status(caplog, "access token refresh", "succeeded", 0)
    assert f"'error_type': '{error_type.__name__}'" in caplog.text
    if status == 401:
        assert "Cloud HTTP request failed: status=401" in caplog.text
    _assert_private(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "status"),
    [
        (TimeoutError, "failed"),
        (ResponseError, "failed"),
        (asyncio.CancelledError, "cancelled"),
    ],
)
async def test_refresh_exception_propagates(
    error_type: type[BaseException],
    status: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log transport failures and cancellation without replacing the exception."""
    api = _client(-1)
    error = error_type("secret-error")
    request = AsyncMock(side_effect=error)
    monkeypatch.setattr(api, "_http_request", request)
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        with pytest.raises(error_type) as caught:
            await api._get_web_access_token()
    assert caught.value is error
    request.assert_awaited_once()
    _assert_status(caplog, "access token refresh", "started")
    _assert_status(caplog, "access token refresh", status)
    _assert_status(caplog, "access token refresh", "succeeded", 0)
    _assert_private(caplog)


@pytest.mark.asyncio
async def test_false_refresh_return(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep a false library return so the existing caller can decide to relogin."""
    refresh = AsyncMock(return_value=False)
    monkeypatch.setattr(PyGruenbeckCloud, "_refresh_web_token", refresh)
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        assert await _client(-1)._refresh_web_token() is False
    refresh.assert_awaited_once()
    _assert_status(caplog, "access token refresh", "started")
    _assert_status(caplog, "access token refresh", "failed")
    assert "'reason': 'returned_false'" in caplog.text
    _assert_status(caplog, "access token refresh", "succeeded", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["accepted", "rejected", "invalid_exchange"])
async def test_login_diagnostics(
    outcome: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Separate login outcome from the actual authorization-code exchange."""
    api = DiagnosticGruenbeckCloud("secret-user", "secret-password")
    api.logger = api_debug.API_LOGGER
    monkeypatch.setattr(
        api, "_login_step1", AsyncMock(return_value={"tenant": "/secret-tenant"})
    )
    monkeypatch.setattr(
        api,
        "_login_step2",
        AsyncMock(
            return_value=None,
            side_effect=AuthenticationError if outcome == "rejected" else None,
        ),
    )
    monkeypatch.setattr(api, "_login_step3", AsyncMock(return_value="secret-code"))
    request = AsyncMock(
        return_value=[] if outcome == "invalid_exchange" else _payload()
    )
    monkeypatch.setattr(api, "_http_request", request)
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        if outcome == "invalid_exchange":
            with pytest.raises(ResponseError):
                await api.login()
        elif outcome == "rejected":
            with pytest.raises(AuthenticationError):
                await api.login()
        else:
            await api.login()
    _assert_status(caplog, "cloud login", "started")
    _assert_status(
        caplog, "cloud login", "succeeded" if outcome == "accepted" else "failed"
    )
    reached_exchange = int(outcome != "rejected")
    _assert_status(caplog, "login token exchange", "started", reached_exchange)
    _assert_status(
        caplog, "login token exchange", "succeeded", int(outcome == "accepted")
    )
    _assert_status(
        caplog, "login token exchange", "failed", int(outcome == "invalid_exchange")
    )
    assert request.await_count == reached_exchange
    _assert_private(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_step", [0, 1, 2])
async def test_websocket_token_diagnostics(
    failure_step: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Observe both SignalR negotiation requests without logging their results."""
    api = _client(30)
    request = AsyncMock(
        side_effect=[
            []
            if failure_step == 1
            else {"url": "secret-url", "accessToken": "secret-ws-token"},
            [] if failure_step == 2 else {"connectionId": "secret-connection-id"},
        ]
    )
    monkeypatch.setattr(api, "_http_request", request)
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        if failure_step:
            with pytest.raises(ResponseError):
                await api._get_ws_tokens()
        else:
            assert await api._get_ws_tokens() == [
                "secret-ws-token",
                "secret-connection-id",
            ]
    _assert_status(caplog, "websocket token request", "started")
    _assert_status(
        caplog,
        "websocket token request",
        "failed" if failure_step == 1 else "succeeded",
    )
    _assert_status(
        caplog, "websocket connection negotiation", "started", int(failure_step != 1)
    )
    _assert_status(
        caplog, "websocket connection negotiation", "succeeded", int(failure_step == 0)
    )
    _assert_status(
        caplog, "websocket connection negotiation", "failed", int(failure_step == 2)
    )
    assert request.await_count == (1 if failure_step == 1 else 2)
    _assert_status(caplog, "access token refresh", "started", 0)
    _assert_private(caplog)


@pytest.mark.asyncio
async def test_authentication_markers_require_debug(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Avoid additional output at normal log levels."""
    api = _client(-1)
    api.session = _session(_payload())
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert await api._get_web_access_token() == "secret-new-access"
    assert "Runtime diagnostics [access token refresh]" not in caplog.text
    _assert_private(caplog)
