"""Test bounded HTTP realtime sessions without opening a WebSocket."""
import asyncio
import logging
from unittest.mock import AsyncMock, Mock, call

import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud, realtime
from custom_components.gruenbeck_cloud.api.const import API_VERSION
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ClientStateError,
    RequestTimeoutError,
    ResponseStatusError,
    TransportError,
)
from custom_components.gruenbeck_cloud.api.models import Device


@pytest.fixture
def api() -> Mock:
    """Simulate the four realtime control requests and one HTTP read."""
    return Mock(
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(return_value=False),
        off=AsyncMock(),
        leave_sd=AsyncMock(),
        read_update=AsyncMock(),
        connect=AsyncMock(),
    )


@pytest.fixture
def wait(api: Mock, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Record both waits in the same call sequence without delaying tests."""
    delay = AsyncMock()
    monkeypatch.setattr(realtime, "sleep", delay)
    api.attach_mock(delay, "wait")
    return delay


@pytest.mark.asyncio
async def test_successful_http_session(api: Mock, wait: AsyncMock) -> None:
    """Read once, then retry twice when both refresh responses are empty."""
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update) is True
    assert api.mock_calls == [
        call.refresh_sd(),
        call.wait(10),
        call.read_update(),
        call.wait(2),
        call.refresh_sd(),
        call.wait(2),
        call.refresh_sd(),
    ]
    assert wait.await_args_list == [call(10), call(2), call(2)]
    api.connect.assert_not_awaited()
    await session.close()
    with pytest.raises(ClientStateError, match="closed"):
        await session.refresh(api.read_update)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError,
        ResponseStatusError,
        TransportError,
        RequestTimeoutError,
    ],
)
async def test_control_failure_falls_back_once(
    api: Mock, wait: AsyncMock, error: type[Exception]
) -> None:
    """Read once after a recoverable control failure."""
    api.refresh_sd.side_effect = error("secret")
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update) is False
    assert api.mock_calls == [call.refresh_sd(), call.read_update()]
    wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_request_timeout(
    api: Mock, wait: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An actually suspended control call is cancelled by its deadline."""

    async def blocked_refresh() -> None:
        await asyncio.Event().wait()

    api.refresh_sd.side_effect = blocked_refresh
    monkeypatch.setattr(realtime, "HTTP_REALTIME_REQUEST_TIMEOUT", 0)
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update) is False
    assert api.mock_calls == [
        call.refresh_sd(),
        call.read_update(),
    ]
    wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_number", [1, 2, 3])
async def test_task_cancel_during_wait(
    api: Mock, wait: AsyncMock, wait_number: int
) -> None:
    """Cancellation during either wait sends no cleanup requests."""
    session = realtime.HttpRealtimeSession(api)
    waiting = asyncio.Event()

    async def blocked_wait(_: int) -> None:
        if wait.await_count == wait_number:
            waiting.set()
            await asyncio.Event().wait()

    wait.side_effect = blocked_wait
    poll = asyncio.create_task(session.refresh(api.read_update))
    await asyncio.wait_for(waiting.wait(), timeout=1)
    api.off.assert_not_awaited()
    api.leave_sd.assert_not_awaited()
    assert api.read_update.await_count == int(wait_number > 1)
    poll.cancel()
    with pytest.raises(asyncio.CancelledError):
        await poll
    api.off.assert_not_awaited()
    api.leave_sd.assert_not_awaited()
    assert api.read_update.await_count == int(wait_number > 1)
    api.connect.assert_not_awaited()
    await session.close()
    with pytest.raises(ClientStateError, match="closed"):
        await session.refresh(api.read_update)


@pytest.mark.asyncio
async def test_update_deadline_clears_previous_sample() -> None:
    """A blocked /update becomes unknown and other device data stays usable."""
    device = Device(
        121, False, "test-device", "softliQ.SE", "test-serial", "test", False
    )
    device.realtime = cloud._realtime_from_update({"mresidcap1": 77})
    coordinator = Mock()

    async def blocked_read(_: Device) -> None:
        await asyncio.Event().wait()

    coordinator.api.get_http_realtime = AsyncMock(side_effect=blocked_read)
    await cloud.GruenbeckCloudCoordinator._refresh_http_realtime(
        coordinator, device, request_timeout=0
    )
    assert device.realtime.remaining_capacity_percentage is None
    coordinator.api.get_http_realtime.assert_awaited_once_with(device)


