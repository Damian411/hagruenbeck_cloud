"""Exercise the vendored SignalR transport without real WebSockets."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientConnectionError, ClientPayloadError, InvalidURL, WSMsgType
import pytest

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud, pygruenbeck_cloud
from custom_components.gruenbeck_cloud.api.const import (
    API_WS_INITIAL_MESSAGE,
    API_WS_REQUEST_TIMEOUT,
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    API_WS_RESPONSE_TYPE_PING,
)
from custom_components.gruenbeck_cloud.api.exceptions import (
    ConnectionFailure,
    RequestTimeoutError,
    ResponseError,
    TransportError,
)
from custom_components.gruenbeck_cloud.api.models import Device


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> PyGruenbeckCloud:
    """Inject synthetic authentication; never open a real connection."""
    client = PyGruenbeckCloud("test-user", "test-password")
    monkeypatch.setattr(
        client, "_get_web_access_token", AsyncMock(return_value="test-web-token")
    )
    monkeypatch.setattr(
        client,
        "_http_request",
        AsyncMock(side_effect=AssertionError("Unexpected HTTP")),
    )
    return client


def _device() -> Device:
    """Build a synthetic device for exercising real message decoding."""
    return Device(
        type=121,
        has_error=False,
        id="test-device",
        series="softliQ.SE",
        serial_number="test-serial",
        name="Test device",
        register=True,
    )


def _data(serial: str = "test-serial") -> dict[str, object]:
    """Construct an ordinary device data message."""
    return {
        "type": API_WS_RESPONSE_TYPE_DATA,
        "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
        "arguments": [{"id": serial, "mflow1": 0, "mrescapa1": 1234}],
    }


@pytest.mark.asyncio
async def test_connect_negotiate_handshake_and_disconnect(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check both negotiation requests, handshake, realtime commands and cleanup."""
    await client.set_device(_device(), init=False)
    request = AsyncMock(
        side_effect=[
            {"url": "https://example.invalid", "accessToken": "test-ws-token"},
            {"connectionId": "test-connection"},
            {},
            "",
            {},
        ]
    )
    monkeypatch.setattr(client, "_http_request", request)
    socket = Mock(closed=False, send_str=AsyncMock())
    session = Mock(
        closed=False, ws_connect=AsyncMock(return_value=socket), close=AsyncMock()
    )
    factory = Mock(return_value=session)
    monkeypatch.setattr(pygruenbeck_cloud, "ClientSession", factory)
    await client.connect()
    assert client.connected
    assert request.await_count == 4
    calls = request.await_args_list
    assert calls[0].kwargs["url"].path == "/api/realtime/negotiate"
    assert calls[0].kwargs["headers"]["Authorization"] == "Bearer test-web-token"
    assert calls[1].kwargs["url"].path == "/client/negotiate"
    assert calls[1].kwargs["headers"]["Authorization"] == "Bearer test-ws-token"
    assert dict(calls[1].kwargs["url"].query) == {"hub": "gruenbeck"}
    assert not calls[0].kwargs["url"].query
    for negotiation, method in zip(calls[:2], ("GET", "POST"), strict=True):
        args = negotiation.kwargs
        assert args["method"] == method
        assert args["data"] == {}
        assert args.get("json_data") is None
        assert (args.get("expected_status_codes") or [200]) == [200]
        assert not args["use_cookies"]
        assert not args.get("allow_redirects", False)
    assert calls[2].kwargs["url"].path.endswith("/realtime/enter")
    assert calls[3].kwargs["url"].path.endswith("/realtime/refresh")
    for control in calls[2:4]:
        assert control.kwargs["data"] is None
        assert control.kwargs.get("json_data") is None
    factory.assert_called_once()
    assert factory.call_args.kwargs["timeout"].total == API_WS_REQUEST_TIMEOUT
    session.ws_connect.assert_awaited_once()
    kwargs = session.ws_connect.await_args.kwargs
    assert kwargs["url"].scheme == "wss"
    assert kwargs["url"].query["id"] == "test-connection"
    assert kwargs["url"].query["access_token"] == "test-ws-token"
    assert kwargs["heartbeat"] == 30
    socket.send_str.assert_awaited_once_with(API_WS_INITIAL_MESSAGE)
    await client.connect()
    assert request.await_count == 4
    await client.disconnect()
    assert request.await_count == 5
    assert request.await_args is not None
    assert request.await_args.kwargs["url"].path.endswith("/realtime/leave")
    assert request.await_args.kwargs["data"] is None
    assert request.await_args.kwargs.get("json_data") is None
    session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("invalid", [[], {}])
