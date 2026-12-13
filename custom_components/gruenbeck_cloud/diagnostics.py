"""Diagnostics support for Grünbeck Cloud."""
from __future__ import annotations

import base64
from collections.abc import Mapping
import re
from typing import Any

import attr
from pygruenbeck_cloud.const import DEVICE_SERIES

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_DEVICE_ID, DOMAIN
from .coordinator import GruenbeckCloudCoordinator

TO_REDACT = {CONF_USERNAME, CONF_PASSWORD}


def _identifier_pattern(*candidates: object) -> re.Pattern[str] | None:
    """Collect known identifiers, including the library's series-prefixed IDs."""
    identifiers = set()
    series = {value.casefold() for value in DEVICE_SERIES.values()}
    for value in candidates:
        if not isinstance(value, str) or not value.strip():
            continue
        identifiers.add(value)
        prefix, _, suffix = value.partition("/")
        if prefix.casefold() in series and suffix.strip():
            identifiers.add(suffix)
    if not identifiers:
        return None
    # Match the entire device ID before a potentially overlapping serial number.
    ordered = sorted(identifiers, key=len, reverse=True)
    return re.compile(
        "|".join(re.escape(value) for value in ordered),
        re.IGNORECASE,
    )


def _redact_identifiers(value: Any, pattern: re.Pattern[str]) -> Any:
    """Redact known identifiers in keys and values without modifying source data."""
    if isinstance(value, str):
        return pattern.sub(REDACTED, value)
    if isinstance(value, Mapping):
        return {
            _redact_identifiers(key, pattern): _redact_identifiers(item, pattern)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_identifiers(item, pattern) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_identifiers(item, pattern) for item in value)
    if isinstance(value, set):
        return {_redact_identifiers(item, pattern) for item in value}
    if isinstance(value, frozenset):
        return frozenset(_redact_identifiers(item, pattern) for item in value)
    return value


def _redact_cached_responses(
    records: list[dict[str, Any]], pattern: re.Pattern[str]
) -> list[dict[str, Any]]:
    """Also redact identifiers inside the library's base64-encoded responses."""
    result = []
    for record in records:
        sanitized = record.copy()
        response = record.get("response")
        if isinstance(response, bytes):
            try:
                decoded = base64.b64decode(response, validate=True).decode("utf-8")
            except ValueError:
                # Never export an opaque response that could contain identifiers.
                sanitized["response"] = REDACTED
            else:
                sanitized["response"] = base64.b64encode(
                    pattern.sub(REDACTED, decoded).encode("utf-8")
                )
        result.append(_redact_identifiers(sanitized, pattern))
    return result


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data: dict[str, Any] = {
        "entry": async_redact_data(config_entry.as_dict(), TO_REDACT)
    }
    coordinator: GruenbeckCloudCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    # The library exports existing cached responses, without new requests.
    cached = await coordinator.api.get_diagnostics()
    data["coordinator"] = cached

    # Gather information how device is represented in Home Assistant.
    device_id = config_entry.data.get(CONF_DEVICE_ID)
    hass_device = None
    if isinstance(device_id, str) and device_id:
        hass_device = dr.async_get(hass).async_get_device(
            identifiers={(DOMAIN, device_id)}
        )
    if hass_device is not None:
        data["device"] = {**attr.asdict(hass_device), "entities": {}}
        hass_entities = er.async_entries_for_device(
            er.async_get(hass),
            device_id=hass_device.id,
            include_disabled_entities=True,
        )
        for entity_entry in hass_entities:
            state = hass.states.get(entity_entry.entity_id)
            state_dict = None
            if state:
                state_dict = dict(state.as_dict())
                # entity_id is already provided.
                state_dict.pop("entity_id", None)
            data["device"]["entities"][entity_entry.entity_id] = {
                **attr.asdict(
                    entity_entry, filter=lambda attr, value: attr.name != "entity_id"
                ),
                "state": state_dict,
            }

    # Always redact, even if the registry device or the entry's unique ID is absent.
    # Use only identifiers already present in local configuration or cached models.
    pattern = _identifier_pattern(
        config_entry.unique_id,
        device_id,
        getattr(coordinator.data, "id", None),
        getattr(coordinator.data, "serial_number", None),
        getattr(coordinator.api.device, "id", None),
        getattr(coordinator.api.device, "serial_number", None),
        getattr(hass_device, "serial_number", None),
    )
    if pattern is None:
        return data

    result = {
        key: _redact_identifiers(value, pattern)
        for key, value in data.items()
        if key != "coordinator"
    }
    result["coordinator"] = _redact_cached_responses(cached, pattern)
    return result
