import asyncio
import sys
import types

import pytest

from backend.core.config import settings
from backend.services.genlogin_client import GenLoginClient


class FakeLocator:
    def __init__(self, page, kind, count=None):
        self.page = page
        self.kind = kind
        self._count = count

    @property
    def first(self):
        return self

    def nth(self, _index):
        return self

    async def count(self):
        if self._count is not None:
            return self._count
        if self.kind in {"file", "caption", "button"}:
            return 1
        if self.kind == "processing":
            return 1 if self.page.processing_remaining > 0 else 0
        return 0

    async def wait_for(self, state=None, timeout=None):
        if await self.count() == 0:
            raise TimeoutError(f"mock {state} timeout after {timeout}")

    async def is_visible(self):
        if self.kind == "processing":
            if self.page.processing_remaining > 0:
                self.page.processing_remaining -= 1
                return True
            return False
        if self.kind == "button":
            return self.page.post_visible
        if self.kind == "empty":
            return False
        return True

    async def is_enabled(self):
        return self.page.post_enabled

    async def evaluate(self, script):
        if "getAttribute('aria-label')" in script:
            return "Describe your video"
        if "('value' in el ? el.value : el.innerText)" in script:
            return self.page.caption
        if "el.files?.[0]?.name" in script:
            return {"name": "clip.mp4" if self.page.file_selected else "", "size": 2048 if self.page.file_selected else 0}
        if "el.files && el.files.length" in script or "el.files && el.files[0]" in script:
            return self.page.file_selected
        return False

    async def set_input_files(self, path):
        assert path == "C:/mock/clip.mp4"
        assert not self.page.file_selected
        self.page.file_selected = True
        self.page.select_count += 1

    async def fill(self, value):
        self.page.caption = value

    async def click(self, timeout=None):
        assert timeout == 30000
        self.page.click_count += 1
        if self.page.intent_events:
            assert self.page.intent_events[-1] == "intent"
        if self.page.fail_after_click:
            raise TimeoutError("mock click response timed out")

    async def inner_text(self, timeout=None):
        return ""

    async def get_attribute(self, _name):
        return None

    def locator(self, selector):
        return self.page.locator(selector)

    def get_by_role(self, role, name=None):
        if role == "button":
            return FakeLocator(self.page, "button", count=1 if self.page.post_count else 0)
        return FakeLocator(self.page, "empty", count=0)

    def get_by_text(self, _pattern):
        return FakeLocator(self.page, "processing")


class FakePage:
    def __init__(self, *, processing_remaining=0, post_enabled=True, post_count=True, fail_after_click=False, post_visible=True):
        self.url = "https://www.tiktok.com/upload"
        self.processing_remaining = processing_remaining
        self.post_enabled = post_enabled
        self.post_visible = post_visible
        self.post_count = post_count
        self.fail_after_click = fail_after_click
        self.file_selected = False
        self.select_count = 0
        self.click_count = 0
        self.caption = ""
        self.intent_events = []

    async def goto(self, url, **_kwargs):
        self.url = url

    def locator(self, selector):
        if selector == "body":
            return FakeLocator(self, "body")
        if selector.startswith('input[type="file"][accept*="video"]'):
            return FakeLocator(self, "file", count=1)
        if selector == 'input[type="file"]':
            return FakeLocator(self, "file", count=1)
        if selector == 'textarea, [contenteditable="true"]':
            return FakeLocator(self, "caption", count=1)
        if selector == '[role="progressbar"]':
            return FakeLocator(self, "empty", count=0)
        if selector == '[aria-busy="true"]':
            return FakeLocator(self, "empty", count=0)
        if selector == '[data-testid*="progress"]':
            return FakeLocator(self, "empty", count=0)
        return FakeLocator(self, "empty", count=0)

    def get_by_role(self, role, name=None):
        if role == "main":
            return FakeLocator(self, "main", count=1)
        if role == "button":
            return FakeLocator(self, "button", count=1 if self.post_count else 0)
        return FakeLocator(self, "empty", count=0)

    def get_by_text(self, _pattern):
        return FakeLocator(self, "processing")


class FakeContext:
    def __init__(self, page):
        self.pages = [page]


class FakeBrowser:
    def __init__(self, page):
        self.contexts = [FakeContext(page)]


class FakePlaywrightManager:
    def __init__(self, page):
        async def connect_over_cdp(_endpoint, timeout=None):
            assert timeout == 30000
            return FakeBrowser(page)

        self.playwright = types.SimpleNamespace(chromium=types.SimpleNamespace(connect_over_cdp=connect_over_cdp))

    async def __aenter__(self):
        return self.playwright

    async def __aexit__(self, *_args):
        return None


def install_playwright_fake(monkeypatch, page):
    api = types.ModuleType("playwright.async_api")
    api.async_playwright = lambda: FakePlaywrightManager(page)
    package = types.ModuleType("playwright")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.async_api", api)


def speed_up_waits(monkeypatch):
    clock = [0.0]

    def monotonic():
        clock[0] += 1.0
        return clock[0]

    async def sleep(_seconds):
        clock[0] += 1.0

    monkeypatch.setattr("backend.services.genlogin_client._MONOTONIC", monotonic)
    monkeypatch.setattr("backend.services.genlogin_client._ASYNC_SLEEP", sleep)


@pytest.mark.asyncio
async def test_upload_waits_for_processing_preserves_caption_and_clicks_once(monkeypatch):
    page = FakePage(processing_remaining=2)
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    caption = "Tiếng Việt giữ nguyên ✨ — dấu câu!"
    milestones = []
    result = await client.upload_to_tiktok("fake-profile", "C:/mock/clip.mp4", caption,
        on_file_injected=lambda _at: milestones.append("file_selected"),
        on_tiktok_processing=lambda _at: milestones.append("processing"),
        on_publish_intent=lambda _at: (page.intent_events.append("intent"), milestones.append("intent")),
        on_post_clicked=lambda _at: milestones.append("clicked"))

    assert result["status"] == "sent_pending_verification"
    assert page.select_count == 1
    assert page.click_count == 1
    assert page.caption == caption
    assert milestones.index("processing") < milestones.index("intent") < milestones.index("clicked")


@pytest.mark.asyncio
async def test_upload_processing_or_disabled_post_button_never_clicks(monkeypatch):
    page = FakePage(processing_remaining=10_000)
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()
    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"
    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok("fake-profile", "C:/mock/clip.mp4", "caption",
        on_publish_intent=lambda _at: page.intent_events.append("intent"))
    assert result["status"] == "manual_review"
    assert page.click_count == 0
    assert page.intent_events == []

    page = FakePage(post_enabled=False)
    install_playwright_fake(monkeypatch, page)
    client = GenLoginClient()
    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok("fake-profile", "C:/mock/clip.mp4", "caption",
        on_publish_intent=lambda _at: page.intent_events.append("intent"))
    assert result["status"] == "manual_review"
    assert page.click_count == 0
    assert page.intent_events == []


@pytest.mark.asyncio
async def test_dry_run_never_opens_genlogin_or_clicks(monkeypatch):
    monkeypatch.setattr(settings, "DRY_RUN", True)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def forbidden_profile(_profile_id):
        raise AssertionError("Dry-Run must not connect to GenLogin")

    monkeypatch.setattr(client, "run_profile", forbidden_profile)
    result = await client.upload_to_tiktok("fake-profile", "C:/mock/clip.mp4", "caption")
    assert result["status"] == "dry_run"