@pytest.mark.asyncio
async def test_shutdown_listener_is_registered_once() -> None:
    """Both modes use a single shutdown callback to disconnect resources."""
    coordinator = Mock(unsub=None, disconnect=AsyncMock())
    method = cloud.GruenbeckCloudCoordinator._ensure_shutdown_listener
    method(coordinator)
    method(coordinator)
    coordinator.hass.bus.async_listen_once.assert_called_once()
    callback = coordinator.hass.bus.async_listen_once.call_args.args[1]
    await callback(Mock())
    coordinator.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_three_refreshes_when_first_two_are_empty(
    api: Mock, wait: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Retry empty refreshes without cleanup requests."""
    session = realtime.HttpRealtimeSession(api)
    caplog.set_level(logging.DEBUG)
    for count in (3, 6, 9, 12, 15):
        assert await session.refresh(api.read_update)
        assert api.refresh_sd.await_count == count
    assert api.off.await_count == api.leave_sd.await_count == 0
    assert api.read_update.await_count == 5
    assert wait.await_args_list == [call(10), call(2), call(2)] * 5
    sessions = [msg for msg in caplog.messages if "[HTTP realtime session]" in msg]
    assert len(sessions) == 5
    assert all("'wait_seconds': 14" in msg for msg in sessions)
    markers = [msg for msg in caplog.messages if "[HTTP refresh request]" in msg]
    assert markers == [
        f"Runtime diagnostics [HTTP refresh request]: {{'number': {number}}}"
        for number in [1, 2, 3] * 5
    ]


@pytest.mark.asyncio
async def test_second_refresh_timeout(api: Mock, wait: AsyncMock) -> None:
    """Keep the first successful refresh and do not retry the second."""
    api.refresh_sd.side_effect = [False, TimeoutError()]
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update)
    assert api.refresh_sd.await_count == 2
    assert wait.await_args_list == [call(10), call(2)]
    api.off.assert_not_awaited()
    api.leave_sd.assert_not_awaited()
    api.read_update.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [asyncio.CancelledError, AuthenticationError])
async def test_interrupted_second_refresh(
    api: Mock, wait: AsyncMock, error: type[BaseException]
) -> None:
    """Propagate cancellation or missing authentication."""
    api.refresh_sd.side_effect = [False, error()]
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(error):
        await session.refresh(api.read_update)
    assert wait.await_args_list == [call(10), call(2)]
    api.off.assert_not_awaited()
    api.leave_sd.assert_not_awaited()
    api.read_update.assert_awaited_once()


@pytest.mark.asyncio
async def test_off_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use only the selected device and the existing authenticated transport."""
    api = cloud._GruenbeckCloudApi("user", "password")
    monkeypatch.setattr(api, "_device", Mock(id="series/synthetic"))
    monkeypatch.setattr(api, "_get_web_access_token", AsyncMock(return_value="test"))
    request = AsyncMock(return_value={"ignored": True})
    monkeypatch.setattr(api, "_http_request", request)
    await api.realtime_off()
    request.assert_awaited_once()
    assert request.await_args is not None
    args = request.await_args.kwargs
    assert args["method"] == "POST"
    assert args["url"].path == "/api/devices/series/synthetic/realtime/off"
    assert args["url"].query["api-version"] == API_VERSION
    assert args["headers"]["Authorization"] == "Bearer test"
    assert args["data"] is None
    assert args.get("json_data") is None
    assert args["expected_status_codes"] == [200, 202, 204]
    assert not args.get("use_cookies", False)
    assert not args.get("allow_redirects", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["refresh_sd", "read_update"])
async def test_auth_failure_preserved(api: Mock, wait: AsyncMock, stage: str) -> None:
    """Authentication errors must reach the coordinator."""
    getattr(api, stage).side_effect = AuthenticationError("expired")
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(AuthenticationError):
        await session.refresh(api.read_update)
    api.enter_sd.assert_not_awaited()
    api.off.assert_not_awaited()
    api.leave_sd.assert_not_awaited()


@pytest.mark.asyncio
async def test_populated_first_refresh_skips_retry(api: Mock, wait: AsyncMock) -> None:
    """Wait for the device even if the first response already contains data."""
    api.refresh_sd.return_value = True
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update)
    assert api.mock_calls == [
        call.refresh_sd(),
        call.wait(10),
        call.read_update(),
    ]
    wait.assert_awaited_once_with(10)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "received"),
    [
        ("", False),
        ({}, False),
        ({"id": "test", "iothub-enqueuedtime": "2026-12-20T07:20:00"}, False),
        ({"maverage": 352}, True),
        ({"hwaterusage0": 0}, True),
        ({"id": "other", "maverage": 352}, False),
    ],
)
async def test_refresh_response_presence(
    monkeypatch: pytest.MonkeyPatch, response: object, received: bool
) -> None:
    """Detect data using the actual refresh response, not the merged device model."""
    api = cloud._GruenbeckCloudApi("user", "password")
    device = Mock(id="test", serial_number="serial")
    monkeypatch.setattr(api, "_device", device)
    monkeypatch.setattr(api, "_get_web_access_token", AsyncMock(return_value="test"))
    monkeypatch.setattr(api, "_http_request", AsyncMock(return_value=response))
    assert await api.refresh_sd() is received
    if isinstance(response, dict):
        device.update_from_http_response.assert_called_once_with(data=response)
    else:
        device.update_from_http_response.assert_not_called()


@pytest.mark.asyncio
async def test_populated_second_refresh_skips_third(
    api: Mock, wait: AsyncMock
) -> None:
    """Stop when the second response returns data, after the single update."""
    api.refresh_sd.side_effect = [False, True]
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update)
    assert api.mock_calls == [
        call.refresh_sd(),
        call.wait(10),
        call.read_update(),
        call.wait(2),
        call.refresh_sd(),
    ]
    assert wait.await_args_list == [call(10), call(2)]


@pytest.mark.asyncio
async def test_third_refresh_timeout_keeps_update(api: Mock, wait: AsyncMock) -> None:
    """Never send a fourth request or repeat update on recoverable errors."""
    api.refresh_sd.side_effect = [False, False, TimeoutError()]
    session = realtime.HttpRealtimeSession(api)
    apply_update = Mock()
    assert await session.refresh(api.read_update, apply_update)
    api.read_update.assert_awaited_once()
    apply_update.assert_called_once_with(api.read_update.return_value)
    assert api.refresh_sd.await_count == 3
    assert wait.await_args_list == [call(10), call(2), call(2)]
