"""Regression tests for device-specific integration service routing."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components import gruenbeck_cloud as integration
from custom_components.gruenbeck_cloud import services
from custom_components.gruenbeck_cloud.const import DOMAIN
from custom_components.gruenbeck_cloud.coordinator import GruenbeckCloudCoordinator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError

ACTIONS = (
    "change_settings",
    "regenerate",
    "activate_boost_mode",
    "get_device_water_measurements",
    "get_device_salt_measurements",
)


def make_coordinator(entry: Mock, device_id: str, value: int) -> Mock:
    """Bind the real service methods to an isolated mock coordinator."""
    sample = SimpleNamespace(date=date(2026, 12, 19), value=value)
    device = Mock(id=device_id, water=[sample], salt=[sample])
    coordinator = Mock(
        spec=GruenbeckCloudCoordinator,
        _device_update_lock=asyncio.Lock(),
        config_entry=entry,
        data=device,
        last_update_success=True,
        api=Mock(
            regenerate=AsyncMock(),
            activate_boost_mode=AsyncMock(),
            update_device_infos_parameters=AsyncMock(return_value=device),
            get_device_water_measurements=AsyncMock(return_value=device),
            get_device_salt_measurements=AsyncMock(return_value=device),
        ),
        disconnect=AsyncMock(),
        async_config_entry_first_refresh=AsyncMock(),
    )
    for method in (
        "service_change_settings",
        "service_regenerate",
        "service_activate_boost_mode",
        "service_get_device_water_measurements",
        "service_get_device_salt_measurements",
        "update_device_infos_parameters",
    ):
        setattr(
            coordinator,
            method,
            partial(getattr(GruenbeckCloudCoordinator, method), coordinator),
        )
    return coordinator


@pytest.fixture
def routing(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Create two configured devices and capture the registered handlers."""
    entries = [
        Mock(
            entry_id=key,
            state=ConfigEntryState.LOADED,
            options={},
            unique_id=key,
            disabled_by=None,
        )
        for key in ("entry-a", "entry-b")
    ]
    coordinators = {
        entry.entry_id: make_coordinator(entry, f"cloud-{index}", index)
        for index, entry in enumerate(entries, start=1)
    }
    devices = {
        name: Mock(
            identifiers={(DOMAIN, coordinator.data.id)},
            config_entries={entry_id},
            disabled_by=None,
        )
        for name, (entry_id, coordinator) in zip(
            ("ha-a", "ha-b"), coordinators.items(), strict=True
        )
    }
    registry = Mock()
    registry.async_get.side_effect = devices.get
    monkeypatch.setattr(services.dr, "async_get", Mock(return_value=registry))
    hass = Mock(data={DOMAIN: coordinators})
    hass.config_entries.async_entries.side_effect = (
        lambda domain, include_ignore: entries.copy()
    )
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=None)
    hass.services.async_services_for_domain.return_value = {}
    return SimpleNamespace(
        hass=hass,
        entries=entries,
        coordinators=coordinators,
        devices=devices,
    )


async def call_action(routing: SimpleNamespace, name: str, target: dict) -> dict | None:
    """Invoke the registered service with its actual validation schema."""
    registration = next(
        item
        for item in routing.hass.services.async_register.call_args_list
        if item.args[1] == name
    )
    handler: Callable[[ServiceCall], Awaitable[dict | None]] = registration.args[2]
    data = {"parameter": "buzzer", "value": False} if name == "change_settings" else {}
    return await handler(
        ServiceCall(
            routing.hass,
            DOMAIN,
            name,
            registration.kwargs["schema"]({**data, **target}),
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ACTIONS)
@pytest.mark.parametrize("target", ["ha-a", "ha-b", ["ha-a"]])
async def test_two_device_routing(
    routing: SimpleNamespace, name: str, target: str | list[str]
) -> None:
    """Route all five actions exclusively to the explicitly selected device."""
    assert await integration.async_setup(routing.hass, {})
    result = await call_action(routing, name, {"device_id": target})
    target_id = target if isinstance(target, str) else target[0]
    index = 1 if target_id == "ha-a" else 2
    selected = routing.coordinators["entry-a" if index == 1 else "entry-b"]
    other = routing.coordinators["entry-b" if index == 1 else "entry-a"]
    assert other.api.mock_calls == []
    if name == "change_settings":
        selected.api.update_device_infos_parameters.assert_awaited_once_with(
            {"buzzer": False}
        )
        assert result is None
    elif name in {"regenerate", "activate_boost_mode"}:
        getattr(selected.api, name).assert_awaited_once_with()
        assert result is None
    else:
        getattr(selected.api, name).assert_awaited_once_with()
        assert result == {"entries": [{"date": "2026-12-19", "value": index}]}
    assert len(selected.api.mock_calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ACTIONS)
async def test_targetless_single_device(routing: SimpleNamespace, name: str) -> None:
    """Preserve old service calls for a single configured, loaded device."""
    routing.entries.pop()
    routing.coordinators.pop("entry-b")
    await integration.async_setup(routing.hass, {})
    await call_action(routing, name, {})
    assert len(routing.coordinators["entry-a"].api.mock_calls) == 1
    registration = next(
        item
        for item in routing.hass.services.async_register.call_args_list
        if item.args[1] == name
    )
    if name.startswith("get_device_"):
        assert registration.kwargs["supports_response"] is SupportsResponse.ONLY


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ACTIONS)
@pytest.mark.parametrize(
    "target",
    [
        {},
        {"device_id": []},
        {"device_id": ["ha-a", "ha-b"]},
        {"device_id": "missing"},
        {"device_id": "foreign"},
        {"device_id": "disabled"},
        {"device_id": "mismatch"},
        {"device_id": "shared"},
        {"device_id": "cloud-1"},
        {"entity_id": "sensor.gruenbeck"},
        {"area_id": "all"},
        {"device_id": None},
        {"device_id": 42},
    ],
)
async def test_invalid_target(
    routing: SimpleNamespace, name: str, target: dict
) -> None:
    """Never use another coordinator when a target is ambiguous or invalid."""
    routing.devices.update(
        foreign=Mock(config_entries={"foreign"}, disabled_by=None),
        disabled=Mock(config_entries={"entry-a"}, disabled_by="user"),
        mismatch=Mock(
            config_entries={"entry-a"},
            identifiers={(DOMAIN, "not-cloud-1")},
            disabled_by=None,
        ),
        shared=Mock(config_entries={"entry-a", "entry-b"}, disabled_by=None),
    )
    await integration.async_setup(routing.hass, {})
    with pytest.raises((ServiceValidationError, services.vol.Invalid)):
        await call_action(routing, name, target)
    for coordinator in routing.coordinators.values():
        assert coordinator.api.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ACTIONS)
