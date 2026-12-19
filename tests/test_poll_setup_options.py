"""Regression tests for options saved before the update listener is attached."""
import asyncio
from collections.abc import Coroutine
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components import gruenbeck_cloud as integration
from custom_components.gruenbeck_cloud.const import CONF_POLL_MINUTES


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [True, False])
async def test_interval_during_setup(
    monkeypatch: pytest.MonkeyPatch, change: bool
) -> None:
    """Queue one reload only if the initial interval becomes obsolete."""
    hass = Mock(data={})
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_reload = AsyncMock()
    tasks: list[asyncio.Task[None]] = []

    def schedule(coro: Coroutine[Any, Any, None]) -> None:
        tasks.append(asyncio.create_task(coro))

    hass.async_create_task = schedule
    entry = Mock(entry_id="test", options={CONF_POLL_MINUTES: "15"})

    async def first_poll() -> None:
        if change:
            entry.options = {CONF_POLL_MINUTES: "60"}

    coordinator = Mock(async_config_entry_first_refresh=first_poll)
    monkeypatch.setattr(
        integration, "GruenbeckCloudCoordinator", Mock(return_value=coordinator)
    )
    monkeypatch.setattr(integration, "async_setup_services", Mock())
    assert await integration.async_setup_entry(hass, entry)
    await asyncio.gather(*tasks)
    entry.add_update_listener.assert_called_once_with(integration.async_reload_entry)
    if change:
        hass.config_entries.async_reload.assert_awaited_once_with("test")
    else:
        hass.config_entries.async_reload.assert_not_awaited()
