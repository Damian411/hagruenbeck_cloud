"""Exercise the local device and parameter API with synthetic cloud responses."""
import base64
from copy import deepcopy
from datetime import date, time
import json
from unittest.mock import AsyncMock

from marshmallow import ValidationError
import pytest
from yarl import URL

from custom_components.gruenbeck_cloud.api import PyGruenbeckCloud
from custom_components.gruenbeck_cloud.api.const import (
    API_HOST,
    API_SCHEME,
    API_VERSION,
    DEVICE_SERIES,
    PARAM_NAME_PASSWORD,
    PARAM_NAME_USERNAME,
    USER_AGENT_APP,
)
from custom_components.gruenbeck_cloud.api.exceptions import (
    ClientStateError,
    ParameterWriteError,
    ResponseError,
)
from custom_components.gruenbeck_cloud.api.models import (
    DailyUsageEntry,
    Device,
    DeviceParameters,
)
from custom_components.gruenbeck_cloud.api_debug import diagnostic_record


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> PyGruenbeckCloud:
    """Use a client with synthetic authentication and no live transport."""
    client = PyGruenbeckCloud("test-user", "test-password")
    monkeypatch.setattr(
        client, "_get_web_access_token", AsyncMock(return_value="test-token")
    )
    monkeypatch.setattr(
        client,
        "_http_request",
        AsyncMock(side_effect=AssertionError("Unexpected HTTP")),
    )
    return client


def _discovery(series: str) -> dict[str, object]:
    """Return a synthetic device discovery record."""
    return {
        "type": 121,
        "hasError": False,
        "id": f"test-{series}",
        "series": series,
        "serialNumber": "test-serial",
        "name": "Test device",
        "register": True,
    }


def _device() -> Device:
    """Return a selected device with known baseline parameters."""
    return Device(
        type=121,
        has_error=False,
        id="test-device",
        series="softliQ.SE",
        serial_number="test-serial",
        name="Test device",
        register=True,
        parameters=DeviceParameters(raw_water_hardness=20, soft_water_hardness=7),
    )


@pytest.mark.asyncio
async def test_discovery_series_filter(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Select only supported families from a mixed account."""
    payload = [_discovery(series) for series in DEVICE_SERIES.values()]
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(client, "_http_request", request)
    devices = await client.get_devices()
    assert {device.series for device in devices} == {
        DEVICE_SERIES["SOFTLIQSC"],
        DEVICE_SERIES["SOFTLIQSD"],
        DEVICE_SERIES["SOFTLIQSE"],
        DEVICE_SERIES["SOFTLIQLB"],
    }
    request.assert_awaited_once()
    assert request.await_args is not None
    assert request.await_args.kwargs["url"].path == "/api/devices"
    assert request.await_args.kwargs["headers"]["Authorization"] == "Bearer test-token"


@pytest.mark.asyncio
async def test_discovery_series_variants(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skip invalid entries and preserve original series values and order."""
    expected = ["softliQ.ME", "SoftliQ:SE", " softliQ.D "]
    payload: list[dict[str, object] | None] = [
        _discovery(expected[0]),
        None,
        {},
        {"series": None},
        {"series": 42},
        {"series": []},
        _discovery(""),
        _discovery("protectliQ"),
        _discovery("other-soft"),
        _discovery("softliQ.unknown"),
        _discovery(expected[1]),
        _discovery(expected[2]),
    ]
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(client, "_http_request", request)

    devices = await client.get_devices()

    assert [device.series for device in devices] == expected
    request.assert_awaited_once()


@pytest.mark.asyncio
async def test_discovery_missing_device(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the existing selection when no returned device matches the ID."""
    device = _device()
    await client.set_device(device, init=False)
    request = AsyncMock(return_value=[])
    monkeypatch.setattr(client, "_http_request", request)
    assert await client.set_device_from_id("not-found") is False
    assert client.device is device
    request.assert_awaited_once()


@pytest.mark.asyncio
async def test_discovery_invalid_type(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject non-list discovery payloads."""
    monkeypatch.setattr(client, "_http_request", AsyncMock(return_value={}))
    with pytest.raises(ResponseError):
        await client.get_devices()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [[], {"id": "wrong-device"}])
async def test_device_details_invalid_response(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, body: object
) -> None:
    """Do not replace the selected device on an invalid detail response."""
    device = _device()
    await client.set_device(device, init=False)
    monkeypatch.setattr(client, "_http_request", AsyncMock(return_value=body))
    with pytest.raises(ResponseError):
        await client.get_device_infos()
    assert client.device is device


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        "get_device_infos",
        "get_device_infos_parameters",
        "get_device_water_measurements",
        "get_device_salt_measurements",
        "regenerate",
        "activate_boost_mode",
        "enter_sd",
        "refresh_sd",
        "leave_sd",
    ],
)
async def test_requires_device_selection(client: PyGruenbeckCloud, method: str) -> None:
    """Fail before calling the transport when no device is selected."""
    with pytest.raises(ClientStateError):
        await getattr(client, method)()


