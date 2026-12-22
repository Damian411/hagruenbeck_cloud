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
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
async def test_manual_realtime_button_setup(
    series: str,
    http_only: bool,
    level: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Register all eleven manual diagnostic buttons for every device series."""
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
        get_device_history_values=AsyncMock(),
        get_devices=AsyncMock(),
        read_device_diagnostic=AsyncMock(),
    )
    coordinator = Mock(data=device, http_only=http_only, api=api)
    entry = Mock(entry_id="entry")
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    add = Mock()
    registry = Mock()
    registry.async_get_entity_id.return_value = None
    get_registry = Mock(return_value=registry)
    monkeypatch.setattr(button.er, "async_get", get_registry)
    caplog.set_level(level, logger=button.__package__)
    assert Platform.BUTTON in integration.PLATFORMS
    await button.async_setup_entry(hass, entry, add)
    add.assert_called_once()
    entities = add.call_args.args[0]
    assert len(entities) == 11
    assert api.mock_calls == []
    reads = {
        "device_list": call.get_devices(),
        "device_info": call.read_device_diagnostic(""),
        "device_parameters": call.read_device_diagnostic("parameters"),
        "water_measurements": call.read_device_diagnostic("measurements/water"),
        "salt_measurements": call.read_device_diagnostic("measurements/salt"),
        "history_values": call.get_device_history_values(),
    }
    by_key = {entity.translation_key: entity for entity in entities}
    assert [entity.translation_key for entity in entities] == [
        "device_list",
        "device_info",
        "device_parameters",
        "realtime_enter",
        "realtime_refresh",
        "realtime_update",
        "water_measurements",
        "salt_measurements",
        "realtime_leave",
        "realtime_off",
        "history_values",
    ]
    for key, expected_read in reads.items():
        entity = by_key[key]
        assert entity.unique_id == f"test-serial_{key}"
        assert not entity.entity_registry_enabled_default
        assert entity.entity_registry_visible_default
        api.reset_mock()
        await entity.async_press()
        assert api.mock_calls == [expected_read]
    coordinator.async_request_refresh.assert_not_called()
    coordinator.async_set_updated_data.assert_not_called()
    api.reset_mock()
    get_registry.assert_called_once_with(hass)
    entry.async_on_unload.assert_not_called()
    hass.bus.async_listen.assert_not_called()
    assert registry.async_get_entity_id.call_count == 5
    assert api.mock_calls == []
    commands = {
        "enter": call.enter_sd(),
        "refresh": call.refresh_sd(),
        "update": call.read_manual_update(),
        "off": call.realtime_off(),
        "leave": call.leave_sd(),
    }
    by_command = {
        entity.translation_key.removeprefix("realtime_"): entity
        for entity in entities
        if entity.translation_key.startswith("realtime_")
    }
    assert set(by_command) == set(commands)
    for command, expected in commands.items():
        entity = by_command[command]
        assert entity.unique_id == f"test-serial_realtime_{command}"
        assert not entity.entity_registry_enabled_default
        assert entity.entity_registry_visible_default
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
    assert buttons["realtime_off"]["name"] == f"P10 – {name}"
    keys = (
        "device_list",
        "device_info",
        "device_parameters",
        "realtime_enter",
        "realtime_refresh",
        "realtime_update",
        "water_measurements",
        "salt_measurements",
        "realtime_leave",
        "realtime_off",
        "history_values",
    )
    for phase, key in enumerate(keys, start=1):
        assert buttons[key]["name"].startswith(f"P{phase:02d} – ")
    assert set(buttons) >= set(keys)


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
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
async def test_legacy_debug_settings_removed_on_setup(
    level: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Remove legacy hiding and ownership without changing enablement or IDs."""
    entries = {
        "button.off": _registry_entry(
            "off",
            hidden_by=er.RegistryEntryHider.INTEGRATION,
            disabled_by=er.RegistryEntryDisabler.INTEGRATION,
            options={DOMAIN: {"debug_disabled": True, "other_option": True}},
        ),
        "button.refresh": _registry_entry(
            "refresh",
            hidden_by=er.RegistryEntryHider.USER,
            disabled_by=er.RegistryEntryDisabler.USER,
            options={DOMAIN: {"debug_disabled": True}},
        ),
        "button.update": _registry_entry("update"),
        "button.enter": _registry_entry(
            "enter",
            config_entry_id="another-entry",
            hidden_by=er.RegistryEntryHider.INTEGRATION,
            options={DOMAIN: {"debug_disabled": True}},
        ),
        "button.leave": _registry_entry(
            "leave",
            unique_id="other-serial_realtime_leave",
            hidden_by=er.RegistryEntryHider.INTEGRATION,
        ),
    }
    registry = _mock_registry(entries)
    coordinator = Mock(data=Mock(serial_number="serial"), api=Mock())
    entry = Mock(entry_id="entry")
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    add = Mock()
    monkeypatch.setattr(button.er, "async_get", Mock(return_value=registry))
    caplog.set_level(level, logger=button.__package__)

    await button.async_setup_entry(hass, entry, add)
    assert entries["button.off"].hidden_by is None
    assert entries["button.off"].disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert entries["button.off"].options == {DOMAIN: {"other_option": True}}
    assert entries["button.refresh"].hidden_by == er.RegistryEntryHider.USER
    assert entries["button.refresh"].disabled_by == er.RegistryEntryDisabler.USER
    assert entries["button.refresh"].options == {}
    assert entries["button.update"].disabled_by is None
    assert entries["button.update"].hidden_by is None
    assert entries["button.enter"].options == {DOMAIN: {"debug_disabled": True}}
    for key in ("button.enter", "button.leave"):
        assert entries[key].hidden_by == er.RegistryEntryHider.INTEGRATION
    registry.async_update_entity.assert_called_once_with("button.off", hidden_by=None)
    assert registry.async_update_entity_options.call_count == 2

    # After manual activation, reload at the opposite log level changes nothing.
    entries["button.off"].disabled_by = None
    registry.reset_mock()
    caplog.set_level(
        logging.DEBUG if level == logging.INFO else logging.INFO,
        logger=button.__package__,
    )
    await button.async_setup_entry(hass, entry, add)
    assert entries["button.off"].disabled_by is None
    registry.async_update_entity.assert_not_called()
    registry.async_update_entity_options.assert_not_called()
    entry.async_on_unload.assert_not_called()
    hass.bus.async_listen.assert_not_called()
    hass.config_entries.assert_not_called()
    assert coordinator.api.mock_calls == []
    coordinator.async_request_refresh.assert_not_called()


@pytest.mark.parametrize("reason", list(er.RegistryEntryDisabler))
def test_preserve_existing_disables(reason: er.RegistryEntryDisabler) -> None:
    """Never re-enable existing disabled entities, regardless of their reason."""
    entry = _registry_entry(
        "off", disabled_by=reason, hidden_by=er.RegistryEntryHider.USER
    )
    registry = _mock_registry({"button.off": entry})
    button._remove_legacy_debug_settings(registry, "entry", "serial")
    assert entry.disabled_by == reason
    assert entry.hidden_by == er.RegistryEntryHider.USER
    registry.async_update_entity.assert_not_called()
    registry.async_update_entity_options.assert_not_called()


@pytest.mark.asyncio
async def test_history_values_button_failure(caplog: pytest.LogCaptureFixture) -> None:
    """Report a sanitized failure without retries or additional device commands."""
    api = Mock(
        get_device_history_values=AsyncMock(side_effect=ResponseStatusError("secret"))
    )
    coordinator = Mock(data=Mock(serial_number="serial"), api=api)
    entity = button.GruenbeckCloudHistoryValuesButton(coordinator)
    with caplog.at_level(logging.DEBUG, logger=button.__package__):
        with pytest.raises(HomeAssistantError, match="Could not read history-values"):
            await entity.async_press()
    assert api.mock_calls == [call.get_device_history_values()]
    assert "history-values request failed" in caplog.text
    assert "secret" not in caplog.text
    coordinator.async_request_refresh.assert_not_called()


@pytest.mark.parametrize(
    ("resource", "name"),
    [
        ("strings.json", "Get history values"),
        ("translations/en.json", "Get history values"),
        ("translations/de.json", "Verbrauchshistorie abrufen"),
    ],
)
def test_history_values_button_translation(resource: str, name: str) -> None:
    """Use the next phase label in each translation."""
    root = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"
    data = json.loads((root / resource).read_text(encoding="utf-8"))
    assert data["entity"]["button"]["history_values"]["name"] == f"P11 – {name}"


@pytest.mark.asyncio
async def test_device_read_button_failure(caplog: pytest.LogCaptureFixture) -> None:
    """Never chain or log raw details from a failed diagnostic read."""
    api = Mock(
        read_device_diagnostic=AsyncMock(side_effect=ResponseStatusError("secret"))
    )
    coordinator = Mock(data=Mock(serial_number="serial"), api=api)
    entity = button.GruenbeckCloudReadButton(coordinator, "water_measurements")
    with caplog.at_level(logging.DEBUG, logger=button.__package__):
        with pytest.raises(
            HomeAssistantError, match="Could not read water-measurements"
        ):
            await entity.async_press()
    assert api.mock_calls == [call.read_device_diagnostic("measurements/water")]
    assert "secret" not in caplog.text
    coordinator.async_request_refresh.assert_not_called()
