"""Regression coverage for the API error hierarchy and HA boundaries."""

import asyncio
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientPayloadError, InvalidURL
import pytest
from yarl import URL

from custom_components.gruenbeck_cloud import coordinator as cloud
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.exceptions import (
    ApiError,
    AuthenticationError,
    ClientStateError,
    ConnectionFailure,
    ParameterWriteError,
    RequestTimeoutError,
    ResponseError,
    ResponseStatusError,
    TransportError,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed


@pytest.mark.parametrize(
    "error_type",
    [
        ClientStateError,
        ConnectionFailure,
        TransportError,
        ResponseError,
        ResponseStatusError,
        RequestTimeoutError,
        AuthenticationError,
        ParameterWriteError,
    ],
)
def test_common_api_base(error_type: type[Exception]) -> None:
    """Retain distinct categories under a single internal base."""
    assert issubclass(error_type, ApiError)
    assert not issubclass(asyncio.CancelledError, ApiError)
    assert not issubclass(RuntimeError, ApiError)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError("synthetic-private"), RequestTimeoutError),
        (ClientPayloadError("synthetic-private"), TransportError),
    ],
)
async def test_transport_failure(error: Exception, expected: type[Exception]) -> None:
    """Sanitize transport errors, release the response and never retry."""
    client = PyGruenbeckCloud("user", "password")
    response = Mock(json=AsyncMock(side_effect=error))
    context = Mock(
        __aenter__=AsyncMock(return_value=response),
        __aexit__=AsyncMock(return_value=False),
    )
    request = Mock(return_value=context)
    client.session = Mock(request=request)
    with pytest.raises(expected) as exc:
        await client._http_request(url=URL("https://example.invalid"), headers={})
    assert isinstance(exc.value, ApiError)
    assert "synthetic-private" not in str(exc.value)
    assert exc.value.__suppress_context__
    if isinstance(error, TimeoutError):
        assert isinstance(exc.value, RequestTimeoutError)
        assert not isinstance(exc.value, TimeoutError)
    request.assert_called_once()
    context.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
async def test_unexpected_poll_error_is_diagnosable(http_only: bool) -> None:
    """Keep availability handling, but report a safe source stack for bugs."""
    failure = RuntimeError("synthetic-private")
    request = AsyncMock(side_effect=failure)
    coordinator = Mock(
        http_only=http_only, api=Mock(device=Mock(), get_device_infos=request)
    )
    coordinator._realtime_session.reset = AsyncMock()
    with pytest.raises(UpdateFailed, match="RuntimeError") as exc:
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert exc.value.__suppress_context__
    assert "synthetic-private" not in str(exc.value)
    coordinator.logger.error.assert_called_once()
    assert "_async_poll_data:" in str(coordinator.logger.error.call_args)
    assert "synthetic-private" not in str(coordinator.logger.error.call_args)
    request.assert_awaited_once()
    assert coordinator._realtime_session.reset.await_count == int(not http_only)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "api_method", "argument"),
    [
        ("service_regenerate", "regenerate", None),
        ("service_activate_boost_mode", "activate_boost_mode", None),
        (
            "service_get_device_water_measurements",
            "get_device_water_measurements",
            None,
        ),
        ("service_get_device_salt_measurements", "get_device_salt_measurements", None),
        (
            "update_device_infos_parameters",
            "update_device_infos_parameters",
            {"buzzer": True},
        ),
    ],
)
@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (AuthenticationError("synthetic-private"), "Authentication"),
        (
            ResponseStatusError("synthetic-private"),
            "ResponseStatusError",
        ),
        (RequestTimeoutError("synthetic-private"), "TimeoutError"),
        (
            ParameterWriteError("Cloud rejected parameter update"),
            "rejected",
        ),
    ],
)
async def test_service_errors(
    service: str, api_method: str, argument: object, failure: Exception, message: str
) -> None:
    """Map expected failures without retrying commands or publishing failed writes."""
    request = AsyncMock(side_effect=failure)
    coordinator = Mock(
        api=Mock(**{api_method: request}),
        data=Mock(),
        _device_update_lock=asyncio.Lock(),
    )
    previous = coordinator.data
    with pytest.raises(HomeAssistantError, match=message) as exc:
        await getattr(cloud.GruenbeckCloudCoordinator, service)(coordinator, argument)
    assert "synthetic-private" not in str(exc.value)
    assert exc.value.__suppress_context__
    request.assert_awaited_once()
    assert coordinator.data is previous
    coordinator.async_update_listeners.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [asyncio.CancelledError, RuntimeError])
