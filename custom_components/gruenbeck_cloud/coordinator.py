"""Coordinator for Grünbeck Cloud integration."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import copy
from dataclasses import fields, replace
from datetime import date, datetime, time, timedelta
from functools import partial
import logging
import math
from time import monotonic
from traceback import walk_tb
from typing import Any

from aiohttp import ClientError
from marshmallow import ValidationError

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
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api.const import (
    API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS,
    PARAM_NAME_ACCESS_TOKEN,
    PARAM_NAME_DEVICE_ID,
)
from .api.exceptions import (
    ApiError,
    AuthenticationError,
    ClientStateError,
    ConnectionFailure,
    ParameterWriteError,
    ResponseError,
    ResponseStatusError,
    TransportError,
)
from .api.history import HistoryPayloadError
from .api.models import Device, DeviceError, DeviceRealtimeInfo
from .api_debug import API_LOGGER
from .auth_diagnostics import DiagnosticGruenbeckCloud
from .const import (
    CONF_ALARM_NOTIFICATIONS,
    CONF_DEVICE_ID,
    CONF_HTTP_ONLY,
    CONF_POLL_MINUTES,
    DOMAIN,
    ERROR_CODE_SALT_SUPPLY_LOW,
    EVENT_DEVICE_ALERT,
    SERVICE_PARAM_PARAMETER,
    SERVICE_PARAM_VALUE,
    resolve_poll_minutes,
)
from .helpers import alert_key, unresolved_errors
from .realtime import (
    HTTP_REALTIME_REQUEST_TIMEOUT,
    HttpRealtimeSession,
    RealtimeSession,
)
from .runtime_debug import (
    alarm_snapshot,
    debug_snapshot,
    history_snapshot,
    model_snapshot,
    system_snapshot,
)

_LOGGER = logging.getLogger(__name__)
_LOW_SALT_MESSAGE = "**Salt supply low**\n\nPlease refill the salt supply."
_PARAMETER_REFRESH_SECONDS = 60 * 60
_HISTORY_REFRESH_SECONDS = 60 * 60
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

# Only these model attributes can be supplemented by a refresh response.
_REFRESH_ATTRIBUTES = (
    "actual_value_soft_water_hardness",
    "flow_rate_peak_value",
    "last_regeneration_exchanger",
    "last_regeneration_exchanger_2",
    "soft_water_quantity_2",
    "exchanger_peak_value",
    "exchanger_peak_value_2",
    "exhausted_percentage",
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


def _apply_websocket_sample(device: Device) -> None:
    """Use only the current poll for refresh fields, preserving push priority."""
    sample = (device.http_refresh_sample or {}) | (device.websocket_sample or {})
    current = _realtime_from_update(sample)
    device.realtime = replace(
        device.realtime,
        **{name: getattr(current, name) for name in _REFRESH_ATTRIBUTES},
    )
    device.additional_measurements = device.additional_measurements.with_refresh_raw(
        sample, sample_date=dt_util.now().date()
    )


class _GruenbeckCloudApi(DiagnosticGruenbeckCloud):
    """Normalize cloud responses for pygruenbeck_cloud 1.3.3."""

    async def realtime_off(self) -> None:
        """Send off with the selected device and existing control headers."""
        device = self.device
        if device is None:
            raise ClientStateError("No device selected")
        token = await self._get_web_access_token()
        await self._request_endpoint(
            "realtime_off",
            {
                PARAM_NAME_ACCESS_TOKEN: token,
                PARAM_NAME_DEVICE_ID: device.id,
            },
        )

    async def _get_device_infos_request(
        self, device: Device, endpoint: str = ""
    ) -> Any:
        data = await super()._get_device_infos_request(device, endpoint)
        if endpoint == "" and isinstance(data, dict):
            data = data.copy()
            for key in ("startup", "startUp"):
                if data.get(key) == "":
                    data[key] = None
        if endpoint == API_GET_MG_INFOS_ENDPOINT_WATER_MEASUREMENTS and isinstance(
            data, list
        ):
            for entry in data:
                if isinstance(entry, dict):
                    entry.pop("limeRetained", None)
        return data

    async def read_manual_update(self) -> None:
        """Read raw /update for diagnostics without changing poll data."""
        device = self.device
        if device is None:
            raise ClientStateError("No device selected")
        # Existing HTTP diagnostics record the sanitized response. Do not mix
        # this independent read with the automatic session's refresh sample.
        await self._get_device_infos_request(device, "update")

    async def read_http_update(self, device: Device) -> Any:
        """Read the raw update for deferred HTTP sample decoding."""
        return await self._get_device_infos_request(device, "update")

    async def get_http_realtime(self, device: Device) -> DeviceRealtimeInfo:
        """Read device measurements without starting a realtime session."""
        data = await self._get_device_infos_request(device, "update")
        return _decode_http_realtime(device, data)


def _decode_http_realtime(device: Device, data: Any) -> DeviceRealtimeInfo:
    """Combine the current update with all observed refresh fields."""
    sample_date = device.http_update_sample_date or dt_util.now().date()
    refresh_sample = device.http_refresh_for_date(sample_date)
    if (
        refresh_sample is not None or device.websocket_sample is not None
    ) and not isinstance(data, dict):
        data = {}
    if refresh_sample is not None and isinstance(data, dict):
        # Explicit /update values, even null/invalid ones, take precedence.
        supplemented = sorted(refresh_sample.keys() - data.keys())
        debug_snapshot(
            "HTTP refresh supplement",
            lambda: {"missing_update_fields": supplemented},
        )
        data = refresh_sample | data
    realtime = _realtime_from_update(data)
    extras = device.additional_measurements.with_realtime(data, partial=False)
    device.additional_measurements = extras.with_refresh_raw(
        data if refresh_sample is not None else None,
        sample_date=sample_date if refresh_sample is not None else None,
    )
    return realtime


def _apply_http_failure(device: Device, logger: logging.Logger) -> None:
    """Keep current refresh diagnostics after a recoverable update failure."""
    device.realtime = DeviceRealtimeInfo()
    extras = device.additional_measurements.with_realtime(None, partial=False)
    device.additional_measurements = extras
    if device.websocket_sample is not None:
        _apply_websocket_sample(device)
    else:
        sample_date = device.http_update_sample_date or dt_util.now().date()
        refresh_sample = device.http_refresh_for_date(sample_date)
        device.additional_measurements = extras.with_refresh_raw(
            refresh_sample,
            sample_date=sample_date if refresh_sample is not None else None,
        )
    logger.debug("HTTP measurements unavailable")


@contextmanager
def _service_api_errors() -> Iterator[None]:
    """Translate API failures at the Home Assistant service/entity boundary."""
    try:
        yield
    except ParameterWriteError as err:
        # Parameter validation and rejection messages are controlled by the API.
        raise HomeAssistantError(str(err)) from None
    except AuthenticationError:
        raise HomeAssistantError("Authentication with Grünbeck Cloud failed") from None
    except (
        ApiError,
        ClientError,
        TimeoutError,
        ValidationError,
    ) as err:
        raise HomeAssistantError(
            f"Grünbeck Cloud request failed: {type(err).__name__}"
        ) from None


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
        self._device_id = config_entry.data.get(CONF_DEVICE_ID)
        self.http_only = bool(config_entry.options.get(CONF_HTTP_ONLY, False))
        minutes = resolve_poll_minutes(config_entry.options.get(CONF_POLL_MINUTES))
        self._poll_interval = timedelta(minutes=minutes)
        self.api = self._create_api()
        self._device_update_lock = asyncio.Lock()
        self.parameter_update_previous_data: Device | None = None
        self._next_parameter_refresh = 0.0
        self._next_history_refresh = {"water": 0.0, "salt": 0.0}
        self._history_date: date | None = None
        self._history_values_fallback_date: date | None = None
        self._debug_system_logged = False
        self._last_successful_poll: float | None = None
        self._poll_started_at: float | None = None
        self.debug_sensor_snapshot: Callable[[Device], object] | None = None

        self.unsub: CALLBACK_TYPE | None = None
        self._known_alert_keys: set[tuple[int, str, str]] = set()
        self._pending_alerts: list[DeviceError] = []
        self._alerts_initialized = False
        self._alarm_notification_id = f"{DOMAIN}_alerts_{config_entry.entry_id}"
        self._alarm_notification_message: str | None = None
        self._notification_alerts: list[DeviceError] | None = None
        self._salt_notification_active = False
        self._low_salt_message = _LOW_SALT_MESSAGE
        self._http_realtime_session = HttpRealtimeSession(self.api)
        self._realtime_session = RealtimeSession(self.api, hass, config_entry)
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=self._poll_interval
        )

    async def _async_setup(self) -> None:
        """Load the local notification text in the Home Assistant language."""
        translations = await async_get_translations(
            self.hass, self.hass.config.language, "common", {DOMAIN}
        )
        self._low_salt_message = translations.get(
            f"component.{DOMAIN}.common.low_salt_notification", _LOW_SALT_MESSAGE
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
            lambda: model_snapshot(device.additional_measurements),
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
                    0.0, min(self._next_history_refresh.values()) - monotonic()
                ),
                "history_due_in_seconds_by_kind": {
                    kind: max(0.0, deadline - monotonic())
                    for kind, deadline in self._next_history_refresh.items()
                },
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
        """Close all owned connections, including during Home Assistant shutdown."""
        debug_snapshot("disconnect", lambda: {"http_only": self.http_only})
        if self.unsub:
            self.unsub()
            self.unsub = None
        try:
            if self.http_only:
                await self._http_realtime_session.close()
            else:
                await self._realtime_session.close()
        finally:
            await self.api.close()

    def _ensure_shutdown_listener(self) -> None:
        """Close the active communication mode when Home Assistant stops."""
        if self.unsub is None:

            async def close_connections(_: Event) -> None:
                """Close connections when Home Assistant stops."""
                await self.disconnect()

            self.unsub = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STOP, close_connections
            )

    async def _refresh_websocket_realtime(self, device: Device) -> bool:
        """Run an optional short session without invalidating successful HTTP data."""
        self._ensure_shutdown_listener()
        device.http_refresh_sample = {}
        device.websocket_sample = {}
        try:
            received = await self._realtime_session.refresh()
            if received:
                _apply_websocket_sample(device)
                return True

            previous = device.realtime
            extras = device.additional_measurements
            await self._refresh_http_realtime(device)
            # Preserve the existing fallback for unrelated fields only.
            for item in fields(DeviceRealtimeInfo):
                if item.name in _REFRESH_ATTRIBUTES:
                    continue
                if getattr(device.realtime, item.name) is None:
                    setattr(device.realtime, item.name, getattr(previous, item.name))
            current = device.additional_measurements
            device.additional_measurements = replace(
                current,
                **{
                    item.name: getattr(extras, item.name)
                    for item in fields(current)
                    if not item.name.startswith("refresh_")
                    and getattr(current, item.name) is None
                },
            )
            return False
        finally:
            device.http_refresh_sample = None
            device.websocket_sample = None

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
        """Combine unresolved Cloud alerts with the last known salt status."""
        if device.errors is not None:
            self._notification_alerts = unresolved_errors(device)

        salt_flag = device.additional_measurements.salt_range_flag
        if salt_flag is False:
            self._salt_notification_active = True
        elif salt_flag is True:
            self._salt_notification_active = False

        if not self.config_entry.options.get(CONF_ALARM_NOTIFICATIONS, False):
            return

        alerts = self._notification_alerts or []
        messages = [
            f"**{alert.message} (Code {alert.error_code})**\n\n{alert.description}"
            for alert in sorted(alerts, key=alert_key)
        ]
        if self._salt_notification_active and not any(
            alert.error_code == ERROR_CODE_SALT_SUPPLY_LOW for alert in alerts
        ):
            messages.append(self._low_salt_message)

        if not messages:
            if (
                self._notification_alerts is None
                and self._alarm_notification_message is None
            ):
                return
            self._alarm_notification_message = None
            persistent_notification.async_dismiss(
                self.hass, self._alarm_notification_id
            )
            return

        message = "\n\n".join(messages)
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

    async def service_get_device_salt_measurements(
        self, call: ServiceCall
    ) -> ServiceResponse:
        """Service to get Salt measurements."""
        with _service_api_errors():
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
        with _service_api_errors():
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
        with _service_api_errors():
            await self.api.regenerate()

    async def service_activate_boost_mode(self, call: ServiceCall) -> None:
        """Activate boost mode on the selected device."""
        with _service_api_errors():
            await self.api.activate_boost_mode()

    async def service_change_settings(self, call: ServiceCall) -> None:
        """Service for update device settings."""
        data = {
            call.data[SERVICE_PARAM_PARAMETER]: call.data[SERVICE_PARAM_VALUE],
        }

        await self.update_device_infos_parameters(data)

    async def update_device_infos_parameters(self, data: dict[str, Any]) -> None:
        """Update Device parameters."""
        async with self._device_update_lock:
            # The API replaces parameter submodels on a shared Device object.
            previous = copy(self.data)
            with _service_api_errors():
                device = await self.api.update_device_infos_parameters(data)
            if (
                previous is not None
                and previous.parameters == device.parameters
                and previous.additional_measurements == device.additional_measurements
            ):
                return

            self.data = device
            self.parameter_update_previous_data = previous
            try:
                # A parameter write is not a full poll. Notify listeners without
                # resetting the poll timer or changing last_update_success.
                self.async_update_listeners()
            finally:
                self.parameter_update_previous_data = None

    async def _refresh_measurement_history(self, now: float, today: date) -> None:
        """Refresh combined history when supported, otherwise each legacy history."""
        due = {
            kind
            for kind, deadline in self._next_history_refresh.items()
            if now >= deadline or today != self._history_date
        }
        self._history_date = today
        if not due:
            return

        if self.http_only and self._history_values_fallback_date != today:
            # One request supplies both histories. Retain the previous snapshot
            # and retry at the next poll if the request fails transiently.
            retry = now + self._poll_interval.total_seconds()
            self._next_history_refresh.update(water=retry, salt=retry)
            try:
                history = await self.api.refresh_device_history_values()
            except (AuthenticationError, ConnectionFailure):
                raise
            except ResponseError as err:
                unsupported = isinstance(err, ResponseStatusError) and err.status in (
                    404,
                    405,
                    501,
                )
                if not unsupported and not isinstance(err, HistoryPayloadError):
                    self.logger.debug(
                        "Combined history unavailable: %s", type(err).__name__
                    )
                    return
                # Unsupported endpoints or incompatible payloads use the
                # existing legacy requests for the rest of this local day.
                self._history_values_fallback_date = today
                due = {"water", "salt"}
                self.logger.debug(
                    "Combined history unavailable; using legacy history: %s",
                    type(err).__name__,
                )
            except (
                ClientStateError,
                TransportError,
                ClientError,
                TimeoutError,
                ValidationError,
            ) as err:
                self.logger.debug(
                    "Combined history unavailable: %s", type(err).__name__
                )
                return
            else:
                debug_snapshot(
                    "history request",
                    partial(dict, method="refresh_device_history_values"),
                )
                yesterday = today - timedelta(days=1)
                if any(entry.date == yesterday for entry in history.days):
                    # Calculate the actual next local midnight, including DST.
                    local_now = dt_util.now()
                    midnight = datetime.combine(
                        today + timedelta(days=1), time.min, tzinfo=local_now.tzinfo
                    )
                    next_refresh = monotonic() + max(
                        0.0, midnight.timestamp() - local_now.timestamp()
                    )
                else:
                    # Cloud aggregation may lag behind the local date change.
                    # Retry on the next regular poll.
                    next_refresh = now
                self._next_history_refresh.update(water=next_refresh, salt=next_refresh)
                return

        # Reserve due slots before making requests, preserving the existing
        # schedule if a hard failure aborts the poll.
        for kind in due:
            self._next_history_refresh[kind] = now + _HISTORY_REFRESH_SECONDS
        for kind, fetch_measurements in (
            ("water", self.api.get_device_water_measurements),
            ("salt", self.api.get_device_salt_measurements),
        ):
            if kind not in due:
                continue
            method = f"get_device_{kind}_measurements"
            try:
                await fetch_measurements()
                debug_snapshot("history request", partial(dict, method=method))
            except ConnectionFailure:
                # A lost connection aborts the poll, rather than issuing another
                # history request on an unavailable connection.
                raise
            except (
                ClientStateError,
                ResponseStatusError,
                TransportError,
                ClientError,
                TimeoutError,
                ValidationError,
            ) as err:
                self._next_history_refresh[kind] = (
                    now + self._poll_interval.total_seconds()
                )
                self.logger.debug(
                    "Daily measurements unavailable: %s (%s)",
                    type(err).__name__,
                    method,
                )

    async def _refresh_http_realtime(
        self, device: Device, *, request_timeout: float | None = None
    ) -> None:
        """Poll measurements without opening a WebSocket or retrying rapidly."""
        try:
            async with asyncio.timeout(request_timeout):
                device.realtime = await self.api.get_http_realtime(device)
        except (AuthenticationError, ConnectionFailure):
            raise
        except (
            ClientError,
            ApiError,
            TimeoutError,
            ValidationError,
            ValueError,
        ):
            _apply_http_failure(device, self.logger)

    async def _read_http_update(self, device: Device) -> dict[str, Any] | None:
        """Read the update before applying the current HTTP sample."""
        try:
            async with asyncio.timeout(HTTP_REALTIME_REQUEST_TIMEOUT):
                data = await self.api.read_http_update(device)
        except (AuthenticationError, ConnectionFailure):
            raise
        except (ClientError, ApiError, TimeoutError, ValidationError, ValueError):
            return None
        finally:
            # Anchor the sample before the subsequent leave request, even on failure.
            device.http_update_sample_date = dt_util.now().date()
        return data if isinstance(data, dict) else {}

    def _apply_http_update(self, device: Device, data: dict[str, Any] | None) -> None:
        """Decode the current sample, maintaining explicit update precedence."""
        if data is not None:
            try:
                device.realtime = _decode_http_realtime(device, data)
                return
            except (ValidationError, ValueError):
                pass
        _apply_http_failure(device, self.logger)

    @callback
    def _schedule_refresh(self) -> None:
        """Keep HTTP poll starts one configured interval apart."""
        configured = self.update_interval
        if not self.http_only or self._poll_started_at is None or not configured:
            super()._schedule_refresh()
            return

        # Home Assistant schedules relative to completion at whole-second
        # granularity. Offset the elapsed whole seconds to retain its stagger
        # and lifecycle handling. Skip elapsed slots after an unusually long poll.
        elapsed = max(0, int(monotonic()) - int(self._poll_started_at))
        interval = configured.total_seconds()
        try:
            self.update_interval = timedelta(seconds=interval - elapsed % interval)
            super()._schedule_refresh()
        finally:
            self.update_interval = configured

    async def _async_update_data(self) -> Device:
        """Serialize polls and parameter writes for this configured device."""
        async with self._device_update_lock:
            self._poll_started_at = monotonic()
            return await self._async_poll_data()

    async def _async_poll_data(self) -> Device:
        """Update regularly data from API."""
        self.logger.debug(
            "Regularly updated %s data",
            self.name,
        )

        started = monotonic()
        notification_device: Device | None = None
        try:
            if self.api.device is None:
                debug_snapshot("poll start", lambda: "device selection required")
                if not self._device_id:
                    raise UpdateFailed("No configured device ID")
                try:
                    selected = await self.api.set_device_from_id(self._device_id)
                except (ClientStateError, ResponseError):
                    raise UpdateFailed(
                        "Unable to initialize configured device"
                    ) from None
                if not selected:
                    raise UpdateFailed("Configured device not found")
                # Selection already retrieves and decodes the device details.
                device = self.api.device
                if device is None:
                    raise UpdateFailed("Configured device details unavailable")
            else:
                device = await self.api.get_device_infos()
            notification_device = device
            now = monotonic()
            today = dt_util.now().date()
            debug_snapshot(
                "poll plan",
                lambda: {
                    "http_only": self.http_only,
                    "configured_interval_seconds": self._poll_interval.total_seconds(),
                    "parameter_interval_seconds": _PARAMETER_REFRESH_SECONDS,
                    "history_interval_seconds": (
                        24 * 60 * 60
                        if self.http_only
                        and self._history_values_fallback_date != today
                        else _HISTORY_REFRESH_SECONDS
                    ),
                    "parameter_refresh_due": now >= self._next_parameter_refresh,
                    "history_refresh_due": now
                    >= min(self._next_history_refresh.values())
                    or today != self._history_date,
                    "history_date_changed": today != self._history_date,
                    "local_date": today.isoformat(),
                },
            )
            if now >= self._next_parameter_refresh:
                device = await self.api.get_device_infos_parameters()
                self._next_parameter_refresh = now + _PARAMETER_REFRESH_SECONDS
            self._process_device_alerts(device)

            http_refreshed = False
            if self.http_only:
                self._ensure_shutdown_listener()
                http_refreshed = await self._http_realtime_session.refresh(
                    partial(self._read_http_update, device),
                    partial(self._apply_http_update, device),
                )

            if (
                now >= min(self._next_history_refresh.values())
                or today != self._history_date
            ):
                await self._refresh_measurement_history(now, today)

            if self.http_only:
                self.update_interval = self._poll_interval
                result = self.api.device or device
                notification_device = result
                self._debug_poll_result(
                    result,
                    started,
                    "HTTP + Realtime" if http_refreshed else "HTTP fallback",
                )
                return result

            received = await self._refresh_websocket_realtime(device)
            self.update_interval = self._poll_interval
            result = self.api.device or device
            notification_device = result
            self._debug_poll_result(
                result, started, "HTTP + WebSocket" if received else "HTTP fallback"
            )
            return result
        except AuthenticationError as err:
            self._debug_poll_failure(started, err)
            raise ConfigEntryAuthFailed(
                "Authentication with Grünbeck Cloud failed"
            ) from None
        except Exception as err:
            self._debug_poll_failure(started, err)
            if not self.http_only:
                await self._realtime_session.reset()
            if isinstance(err, UpdateFailed):
                raise
            if not isinstance(
                err,
                (
                    ApiError,
                    ClientError,
                    TimeoutError,
                    ValidationError,
                    IndexError,
                    KeyError,
                    ValueError,
                ),
            ):
                # Keep the unexpected error diagnosable without logging its
                # potentially sensitive message, arguments or local variables.
                frames = " -> ".join(
                    f"{frame.f_code.co_name}:{line}"
                    for frame, line in walk_tb(err.__traceback__)
                )
                self.logger.error(
                    "Unexpected polling error: %s (%s)", type(err).__name__, frames
                )
            message = (
                "HTTP polling failed"
                if self.http_only
                else "Unable to get data from API"
            )
            raise UpdateFailed(f"{message}: {type(err).__name__}") from None
        finally:
            if notification_device is not None:
                self._async_sync_alarm_notification(notification_device)
