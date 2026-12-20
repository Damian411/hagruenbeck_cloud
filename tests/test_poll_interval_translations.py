"""Verify polling interval labels and the coexistence warning in each locale."""
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"


@pytest.mark.parametrize(
    ("resource", "interval", "error", "warning"),
    [
        (
            "strings.json",
            "6 to 60 whole minutes (default: 15).",
            "Enter a whole number between 6 and 60.",
            "temporary synchronization issues",
        ),
        (
            "translations/en.json",
            "6 to 60 whole minutes (default: 15).",
            "Enter a whole number between 6 and 60.",
            "temporary synchronization issues",
        ),
        (
            "translations/de.json",
            "6 bis 60 ganze Minuten (Standard: 15).",
            "Eine ganze Zahl zwischen 6 und 60 eingeben.",
            "vorübergehend zu Synchronisationsproblemen",
        ),
    ],
)
def test_poll_interval_warning(
    resource: str, interval: str, error: str, warning: str
) -> None:
    """Check the general app warning and the interval labels."""
    data = json.loads((_ROOT / resource).read_text(encoding="utf-8"))
    options = data["options"]
    init = options["step"]["init"]
    description = init["description"]
    assert init["data_description"]["poll_minutes"] == interval
    assert options["error"]["invalid_poll_minutes"] == error
    assert "poll_minutes" not in data["selector"]
    assert warning in description
    assert "Grünbeck" in description

    modes = data["selector"]["communication_mode"]["options"]
    series = (
        "SE, ME & LB Serie" if resource.endswith("de.json") else "SE, ME & LB series"
    )
    assert modes["http_only"] == f"HTTP + Realtime ({series})"
    assert set(modes) == {"http_only", "websocket"}
    assert "HTTP-only" not in description
