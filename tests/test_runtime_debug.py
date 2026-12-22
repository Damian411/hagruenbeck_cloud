"""Test runtime diagnostics without changing the existing polling logic."""
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import logging
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.gruenbeck_cloud import api, coordinator as cloud, runtime_debug
from custom_components.gruenbeck_cloud.api.models import DailyUsageEntry


def test_system_snapshot_reports_local_api(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report the vendored version rather than an external package requirement."""
    requirements = ["dataclasses-json==0.6.7", "marshmallow==3.26.2"]
    monkeypatch.setattr(
        runtime_debug,
        "async_get_loaded_integration",
        Mock(return_value=Mock(version="test", requirements=requirements)),
    )
    hass = Mock(config=Mock(time_zone="Europe/Berlin"))
    device = Mock(series="softliQ.SE", type=121)
    snapshot = runtime_debug.system_snapshot(hass, device)
    assert snapshot["library_source"] == "vendored"
    assert snapshot["library_version"] == api.__version__
    assert snapshot["library_requirements"] == requirements
    assert snapshot["library_requirements"] is not requirements


def test_snapshot_is_lazy_and_failure_is_isolated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Do no diagnostic work at INFO and swallow diagnostic-only failures."""
    build = Mock(side_effect=RuntimeError("secret-exception"))
    with caplog.at_level(logging.INFO, logger=runtime_debug.__name__):
        assert not runtime_debug.debug_snapshot("test", build)
    build.assert_not_called()
    with caplog.at_level(logging.DEBUG, logger=runtime_debug.__name__):
        assert not runtime_debug.debug_snapshot("test", build)
    build.assert_called_once()
    assert not caplog.records


def test_model_snapshot_aliases_and_redaction() -> None:
    """Expose model aliases while protecting sensitive values, including numbers."""

    @dataclass
    class Sample:
        """Synthetic model with the same dataclasses-json alias metadata."""

        flow: float = field(
            default=0.0,
            metadata={"dataclasses_json": {"letter_case": lambda _: "mflow1"}},
        )
        phone_number: int = 1234567
        contact: str = "secret-contact"

    assert runtime_debug.model_snapshot(Sample()) == {
        "flow": {"api_field": "mflow1", "value": 0.0},
        "phone_number": {"api_field": "phone_number", "value": "<redacted>"},
        "contact": {"api_field": "contact", "value": "<redacted>"},
    }


def test_history_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinguish a missing day from a real zero in the cloud history."""
    monkeypatch.setattr(
        runtime_debug.dt_util,
        "now",
        lambda: datetime(2026, 12, 11, 12, tzinfo=UTC),
    )
    entries = [DailyUsageEntry(value=0, date=date(2026, 12, 10))]
    result = runtime_debug.history_snapshot(entries)
    assert result["latest_date"] == "2026-12-10"
    assert result["today_present"] is False
    assert result["today_value"] is None
    assert result["yesterday_present"] is True
    assert result["yesterday_value"] == 0
    assert runtime_debug.history_snapshot(None)["entries"] is None
    assert runtime_debug.history_snapshot([])["entries"] == 0


def test_alarm_snapshot() -> None:
    """Explain resolved historical warnings and actual active code decisions."""
    resolved = Mock(error_code=26, is_resolved=True, type="warning")
    active = Mock(error_code=26, is_resolved=False, type="warning")
    device = Mock(errors=[resolved], has_error=False)
    result = runtime_debug.alarm_snapshot(device, [], 0, True)
    assert result["resolved"] == 1
    assert result["has_warning"] is False
    assert result["salt_supply_low"] is False
    assert result["seeded_on_startup"] is True
    device.errors = [resolved, active]
    result = runtime_debug.alarm_snapshot(device, [active], 1, False)
    assert result["active_codes"] == [26]
    assert result["has_warning"] is True
    assert result["salt_supply_low"] is True
    assert result["new_events"] == 1
    device.errors = None
    assert runtime_debug.alarm_snapshot(device, [], 0, False)["resolved"] is None


def test_sensor_snapshot() -> None:
    """Preserve declared unit, zero and missing values; isolate failing candidates."""
    device = Mock()
    description = Mock(
        key="volume",
        exists_fn=Mock(return_value=True),
        value_fn=Mock(return_value=0),
        native_unit_of_measurement="L",
        entity_registry_enabled_default=True,
        device_class="water",
        state_class="total_increasing",
    )
    missing = Mock(key="missing", exists_fn=Mock(return_value=True))
    missing.value_fn.return_value = None
    broken = Mock(key="broken", exists_fn=Mock(return_value=True))
    broken.value_fn.side_effect = ValueError("secret-value")
    absent = Mock(key="absent", exists_fn=Mock(return_value=False))
    values = runtime_debug.sensor_snapshot(
        device, [description, missing, broken, absent]
    )
    assert values[0]["native_value"] == 0
    assert values[0]["unit"] == "L"
    assert values[1]["value_status"] == "missing"
    assert values[2]["value_status"] == "evaluation_failed"
    assert values[3]["exists_for_device"] is False
    absent.value_fn.assert_not_called()
    assert "secret-value" not in str(values)


@pytest.mark.asyncio
@pytest.mark.parametrize("debug_level", [logging.DEBUG, logging.INFO])
@pytest.mark.parametrize("http_only", [True, False])
async def test_poll_plan_does_not_change_api_calls(
    debug_level: int, http_only: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """Exercise the coordinator's existing poll branch with diagnostics on and off."""
    device = Mock()
    api = Mock(
        device=device,
        connected=True,
        get_device_infos=AsyncMock(return_value=device),
        get_device_infos_parameters=AsyncMock(return_value=device),
        enter_sd=AsyncMock(),
        refresh_sd=AsyncMock(),
    )
    coordinator = Mock(
        _http_realtime_session=Mock(refresh=AsyncMock(return_value=True)),
        api=api,
        http_only=http_only,
        _poll_interval=timedelta(minutes=15),
        _next_parameter_refresh=0.0,
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
        _read_http_update=AsyncMock(),
        _apply_http_update=Mock(),
        _refresh_websocket_realtime=AsyncMock(return_value=True),
        _refresh_measurement_history=AsyncMock(),
    )
    with caplog.at_level(debug_level, logger=runtime_debug.__name__):
        result = await cloud.GruenbeckCloudCoordinator._async_poll_data(coordinator)
    assert result is device
    api.get_device_infos.assert_awaited_once()
    api.get_device_infos_parameters.assert_awaited_once()
    coordinator._refresh_measurement_history.assert_awaited_once()
    if http_only:
        coordinator._http_realtime_session.refresh.assert_awaited_once()
        read_update = coordinator._http_realtime_session.refresh.await_args.args[0]
        update = await read_update()
        apply_update = coordinator._http_realtime_session.refresh.await_args.args[1]
        apply_update(update)
        coordinator._read_http_update.assert_awaited_once_with(device)
        coordinator._apply_http_update.assert_called_once_with(device, update)
        coordinator._refresh_websocket_realtime.assert_not_awaited()
        api.enter_sd.assert_not_awaited()
        api.refresh_sd.assert_not_awaited()
    else:
        coordinator._http_realtime_session.refresh.assert_not_awaited()
        coordinator._read_http_update.assert_not_awaited()
        coordinator._apply_http_update.assert_not_called()
        coordinator._refresh_websocket_realtime.assert_awaited_once_with(device)
    assert ("Runtime diagnostics [poll plan]" in caplog.text) == (
        debug_level == logging.DEBUG
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("debug_level", [logging.DEBUG, logging.INFO])
async def test_history_request_diagnostics(
    debug_level: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Preserve both history requests and report stable method labels at DEBUG."""
    api = Mock(
        get_device_water_measurements=AsyncMock(),
        get_device_salt_measurements=AsyncMock(),
    )
    coordinator = Mock(
        api=api,
        http_only=False,
        _poll_interval=timedelta(minutes=15),
        _next_history_refresh={"water": 0.0, "salt": 0.0},
        _history_date=None,
    )
    today = date(2026, 12, 11)
    with caplog.at_level(debug_level, logger=runtime_debug.__name__):
        await cloud.GruenbeckCloudCoordinator._refresh_measurement_history(
            coordinator, 100.0, today
        )
    api.get_device_water_measurements.assert_awaited_once_with()
    api.get_device_salt_measurements.assert_awaited_once_with()
    assert coordinator._history_date == today
    assert coordinator._next_history_refresh == {"water": 3700.0, "salt": 3700.0}
    for method in ("get_device_water_measurements", "get_device_salt_measurements"):
        message = f"Runtime diagnostics [history request]: {{'method': '{method}'}}"
        assert (message in caplog.text) == (debug_level == logging.DEBUG)
