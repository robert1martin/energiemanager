"""Test configuration."""

import pathlib
import sys

# Make "custom_components" importable for the HA integration tests
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

try:
    import pytest_socket
except ImportError:  # plain pytest without HA test plugin
    pytest_socket = None

if sys.platform == "win32" and pytest_socket is not None:
    # pytest-socket blocks the socketpair() needed by asyncio event loops on
    # Windows. Tests do not perform network I/O, so disable the blocker.

    pytest_socket.disable_socket = lambda *a, **kw: None
    pytest_socket.socket_allow_hosts = lambda *a, **kw: None


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _mock_frontend(request):
    """The HA frontend package is not installed in the test env.

    Pretend http/frontend are set up and capture the card registration.
    """
    if "hass" not in request.fixturenames:
        yield None
        return
    from unittest.mock import AsyncMock, MagicMock, patch

    if "recorder_mock" in request.fixturenames:
        request.getfixturevalue("recorder_mock")  # recorder must be set up before hass
    hass = request.getfixturevalue("hass")
    hass.config.components.update({"http", "frontend"})
    hass.http = MagicMock()
    hass.http.async_register_static_paths = AsyncMock()
    with patch("custom_components.energiemanager.add_extra_js_url") as add_js:
        yield add_js
