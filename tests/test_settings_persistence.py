import pytest
import asyncio
from fastapi import HTTPException

from backend.core.config import settings, load_persisted_settings
from backend.models.database_models import SystemSetting, User
from backend.models.schemas import SettingsUpdate
from backend.api.settings import (
    sanitize_and_validate_tunnel_url,
    get_settings,
    update_settings
)

def test_url_sanitization_and_validation():
    # Valid HTTPS URL
    assert sanitize_and_validate_tunnel_url("https://abc.trycloudflare.com") == "https://abc.trycloudflare.com"
    # Strips trailing slash
    assert sanitize_and_validate_tunnel_url("https://abc.trycloudflare.com/") == "https://abc.trycloudflare.com"
    # Strips accidental webhook path
    assert sanitize_and_validate_tunnel_url("https://abc.trycloudflare.com/api/webhook/websub") == "https://abc.trycloudflare.com"
    assert sanitize_and_validate_tunnel_url("https://abc.trycloudflare.com/api/webhook/websub/") == "https://abc.trycloudflare.com"

    # Rejects non-HTTPS
    with pytest.raises(HTTPException) as exc1:
        sanitize_and_validate_tunnel_url("http://abc.trycloudflare.com")
    assert "HTTPS" in exc1.value.detail

    # Rejects localhost
    with pytest.raises(HTTPException) as exc2:
        sanitize_and_validate_tunnel_url("https://localhost:8000")
    assert "localhost" in exc2.value.detail

    # Rejects private IPs
    with pytest.raises(HTTPException) as exc3:
        sanitize_and_validate_tunnel_url("https://192.168.1.100")
    assert "nội bộ" in exc3.value.detail

def test_settings_persistence_in_database(test_db):
    test_key = "AIzaSyTestApiKey1234567890"
    test_url = "https://custom-tunnel.trycloudflare.com"
    admin = User(id=1, username="admin", password_hash="disabled")

    # Update settings directly
    req = SettingsUpdate(
        youtube_api_key=test_key,
        webhook_base_url=test_url
    )
    res = asyncio.run(update_settings(req=req, current_user=admin, db=test_db))

    assert res.youtube_api_key_configured is True
    assert res.youtube_api_key_masked.startswith("AIza...")
    assert test_key not in res.youtube_api_key_masked
    assert res.webhook_base_url == test_url
    assert res.websub_callback_url == f"{test_url}/api/webhook/websub"

    # Verify rows written to SQLite system_settings table
    row_key = test_db.query(SystemSetting).filter(SystemSetting.key == "youtube_api_key").first()
    assert row_key is not None
    assert row_key.value == test_key

    row_url = test_db.query(SystemSetting).filter(SystemSetting.key == "webhook_base_url").first()
    assert row_url is not None
    assert row_url.value == test_url

    # Reset in-memory settings to empty, then reload from DB
    settings.YOUTUBE_API_KEY = ""
    settings.WEBHOOK_BASE_URL = ""
    load_persisted_settings(test_db)
    assert settings.YOUTUBE_API_KEY == test_key
    assert settings.WEBHOOK_BASE_URL == test_url
