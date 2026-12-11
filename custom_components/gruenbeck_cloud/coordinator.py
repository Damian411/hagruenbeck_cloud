"""Coordinator for Grünbeck Cloud integration."""
from __future__ import annotations

from collections.abc import Callable
from datetime import date, time, timedelta
from functools import partial
import logging
import math
from time import monotonic
from typing import Any

from aiohttp import ClientError
from marshmallow import ValidationError
from pygruenbeck_cloud import PyGruenbeckCloud
from pygruenbeck_cloud.const import (
    API_GET_MG_INFOS_ENDPOINT_PARAMETERS,
    API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS,
)
from pygruenbeck_cloud.exceptions import (
    PyGruenbeckCloudConnectionClosedError,
    PyGruenbeckCloudConnectionError,
    PyGruenbeckCloudError,
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseError,
    PyGruenbeckCloudResponseStatusError,
    PyGruenbeckCloudUpdateParameterError,
)
from pygruenbeck_cloud.models import Device, DeviceError, DeviceRealtimeInfo

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    callback,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api_debug import API_LOGGER, observe_websocket, websocket_data_frame_observed
from .const import (
    CONF_ALARM_NOTIFICATIONS,
    CONF_DEVICE_ID,
    CONF_HTTP_ONLY,
    CONF_POLL_MINUTES,
    DOMAIN,
    EVENT_DEVICE_ALERT,
    SERVICE_PARAM_PARAMETER,
    SERVICE_PARAM_VALUE,
    UPDATE_INTERVAL_RETRY,
    resolve_poll_minutes,
)
from .extra_measurements import ExtendedDevice, extra_measurements
from .helpers import alert_key, unresolved_errors
from .runtime_debug import (
    alarm_snapshot,
    debug_snapshot,
    history_snapshot,
    model_snapshot,
    system_snapshot,
)

_LOGGER = logging.getLogger(__name__)
_PARAMETER_REFRESH_SECONDS = 30 * 60
_HISTORY_REFRESH_SECONDS = 60 * 60
_HTTP_PARAMETER_REFRESH_SECONDS = 60 * 60
# Numeric fields defined by DeviceRealtimeInfo in pygruenbeck_cloud 1.3.3.
# Availability and units remain device-dependent.
_REALTIME_NUMERIC_KEYS = (
    "mcountwater1",
    "mcountwater2",
    "mcountreg",
    "mflow1",
    "mflow2",
    "mrescapa1",
    "mrescapa2",
    "mresidcap1",
    "mresidcap2",
    "msaltusage",
    "msaltrange",
    "mmaint",
    "mremregstep",
    "mregstatus",
    "mcountwatertank",
    "mcapacity",
    "mlifeadsorb",
    "mhardsoftw",
    "mflowmax",
    "mflowmax1reg2",
    "mflowmax2reg1",
    "mflowreg1",
    "mflowreg2",
    "mflowblend",
    "mreswatadmod",
    "mstep1",
    "mstep2",
    "mcurrent",
)


def _realtime_from_update(data: Any) -> DeviceRealtimeInfo:
    """Decode a fresh sample of known fields, without guessing missing data."""
    if not isinstance(data, dict):
        debug_snapshot("HTTP decode", lambda: {"valid_object": False})
        return DeviceRealtimeInfo()
    values = {
        key: value
        for key in _REALTIME_NUMERIC_KEYS
        if (value := data.get(key)) is not None
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and (isinstance(value, int) or math.isfinite(value))
    }
    debug_snapshot(
        "HTTP decode",
        lambda: {
            "accepted_numeric_fields": sorted(values),
            "missing_numeric_fields": [
                key for key in _REALTIME_NUMERIC_KEYS if key not in data
            ],
            "null_numeric_fields": [
                key
                for key in _REALTIME_NUMERIC_KEYS
                if key in data and data[key] is None
            ],
            "rejected_numeric_fields": [
                key
                for key in _REALTIME_NUMERIC_KEYS
                if key in data and data[key] is not None and key not in values
            ],
        },
    )
    realtime = DeviceRealtimeInfo.from_dict(values)  # type: ignore[attr-defined]
    for key, attribute in (
        ("mendreg1", "last_regeneration_exchanger"),
        ("mendreg2", "last_regeneration_exchanger_2"),
    ):
        value = data.get(key)
        if isinstance(value, str):
            try:
                setattr(realtime, attribute, time.fromisoformat(value))
            except ValueError:
                continue
    return realtime


