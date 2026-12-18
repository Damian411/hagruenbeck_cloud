"""Offline regression tests for automatic token renewal."""

import asyncio
from datetime import datetime, timedelta
import logging
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    RequestTimeoutError,
    ResponseError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import GruenbeckAuthToken
from custom_components.gruenbeck_cloud.auth_diagnostics import DiagnosticGruenbeckCloud

pytestmark = pytest.mark.asyncio


def token(hours: int = 1) -> GruenbeckAuthToken:
    """Create synthetic credentials with the requested lifetime."""
    now = datetime.now()
    return GruenbeckAuthToken(
        "cached", "refresh", now, now + timedelta(hours=hours), 3600, "/tenant"
    )


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("accepted", [False, True])
async def test_login_once(expired: bool, accepted: bool) -> None:
    """Attempt one login when credentials are missing or refresh is rejected."""
    client = PyGruenbeckCloud("user", "password")
    if expired:
        client._auth_token = token(-1)

    async def login() -> None:
        if not accepted:
            raise AuthenticationError("Cloud login rejected")
        client._auth_token = token()

    with (
        patch.object(client, "login", AsyncMock(side_effect=login)) as attempt,
        patch.object(
            client, "_http_request", return_value={"error": "invalid_grant"}
        ) as request,
    ):
        if accepted:
            assert await client._get_web_access_token() == "cached"
        else:
            with pytest.raises(AuthenticationError):
                await client._get_web_access_token()
        attempt.assert_awaited_once_with()
        assert request.await_count == int(expired)


async def test_refresh_then_reuse() -> None:
    """Reuse the new token without issuing another refresh."""
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token(-1)
    now = int(datetime.now().timestamp())
    response = {
        "access_token": "renewed",
        "refresh_token": "rotated",
        "not_before": now,
        "expires_on": now + 3600,
        "expires_in": 3600,
    }
    with (
        patch.object(client, "_http_request", return_value=response) as request,
        patch.object(client, "login") as login,
    ):
        assert await client._get_web_access_token() == "renewed"
        assert await client._get_web_access_token() == "renewed"
        request.assert_awaited_once()
        login.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [TimeoutError, RequestTimeoutError, asyncio.CancelledError, ResponseStatusError],
)
async def test_refresh_failure_propagates(error: type[BaseException]) -> None:
    """Propagate refresh failures without attempting login."""
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token(-1)
    with (
        patch.object(client, "_http_request", side_effect=error),
        patch.object(client, "login") as login,
        pytest.raises(error),
    ):
        await client._get_web_access_token()
    login.assert_not_awaited()


@pytest.mark.parametrize(
    "response", [{"error": "server_error"}, {"access_token": "partial"}]
)
async def test_incomplete_refresh_preserves_token(response: dict[str, str]) -> None:
    """Keep cached credentials when the refresh response is incomplete."""
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token(-1)
    with (
        patch.object(client, "_http_request", return_value=response),
        patch.object(client, "login") as login,
        pytest.raises(ResponseError),
    ):
        await client._get_web_access_token()
    login.assert_not_awaited()
    assert client._auth_token.access_token == "cached"


@pytest.mark.parametrize("result", [None, token(-1)])
async def test_unusable_login_result(result: GruenbeckAuthToken | None) -> None:
    """Reject missing or expired credentials returned by login."""
    client = PyGruenbeckCloud("user", "password")

    async def login() -> None:
        client._auth_token = result

    with (
        patch.object(client, "login", side_effect=login),
        patch.object(client, "_http_request", side_effect=AssertionError),
        pytest.raises(ResponseError),
    ):
        await client._get_web_access_token()


@pytest.mark.parametrize(
    "response",
    [
        {"status": "400"},
        {"status": "401"},
        {},
        {"status": "503"},
        {"status": "429"},
        "invalid-json",
    ],
)
async def test_login_response_classification(response: dict[str, str] | str) -> None:
    """Distinguish rejected login from unexpected cloud responses."""
    client = PyGruenbeckCloud("user", "password")
    settings = {
        "tenant": "/tenant",
        "policy": "policy",
        "csrf_token": "csrf",
        "transId": "id",
    }
    expected = (
        AuthenticationError
        if isinstance(response, dict) and response.get("status") in {"400", "401"}
        else ResponseError
    )
    with (
        patch.object(client, "_login_step1", return_value=settings),
        patch.object(client, "_http_request", return_value=response),
        pytest.raises(expected),
    ):
        await client._get_web_access_token()


def _renewed_response() -> dict[str, str | int]:
    """Return a synthetic valid token response."""
    now = int(datetime.now().timestamp())
    return {
        "access_token": "renewed",
        "refresh_token": "rotated",
        "not_before": now,
        "expires_on": now + 3600,
        "expires_in": 3600,
    }


