"""Regression tests for bounded realtime sessions without cloud traffic."""
import asyncio
import json
from typing import cast
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from aiohttp import WSMsgType
import pytest

from custom_components.gruenbeck_cloud import coordinator as cloud, realtime
from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
)
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import Device, DeviceRealtimeInfo


def _frame(kind: str, serial: str = "serial") -> str:
    """Return a representative SignalR invocation."""
    return json.dumps(
        {
            "type": API_WS_RESPONSE_TYPE_DATA,
            "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
            "arguments": [{"id": serial, "type": kind, "mcountwater1": 123}],
        }
    )


@pytest.fixture
def session() -> realtime.RealtimeSession:
    """Use a simulated connection and actual session state machine."""
    api = Mock(
        device=Mock(serial_number="serial"),
        _ws_session=None,
        _ws_client=None,
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
        leave_sd=AsyncMock(),
        connect=AsyncMock(),
    )

    async def open_socket(prepare: Mock) -> None:
        await api.connect()
        await prepare()

    api.connect_with_listener = AsyncMock(side_effect=open_socket)
    api.websocket_messages = lambda: PyGruenbeckCloud.websocket_messages(api)
    api.send_websocket_ping = lambda: PyGruenbeckCloud.send_websocket_ping(api)
    api.close_websocket = lambda: PyGruenbeckCloud.close_websocket(api)
    type(api).connected = PropertyMock(side_effect=lambda: api._ws_client is not None)
    entry = Mock()
    entry.async_create_background_task.side_effect = (
        lambda hass, coro, name: asyncio.create_task(coro)
    )
    return realtime.RealtimeSession(api, Mock(), entry)


def _connect_with_frames(session: realtime.RealtimeSession, frames: list[str]) -> None:
    """Open a simulated socket with a blocking idle receive."""
    queue: asyncio.Queue[Mock] = asyncio.Queue()
    queue.put_nowait(Mock(type=WSMsgType.TEXT, data="{}\x1e"))
    for frame in frames:
        queue.put_nowait(Mock(type=WSMsgType.TEXT, data=frame))
    socket = Mock(closed=False, receive=queue.get)
    cast(Mock, session.api)._ws_client = socket
    cast(Mock, session.api)._ws_session = Mock(closed=False, close=AsyncMock())


