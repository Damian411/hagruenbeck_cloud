"""Safe debug output for device payloads from pygruenbeck_cloud 1.3.3."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import logging
import math
import re
from time import monotonic

from yarl import URL

from .api.const import (
    API_HOST,
    API_SCHEME,
    API_WS_RESPONSE_TYPE_DATA_TARGETS,
    DEVICE_SERIES,
)

_LOGGER = logging.getLogger(__name__)
_REDACTED = "<redacted>"
_MAX_DEPTH = 64
_HTTP_REQUEST = "Requesting URL %s with method %s"
_HTTP_MESSAGE = "Response from URL %s with status %d was %s"
_WS_MESSAGE = "WebSocket Message received: %s"
_HTTP_ERROR = re.compile(r"Response status code for \S+ is ([1-5][0-9]{2}), .+")
_ENDPOINTS = {
    "": "device_info",
    "update": "/update",
    "parameters": "/parameters",
    "measurements/water": "/measurements/water",
    "measurements/salt": "/measurements/salt",
    "measurements/history-values": "/measurements/history-values",
    "realtime/enter": "/realtime/enter",
    "realtime/refresh": "/realtime/refresh",
    "realtime/leave": "/realtime/leave",
    "realtime/off": "/realtime/off",
    "regenerate": "/regenerate",
    "activate-boost-mode": "/activate-boost-mode",
}
# Match normalized keys (case and punctuation independent). Protect known
# Grünbeck-specific identifiers and contact/URL parameters as well as common PII.
_SENSITIVE_KEYS = {
    "id",
    "ids",
    "uuid",
    "uid",
    "sid",
    "sn",
    "sncu",
    "isncu",
    "code",
    "key",
    "auth",
    "csrf",
    "nonce",
    "session",
    "login",
    "user",
    "pwd",
    "pin",
    "tenant",
    "policy",
    "transid",
    "clientinfo",
    "resource",
    "mac",
    "ip",
    "ipv4",
    "ipv6",
    "ssid",
    "bssid",
    "city",
    "country",
    "region",
    "zip",
    "lat",
    "lon",
    "lng",
    "geo",
    "birthdate",
    "ptelnr",
    "tel",
    "fax",
    "pmail",
    "pname",
    "pmailadress",
    "message",
    "description",
}
_SENSITIVE_PARTS = (
    "token",
    "password",
    "passwd",
    "passphrase",
    "credential",
    "secret",
    "authorization",
    "authentication",
    "apikey",
    "accesskey",
    "oauth",
    "jwt",
    "privatekey",
    "cookie",
    "header",
    "certificate",
    "codeverifier",
    "codechallenge",
    "serial",
    "identifier",
    "deviceid",
    "uniqueid",
    "connectionid",
    "clientid",
    "installationid",
    "hardwareid",
    "externalid",
    "sessionid",
    "sessionkey",
    "userid",
    "account",
    "customer",
    "owner",
    "contact",
    "email",
    "mailadress",
    "name",
    "phone",
    "telephone",
    "address",
    "adress",
    "street",
    "postal",
    "location",
    "latitude",
    "longitude",
    "coordinate",
    "macaddress",
    "ipaddress",
    "wifi",
    "url",
    "uri",
)
_FIELD_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$.-]{0,47}")
_LONG_DIGITS = re.compile(r"[0-9]{5,}")
_HEX_IDENTIFIER = re.compile(r"[0-9a-fA-F-]{16,}")
_NORMALIZE_KEY = re.compile(r"[^a-z0-9]")
_DATE_FIELDS = {
    "date",
    "pdate",
    "startup",
    "installedon",
    "iothubenqueuedtime",
    "lastupdate",
    "lastupdated",
    "timestamp",
    "lastcommunication",
    "regmo1",
    "regmo2",
}
_DATE_VALUE = re.compile(
    r"[0-9]{4}[-.][0-9]{2}[-.][0-9]{2}"
    r"(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?"
)
_TIME_FIELD = re.compile(
    r"(?:mendreg[12]|calcregmo[12]|preg(?:mo|tu|we|th|fr|sa|su)[123])"
)
_TIME_VALUE = re.compile(r"[0-9]{2}:[0-9]{2}(?::[0-9]{2})?")
_VERSION_VALUE = re.compile(r"[0-9]{1,8}(?:\.[0-9]{1,8}){0,3}")


def _normalize_key(key: str) -> str:
    """Normalize field names without modifying the original payload."""
    return _NORMALIZE_KEY.sub("", key.casefold())


def _is_sensitive(key: str) -> bool:
    """Recognize sensitive fields at any nesting level."""
    return key in _SENSITIVE_KEYS or any(part in key for part in _SENSITIVE_PARTS)


def sensitive_field(key: str) -> bool:
    """Identify sensitive API or model field names."""
    return _is_sensitive(_normalize_key(key))


def safe_technical_text(key: str, value: str) -> str:
    """Keep structured technical text; never emit unknown free text verbatim."""
    if not value:
        return value
    if key in _DATE_FIELDS and _DATE_VALUE.fullmatch(value):
        return value
    if _TIME_FIELD.fullmatch(key) and _TIME_VALUE.fullmatch(value):
        return value
    if key in ("swversion", "hwversioncl", "hwversion") and _VERSION_VALUE.fullmatch(
        value
    ):
        return value
    if key in ("regtrig", "iregtrig") and re.fullmatch(r"[0-9]{1,3}", value):
        return value
    if key in ("timezone", "ptimezone") and re.fullmatch(
        r"[+-][0-9]{2}:[0-9]{2}", value
    ):
        return value
    if key == "series" and value in DEVICE_SERIES.values():
        return value
    if key == "type" and value in ("error", "warning", "info", "information"):
        return value
    if key == "target" and value in API_WS_RESPONSE_TYPE_DATA_TARGETS:
        return value
    return _REDACTED


def _safe_field_name(key: object) -> bool:
    """Reject dynamic keys that may themselves contain identifiers or secrets."""
    return (
        isinstance(key, str)
        and _FIELD_NAME.fullmatch(key) is not None
        and not _LONG_DIGITS.search(key)
        and not _HEX_IDENTIFIER.fullmatch(key)
    )


def redact_payload(
    value: object, key: str = "", depth: int = 0, *, history_dates: bool = False
) -> object:
    """Return a recursively sanitized copy without mutating cloud responses."""
    if depth >= _MAX_DEPTH:
        return "<depth limit>"
    if _is_sensitive(key):
        return _REDACTED
    if isinstance(value, dict):
        result: dict[str, object] = {}
        for index, (field_name, item) in enumerate(value.items()):
            # Combined history buckets use ISO dates as dynamic dictionary keys.
            # Permit these only for this diagnostic endpoint and these buckets.
            if (
                history_dates
                and key in ("days", "months", "years")
                and isinstance(field_name, str)
                and _DATE_VALUE.fullmatch(field_name)
            ):
                result[field_name] = redact_payload(
                    item, depth=depth + 1, history_dates=history_dates
                )
                continue
            if not _safe_field_name(field_name):
                # Dynamic keys may themselves be identifiers or secrets.
                result[f"<redacted key {index}>"] = _REDACTED
                continue
            result[field_name] = redact_payload(
                item, _normalize_key(field_name), depth + 1, history_dates=history_dates
            )
        return result
    if isinstance(value, list):
        return [
            redact_payload(item, key, depth + 1, history_dates=history_dates)
            for item in value
        ]
    if isinstance(value, float) and not math.isfinite(value):
        return _REDACTED
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return safe_technical_text(key, value)
    return "<unsupported value>"


def _http_source(url: object) -> str | None:
    """Use a fixed device endpoint label, never a URL, query or device ID."""
    if not isinstance(url, URL) or url.scheme != API_SCHEME or url.host != API_HOST:
        return None
    if url.path.rstrip("/") == "/api/devices":
        return "/devices"
    parts = url.path.split("/")
    if len(parts) < 4 or parts[:3] != ["", "api", "devices"] or not parts[3]:
        return None
    # The API also uses IDs of the form <series>/<serial number>.
    # Only consume the additional segment for a known device series; do not
    # mistake arbitrary endpoint paths for multi-part device identifiers.
    endpoint_start = 4
    if parts[3] in DEVICE_SERIES.values():
        if len(parts) < 5 or not parts[4]:
            return None
        endpoint_start = 5
        # Device details use a trailing slash in the pinned API. Without it,
        # a two-segment path is ambiguous with an unknown endpoint.
        if len(parts) == endpoint_start:
            return None
    return _ENDPOINTS.get("/".join(parts[endpoint_start:]).rstrip("/"))


# Explicitly allow technical fields, not arbitrary identifiers or free text.
_SUMMARY_FIELDS = frozenset(
    """
    hasError mcapacity mcountreg mcountwater1 mcountwater2 mcountwatertank
    mcurrent mflow1 mflow2 mflowblend mflowmax mflowmax1reg2 mflowmax2reg1
    mflowreg1 mflowreg2 mhardsoftw mlifeadsorb mlime mmaint mendreg1 mendreg2
    mremregstep mregstatus mregpercent1 mregpercent2 mrescapa1 mrescapa2
    mresidcap1 mresidcap2 mreswatadmod msaltrange msaltusage mstep1 mstep2 mtemp
    hwaterusage0 hlime0 hsaltusage0 maverage mstddev minspect mcountregservice
    iregtrig
    """.split()
)
# Known device metadata and detail fields are not measurement-summary fields.
# Keep them out of discovery messages without expanding the change allowlist.
_KNOWN_CLOUD_FIELDS = _SUMMARY_FIELDS | frozenset(
    """
    id serialNumber name type series register isRegistered isncu sncu
    iothub-enqueuedtime startup startUp hwVersionCl hardwareVersion hwVersion
    swVersion softwareVersion mode regMode nextRegeneration regMo1 regMo2
    timeZone lastService errors nominalFlow rawWater softWater unit
    installedOn estatus calcRegMo1 calcRegMo2 realtime parameters water salt
    """.split()
)
_SUMMARY_LABELS = {
    "/realtime/refresh": "REFRESH_SUMMARY",
    "/update": "UPDATE_SUMMARY",
}


class HttpMeasurementSummary:
    """Compare safe observations independently for each device and HTTP source."""

    def __init__(self) -> None:
        self._previous: dict[str, dict[str, object]] = {}
        self._reported_fields: dict[str, set[str]] = {}

    def _report_new_fields(
        self, path: str, source: str, data: dict[str, object]
    ) -> None:
        """Report unknown top-level fields once per device and HTTP source."""
        reported = self._reported_fields.setdefault(path, set())
        for key, value in data.items():
            if (
                not _safe_field_name(key)
                or key in _KNOWN_CLOUD_FIELDS
                or key in reported
                or sensitive_field(key)
            ):
                continue
            # Reuse the privacy filter. Do not duplicate nested payloads or
            # unknown free text in discovery messages.
            safe = (
                _REDACTED
                if isinstance(value, (dict, list))
                else redact_payload(value, _normalize_key(key))
            )
            _LOGGER.debug("[NEW_CLOUD_FIELD] %s: %s=%r", source, key, safe)
            reported.add(key)

    def observe(self, url: object, payload: object) -> None:
        """Log a summary and discover new fields without affecting the API."""
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            self._previous.clear()
            return
        with suppress(Exception):
            source = _http_source(url)
            if (
                source is None
                or source not in _SUMMARY_LABELS
                or not isinstance(url, URL)
            ):
                return
            # The path separates devices and sources, but is never logged.
            path = url.path.rstrip("/")
            previous = self._previous.setdefault(path, {})
            data = payload if isinstance(payload, dict) else {}
            changed = []
            for key in sorted(_SUMMARY_FIELDS.intersection(data)):
                value = data[key]
                if isinstance(value, float) and not math.isfinite(value):
                    continue
                if isinstance(value, str):
                    value = safe_technical_text(_normalize_key(key), value)
                    if not value or value == _REDACTED:
                        continue
                elif not isinstance(value, (bool, int, float)):
                    continue
                if key in previous:
                    old = previous[key]
                    if old != value or isinstance(old, bool) != isinstance(value, bool):
                        changed.append(f"{key} {old!r} -> {value!r}")
                # First observations seed the baseline. Omitted or invalid
                # values never erase it, even after an empty response.
                previous[key] = value

            suffix = "; " + ", ".join(changed) if changed else ""
            _LOGGER.debug(
                "[%s] %d/%d changed%s",
                _SUMMARY_LABELS[source],
                len(changed),
                len(data),
                suffix,
            )
            self._report_new_fields(path, source, data)


# Context variables isolate concurrent requests and WebSocket listeners.
_HTTP_TIMING: ContextVar[tuple[str, str, float] | None] = ContextVar(
    "gruenbeck_http_timing", default=None
)


def _note_http_request(args: tuple[object, ...]) -> None:
    """Remember only a safe endpoint, method and monotonic start time."""
    _HTTP_TIMING.set(None)
    if len(args) != 2:
        return
    url, method = args
    source = _http_source(url)
    if (
        source is not None
        and isinstance(method, str)
        and method
        in (
            "GET",
            "POST",
            "PATCH",
            "PUT",
            "DELETE",
        )
    ):
        _HTTP_TIMING.set((source, method, monotonic()))


@dataclass
class _WebSocketStats:
    """Counts of decoded frames observed while DEBUG logging is enabled."""

    started: float = field(default_factory=monotonic)
    pings: int = 0
    data_frames: int = 0
    other_frames: int = 0
    last_data: float | None = None
    current_has_data: bool = False

    def observe(self, payload: object) -> None:
        """Count SignalR protocol pings separately from device-data frames."""
        if isinstance(payload, dict) and payload.get("type") == 6:
            self.pings += 1
        elif (
            isinstance(payload, dict)
            and payload.get("type") == 1
            and payload.get("target") in API_WS_RESPONSE_TYPE_DATA_TARGETS
            and isinstance(payload.get("arguments"), list)
            and payload["arguments"]
        ):
            self.current_has_data = True
            self.data_frames += 1
            self.last_data = monotonic()
        else:
            self.other_frames += 1

    def snapshot(self) -> dict[str, object]:
        """Report observation counts, not a guarantee of accepted device updates."""
        now = monotonic()
        return {
            "listener_seconds": now - self.started,
            "observed_pings": self.pings,
            "observed_data_frames": self.data_frames,
            "observed_other_frames": self.other_frames,
            "seconds_since_data_frame": now - self.last_data
            if self.last_data is not None
            else None,
        }


_WS_STATS: ContextVar[_WebSocketStats | None] = ContextVar(
    "gruenbeck_ws_stats", default=None
)


def websocket_data_frame_observed() -> bool:
    """Avoid repeating model and entity snapshots for protocol-only callbacks."""
    stats = _WS_STATS.get()
    return stats is None or stats.current_has_data


@contextmanager
def observe_websocket() -> Iterator[None]:
    """Observe an existing listener; never receive or alter any messages."""
    stats = _WebSocketStats()
    token = _WS_STATS.set(stats)
    try:
        yield
    finally:
        _WS_STATS.reset(token)
        if _LOGGER.isEnabledFor(logging.DEBUG):
            # A logging failure must not mask a listener error or cancellation.
            with suppress(Exception):
                _LOGGER.debug("API diagnostics [WebSocket end]: %s", stats.snapshot())


def _off_response(payload: object) -> object:
    """Expose the probe response through the existing privacy filter."""
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return "<empty response>"
        if text.lower() in {
            "ok",
            "off",
            "success",
            "failed",
            "error",
            "accepted",
            "true",
            "false",
            "null",
        }:
            return text
        if not text.startswith(("{", "[")):
            return _REDACTED
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError):
            return _REDACTED
    return redact_payload(payload)


def safe_response(source: str, payload: object) -> object:
    """Apply the same response policy to HTTP logs and diagnostic history."""
    if source == "/realtime/off":
        return _off_response(payload)
    if isinstance(payload, (dict, list)):
        return redact_payload(
            payload, history_dates=source == "/measurements/history-values"
        )
    return "<empty response>" if payload == "" else "<non-JSON response>"


def diagnostic_record(
    url: object, method: str, status: int, request: object, response: object
) -> dict[str, object] | None:
    """Retain only recognized device traffic, excluding headers and form data."""
    source = _http_source(url)
    if source is None:
        return None
    methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
    return {
        "url": source,
        "req_method": method if method in methods else "?",
        "req_json_data": redact_payload(request),
        "resp_status": str(status),
        "response": json.dumps(safe_response(source, response)),
    }


def _log_http_response(args: tuple[object, ...]) -> None:
    """Log only structured device responses, never login or negotiation bodies."""
    if len(args) != 3:
        return
    url, status, payload = args
    timing = _HTTP_TIMING.get()
    _HTTP_TIMING.set(None)
    source = _http_source(url)
    if source is None or not isinstance(status, int) or not 100 <= status <= 599:
        return
    if timing is not None and timing[0] == source:
        _LOGGER.debug(
            "API diagnostics [HTTP timing] %s %s status=%d elapsed=%.3fs",
            timing[1],
            source,
            status,
            monotonic() - timing[2],
        )
    safe_payload = safe_response(source, payload)
    _LOGGER.debug(
        "API diagnostics [HTTP %s] status=%d: %s", source, status, safe_payload
    )


def _log_ws_message(args: tuple[object, ...]) -> None:
    """Decode diagnostic copies of SignalR frames without touching the listener."""
    if len(args) != 1 or not isinstance(args[0], str):
        return
    stats = _WS_STATS.get()
    if stats is not None:
        stats.current_has_data = False
    for frame in args[0].split("\x1e"):
        if not frame.strip():
            continue
        try:
            payload = json.loads(frame)
        except (ValueError, RecursionError):
            if stats is not None:
                stats.other_frames += 1
            _LOGGER.debug("API diagnostics [WebSocket]: <invalid JSON frame>")
            continue
        if stats is not None:
            stats.observe(payload)
        if not isinstance(payload, (dict, list)):
            _LOGGER.debug("API diagnostics [WebSocket]: <non-object frame>")
            continue
        _LOGGER.debug("API diagnostics [WebSocket]: %s", redact_payload(payload))
    if stats is not None:
        _LOGGER.debug("API diagnostics [WebSocket observed]: %s", stats.snapshot())


class _ApiPayloadFilter(logging.Filter):
    """Consume raw library records and emit only sanitized integration records."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Never pass an original library record through to a handler."""
        # Fail closed: never forward the original record or interrupt the API.
        with suppress(Exception):
            self._emit_record(record)
        return False

    @staticmethod
    def _emit_record(record: logging.LogRecord) -> None:
        """Translate only recognized library records to sanitized output."""
        if record.levelno >= logging.WARNING:
            if record.msg == "No changes detected in provided parameters":
                _LOGGER.log(
                    record.levelno, "No changes detected in provided parameters"
                )
            elif record.msg == "Unable to login":
                _LOGGER.log(record.levelno, "Unable to login to Grünbeck Cloud")
            elif isinstance(record.msg, str) and (
                match := _HTTP_ERROR.fullmatch(record.msg)
            ):
                _LOGGER.log(
                    record.levelno, "Cloud HTTP request failed: status=%s", match[1]
                )
            else:
                _LOGGER.log(
                    record.levelno,
                    "Cloud library reported a problem (raw details suppressed)",
                )
        elif (
            record.levelno == logging.DEBUG
            and _LOGGER.isEnabledFor(logging.DEBUG)
            and isinstance(record.args, tuple)
        ):
            if record.msg == _HTTP_REQUEST:
                _note_http_request(record.args)
            elif record.msg == _HTTP_MESSAGE:
                _log_http_response(record.args)
            elif record.msg == _WS_MESSAGE:
                _log_ws_message(record.args)


# Keep the registered logger so filters run before propagation to any handler.
API_LOGGER = logging.getLogger(f"{__name__}.library")
API_LOGGER.addFilter(_ApiPayloadFilter())
