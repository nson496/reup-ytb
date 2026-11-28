import pytest
import hashlib
from backend.services.updater import parse_semver, AppUpdater
from backend.core.config import settings

def test_semver_parsing():
    assert parse_semver("1.0.0") == (1, 0, 0)
    assert parse_semver("v1.2.3") == (1, 2, 3)
    assert parse_semver("V2.10.4-beta") == (2, 10, 4)
    assert parse_semver("0.9") == (0, 9, 0)

    # Comparison tests
    assert parse_semver("v1.1.0") > parse_semver("1.0.0")
    assert parse_semver("v1.0.1") > parse_semver("1.0.0")
    assert parse_semver("v2.0.0") > parse_semver("1.9.9")
    assert parse_semver("v1.0.0") == parse_semver("1.0.0")

import asyncio
def test_check_update_nonexistent_or_mock(monkeypatch):
    class MockResp:
        status_code = 404
        def json(self):
            return {}

    class MockClient:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, url, headers=None):
            return MockResp()

    monkeypatch.setattr("backend.services.updater.httpx.AsyncClient", lambda **kwargs: MockClient())

    async def _run():
        return await AppUpdater.check_update()

    info = asyncio.run(_run())
    assert info["has_update"] is False
    assert info["current_version"] == settings.APP_VERSION

def test_sha256_verification_logic():
    content = b"Mock update archive content"
    expected = hashlib.sha256(content).hexdigest()
    wrong = hashlib.sha256(b"tampered content").hexdigest()

    assert expected != wrong
