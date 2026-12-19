"""Test independent manual realtime buttons without network access."""
import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest

from custom_components import gruenbeck_cloud as integration
from custom_components.gruenbeck_cloud import button, coordinator as cloud
from custom_components.gruenbeck_cloud.api.const import DEVICE_SERIES
from custom_components.gruenbeck_cloud.api.exceptions import (
    AuthenticationError,
    ClientStateError,
    ConnectionFailure,
    ResponseError,
    ResponseStatusError,
)
from custom_components.gruenbeck_cloud.api.models import Device
from custom_components.gruenbeck_cloud.const import DOMAIN
from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er


@pytest.mark.asyncio
@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
@pytest.mark.parametrize("http_only", [True, False])
async def test_manual_realtime_button_setup(
    series: str, http_only: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Register five independent buttons for SE, in both communication modes."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    api = Mock(
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
        read_manual_update=AsyncMock(),
        realtime_off=AsyncMock(),
        leave_sd=AsyncMock(),
    )
    coordinator = Mock(data=device, http_only=http_only, api=api)
    entry = Mock(entry_id="entry")
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    add = Mock()
    registry = Mock()
    registry.async_get_entity_id.return_value = None
    get_registry = Mock(return_value=registry)
    unsubscribe = Mock()
    track = Mock(return_value=unsubscribe)
    monkeypatch.setattr(button.er, "async_get", get_registry)
    monkeypatch.setattr(button, "async_track_time_interval", track)
    monkeypatch.setattr(button, "_debug_enabled", lambda: True)
    assert Platform.BUTTON in integration.PLATFORMS
    await button.async_setup_entry(hass, entry, add)
    if not device.is_softliq_se():
        add.assert_not_called()
        track.assert_not_called()
        return
    add.assert_called_once()
    track.assert_called_once()
    entry.async_on_unload.assert_called_once_with(unsubscribe)
    # The scheduled callback is synchronous and performs no cloud requests.
    track.call_args.args[1](None)
    assert registry.async_get_entity_id.call_count == 10
    entities = add.call_args.args[0]
    assert len(entities) == 5
    assert api.mock_calls == []
    commands = {
        "enter": call.enter_sd(),
        "refresh": call.refresh_sd(),
        "update": call.read_manual_update(),
        "off": call.realtime_off(),
        "leave": call.leave_sd(),
    }
    by_command = {
        entity.translation_key.removeprefix("realtime_"): entity for entity in entities
    }
    assert set(by_command) == set(commands)
    for command, expected in commands.items():
        entity = by_command[command]
        assert entity.unique_id == f"test-serial_realtime_{command}"
        api.reset_mock()
        await entity.async_press()
        assert api.mock_calls == [expected]
    # Run both experiments without implicit enter/refresh/cleanup.
    for sequence in (
        ("enter", "off", "leave"),
        ("refresh", "update", "off", "leave"),
    ):
        api.reset_mock()
        for command in sequence:
            await by_command[command].async_press()
        assert api.mock_calls == [commands[command] for command in sequence]
    coordinator.async_request_refresh.assert_not_called()
    coordinator.async_set_updated_data.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError,
        ConnectionFailure,
        ClientStateError,
        AuthenticationError,
        ResponseError,
        ResponseStatusError,
    ],
)
async def test_off_button_reports_failure(
    error: type[Exception], caplog: pytest.LogCaptureFixture
) -> None:
    """Expose a sanitized error rather than logging credentials or retrying."""
    api = Mock(realtime_off=AsyncMock(side_effect=error("secret")))
    coordinator = Mock(data=Mock(serial_number="serial"), api=api)
    entity = button.GruenbeckCloudRealtimeOffButton(coordinator)
    with caplog.at_level(logging.DEBUG, logger=button.__package__):
        with pytest.raises(HomeAssistantError, match="Could not send"):
            await entity.async_press()
    assert api.mock_calls == [call.realtime_off()]
    assert "Manual HTTP realtime off failed" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.asyncio