class _GruenbeckCloudApi(PyGruenbeckCloud):
    """Normalize cloud responses for pygruenbeck_cloud 1.3.3."""

    async def set_device(self, device: Device, init: bool = True) -> None:
        """Keep the upstream device interface while preserving extra measurements."""
        await super().set_device(ExtendedDevice.wrap(device), init=init)

    async def _get_device_infos_request(
        self, device: Device, endpoint: str = ""
    ) -> Any:
        data = await super()._get_device_infos_request(device, endpoint)
        if endpoint == "" and isinstance(data, dict):
            data = data.copy()
            for key in ("startup", "startUp"):
                if data.get(key) == "":
                    data[key] = None
            # The library merges these details with the previous device. Its
            # history decoder expects dictionaries, including for cached rows.
            for field, entries in (("water", device.water), ("salt", device.salt)):
                if field not in data and entries is not None:
                    data[field] = [
                        {"date": entry.date.isoformat(), "value": entry.value}
                        for entry in entries
                    ]
        if endpoint == API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS and isinstance(
            data, list
        ):
            for entry in data:
                if isinstance(entry, dict):
                    entry.pop("limeRetained", None)
        if (
            endpoint == API_GET_MG_INFOS_ENDPOINT_PARAMETERS
            and isinstance(data, dict)
            and isinstance(device, ExtendedDevice)
        ):
            device.additional_measurements = (
                device.additional_measurements.with_parameters(data)
            )
        return data

    async def get_http_realtime(self, device: Device) -> DeviceRealtimeInfo:
        """Read device measurements without starting a realtime session."""
        data = await self._get_device_infos_request(device, "update")
        realtime = _realtime_from_update(data)
        if isinstance(device, ExtendedDevice):
            device.additional_measurements = (
                device.additional_measurements.with_realtime(data, partial=False)
            )
        return realtime