@pytest.mark.asyncio
async def test_parameter_write_changed_values_only(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Serialize changed aliases and coerce the existing integer parameter type."""
    device = _device()
    await client.set_device(device, init=False)
    original = device.parameters
    request = AsyncMock(return_value={"prawhard": 20, "psetsoft": 8})
    monkeypatch.setattr(client, "_http_request", request)
    result = await client.update_device_infos_parameters(
        {"raw_water_hardness": 20, "soft_water_hardness": "8"}
    )
    assert result is device
    request.assert_awaited_once()
    assert request.await_args is not None
    kwargs = request.await_args.kwargs
    assert kwargs["method"] == "PATCH"
    assert kwargs["url"].path == "/api/devices/test-device/parameters"
    assert kwargs["json_data"] == {"psetsoft": 8}
    assert set(kwargs["expected_status_codes"]) == {200, 500}
    assert original.soft_water_hardness == 7
    assert device.parameters.soft_water_hardness == 8
    assert device.parameters.raw_water_hardness == 20


@pytest.mark.asyncio
async def test_parameter_write_no_change(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Avoid an unnecessary write for unchanged parameters."""
    device = _device()
    await client.set_device(device, init=False)
    request = AsyncMock()
    monkeypatch.setattr(client, "_http_request", request)
    result = await client.update_device_infos_parameters({"soft_water_hardness": 7})
    assert result is device
    request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value", "alias", "expected"),
    [
        ("buzzer", "false", "pbuzzer", False),
        ("buzzer", "0", "pbuzzer", False),
        ("buzzer", "off", "pbuzzer", False),
        ("buzzer", 0, "pbuzzer", False),
        ("buzzer", " TRUE ", "pbuzzer", True),
        ("buzzer", 1, "pbuzzer", True),
        ("soft_water_hardness", 8.0, "psetsoft", 8),
        ("soft_water_hardness", "8", "psetsoft", 8),
        ("regeneration_time_monday_1", "06:30", "pregmo1", "06:30"),
        ("regeneration_time_monday_1", time(6, 30), "pregmo1", "06:30"),
        ("installer_name", "Test installer", "pname", "Test installer"),
        ("soft_water_meter_pulse_rate", "0.25", "ppratesoftwater", 0.25),
        ("buzzer_from", "07:00", "pbuzzfrom", "07:00"),
    ],
)
async def test_parameter_write_normalizes_reported_optional_fields(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    value: object,
    alias: str,
    expected: object,
) -> None:
    """Use declared types even when the reported value is null."""
    await client.set_device(_device(), init=False)
    request = AsyncMock(side_effect=[{alias: None}, {alias: expected}])
    monkeypatch.setattr(client, "_http_request", request)
    await client.get_device_infos_parameters()
    request.reset_mock()
    await client.update_device_infos_parameters({key: value})
    request.assert_awaited_once()
    assert request.await_args is not None
    payload = request.await_args.kwargs["json_data"]
    assert payload == {alias: expected}
    assert type(payload[alias]) is type(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("unknown_parameter", 1),
        ("buzzer", "maybe"),
        ("buzzer", 2),
        ("buzzer", 0.0),
        ("soft_water_hardness", True),
        ("soft_water_hardness", 8.5),
        ("soft_water_hardness", "8.5"),
        ("soft_water_meter_pulse_rate", "nan"),
        ("soft_water_meter_pulse_rate", float("inf")),
        ("regeneration_time_monday_1", "25:00"),
        ("regeneration_time_monday_1", time(6, 30, 1)),
        ("mode", 99),
        ("led_ring_brightness", 101),
        ("maintenance_interval", 0),
        ("installer_name", 123),
        ("knx", True),
    ],
)
async def test_parameter_write_invalid_is_atomic(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    value: object,
) -> None:
    """Reject the entire payload before authentication or any HTTP request."""
    device = _device()
    await client.set_device(device, init=False)
    request = AsyncMock(
        return_value={
            "prawhard": 20,
            "psetsoft": 7,
            "pbuzzer": True,
            "pregmo1": None,
            "pmode": 2,
            "pname": None,
            "ppratesoftwater": 0.1,
            "pledbright": 50,
            "pmaintint": 30,
        }
    )
    monkeypatch.setattr(client, "_http_request", request)
    await client.get_device_infos_parameters()
    request.reset_mock()
    token = AsyncMock()
    monkeypatch.setattr(client, "_get_web_access_token", token)
    original = device.parameters
    with pytest.raises(ParameterWriteError):
        await client.update_device_infos_parameters(
            {"raw_water_hardness": 21, key: value}
        )
    request.assert_not_awaited()
    token.assert_not_awaited()
    assert device.parameters is original


