"""Verify functional CI dependencies and the configured socket guard."""
import ast
from importlib.util import find_spec
import json
from pathlib import Path
import socket

import pytest
from pytest_socket import SocketBlockedError

_ROOT = Path(__file__).resolve().parents[1]


def test_model_dependencies_match_manifest() -> None:
    """Keep direct model dependencies consistent across installation environments."""
    manifest = json.loads(
        (_ROOT / "custom_components/gruenbeck_cloud/manifest.json").read_text(
            encoding="utf-8"
        )
    )
    runtime = set(manifest["requirements"])
    assert runtime == {"dataclasses-json==0.6.7", "marshmallow==3.26.2"}
    for name in ("pytest.txt", "development.txt"):
        pins = (_ROOT / "requirements" / name).read_text(encoding="utf-8").splitlines()
        assert runtime <= set(pins)
    testing = (_ROOT / "requirements/testing.txt").read_text(encoding="utf-8")
    assert "-r development.txt" in testing.splitlines()
    for path in (_ROOT / "requirements").glob("*.txt"):
        requirements = path.read_text(encoding="utf-8").replace("_", "-").lower()
        assert "pygruenbeck-cloud" not in requirements


def test_external_package_not_installed() -> None:
    """Run the regression suite in an environment without the former dependency."""
    assert find_spec("pygruenbeck_cloud") is None


def test_no_external_library_imports() -> None:
    """Reject absolute imports of the former package in integration code or tests."""
    for directory in ("custom_components/gruenbeck_cloud", "tests"):
        for path in (_ROOT / directory).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    assert all(
                        name.name.split(".")[0] != "pygruenbeck_cloud"
                        for name in node.names
                    ), path
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    assert (node.module or "").split(".")[
                        0
                    ] != "pygruenbeck_cloud", path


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
