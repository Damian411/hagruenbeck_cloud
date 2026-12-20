"""Exercise the local API's authentication and HTTP transport without sockets."""
import asyncio
import base64
from datetime import datetime, timedelta
import hashlib
import json
from unittest.mock import AsyncMock, MagicMock, Mock

from aiohttp import ContentTypeError, ServerDisconnectedError
import pytest
from yarl import URL

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud, pygruenbeck_cloud
from custom_components.gruenbeck_cloud.api.const import API_HOST, API_SCHEME
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ConnectionFailure,
    RequestTimeoutError,
    ResponseError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import GruenbeckAuthToken

_URL = URL.build(scheme=API_SCHEME, host=API_HOST, path="/api/devices/test/")


@pytest.fixture
def client() -> PyGruenbeckCloud:
    """Use a fresh client with no real connection."""
    return PyGruenbeckCloud("test-user", "test-password")


def _token(remaining_minutes: int) -> GruenbeckAuthToken:
    """Use local naive timestamps to match the existing token model."""
    now = datetime.now()
    return GruenbeckAuthToken(
        access_token="old-access",
        refresh_token="old-refresh",
        not_before=now - timedelta(hours=1),
        expires_on=now + timedelta(minutes=remaining_minutes),
        expires_in=3600,
        tenant="/test-tenant",
    )


def _session(response: Mock) -> Mock:
    """Supply the asynchronous context manager returned by aiohttp.request."""
    context = MagicMock()
    context.__aenter__.return_value = response
    return Mock(request=Mock(return_value=context), close=AsyncMock())


def _response(value: object, status: int = 200) -> Mock:
    """Construct an in-memory JSON response."""
    return Mock(
        status=status,
        json=AsyncMock(return_value=value),
        text=AsyncMock(return_value=json.dumps(value)),
        headers={},
        cookies={"test-cookie": "test-value"},
    )


@pytest.mark.asyncio
async def test_pkce_matches_sha256(client: PyGruenbeckCloud) -> None:
    """Check actual PKCE generation instead of patching the verifier."""
    verifier, challenge = await client._get_code_challenge()
    assert 43 <= len(verifier) <= 128
    assert verifier.isascii()
    assert set(verifier) <= set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
    )
    assert challenge == (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )


