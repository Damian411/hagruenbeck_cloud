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
            "may interrupt measurement updates in both applications for about one hour",
            "At least 15 minutes is recommended for parallel app use.",
        ),
        (
            "translations/en.json",
            "6 minutes (see warning)",
            "15 minutes (default)",
            "may interrupt measurement updates in both applications for about one hour",
            "At least 15 minutes is recommended for parallel app use.",
        ),
        (
            "translations/de.json",
            "6 Minuten (siehe Warnhinweis)",
            "15 Minuten (Standard)",
            "etwa einstündigen Unterbrechung der Messwertaktualisierung "
            "in beiden Anwendungen",
            "Für die parallele Nutzung werden mindestens 15 Minuten empfohlen.",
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
