"""Verify polling interval labels and the coexistence warning in each locale."""
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"


@pytest.mark.parametrize(
    ("resource", "six", "fifteen", "warning"),
    [
        (
            "strings.json",
            "6 minutes",
            "15 minutes (default)",
            "temporary synchronization issues",
        ),
        (
            "translations/en.json",
            "6 minutes",
            "15 minutes (default)",
            "temporary synchronization issues",
        ),
        (
            "translations/de.json",
            "6 Minuten",
            "15 Minuten (Standard)",
            "vorübergehend zu Synchronisationsproblemen",
        ),
    ],
)
def test_poll_interval_warning(
    resource: str, six: str, fifteen: str, warning: str
) -> None:
    """Check the general app warning and the interval labels."""
    data = json.loads((_ROOT / resource).read_text(encoding="utf-8"))
    labels = data["selector"]["poll_minutes"]["options"]
    description = data["options"]["step"]["init"]["description"]
    assert set(labels) == {"6", "15", "30", "60"}
    assert labels["6"] == six
    assert labels["15"] == fifteen
    assert warning in description
    assert "Grünbeck" in description

    modes = data["selector"]["communication_mode"]["options"]
    series = (
        "SE, ME & LB Serie" if resource.endswith("de.json") else "SE, ME & LB series"
    )
    assert modes["http_only"] == f"HTTP + Realtime ({series})"
    assert set(modes) == {"http_only", "websocket"}
    assert "HTTP-only" not in description