@pytest.mark.parametrize("failure", ["poll", "missing_data", "disabled_entry", "stale"])
async def test_unavailable_target(
    routing: SimpleNamespace, name: str, failure: str
) -> None:
    """An unavailable device is never replaced with the other loaded entry."""
    coordinator = routing.coordinators["entry-b"]
    if failure == "poll":
        coordinator.last_update_success = False
    elif failure == "missing_data":
        coordinator.data = None
    elif failure == "disabled_entry":
        routing.entries[1].disabled_by = "user"
    else:
        coordinator.config_entry = Mock(entry_id="entry-b")
    await integration.async_setup(routing.hass, {})
    with pytest.raises(ServiceValidationError):
        await call_action(routing, name, {"device_id": "ha-b"})
    for coordinator in routing.coordinators.values():
        assert coordinator.api.mock_calls == []


@pytest.mark.asyncio
async def test_unload_and_reload(
    routing: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Services stay registered and resolve only the new loaded coordinator."""
    await integration.async_setup(routing.hass, {})
    entry = routing.entries[1]
    old = routing.coordinators["entry-b"]
    entry.state = ConfigEntryState.UNLOAD_IN_PROGRESS
    with pytest.raises(ServiceValidationError):
        await call_action(routing, "regenerate", {"device_id": "ha-b"})
    assert await integration.async_unload_entry(routing.hass, entry)
    entry.state = ConfigEntryState.NOT_LOADED
    # The second entry is still configured, even though its coordinator is gone.
    for target in ({}, {"device_id": "ha-b"}):
        with pytest.raises(ServiceValidationError):
            await call_action(routing, "regenerate", target)

    new = make_coordinator(entry, "cloud-2", 3)
    monkeypatch.setattr(
        integration, "GruenbeckCloudCoordinator", Mock(return_value=new)
    )
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    assert await integration.async_setup_entry(routing.hass, entry)
    with pytest.raises(ServiceValidationError):
        await call_action(routing, "regenerate", {"device_id": "ha-b"})
    entry.state = ConfigEntryState.LOADED
    await call_action(routing, "regenerate", {"device_id": "ha-b"})
    new.api.regenerate.assert_awaited_once_with()
    assert old.api.mock_calls == []
    assert routing.coordinators["entry-a"].api.mock_calls == []
    assert routing.hass.services.async_register.call_count == len(ACTIONS)


@pytest.mark.asyncio
async def test_failed_setup(
    routing: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollback of the second entry cannot expose its coordinator or replace services."""
    await integration.async_setup(routing.hass, {})
    entry = routing.entries[1]
    routing.coordinators.pop(entry.entry_id)
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    failed = make_coordinator(entry, "cloud-2", 2)
    monkeypatch.setattr(
        integration, "GruenbeckCloudCoordinator", Mock(return_value=failed)
    )
    routing.hass.config_entries.async_forward_entry_setups.side_effect = RuntimeError(
        "platform setup failed"
    )
    with pytest.raises(RuntimeError, match="platform setup failed"):
        await integration.async_setup_entry(routing.hass, entry)
    entry.state = ConfigEntryState.SETUP_ERROR
    assert entry.entry_id not in routing.coordinators
    failed.disconnect.assert_awaited_once_with()
    for target in ({}, {"device_id": "ha-b"}):
        with pytest.raises(ServiceValidationError):
            await call_action(routing, "change_settings", target)
    assert routing.coordinators["entry-a"].api.mock_calls == []
    assert failed.api.mock_calls == []
    assert routing.hass.services.async_register.call_count == len(ACTIONS)

    await call_action(routing, "regenerate", {"device_id": "ha-a"})
    routing.coordinators["entry-a"].api.regenerate.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ACTIONS)
async def test_no_configured_entries(routing: SimpleNamespace, name: str) -> None:
    """Reject calls after entries are removed, even with stale registry data."""
    routing.entries.clear()
    await integration.async_setup(routing.hass, {})
    for target in ({}, {"device_id": "ha-a"}):
        with pytest.raises(ServiceValidationError):
            await call_action(routing, name, target)
    for coordinator in routing.coordinators.values():
        assert coordinator.api.mock_calls == []
