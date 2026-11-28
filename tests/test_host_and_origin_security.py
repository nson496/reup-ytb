import pytest
from fastapi.testclient import TestClient
from backend.main import app

client = TestClient(app)

def test_localhost_and_127_host_allowed():
    """Verify local loopback requests with standard hosts succeed."""
    res1 = client.get("/healthz", headers={"host": "127.0.0.1:8000"})
    assert res1.status_code == 200
    assert res1.json()["service"] == "management_api"

    res2 = client.get("/healthz", headers={"host": "localhost:8000"})
    assert res2.status_code == 200

    res3 = client.get("/healthz", headers={"host": "testserver"})
    assert res3.status_code == 200

def test_external_hosts_blocked_on_management_port():
    """Verify that external host headers (e.g. from Cloudflare Tunnel or public proxies) are blocked on port 8000."""
    res1 = client.get("/healthz", headers={"host": "my-tunnel.trycloudflare.com"})
    assert res1.status_code == 403
    assert "Truy cập bị từ chối" in res1.json()["detail"]
    assert "8001" in res1.json()["detail"]

    res2 = client.get("/api/settings", headers={"host": "evil-attacker.com"})
    assert res2.status_code == 403

def test_untrusted_origin_blocked():
    """Verify that cross-origin requests from untrusted external sites are rejected."""
    res1 = client.get("/healthz", headers={"origin": "http://localhost:8000"})
    assert res1.status_code == 200

    res2 = client.get("/healthz", headers={"origin": "http://127.0.0.1:8000"})
    assert res2.status_code == 200

    res3 = client.get("/healthz", headers={"origin": "https://malicious-website.com"})
    assert res3.status_code == 403
    assert "Origin" in res3.json()["detail"]
