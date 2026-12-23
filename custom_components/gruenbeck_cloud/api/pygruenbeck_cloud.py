"""pygruenbeck_cloud is a Python library to communicate with the Grünbeck Cloud based Water softeners."""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import deepcopy
import dataclasses
from datetime import datetime
import hashlib
import json
import random
import re
import socket
from types import TracebackType
from typing import Any, Literal

import aiohttp
from aiohttp import (
    ClientConnectionError,
    ClientConnectorError,
    ClientError,
    ClientSession,
    ClientTimeout,
    ClientWebSocketResponse,
    ContentTypeError,
    InvalidURL,
    ServerDisconnectedError,
    WSMsgType,
    WSServerHandshakeError,
)
from aiohttp.typedefs import StrOrURL
from yarl import URL

from .. import api_debug
from .const import (
    API_GET_MG_INFOS_ENDPOINT,
    API_GET_MG_INFOS_ENDPOINT_HISTORY_VALUES,
    API_GET_MG_INFOS_ENDPOINT_PARAMETERS,
    API_GET_MG_INFOS_ENDPOINT_SALT_MEASUREMENTS,
    API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS,
    API_WS_CLIENT_HEADER,
    API_WS_CLIENT_QUERY,
    API_WS_CLIENT_URL,
    API_WS_HOST,
    API_WS_INITIAL_MESSAGE,
    API_WS_REQUEST_TIMEOUT,
    API_WS_SCHEME_WS,
    DEVICE_SERIES,
    HTTP_REQUEST_TIMEOUT,
    LOGIN_CODE_CHALLENGE_CHARS,
    LOGIN_STEP1_SETTINGS_REGEX,
    PARAM_NAME_ACCESS_TOKEN,
    PARAM_NAME_CODE,
    PARAM_NAME_CODE_CHALLENGE,
    PARAM_NAME_CODE_VERIFIER,
    PARAM_NAME_CONNECTION_ID,
    PARAM_NAME_CSRF_TOKEN,
    PARAM_NAME_DEVICE_ID,
    PARAM_NAME_ENDPOINT,
    PARAM_NAME_PASSWORD,
    PARAM_NAME_POLICY,
    PARAM_NAME_REFRESH_TOKEN,
    PARAM_NAME_TENANT,
    PARAM_NAME_TRANS_ID,
    PARAM_NAME_USERNAME,
    WEB_REQUESTS,
)
from .exceptions import (
    AuthenticationError,
    ClientStateError,
    ConnectionFailure,
    ParameterWriteError,
    RequestTimeoutError,
    ResponseError,
    ResponseStatusError,
    TransportError,
)
from .history import HistoryValues
from .models import DailyUsageEntry, Device, GruenbeckAuthToken
from .parameter_writes import prepare_parameter_write


