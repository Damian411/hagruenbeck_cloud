"""Verify functional CI dependencies and the configured socket guard."""
import json
from pathlib import Path
import socket

import pytest
from pytest_socket import SocketBlockedError

_ROOT = Path(__file__).resolve().parents[1]


def test_library_pin_matches_manifest() -> None:
    """Prevent testing a different Grünbeck library than Home Assistant installs."""
    manifest = json.loads(
        (_ROOT / "custom_components/gruenbeck_cloud/manifest.json").read_text(
            encoding="utf-8"
        )
    )
    pins = (_ROOT / "requirements/pytest.txt").read_text(encoding="utf-8").splitlines()
    runtime = [
        pin for pin in manifest["requirements"] if pin.startswith("pygruenbeck_cloud==")
    ]
    test = [pin for pin in pins if pin.startswith("pygruenbeck_cloud==")]
    assert len(runtime) == 1
    assert test == runtime


@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6])
def test_network_guard(
    pytestconfig: pytest.Config, family: socket.AddressFamily
) -> None:
    """Prove the Python socket guard is enabled without making a network request."""
    assert pytestconfig.getoption("--disable-socket") is True
    with (
        pytest.warns(UserWarning, match=r"A test tried to use socket\.socket"),
        pytest.raises(SocketBlockedError),
        socket.socket(family, socket.SOCK_STREAM),
    ):
        pytest.fail("Internet socket creation was not blocked")


def test_unix_socket_allowed() -> None:
    """The local asyncio socket mechanism must still work under the CI guard."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local:
        assert local.family == socket.AF_UNIX
