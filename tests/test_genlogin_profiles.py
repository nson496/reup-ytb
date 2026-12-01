import httpx
import pytest

from backend.api import genlogin
from backend.models.database_models import GenLoginProfile
from backend.services.genlogin_client import GenLoginClient, GenLoginProfileDiscoveryError


class FakeResponse:
    def __init__(self, body=None, status_code=200, invalid_json=False):
        self.body = body
        self.status_code = status_code
        self.invalid_json = invalid_json

    def json(self):
        if self.invalid_json:
            raise ValueError("invalid JSON")
        return self.body


@pytest.mark.asyncio
async def test_genlogin_client_normalizes_profiles_and_keeps_empty_distinct(monkeypatch):
    client = GenLoginClient()

    async def schema(self):
        return {"paths": {"/backend/profiles": {"get": {}}}}

    async def not_running_list(self):
        return []

    class FakeHTTPClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, _url):
            return FakeResponse({"profiles": [
                {"id": "local-42", "name": "TikTok main", "cookies": "never expose"}
            ]})

    monkeypatch.setattr(GenLoginClient, "_schema", schema)
    monkeypatch.setattr(GenLoginClient, "_running_profiles_raw", not_running_list)
    monkeypatch.setattr("backend.services.genlogin_client.httpx.AsyncClient", lambda **_kwargs: FakeHTTPClient())
    assert await client.list_profiles() == [
        {"profile_id": "local-42", "label": "TikTok main", "status": "unknown", "is_running": False}
    ]

    async def empty_rows(self):
        return []

    monkeypatch.setattr(GenLoginClient, "_list_profiles_raw", empty_rows)
    assert await client.list_profiles() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        ("timeout", "genlogin_timeout"),
        ("connect", "genlogin_not_running"),
        ("http", "genlogin_http_error"),
        ("shape", "genlogin_invalid_response"),
        ("json", "genlogin_invalid_response"),
        ("route", "genlogin_route_not_found"),
    ],
)
async def test_genlogin_profile_discovery_preserves_failure_category(monkeypatch, failure, expected_code):
    client = GenLoginClient()

    async def schema(self):
        return {"paths": {"/backend/profiles": {"get": {}}}}

    class FakeHTTPClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url):
            if failure == "timeout":
                raise httpx.ReadTimeout("slow", request=httpx.Request("GET", url))
            if failure == "connect":
                raise httpx.ConnectError("offline", request=httpx.Request("GET", url))
            if failure == "http":
                return FakeResponse({"error": "unauthorized"}, status_code=401)
            if failure == "route":
                return FakeResponse({}, status_code=404)
            if failure == "shape":
                return FakeResponse({"unexpected": []})
            return FakeResponse(invalid_json=True)

    monkeypatch.setattr(GenLoginClient, "_schema", schema)
    monkeypatch.setattr("backend.services.genlogin_client.httpx.AsyncClient", lambda **_kwargs: FakeHTTPClient())
    with pytest.raises(GenLoginProfileDiscoveryError) as caught:
        await client._list_profiles_raw()
    assert caught.value.code == expected_code


@pytest.fixture
def client(test_db):
    from fastapi.testclient import TestClient
    from backend.database import get_db
    from backend.main import app
    app.dependency_overrides[get_db] = lambda: test_db
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_db, None)


def _auth_headers(client):
    response = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_local_profiles_route_returns_profiles_field_and_categorized_errors(client, monkeypatch):
    async def fake_list_profiles(self):
        return [{"profile_id": "id-7", "label": "TikTok work", "is_running": True}]

    monkeypatch.setattr(GenLoginClient, "list_profiles", fake_list_profiles)
    headers = _auth_headers(client)
    response = client.get("/api/genlogin/local-profiles", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"profiles": [
        {"profile_id": "id-7", "label": "TikTok work", "is_running": True}
    ]}

    async def timeout(self):
        raise GenLoginProfileDiscoveryError("genlogin_timeout", "Local API timed out")

    monkeypatch.setattr(GenLoginClient, "list_profiles", timeout)
    response = client.get("/api/genlogin/local-profiles", headers=headers)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "genlogin_timeout"


def test_prepare_and_open_upload_routes_share_real_preparation_and_reject_false_ready(
    client, test_db, monkeypatch
):
    test_db.add(GenLoginProfile(profile_id="profile-42", label="Main TikTok", is_active=True))
    test_db.commit()
    calls = []

    async def local_profiles(self):
        return [{"profile_id": "profile-42", "label": "Main TikTok", "is_running": False}]

    async def prepare(self, profile_id):
        calls.append(profile_id)
        return {"status": "ready", "message": "Upload tab verified"}

    monkeypatch.setattr(GenLoginClient, "list_profiles", local_profiles)
    monkeypatch.setattr(GenLoginClient, "prepare_tiktok_tab", prepare)
    headers = _auth_headers(client)
    for route in ("prepare", "open-upload"):
        response = client.post(f"/api/genlogin/profiles/profile-42/{route}", headers=headers)
        assert response.status_code == 200
        assert response.json()["status"] == "ready"
    assert calls == ["profile-42", "profile-42"]

    async def not_ready(self, profile_id):
        return {"status": "manual_review", "message": "TikTok requires manual verification"}

    monkeypatch.setattr(GenLoginClient, "prepare_tiktok_tab", not_ready)
    response = client.post("/api/genlogin/profiles/profile-42/open-upload", headers=headers)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "manual_review"
    assert "TikTok requires manual verification" in response.json()["detail"]["message"]

    response = client.post("/api/genlogin/profiles/missing/open-upload", headers=headers)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "profile_not_found"