class GruenbeckCloudCoordinator(DataUpdateCoordinator[Device]):
    """Grünbeck Cloud Coordinator."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize Coordinator."""
        self.config_entry = config_entry
        self._device_id = config_entry.data[CONF_DEVICE_ID]
        self.http_only = bool(config_entry.options.get(CONF_HTTP_ONLY, False))
        minutes = resolve_poll_minutes(config_entry.options.get(CONF_POLL_MINUTES))
        self._poll_interval = timedelta(minutes=minutes)
        self.api = self._create_api()
        self._next_parameter_refresh = 0.0
        self._next_history_refresh = 0.0
        self._history_date: date | None = None
        self._debug_system_logged = False
        self._last_successful_poll: float | None = None
        self.debug_sensor_snapshot: Callable[[Device], object] | None = None

        self.unsub: CALLBACK_TYPE | None = None
        self._known_alert_keys: set[tuple[int, str, str]] = set()
        self._pending_alerts: list[DeviceError] = []
        self._alerts_initialized = False
        self._alarm_notification_id = f"{DOMAIN}_alerts_{config_entry.entry_id}"
        self._alarm_notification_message: str | None = None
        self._listen_task_running = False
        self._ws_generation = 0
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=self._poll_interval
        )

    def _create_api(self) -> _GruenbeckCloudApi:
        """Create API client from config entry credentials."""
        api = _GruenbeckCloudApi(
            username=self.config_entry.data[CONF_USERNAME],
            password=self.config_entry.data[CONF_PASSWORD],
        )
        api.logger = API_LOGGER
        return api

    def _debug_processed_data(self, device: Device, source: str) -> None:
        """Log one processed snapshot without touching Home Assistant states."""
        if not self._debug_system_logged:
            self._debug_system_logged = debug_snapshot(
                "system", lambda: system_snapshot(self.hass, device)
            )
        debug_snapshot(
            f"{source} realtime model", lambda: model_snapshot(device.realtime)
        )
        debug_snapshot(
            f"{source} additional measurements",
            lambda: model_snapshot(extra_measurements(device)),
        )
        if source == "poll":
            debug_snapshot(
                "poll parameter model", lambda: model_snapshot(device.parameters)
            )
        debug_snapshot(
            f"{source} daily history",
            lambda: {
                "water": history_snapshot(device.water),
                "salt": history_snapshot(device.salt),
            },
        )
        if self.debug_sensor_snapshot is not None:
            debug_snapshot(
                f"{source} native sensors",
                lambda: self.debug_sensor_snapshot(device)
                if self.debug_sensor_snapshot is not None
                else None,
            )

    def _debug_poll_result(self, device: Device, started: float, outcome: str) -> None:
        """Report successful coordinator return, not proof of fresh cloud data."""
        previous = self._last_successful_poll
        self._last_successful_poll = monotonic()
        debug_snapshot(
            "poll result",
            lambda: {
                "outcome": outcome,
                "elapsed_seconds": self._last_successful_poll - started
                if self._last_successful_poll is not None
                else None,
                "seconds_since_previous_return": self._last_successful_poll - previous
                if self._last_successful_poll is not None and previous is not None
                else None,
                "interval_seconds": self.update_interval.total_seconds()
                if self.update_interval is not None
                else None,
                "parameter_due_in_seconds": max(
                    0.0, self._next_parameter_refresh - monotonic()
                ),
                "history_due_in_seconds": max(
                    0.0, self._next_history_refresh - monotonic()
                ),
            },
        )
        self._debug_processed_data(device, "poll")

    def _debug_poll_failure(self, started: float, err: Exception) -> None:
        """Log failed poll timing and safe exception type only."""
        last_poll = self._last_successful_poll
        debug_snapshot(
            "poll failure",
            lambda: {
                "exception_type": type(err).__name__,
                "elapsed_seconds": monotonic() - started,
                "seconds_since_previous_return": monotonic() - last_poll
                if last_poll is not None
                else None,
            },
        )

    async def disconnect(self) -> None:
        """Disconnect from API."""
        debug_snapshot("disconnect", lambda: {"http_only": self.http_only})
        if self.http_only:
            await self.api.close()
        else:
            await self.api.disconnect()

    async def _reset_websocket(self, *, recreate_client: bool = True) -> None:
        """Drop websocket state so the next update reconnects cleanly."""
        self._ws_generation += 1

        if self.unsub:
            self.unsub()
            self.unsub = None

        self._listen_task_running = False
        self.update_interval = UPDATE_INTERVAL_RETRY
        debug_snapshot(
            "WebSocket reset",
            lambda: {
                "generation": self._ws_generation,
                "recreate_client": recreate_client,
                "retry_interval_seconds": UPDATE_INTERVAL_RETRY.total_seconds(),
            },
        )

        old_api = self.api
        old_device = old_api.device

        try:
            await old_api.disconnect()
        except (ClientError, OSError, PyGruenbeckCloudError, RuntimeError) as err:
            _LOGGER.debug(
                "Disconnect during websocket reset failed: %s", type(err).__name__
            )

        if recreate_client:
            # The library may leave its sessions open when disconnect fails
            # or when the WebSocket is already disconnected.
            for session in (
                getattr(old_api, "_ws_session", None),
                old_api.session if getattr(old_api, "_close_session", False) else None,
            ):
                if session is not None and not session.closed:
                    try:
                        await session.close()
                        debug_snapshot("WebSocket reset", lambda: "old session closed")
                    except (ClientError, OSError, RuntimeError) as err:
                        _LOGGER.debug(
                            "Closing old API session failed: %s", type(err).__name__
                        )

            # Recreate client: library disconnect() no-ops when the socket is already
            # closed but the session can remain stuck, freezing updates (#199).
            self.api = self._create_api()
            if old_device is not None:
                await self.api.set_device(old_device, init=False)

    @callback
    def consume_pending_alerts(self) -> list[DeviceError]:
        """Return and clear alerts that should be emitted as events."""
        alerts = self._pending_alerts
        self._pending_alerts = []
        return alerts

    @callback
    def async_set_alarm_notifications(self, enabled: bool) -> None:
        """Store the local notification preference."""
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            options={**self.config_entry.options, CONF_ALARM_NOTIFICATIONS: enabled},
        )
        if not enabled:
            self._alarm_notification_message = None
            persistent_notification.async_dismiss(
                self.hass, self._alarm_notification_id
            )

    @callback
    def _async_sync_alarm_notification(self, device: Device) -> None:
        """Sync the notification from the last successful HTTP device read."""
        if not self.config_entry.options.get(CONF_ALARM_NOTIFICATIONS, False):
            return
        if device.errors is None:
            return

        alerts = unresolved_errors(device)
        if not alerts:
            self._alarm_notification_message = None
            persistent_notification.async_dismiss(
                self.hass, self._alarm_notification_id
            )
            return

        message = "\n\n".join(
            f"**{alert.message} (Code {alert.error_code})**\n\n{alert.description}"
            for alert in sorted(alerts, key=alert_key)
        )
        if message != self._alarm_notification_message:
            persistent_notification.async_create(
                self.hass,
                message,
                title=device.name,
                notification_id=self._alarm_notification_id,
            )
            self._alarm_notification_message = message

    def _process_device_alerts(self, device: Device) -> None:
        """Detect new unresolved alerts and notify Home Assistant."""
        unresolved = unresolved_errors(device)
        current_keys = {alert_key(error) for error in unresolved}

        # Seed on first update so reloads don't re-fire existing alerts.
        if not self._alerts_initialized:
            self._known_alert_keys = current_keys
            self._alerts_initialized = True
            debug_snapshot(
                "alarm evaluation",
                lambda: {
                    **alarm_snapshot(device, unresolved, 0, True),
                    "notifications_enabled": self.config_entry.options.get(
                        CONF_ALARM_NOTIFICATIONS, False
                    ),
                },
            )
            return

        new_errors = [
            error
            for error in unresolved
            if alert_key(error) not in self._known_alert_keys
        ]

        debug_snapshot(
            "alarm evaluation",
            lambda: {
                **alarm_snapshot(device, unresolved, len(new_errors), False),
                "notifications_enabled": self.config_entry.options.get(
                    CONF_ALARM_NOTIFICATIONS, False
                ),
            },
        )
        for error in new_errors:
            event_data = {
                "device_id": device.id,
                "serial_number": device.serial_number,
                "error_code": error.error_code,
                "type": error.type,
                "message": error.message,
                "description": error.description,
                "date": error.date.isoformat(),
            }
            self.hass.bus.async_fire(EVENT_DEVICE_ALERT, event_data)
            self._pending_alerts.append(error)

        self._known_alert_keys = current_keys

    @callback
    def _listen_websocket(self) -> None:
        """Listen to WebSocket updates."""
        if self.http_only or self._listen_task_running:
            return

        self._listen_task_running = True
        listen_generation = self._ws_generation

        async def listen() -> None:
            """Listen for state changes."""
            try:
                connected_started = monotonic()
                debug_snapshot(
                    "WebSocket connect", lambda: {"generation": listen_generation}
                )
                try:
                    await self.api.connect()
                    debug_snapshot(
                        "WebSocket connected",
                        lambda: {
                            "generation": listen_generation,
                            "elapsed_seconds": monotonic() - connected_started,
                        },
                    )
                except (
                    PyGruenbeckCloudError,
                    PyGruenbeckCloudResponseStatusError,
                ) as err:
                    self.logger.warning(
                        "WebSocket connect failed: %s", type(err).__name__
                    )
                    return

                try:
                    with observe_websocket():
                        await self.api.listen(callback=self.async_set_updated_data)
                except (
                    ClientError,
                    PyGruenbeckCloudConnectionClosedError,
                    PyGruenbeckCloudConnectionError,
                    PyGruenbeckCloudError,
                    PyGruenbeckCloudResponseError,
                    PyGruenbeckCloudResponseStatusError,
                    TimeoutError,
                ) as err:
                    # HTTP polling still supplies data when the push channel drops.
                    self.logger.warning(
                        "WebSocket listen failed: %s", type(err).__name__
                    )
            finally:
                # Only the active listen generation may reset shared state.
                if listen_generation == self._ws_generation:
                    await self._reset_websocket()
                    if self._listeners and not self.hass.is_stopping:
                        self._schedule_refresh()

        async def close_websocket(_: Event) -> None:
            """Close WebSocket connection."""
            self.unsub = None
            await self.api.disconnect()

        # Clean disconnect WebSocket on Home Assistant shutdown
        self.unsub = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, close_websocket
        )

        # Start listener
        self.config_entry.async_create_background_task(
            self.hass, listen(), "gruenbeck-cloud-listen"
        )

    async def service_get_device_salt_measurements(
        self, call: ServiceCall
    ) -> ServiceResponse:
        """Service to get Salt measurements."""
        device = await self.api.get_device_salt_measurements()
        if device.salt is None:
            return {"entries": []}

        return {
            "entries": [
                {
                    "date": item.date.isoformat(),
                    "value": item.value,
                }
                for item in device.salt
            ],
        }

    async def service_get_device_water_measurements(
        self, call: ServiceCall
    ) -> ServiceResponse:
        """Service to get Water measurements."""
        device = await self.api.get_device_water_measurements()
        if device.water is None:
            return {"entries": []}

        return {
            "entries": [
                {
                    "date": item.date.isoformat(),
                    "value": item.value,
                }
                for item in device.water
            ],
        }

    async def service_regenerate(self, call: ServiceCall) -> None:
        """Service to start manual regeneration."""
        await self.api.regenerate()

    async def service_change_settings(self, call: ServiceCall) -> None:
        """Service for update device settings."""
        data = {
            call.data[SERVICE_PARAM_PARAMETER]: call.data[SERVICE_PARAM_VALUE],
        }

        await self.update_device_infos_parameters(data)

    async def update_device_infos_parameters(self, data: dict[str, Any]) -> None:
        """Update Device parameters."""
        try:
            self.data = await self.api.update_device_infos_parameters(data)
        except PyGruenbeckCloudUpdateParameterError as err:
            raise HomeAssistantError(err) from err

    @callback
    def async_set_updated_data(self, data: Device) -> None:
        """Manually update data from WebSocket, avoid stopping refresh interval."""
        self.data = data
        self.last_update_success = True
        self.update_interval = self._poll_interval
        self._process_device_alerts(data)
        if websocket_data_frame_observed():
            self._debug_processed_data(data, "WebSocket callback")

        self.logger.debug(
            "Manually updated %s data",
            self.name,
        )
        self.async_update_listeners()

    async def _refresh_measurement_history(self, now: float, today: date) -> None:
        """Refresh daily history on its own schedule."""
        self._history_date = today
        self._next_history_refresh = now + _HISTORY_REFRESH_SECONDS
        for method, fetch_measurements in (
            ("get_device_water_measurements", self.api.get_device_water_measurements),
            ("get_device_salt_measurements", self.api.get_device_salt_measurements),
        ):
            try:
                await fetch_measurements()
                debug_snapshot("history request", partial(dict, method=method))
            except (
                PyGruenbeckCloudError,
                PyGruenbeckCloudResponseStatusError,
                ClientError,
                TimeoutError,
                ValidationError,
            ) as err:
                self._next_history_refresh = now + self._poll_interval.total_seconds()
                self.logger.debug(
                    "Daily measurements unavailable: %s",
                    type(err).__name__,
                )

    async def _refresh_http_realtime(self, device: Device) -> None:
        """Poll measurements without opening a WebSocket or retrying rapidly."""
        try:
            device.realtime = await self.api.get_http_realtime(device)
        except PyGruenbeckCloudMissingAuthTokenError:
            raise
        except (
            ClientError,
            PyGruenbeckCloudError,
            PyGruenbeckCloudResponseError,
            PyGruenbeckCloudResponseStatusError,
            TimeoutError,
            ValidationError,
            ValueError,
        ):
            device.realtime = DeviceRealtimeInfo()
            if isinstance(device, ExtendedDevice):
                device.additional_measurements = (
                    device.additional_measurements.with_realtime(None, partial=False)
                )
            self.logger.debug("HTTP measurements unavailable")

    async def _async_update_data(self) -> Device:
        """Update regularly data from API."""
        self.logger.debug(
            "Regularly updated %s data",
            self.name,
        )

        started = monotonic()
        try:
            if not self.api.device:
                debug_snapshot("poll start", lambda: "device selection required")
                await self.api.set_device_from_id(self._device_id)
            device = await self.api.get_device_infos()
            self._async_sync_alarm_notification(device)
            now = monotonic()
            today = dt_util.now().date()
            debug_snapshot(
                "poll plan",
                lambda: {
                    "http_only": self.http_only,
                    "configured_interval_seconds": self._poll_interval.total_seconds(),
                    "parameter_interval_seconds": _HTTP_PARAMETER_REFRESH_SECONDS
                    if self.http_only
                    else _PARAMETER_REFRESH_SECONDS,
                    "history_interval_seconds": _HISTORY_REFRESH_SECONDS,
                    "parameter_refresh_due": now >= self._next_parameter_refresh,
                    "history_refresh_due": now >= self._next_history_refresh
                    or today != self._history_date,
                    "history_date_changed": today != self._history_date,
                    "local_date": today.isoformat(),
                },
            )
            if now >= self._next_parameter_refresh:
                device = await self.api.get_device_infos_parameters()
                self._next_parameter_refresh = now + (
                    _HTTP_PARAMETER_REFRESH_SECONDS
                    if self.http_only
                    else _PARAMETER_REFRESH_SECONDS
                )
            self._process_device_alerts(device)

            if self.http_only:
                await self._refresh_http_realtime(device)

            if now >= self._next_history_refresh or today != self._history_date:
                await self._refresh_measurement_history(now, today)

            if self.http_only:
                # No enter/refresh/leave calls, even if measurements were absent.
                self.update_interval = self._poll_interval
                result = self.api.device or device
                self._debug_poll_result(result, started, "HTTP-only")
                return result

            # Start listening to websocket at first time / after reset
            if not self.api.connected and not self.unsub:
                self._listen_websocket()
            else:
                try:
                    await self.api.enter_sd()
                    await self.api.refresh_sd()
                    self.update_interval = self._poll_interval
                except (
                    PyGruenbeckCloudResponseStatusError,
                    PyGruenbeckCloudConnectionError,
                    PyGruenbeckCloudConnectionClosedError,
                ) as err:
                    self.logger.warning(
                        "Realtime refresh failed, scheduling reconnect: %s",
                        type(err).__name__,
                    )
                    await self._reset_websocket()
                    self._debug_poll_result(device, started, "HTTP fallback")
                    return device

            self._debug_poll_result(device, started, "HTTP + WebSocket")
            return device
        except PyGruenbeckCloudMissingAuthTokenError as err:
            self._debug_poll_failure(started, err)
            raise ConfigEntryAuthFailed(
                "Authentication with Grünbeck Cloud failed"
            ) from err
        except (
            IndexError,
            KeyError,
            PyGruenbeckCloudResponseStatusError,
            PyGruenbeckCloudConnectionError,
            PyGruenbeckCloudError,
        ) as err:
            self._debug_poll_failure(started, err)
            if self.http_only:
                raise UpdateFailed(
                    f"HTTP polling failed: {type(err).__name__}"
                ) from None
            await self._reset_websocket()
            raise UpdateFailed(
                f"Unable to get data from API: {type(err).__name__}"
            ) from None
        except Exception as err:
            self._debug_poll_failure(started, err)
            if self.http_only:
                raise UpdateFailed(
                    f"HTTP polling failed: {type(err).__name__}"
                ) from None
            await self._reset_websocket()
            raise UpdateFailed(
                f"Unable to get data from API: {type(err).__name__}"
            ) from None
