"""Bounded realtime sessions inspired by upstream hagruenbeck_cloud PR #287."""
from __future__ import annotations

import asyncio
from asyncio import sleep
from collections.abc import Awaitable, Callable
from contextlib import suppress
import json
import logging
from time import monotonic
from typing import Any

from aiohttp import ClientError, WSMsgType
from marshmallow import ValidationError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import PyGruenbeckCloud
from .api.const import (
    API_WS_RESPONSE_TYPE_DATA,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    API_WS_RESPONSE_TYPE_PING,
)
from .api.exceptions import (
    ApiError,
    AuthenticationError,
    ClientStateError,
    ConnectionFailure,
    RequestTimeoutError,
)
from .api_debug import observe_websocket
from .auth_diagnostics import DiagnosticGruenbeckCloud
from .runtime_debug import debug_snapshot

_LOGGER = logging.getLogger(__name__)
_SESSION_TIMEOUT = 10
_WS_REFRESH_DELAY = 5
HTTP_REALTIME_REQUEST_TIMEOUT = 10
_HTTP_REALTIME_FIRST_WAIT_SECONDS = 10
_HTTP_REALTIME_RETRY_WAIT_SECONDS = 2
_RECONNECT_SECONDS = 55 * 60
_MESSAGE_TYPES = frozenset({"CurrSlow", "Current"})


class HttpRealtimeSession:
    """Request a short realtime sample without opening a WebSocket."""

    def __init__(self, api: PyGruenbeckCloud) -> None:
        """Serialize polls without opening a device session."""
        self.api = api
        self._lock = asyncio.Lock()
        self._closed = False

    async def refresh(
        self,
        read_update: Callable[[], Awaitable[dict[str, Any] | None]],
        apply_update: Callable[[dict[str, Any] | None], None] | None = None,
    ) -> bool:
        """Read /update once and apply the sample after conditional refreshes."""
        async with self._lock:
            if self._closed:
                raise ClientStateError("HTTP realtime session is closed")
            device = self.api.device
            if device is not None:
                device.http_refresh_sample = {}
            try:
                return await self._refresh(read_update, apply_update)
            finally:
                if device is not None:
                    device.http_refresh_sample = None

    async def _request_refresh(self, number: int) -> bool:
        """Identify the following masked HTTP timing and payload in debug logs."""
        debug_snapshot("HTTP refresh request", lambda: {"number": number})
        async with asyncio.timeout(HTTP_REALTIME_REQUEST_TIMEOUT):
            return await self.api.refresh_sd()

    async def _refresh(
        self,
        read_update: Callable[[], Awaitable[dict[str, Any] | None]],
        apply_update: Callable[[dict[str, Any] | None], None] | None,
    ) -> bool:
        """Return whether the first refresh request succeeded."""
        started = monotonic()
        refreshed = False
        first_has_data = False
        second_attempted = False
        second_has_data = False
        third_attempted = False
        third_has_data = False
        wait_seconds = 0

        async def try_refresh(number: int) -> bool | None:
            """Distinguish an empty response from a recoverable request error."""
            try:
                return await self._request_refresh(number)
            except AuthenticationError:
                raise
            except (
                ClientError,
                ApiError,
                TimeoutError,
                ValidationError,
                ValueError,
                TypeError,
            ) as err:
                _LOGGER.debug(
                    "HTTP realtime refresh %s failed: %s", number, type(err).__name__
                )
                return None

        try:
            first = await try_refresh(1)
            refreshed = first is not None
            first_has_data = bool(first)
            if refreshed:
                await sleep(_HTTP_REALTIME_FIRST_WAIT_SECONDS)
                wait_seconds += _HTTP_REALTIME_FIRST_WAIT_SECONDS
            update = await read_update()
            if first is False:
                await sleep(_HTTP_REALTIME_RETRY_WAIT_SECONDS)
                wait_seconds += _HTTP_REALTIME_RETRY_WAIT_SECONDS
                second_attempted = True
                second = await try_refresh(2)
                second_has_data = bool(second)
                if second is False:
                    await sleep(_HTTP_REALTIME_RETRY_WAIT_SECONDS)
                    wait_seconds += _HTTP_REALTIME_RETRY_WAIT_SECONDS
                    third_attempted = True
                    third_has_data = bool(await try_refresh(3))
            if apply_update is not None:
                apply_update(update)
        finally:
            debug_snapshot(
                "HTTP realtime session",
                lambda: {
                    "elapsed_seconds": monotonic() - started,
                    "refresh_succeeded": refreshed,
                    "first_refresh_has_data": first_has_data,
                    "second_refresh_attempted": second_attempted,
                    "second_refresh_has_data": second_has_data,
                    "third_refresh_attempted": third_attempted,
                    "third_refresh_has_data": third_has_data,
                    "wait_seconds": wait_seconds,
                },
            )
        return refreshed

    async def close(self) -> None:
        """Wait for in-flight session cleanup before closing the API client."""
        async with self._lock:
            self._closed = True


