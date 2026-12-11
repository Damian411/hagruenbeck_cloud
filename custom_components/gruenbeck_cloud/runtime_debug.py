"""Best-effort diagnostics for the integration's internal data processing."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import fields
from datetime import date, time, timedelta
from decimal import Decimal
import logging
import sys
from typing import Any

from pygruenbeck_cloud.const import DEVICE_SERIES, PARAMETER_REGENERATION_STEP
from pygruenbeck_cloud.models import DailyUsageEntry, Device, DeviceError

from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_loaded_integration
from homeassistant.util import dt as dt_util

from .api_debug import safe_technical_text, sensitive_field
from .const import DOMAIN
from .helpers import daily_usage_value, has_salt_supply_low, has_unresolved_warning

_LOGGER = logging.getLogger(__name__)


def debug_snapshot(label: str, build: Callable[[], object]) -> bool:
    """Evaluate diagnostic-only data lazily; never fail a regular update."""
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return False
    try:
        _LOGGER.debug("Runtime diagnostics [%s]: %s", label, build())
    except Exception:  # pylint: disable=broad-exception-caught
        # Do not log the exception or its arguments: they may contain raw data.
        return False
    return True


def system_snapshot(hass: HomeAssistant, device: Device) -> dict[str, object]:
    """Read loaded integration metadata without network or blocking file I/O."""
    integration = async_get_loaded_integration(hass, DOMAIN)
    return {
        "home_assistant": HA_VERSION,
        "integration": str(integration.version),
        "library_requirements": [
            requirement
            for requirement in integration.requirements
            if requirement.startswith("pygruenbeck_cloud==")
        ],
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "device_series": device.series
        if device.series in DEVICE_SERIES.values()
        else "<unrecognized series>",
        "device_type": device.type if isinstance(device.type, int) else None,
        "hardware_version": safe_technical_text(
            "hwversion", str(device.hardware_version)
        ),
        "software_version": safe_technical_text(
            "swversion", str(device.software_version)
        ),
        "timezone": hass.config.time_zone,
    }


def _technical_value(value: object) -> object:
    """Preserve technical scalar values without arbitrary string representations."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (date, time, Decimal)):
        return str(value)
    if isinstance(value, str):
        if value in PARAMETER_REGENERATION_STEP.values() or value == "None":
            return value
        return safe_technical_text("mendreg1", value)
    return "<unsupported value>"


def model_snapshot(model: Any) -> object:
    """Show decoded aliases and values from a typed measurement/parameter model."""
    result: dict[str, object] = {}
    for field in fields(model):
        alias_fn = field.metadata.get("dataclasses_json", {}).get("letter_case")
        alias = alias_fn(field.name) if callable(alias_fn) else field.name
        value = _technical_value(getattr(model, field.name))
        # Parameter fields may contain private numeric identifiers. Redact by
        # both static internal name and raw API name before logging the value.
        if sensitive_field(field.name) or sensitive_field(alias):
            value = "<redacted>"
        result[field.name] = {"api_field": alias, "value": value}
    return result


def history_snapshot(entries: list[DailyUsageEntry] | None) -> dict[str, object]:
    """Explain daily values using the same helper as the consumption sensors."""
    today = dt_util.now().date()
    yesterday = today - timedelta(days=1)
    dates = [entry.date for entry in entries or []]
    return {
        "entries": None if entries is None else len(entries),
        "latest_date": max(dates).isoformat() if dates else None,
        "today": today.isoformat(),
        "today_present": today in dates,
        "today_value": daily_usage_value(entries, days_ago=0),
        "yesterday": yesterday.isoformat(),
        "yesterday_present": yesterday in dates,
        "yesterday_value": daily_usage_value(entries, days_ago=1),
    }


def alarm_snapshot(
    device: Device, unresolved: list[DeviceError], new_count: int, seeded: bool
) -> dict[str, object]:
    """Describe the actual alarm decision without message text or identifiers."""
    return {
        "history_entries": None if device.errors is None else len(device.errors),
        "resolved": None
        if device.errors is None
        else len(device.errors) - len(unresolved),
        "unresolved": len(unresolved),
        "active_codes": sorted(error.error_code for error in unresolved),
        "has_error": device.has_error,
        "has_warning": has_unresolved_warning(device),
        "salt_supply_low": has_salt_supply_low(device),
        "new_events": new_count,
        "seeded_on_startup": seeded,
    }


def sensor_snapshot(
    device: Device, descriptions: Iterable[Any]
) -> list[dict[str, object]]:
    """Evaluate the existing sensor descriptions without writing entity states."""
    result = []
    for description in descriptions:
        row: dict[str, object] = {"key": description.key}
        try:
            row.update(
                {
                    "exists_for_device": description.exists_fn(device),
                    "enabled_default": description.entity_registry_enabled_default,
                    "unit": description.native_unit_of_measurement,
                    "device_class": description.device_class,
                    "state_class": description.state_class,
                }
            )
            if row["exists_for_device"]:
                value = description.value_fn(device)
                row["native_value"] = _technical_value(value)
                row["value_status"] = "missing" if value is None else "present"
        except Exception:  # pylint: disable=broad-exception-caught
            row["value_status"] = "evaluation_failed"
        result.append(row)
    return result
