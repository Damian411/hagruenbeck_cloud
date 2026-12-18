"""Verify service and entity parameter writes use the same validated API."""

from datetime import time
from functools import partial
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.models import Device, DeviceParameters
from custom_components.gruenbeck_cloud.const import (
    SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA,
)
from custom_components.gruenbeck_cloud.coordinator import GruenbeckCloudCoordinator
from custom_components.gruenbeck_cloud.number import NUMBERS, GruenbeckCloudNumberEntity
from custom_components.gruenbeck_cloud.select import SELECTS, GruenbeckCloudSelectEntity
from custom_components.gruenbeck_cloud.switch import (
    SWITCHES,
    GruenbeckCloudSwitchEntity,
)
from custom_components.gruenbeck_cloud.text import TEXTS, GruenbeckCloudTextEntity
from custom_components.gruenbeck_cloud.time import TIMES, GruenbeckCloudTimeEntity
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError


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
    coordinator = SimpleNamespace(api=api, data=device)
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
    entity = SimpleNamespace(
        coordinator=write_context.coordinator,
        entity_description=description,
        options=getattr(description, "options", None),
        async_write_ha_state=Mock(),
    )
    write_context.request.return_value = write_context.response | {alias: expected}
    await getattr(entity_class, method)(entity, value)
    write_context.request.assert_awaited_once()
    payload = write_context.request.await_args.kwargs["json_data"]
    assert payload == {alias: expected}
    assert type(payload[alias]) is type(expected)
    entity.async_write_ha_state.assert_called_once()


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
