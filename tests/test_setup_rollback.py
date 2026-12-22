"""Network-free setup lifecycle tests."""

import asyncio
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch


def load_integration() -> Any:
    """Load the real setup and service modules with local dependency doubles."""
    package = "custom_components.gruenbeck_cloud"
    core = MagicMock()
    core.callback = lambda function: function
    dependencies = {
        "homeassistant": MagicMock(),
        "homeassistant.core": core,
        "homeassistant.const": MagicMock(),
        "homeassistant.config_entries": MagicMock(),
        "homeassistant.exceptions": MagicMock(),
        "homeassistant.helpers": MagicMock(),
        "homeassistant.helpers.typing": MagicMock(),
        package + ".const": MagicMock(DOMAIN="gruenbeck_cloud"),
        package + ".coordinator": SimpleNamespace(
            GruenbeckCloudCoordinator=Coordinator
        ),
    }
    path = Path(__file__).resolve().parents[1] / "custom_components" / "gruenbeck_cloud"
    spec = importlib.util.spec_from_file_location(package, path / "__init__.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**dependencies, package: module}):
        sys.modules.pop(package + ".services", None)
        spec.loader.exec_module(module)
    return module


class Coordinator:
    """Stand-in for the cloud client."""

    service_change_settings: None = None
    service_regenerate: None = None
    service_activate_boost_mode: None = None
    service_get_device_salt_measurements: None = None
    service_get_device_water_measurements: None = None


integration = load_integration()


class SetupRollbackTests(IsolatedAsyncioTestCase):
    """Verify cleanup across setup and registration failures."""

    def setUp(self) -> None:
        """Prepare isolated coordinator and service registry doubles."""
        self.entry = Mock(entry_id="new", options={}, unique_id="id")
        self.entries = {"existing": Mock()}
        self.hass = Mock(data={integration.DOMAIN: self.entries})
        self.manager = self.hass.config_entries
        self.manager.async_forward_entry_setups = AsyncMock(return_value=None)
        self.manager.async_unload_platforms = AsyncMock(return_value=True)
        self.coordinator = Mock(spec=Coordinator)
        self.coordinator.async_config_entry_first_refresh = AsyncMock()
        self.coordinator.disconnect = AsyncMock()
        self.services: dict[str, SimpleNamespace] = {}
        registry = self.hass.services
        registry.async_services_for_domain.side_effect = (
            lambda domain: self.services.copy()
        )
        registry.async_register.side_effect = self.register
        registry.async_remove.side_effect = lambda domain, name: self.services.pop(name)

    def register(
        self,
        domain: str,
        name: str,
        handler: Any,
        schema: Any = None,
        supports_response: Any = None,
    ) -> None:
        """Store a registration without running its handler."""
        self.services[name] = SimpleNamespace(
            job=SimpleNamespace(target=handler),
            schema=schema,
            supports_response=supports_response,
        )

    async def setup_entry(self) -> Any:
        """Run integration setup with the isolated coordinator."""
        with patch.object(
            integration, "GruenbeckCloudCoordinator", return_value=self.coordinator
        ):
            return await integration.async_setup_entry(self.hass, self.entry)

    def assert_clean(self) -> None:
        """Verify that only the original coordinator remains."""
        self.coordinator.disconnect.assert_awaited_once()
        self.assertEqual(list(self.entries), ["existing"])
        self.entries["existing"].disconnect.assert_not_called()
        self.hass.async_create_task.assert_not_called()

    async def test_cancel_refresh(self) -> None:
        """Clean up resources when the initial refresh is cancelled."""
        self.coordinator.async_config_entry_first_refresh.side_effect = (
            asyncio.CancelledError
        )
        with self.assertRaises(asyncio.CancelledError):
            await self.setup_entry()
        self.manager.async_unload_platforms.assert_not_called()
        self.assert_clean()

    async def test_platform_failure_preserves_error(self) -> None:
        """Do not replace the original setup failure during cleanup."""
        forward = self.manager.async_forward_entry_setups
        forward.side_effect = RuntimeError("forward")
        self.manager.async_unload_platforms.side_effect = RuntimeError("unload")
        self.coordinator.disconnect.side_effect = RuntimeError("close")
        with self.assertRaisesRegex(RuntimeError, "forward"):
            await self.setup_entry()
        self.assert_clean()

    async def test_cancel_forward(self) -> None:
        """Clean up after cancellation during platform setup."""
        started = asyncio.Event()

        async def forward(entry: Any, platforms: Any) -> None:
            started.set()
            await asyncio.Event().wait()

        self.manager.async_forward_entry_setups.side_effect = forward
        task = asyncio.create_task(self.setup_entry())
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.manager.async_unload_platforms.assert_awaited_once()
        self.assert_clean()

    async def test_partial_registration(self) -> None:
        """Restore the original handlers after domain setup fails."""
        self.assertTrue(await integration.async_setup(self.hass, {}))
        previous = {key: value.job.target for key, value in self.services.items()}
        missing = next(iter(previous))
        del self.services[missing], previous[missing]
        calls = 0

        def register(*args: Any, **kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            if calls == 3:
                raise RuntimeError("registration")
            self.register(*args, **kwargs)

        self.hass.services.async_register.side_effect = register
        with self.assertRaisesRegex(RuntimeError, "registration"):
            await integration.async_setup(self.hass, {})
        self.assertEqual(previous, {k: v.job.target for k, v in self.services.items()})
        self.assertEqual(list(self.entries), ["existing"])
        self.coordinator.disconnect.assert_not_called()

    async def test_options_changed_during_setup(self) -> None:
        """Reload once when setup changes options."""

        def change_options() -> None:
            self.entry.options = {"changed": True}

        self.coordinator.async_config_entry_first_refresh.side_effect = change_options
        self.manager.async_reload = AsyncMock()
        self.assertTrue(await self.setup_entry())
        self.hass.async_create_task.assert_called_once()
        await self.hass.async_create_task.call_args.args[0]
        self.manager.async_reload.assert_awaited_once_with("new")

    async def test_success_and_unload(self) -> None:
        """Unload the coordinator without removing domain services."""
        self.assertTrue(await integration.async_setup(self.hass, {}))
        self.assertTrue(await self.setup_entry())
        self.assertEqual(len(self.services), 5)
        self.coordinator.disconnect.assert_not_called()
        self.assertTrue(await integration.async_unload_entry(self.hass, self.entry))
        self.assert_clean()
