import asyncio

import pytest

from backend.core.config import settings
from backend.models.database_models import SystemSetting, User
from backend.models.schemas import SettingsUpdate
from backend.api.settings import update_settings
from backend.services.telegram_notifier import TelegramNotifier
from backend.services.genlogin_client import GenLoginClient


def test_telegram_settings_are_saved_and_token_is_masked(test_db, monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "")
    admin = User(id=1, username="admin", password_hash="disabled")
    result = asyncio.run(update_settings(
        req=SettingsUpdate(telegram_bot_token="123456789:secret-token-value", telegram_chat_id="-1001234"),
        current_user=admin,
        db=test_db,
    ))

    assert result.telegram_bot_token_configured is True
    assert result.telegram_bot_token_masked != "123456789:secret-token-value"
    assert result.telegram_chat_id == "-1001234"
    token_row = test_db.query(SystemSetting).filter_by(key="telegram_bot_token").one()
    assert token_row.value == "123456789:secret-token-value"
    assert token_row.is_secret is True


def test_telegram_notifier_reports_missing_settings(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "")
    ok, message = asyncio.run(TelegramNotifier().send_text("hello"))
    assert not ok
    assert "Chưa cấu hình" in message


def test_caption_fill_uses_single_playwright_fill_operation():
    class CaptionField:
        value = ""

        async def click(self):
            pass

        async def evaluate(self, _script):
            if "document.activeElement" in _script:
                return True
            return self.value

        async def fill(self, value, timeout=None):
            assert timeout == 5000
            self.value = value

    class Page:
        class Keyboard:
            async def press(self, *_args):
                raise AssertionError("fast caption path should not use multiple key presses")

            async def insert_text(self, *_args):
                raise AssertionError("fast caption path should use locator.fill")

        keyboard = Keyboard()

    field = CaptionField()
    asyncio.run(GenLoginClient()._fill_caption(field, "Exact title ✨", Page()))
    assert field.value == "Exact title ✨"


def test_telegram_notifier_sends_post_timing(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json):
            assert "sensitive-token" in url
            assert json["chat_id"] == "12345"
            self.message = json["text"]
            assert "WebSub nhận → bấm Post: 12.3 giây" in self.message
            assert "chưa khẳng định video đã công khai" in self.message
            return Response()

    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "sensitive-token")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "12345")
    monkeypatch.setattr("backend.services.telegram_notifier.httpx.AsyncClient", Client)
    ok, _ = asyncio.run(TelegramNotifier().send_post_notification(
        title="A title", channel="Channel", video_id="yt-id", profile_id="42",
        seconds_since_websub=12.34,
    ))
    assert ok