@pytest.mark.asyncio
async def test_login_rejected(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop login after a rejected credential response."""
    settings = {
        "csrf": "test-csrf",
        "transId": "test-transaction",
        "hosts": {"policy": "test-policy", "tenant": "/test-tenant"},
    }
    request = AsyncMock(
        side_effect=[f"var SETTINGS = {json.dumps(settings)};", {"status": "400"}]
    )
    monkeypatch.setattr(client, "_http_request", request)
    with pytest.raises(AuthenticationError):
        await client.login()
    assert client._auth_token is None
    assert request.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{}, "no settings", "var SETTINGS = invalid;", "var SETTINGS = {};"]
)
async def test_login_rejects_invalid_settings(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, body: object
) -> None:
    """Reject non-HTML or malformed settings rather than proceeding to login."""
    request = AsyncMock(return_value=body)
    monkeypatch.setattr(client, "_http_request", request)
    with pytest.raises(ResponseError) as exc:
        await client.login()
    assert exc.value.__suppress_context__ or exc.value.__context__ is None
    request.assert_awaited_once()
    assert client._auth_token is None


@pytest.mark.asyncio
async def test_reuses_valid_token(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not issue an HTTP request for an unexpired token."""
    client._auth_token = _token(30)
    request = AsyncMock()
    monkeypatch.setattr(client, "_http_request", request)
    assert await client._get_web_access_token() == "old-access"
    request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining_minutes", [-1, 5])
async def test_refreshes_token(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    remaining_minutes: int,
) -> None:
    """Renew expired and soon-to-expire tokens using the original refresh token."""
    client._auth_token = _token(remaining_minutes)
    now = datetime.now()
    response = {
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "not_before": int(now.timestamp()),
        "expires_on": int((now + timedelta(hours=1)).timestamp()),
        "expires_in": 3600,
    }
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(client, "_http_request", request)
    assert await client._get_web_access_token() == "new-access"
    assert client._auth_token.refresh_token == "new-refresh"
    assert client._auth_token.expires_in == 3600
    assert client._auth_token.expires_on.timestamp() == response["expires_on"]
    request.assert_awaited_once()
    assert request.await_args is not None
    kwargs = request.await_args.kwargs
    assert kwargs["method"] == "POST"
    assert kwargs["url"].path == "/test-tenant/oauth2/v2.0/token"
    assert kwargs["data"]["grant_type"] == "refresh_token"
    assert kwargs["data"]["refresh_token"] == "old-refresh"
    assert kwargs.get("json_data") is None
    assert kwargs["expected_status_codes"] == [200, 400]
    assert not kwargs["use_cookies"]
    assert not kwargs.get("allow_redirects", False)
    assert not kwargs["url"].query
    assert await client._get_web_access_token() == "new-access"
    request.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_without_token(client: PyGruenbeckCloud) -> None:
    """Reject a refresh without authentication before entering the transport."""
    with pytest.raises(AuthenticationError):
        await client._refresh_web_token()


@pytest.mark.asyncio
async def test_refresh_invalid_response(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the old token if the refresh response has an invalid type."""
    old = _token(-1)
    client._auth_token = old
    monkeypatch.setattr(client, "_http_request", AsyncMock(return_value=[]))
    with pytest.raises(ResponseError):
        await client._get_web_access_token()
    assert client._auth_token is old
    assert old.access_token == "old-access"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [{"value": 0}, [], "text"])
async def test_http_response_types(client: PyGruenbeckCloud, value: object) -> None:
    """Accept supported response shapes and retain the response cache."""
    response = _response(value)
    session = _session(response)
    client.session = session
    assert await client._http_request(url=_URL, headers={}) == value
    session.request.assert_called_once_with(
        method="GET", url=_URL, headers={}, allow_redirects=False, data=None, json=None
    )
    assert client._response_log[-1]["resp_status"] == "200"
    expected = "<non-JSON response>" if isinstance(value, str) else value
    assert json.loads(client._response_log[-1]["response"]) == expected


@pytest.mark.asyncio
async def test_http_text_fallback_and_cookies(client: PyGruenbeckCloud) -> None:
    """Read non-JSON responses as text and apply cookies only when requested."""
    response = _response({})
    response.json.side_effect = ContentTypeError(Mock(), ())
    response.text.return_value = "test-html"
    session = _session(response)
    client.session = session
    assert await client._http_request(url=_URL, headers={}) == "test-html"
    session.cookie_jar.update_cookies.assert_not_called()
    result = await client._http_request(url=_URL, headers={}, use_cookies=True)
    assert result == "test-html"
    session.cookie_jar.update_cookies.assert_called_once_with(response.cookies)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, 42, True])
async def test_http_rejects_scalar(client: PyGruenbeckCloud, value: object) -> None:
    """Reject scalar JSON values even if the HTTP status is successful."""
    client.session = _session(_response(value))
    with pytest.raises(ResponseError):
        await client._http_request(url=_URL, headers={})


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 429, 500])
async def test_http_rejects_unexpected_status(
    client: PyGruenbeckCloud, status: int
) -> None:
    """Retain HTTP failures rather than treating an error body as device data."""
    client.session = _session(_response({}, status))
    with pytest.raises(ResponseStatusError):
        await client._http_request(url=_URL, headers={})
    assert client._response_log[-1]["resp_status"] == str(status)


@pytest.mark.asyncio
async def test_http_explicit_status_and_request_arguments(
    client: PyGruenbeckCloud,
) -> None:
    """Forward JSON writes, method, headers and the accepted status list."""
    session = _session(_response({}, 202))
    client.session = session
    result = await client._http_request(
        url=_URL,
        headers={"Authorization": "Bearer test-access"},
        method="POST",
        json_data={"value": 0},
        expected_status_codes=[200, 202],
    )
    assert result == {}
    session.request.assert_called_once_with(
        method="POST",
        url=_URL,
        headers={"Authorization": "Bearer test-access"},
        allow_redirects=False,
        data=None,
        json={"value": 0},
    )


@pytest.mark.asyncio
async def test_http_connection_error(client: PyGruenbeckCloud) -> None:
    """Map a server disconnect to the API's connection exception."""
    response = _response({})
    error = ServerDisconnectedError("test-error")
    response.json.side_effect = error
    client.session = _session(response)
    with pytest.raises(ConnectionFailure) as exc:
        await client._http_request(url=_URL, headers={})
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__
    assert "test-error" not in str(exc.value)


@pytest.mark.asyncio
async def test_http_cancel_exits_response_context(client: PyGruenbeckCloud) -> None:
    """Propagate cancellation and exit the transport context."""
    response = _response({})
    response.json.side_effect = asyncio.CancelledError()
    session = _session(response)
    client.session = session
    with pytest.raises(asyncio.CancelledError):
        await client._http_request(url=_URL, headers={})
    session.request.return_value.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", [True, False])
async def test_http_session_ownership(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, owned: bool
) -> None:
    """Close internally created sessions but leave injected sessions to their owner."""
    session = _session(_response({}))
    factory = Mock(return_value=session)
    monkeypatch.setattr(pygruenbeck_cloud, "ClientSession", factory)
    monkeypatch.setattr(pygruenbeck_cloud.aiohttp, "CookieJar", Mock())
    if not owned:
        client.session = session
    async with client as entered:
        assert entered is client
        await client._http_request(url=_URL, headers={})
        await client._http_request(url=_URL, headers={})
        assert client.session is session
        assert session.request.call_count == 2
    await client.close()
    if owned:
        factory.assert_called_once()
        session.close.assert_awaited_once()
        assert client.session is None
    else:
        assert client.session is session
        factory.assert_not_called()
        session.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_malformed_login_token_is_response_error(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Distinguish a malformed token response from rejected credentials."""
    monkeypatch.setattr(
        client, "_login_step1", AsyncMock(return_value={"tenant": "test"})
    )
    monkeypatch.setattr(client, "_login_step2", AsyncMock(return_value=None))
    monkeypatch.setattr(client, "_login_step3", AsyncMock(return_value="test-code"))
    exchange = AsyncMock(return_value={"access_token": "synthetic-private"})
    monkeypatch.setattr(client, "_login_step4", exchange)
    with pytest.raises(ResponseError) as exc:
        await client.login()
    assert "synthetic-private" not in str(exc.value)
    assert exc.value.__suppress_context__
    exchange.assert_awaited_once()
    assert client._auth_token is None


@pytest.mark.asyncio
async def test_missing_authorization_code_is_response_error(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject malformed authorization responses without leaking their content."""
    settings = {
        "tenant": "/test",
        "csrf_token": "csrf",
        "transId": "id",
        "policy": "policy",
    }
    request = AsyncMock(return_value="synthetic-private")
    monkeypatch.setattr(client, "_http_request", request)
    with pytest.raises(ResponseError) as exc:
        await client._login_step3(settings)
    assert "synthetic-private" not in str(exc.value)
    assert exc.value.__suppress_context__
    request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", [True, False])
async def test_http_timeout_bounds_response_body(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, owned: bool
) -> None:
    """Bound even a hanging body read without retrying or leaking the context."""

    async def blocked_body() -> None:
        await asyncio.Event().wait()

    response = _response({})
    response.json.side_effect = blocked_body
    session = _session(response)
    if owned:
        monkeypatch.setattr(
            pygruenbeck_cloud, "ClientSession", Mock(return_value=session)
        )
        monkeypatch.setattr(pygruenbeck_cloud.aiohttp, "CookieJar", Mock())
    else:
        client.session = session
    monkeypatch.setattr(pygruenbeck_cloud, "HTTP_REQUEST_TIMEOUT", 0)

    async with client:
        with pytest.raises(RequestTimeoutError):
            await client._http_request(url=_URL, headers={}, method="POST")
        session.request.assert_called_once()
        session.request.return_value.__aexit__.assert_awaited_once()
    assert session.close.await_count == int(owned)


@pytest.mark.asyncio
async def test_shorter_caller_deadline_is_preserved(client: PyGruenbeckCloud) -> None:
    """An outer realtime deadline cancels HTTP instead of resetting its timer."""

    async def blocked_body() -> None:
        await asyncio.Event().wait()

    response = _response({})
    response.json.side_effect = blocked_body
    session = _session(response)
    client.session = session
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await client._http_request(url=_URL, headers={}, method="POST")
    session.request.assert_called_once()
    session.request.return_value.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionFailure, asyncio.CancelledError])
async def test_http_close_after_disconnect_failure(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    """Release an owned HTTP session even when the realtime disconnect raises."""
    session = _session(_response({}))
    monkeypatch.setattr(pygruenbeck_cloud, "ClientSession", Mock(return_value=session))
    monkeypatch.setattr(pygruenbeck_cloud.aiohttp, "CookieJar", Mock())
    await client._http_request(url=_URL, headers={})
    monkeypatch.setattr(client, "disconnect", AsyncMock(side_effect=error("test")))
    with pytest.raises(error):
        await client.close()
    session.close.assert_awaited_once()
    assert client.session is None
