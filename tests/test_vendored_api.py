"""Adapt selected upstream 1.3.3 regressions to an offline mocked transport."""
from datetime import date, datetime
import json
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.gruenbeck_cloud import api
from custom_components.gruenbeck_cloud.api.const import DEVICE_SERIES
from custom_components.gruenbeck_cloud.api.models import Device


def test_vendored_package_identity() -> None:
    """The local classes must not resolve to the external package."""
    assert api.__version__ == "1.3.3"
    assert api.PyGruenbeckCloud.__module__ == f"{api.__name__}.pygruenbeck_cloud"
    assert Device.__module__ == f"{api.__name__}.models"


@pytest.mark.asyncio
async def test_vendored_login() -> None:
    """Adapt upstream test_login using synthetic responses and no HTTP server."""
    client = api.PyGruenbeckCloud("test-user", "test-password")
    settings = {
        "csrf": "test-csrf",
        "transId": "test-transaction",
        "hosts": {"policy": "test-policy", "tenant": "/test-tenant"},
    }
    token = {
        "access_token": "test-access",
        "refresh_token": "test-refresh",
        "not_before": 1767225600,
        "expires_on": 1767243600,
        "expires_in": 18000,
    }
    request = AsyncMock(
        side_effect=[
            f"var SETTINGS = {json.dumps(settings)};",
            {"status": "200"},
            'code%3dtest-code">here',
            token,
        ]
    )
    with (
        patch.object(client, "_http_request", request),
        patch.object(
            client,
            "_get_code_challenge",
            AsyncMock(return_value=["test-verifier", "test-challenge"]),
        ),
    ):
        assert await client.login()
    assert request.await_count == 4
    calls = request.await_args_list
    assert calls[0].kwargs["url"].query["code_challenge"] == "test-challenge"
    assert calls[1].kwargs["data"]["signInName"] == "test-user"
    assert calls[1].kwargs["data"]["password"] == "test-password"
    assert calls[3].kwargs["data"]["code"] == "test-code"
    assert calls[3].kwargs["data"]["code_verifier"] == "test-verifier"
    assert client._auth_token is not None
    assert client._auth_token.access_token == "test-access"
    assert client._auth_token.refresh_token == "test-refresh"
    assert client._auth_token.expires_in == 18000
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("series", "details", "is_se"),
    [
        (
            DEVICE_SERIES["SOFTLIQSD"],
            {
                "nextRegeneration": "2026-01-03T02:00:00",
                "startup": "2025-01-02",
                "hardwareVersion": "test-hw",
                "mode": 1,
                "softwareVersion": "test-sw",
            },
            False,
        ),
        (
            DEVICE_SERIES["SOFTLIQSE"],
            {
                "regMo1": "2026-01-03T02:00:00",
                "startUp": "2025.01.02",
                "hwVersionCl": "test-hw",
                "regMode": 1,
                "swVersion": "test-sw",
            },
            True,
        ),
    ],
)
async def test_vendored_device_and_parameters(
    series: str, details: dict[str, object], is_se: bool
) -> None:
    """Adapt upstream discovery, SD/SE details and parameter assertions."""
    client = api.PyGruenbeckCloud("test-user", "test-password")
    discovery = {
        "type": 121,
        "hasError": False,
        "id": "test-device",
        "series": series,
        "serialNumber": "test-serial",
        "name": "Test device",
        "register": True,
    }
    request = AsyncMock(
        side_effect=[
            [discovery],
            {**discovery, **details},
            {"pdlstauto": True, "prawhard": 20, "psetsoft": 7},
        ]
    )
    with (
        patch.object(client, "_http_request", request),
        patch.object(
            client, "_get_web_access_token", AsyncMock(return_value="test-token")
        ),
    ):
        assert await client.set_device_from_id("test-device")
        device = await client.get_device_infos_parameters()
    assert request.await_count == 3
    assert isinstance(device, Device)
    assert device.id == "test-device"
    assert device.serial_number == "test-serial"
    assert device.series == series
    assert device.name == "Test device"
    assert device.register is True
    assert device.is_softliq_se() is is_se
    assert device.startup == date(2025, 1, 2)
    assert device.next_regeneration == datetime.fromisoformat("2026-01-03T02:00:00")
    assert device.hardware_version == "test-hw"
    assert device.software_version == "test-sw"
    assert device.mode == 1
    assert device.parameters.dlst is True
    assert device.parameters.raw_water_hardness == 20
    assert device.parameters.soft_water_hardness == 7
    await client.close()