class RealtimeCloud(DiagnosticGruenbeckCloud):
    """Hook the first enter inside the vendored client's connect sequence."""

    _before_enter: Callable[[], Awaitable[None]] | None = None

    async def connect_with_listener(
        self, prepare: Callable[[], Awaitable[None]]
    ) -> None:
        """Scope the handshake gate to this connection attempt."""
        self._before_enter = prepare
        try:
            await self.connect()
        finally:
            self._before_enter = None

    async def enter_sd(self) -> None:
        """Wait for the reader only when opening a new WebSocket."""
        if self._before_enter is not None:
            await self._before_enter()
        await super().enter_sd()


class RealtimeSession:
    """Collect a bounded sample while reusing an idle cloud connection."""

    def __init__(
        self, api: RealtimeCloud, hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        """Keep session ownership separate from the coordinator's HTTP polling."""
        self.api = api
        self._hass = hass
        self._entry = entry
        self._lock = asyncio.Lock()
        self._done = asyncio.Event()
        self._enter_started = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._connected_at: float | None = None
        self._types: set[str] = set()
        self._received = False
        self._ping_attempted = False
        self._active = False
        self._closed = False

    def _handle_frame(self, raw: str) -> bool:
        """Process one record and indicate whether to send a SignalR ping."""
        if not self._active:
            return False
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return False
        if not isinstance(data, dict):
            return False
        if data.get("type") == API_WS_RESPONSE_TYPE_PING:
            return not self._ping_attempted
        self._handle_device_data(data)
        return False

    def _handle_device_data(self, data: dict[str, Any]) -> None:
        """Accept only validated device messages; never log raw exceptions."""
        device = self.api.device
        if device is None:
            return
        if (
            data.get("type") != API_WS_RESPONSE_TYPE_DATA
            or data.get("target") not in API_WS_RESPONSE_TYPE_DATA_TARGETS
        ):
            return
        arguments = data.get("arguments")
        if (
            not isinstance(arguments, list)
            or not arguments
            or not all(
                isinstance(message, dict) and message.get("id") == device.serial_number
                for message in arguments
            )
            or not any(set(message) - {"id", "type"} for message in arguments)
        ):
            return
        try:
            device.update_from_ws_response(data)
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOGGER.debug("Ignoring invalid realtime data: %s", type(err).__name__)
            return
        self._received = True
        for message in arguments:
            kind = message.get("type")
            if isinstance(kind, str) and kind in _MESSAGE_TYPES:
                self._types.add(kind)
        if self._types >= _MESSAGE_TYPES:
            self._done.set()

    async def _prepare_socket(self) -> None:
        """Start the sole reader after the handshake request, before enter."""
        ready: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        started = monotonic()
        self._enter_started.clear()
        _LOGGER.debug("SignalR listener starting before enter")
        self._task = self._entry.async_create_background_task(
            self._hass, self._listen(ready), "gruenbeck-cloud-realtime"
        )
        if not await ready or self._task.done() or not self.api.connected:
            raise ConnectionFailure("SignalR handshake failed")
        self._connected_at = monotonic()
        _LOGGER.debug(
            "SignalR handshake confirmed before enter after %.3fs",
            self._connected_at - started,
        )
        self._active = True
        self._enter_started.set()

    async def _listen(self, ready: asyncio.Future[bool] | None = None) -> None:
        """Drain SignalR messages without publishing outside a polling cycle."""
        # The pinned library has no public interface for split SignalR frames.
        socket = self.api._ws_client  # pylint: disable=protected-access
        try:
            with observe_websocket():
                while socket is not None and not socket.closed:
                    message = await socket.receive()
                    if message.type == WSMsgType.TEXT:
                        records = message.data
                        if ready is not None and not ready.done():
                            # Never pass handshake errors to payload diagnostics.
                            first, delimiter, records = records.partition("\x1e")
                            if not delimiter or json.loads(first) != {}:
                                break
                            ready.set_result(True)
                            # Resume the waiting enter before routing bundled records.
                            await self._enter_started.wait()
                            self.api.logger.debug(
                                "WebSocket Message received: %s", "{}"
                            )
                            if not records:
                                continue
                        # Route diagnostics through the existing sanitized filter.
                        self.api.logger.debug("WebSocket Message received: %s", records)
                        # Process all records before awaiting a write.
                        reply = False
                        for raw in records.split("\x1e"):
                            if raw.strip() and self._handle_frame(raw):
                                reply = True
                        if reply and not socket.closed:
                            self._ping_attempted = True
                            try:
                                await socket.send_str('{"type":6}\x1e')
                            except Exception as err:  # pylint: disable=broad-exception-caught
                                _LOGGER.debug(
                                    "SignalR ping send failed: %s", type(err).__name__
                                )
                            else:
                                _LOGGER.debug("SignalR ping sent")
                    elif message.type in (
                        WSMsgType.CLOSE,
                        WSMsgType.CLOSED,
                        WSMsgType.CLOSING,
                        WSMsgType.ERROR,
                        WSMsgType.BINARY,
                    ):
                        break
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOGGER.debug("Realtime listener stopped: %s", type(err).__name__)
        finally:
            if ready is not None and not ready.done():
                ready.set_result(False)
            self._done.set()

    async def _drop_connection(self) -> None:
        """Cancel the reader and discard the socket's owned ClientSession."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        # disconnect() in 1.3.3 calls leave again and can skip closing a dead socket.
        # Clear only the private WebSocket objects; retain the ordinary HTTP client.
        # pylint: disable=protected-access
        session = self.api._ws_session
        self.api._ws_client = None
        self.api._ws_session = None
        # pylint: enable=protected-access
        self._connected_at = None
        if session is not None and not session.closed:
            try:
                async with asyncio.timeout(_SESSION_TIMEOUT):
                    await session.close()
            except Exception as err:  # pylint: disable=broad-exception-caught
                _LOGGER.warning(
                    "Realtime socket cleanup failed: %s", type(err).__name__
                )

    def _needs_connection(self) -> bool:
        """Renew stale or disconnected sockets before a new session."""
        return (
            not self.api.connected
            or self._task is None
            or self._task.done()
            or self._connected_at is None
            or monotonic() - self._connected_at >= _RECONNECT_SECONDS
        )

    async def _wait_for_sample(self, started: float) -> None:
        """Keep the same reader and sample across both refresh requests."""
        debug_snapshot(
            "WebSocket refresh",
            lambda: {
                "number": 1,
                "status": "completed",
                "elapsed": monotonic() - started,
            },
        )
        try:
            async with asyncio.timeout(_WS_REFRESH_DELAY):
                await self._done.wait()
            return
        except TimeoutError:
            # The outer session deadline still covers refresh 2 and its response.
            if self._done.is_set() or not self.api.connected:
                return
        debug_snapshot(
            "WebSocket refresh",
            lambda: {
                "number": 2,
                "status": "started",
                "elapsed": monotonic() - started,
                "received_types": sorted(self._types),
            },
        )
        await self.api.refresh_sd()
        await self._done.wait()

    async def _attempt(self) -> bool:
        """Run one bounded session and report whether it received device data."""
        if self._needs_connection():
            await self._drop_connection()
        self._types.clear()
        self._received = False
        self._ping_attempted = False
        self._done.clear()
        self._active = self.api.connected
        left = False
        started = monotonic()
        try:
            async with asyncio.timeout(_SESSION_TIMEOUT):
                if self._active:
                    await self.api.enter_sd()
                    await self.api.refresh_sd()
                else:
                    await self.api.connect_with_listener(self._prepare_socket)
                await self._wait_for_sample(started)
        except AuthenticationError:
            # Even a partial sample cannot make a rejected session reusable.
            self._received = False
            raise
        except (TimeoutError, RequestTimeoutError):
            _LOGGER.debug("Realtime sample timed out")
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOGGER.debug("Realtime session failed: %s", type(err).__name__)
        finally:
            # A failed enter may have reached the server. A failed handshake cannot.
            entered = self._active
            self._active = False
            try:
                if entered:
                    async with asyncio.timeout(_SESSION_TIMEOUT):
                        await self.api.leave_sd()
                    left = True
            except Exception as err:  # pylint: disable=broad-exception-caught
                _LOGGER.warning("Realtime leave failed: %s", type(err).__name__)
            finally:
                if not left or not self._received:
                    await self._drop_connection()
                debug_snapshot(
                    "realtime session",
                    lambda: {
                        "elapsed_seconds": monotonic() - started,
                        "received_types": sorted(self._types),
                        "received_data": self._received,
                        "leave_succeeded": left,
                    },
                )
        return self._received

    async def refresh(self) -> bool:
        """Use one realtime session per poll, including when no data arrives."""
        async with self._lock:
            if self._closed:
                return False
            try:
                return await self._attempt()
            except asyncio.CancelledError:
                await self._drop_connection()
                raise

    async def reset(self) -> None:
        """Discard the socket after a failed HTTP poll."""
        async with self._lock:
            await self._drop_connection()

    async def close(self) -> None:
        """Stop the reader and prevent new realtime sessions on unload."""
        async with self._lock:
            self._closed = True
            await self._drop_connection()