async def test_service_non_api_failure_propagates(failure: type[BaseException]) -> None:
    """Never swallow cancellation or turn programming bugs into service errors."""
    coordinator = Mock(api=Mock(regenerate=AsyncMock(side_effect=failure)))
    with pytest.raises(failure):
        await cloud.GruenbeckCloudCoordinator.service_regenerate(coordinator, Mock())
    coordinator.api.regenerate.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [TransportError, RequestTimeoutError, ResponseStatusError]
)
async def test_history_request_failure_keeps_retry_schedule(
    failure: type[ApiError],
) -> None:
    """The transient history failures retain the previous retry behavior."""
    water = AsyncMock(side_effect=failure)
    salt = AsyncMock()
    coordinator = Mock(
        api=Mock(
            get_device_water_measurements=water, get_device_salt_measurements=salt
        ),
        http_only=False,
        _poll_interval=timedelta(minutes=15),
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
    )
    await cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
        coordinator, 100, date(2026, 12, 18)
    )
    water.assert_awaited_once()
    salt.assert_awaited_once()
    assert coordinator._next_history_refresh == {"water": 1000, "salt": 3700}


@pytest.mark.asyncio
@pytest.mark.parametrize("http_only", [True, False])
async def test_poll_cancellation_propagates(http_only: bool) -> None:
    """Cancellation remains outside the expected API exception hierarchy."""
    coordinator = Mock(
        http_only=http_only,
        api=Mock(
            device=Mock(),
            get_device_infos=AsyncMock(side_effect=asyncio.CancelledError),
        ),
    )
    with pytest.raises(asyncio.CancelledError):
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    coordinator.api.get_device_infos.assert_awaited_once()


@pytest.mark.asyncio
async def test_initial_discovery_auth_is_not_generic_failure() -> None:
    """Permanent authentication rejection must reach HA during selection."""
    coordinator = Mock(
        http_only=True,
        api=Mock(
            device=None,
            set_device_from_id=AsyncMock(
                side_effect=AuthenticationError("synthetic-private")
            ),
        ),
        _device_id="test-device",
    )
    with pytest.raises(ConfigEntryAuthFailed) as exc:
        await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert "synthetic-private" not in str(exc.value)
    assert exc.value.__suppress_context__
    coordinator.api.set_device_from_id.assert_awaited_once_with("test-device")


@pytest.mark.asyncio
async def test_invalid_request_url_is_not_api_failure() -> None:
    """Preserve invalid request diagnostics without leaking URL parameters."""
    client = PyGruenbeckCloud("user", "password")
    request = Mock(
        side_effect=InvalidURL("https://example.invalid/?key=synthetic-private")
    )
    client.session = Mock(request=request)
    with pytest.raises(InvalidURL) as exc:
        await client._http_request(url=URL("https://example.invalid"), headers={})
    assert not isinstance(exc.value, ApiError)
    assert "synthetic-private" not in str(exc.value)
    assert exc.value.__suppress_context__
    request.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [ConnectionFailure, ResponseError, AuthenticationError]
)
async def test_history_hard_failure_does_not_issue_second_request(
    failure: type[ApiError],
) -> None:
    """Keep hard failures outside the history fallback and retry schedule."""
    water = AsyncMock(side_effect=failure)
    salt = AsyncMock()
    coordinator = Mock(
        api=Mock(
            get_device_water_measurements=water, get_device_salt_measurements=salt
        ),
        http_only=False,
        _poll_interval=timedelta(minutes=15),
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
    )
    with pytest.raises(failure):
        await cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
            coordinator, 100, date(2026, 12, 18)
        )
    water.assert_awaited_once()
    salt.assert_not_awaited()
    assert coordinator._next_history_refresh == {"water": 3700, "salt": 3700}
