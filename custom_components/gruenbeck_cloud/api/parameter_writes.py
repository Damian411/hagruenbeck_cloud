"""Validate and serialize parameter writes without changing cached values."""

from dataclasses import fields
from datetime import datetime, time
import math
import re
from typing import Any, get_args, get_type_hints

from .const import (
    PARAMETER_LANGUAGES,
    PARAMETER_LED_MODES,
    PARAMETER_OPERATION_MODES,
    PARAMETER_REGENERATION_MODES,
    PARAMETER_WATER_UNITS,
)
from .exceptions import PyGruenbeckCloudUpdateParameterError
from .models import DeviceParameters

_ALIASES = {
    field.name: field.metadata["dataclasses_json"]["letter_case"](field.name)
    for field in fields(DeviceParameters)
}
_PARAMETER_TYPES = {
    name: next(item for item in get_args(annotation) if item is not type(None))
    for name, annotation in get_type_hints(DeviceParameters).items()
}
# Explicit limits from the integration's number entity descriptions.
_RANGES = {
    "maintenance_interval": (1, 365),
    "interval_forced_regeneration": (1, 365),
    "led_ring_brightness": (1, 100),
    "residual_capacity_limit": (1, 100),
}
_OPTIONS = {
    "mode": PARAMETER_OPERATION_MODES,
    "water_hardness_unit": PARAMETER_WATER_UNITS,
    "regeneration_mode": PARAMETER_REGENERATION_MODES,
    "led_ring_mode": PARAMETER_LED_MODES,
    "language": PARAMETER_LANGUAGES,
}


def _normalize(key: str, value: Any) -> Any:
    """Convert supported service and entity values to their declared type."""
    target = _PARAMETER_TYPES[key]
    if target is bool:
        if isinstance(value, bool):
            return value
        if type(value) is int and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in ("true", "1", "on", "yes"):
                return True
            if normalized in ("false", "0", "off", "no"):
                return False
    elif target is int:
        if type(value) is int:
            return value
        if type(value) is float and value.is_integer():
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value.strip()):
            return int(value)
    elif target is float:
        if type(value) in (int, float) or isinstance(value, str):
            result = float(value)
            if math.isfinite(result):
                return result
    elif target is time:
        if isinstance(value, str):
            if key.startswith("regeneration_time_") and value == "--:--":
                return None
            if re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
                return datetime.strptime(value, "%H:%M").time()
        elif (
            isinstance(value, time)
            and value.tzinfo is None
            and not value.second
            and not value.microsecond
        ):
            return value
    elif target is str and isinstance(value, str):
        return value
    raise ValueError("Invalid parameter value")


def prepare_parameter_write(
    parameters: DeviceParameters,
    data: dict[str, Any],
    reported_keys: frozenset[str] | None,
) -> dict[str, Any]:
    """Return only validated, changed values with their original API aliases."""
    changed: dict[str, Any] = {}
    for key, value in data.items():
        if key not in _ALIASES:
            raise PyGruenbeckCloudUpdateParameterError("Unknown device parameter")
        alias = _ALIASES[key]
        current = getattr(parameters, key)
        # Without a raw response (e.g. a manually supplied Device), only
        # non-null decoded fields provide evidence that the setting exists.
        if (reported_keys is None and current is None) or (
            reported_keys is not None and alias not in reported_keys
        ):
            raise PyGruenbeckCloudUpdateParameterError(
                f"Parameter {key} is not reported by this device"
            )
        try:
            normalized = _normalize(key, value)
        except (ValueError, TypeError, OverflowError):
            raise PyGruenbeckCloudUpdateParameterError(
                f"Invalid value for parameter {key}"
            ) from None
        options = _OPTIONS.get(key)
        if key.startswith("mode_individual_"):
            options = PARAMETER_OPERATION_MODES
        if options is not None and normalized not in options:
            raise PyGruenbeckCloudUpdateParameterError(
                f"Unsupported option for parameter {key}"
            )
        if key in _RANGES:
            minimum, maximum = _RANGES[key]
            if not minimum <= normalized <= maximum:
                raise PyGruenbeckCloudUpdateParameterError(
                    f"Parameter {key} must be between {minimum} and {maximum}"
                )

        # Time values have minute precision in the API, including unset slots.
        if isinstance(normalized, time):
            normalized = normalized.strftime("%H:%M")
        if isinstance(current, time):
            current = current.strftime("%H:%M")
        if normalized != current:
            changed[alias] = normalized
    return changed
