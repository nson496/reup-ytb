import pytest
from backend.core.config import settings
from backend.websub_server import websub_app, websub_health
from backend.api.webhook import verify_websub_subscription
from backend.main import health_check

def test_websub_server_health():
    data = websub_health()
    assert data["status"] == "healthy"
    assert data["service"] == "websub_receiver"
    assert data["port"] == settings.WEBSUB_PORT

def test_websub_server_routes_isolation():
    """Verify that WebSub server only registers webhook and health routes, never management routes."""
    registered_paths = []
    for r in websub_app.routes:
        if hasattr(r, "path"):
            registered_paths.append(r.path)
        elif hasattr(r, "original_router") and hasattr(r.original_router, "routes"):
            for sub in r.original_router.routes:
                if hasattr(sub, "path"):
                    registered_paths.append(sub.path)
        elif hasattr(r, "routes"):
            for sub in r.routes:
                if hasattr(sub, "path"):
                    registered_paths.append(sub.path)
    
    # Must contain WebSub callback and health check
    assert "/healthz" in registered_paths
    assert "/api/webhook/websub" in registered_paths
    
    # MUST NOT expose management routes on WebSub port 8001
    assert "/api/settings" not in registered_paths
    assert "/api/channels" not in registered_paths
    assert "/api/videos" not in registered_paths
    assert "/api/auth" not in registered_paths
    assert "/" not in registered_paths

def test_websub_probe_endpoint():
    resp = verify_websub_subscription(probe="1")
    assert resp.status_code == 200
    assert "probe_ok" in resp.body.decode("utf-8")

def test_management_health_returns_port_info():
    data = health_check()
    assert data["service"] == "management_api"
    assert data["management_port"] == settings.PORT
    assert data["websub_port"] == settings.WEBSUB_PORT