async def test_negotiation_invalid_response(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    stage: int,
    invalid: object,
) -> None:
    """Reject an invalid negotiation response before opening a WebSocket."""
    if stage == 1:
        payload: list[object] = [invalid]
    else:
        payload = [
            {"url": "https://example.invalid", "accessToken": "test-ws-token"},
            invalid,
        ]
    request = AsyncMock(side_effect=payload)
    monkeypatch.setattr(client, "_http_request", request)
    factory = Mock()
    monkeypatch.setattr(pygruenbeck_cloud, "ClientSession", factory)
    with pytest.raises(ResponseError):
        await client.connect()
    assert request.await_count == stage
    factory.assert_not_called()
    assert not client.connected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ClientConnectionError("test-error"), ConnectionFailure),
        (TimeoutError("test-error"), RequestTimeoutError),
        (ClientPayloadError("test-error"), TransportError),
        (InvalidURL("test-error"), InvalidURL),
    ],
)
async def test_connection_failure_mapping(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: type[Exception],
) -> None:
    """Map a WebSocket connection failure to the library exception."""
    monkeypatch.setattr(
        client, "_get_ws_tokens", AsyncMock(return_value=["test-token", "test-id"])
    )
    session = Mock(ws_connect=AsyncMock(side_effect=error), close=AsyncMock())
    client._ws_session = session
    with pytest.raises(expected) as exc:
        await client.connect()
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__
    assert "test-error" not in str(exc.value)
    assert not client.connected
    # Even a failed connection attempt must release the owned session.
    session.closed = False
    await client.close()
    session.close.assert_awaited_once()
    assert client._ws_session is None