def decode_signalr_record(raw: str) -> dict[str, Any] | None:
    """Decode a single SignalR JSON object without exposing malformed payloads."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


class PyGruenbeckCloud:
    """Class for communicate with the Grünbeck cloud."""

    _auth_token: GruenbeckAuthToken | None = None
    _device: Device | None = None

    def __init__(self, username: str, password: str) -> None:
        """Initialize PyGruenbeckCloud Class."""
        self.logger = api_debug.API_LOGGER
        self._username = username
        self._password = password
        # Lazily create an owned HTTP session unless one is supplied by the caller.
        self.session: ClientSession | None = None
        self._close_session = False
        self._ws_session: ClientSession | None = None
        self._ws_client: ClientWebSocketResponse | None = None
        self._token_renewal_lock = asyncio.Lock()
        self._reported_parameter_keys: frozenset[str] | None = None

        # Last responses
        self._response_log: deque[dict[str, Any]] = deque(maxlen=25)
        self._measurement_summary = api_debug.HttpMeasurementSummary()

    @staticmethod
    def _placeholder_to_values_dict(
        const: dict[str, str], values: dict[str, str]
    ) -> dict[str, str]:
        """Convert placeholder from dict to value in dict."""
        result = {}
        for key, value in const.items():
            result[key] = value.format(**values)

        return result

    @staticmethod
    def _placeholder_to_values_str(const: str, values: dict[str, str]) -> str:
        """Convert placeholder from str to values in dict."""
        return const.format(**values)

    async def _request_endpoint(
        self,
        endpoint: str,
        values: dict[str, str],
        *,
        json_data: dict[str, Any] | None = None,
    ) -> str | dict[Any, Any] | list[Any]:
        """Build one configured HTTP request and execute it through the transport."""
        spec = WEB_REQUESTS[endpoint]
        url = URL.build(
            scheme=spec["scheme"],
            host=spec["host"],
            port=spec["port"],
            path=self._placeholder_to_values_str(spec["path"], values),
            query=self._placeholder_to_values_dict(spec["query_params"], values),
        )
        headers = self._placeholder_to_values_dict(spec["headers"], values)
        # JSON commands use either the configured body or a validated write payload.
        # Form bodies must stay form-encoded; None must stay distinct from {}.
        data = spec["data"]
        if spec["json_data"]:
            if json_data is None:
                json_data = data.copy()
            data = None
        elif data is not None:
            data = self._placeholder_to_values_dict(data, values)

        return await self._http_request(
            url=url,
            headers=headers,
            method=spec["method"],
            data=data,
            json_data=json_data,
            use_cookies=spec["use_cookies"],
            expected_status_codes=spec.get("expected_status_codes"),
        )

    @staticmethod
    async def _get_code_challenge() -> list[str]:
        """Get Grünbeck Cloud API Code Challenge."""
        challenge_hash = ""
        result = ""

        while (
            challenge_hash == ""
            or "+" in challenge_hash
            or "/" in challenge_hash
            or "=" in challenge_hash
            or "+" in result
            or "/" in result
        ):
            result = "".join(
                random.choice(LOGIN_CODE_CHALLENGE_CHARS) for _ in range(64)
            )
            result = base64.b64encode(result.encode()).decode().rstrip("=")
            hash_object = hashlib.sha256(result.encode())
            challenge_hash = base64.b64encode(hash_object.digest()).decode()[:-1]

        return [result, challenge_hash]

    async def get_diagnostics(self) -> list[dict[str, Any]]:
        """Export independent snapshots in the existing base64 response format."""
        result = deepcopy(list(self._response_log))
        for record in result:
            if "response" in record:
                record["response"] = base64.b64encode(record["response"].encode())
        return result

    async def login(self) -> None:
        """Login to Grünbeck Cloud."""
        code_verifier, code_challenge = await self._get_code_challenge()

        auth_data = await self._login_step1(code_challenge)

        await self._login_step2(auth_data)

        code = await self._login_step3(auth_data)

        response = await self._login_step4(auth_data, code, code_verifier)

        try:
            self._auth_token = GruenbeckAuthToken(
                access_token=response["access_token"],
                refresh_token=response["refresh_token"],
                not_before=datetime.fromtimestamp(response["not_before"]),
                expires_on=datetime.fromtimestamp(response["expires_on"]),
                expires_in=response["expires_in"],
                tenant=auth_data["tenant"],
            )
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise ResponseError("Invalid login token response") from None

    async def _login_step1(self, code_challenge: str) -> dict[str, str]:
        # Existing cookies can trigger a redirect with a mismatched PKCE challenge.
        if self.session and self.session.cookie_jar:
            self.session.cookie_jar.clear()

        response = await self._request_endpoint(
            "login_step_1", {PARAM_NAME_CODE_CHALLENGE: code_challenge}
        )
        if not isinstance(response, str):
            raise ResponseError("Incorrect cloud response")

        # Extract SETTINGS Json from HTML
        match = LOGIN_STEP1_SETTINGS_REGEX.findall(response)
        if len(match) != 1:
            raise ResponseError("Incorrect cloud response")

        # Fix JSON String
        json_response = re.sub(
            '"sanitizerPolicy":(.+),"hosts"',
            r'"sanitizerPolicy":"\1","hosts"',
            match[0],
        )
        try:
            settings = json.loads(json_response)
        except json.decoder.JSONDecodeError:
            raise ResponseError("Incorrect cloud response") from None

        try:
            return {
                "csrf_token": settings["csrf"],
                "transId": settings["transId"],
                "policy": settings["hosts"]["policy"],
                "tenant": settings["hosts"]["tenant"],
            }
        except (KeyError, TypeError):
            raise ResponseError("Invalid login settings") from None

    async def _login_step2(self, auth_data: dict[str, str]) -> None:
        response = await self._request_endpoint(
            "login_step_2",
            {
                PARAM_NAME_CSRF_TOKEN: auth_data["csrf_token"],
                PARAM_NAME_TENANT: auth_data["tenant"],
                PARAM_NAME_USERNAME: self._username,
                PARAM_NAME_PASSWORD: self._password,
                PARAM_NAME_TRANS_ID: auth_data["transId"],
                PARAM_NAME_POLICY: auth_data["policy"],
            },
        )

        if isinstance(response, str):
            try:
                response = json.loads(response)
            except (ValueError, RecursionError):
                raise ResponseError("Invalid login response") from None
        status = str(response.get("status")) if isinstance(response, dict) else ""
        if status == "200":
            return
        if status in {"400", "401"}:
            self.logger.error("Unable to login")
            raise AuthenticationError("Cloud login rejected")
        raise ResponseError("Unexpected login response")

    async def _login_step3(self, auth_data: dict[str, str]) -> str:
        response = await self._request_endpoint(
            "login_step_3",
            {
                PARAM_NAME_TENANT: auth_data["tenant"],
                PARAM_NAME_CSRF_TOKEN: auth_data["csrf_token"],
                PARAM_NAME_TRANS_ID: auth_data["transId"],
                PARAM_NAME_POLICY: auth_data["policy"],
            },
        )

        if not isinstance(response, str):
            raise ResponseError("Incorrect cloud response")

        try:
            start = response.index("code%3d") + 7
            end = response.index(">here") - 1
        except ValueError:
            raise ResponseError(
                "Missing authorization code in login response"
            ) from None
        return response[start:end]

    async def _login_step4(
        self, auth_data: dict[str, str], code: str, code_verifier: str
    ) -> dict[str, Any]:
        response = await self._request_endpoint(
            "login_step_4",
            {
                PARAM_NAME_TENANT: auth_data["tenant"],
                PARAM_NAME_CODE: code,
                PARAM_NAME_CODE_VERIFIER: code_verifier,
            },
        )

        if not isinstance(response, dict):
            raise ResponseError("Incorrect cloud response")

        return response

    async def _refresh_web_token(self) -> bool:
        """Refresh Web Access Token."""
        if not isinstance(self._auth_token, GruenbeckAuthToken):
            raise AuthenticationError("Cannot refresh, missing Auth Token.")

        response = await self._request_endpoint(
            "web_token_refresh",
            {
                PARAM_NAME_TENANT: self._auth_token.tenant,
                PARAM_NAME_REFRESH_TOKEN: self._auth_token.refresh_token,
            },
        )
        if not isinstance(response, dict):
            raise ResponseError("Invalid token refresh response")
        if response.get("error") == "invalid_grant":
            return False

        # Validate the entire response before replacing the cached credentials.
        try:
            renewed = dataclasses.replace(
                self._auth_token,
                access_token=response["access_token"],
                refresh_token=response["refresh_token"],
                not_before=datetime.fromtimestamp(response["not_before"]),
                expires_on=datetime.fromtimestamp(response["expires_on"]),
                expires_in=response["expires_in"],
            )
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise ResponseError("Invalid token refresh response") from None
        if not self._usable_token(renewed):
            raise ResponseError("Unusable refreshed token")
        self._auth_token = renewed
        return True

    async def get_devices(self) -> list[Device]:
        """Get Devices from Cloud."""
        devices: list[Device] = []

        token = await self._get_web_access_token()

        response = await self._request_endpoint(
            "get_devices", {PARAM_NAME_ACCESS_TOKEN: token}
        )

        if not isinstance(response, list):
            raise ResponseError("Incorrect cloud response")

        # Keep ME for compatibility with the integration's configuration flow.
        supported_series = {
            DEVICE_SERIES["SOFTLIQSC"].lower(),
            DEVICE_SERIES["SOFTLIQSD"].lower(),
            DEVICE_SERIES["SOFTLIQSE"].lower(),
            DEVICE_SERIES["SOFTLIQLB"].lower(),
            "softliq.me",
        }
        for device in response:
            if not isinstance(device, dict):
                continue
            series = device.get("series")
            if not isinstance(series, str):
                continue
            if series.strip().lower().replace(":", ".") in supported_series:
                devices.append(Device.from_dict(device))  # type: ignore[attr-defined]

        return devices

    @property
    def device(self) -> Device | None:
        """Return current device."""
        return self._device

    async def set_device(self, device: Device, init: bool = True) -> None:
        """Async setter for device."""
        if self._device is None or self._device.id != device.id or init:
            self._reported_parameter_keys = None
        self._device = device

        if init is True:
            # Set logger for Device
            self._device.logger = self.logger
            await self.get_device_infos()

    async def set_device_from_id(self, device_id: str) -> bool:
        """Set device from given device ID."""
        devices = await self.get_devices()

        for device in devices:
            if device.id == device_id:
                await self.set_device(device)
                return True

        return False

    async def get_device_infos(self) -> Device:
        """Retrieve information for device."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        data = await self._get_device_infos_request(
            self.device, API_GET_MG_INFOS_ENDPOINT
        )
        if not isinstance(data, dict):
            raise ResponseError("Incorrect response for get_device_infos")

        if data.get("id") != self.device.id:
            raise ResponseError("Cloud returned a different device ID")

        # Update current device object
        await self.set_device(self.device.update_from_dict(data), init=False)

        return self.device

    async def get_device_infos_parameters(self) -> Device:
        """Retrieve parameters for device."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        data = await self._get_device_infos_request(
            self.device, API_GET_MG_INFOS_ENDPOINT_PARAMETERS
        )
        if not isinstance(data, dict):
            raise ResponseError("Incorrect response for get_device_infos_parameters")

        self.device.update_from_parameters(data, partial=False)
        self._reported_parameter_keys = frozenset(data)

        return self.device

    async def get_device_salt_measurements(self) -> Device:
        """Retrieve salt measurements for device."""
        return await self._get_daily_measurements("salt")

    async def get_device_water_measurements(self) -> Device:
        """Retrieve water measurements for device."""
        return await self._get_daily_measurements("water")

    async def _get_daily_measurements(self, kind: Literal["salt", "water"]) -> Device:
        """Fetch, decode and replace only the requested daily history."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        endpoint = (
            API_GET_MG_INFOS_ENDPOINT_SALT_MEASUREMENTS
            if kind == "salt"
            else API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS
        )
        data = await self._get_device_infos_request(self.device, endpoint)
        if not isinstance(data, list):
            raise ResponseError(
                f"Incorrect response for get_device_{kind}_measurements"
            )

        schema = DailyUsageEntry.schema()  # type: ignore[attr-defined]
        entries = schema.load(data, many=True)
        if kind == "salt":
            self.device.salt = entries
        else:
            self.device.water = entries

        return self.device

    async def read_device_diagnostic(self, endpoint: str) -> Any:
        """Read a known device endpoint without changing the cached device model."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")
        if endpoint not in (
            API_GET_MG_INFOS_ENDPOINT,
            API_GET_MG_INFOS_ENDPOINT_PARAMETERS,
            API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS,
            API_GET_MG_INFOS_ENDPOINT_SALT_MEASUREMENTS,
        ):
            raise ClientStateError("Unsupported diagnostic endpoint")

        return await self._get_device_infos_request(self.device, endpoint)

    async def get_device_history_values(self) -> Any:
        """Read the combined history for diagnostics without changing device data."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        return await self._get_device_infos_request(
            self.device, API_GET_MG_INFOS_ENDPOINT_HISTORY_VALUES
        )

    async def refresh_device_history_values(self) -> HistoryValues:
        """Publish combined history atomically without changing realtime readings."""
        device = self.device
        if device is None:
            raise ClientStateError("You need to select a device first")

        history = HistoryValues.from_payload(await self.get_device_history_values())
        water = [DailyUsageEntry(entry.water, entry.date) for entry in history.days]
        salt = [DailyUsageEntry(entry.salt, entry.date) for entry in history.days]
        device.water = water
        device.salt = salt
        device.history_values = history
        return history

    async def _get_device_infos_request(
        self, device: Device, endpoint: str = ""
    ) -> Any:
        """Get Device Infos from API."""
        token = await self._get_web_access_token()

        response = await self._request_endpoint(
            "get_device_infos_request",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: device.id,
                PARAM_NAME_ENDPOINT: endpoint,
            },
        )

        return response

    async def update_device_infos_parameters(
        self,
        data: dict[str, Any],
    ) -> Device:
        """Update device parameters."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        json_data = prepare_parameter_write(
            self.device.parameters, data, self._reported_parameter_keys
        )
        if not json_data:
            return self.device

        token = await self._get_web_access_token()

        response = await self._request_endpoint(
            "update_device_parameter",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: self.device.id,
            },
            json_data=json_data,
        )
        if not isinstance(response, dict):
            raise ResponseError("Incorrect cloud response")

        if "error" in response:
            error = "Cloud rejected parameter update"
            self.logger.error(error)

            raise ParameterWriteError(error)

        # Update current device parameters
        self.device.update_from_parameters(response, partial=True)
        self._reported_parameter_keys = (
            self._reported_parameter_keys or frozenset()
        ) | frozenset(response)

        return self.device

    async def regenerate(
        self,
    ) -> Device:
        """Start regeneration."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        token = await self._get_web_access_token()

        await self._request_endpoint(
            "regenerate",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: self.device.id,
            },
        )

        return self.device

    async def activate_boost_mode(
        self,
    ) -> Device:
        """Activate boost mode on a supported device."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        if self.device.series.strip().lower().replace(":", ".") not in {
            DEVICE_SERIES["SOFTLIQSE"].lower(),
            "softliq.me",
        }:
            raise ClientStateError("Boost mode is only supported for SE and ME")

        token = await self._get_web_access_token()

        await self._request_endpoint(
            "activate_boost_mode",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: self.device.id,
            },
        )

        return self.device

    async def enter_sd(
        self,
    ) -> None:
        """Send enter SD for WS."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        device = self.device

        token = await self._get_web_access_token()

        await self._request_endpoint(
            "enter_sd",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: device.id,
            },
        )

    async def refresh_sd(self) -> bool:
        """Send refresh SD and report whether it returned device data."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        device = self.device

        token = await self._get_web_access_token()

        response = await self._request_endpoint(
            "refresh_sd",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: device.id,
            },
        )

        # Refresh can return an empty string, an empty object, or device data.
        if isinstance(response, dict):
            self.device.update_from_http_response(data=response)
            return response.get("id", device.id) in (
                device.id,
                device.serial_number,
            ) and any(
                key not in {"id", "isncu", "type", "iothub-enqueuedtime"}
                for key in response
            )
        return False

    async def leave_sd(self) -> None:
        """Send leave SD for WS."""
        if self.device is None:
            raise ClientStateError("You need to select a device first")

        device = self.device

        token = await self._get_web_access_token()

        await self._request_endpoint(
            "leave_sd",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: device.id,
            },
        )

    async def _http_request(
        self,
        *,
        headers: dict,
        url: StrOrURL,
        data: Any = None,
        json_data: Any = None,
        expected_status_codes: list[int] | None = None,
        method: str = aiohttp.hdrs.METH_GET,
        allow_redirects: bool = False,
        use_cookies: bool = False,
    ) -> str | dict[Any, Any] | list[Any]:
        """Execute HTTP request."""
        if expected_status_codes is None:
            expected_status_codes = [aiohttp.http.HTTPStatus.OK]

        if self.session is None:
            jar = aiohttp.CookieJar(quote_cookie=False)
            self.session = ClientSession(cookie_jar=jar)
            self._close_session = True

        # Keep a reference to the session for the entire request, including cookies.
        session = self.session
        try:
            self.logger.debug("Requesting URL %s with method %s", url, method)
            # Bound the entire request, including body reads, even with a borrowed
            # session. Shorter caller deadlines (e.g. realtime) still take priority.
            async with (
                asyncio.timeout(HTTP_REQUEST_TIMEOUT),
                session.request(
                    method=method,
                    url=url,
                    headers=headers,
                    allow_redirects=allow_redirects,
                    data=data,
                    json=json_data,
                ) as resp,
            ):
                try:
                    response = await resp.json()
                except ContentTypeError:
                    response = await resp.text()
                except (ValueError, RecursionError):
                    raise ResponseError("Invalid cloud JSON response") from None

                self.logger.debug(
                    "Response from URL %s with status %d was %s",
                    url,
                    resp.status,
                    response,
                )

                record = api_debug.diagnostic_record(
                    url, method, resp.status, json_data, response
                )
                if record is not None:
                    self._response_log.append(record)

                if (
                    not isinstance(response, str)
                    and not isinstance(response, dict)
                    and not isinstance(response, list)
                ):
                    raise ResponseError("Unexpected cloud response type")

                if resp.status not in expected_status_codes:
                    error = (
                        f"Response status code for cloud is {resp.status},"
                        f" we expected one of {expected_status_codes}."
                    )
                    self.logger.error(error)

                    raise ResponseStatusError(error, status=resp.status)

                if use_cookies:
                    session.cookie_jar.update_cookies(resp.cookies)

                if 200 <= resp.status < 300:
                    self._measurement_summary.observe(url, response)
                return response
        except TimeoutError:
            raise RequestTimeoutError("Cloud request timed out") from None
        except (ClientConnectorError, ServerDisconnectedError):
            raise ConnectionFailure("Cloud connection failed") from None
        except InvalidURL:
            # Preserve the programming error type without exposing the URL.
            raise InvalidURL("Invalid cloud request URL") from None
        except ClientError:
            raise TransportError("Cloud request failed") from None

    @property
    def connected(self) -> bool:
        """Return if we are connected to WebSocket."""
        return self._ws_client is not None and not self._ws_client.closed

    async def connect(
        self, prepare: Callable[[], Awaitable[None]] | None = None
    ) -> None:
        """Open the socket and optionally await its reader before entering."""
        if self.connected:
            return

        ws_access_token, ws_connection_id = await self._get_ws_tokens()

        query = self._placeholder_to_values_dict(
            API_WS_CLIENT_QUERY,
            {
                PARAM_NAME_CONNECTION_ID: ws_connection_id,
                PARAM_NAME_ACCESS_TOKEN: ws_access_token,
            },
        )
        url = URL.build(
            scheme=API_WS_SCHEME_WS,
            host=API_WS_HOST,
            path=API_WS_CLIENT_URL,
            query=query,
        )

        if self._ws_session is None:
            self._ws_session = ClientSession(
                timeout=ClientTimeout(total=API_WS_REQUEST_TIMEOUT)
            )

        try:
            self._ws_client = await self._ws_session.ws_connect(
                url=url, headers=API_WS_CLIENT_HEADER, heartbeat=30
            )
            # Send initial Message
            await self._ws_client.send_str(API_WS_INITIAL_MESSAGE)
            if prepare is not None:
                await prepare()
            await self.enter_sd()
            await self.refresh_sd()
        except TimeoutError:
            raise RequestTimeoutError("WebSocket connection timed out") from None
        except (
            WSServerHandshakeError,
            ClientConnectionError,
            socket.gaierror,
        ):
            raise ConnectionFailure("WebSocket connection failed") from None
        except InvalidURL:
            raise InvalidURL("Invalid WebSocket request URL") from None
        except ClientError:
            raise TransportError("WebSocket request failed") from None

    async def connect_with_listener(
        self, prepare: Callable[[], Awaitable[None]]
    ) -> None:
        """Open a connection with a handshake gate scoped to this attempt."""
        await self.connect(prepare=prepare)

    async def websocket_messages(self) -> AsyncIterator[str]:
        """Yield text messages from the current socket to its sole reader."""
        ws = self._ws_client
        if ws is None or ws.closed:
            raise ConnectionFailure("We are not connected to WebSocket")
        while not ws.closed:
            message = await ws.receive()
            if message.type == WSMsgType.TEXT:
                yield message.data
            elif message.type == WSMsgType.BINARY:
                raise ResponseError("WebSocket response is binary type")
            elif message.type in (
                WSMsgType.ERROR,
                WSMsgType.CLOSE,
                WSMsgType.CLOSED,
                WSMsgType.CLOSING,
            ):
                raise ConnectionFailure("WebSocket connection closed or failed")

    async def send_websocket_ping(self) -> None:
        """Reply to a SignalR ping on the currently owned socket."""
        ws = self._ws_client
        if ws is not None and not ws.closed:
            await ws.send_str('{"type":6}\x1e')

    async def listen(self, callback: Callable[[Device], None]) -> None:
        """Compatibility listener using the same transport and record decoder."""
        async for message in self.websocket_messages():
            self.logger.debug("WebSocket Message received: %s", message)
            for raw in message.split("\x1e"):
                response = decode_signalr_record(raw)
                if response is None:
                    continue
                self._response_log.append(
                    {
                        "ws_type": str(WSMsgType.TEXT),
                        "ws_data": api_debug.redact_payload(response),
                    }
                )
                if response and self.device is not None:
                    callback(self.device.update_from_ws_response(data=response))

    async def close_websocket(self) -> None:
        """Discard the owned websocket transport without issuing a device command."""
        session, self._ws_session = self._ws_session, None
        self._ws_client = None
        if session is not None and not session.closed:
            await session.close()

    async def disconnect(self) -> None:
        """Leave a connected device and always discard the owned transport."""
        try:
            if self.connected:
                await self.leave_sd()
        finally:
            await self.close_websocket()

    async def _get_ws_tokens(self) -> list[str]:
        """Get new WebSocket tokens."""
        web_access_token = await self._get_web_access_token()

        _, ws_access_token = await self._start_ws_negotiation(
            access_token=web_access_token
        )
        ws_connection_id = await self._get_ws_connection_id(
            ws_access_token=ws_access_token
        )

        return [ws_access_token, ws_connection_id]

    async def _start_ws_negotiation(self, access_token: str) -> list[str]:
        """Start WebSocket connection negotiation."""
        response = await self._request_endpoint(
            "start_ws_negotiation", {PARAM_NAME_ACCESS_TOKEN: access_token}
        )

        if not isinstance(response, dict):
            raise ResponseError("Incorrect cloud response")

        try:
            return [response["url"], response["accessToken"]]
        except KeyError:
            raise ResponseError("Incomplete WebSocket negotiation response") from None

    async def _get_ws_connection_id(self, ws_access_token: str) -> str:
        """Get WebSocket Connection ID."""
        response = await self._request_endpoint(
            "get_ws_connection_id", {PARAM_NAME_ACCESS_TOKEN: ws_access_token}
        )

        if not isinstance(response, dict):
            raise ResponseError("Incorrect cloud response")

        try:
            return response["connectionId"]
        except KeyError:
            raise ResponseError("Incomplete WebSocket connection response") from None

    @staticmethod
    def _usable_token(token: GruenbeckAuthToken) -> bool:
        """Check credentials before using them or caching a refresh."""
        return (
            isinstance(token.access_token, str)
            and bool(token.access_token)
            and isinstance(token.refresh_token, str)
            and bool(token.refresh_token)
            and not token.is_expired()
        )

    async def _get_web_access_token(self) -> str:
        """Reuse a valid token or serialize a bounded renewal."""
        token = self._auth_token
        if isinstance(token, GruenbeckAuthToken) and self._usable_token(token):
            return token.access_token

        async with self._token_renewal_lock:
            # Another request may have renewed the token while we waited.
            token = self._auth_token
            if isinstance(token, GruenbeckAuthToken) and self._usable_token(token):
                return token.access_token

            if (
                not isinstance(token, GruenbeckAuthToken)
                or not await self._refresh_web_token()
            ):
                await self.login()

            token = self._auth_token
            if not isinstance(token, GruenbeckAuthToken) or not self._usable_token(
                token
            ):
                raise ResponseError("Unusable access token")
            return token.access_token

    async def close(self) -> None:
        """Close all connections."""
        try:
            await self.disconnect()
        finally:
            # Release the owned HTTP session even when WebSocket cleanup fails.
            if self.session is not None and self._close_session:
                await self.session.close()
                self.session = None
                self._close_session = False

    async def __aenter__(self) -> PyGruenbeckCloud:
        """Start PyGruenbeckCloud class from context manager."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Stop PyGruenbeckCloud class from context manager."""
        await self.close()
