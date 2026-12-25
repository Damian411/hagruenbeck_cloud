"""Check regeneration trigger labels without changing diagnostic states."""

import json
from pathlib import Path

from custom_components.gruenbeck_cloud.api.measurements import ExtraMeasurements


def test_trigger_labels() -> None:
    """Keep the default and localized labels aligned."""
    root = Path(__file__).resolve().parents[1] / "custom_components" / "gruenbeck_cloud"
    for filename in ("strings.json", "translations/en.json", "translations/de.json"):
        data = json.loads((root / filename).read_text(encoding="utf-8"))
        trigger = data["entity"]["sensor"]["regeneration_trigger_code"]
        assert trigger["name"] == (
            "Regenerationsauslöser"
            if filename.endswith("de.json")
            else "Regeneration trigger"
        )
        labels = trigger["state"]
        assert set(labels) == {"0", "1", "6", "9"}
        assert all(labels.values())
        # Code 6 was observed during automatic regeneration on a softliQ:SE21.
        assert labels["6"] == (
            "Automatische Regeneration"
            if filename.endswith("de.json")
            else "Automatic regeneration"
        )


def test_trigger_transitions() -> None:
    """Preserve raw codes, including unknown triggers and the return to idle."""
    sample = ExtraMeasurements()
    for code in (1, 0, "6", 0, 9, 42):
        sample = sample.with_realtime({"iregtrig": code}, partial=True)
        assert sample.regeneration_trigger_code == str(code)
    for data in ({}, {"iregtrig": "invalid"}):
        assert (
            sample.with_realtime(data, partial=False).regeneration_trigger_code is None
        )
