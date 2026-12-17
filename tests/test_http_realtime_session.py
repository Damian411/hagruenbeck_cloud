"""Test bounded HTTP realtime sessions without opening a WebSocket."""
import asyncio
import logging
from unittest.mock import AsyncMock, Mock, call

import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud, realtime
from custom_components.gruenbeck_cloud.api.exceptions import (
    PyGruenbeckCloudError,
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseStatusError,
)


@pytest.fixture
def api() -> Mock:
    """Simulate the three realtime control calls and one HTTP read."""
    return Mock(
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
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
    """Probe after five seconds, leave, then wait five seconds and read once."""
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update) is True
    assert api.mock_calls == [
        call.enter_sd(),
        call.refresh_sd(),
        call.wait(5),
        call.refresh_sd(),
        call.leave_sd(),
        call.wait(5),
        call.read_update(),
    ]
    assert wait.await_args_list == [call(5), call(5)]
    api.connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter_sd", "refresh_sd"])
@pytest.mark.parametrize("error", [TimeoutError, PyGruenbeckCloudResponseStatusError])
async def test_control_failure_falls_back_once(
    api: Mock, wait: AsyncMock, stage: str, error: type[Exception]
) -> None:
    """Attempt cleanup first, then read once without waiting or retrying."""
    getattr(api, stage).side_effect = error("secret")
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update) is False
    expected = [call.enter_sd()]
    if stage == "refresh_sd":
        expected.append(call.refresh_sd())
    assert api.mock_calls == [*expected, call.leave_sd(), call.read_update()]
    wait.assert_not_awaited()
    api.connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter_sd", "refresh_sd", "read_update"])
async def test_auth_failure_preserved(api: Mock, wait: AsyncMock, stage: str) -> None:
    """Propagate missing authentication to the coordinator after cleanup."""
    getattr(api, stage).side_effect = PyGruenbeckCloudMissingAuthTokenError("secret")
    api.leave_sd.side_effect = TimeoutError("secret cleanup error")
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(PyGruenbeckCloudMissingAuthTokenError):
        await session.refresh(api.read_update)
    api.leave_sd.assert_awaited_once()
    assert api.read_update.await_count == (1 if stage == "read_update" else 0)
    assert wait.await_count == (2 if stage == "read_update" else 0)
    api.connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage", ["enter_sd", "refresh_sd", "leave_sd", "wait", "read_update"]
)
async def test_cancellation_cleans_up(api: Mock, wait: AsyncMock, stage: str) -> None:
    """Attempt leave once and never start a second session on cancellation."""
    getattr(api, stage).side_effect = asyncio.CancelledError
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(asyncio.CancelledError):
        await session.refresh(api.read_update)
    api.enter_sd.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    assert api.read_update.await_count == (1 if stage == "read_update" else 0)
    api.connect.assert_not_awaited()
    expected = [call.enter_sd()]
    if stage != "enter_sd":
        expected.append(call.refresh_sd())
    if stage in ("wait", "leave_sd", "read_update"):
        expected.append(call.wait(5))
    if stage in ("leave_sd", "read_update"):
        expected.append(call.refresh_sd())
    expected.append(call.leave_sd())
    if stage == "read_update":
        expected.append(call.wait(5))
        expected.append(call.read_update())
    assert api.mock_calls == expected


@pytest.mark.asyncio
async def test_update_failure_preserves_primary_error(
    api: Mock, wait: AsyncMock
) -> None:
    """Preserve the read failure after an earlier failed leave, without retrying."""
    api.read_update.side_effect = RuntimeError("primary")
    api.leave_sd.side_effect = RuntimeError("cleanup")
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(RuntimeError, match="primary"):
        await session.refresh(api.read_update)
    assert wait.await_args_list == [call(5), call(5)]
    api.read_update.assert_awaited_once()
    api.leave_sd.assert_awaited_once()


@pytest.mark.asyncio
async def test_leave_failure_is_logged_without_retry(
    api: Mock, wait: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Continue to the scheduled read without leaking raw leave error details."""
    api.leave_sd.side_effect = TimeoutError("secret cleanup error")
    session = realtime.HttpRealtimeSession(api)
    with caplog.at_level(logging.WARNING, logger=realtime.__name__):
        assert await session.refresh(api.read_update) is True
    assert "HTTP realtime leave failed: TimeoutError" in caplog.text
    assert "secret cleanup error" not in caplog.text
    assert api.mock_calls == [
        call.enter_sd(),
        call.refresh_sd(),
        call.wait(5),
        call.refresh_sd(),
        call.leave_sd(),
        call.wait(5),
        call.read_update(),
    ]
    api.read_update.assert_awaited_once()
    assert wait.await_args_list == [call(5), call(5)]
    api.connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_request_timeout(
    api: Mock, wait: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An actually suspended control call is cancelled by its deadline."""

    async def blocked_enter() -> None:
        await asyncio.Event().wait()

    api.enter_sd.side_effect = blocked_enter
    monkeypatch.setattr(realtime, "HTTP_REALTIME_REQUEST_TIMEOUT", 0)
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update) is False
    assert api.mock_calls == [call.enter_sd(), call.leave_sd(), call.read_update()]
    wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_number", [1, 2])
