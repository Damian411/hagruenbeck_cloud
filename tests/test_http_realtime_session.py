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
    """Simulate the four realtime control requests and one HTTP read."""
    return Mock(
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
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
    """Refresh twice with short waits, read during the session, then clean up."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    assert await session.refresh(api.read_update) is True
    assert api.mock_calls == [
        call.enter_sd(),
        call.refresh_sd(),
        call.wait(3),
        call.refresh_sd(),
        call.wait(2),
        call.read_update(),
        call.off(),
        call.leave_sd(),
    ]
    assert wait.await_args_list == [call(3), call(2)]
    api.connect.assert_not_awaited()
    await session.close()


@pytest.mark.asyncio
async def test_delayed_off_after_leave(
    api: Mock,
    wait: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Schedule two independent post-leave deadlines without delaying the read."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    loop = asyncio.get_running_loop()
    schedule = Mock(side_effect=[Mock(), Mock()])
    with monkeypatch.context() as patch:
        patch.setattr(loop, "call_later", schedule)
        assert await session.refresh(api.read_update)
    assert schedule.call_args_list == [
        call(15, session._start_delayed_off, 15),
        call(55, session._start_delayed_off, 55),
    ]
    assert api.mock_calls[-3:] == [call.read_update(), call.off(), call.leave_sd()]
    api.off.assert_awaited_once()
    # Fire the timers separately. A failed first delayed off must not prevent
    # the second one from running.
    api.off.side_effect = [TimeoutError("secret"), None]
    with caplog.at_level(logging.DEBUG, logger=realtime.__name__):
        for scheduled in schedule.call_args_list:
            _, callback, delay = scheduled.args
            callback(delay)
            await asyncio.sleep(0)
    await session.close()
    assert api.off.await_count == 3
    api.leave_sd.assert_awaited_once()
    assert "delayed off +15s after leave" in caplog.text
    assert "delayed off +55s after leave" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.asyncio
async def test_pending_delayed_off_cancelled_before_next_poll_and_close(
    api: Mock, wait: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prevent old timers from extending into a new integration session."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    handles = [Mock() for _ in range(4)]
    with monkeypatch.context() as patch:
        patch.setattr(
            asyncio.get_running_loop(), "call_later", Mock(side_effect=handles)
        )
        assert await session.refresh(api.read_update)
        assert await session.refresh(api.read_update)
        for handle in handles[:2]:
            handle.cancel.assert_called_once()
        for handle in handles[2:]:
            handle.cancel.assert_not_called()
        await session.close()
    for handle in handles:
        handle.cancel.assert_called_once()
    assert api.off.await_count == 2


@pytest.mark.asyncio
async def test_new_poll_waits_for_inflight_delayed_off(
    api: Mock, wait: AsyncMock
) -> None:
    """Do not start a new enter while an old delayed off is in flight."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    assert await session.refresh(api.read_update)
    started = asyncio.Event()
    resume = asyncio.Event()

    async def blocked_off() -> None:
        started.set()
        await resume.wait()

    api.off.side_effect = blocked_off
    session._start_delayed_off(15)
    await started.wait()
    poll = asyncio.create_task(session.refresh(api.read_update))
    await asyncio.sleep(0)
    try:
        assert not poll.done()
        api.enter_sd.assert_awaited_once()
    finally:
        resume.set()
        api.off.side_effect = None
        await poll
        await session.close()
    assert api.enter_sd.await_count == 2


@pytest.mark.asyncio
async def test_no_delayed_off_after_failed_leave(
    api: Mock, wait: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only schedule post-leave requests after successful leave."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    schedule = Mock()
    monkeypatch.setattr(session, "_schedule_delayed_off", schedule)
    api.leave_sd.side_effect = TimeoutError()
    assert await session.refresh(api.read_update)
    schedule.assert_not_called()
    await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter_sd", "refresh_sd"])
@pytest.mark.parametrize("error", [TimeoutError, PyGruenbeckCloudResponseStatusError])
async def test_control_failure_falls_back_once(
    api: Mock, wait: AsyncMock, stage: str, error: type[Exception]
) -> None:
    """Read once after a recoverable control failure and always clean up."""
    getattr(api, stage).side_effect = error("secret")
    session = realtime.HttpRealtimeSession(api, off=api.off)
    assert await session.refresh(api.read_update) is False
    expected = [call.enter_sd()]
    if stage == "refresh_sd":
        expected.append(call.refresh_sd())
    assert api.mock_calls == [
        *expected,
        call.read_update(),
        call.off(),
        call.leave_sd(),
    ]
    wait.assert_not_awaited()
    api.connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter_sd", "refresh_sd", "read_update"])
async def test_auth_failure_preserved(api: Mock, wait: AsyncMock, stage: str) -> None:
    """Propagate missing authentication to the coordinator after cleanup."""
    getattr(api, stage).side_effect = PyGruenbeckCloudMissingAuthTokenError("secret")
    api.leave_sd.side_effect = TimeoutError("secret cleanup error")
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with pytest.raises(PyGruenbeckCloudMissingAuthTokenError):
        await session.refresh(api.read_update)
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    assert api.read_update.await_count == (1 if stage == "read_update" else 0)
    assert wait.await_count == (2 if stage == "read_update" else 0)
    api.connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage", ["enter_sd", "refresh_sd", "off", "leave_sd", "wait", "read_update"]
)
async def test_cancellation_cleans_up(api: Mock, wait: AsyncMock, stage: str) -> None:
    """Attempt both cleanup calls once, even on cancellation."""
    getattr(api, stage).side_effect = asyncio.CancelledError
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with pytest.raises(asyncio.CancelledError):
        await session.refresh(api.read_update)
    api.enter_sd.assert_awaited_once()
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    expected_reads = 1 if stage in ("read_update", "off", "leave_sd") else 0
    assert api.read_update.await_count == expected_reads
    api.connect.assert_not_awaited()
    expected = [call.enter_sd()]
    if stage != "enter_sd":
        expected.append(call.refresh_sd())
    if stage in ("wait", "off", "leave_sd", "read_update"):
        expected.append(call.wait(3))
    if stage in ("off", "leave_sd", "read_update"):
        expected.extend([call.refresh_sd(), call.wait(2), call.read_update()])
    expected.extend([call.off(), call.leave_sd()])
    assert api.mock_calls == expected


@pytest.mark.asyncio
async def test_update_failure_preserves_primary_error(
    api: Mock, wait: AsyncMock
) -> None:
    """Preserve the read failure despite subsequent cleanup failures."""
    api.read_update.side_effect = RuntimeError("primary")
    api.off.side_effect = RuntimeError("off cleanup")
    api.leave_sd.side_effect = RuntimeError("leave cleanup")
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with pytest.raises(RuntimeError, match="primary"):
        await session.refresh(api.read_update)
    assert wait.await_args_list == [call(3), call(2)]
    api.read_update.assert_awaited_once()
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()


@pytest.mark.asyncio
async def test_leave_failure_is_logged_without_retry(
    api: Mock, wait: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep the completed read without leaking raw leave error details."""
    api.leave_sd.side_effect = TimeoutError("secret cleanup error")
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with caplog.at_level(logging.WARNING, logger=realtime.__name__):
        assert await session.refresh(api.read_update) is True
    assert "HTTP realtime leave failed: TimeoutError" in caplog.text
    assert "secret cleanup error" not in caplog.text
    assert api.mock_calls == [
        call.enter_sd(),
        call.refresh_sd(),
        call.wait(3),
        call.refresh_sd(),
        call.wait(2),
        call.read_update(),
        call.off(),
        call.leave_sd(),
    ]
    api.read_update.assert_awaited_once()
    assert wait.await_args_list == [call(3), call(2)]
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
    session = realtime.HttpRealtimeSession(api, off=api.off)
    assert await session.refresh(api.read_update) is False
    assert api.mock_calls == [
        call.enter_sd(),
        call.read_update(),
        call.off(),
        call.leave_sd(),
    ]
    wait.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_number", [1, 2])
async def test_task_cancel_during_wait(
    api: Mock, wait: AsyncMock, wait_number: int
) -> None:
    """Cancellation during either wait triggers both cleanup requests."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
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
    api.read_update.assert_not_awaited()
    poll.cancel()
    with pytest.raises(asyncio.CancelledError):
        await poll
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_not_awaited()
    api.connect.assert_not_awaited()
    await session.close()


@pytest.mark.asyncio
async def test_close_waits_for_cleanup(api: Mock, wait: AsyncMock) -> None:
    """Disconnect waits for pending cleanup after the completed HTTP read."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    leaving = asyncio.Event()
    resume = asyncio.Event()

    async def blocked_leave() -> None:
        leaving.set()
        await resume.wait()

    api.leave_sd.side_effect = blocked_leave
    poll = asyncio.create_task(session.refresh(api.read_update))
    await leaving.wait()
    assert wait.await_args_list == [call(3), call(2)]
    api.read_update.assert_awaited_once()
    api.off.assert_awaited_once()
    closing = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    assert not closing.done()
    resume.set()
    assert await poll is True
    await closing
    assert api.mock_calls == [
        call.enter_sd(),
        call.refresh_sd(),
        call.wait(3),
        call.refresh_sd(),
        call.wait(2),
        call.read_update(),
        call.off(),
        call.leave_sd(),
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
async def test_two_refreshes_on_every_poll(
    api: Mock, wait: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep both refreshes and both cleanup requests on every poll."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    caplog.set_level(logging.DEBUG)
    for count in (2, 4, 6, 8, 10):
        assert await session.refresh(api.read_update)
        assert api.refresh_sd.await_count == count
    assert api.off.await_count == api.leave_sd.await_count == 5
    assert api.read_update.await_count == 5
    assert wait.await_args_list == [call(3), call(2)] * 5
    sessions = [msg for msg in caplog.messages if "[HTTP realtime session]" in msg]
    assert len(sessions) == 5
    assert all("'wait_seconds': 5" in msg for msg in sessions)
    markers = [msg for msg in caplog.messages if "[HTTP refresh request]" in msg]
    assert markers == [
        f"Runtime diagnostics [HTTP refresh request]: {{'number': {number}}}"
        for number in [1, 2] * 5
    ]


@pytest.mark.asyncio
async def test_second_refresh_timeout(api: Mock, wait: AsyncMock) -> None:
    """Keep the first successful refresh and do not retry the second."""
    api.refresh_sd.side_effect = [None, TimeoutError()]
    session = realtime.HttpRealtimeSession(api, off=api.off)
    assert await session.refresh(api.read_update)
    assert api.refresh_sd.await_count == 2
    assert wait.await_args_list == [call(3), call(2)]
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [asyncio.CancelledError, PyGruenbeckCloudMissingAuthTokenError]
)
async def test_interrupted_second_refresh(
    api: Mock, wait: AsyncMock, error: type[BaseException]
) -> None:
    """Clean up once and propagate cancellation or missing authentication."""
    api.refresh_sd.side_effect = [None, error()]
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with pytest.raises(error):
        await session.refresh(api.read_update)
    wait.assert_awaited_once_with(3)
    api.off.assert_awaited_once()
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
    assert args["data"] is None
    assert args.get("json_data") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [None, TimeoutError, PyGruenbeckCloudResponseStatusError]
)
async def test_off_once_per_session(
    api: Mock,
    wait: AsyncMock,
    error: type[Exception] | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Off never replaces the sample and is attempted once on each poll."""
    api.off.side_effect = error("secret") if error else None
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with caplog.at_level(logging.DEBUG, logger=realtime.__name__):
        for _ in range(2):
            assert await session.refresh(api.read_update)
            assert api.mock_calls[-4:] == [
                call.wait(2),
                call.read_update(),
                call.off(),
                call.leave_sd(),
            ]
    assert api.off.await_count == api.leave_sd.await_count == 2
    assert wait.await_count == 4
    assert "secret" not in caplog.text
    assert ("failed" if error else "succeeded") in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter_sd", "refresh_sd", "leave_sd"])
async def test_off_after_control_failure(
    api: Mock, wait: AsyncMock, stage: str
) -> None:
    """A failed control may have reached the server; attempt both cleanup calls."""
    session = realtime.HttpRealtimeSession(api, off=api.off)
    getattr(api, stage).side_effect = TimeoutError()
    await session.refresh(api.read_update)
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_awaited_once()
    assert api.mock_calls[-3:] == [call.read_update(), call.off(), call.leave_sd()]
    assert wait.await_count == (2 if stage == "leave_sd" else 0)


@pytest.mark.asyncio
async def test_cancel_off(api: Mock, wait: AsyncMock) -> None:
    """Leave after cancelled off and retry neither until the next regular poll."""
    api.off.side_effect = [asyncio.CancelledError(), None]
    session = realtime.HttpRealtimeSession(api, off=api.off)
    with pytest.raises(asyncio.CancelledError):
        await session.refresh(api.read_update)
    assert api.mock_calls[-2:] == [call.off(), call.leave_sd()]
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    assert await session.refresh(api.read_update)
    assert api.off.await_count == api.leave_sd.await_count == 2
    assert wait.await_count == 4


@pytest.mark.asyncio
async def test_off_deadline_does_not_prevent_leave(
    api: Mock, wait: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An actually suspended off request is bounded, and leave still runs."""

    async def blocked_off() -> None:
        await asyncio.Event().wait()

    api.off.side_effect = blocked_off
    monkeypatch.setattr(realtime, "HTTP_REALTIME_REQUEST_TIMEOUT", 0)
    session = realtime.HttpRealtimeSession(api, off=api.off)
    assert await session.refresh(api.read_update)
    api.off.assert_awaited_once()
    api.leave_sd.assert_awaited_once()
    api.read_update.assert_awaited_once()
    assert api.mock_calls[-2:] == [call.off(), call.leave_sd()]