@pytest.mark.asyncio
async def test_realtime_refresh_decoding(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise empty and populated refresh responses without inferring freshness."""
    device = _device()
    await client.set_device(device, init=False)
    request = AsyncMock(side_effect=[{"mflow1": 0, "mrescapa1": 1234}, "", {}])
    monkeypatch.setattr(client, "_http_request", request)
    for _ in range(3):
        await client.refresh_sd()
        assert device.realtime.current_flow_rate == 0
        assert device.realtime.remaining_capacity_volume == 1234
        assert device.realtime.current_flow_rate_2 is None
    assert request.await_count == 3


@pytest.mark.asyncio
async def test_listener_decodes_device_frame(client: PyGruenbeckCloud) -> None:
    """Decode the real model and invoke the callback for a synthetic data frame."""
    device = _device()
    await client.set_device(device, init=False)
    socket = Mock(closed=False)

    async def receive() -> Mock:
        """Deliver a single text frame and end the mocked receive loop."""
        socket.closed = True
        return Mock(type=WSMsgType.TEXT, data=json.dumps(_data()) + "\x1e")

    socket.receive = AsyncMock(side_effect=receive)
    client._ws_client = socket
    callback = Mock()
    await client.listen(callback)
    callback.assert_called_once_with(device)
    assert device.realtime.current_flow_rate == 0
    assert device.realtime.remaining_capacity_volume == 1234


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["not-json", "{}"])
async def test_listener_ignores_invalid_or_empty_frames(
    client: PyGruenbeckCloud, body: str
) -> None:
    """Ignore invalid JSON and empty objects without invoking the callback."""
    socket = Mock(closed=False)

    async def receive() -> Mock:
        """Deliver a single malformed or empty frame."""
        socket.closed = True
        return Mock(type=WSMsgType.TEXT, data=body)

    socket.receive = AsyncMock(side_effect=receive)
    client._ws_client = socket
    callback = Mock()
    await client.listen(callback)
    callback.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"type": API_WS_RESPONSE_TYPE_PING},
        {"type": 99},
        {"type": API_WS_RESPONSE_TYPE_DATA, "target": "unknown"},
        {
            "type": API_WS_RESPONSE_TYPE_DATA,
            "target": API_WS_RESPONSE_TYPE_DATA_TARGETS[0],
        },
    ],
)
def test_model_ignores_non_device_messages(payload: dict[str, object]) -> None:
    """Keep existing measurements for pings and unsupported or missing data."""
    device = _device()
    device.update_from_http_response({"mflow1": 3})
    assert device.update_from_ws_response(payload) is device
    assert device.realtime.current_flow_rate == 3


def test_model_rejects_mismatched_serial() -> None:
    """Reject a frame belonging to another device."""
    device = _device()
    with pytest.raises(ResponseError) as exc:
        device.update_from_ws_response(_data("other-device"))
    assert "other-device" not in str(exc.value)
    assert device.serial_number not in str(exc.value)
    assert device.realtime.current_flow_rate is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message_type", "error"),
    [
        (WSMsgType.ERROR, ConnectionFailure),
        (WSMsgType.BINARY, ResponseError),
        (WSMsgType.CLOSE, ConnectionFailure),
        (WSMsgType.CLOSED, ConnectionFailure),
        (WSMsgType.CLOSING, ConnectionFailure),
    ],
)
async def test_listener_transport_errors(
    client: PyGruenbeckCloud, message_type: WSMsgType, error: type[Exception]
) -> None:
    """Expose closed, failed and unsupported binary transport messages."""
    socket = Mock(closed=False, exception=Mock(return_value=RuntimeError("test")))
    socket.receive = AsyncMock(return_value=Mock(type=message_type, data=b""))
    client._ws_client = socket
    callback = Mock()
    with pytest.raises(error):
        await client.listen(callback)
    callback.assert_not_called()
    socket.receive.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_receive_and_explicit_close(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Propagate cancellation and close a connected session on explicit cleanup."""
    socket = Mock(closed=False, receive=AsyncMock(side_effect=asyncio.CancelledError()))
    session = Mock(closed=False, close=AsyncMock())
    client._ws_client = socket
    client._ws_session = session
    leave = AsyncMock()
    monkeypatch.setattr(client, "leave_sd", leave)
    callback = Mock()
    with pytest.raises(asyncio.CancelledError):
        await client.listen(callback)
    callback.assert_not_called()
    await client.close()
    leave.assert_awaited_once()
    session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_connect_prepares_reader_before_enter(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handshake gate is local to the attempt, not a mutable enter hook."""
    events: list[str] = []
    socket = Mock(
        closed=False,
        send_str=AsyncMock(side_effect=lambda _: events.append("handshake")),
    )
    owned = Mock(
        closed=False, ws_connect=AsyncMock(return_value=socket), close=AsyncMock()
    )
    monkeypatch.setattr(pygruenbeck_cloud, "ClientSession", Mock(return_value=owned))
    monkeypatch.setattr(
        client, "_get_ws_tokens", AsyncMock(return_value=["token", "id"])
    )
    monkeypatch.setattr(
        client, "enter_sd", AsyncMock(side_effect=lambda: events.append("enter"))
    )
    monkeypatch.setattr(
        client, "refresh_sd", AsyncMock(side_effect=lambda: events.append("refresh"))
    )
    prepare = AsyncMock(side_effect=lambda: events.append("prepare"))
    await client.connect_with_listener(prepare)
    assert events == ["handshake", "prepare", "enter", "refresh"]
    await client.close_websocket()
    await client.enter_sd()
    prepare.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("connected", [True, False])
async def test_disconnect_always_releases_transport(
    client: PyGruenbeckCloud, connected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close dead sockets and partial attempts even if a leave command fails."""
    owned = Mock(closed=False, close=AsyncMock())
    monkeypatch.setattr(client, "_ws_session", owned)
    monkeypatch.setattr(client, "_ws_client", Mock(closed=False) if connected else None)
    leave = AsyncMock(side_effect=ConnectionFailure("test"))
    monkeypatch.setattr(client, "leave_sd", leave)
    if connected:
        with pytest.raises(ConnectionFailure):
            await client.disconnect()
        leave.assert_awaited_once()
    else:
        await client.disconnect()
        leave.assert_not_awaited()
    await client.disconnect()
    owned.close.assert_awaited_once()
    assert client._ws_session is None
    assert client._ws_client is None


@pytest.mark.asyncio
async def test_listener_handles_multiple_records(client: PyGruenbeckCloud) -> None:
    """Use the same record decoder for bundled, malformed and valid frames."""
    device = _device()
    await client.set_device(device, init=False)
    socket = Mock(closed=False)

    async def receive() -> Mock:
        socket.closed = True
        payload = json.dumps(_data())
        return Mock(type=WSMsgType.TEXT, data=f"bad\x1e[]\x1e{{}}\x1e{payload}\x1e")

    socket.receive = AsyncMock(side_effect=receive)
    client._ws_client = socket
    callback = Mock()
    await client.listen(callback)
    callback.assert_called_once_with(device)
    assert device.realtime.remaining_capacity_volume == 1234


@pytest.mark.asyncio
async def test_manual_enter_during_pending_handshake(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manual diagnostic command must not inherit the automatic reader gate."""
    waiting = asyncio.Event()
    release = asyncio.Event()
    socket = Mock(closed=False, send_str=AsyncMock())
    owned = Mock(
        closed=False, ws_connect=AsyncMock(return_value=socket), close=AsyncMock()
    )
    monkeypatch.setattr(pygruenbeck_cloud, "ClientSession", Mock(return_value=owned))
    monkeypatch.setattr(
        client, "_get_ws_tokens", AsyncMock(return_value=["token", "id"])
    )
    await client.set_device(_device(), init=False)
    request = AsyncMock(return_value={})
    monkeypatch.setattr(client, "_http_request", request)

    async def prepare() -> None:
        waiting.set()
        await release.wait()

    task = asyncio.create_task(client.connect_with_listener(prepare))
    try:
        async with asyncio.timeout(1):
            await waiting.wait()
            await client.enter_sd()
            assert request.await_count == 1
            release.set()
            await task
        assert request.await_count == 3
        assert [
            c.kwargs["url"].path.rsplit("/", 1)[-1] for c in request.await_args_list
        ] == ["enter", "enter", "refresh"]
    finally:
        task.cancel()
        await client.close_websocket()
