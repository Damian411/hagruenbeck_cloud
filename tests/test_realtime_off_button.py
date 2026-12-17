"""Test the manual LED ring off button without network access."""
import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest

from custom_components import gruenbeck_cloud as integration
from custom_components.gruenbeck_cloud import button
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


@pytest.mark.asyncio
@pytest.mark.parametrize("series", sorted(DEVICE_SERIES.values()))
@pytest.mark.parametrize("http_only", [True, False])
async def test_manual_off_button_setup(series: str, http_only: bool) -> None:
    """Register one device button for SE, in both communication modes."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series=series,
        serial_number="test-serial",
        name="test",
        register=False,
    )
    coordinator = Mock(
        data=device, http_only=http_only, api=Mock(realtime_off=AsyncMock())
    )
    entry = Mock(entry_id="entry")
    hass = Mock(data={DOMAIN: {"entry": coordinator}})
    add = Mock()
    assert Platform.BUTTON in integration.PLATFORMS
    await button.async_setup_entry(hass, entry, add)
    if not device.is_softliq_se():
        add.assert_not_called()
        return
    add.assert_called_once()
    entities = add.call_args.args[0]
    assert len(entities) == 1
    entity = entities[0]
    assert entity.unique_id == "test-serial_realtime_off"
    assert entity.translation_key == "realtime_off"
    coordinator.api.realtime_off.assert_not_awaited()
    await entity.async_press()
    assert coordinator.api.mock_calls == [call.realtime_off()]
    coordinator.async_request_refresh.assert_not_called()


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
    with caplog.at_level(logging.DEBUG, logger=button.__name__):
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
    assert data["entity"]["button"]["realtime_off"]["name"] == name