@pytest.mark.asyncio
async def test_complete_session_and_socket_reuse(
    session: realtime.RealtimeSession,
) -> None:
    """Leave immediately after both message types; reuse the idle socket."""
    api = cast(Mock, session.api)
    api.connect.side_effect = lambda: _connect_with_frames(
        session, [_frame("CurrSlow") + "\x1e" + _frame("Current")]
    )
    try:
        assert await session.refresh() is True
        api.connect.assert_awaited_once()
        api.enter_sd.assert_not_awaited()
        api.refresh_sd.assert_not_awaited()
        api.leave_sd.assert_awaited_once()
        assert api.device.update_from_ws_response.call_count == 2

        async def send() -> None:
            session._handle_frame(_frame("Current"))
            session._handle_frame(_frame("CurrSlow"))

        api.refresh_sd.side_effect = send
        assert await session.refresh() is True
        api.connect.assert_awaited_once()
        api.enter_sd.assert_awaited_once()
        api.refresh_sd.assert_awaited_once()
        assert api.leave_sd.await_count == 2
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_partial_session_before_probe_deadline(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accept partial data from models that emit only one message type."""
    monkeypatch.setattr(realtime, "_SESSION_TIMEOUT", 0.02)
    cast(Mock, session.api).connect.side_effect = lambda: _connect_with_frames(
        session, [_frame("Current")]
    )
    try:
        assert await session.refresh() is True
        cast(Mock, session.api).connect.assert_awaited_once()
        cast(Mock, session.api).leave_sd.assert_awaited_once()
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_missing_data_single_session(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second refresh cannot restart the deadline or reconnect in this poll."""
    monkeypatch.setattr(realtime, "_WS_REFRESH_DELAY", 0.001)
    monkeypatch.setattr(realtime, "_SESSION_TIMEOUT", 0.1)
    api = cast(Mock, session.api)
    api.connect.side_effect = lambda: _connect_with_frames(session, [])
    api.refresh_sd.side_effect = asyncio.Event().wait
    try:
        async with asyncio.timeout(1):
            assert await session.refresh() is False
        api.connect.assert_awaited_once()
        api.enter_sd.assert_not_awaited()
        api.refresh_sd.assert_awaited_once()
        api.leave_sd.assert_awaited_once()
        assert api._ws_client is None
        assert session._task is None
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_refresh_again_on_reused_socket(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Combine partial frames from both requests on the original reader."""
    monkeypatch.setattr(realtime, "_WS_REFRESH_DELAY", 0.001)
    api = cast(Mock, session.api)
    api.connect.side_effect = lambda: _connect_with_frames(
        session, [_frame("Current"), _frame("CurrSlow")]
    )
    try:
        assert await session.refresh()
        reader = session._task
        socket = api._ws_client
        kinds = iter(("Current", "CurrSlow"))

        async def send() -> None:
            session._handle_frame(_frame(next(kinds)))

        api.refresh_sd.side_effect = send
        assert await session.refresh()
        assert session._task is reader
        assert api._ws_client is socket
        assert session._types == {"Current", "CurrSlow"}
        api.connect.assert_awaited_once()
        api.enter_sd.assert_awaited_once()
        assert api.refresh_sd.await_count == 2
        assert api.leave_sd.await_count == 2
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_second_refresh_failure_keeps_partial_data(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep earlier valid data even if the second HTTP request fails."""
    monkeypatch.setattr(realtime, "_WS_REFRESH_DELAY", 0.01)
    api = cast(Mock, session.api)
    api.connect.side_effect = lambda: _connect_with_frames(session, [_frame("Current")])
    api.refresh_sd.side_effect = TimeoutError()
    try:
        assert await session.refresh()
        api.refresh_sd.assert_awaited_once()
        api.leave_sd.assert_awaited_once()
        api.connect.assert_awaited_once()
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_closed_listener_skips_refresh(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A closed connection must not trigger another HTTP refresh."""
    monkeypatch.setattr(realtime, "_WS_REFRESH_DELAY", 0.01)
    api = cast(Mock, session.api)

    async def connect() -> None:
        _connect_with_frames(session, [])
        api._ws_client.closed = True

    api.connect.side_effect = connect
    try:
        assert not await session.refresh()
        api.refresh_sd.assert_not_awaited()
        api.leave_sd.assert_not_awaited()
        api.connect.assert_awaited_once()
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_failed_enter_and_leave(session: realtime.RealtimeSession) -> None:
    """HTTP 500 on either command stays isolated and cannot start another session."""
    api = cast(Mock, session.api)

    async def fail_enter(prepare: Mock) -> None:
        await api.connect()
        await prepare()
        raise ResponseStatusError("500")

    api.connect.side_effect = lambda: _connect_with_frames(session, [])
    api.connect_with_listener.side_effect = fail_enter
    cast(Mock, session.api).leave_sd.side_effect = ResponseStatusError("500")
    try:
        assert await session.refresh() is False
        cast(Mock, session.api).connect.assert_awaited_once()
        cast(Mock, session.api).leave_sd.assert_awaited_once()
    finally:
        await session.close()


def test_reject_wrong_device_and_idle_data(
    session: realtime.RealtimeSession,
) -> None:
    """Ignore old/foreign frames and never mistake protocol pings for measurements."""
    session._handle_frame(_frame("Current"))
    session._active = True
    session._handle_frame(_frame("Current", serial="foreign"))
    session._handle_frame('{"type":6}')
    session._handle_frame("invalid")
    cast(Mock, session.api).device.update_from_ws_response.assert_not_called()
    assert session._received is False
    assert not session._done.is_set()


@pytest.mark.asyncio
async def test_reconnect_after_55_minutes(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Renew the idle connection on the first poll after 55 minutes."""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(realtime, "monotonic", clock)
    cast(Mock, session.api).connect.side_effect = lambda: _connect_with_frames(
        session, [_frame("CurrSlow"), _frame("Current")]
    )
    try:
        assert await session.refresh() is True
        old = cast(Mock, session.api)._ws_session
        old_reader = session._task
        clock.return_value += 3300
        assert session._needs_connection() is True
        assert await session.refresh() is True
        old.close.assert_awaited_once()
        assert cast(Mock, session.api).connect.await_count == 2
        assert cast(Mock, session.api).leave_sd.await_count == 2
        assert old_reader is not None and old_reader.done()
        assert session._task is not old_reader
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_cancelled_session_leaves_and_closes(
    session: realtime.RealtimeSession,
) -> None:
    """Cancellation during the sample must still attempt leave and close."""
    entered = asyncio.Event()
    api = cast(Mock, session.api)

    async def connect(prepare: Mock) -> None:
        _connect_with_frames(session, [])
        await prepare()
        entered.set()

    api.connect_with_listener.side_effect = connect
    task = asyncio.create_task(session.refresh())
    try:
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        api.leave_sd.assert_awaited_once()
        assert api._ws_session is None
        assert api._ws_client is None
    finally:
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        await session.close()


@pytest.mark.asyncio
async def test_http_fallback_keeps_status() -> None:
    """Use the existing HTTP measurement path when no WS sample was received."""
    device = Device(
        121,
        False,
        "test-device",
        "softliQ.SE",
        "test-serial",
        "test",
        False,
        realtime=DeviceRealtimeInfo(soft_water_quantity=123),
    )

    async def incomplete_refresh(dev: Device) -> None:
        dev.realtime = DeviceRealtimeInfo(remaining_capacity_volume=45)

    coordinator = Mock(
        unsub=Mock(),
        _realtime_session=Mock(refresh=AsyncMock(return_value=False)),
        _refresh_http_realtime=AsyncMock(side_effect=incomplete_refresh),
    )
    assert (
        await cloud.GruenbeckCloudCoordinator._refresh_websocket_realtime(
            coordinator, device
        )
        is False
    )
    coordinator._refresh_http_realtime.assert_awaited_once_with(device)
    assert device.realtime.soft_water_quantity == 123
    assert device.realtime.remaining_capacity_volume == 45


@pytest.mark.asyncio
async def test_signalr_ping_once_per_session(session: realtime.RealtimeSession) -> None:
    """Reply once, process every record and reset the limit on socket reuse."""
    api = cast(Mock, session.api)
    queue: asyncio.Queue[Mock] = asyncio.Queue()
    send = AsyncMock()
    ping = '{"type":6}\x1e'

    def enqueue() -> None:
        queue.put_nowait(Mock(type=WSMsgType.TEXT, data="{}\x1e" + ping + ping))
        frames = ping + _frame("Current") + "\x1e" + _frame("CurrSlow") + "\x1e"
        queue.put_nowait(Mock(type=WSMsgType.TEXT, data=frames))

    async def connect() -> None:
        api._ws_client = Mock(closed=False, receive=queue.get, send_str=send)
        enqueue()

    api.connect.side_effect = connect
    api.refresh_sd.side_effect = enqueue
    try:
        assert await session.refresh()
        send.assert_awaited_once_with(ping)
        assert await session.refresh()
        api.connect.assert_awaited_once()
        assert send.await_count == 2
        send.assert_awaited_with(ping)
        assert api.device.update_from_ws_response.call_count == 4
        assert api.leave_sd.await_count == 2
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_signalr_ping_failure(session: realtime.RealtimeSession) -> None:
    """A failed send must not hide subsequent data or trigger a retry."""
    api = cast(Mock, session.api)
    send = AsyncMock(side_effect=RuntimeError("private"))

    async def connect() -> None:
        _connect_with_frames(
            session,
            ['{"type":6}', '{"type":6}', _frame("Current"), _frame("CurrSlow")],
        )
        api._ws_client.send_str = send

    api.connect.side_effect = connect
    try:
        assert await session.refresh()
        send.assert_awaited_once_with('{"type":6}\x1e')
        api.leave_sd.assert_awaited_once()
        assert api.device.update_from_ws_response.call_count == 2
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_idle_socket_ignores_ping(session: realtime.RealtimeSession) -> None:
    """Ignore SignalR pings outside the active collection window."""
    api = cast(Mock, session.api)
    socket = Mock(
        closed=False,
        receive=AsyncMock(
            side_effect=[
                Mock(type=WSMsgType.TEXT, data='{"type":6}\x1e'),
                Mock(type=WSMsgType.CLOSE),
            ]
        ),
        send_str=AsyncMock(),
    )
    api._ws_client = socket
    await session._listen()
    socket.send_str.assert_not_awaited()
    assert not session._received


@pytest.mark.asyncio
async def test_ping_only_still_needs_fallback(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ping alone must not count as a device sample or prevent refresh 2."""
    monkeypatch.setattr(realtime, "_WS_REFRESH_DELAY", 0.001)
    monkeypatch.setattr(realtime, "_SESSION_TIMEOUT", 0.1)
    api = cast(Mock, session.api)
    send = AsyncMock()

    async def connect() -> None:
        _connect_with_frames(session, ['{"type":6}'])
        api._ws_client.send_str = send

    api.connect.side_effect = connect
    try:
        assert not await session.refresh()
        send.assert_awaited_once_with('{"type":6}\x1e')
        api.refresh_sd.assert_awaited_once()
        api.device.update_from_ws_response.assert_not_called()
        api.leave_sd.assert_awaited_once()
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_handshake_before_enter(session: realtime.RealtimeSession) -> None:
    """Hold both HTTP commands until the single reader confirms the handshake."""
    api = cast(Mock, session.api)
    queue: asyncio.Queue[Mock] = asyncio.Queue()
    listening = asyncio.Event()
    calls: list[str] = []

    async def receive() -> Mock:
        listening.set()
        return await queue.get()

    async def connect(prepare: Mock) -> None:
        api._ws_client = Mock(closed=False, receive=receive, send_str=AsyncMock())
        await prepare()
        await api.enter_sd()
        await api.refresh_sd()

    async def enter(_client: object) -> None:
        calls.append("enter")

    client = PyGruenbeckCloud("user", "password")
    api.connect_with_listener = client.connect_with_listener
    api.refresh_sd.side_effect = lambda: calls.append("refresh")
    with (
        patch.object(client, "connect", new=connect),
        patch.object(PyGruenbeckCloud, "enter_sd", new=enter),
    ):
        api.enter_sd = client.enter_sd
        task = asyncio.create_task(session.refresh())
        try:
            async with asyncio.timeout(1):
                await listening.wait()
                assert not calls
                reader = session._task
                frames = '{}\x1e{"type":6}\x1e' + _frame("Current") + "\x1e"
                queue.put_nowait(Mock(type=WSMsgType.TEXT, data=frames))
                queue.put_nowait(Mock(type=WSMsgType.TEXT, data=_frame("CurrSlow")))
                assert await task
            assert calls == ["enter", "refresh"]
            assert session._task is reader
            api._ws_client.send_str.assert_awaited_once_with('{"type":6}\x1e')
            api.leave_sd.assert_awaited_once()
        finally:
            task.cancel()
            await session.close()


@pytest.mark.asyncio
async def test_invalid_handshake(session: realtime.RealtimeSession) -> None:
    """Reject errors and malformed handshakes without logging their content."""
    api = cast(Mock, session.api)
    for record in ('{"error":"private"}', '{"type":6}', "[]", "bad", ""):
        socket = Mock(
            closed=False,
            receive=AsyncMock(
                return_value=Mock(type=WSMsgType.TEXT, data=record + "\x1e")
            ),
        )
        api.connect.side_effect = lambda ws=socket: setattr(api, "_ws_client", ws)
        assert not await session.refresh()
        assert session._task is None
        assert api._ws_client is None
    api.logger.debug.assert_not_called()
    api.leave_sd.assert_not_awaited()
    api.refresh_sd.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_handshake(
    session: realtime.RealtimeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the existing session deadline and discard an unconfirmed socket."""
    monkeypatch.setattr(realtime, "_SESSION_TIMEOUT", 0.02)
    api = cast(Mock, session.api)
    owned = Mock(closed=False, close=AsyncMock())

    async def connect() -> None:
        api._ws_session = owned
        api._ws_client = Mock(closed=False, receive=asyncio.Event().wait)

    api.connect.side_effect = connect
    async with asyncio.timeout(1):
        assert not await session.refresh()
    owned.close.assert_awaited_once()
    api.connect.assert_awaited_once()
    api.leave_sd.assert_not_awaited()
    assert session._task is None


@pytest.mark.asyncio
async def test_cancel_during_handshake(session: realtime.RealtimeSession) -> None:
    """Cancel the reader without leaving a session that was never entered."""
    api = cast(Mock, session.api)
    listening = asyncio.Event()
    owned = Mock(closed=False, close=AsyncMock())

    async def receive() -> None:
        listening.set()
        await asyncio.Event().wait()

    async def connect() -> None:
        api._ws_session = owned
        api._ws_client = Mock(closed=False, receive=receive)

    api.connect.side_effect = connect
    task = asyncio.create_task(session.refresh())
    async with asyncio.timeout(1):
        await listening.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    api.leave_sd.assert_not_awaited()
    owned.close.assert_awaited_once()
    assert session._task is None


@pytest.mark.asyncio
async def test_realtime_auth_failure_propagates(
    session: realtime.RealtimeSession,
) -> None:
    """Do not hide permanent rejection behind HTTP fallback."""
    api = cast(Mock, session.api)
    api.connect_with_listener.side_effect = AuthenticationError()
    with pytest.raises(AuthenticationError):
        await session.refresh()
    api.connect_with_listener.assert_awaited_once()
    api.leave_sd.assert_not_awaited()
    assert session._task is None
    assert api._ws_client is None
