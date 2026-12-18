"""Pytest session fixture for the local stdlib http.server test application."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.fixtures.app_server import FixtureServer, start_fixture_server


@pytest.fixture(scope="session")
def fixture_app() -> Iterator[tuple[str, FixtureServer]]:
    """Run the local fixture web app for the pytest session."""
    server, thread, base_url = start_fixture_server()
    try:
        yield base_url, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

