import shutil
import pytest
from fastapi.testclient import TestClient

from backend.database import get_db
from backend.main import app
from backend.services.downloader import VideoDownloader
from backend.services.youtube_resolver import YouTubeResolver


@pytest.fixture
def client(test_db):
    app.dependency_overrides[get_db] = lambda: test_db
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.parametrize(
    "raw_input",
    [
        "https://www.youtube.com/channel/UC1234567890123456789012",
        "https://m.youtube.com/channel/UC1234567890123456789012",
        "UC1234567890123456789012",
    ],
)
def test_channel_resolve_accepts_url_or_handle(client, monkeypatch, raw_input):
    async def fake_resolve(val):
        assert val == raw_input
        return {
            "channel_id": "UC1234567890123456789012",
            "handle": "@demo",
            "title": "Demo Channel",
            "description": "",
            "thumbnail_url": "",
            "custom_url": "@demo",
            "uploads_playlist_id": "UU1234567890123456789012",
        }

    monkeypatch.setattr(YouTubeResolver, "resolve", fake_resolve)
    res = client.post("/api/channels/resolve", json={"url_or_handle": raw_input})
    assert res.status_code == 200
    assert res.json()["channel_id"] == "UC1234567890123456789012"


def test_channel_resolve_rejects_wrong_field_with_422(client):
    res = client.post("/api/channels/resolve", json={"url": "https://www.youtube.com/@demo"})
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert isinstance(detail, list)
    assert detail[0]["loc"][-1] == "url_or_handle"


def test_detect_js_runtime_finds_node_or_returns_none(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "C:\\Program Files\\nodejs\\node.exe" if name == "node" else None)
    assert VideoDownloader.detect_js_runtime() == ("node", "C:\\Program Files\\nodejs\\node.exe")

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert VideoDownloader.detect_js_runtime() is None