@pytest.mark.asyncio
async def test_parameter_write_noop_and_clear_slot(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compare normalized values and clear an explicitly reported time slot."""
    await client.set_device(_device(), init=False)
    request = AsyncMock(
        side_effect=[
            {"pbuzzer": False, "pregmo1": "06:30"},
            {"pbuzzer": False, "pregmo1": None},
        ]
    )
    monkeypatch.setattr(client, "_http_request", request)
    await client.get_device_infos_parameters()
    request.reset_mock()
    await client.update_device_infos_parameters(
        {"buzzer": "false", "regeneration_time_monday_1": time(6, 30)}
    )
    request.assert_not_awaited()
    await client.update_device_infos_parameters({"regeneration_time_monday_1": "--:--"})
    request.assert_awaited_once()
    assert request.await_args is not None
    assert request.await_args.kwargs["json_data"] == {"pregmo1": None}
    request.reset_mock()
    await client.update_device_infos_parameters({"regeneration_time_monday_1": "--:--"})
    request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ([], ResponseError),
        ({"error": {"type": "test-rejected"}}, ParameterWriteError),
    ],
)
async def test_parameter_write_rejected(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    body: object,
    error: type[Exception],
) -> None:
    """Keep cached parameters unchanged when the cloud rejects a write."""
    device = _device()
    await client.set_device(device, init=False)
    original = device.parameters
    monkeypatch.setattr(client, "_http_request", AsyncMock(return_value=body))
    with pytest.raises(error):
        await client.update_device_infos_parameters({"soft_water_hardness": 8})
    assert device.parameters is original
    assert device.parameters.soft_water_hardness == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["water", "salt"])
@pytest.mark.parametrize("empty", [False, True])
async def test_history_decoding(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, kind: str, empty: bool
) -> None:
    """Replace only the selected history, preserving zero values and gaps."""
    device = _device()
    original_water = [DailyUsageEntry(value=11, date=date(2025, 12, 31))]
    original_salt = [DailyUsageEntry(value=22, date=date(2025, 12, 31))]
    device.water = original_water
    device.salt = original_salt
    await client.set_device(device, init=False)
    request = AsyncMock(
        return_value=[]
        if empty
        else [
            {"date": "2026-01-01", "value": 0},
            {"date": "2026-01-03", "value": 42},
        ]
    )
    monkeypatch.setattr(client, "_http_request", request)
    assert await getattr(client, f"get_device_{kind}_measurements")() is device
    entries = device.water if kind == "water" else device.salt
    assert entries is not None
    expected = [] if empty else [(date(2026, 1, 1), 0), (date(2026, 1, 3), 42)]
    assert [(entry.date, entry.value) for entry in entries] == expected
    if kind == "water":
        assert device.salt is original_salt
    else:
        assert device.water is original_water
    request.assert_awaited_once()
    assert request.await_args is not None
    path = request.await_args.kwargs["url"].path
    assert path == f"/api/devices/test-device/measurements/{kind}"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["water", "salt"])
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({}, ResponseError),
        ([{"date": "invalid-date", "value": 42}], ValidationError),
    ],
)
async def test_history_failure_preserves_cached_values(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    body: object,
    error: type[Exception],
) -> None:
    """Retain both cached histories when a single request cannot be decoded."""
    device = _device()
    original_water = [DailyUsageEntry(value=11, date=date(2025, 12, 31))]
    original_salt = [DailyUsageEntry(value=22, date=date(2025, 12, 31))]
    device.water = original_water
    device.salt = original_salt
    await client.set_device(device, init=False)
    request = AsyncMock(return_value=body)
    monkeypatch.setattr(client, "_http_request", request)

    with pytest.raises(error):
        await getattr(client, f"get_device_{kind}_measurements")()

    assert device.water is original_water
    assert device.salt is original_salt
    request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "body"),
    [
        ("get_device_infos_parameters", []),
        ("get_device_water_measurements", {}),
        ("get_device_salt_measurements", {}),
    ],
)
async def test_invalid_measurement_or_parameter_response(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, method: str, body: object
) -> None:
    """Do not accept an invalid outer response shape."""
    device = _device()
    await client.set_device(device, init=False)
    before = deepcopy(device.parameters)
    monkeypatch.setattr(client, "_http_request", AsyncMock(return_value=body))
    with pytest.raises(ResponseError):
        await getattr(client, method)()
    assert device.parameters == before
    assert device.water is None
    assert device.salt is None


@pytest.mark.asyncio
async def test_regeneration_request(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the regeneration command entirely at the mocked HTTP boundary."""
    device = _device()
    await client.set_device(device, init=False)
    request = AsyncMock(return_value={})
    monkeypatch.setattr(client, "_http_request", request)
    assert await client.regenerate() is device
    request.assert_awaited_once()
    assert request.await_args is not None
    kwargs = request.await_args.kwargs
    assert kwargs["method"] == "POST"
    assert kwargs["url"].path == "/api/devices/test-device/regenerate"
    assert kwargs["json_data"] == {}
    assert set(kwargs["expected_status_codes"]) == {200, 202}


@pytest.mark.asyncio
@pytest.mark.parametrize("series", ["softliQ.SE", "softliQ:ME", "softliQ.ME"])
async def test_boost_request(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, series: str
) -> None:
    """Send exactly one boost command without changing cached device state."""
    device = _device()
    device.series = series
    await client.set_device(device, init=False)
    before = deepcopy(device)
    request = AsyncMock(return_value={})
    monkeypatch.setattr(client, "_http_request", request)
    assert await client.activate_boost_mode() is device
    request.assert_awaited_once()
    assert device == before


@pytest.mark.asyncio
@pytest.mark.parametrize("series", ["softliQ.C", "softliQ.D", "softliQ.LB"])
async def test_boost_rejects_unconfirmed_series(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, series: str
) -> None:
    """Reject unsupported series before authentication or cloud I/O."""
    device = _device()
    device.series = series
    await client.set_device(device, init=False)
    token = AsyncMock()
    request = AsyncMock()
    monkeypatch.setattr(client, "_get_web_access_token", token)
    monkeypatch.setattr(client, "_http_request", request)
    with pytest.raises(ClientStateError, match="only supported"):
        await client.activate_boost_mode()
    token.assert_not_awaited()
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_diagnostics_redact_serial_and_authentication(
    client: PyGruenbeckCloud,
) -> None:
    """Protect recognized credentials and device identifiers without mutating cache."""
    await client.set_device(_device(), init=False)
    record = diagnostic_record(
        URL.build(scheme=API_SCHEME, host=API_HOST, path="/api/devices/test-serial/"),
        "PATCH",
        200,
        {PARAM_NAME_USERNAME: "test-user", PARAM_NAME_PASSWORD: "test-password"},
        {"serialNumber": "test-serial", "value": 0},
    )
    assert record is not None
    client._response_log.append(record)
    before = deepcopy(client._response_log)
    exported = (await client.get_diagnostics())[0]
    assert "req_headers" not in exported
    assert "req_data" not in exported
    assert exported["req_json_data"] == {
        PARAM_NAME_USERNAME: "<redacted>",
        PARAM_NAME_PASSWORD: "<redacted>",
    }
    assert "test-serial" not in exported["url"]
    assert json.loads(base64.b64decode(exported["response"])) == {
        "serialNumber": "<redacted>",
        "value": 0,
    }
    assert client._response_log == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "path", "method", "response", "statuses", "form", "payload"),
    [
        ("get_devices", "/api/devices", "GET", [], [200], {}, None),
        (
            "get_device_infos",
            "/api/devices/test-device/",
            "GET",
            {"id": "test-device"},
            [200],
            {},
            None,
        ),
        (
            "get_device_infos_parameters",
            "/api/devices/test-device/parameters",
            "GET",
            {},
            [200],
            {},
            None,
        ),
        (
            "get_device_water_measurements",
            "/api/devices/test-device/measurements/water",
            "GET",
            [],
            [200],
            {},
            None,
        ),
        (
            "get_device_salt_measurements",
            "/api/devices/test-device/measurements/salt",
            "GET",
            [],
            [200],
            {},
            None,
        ),
        (
            "regenerate",
            "/api/devices/test-device/regenerate",
            "POST",
            {},
            [202, 200],
            None,
            {},
        ),
        (
            "activate_boost_mode",
            "/api/devices/test-device/activate-boost-mode",
            "POST",
            {},
            [202, 200],
            None,
            {},
        ),
        (
            "enter_sd",
            "/api/devices/test-device/realtime/enter",
            "POST",
            "",
            [202, 200],
            None,
            None,
        ),
        (
            "refresh_sd",
            "/api/devices/test-device/realtime/refresh",
            "POST",
            "",
            [202, 200],
            None,
            None,
        ),
        (
            "leave_sd",
            "/api/devices/test-device/realtime/leave",
            "POST",
            "",
            [202, 200],
            None,
            None,
        ),
    ],
)
async def test_device_http_contract(
    client: PyGruenbeckCloud,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    path: str,
    method: str,
    response: object,
    statuses: list[int],
    form: dict[str, str] | None,
    payload: dict[str, object] | None,
) -> None:
    """Ensure every read/control operation emits exactly its existing request."""
    await client.set_device(_device(), init=False)
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(client, "_http_request", request)

    await getattr(client, operation)()

    request.assert_awaited_once()
    assert request.await_args is not None
    args = request.await_args.kwargs
    assert args["url"] == URL.build(
        scheme=API_SCHEME, host=API_HOST, path=path, query={"api-version": API_VERSION}
    )
    assert args["method"] == method
    assert (args.get("expected_status_codes") or [200]) == statuses
    assert args.get("data") == form
    assert args.get("json_data") == payload
    assert not args["use_cookies"]
    assert not args.get("allow_redirects", False)
    headers = {
        "Host": API_HOST,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": USER_AGENT_APP,
        "Accept-Language": "de-de",
        "Authorization": "Bearer test-token",
    }
    if method == "GET":
        headers["cache-control"] = "no-cache"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    assert args["headers"] == headers