async def test_concurrent_valid_token() -> None:
    """Reuse valid credentials without making any authentication requests."""
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token()
    with (
        patch.object(client, "_http_request") as request,
        patch.object(client, "login") as login,
    ):
        assert (
            await asyncio.gather(*(client._get_web_access_token() for _ in range(3)))
            == ["cached"] * 3
        )
    request.assert_not_awaited()
    login.assert_not_awaited()


@pytest.mark.parametrize("mode", ["refresh", "fallback", "login"])
async def test_concurrent_renewal(mode: str, caplog: pytest.LogCaptureFixture) -> None:
    """Overlapping callers share a refresh, fallback login or initial login."""
    client = DiagnosticGruenbeckCloud("user", "password")
    if mode != "login":
        client._auth_token = token(-1)
    started = asyncio.Event()
    release = asyncio.Event()
    waiting = asyncio.Event()

    async def request_token(**kwargs: object) -> dict[str, str | int]:
        if mode == "fallback":
            return {"error": "invalid_grant"}
        started.set()
        await release.wait()
        return _renewed_response()

    async def start_login(code_challenge: str) -> dict[str, str]:
        started.set()
        await release.wait()
        return {"tenant": "/tenant"}

    async def wait_for_token() -> str:
        waiting.set()
        return await client._get_web_access_token()

    with (
        patch.object(client, "_http_request", side_effect=request_token) as request,
        patch.object(client, "_login_step1", side_effect=start_login) as login,
        patch.object(client, "_login_step2", return_value=None),
        patch.object(client, "_login_step3", return_value="code"),
        patch.object(client, "_login_step4", return_value=_renewed_response()),
        caplog.at_level(logging.DEBUG, logger="custom_components.gruenbeck_cloud"),
    ):
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(client._get_web_access_token())
            await started.wait()
            second = tasks.create_task(wait_for_token())
            await waiting.wait()
            release.set()

    assert first.result() == second.result() == "renewed"
    assert request.await_count == int(mode != "login")
    assert login.await_count == int(mode != "refresh")
    # Waiting for the lock is not itself an authentication attempt.
    for label, count in (
        ("access token refresh", int(mode != "login")),
        ("cloud login", int(mode != "refresh")),
    ):
        marker = f"Runtime diagnostics [{label}]: {{'status': 'started'"
        assert sum(message.startswith(marker) for message in caplog.messages) == count


@pytest.mark.parametrize("cancel_owner", [False, True])
async def test_renewal_failure_releases_waiter(cancel_owner: bool) -> None:
    """A failed or cancelled renewal must not strand the next caller."""
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token(-1)
    started = asyncio.Event()
    release = asyncio.Event()
    waiting = asyncio.Event()

    async def failed_request(**kwargs: object) -> dict[str, str | int]:
        started.set()
        await release.wait()
        raise RequestTimeoutError

    async def renew() -> None:
        error = asyncio.CancelledError if cancel_owner else RequestTimeoutError
        with pytest.raises(error):
            await client._get_web_access_token()

    async def wait_for_token() -> str:
        waiting.set()
        return await client._get_web_access_token()

    request = AsyncMock(side_effect=failed_request)
    with (
        patch.object(client, "_http_request", request),
        patch.object(client, "login") as login,
    ):
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(renew())
            await started.wait()
            second = tasks.create_task(wait_for_token())
            await waiting.wait()
            # No second transport call may start before the first finishes.
            assert request.await_count == 1
            request.side_effect = None
            request.return_value = _renewed_response()
            if cancel_owner:
                first.cancel()
            else:
                release.set()

    assert second.result() == "renewed"
    assert request.await_count == 2
    login.assert_not_awaited()
    assert await client._get_web_access_token() == "renewed"
    assert request.await_count == 2


async def test_cancelled_waiter_does_not_cancel_renewal() -> None:
    """Cancelling a queued caller must not interrupt the active refresh."""
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token(-1)
    started = asyncio.Event()
    release = asyncio.Event()
    waiting = asyncio.Event()

    async def request_token(**kwargs: object) -> dict[str, str | int]:
        started.set()
        await release.wait()
        return _renewed_response()

    async def wait_for_token() -> str:
        waiting.set()
        return await client._get_web_access_token()

    with (
        patch.object(client, "_http_request", side_effect=request_token) as request,
        patch.object(client, "login") as login,
    ):
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(client._get_web_access_token())
            await started.wait()
            second = tasks.create_task(wait_for_token())
            await waiting.wait()
            second.cancel()
            with pytest.raises(asyncio.CancelledError):
                await second
            release.set()

    assert first.result() == "renewed"
    assert await client._get_web_access_token() == "renewed"
    request.assert_awaited_once()
    login.assert_not_awaited()
