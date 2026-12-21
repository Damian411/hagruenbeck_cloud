"""Decode additional device measurements and current-poll observations."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
import math
from typing import Any

_HTTP_REFRESH_FIELDS = frozenset(
    {
        "mhardsoftw",
        "mflowmax",
        "mendreg1",
        "mendreg2",
        "mcountwater2",
        "mflowmax1reg2",
        "mflowmax2reg1",
        "mlifeadsorb",
        "hwaterusage0",
        "hlime0",
        "hsaltusage0",
        "maverage",
        "mstddev",
        "minspect",
        "mcountregservice",
        "mregpercent1",
    }
)


_DAILY_REFRESH_KEYS = ("hwaterusage0", "hlime0", "hsaltusage0")
_SLOW_REFRESH_KEYS = ("maverage", "mstddev", "minspect")


def _raw_number(value: object) -> int | float | None:
    """Keep finite numeric raw values without inferring their meaning."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _nonnegative_number(value: object) -> int | float | None:
    """Accept real finite measurements, not flags or numeric strings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return value


def _nonnegative_integer(value: object) -> int | None:
    """Accept only nonnegative integer codes or parameters, not flags."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _trigger_code(value: object) -> str | None:
    """Keep decimal trigger codes without assigning a trigger meaning."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return value
    if (number := _nonnegative_integer(value)) is not None:
        return str(number)
    return None


def _clock_time(value: object) -> str | None:
    """Accept a clock time, not an inferred date or timestamp."""
    if isinstance(value, str):
        try:
            return datetime.strptime(value, "%H:%M").strftime("%H:%M")
        except ValueError:
            pass
    return None


def _boolean(value: object) -> bool | None:
    """Keep the original Boolean meaning without treating it as a number."""
    return value if isinstance(value, bool) else None


def _installed_on(value: object) -> date | None:
    """Decode an installation date without guessing a commissioning date."""
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            pass
    return None


def numeric_realtime(data: dict[str, Any]) -> dict[str, Any]:
    """Do not let Boolean variants of numeric fields enter the library model."""
    return {
        key: None
        if key in ("msaltrange", "mstep1", "mstep2") and isinstance(value, bool)
        else value
        for key, value in data.items()
    }


@dataclass(frozen=True)
class ExtraMeasurements:
    """Additional typed values; Boolean flags have no assumed alarm meaning."""

    lime_retained: int | float | None = None
    salt_range_flag: bool | None = None
    step1_flag: bool | None = None
    step2_flag: bool | None = None
    installed_on: date | None = None
    regeneration_percentage_2: int | float | None = None
    regeneration_trigger_code: str | None = None
    device_status_code: int | None = None
    calculated_regeneration_time: str | None = None
    inspection_parameter: int | None = None
    hygiene_interval_parameter: int | None = None
    refresh_hwaterusage0: int | float | None = None
    refresh_hlime0: int | float | None = None
    refresh_hsaltusage0: int | float | None = None
    refresh_maverage: int | float | None = None
    refresh_mstddev: int | float | None = None
    refresh_minspect: int | float | None = None
    refresh_mcountregservice: int | float | None = None
    refresh_mregpercent1: int | float | None = None

    detail_unchanged_fields: frozenset[str] = frozenset()
    refresh_sample_date: date | None = None
    refresh_unchanged_fields: frozenset[str] = frozenset()

    def with_refresh_raw(
        self, data: object, *, sample_date: date | None = None
    ) -> ExtraMeasurements:
        """Retain omitted slow readings and same-day totals without reporting them."""
        values = data if isinstance(data, dict) else {}
        unchanged: dict[str, int | float | None] = {}
        if sample_date is not None and isinstance(data, dict):
            for key in _SLOW_REFRESH_KEYS + _DAILY_REFRESH_KEYS:
                if key not in values and (
                    key in _SLOW_REFRESH_KEYS or sample_date == self.refresh_sample_date
                ):
                    name = f"refresh_{key}"
                    unchanged[name] = getattr(self, name)
        decoded = replace(
            self,
            refresh_hwaterusage0=_nonnegative_number(values.get("hwaterusage0")),
            refresh_hlime0=_nonnegative_number(values.get("hlime0")),
            refresh_hsaltusage0=_nonnegative_number(values.get("hsaltusage0")),
            refresh_maverage=_raw_number(values.get("maverage")),
            refresh_mstddev=_raw_number(values.get("mstddev")),
            refresh_minspect=_raw_number(values.get("minspect")),
            refresh_mcountregservice=_raw_number(values.get("mcountregservice")),
            refresh_mregpercent1=_raw_number(values.get("mregpercent1")),
            refresh_sample_date=sample_date,
            refresh_unchanged_fields=frozenset(unchanged),
        )
        return replace(
            decoded,
            refresh_hwaterusage0=unchanged.get(
                "refresh_hwaterusage0", decoded.refresh_hwaterusage0
            ),
            refresh_hlime0=unchanged.get("refresh_hlime0", decoded.refresh_hlime0),
            refresh_hsaltusage0=unchanged.get(
                "refresh_hsaltusage0", decoded.refresh_hsaltusage0
            ),
            refresh_maverage=unchanged.get(
                "refresh_maverage", decoded.refresh_maverage
            ),
            refresh_mstddev=unchanged.get("refresh_mstddev", decoded.refresh_mstddev),
            refresh_minspect=unchanged.get(
                "refresh_minspect", decoded.refresh_minspect
            ),
        )

    def with_details(self, data: dict[str, Any]) -> ExtraMeasurements:
        """Merge detail fields and record which values were not observed."""
        return replace(
            self,
            installed_on=_installed_on(data["installedOn"])
            if "installedOn" in data
            else self.installed_on,
            device_status_code=_nonnegative_integer(data["estatus"])
            if "estatus" in data
            else self.device_status_code,
            calculated_regeneration_time=_clock_time(data["calcRegMo1"])
            if "calcRegMo1" in data
            else self.calculated_regeneration_time,
            detail_unchanged_fields=frozenset(
                name
                for key, name in (
                    ("installedOn", "installed_on"),
                    ("estatus", "device_status_code"),
                    ("calcRegMo1", "calculated_regeneration_time"),
                )
                if key not in data
            ),
        )

    def with_parameters(
        self, data: dict[str, Any], *, partial: bool = False
    ) -> ExtraMeasurements:
        """Replace a parameter read or merge a confirmed write response."""
        return replace(
            self,
            inspection_parameter=_nonnegative_integer(data.get("pinspect"))
            if not partial or "pinspect" in data
            else self.inspection_parameter,
            hygiene_interval_parameter=_nonnegative_integer(data.get("phdist"))
            if not partial or "phdist" in data
            else self.hygiene_interval_parameter,
        )

    def with_realtime(self, data: object, *, partial: bool) -> ExtraMeasurements:
        """Replace a complete sample or merge an existing realtime delta."""
        values = data if isinstance(data, dict) else {}
        return replace(
            self,
            lime_retained=_nonnegative_number(values.get("mlime"))
            if not partial or "mlime" in values
            else self.lime_retained,
            salt_range_flag=_boolean(values.get("msaltrange"))
            if not partial or "msaltrange" in values
            else self.salt_range_flag,
            step1_flag=_boolean(values.get("mstep1"))
            if not partial or "mstep1" in values
            else self.step1_flag,
            step2_flag=_boolean(values.get("mstep2"))
            if not partial or "mstep2" in values
            else self.step2_flag,
            regeneration_percentage_2=_nonnegative_number(values.get("mregpercent2"))
            if not partial or "mregpercent2" in values
            else self.regeneration_percentage_2,
            regeneration_trigger_code=_trigger_code(values.get("iregtrig"))
            if not partial or "iregtrig" in values
            else self.regeneration_trigger_code,
        )


def capture_refresh_fields(sample: dict[str, Any], data: dict[str, Any]) -> None:
    """Collect only allowlisted fields observed in the active poll."""
    for key in _HTTP_REFRESH_FIELDS.intersection(data):
        value = data[key]
        sample[key] = value if isinstance(value, (int, float, str)) else None
