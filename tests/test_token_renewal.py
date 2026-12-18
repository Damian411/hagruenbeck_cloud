"""Offline regression tests for automatic token renewal."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.exceptions import (
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseError,
    PyGruenbeckCloudResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import GruenbeckAuthToken

pytestmark = pytest.mark.asyncio


def token(hours: int = 1) -> GruenbeckAuthToken:
    now = datetime.now()
    return GruenbeckAuthToken(
        "cached", "refresh", now, now + timedelta(hours=hours), 3600, "/tenant"
    )


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("accepted", [False, True])
async def test_login_once(expired: bool, accepted: bool) -> None:
    client = PyGruenbeckCloud("user", "password")
    if expired:
        client._auth_token = token(-1)

    async def login() -> bool:
        if accepted:
            client._auth_token = token()
        return accepted

    with (
        patch.object(client, "login", AsyncMock(side_effect=login)) as attempt,
        patch.object(
            client, "_http_request", return_value={"error": "invalid_grant"}
        ) as request,
    ):
        if accepted:
            assert await client._get_web_access_token() == "cached"
        else:
            with pytest.raises(PyGruenbeckCloudMissingAuthTokenError):
                await client._get_web_access_token()
        attempt.assert_awaited_once_with()
        assert request.await_count == int(expired)


async def test_refresh_then_reuse() -> None:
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
    "error", [TimeoutError, asyncio.CancelledError, PyGruenbeckCloudResponseStatusError]
)
async def test_refresh_failure_propagates(error: type[BaseException]) -> None:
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
    client = PyGruenbeckCloud("user", "password")
    client._auth_token = token(-1)
    with (
        patch.object(client, "_http_request", return_value=response),
        patch.object(client, "login") as login,
        pytest.raises(PyGruenbeckCloudResponseError),
    ):
        await client._get_web_access_token()
    login.assert_not_awaited()
    assert client._auth_token.access_token == "cached"


@pytest.mark.parametrize("result", [None, token(-1)])
async def test_unusable_login_result(result: GruenbeckAuthToken | None) -> None:
    client = PyGruenbeckCloud("user", "password")

    async def login() -> bool:
        client._auth_token = result
        return True

    with (
        patch.object(client, "login", side_effect=login),
        patch.object(client, "_http_request", side_effect=AssertionError),
        pytest.raises(PyGruenbeckCloudResponseError),
    ):
        await client._get_web_access_token()


@pytest.mark.parametrize(
    "response",
    [{"status": "400"}, {"status": "401"}, {}, {"status": "503"}, {"status": "429"}],
)
async def test_login_response_classification(response: dict[str, str]) -> None:
    client = PyGruenbeckCloud("user", "password")
    settings = {
        "tenant": "/tenant",
        "policy": "policy",
        "csrf_token": "csrf",
        "transId": "id",
    }
    expected = (
        PyGruenbeckCloudMissingAuthTokenError
        if response.get("status") in {"400", "401"}
        else PyGruenbeckCloudResponseError
    )
    with (
        patch.object(client, "_login_step1", return_value=settings),
        patch.object(client, "_http_request", return_value=response),
        pytest.raises(expected),
    ):
        await client._get_web_access_token()