async def test_off_button_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel a suspended request at the existing request deadline."""

    async def blocked_off() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(button, "_debug_enabled", lambda: True)
    monkeypatch.setattr(button, "HTTP_REALTIME_REQUEST_TIMEOUT", 0)
    api = Mock(realtime_off=AsyncMock(side_effect=blocked_off))
    entity = button.GruenbeckCloudRealtimeOffButton(
        Mock(data=Mock(serial_number="serial"), api=api)
    )
    with pytest.raises(HomeAssistantError, match="Could not send"):
        await entity.async_press()
    api.realtime_off.assert_awaited_once()


@pytest.mark.parametrize(
    ("resource", "name"),
    [
        ("strings.json", "Turn off LED ring"),
        ("translations/en.json", "Turn off LED ring"),
        ("translations/de.json", "LED-Ring ausschalten"),
    ],
)
def test_off_button_translation(resource: str, name: str) -> None:
    """Keep the new button visible in both supported languages."""
    root = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"
    data = json.loads((root / resource).read_text(encoding="utf-8"))
    buttons = data["entity"]["button"]
    assert buttons["realtime_off"]["name"] == f"P4 – {name}"
    commands = ("enter", "refresh", "update", "off", "leave")
    for phase, command in enumerate(commands, start=1):
        assert buttons[f"realtime_{command}"]["name"].startswith(f"P{phase} – ")
    assert set(buttons) >= {
        "realtime_enter",
        "realtime_refresh",
        "realtime_update",
        "realtime_off",
        "realtime_leave",
    }


@pytest.mark.asyncio
async def test_manual_update_reads_only_update() -> None:
    """Read the raw endpoint, without merging it into the device model."""
    device = Mock()
    request = AsyncMock(return_value={"mflow1": 2})
    api = Mock(device=device, _get_device_infos_request=request)
    await cloud._GruenbeckCloudApi.read_manual_update(api)
    assert api.mock_calls == [call._get_device_infos_request(device, "update")]
    assert device.mock_calls == []


@pytest.mark.asyncio
async def test_manual_update_requires_device() -> None:
    """Do not select a device or perform a poll as a side effect."""
    api = Mock(device=None, _get_device_infos_request=AsyncMock())
    with pytest.raises(ClientStateError, match="No device selected"):
        await cloud._GruenbeckCloudApi.read_manual_update(api)
    assert api.mock_calls == []


@pytest.mark.asyncio
async def test_manual_refresh_failure_does_not_chain(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed refresh does not automatically send off or leave."""
    api = Mock(refresh_sd=AsyncMock(side_effect=TimeoutError("secret")))
    entity = button.GruenbeckCloudRealtimeButton(
        Mock(data=Mock(serial_number="serial"), api=api), "refresh"
    )
    with caplog.at_level(logging.DEBUG, logger=button.__package__):
        with pytest.raises(HomeAssistantError, match="Could not send realtime refresh"):
            await entity.async_press()
    assert api.mock_calls == [call.refresh_sd()]
    assert "Manual HTTP realtime refresh failed" in caplog.text
    assert "secret" not in caplog.text


def _mock_registry(entries: dict[str, Mock]) -> Mock:
    """Model the public registry mutations, including persisted entity options."""
    registry = Mock()
    registry.async_get_entity_id.side_effect = (
        lambda _domain, _platform, unique_id: next(
            (
                entity_id
                for entity_id, entry in entries.items()
                if entry.unique_id == unique_id
            ),
            None,
        )
    )
    registry.async_get.side_effect = entries.get

    def update_entity(entity_id: str, **changes: object) -> None:
        for key, value in changes.items():
            setattr(entries[entity_id], key, value)

    def update_options(entity_id: str, domain: str, options: dict | None) -> None:
        if options is None:
            entries[entity_id].options.pop(domain, None)
        else:
            entries[entity_id].options[domain] = options

    registry.async_update_entity.side_effect = update_entity
    registry.async_update_entity_options.side_effect = update_options
    return registry


def _registry_entry(command: str, **overrides: object) -> Mock:
    """Create one existing diagnostic entity registry entry."""
    return Mock(
        **{
            "entity_id": f"button.{command}",
            "unique_id": f"serial_realtime_{command}",
            "config_entry_id": "entry",
            "domain": "button",
            "platform": DOMAIN,
            "hidden_by": None,
            "disabled_by": None,
            "options": {},
            **overrides,
        }
    )


