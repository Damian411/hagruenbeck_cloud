"""Verify polling interval labels and the coexistence warning in each locale."""
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1] / "custom_components/gruenbeck_cloud"


@pytest.mark.parametrize(
    ("resource", "six", "fifteen", "warning", "recommendation"),
    [
        (
            "strings.json",
            "6 minutes (see warning)",
            "15 minutes (default)",
            "may interrupt updates in both applications for about an hour",
            "We recommend at least 15 minutes.",
        ),
        (
            "translations/en.json",
            "6 minutes (see warning)",
            "15 minutes (default)",
            "may interrupt updates in both applications for about an hour",
            "We recommend at least 15 minutes.",
        ),
        (
            "translations/de.json",
            "6 Minuten (siehe Warnhinweis)",
            "15 Minuten (Standard)",
            "in beiden Anwendungen etwa eine Stunde lang ausbleiben",
            "Wir empfehlen mindestens 15 Minuten.",
        ),
    ],
)
def test_poll_interval_warning(
    resource: str, six: str, fifteen: str, warning: str, recommendation: str
) -> None:
    """Keep the 6-minute warning and recommended default visible in both modes."""
    data = json.loads((_ROOT / resource).read_text(encoding="utf-8"))
    labels = data["selector"]["poll_minutes"]["options"]
    description = data["options"]["step"]["init"]["description"]
    assert set(labels) == {"6", "15", "30", "60"}
    assert labels["6"] == six
    assert labels["15"] == fifteen
    assert warning in description
    assert recommendation in description

    modes = data["selector"]["communication_mode"]["options"]
    series = "SE Serie" if resource.endswith("de.json") else "SE series"
    assert modes["http_only"] == f"HTTP + Realtime ({series})"
    assert set(modes) == {"http_only", "websocket"}
    assert "HTTP-only" not in description