async def test_task_cancel_during_wait(
    api: Mock, wait: AsyncMock, wait_number: int
) -> None:
    """Cancellation during either wait triggers exactly one leave overall."""
    session = realtime.HttpRealtimeSession(api)
    waiting = asyncio.Event()

    async def blocked_wait(_: int) -> None:
        if wait.await_count == wait_number:
            waiting.set()
            await asyncio.Event().wait()

    wait.side_effect = blocked_wait
    poll = asyncio.create_task(session.refresh(api.read_update))
    await asyncio.wait_for(waiting.wait(), timeout=1)
    assert api.leave_sd.await_count == wait_number - 1
    api.read_update.assert_not_awaited()
    poll.cancel()
    with pytest.raises(asyncio.CancelledError):
        await poll
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_not_awaited()
    api.connect.assert_not_awaited()
    await session.close()


@pytest.mark.asyncio
async def test_close_waits_for_cleanup(api: Mock, wait: AsyncMock) -> None:
    """Disconnect waits for a pending leave and the following HTTP read."""
    session = realtime.HttpRealtimeSession(api)
    leaving = asyncio.Event()
    resume = asyncio.Event()

    async def blocked_leave() -> None:
        leaving.set()
        await resume.wait()

    api.leave_sd.side_effect = blocked_leave
    poll = asyncio.create_task(session.refresh(api.read_update))
    await leaving.wait()
    wait.assert_awaited_once_with(5)
    api.read_update.assert_not_awaited()
    closing = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    assert not closing.done()
    resume.set()
    assert await poll is True
    await closing
    assert api.mock_calls == [
        call.enter_sd(),
        call.refresh_sd(),
        call.wait(5),
        call.refresh_sd(),
        call.leave_sd(),
        call.wait(5),
        call.read_update(),
    ]
    with pytest.raises(PyGruenbeckCloudError, match="closed"):
        await session.refresh(api.read_update)
    api.enter_sd.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_deadline_clears_previous_sample() -> None:
    """A blocked /update becomes unknown and other device data stays usable."""
    device = Mock()
    device.realtime = cloud._realtime_from_update({"mresidcap1": 77})
    coordinator = Mock()

    async def blocked_read(_: Mock) -> None:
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
async def test_probe_limit(
    api: Mock, wait: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Stop probing after four attempts and keep both waits."""
    session = realtime.HttpRealtimeSession(api)
    caplog.set_level(logging.DEBUG)
    for count in (2, 4, 6, 8, 9):
        assert await session.refresh(api.read_update)
        assert api.refresh_sd.await_count == count
    assert api.leave_sd.await_count == api.read_update.await_count == 5
    assert wait.await_args_list == [call(5)] * 10
    markers = [msg for msg in caplog.messages if "[HTTP refresh request]" in msg]
    assert markers == [
        f"Runtime diagnostics [HTTP refresh request]: {{'number': {number}}}"
        for number in [1, 2] * 4 + [1]
    ]


@pytest.mark.asyncio
async def test_probe_timeout(api: Mock, wait: AsyncMock) -> None:
    """Keep the original successful refresh and finish without another probe."""
    api.refresh_sd.side_effect = [None, TimeoutError()]
    session = realtime.HttpRealtimeSession(api)
    assert await session.refresh(api.read_update)
    assert api.refresh_sd.await_count == 2
    assert wait.await_args_list == [call(5), call(5)]
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [asyncio.CancelledError, PyGruenbeckCloudMissingAuthTokenError]
)
async def test_interrupted_probe(
    api: Mock, wait: AsyncMock, error: type[BaseException]
) -> None:
    """Leave once and propagate cancellation or missing authentication."""
    api.refresh_sd.side_effect = [None, error()]
    session = realtime.HttpRealtimeSession(api)
    with pytest.raises(error):
        await session.refresh(api.read_update)
    wait.assert_awaited_once_with(5)
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_not_awaited()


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
    assert args["url"].query["api-version"] == cloud.API_VERSION
    assert args["headers"]["Authorization"] == "Bearer test"
    assert args["json_data"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [None, TimeoutError, PyGruenbeckCloudResponseStatusError]
)
async def test_off_probe_once(
    api: Mock,
    wait: AsyncMock,
    error: type[Exception] | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Even a failed probe must not replace the sample or run twice."""
    probe = AsyncMock(side_effect=error("secret") if error else None)
    api.attach_mock(probe, "off")
    session = realtime.HttpRealtimeSession(api, off_probe=probe)
    with caplog.at_level(logging.DEBUG, logger=realtime.__name__):
        assert await session.refresh(api.read_update)
        assert api.mock_calls[-4:] == [
            call.leave_sd(),
            call.wait(5),
            call.read_update(),
            call.off(),
        ]
        assert await session.refresh(api.read_update)
    probe.assert_awaited_once()
    assert wait.await_count == 4
    assert "secret" not in caplog.text
    assert ("failed" if error else "succeeded") in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter_sd", "refresh_sd", "leave_sd"])
async def test_skip_off_after_control_failure(
    api: Mock, wait: AsyncMock, stage: str
) -> None:
    """A failed control request must never trigger the optional probe."""
    probe = AsyncMock()
    session = realtime.HttpRealtimeSession(api, off_probe=probe)
    getattr(api, stage).side_effect = TimeoutError()
    await session.refresh(api.read_update)
    probe.assert_not_awaited()
    api.read_update.assert_awaited_once()
    assert wait.await_count == (2 if stage == "leave_sd" else 0)


@pytest.mark.asyncio
async def test_cancel_off_probe(api: Mock, wait: AsyncMock) -> None:
    """Preserve cancellation and never replay the interrupted POST."""
    probe = AsyncMock(side_effect=asyncio.CancelledError())
    session = realtime.HttpRealtimeSession(api, off_probe=probe)
    with pytest.raises(asyncio.CancelledError):
        await session.refresh(api.read_update)
    assert await session.refresh(api.read_update)
    probe.assert_awaited_once()
    assert wait.await_count == 4