@pytest.mark.asyncio
async def test_button_registry_follows_debug_logger(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Migrate existing entries, toggle all five, and guard direct presses."""
    commands = ("enter", "refresh", "update", "off", "leave")
    entries = {
        f"button.{command}": _registry_entry(
            command, hidden_by=er.RegistryEntryHider.INTEGRATION
        )
        for command in commands
    }
    registry = _mock_registry(entries)
    api = Mock(realtime_off=AsyncMock())
    coordinator = Mock(data=Mock(serial_number="serial"), api=api)

    def assert_state(debug: bool) -> None:
        for entry in entries.values():
            assert entry.hidden_by == (
                None if debug else er.RegistryEntryHider.INTEGRATION
            )
            assert entry.disabled_by == (
                None if debug else er.RegistryEntryDisabler.INTEGRATION
            )
            assert entry.options == (
                {} if debug else {DOMAIN: {"debug_disabled": True}}
            )

    with caplog.at_level(logging.INFO, logger=button.__package__):
        entity = button.GruenbeckCloudRealtimeOffButton(coordinator)
        assert not entity.entity_registry_visible_default
        assert not entity.entity_registry_enabled_default
        button._sync_debug_entities(registry, "entry", "serial")
        assert_state(False)
        assert registry.async_update_entity.call_count == 5
        assert registry.async_update_entity_options.call_count == 5
        with pytest.raises(HomeAssistantError, match="Enable Grünbeck Cloud debug"):
            await entity.async_press()
        api.realtime_off.assert_not_awaited()

        button._sync_debug_entities(registry, "entry", "serial")
        assert registry.async_update_entity.call_count == 5
        assert registry.async_update_entity_options.call_count == 5
        with caplog.at_level(logging.DEBUG, logger=button.__package__):
            entity = button.GruenbeckCloudRealtimeOffButton(coordinator)
            assert entity.entity_registry_visible_default
            assert entity.entity_registry_enabled_default
            # A fresh sync (including after reload) relies on registry ownership.
            button._sync_debug_entities(registry, "entry", "serial")
            assert_state(True)
            await entity.async_press()
            api.realtime_off.assert_awaited_once()
        button._sync_debug_entities(registry, "entry", "serial")
        assert_state(False)
        with pytest.raises(HomeAssistantError, match="Enable Grünbeck Cloud debug"):
            await entity.async_press()
        api.realtime_off.assert_awaited_once()


@pytest.mark.parametrize("reason", list(er.RegistryEntryDisabler))
def test_preserve_non_debug_disables(
    reason: er.RegistryEntryDisabler, caplog: pytest.LogCaptureFixture
) -> None:
    """Never re-enable a disable which did not originate from debug logging."""
    entry = _registry_entry(
        "off", disabled_by=reason, hidden_by=er.RegistryEntryHider.USER
    )
    registry = _mock_registry({"button.off": entry})
    for level in (logging.INFO, logging.DEBUG, logging.INFO):
        with caplog.at_level(level, logger=button.__package__):
            button._sync_debug_entities(registry, "entry", "serial")
            assert entry.disabled_by == reason
            assert entry.hidden_by == er.RegistryEntryHider.USER
    registry.async_update_entity.assert_not_called()
    registry.async_update_entity_options.assert_not_called()


def test_preserve_user_override_and_other_entries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Preserve user hides, user disables after migration, and unrelated IDs."""
    entries = {
        "button.off": _registry_entry(
            "off",
            hidden_by=er.RegistryEntryHider.USER,
            options={DOMAIN: {"other_option": True}},
        ),
        "button.enter": _registry_entry("enter", config_entry_id="another-entry"),
        "button.leave": _registry_entry(
            "leave", unique_id="other-serial_realtime_leave"
        ),
        "button.refresh": _registry_entry("refresh"),
    }
    registry = _mock_registry(entries)

    with caplog.at_level(logging.INFO, logger=button.__package__):
        button._sync_debug_entities(registry, "entry", "serial")
    assert entries["button.off"].disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert entries["button.off"].hidden_by == er.RegistryEntryHider.USER
    # The user can set their own disable reason while debug is inactive.
    entries["button.refresh"].disabled_by = er.RegistryEntryDisabler.USER

    with caplog.at_level(logging.DEBUG, logger=button.__package__):
        button._sync_debug_entities(registry, "entry", "serial")
    assert entries["button.off"].disabled_by is None
    assert entries["button.off"].hidden_by == er.RegistryEntryHider.USER
    assert entries["button.off"].options == {DOMAIN: {"other_option": True}}
    assert entries["button.refresh"].disabled_by == er.RegistryEntryDisabler.USER
    assert entries["button.refresh"].options == {}
    for key in ("button.enter", "button.leave"):
        assert entries[key].disabled_by is None
        assert entries[key].hidden_by is None
        assert entries[key].options == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("disable_new", [False, True])
async def test_new_debug_buttons(
    debug: bool, disable_new: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise registration defaults, creation events and automatic toggles."""
    entries: dict[str, Mock] = {}
    registry = _mock_registry(entries)
    coordinator = Mock(data=Mock(serial_number="serial"), api=Mock())
    coordinator.data.is_softliq_se.return_value = True
    entry = Mock(entry_id="entry", pref_disable_new_entities=disable_new)
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    add = Mock()
    unsubscribe_timer = Mock()
    unsubscribe_events = Mock()
    track = Mock(return_value=unsubscribe_timer)
    hass.bus.async_listen.return_value = unsubscribe_events
    monkeypatch.setattr(button.er, "async_get", Mock(return_value=registry))
    monkeypatch.setattr(button, "async_track_time_interval", track)
    monkeypatch.setattr(button, "_debug_enabled", lambda: debug)

    await button.async_setup_entry(hass, entry, add)
    record_creation = not debug and not disable_new
    if record_creation:
        hass.bus.async_listen.assert_called_once()
        event_callback = hass.bus.async_listen.call_args.args[1]
        event_filter = hass.bus.async_listen.call_args.kwargs["event_filter"]
        assert event_filter({"action": "create"})
        assert not event_filter({"action": "update"})
        entry.async_on_unload.assert_any_call(unsubscribe_events)
    else:
        hass.bus.async_listen.assert_not_called()
    entry.async_on_unload.assert_any_call(unsubscribe_timer)

    for entity in add.call_args.args[0]:
        assert entity.entity_registry_enabled_default == debug
        command = entity.translation_key.removeprefix("realtime_")
        registry_entry = _registry_entry(
            command,
            disabled_by=(
                er.RegistryEntryDisabler.INTEGRATION
                if disable_new or not debug
                else None
            ),
            hidden_by=None if debug else er.RegistryEntryHider.INTEGRATION,
        )
        entries[registry_entry.entity_id] = registry_entry
        if record_creation:
            event_callback(
                Mock(data={"action": "create", "entity_id": registry_entry.entity_id})
            )
        assert registry_entry.options == (
            {DOMAIN: {"debug_disabled": True}} if record_creation else {}
        )

    if record_creation:
        assert not event_filter({"action": "create"})
    sync = track.call_args.args[1]
    sync(None)
    # The same public callback is called on subsequent intervals, without
    # explicit config-entry reloads or coordinator/cloud calls.
    monkeypatch.setattr(button, "_debug_enabled", lambda: True)
    sync(None)
    for registry_entry in entries.values():
        assert registry_entry.disabled_by == (
            er.RegistryEntryDisabler.INTEGRATION if disable_new else None
        )
        assert registry_entry.hidden_by is None
    monkeypatch.setattr(button, "_debug_enabled", lambda: False)
    sync(None)
    for registry_entry in entries.values():
        assert registry_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
        assert registry_entry.hidden_by == er.RegistryEntryHider.INTEGRATION
    hass.config_entries.assert_not_called()
    assert coordinator.api.mock_calls == []
    coordinator.async_request_refresh.assert_not_called()

    # Platform unload removes both the interval and the creation listener.
    for registration in entry.async_on_unload.call_args_list:
        registration.args[0]()
    unsubscribe_timer.assert_called_once_with()
    if record_creation:
        unsubscribe_events.assert_called_once_with()
