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
    PyGruenbeckCloudConnectionError,
    PyGruenbeckCloudError,
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseError,
    PyGruenbeckCloudResponseStatusError,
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
        PyGruenbeckCloudConnectionError,
        PyGruenbeckCloudError,
        PyGruenbeckCloudMissingAuthTokenError,
        PyGruenbeckCloudResponseError,
        PyGruenbeckCloudResponseStatusError,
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
    with pytest.raises(PyGruenbeckCloudError, match="No device selected"):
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


@pytest.mark.asyncio
async def test_button_visibility_follows_debug_logger(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """New buttons are hidden outside DEBUG; existing ones follow changes."""
    registry = Mock()
    commands = ("enter", "refresh", "update", "off", "leave")
    entries = {
        f"button.{command}": Mock(config_entry_id="entry", hidden_by=None)
        for command in commands
    }
    registry.async_get_entity_id.side_effect = (
        lambda _domain, _platform, unique_id: f"button.{unique_id.split('_')[-1]}"
    )
    registry.async_get.side_effect = entries.get

    def change_visibility(entity_id: str, *, hidden_by: object) -> None:
        entries[entity_id].hidden_by = hidden_by

    def assert_hidden_by(command: str, expected: er.RegistryEntryHider | None) -> None:
        assert entries[f"button.{command}"].hidden_by == expected

    registry.async_update_entity.side_effect = change_visibility
    # Retain deliberate user hides, and never modify another config entry.
    entries["button.leave"].hidden_by = er.RegistryEntryHider.USER
    entries["button.update"].config_entry_id = "another-entry"
    api = Mock(realtime_off=AsyncMock())
    entity = button.GruenbeckCloudRealtimeOffButton(
        Mock(data=Mock(serial_number="serial"), api=api)
    )
    with caplog.at_level(logging.INFO, logger=button.__package__):
        assert not bool(entity.entity_registry_visible_default)
        button._sync_debug_visibility(registry, "entry", "serial")
        assert registry.async_update_entity.call_count == 3
        assert_hidden_by("off", er.RegistryEntryHider.INTEGRATION)
        # Direct service/button activation cannot bypass the debug restriction.
        with pytest.raises(HomeAssistantError, match="Enable Grünbeck Cloud debug"):
            await entity.async_press()
        api.realtime_off.assert_not_awaited()
        button._sync_debug_visibility(registry, "entry", "serial")
        assert registry.async_update_entity.call_count == 3
        with caplog.at_level(logging.DEBUG, logger=button.__package__):
            assert bool(entity.entity_registry_visible_default)
            button._sync_debug_visibility(registry, "entry", "serial")
            assert registry.async_update_entity.call_count == 6
            assert_hidden_by("off", None)
            await entity.async_press()
            api.realtime_off.assert_awaited_once()
        button._sync_debug_visibility(registry, "entry", "serial")
        assert registry.async_update_entity.call_count == 9
        assert_hidden_by("off", er.RegistryEntryHider.INTEGRATION)
        assert_hidden_by("leave", er.RegistryEntryHider.USER)
        assert_hidden_by("update", None)
        with pytest.raises(HomeAssistantError, match="Enable Grünbeck Cloud debug"):
            await entity.async_press()
        api.realtime_off.assert_awaited_once()
