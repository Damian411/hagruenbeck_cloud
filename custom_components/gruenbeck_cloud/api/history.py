"""Decode combined cloud history without deriving or estimating totals."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal

from .exceptions import ResponseError

HistoryKind = Literal["water", "salt", "lime"]


class HistoryPayloadError(ResponseError):
    """The combined endpoint returned an incompatible history structure."""


@dataclass(frozen=True)
class HistoryEntry:
    """One cloud-reported period, using litres for water and grams for mass."""

    date: date
    water: int
    salt: int
    lime: int


@dataclass(frozen=True)
class HistoryValues:
    """Combined history, with periods sorted from newest to oldest."""

    days: tuple[HistoryEntry, ...]
    months: tuple[HistoryEntry, ...]
    years: tuple[HistoryEntry, ...]

    @classmethod
    def from_payload(cls, payload: object) -> HistoryValues:
        """Validate all buckets before publishing any measurements."""
        if not isinstance(payload, dict) or not isinstance(
            values := payload.get("values"), dict
        ):
            raise HistoryPayloadError("Invalid combined history")

        return cls(
            days=_decode_period(values.get("days"), "days"),
            months=_decode_period(values.get("months"), "months"),
            years=_decode_period(values.get("years"), "years"),
        )

    def attributes(self, kind: HistoryKind) -> dict[str, list[dict[str, str | int]]]:
        """Expose bounded, directly reported history for one measurement."""

        def entries(
            period: tuple[HistoryEntry, ...], limit: int
        ) -> list[dict[str, str | int]]:
            """Serialize the most recent reported periods."""
            return [
                {"date": entry.date.isoformat(), "value": getattr(entry, kind)}
                for entry in period[:limit]
            ]

        return {
            "daily_usage": entries(self.days, 7),
            "monthly_usage": entries(self.months, 12),
            "yearly_usage": entries(self.years, 12),
        }


def _decode_period(
    payload: object, period: Literal["days", "months", "years"]
) -> tuple[HistoryEntry, ...]:
    """Decode timestamp keys and nonnegative integer values, including zero."""
    if not isinstance(payload, dict):
        raise HistoryPayloadError("Invalid combined history period")

    entries: dict[date, HistoryEntry] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise HistoryPayloadError("Invalid combined history entry")
        try:
            stamp = datetime.fromisoformat(key)
        except ValueError:
            raise HistoryPayloadError("Invalid combined history date") from None
        day = stamp.date()
        if (
            stamp.time() != time.min
            or (period != "days" and day.day != 1)
            or (period == "years" and day.month != 1)
            or day in entries
        ):
            raise HistoryPayloadError("Invalid combined history date")
        entries[day] = HistoryEntry(
            day,
            _measurement(value.get("waterUsage")),
            _measurement(value.get("saltUsage")),
            _measurement(value.get("limeRetained")),
        )

    return tuple(entries[day] for day in sorted(entries, reverse=True))


def _measurement(value: object) -> int:
    """Reject missing, negative, Boolean and non-integer measurements."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise HistoryPayloadError("Invalid combined history measurement")
    return value
