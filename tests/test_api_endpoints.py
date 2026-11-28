import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from backend.api import auth, channels, videos, settings as settings_api, system, webhook, tiktok_oauth, genlogin
from backend.api.auth import get_current_user
from backend.database import get_db
from backend.models.database_models import Channel

@pytest.fixture
def client(test_db, monkeypatch):
    app = FastAPI()
    for router in (auth.router, channels.router, videos.router, settings_api.router,
                   system.router, webhook.router, tiktok_oauth.router, genlogin.router):
        app.include_router(router)
    def override_db():
        yield test_db
    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(webhook, "SessionLocal", lambda: test_db)
    with TestClient(app) as c:
        yield c

def test_login_auth_and_system_status(client):
    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrongpassword"})
    assert bad.status_code == 401
    res = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert res.status_code == 200
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    status = client.get("/api/system/status", headers=headers)
    assert status.status_code == 200
    assert "quota_stats" in status.json()

def test_websub_challenge_handshake(client, test_db):
    test_db.add(Channel(channel_id="UC_TEST_CHALLENGE", title="Challenge", uploads_playlist_id="UU_TEST_CHALLENGE"))
    test_db.commit()
    challenge = "random_hub_challenge_string_12345"
    response = client.get("/api/webhook/websub", params={
        "hub.mode": "subscribe",
        "hub.topic": "https://www.youtube.com/xml/feeds/videos.xml?channel_id=UC_TEST_CHALLENGE",
        "hub.challenge": challenge,
        "hub.lease_seconds": "864000"
    })
    assert response.status_code == 200
    assert response.text == challenge
