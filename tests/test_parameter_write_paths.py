"""Verify service and entity parameter writes use the same validated API."""

import asyncio
from datetime import time, timedelta
from functools import partial
import logging
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.models import Device, DeviceParameters
from custom_components.gruenbeck_cloud.binary_sensor import (
    BINARY_SENSORS,
    GruenbeckCloudBinarySensorEntity,
)
from custom_components.gruenbeck_cloud.const import (
    SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA,
)
from custom_components.gruenbeck_cloud.coordinator import GruenbeckCloudCoordinator
from custom_components.gruenbeck_cloud.number import NUMBERS, GruenbeckCloudNumberEntity
from custom_components.gruenbeck_cloud.select import SELECTS, GruenbeckCloudSelectEntity
from custom_components.gruenbeck_cloud.sensor import SENSORS, GruenbeckCloudSensorEntity
from custom_components.gruenbeck_cloud.switch import (
    SWITCHES,
    GruenbeckCloudSwitchEntity,
)
from custom_components.gruenbeck_cloud.text import TEXTS, GruenbeckCloudTextEntity
from custom_components.gruenbeck_cloud.time import TIMES, GruenbeckCloudTimeEntity
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator


@pytest_asyncio.fixture
async def write_context(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Provide an actual API client and coordinator write path with fake I/O."""
    device = Device(
        type=121,
        has_error=False,
        id="test-device",
        series="softliQ.SE",
        serial_number="test-serial",
        name="Test device",
        register=True,
        parameters=DeviceParameters(),
    )
    api = PyGruenbeckCloud("test-user", "test-password")
    await api.set_device(device, init=False)
    token = AsyncMock(return_value="test-token")
    monkeypatch.setattr(api, "_get_web_access_token", token)
    response = {
        "pbuzzer": True,
        "psetsoft": 7,
        "pmode": 2,
        "pregmo1": None,
        "ppratesoftwater": 0.1,
        "pname": "Old installer",
    }
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(api, "_http_request", request)
    await api.get_device_infos_parameters()
    request.reset_mock()
    token.reset_mock()
    coordinator = SimpleNamespace(
        api=api,
        data=device,
        _device_update_lock=asyncio.Lock(),
        parameter_update_previous_data=None,
        async_update_listeners=Mock(),
        last_update_success=True,
    )
    coordinator.update_device_infos_parameters = partial(
        GruenbeckCloudCoordinator.update_device_infos_parameters,
        cast(GruenbeckCloudCoordinator, coordinator),
    )
    return SimpleNamespace(
        coordinator=coordinator, request=request, token=token, response=response
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value", "alias", "expected"),
    [
        ("buzzer", "false", "pbuzzer", False),
        ("buzzer", False, "pbuzzer", False),
        ("soft_water_hardness", "8", "psetsoft", 8),
        ("soft_water_meter_pulse_rate", 0.25, "ppratesoftwater", 0.25),
        ("regeneration_time_monday_1", "06:30", "pregmo1", "06:30"),
    ],
)
async def test_service_write(
    write_context: SimpleNamespace,
    key: str,
    value: object,
    alias: str,
    expected: object,
) -> None:
    """Preserve existing service forms and accept native YAML scalars."""
    call = SimpleNamespace(
        data=SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA({"parameter": key, "value": value})
    )
    write_context.request.return_value = write_context.response | {alias: expected}
    await GruenbeckCloudCoordinator.service_change_settings(
        write_context.coordinator, cast(ServiceCall, call)
    )
    write_context.request.assert_awaited_once()
    assert write_context.request.await_args.kwargs["json_data"] == {alias: expected}
    write_context.coordinator.async_update_listeners.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_class", "descriptions", "method", "key", "value", "alias", "expected"),
    [
        (
            GruenbeckCloudNumberEntity,
            NUMBERS,
            "async_set_native_value",
            "soft_water_hardness",
            8.0,
            "psetsoft",
            8,
        ),
        (
            GruenbeckCloudSwitchEntity,
            SWITCHES,
            "async_set_value",
            "buzzer",
            False,
            "pbuzzer",
            False,
        ),
        (
            GruenbeckCloudSelectEntity,
            SELECTS,
            "async_select_option",
            "mode",
            "Power",
            "pmode",
            3,
        ),
        (
            GruenbeckCloudTimeEntity,
            TIMES,
            "async_set_value",
            "regeneration_time_monday_1",
            time(6, 30),
            "pregmo1",
            "06:30",
        ),
        (
            GruenbeckCloudTextEntity,
            TEXTS,
            "async_set_native_value",
            "installer_name",
            "New installer",
            "pname",
            "New installer",
        ),
    ],
)
async def test_entity_write(
    write_context: SimpleNamespace,
    entity_class: type,
    descriptions: tuple,
    method: str,
    key: str,
    value: object,
    alias: str,
    expected: object,
) -> None:
    """Exercise real entity methods and their existing description mappings."""
    description = next(item for item in descriptions if item.key == key)
    entity = entity_class(write_context.coordinator, description)
    entity.async_write_ha_state = Mock()
    write_context.coordinator.async_update_listeners.side_effect = (
        entity._handle_coordinator_update
    )
    write_context.request.return_value = write_context.response | {alias: expected}
    await getattr(entity_class, method)(entity, value)
    write_context.request.assert_awaited_once()
    payload = write_context.request.await_args.kwargs["json_data"]
    assert payload == {alias: expected}
    assert type(payload[alias]) is type(expected)
    entity.async_write_ha_state.assert_called_once()
    write_context.coordinator.async_update_listeners.assert_called_once_with()


@pytest.mark.asyncio
async def test_invalid_service_and_entity(write_context: SimpleNamespace) -> None:
    """Report validation as a Home Assistant error, without a network call."""
    call = SimpleNamespace(data={"parameter": "buzzer", "value": "maybe"})
    with pytest.raises(HomeAssistantError, match="Invalid value"):
        await GruenbeckCloudCoordinator.service_change_settings(
            write_context.coordinator, cast(ServiceCall, call)
        )
    entity = SimpleNamespace(options=["Eco", "Comfort", "Power", "Individual"])
    with pytest.raises(ServiceValidationError):
        await GruenbeckCloudSelectEntity.async_select_option(
            cast(GruenbeckCloudSelectEntity, entity), "invalid"
        )
    write_context.request.assert_not_awaited()
    write_context.token.assert_not_awaited()

    write_context.coordinator.async_update_listeners.assert_not_called()


@pytest.mark.asyncio
async def test_parameter_write_notifies_dependent_sensor_without_reporting_cached_data(
    write_context: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refresh affected sensors only; a write does not renew measurement timestamps."""
    coordinator = write_context.coordinator
    sensors = {
        key: GruenbeckCloudSensorEntity(
            cast(GruenbeckCloudCoordinator, coordinator),
            next(item for item in SENSORS if item.key == key),
        )
        for key in ("soft_water", "soft_water_quantity")
    }
    writes = {key: Mock() for key in sensors}
    for key, entity in sensors.items():
        monkeypatch.setattr(entity, "async_write_ha_state", writes[key])

    def notify() -> None:
        for entity in sensors.values():
            entity._handle_coordinator_update()

    binary = GruenbeckCloudBinarySensorEntity(
        cast(GruenbeckCloudCoordinator, coordinator),
        next(item for item in BINARY_SENSORS if item.key == "salt_supply_sufficient"),
    )
    binary_write = Mock()
    monkeypatch.setattr(binary, "async_write_ha_state", binary_write)
    number = GruenbeckCloudNumberEntity(
        cast(GruenbeckCloudCoordinator, coordinator),
        next(item for item in NUMBERS if item.key == "soft_water_hardness"),
    )
    number_write = Mock()
    monkeypatch.setattr(number, "async_write_ha_state", number_write)

    def notify_all() -> None:
        notify()
        binary._handle_coordinator_update()
        number._handle_coordinator_update()

    coordinator.async_update_listeners.side_effect = notify_all
    write_context.request.return_value = {"psetsoft": 8}
    await coordinator.update_device_infos_parameters({"soft_water_hardness": 8})
    assert sensors["soft_water"].native_value == 8
    writes["soft_water"].assert_called_once()
    writes["soft_water_quantity"].assert_not_called()
    binary_write.assert_not_called()
    assert number.native_value == 8
    number_write.assert_called_once_with()
    write_context.request.assert_awaited_once()
    assert coordinator.parameter_update_previous_data is None


@pytest.mark.asyncio
async def test_noop_and_rejected_write_do_not_notify(
    write_context: SimpleNamespace,
) -> None:
    """Do not publish unchanged or rejected parameters."""
    coordinator = write_context.coordinator
    await coordinator.update_device_infos_parameters({"soft_water_hardness": 7})
    write_context.request.assert_not_awaited()
    coordinator.async_update_listeners.assert_not_called()
    write_context.request.return_value = {"error": "rejected"}
    with pytest.raises(HomeAssistantError, match="rejected"):
        await coordinator.update_device_infos_parameters({"soft_water_hardness": 8})
    coordinator.async_update_listeners.assert_not_called()
    assert coordinator.data.parameters.soft_water_hardness == 7
    assert coordinator.parameter_update_previous_data is None


@pytest.mark.asyncio
@pytest.mark.parametrize("poll_first", [True, False])
async def test_write_and_poll_are_serialized(
    write_context: SimpleNamespace, poll_first: bool
) -> None:
    """An in-flight poll cannot replace a confirmed write with an older response."""
    coordinator = write_context.coordinator
    api = coordinator.api
    started = asyncio.Event()
    release = asyncio.Event()

    async def request(**kwargs: object) -> dict:
        if kwargs.get("json_data"):
            if not poll_first:
                started.set()
                await release.wait()
            return {"psetsoft": 8}
        if poll_first:
            started.set()
            await release.wait()
            return {"psetsoft": 7}
        return {"psetsoft": 8}

    write_context.request.side_effect = request
    coordinator._async_poll_data = api.get_device_infos_parameters

    async def poll() -> None:
        coordinator.data = await GruenbeckCloudCoordinator._async_update_data(
            coordinator
        )

    async def write() -> None:
        await coordinator.update_device_infos_parameters({"soft_water_hardness": 8})

    first, second = (poll, write) if poll_first else (write, poll)
    first_task = asyncio.create_task(first())
    await asyncio.wait_for(started.wait(), timeout=1)
    second_task = asyncio.create_task(second())
    await asyncio.sleep(0)
    assert write_context.request.await_count == 1
    release.set()
    await asyncio.gather(first_task, second_task)
    assert write_context.request.await_count == 2
    assert coordinator.data.parameters.soft_water_hardness == 8
    coordinator.async_update_listeners.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_real_coordinator_notification_preserves_poll_schedule(
    write_context: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, available: bool
) -> None:
    """Use Home Assistant's actual listener dispatch without resetting poll state."""
    coordinator = GruenbeckCloudCoordinator.__new__(GruenbeckCloudCoordinator)
    DataUpdateCoordinator.__init__(
        coordinator,
        Mock(),
        logging.getLogger(__name__),
        config_entry=None,
        name="test",
        update_interval=timedelta(minutes=15),
    )
    coordinator.api = write_context.coordinator.api
    coordinator.data = write_context.coordinator.data
    coordinator._device_update_lock = asyncio.Lock()
    coordinator.parameter_update_previous_data = None
    coordinator.last_update_success = available
    scheduled = Mock()
    monkeypatch.setattr(coordinator, "_schedule_refresh", scheduled)
    listener = Mock()
    coordinator.async_add_listener(listener)
    scheduled.assert_called_once_with()
    scheduled.reset_mock()
    cancel_timer = Mock()
    coordinator._unsub_refresh = cancel_timer
    write_context.request.return_value = {"psetsoft": 8}
    await coordinator.update_device_infos_parameters({"soft_water_hardness": 8})
    listener.assert_called_once_with()
    cancel_timer.assert_not_called()
    scheduled.assert_not_called()
    assert coordinator._unsub_refresh is cancel_timer
    assert coordinator.last_update_success is available
    assert coordinator.update_interval == timedelta(minutes=15)
    assert coordinator.data.parameters.soft_water_hardness == 8


@pytest.mark.asyncio
async def test_overlapping_writes_validate_against_latest_confirmation(
    write_context: SimpleNamespace,
) -> None:
    """A queued change back to the original value must not be skipped as a no-op."""
    coordinator = write_context.coordinator
    started, release = asyncio.Event(), asyncio.Event()

    async def request(**kwargs: object) -> dict:
        if not started.is_set():
            started.set()
            await release.wait()
            return {"psetsoft": 8}
        return {"psetsoft": 7}

    write_context.request.side_effect = request
    first = asyncio.create_task(
        coordinator.update_device_infos_parameters({"soft_water_hardness": 8})
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    second = asyncio.create_task(
        coordinator.update_device_infos_parameters({"soft_water_hardness": 7})
    )
    await asyncio.sleep(0)
    assert write_context.request.await_count == 1
    release.set()
    await asyncio.gather(first, second)
    assert [
        call.kwargs["json_data"] for call in write_context.request.await_args_list
    ] == [
        {"psetsoft": 8},
        {"psetsoft": 7},
    ]
    assert coordinator.data.parameters.soft_water_hardness == 7
    assert coordinator.async_update_listeners.call_count == 2
