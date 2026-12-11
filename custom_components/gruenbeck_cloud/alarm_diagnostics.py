"""Temporary allowlisted diagnostics for cloud alarm states."""
from __future__ import annotations

import logging
import math
from typing import Any

_LOGGER = logging.getLogger(__name__)
_STATUS_KEYS = ("estatus", "hasError", "hasWarning", "msaltrange", "errorCode")


def _status_value(data: dict[str, Any], key: str) -> object:
    """Preserve scalar status values without logging arbitrary strings."""
    if key not in data:
        return "<missing>"
    value = data[key]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return "<invalid>"


def _alarm_history(data: dict[str, Any]) -> object:
    """Project history entries onto non-identifying status fields only."""
    if "errors" not in data:
        return "<missing>"
    errors = data["errors"]
    if errors is None:
        return None
    if not isinstance(errors, list):
        return "<invalid>"
    result: list[object] = []
    for entry in errors:
        if not isinstance(entry, dict):
            result.append("<invalid>")
            continue
        alert_type = entry.get("type")
        if "type" not in entry:
            alert_type = "<missing>"
        elif alert_type not in ("warning", "error"):
            alert_type = "<invalid>"
        result.append(
            {
                "errorCode": _status_value(entry, "errorCode"),
                "isResolved": _status_value(entry, "isResolved"),
                "type": alert_type,
            }
        )
    return result


def log_alarm_diagnostics(endpoint: str, data: object) -> None:
    """Log only selected alarm fields from existing HTTP responses."""
    if endpoint not in ("", "update") or not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    source = "device_info" if endpoint == "" else "/update"
    if not isinstance(data, dict):
        _LOGGER.debug("Alarm diagnostics [%s]: <invalid response>", source)
        return
    snapshot = {key: _status_value(data, key) for key in _STATUS_KEYS}
    snapshot["errors"] = _alarm_history(data)
    _LOGGER.debug("Alarm diagnostics [%s]: %s", source, snapshot)