@pytest.mark.asyncio
async def test_history_values_diagnostic_read(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read exactly one endpoint without changing the existing device model."""
    device = _device()
    await client.set_device(device, init=False)
    before = deepcopy(device)
    payload = {"values": {"days": {"2026-12-22": {"waterUsage": 42}}}}
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(client, "_http_request", request)
    assert await client.get_device_history_values() is payload
    request.assert_awaited_once()
    assert request.await_args is not None
    assert request.await_args.kwargs["url"].path == (
        "/api/devices/test-device/measurements/history-values"
    )
    assert request.await_args.kwargs["method"] == "GET"
    assert client.device is device
    assert device == before


@pytest.mark.asyncio
async def test_history_values_requires_selected_device(
    client: PyGruenbeckCloud,
) -> None:
    """Do not perform device discovery or a request when no device is selected."""
    with pytest.raises(ClientStateError):
        await client.get_device_history_values()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint", ["", "parameters", "measurements/water", "measurements/salt"]
)
async def test_device_diagnostic_read(
    client: PyGruenbeckCloud, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    """Read the selected endpoint once, leaving the device cache untouched."""
    device = _device()
    await client.set_device(device, init=False)
    before = deepcopy(device)
    payload = {"water": [{"date": "2026-12-22", "value": 20}]}
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(client, "_http_request", request)
    assert await client.read_device_diagnostic(endpoint) is payload
    request.assert_awaited_once()
    assert request.await_args is not None
    assert request.await_args.kwargs["url"].path == (
        f"/api/devices/test-device/{endpoint}"
    )
    assert request.await_args.kwargs["method"] == "GET"
    assert client.device is device
    assert device == before


@pytest.mark.asyncio
async def test_device_diagnostic_rejects_unknown_endpoint(
    client: PyGruenbeckCloud,
) -> None:
    """Reject arbitrary paths before issuing an authenticated request."""
    await client.set_device(_device(), init=False)
    with pytest.raises(ClientStateError, match="Unsupported diagnostic endpoint"):
        await client.read_device_diagnostic("unknown")
