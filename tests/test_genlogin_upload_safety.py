import asyncio
import os
import sys
import types

import pytest

from backend.core.config import settings
from backend.services.genlogin_client import GenLoginClient


class FakeLocator:
    def __init__(self, page, kind, count=None, index=None):
        self.page = page
        self.kind = kind
        self._count = count
        self.index = index

    @property
    def first(self):
        return self

    def nth(self, _index):
        return FakeLocator(self.page, self.kind, index=_index)

    async def count(self):
        if self.kind == "file":
            if self.page.input_removed:
                return 0
            if self.index is not None:
                return int(self.index < self.page.file_count)
            return self.page.file_count
        if self._count is not None:
            return self._count
        if self.kind == "media_card":
            return 1 if self.page.media_filename else 0
        if self.kind in {"caption", "button"}:
            return 1
        if self.kind == "picker_button":
            return int(self.page.picker_button_visible)
        if self.kind == "label":
            return int(bool(self.page.label_text))
        if self.kind == "preview":
            return 1 if self.page.preview_visible else 0
        if self.kind == "blob_preview":
            return 1
        if self.kind == "marketing_video":
            return 1
        if self.kind == "processing":
            return 1 if self.page.file_selected and self.page.processing_remaining > 0 else 0
        return 0

    async def wait_for(self, state=None, timeout=None):
        if await self.count() == 0:
            raise TimeoutError(f"mock {state} timeout after {timeout}")

    async def is_visible(self):
        if self.kind == "preview":
            return self.page.preview_visible
        if self.kind == "blob_preview":
            return True
        if self.kind == "marketing_video":
            return True
        if self.kind == "media_card":
            return bool(self.page.media_filename)
        if self.kind == "processing":
            if self.page.file_selected and self.page.processing_remaining > 0:
                self.page.processing_remaining -= 1
                return True
            return False
        if self.kind == "button":
            return self.page.post_visible
        if self.kind == "picker_button":
            return self.page.picker_button_visible
        if self.kind == "label":
            return bool(self.page.label_text)
        if self.kind == "file":
            return self.page.input_visible
        if self.kind == "caption":
            return self.page.caption_visible
        if self.kind == "empty":
            return False
        return True

    async def is_enabled(self):
        if self.kind == "file":
            return self.page.input_enabled
        if self.kind == "picker_button":
            return self.page.picker_button_enabled
        if self.kind == "button":
            return self.page.post_enabled
        return True

    async def evaluate(self, script):
        if self.kind == "file" and self.page.input_removed:
            self.page.reads_after_input_removal += 1
            raise RuntimeError("file input was detached")
        if script.strip() == "el => getAttribute('aria-label')":
            return "Describe your video"
        if "document.activeElement" in script:
            return self.page.focus_on_click
        if "closest(" in script:
            return self.page.processing_in_upload_context
        if "('value' in el ? el.value : el.innerText)" in script:
            return self.page.caption_readback_override if self.page.caption_readback_override is not None else self.page.caption
        if "const file = el.files" in script:
            return self.page.file_identity if self.page.file_selected and not self.page.input_removed else None
        if "el.files ? el.files.length : 0" in script:
            return 1 if self.page.file_selected and not self.page.input_removed else 0
        if "data-file-name" in script:
            return {"name": self.page.media_filename or "", "label": "", "title": "", "text": ""}
        if "el.files && el.files.length" in script or "el.files && el.files[0]" in script:
            return self.page.file_selected
        return False

    async def set_input_files(self, path):
        assert os.path.basename(path.replace("\\", "/")) == "clip.mp4"
        assert not self.page.file_selected
        if self.index is not None:
            assert self.page.file_accepts[self.index] != "image/*"
            self.page.selected_input_index = self.index
        self.page.file_selected = True
        self.page.file_identity = {"name": os.path.basename(path), "size": os.path.getsize(path)}
        if self.page.show_upload_status_on_file_selection:
            self.page.body_text = f"{os.path.basename(path)} Uploaded (413.42KB)"
        self.page.select_count += 1
        if self.page.file_count == 0:
            self.page.file_count = 1
            self.page.file_accepts = ["video/*"]
        if not self.page.composer_never_appears and not self.page.hide_preview_after_selection:
            self.page.preview_visible = True
        if not self.page.composer_never_appears:
            self.page.caption_visible = True
        if self.page.remove_input_after_selection:
            self.page.input_removed = True
            self.page.file_count = 0
        if self.page.change_url_after_selection:
            self.page.url = "https://www.tiktok.com/tiktokstudio/upload?draft=mock"

    async def click(self, timeout=None):
        if self.kind == "caption":
            self.page.caption_focused = self.page.focus_on_click
            return
        if self.kind == "picker_button":
            self.page.picker_button_clicks += 1
            if self.page.file_after_picker_click:
                self.page.file_count = 1
                self.page.file_accepts = [self.page.late_file_accept]
            return
        raise AssertionError("Tests must never click TikTok's Post button")

    async def inner_text(self, timeout=None):
        if self.kind == "body":
            return self.page.body_text
        if self.kind == "main":
            return self.page.main_text
        if self.kind == "label":
            return self.page.label_text
        return ""

    async def get_attribute(self, name):
        if self.kind == "file" and name == "accept":
            if self.index is None:
                return self.page.file_accepts[0] if self.page.file_accepts else None
            return self.page.file_accepts[self.index] if self.index < len(self.page.file_accepts) else None
        return None

    def locator(self, selector):
        return self.page.locator(selector)

    def get_by_role(self, role, name=None):
        if role == "button":
            if name and self.page.picker_button_name and name.search(self.page.picker_button_name):
                return FakeLocator(self.page, "picker_button")
            return FakeLocator(self.page, "button", count=1 if self.page.post_count else 0)
        return FakeLocator(self.page, "empty", count=0)

    def get_by_text(self, _pattern):
        return FakeLocator(self.page, "processing")


class FakePage:
    def __init__(self, *, processing_remaining=0, post_enabled=True, post_count=True, fail_after_click=False,
                 post_visible=True, caption_visible=False, preview_visible=False):
        self.url = "https://www.tiktok.com/tiktokstudio/upload"
        self.processing_remaining = processing_remaining
        self.processing_in_upload_context = True
        self.post_enabled = post_enabled
        self.post_visible = post_visible
        self.post_count = post_count
        self.fail_after_click = fail_after_click
        self.file_selected = False
        self.file_identity = {"name": "clip.mp4", "size": 2048}
        self.media_filename = None
        self.file_count = 1
        self.file_accepts = ["video/*"]
        self.input_visible = False
        self.input_enabled = True
        self.input_removed = False
        self.reads_after_input_removal = 0
        self.remove_input_after_selection = False
        self.change_url_after_selection = False
        self.composer_never_appears = False
        self.hide_preview_after_selection = False
        self.goto_calls = 0
        self.select_count = 0
        self.selected_input_index = None
        self.click_count = 0
        self.picker_button_name = "Select video"
        self.picker_button_visible = True
        self.picker_button_enabled = True
        self.picker_button_clicks = 0
        self.file_after_picker_click = False
        self.late_file_accept = "video/*"
        self.file_chooser_on_click = False
        self.label_text = ""
        self.body_text = ""
        self.main_text = ""
        self.show_upload_status_on_file_selection = False
        self.show_upload_status_after_caption = False
        self.page_title = "TikTok Studio"
        self.caption = ""
        self.intent_events = []
        self.caption_count = 1
        self.caption_visible = caption_visible
        self.preview_visible = preview_visible
        self.caption_focused = False
        self.focus_on_click = True
        self.caption_readback_override = None
        self.keyboard = FakeKeyboard(self)

    async def goto(self, url, **_kwargs):
        self.goto_calls += 1
        self.url = url

    async def title(self):
        return self.page_title

    async def bring_to_front(self):
        self.brought_to_front = True

    def locator(self, selector):
        if selector == "body":
            return FakeLocator(self, "body")
        if selector.startswith('input[type="file"]'):
            return FakeLocator(self, "file", count=self.file_count)
        if selector == "input[type=\"password\"]":
            return FakeLocator(self, "empty", count=0)
        if selector == "label":
            return FakeLocator(self, "label")
        if selector.startswith("[data-file-name]"):
            return FakeLocator(self, "media_card")
        if selector.replace("'", '"') in {
            '[data-testid*="video-preview" i]', '[data-testid*="upload-preview" i]',
            '[class*="upload-video-card" i]',
            '[class*="video-preview" i]', '[class*="file-card" i]'
        }:
            return FakeLocator(self, "preview")
        if selector.startswith('.caption-editor [contenteditable="true"]'):
            return FakeLocator(self, "caption", count=self.caption_count)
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
            if name and self.picker_button_name and name.search(self.picker_button_name):
                return FakeLocator(self, "picker_button")
            return FakeLocator(self, "button", count=1 if self.post_count else 0)
        return FakeLocator(self, "empty", count=0)

    def get_by_text(self, _pattern):
        return FakeLocator(self, "processing")

    def expect_file_chooser(self, timeout=5000):
        return FakeFileChooserWaiter(self)


class PageWithTikTokPromoVideo(FakePage):
    def locator(self, selector):
        if selector == "video":
            return FakeLocator(self, "marketing_video")
        return super().locator(selector)


class PageWithTikTokBlobPreview(FakePage):
    def locator(self, selector):
        if selector.replace("'", '"') in {
            'video[src^="blob:"]', 'video source[src^="blob:"]',
        }:
            return FakeLocator(self, "blob_preview")
        return super().locator(selector)


class FakeFileChooser:
    def __init__(self, page):
        self.page = page
        self.element = FakeLocator(page, "file", index=0)

    async def set_files(self, path):
        if not self.page.file_accepts:
            self.page.file_accepts = ["video/*"]
            self.page.file_count = 1
        await self.element.set_input_files(path)


class FakeFileChooserWaiter:
    def __init__(self, page):
        self.page = page

    @property
    def value(self):
        return self._get_value()

    async def _get_value(self):
        return FakeFileChooser(self.page)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, _exc, _tb):
        if exc_type:
            return False
        if self.page.file_chooser_on_click:
            return False
        raise TimeoutError("mock file chooser did not appear")


class FakeContext:
    def __init__(self, page):
        self.pages = [page]

    async def new_page(self):
        page = FakePage()
        self.pages.append(page)
        return page


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def press(self, key):
        assert self.page.caption_focused
        if key in {"ControlOrMeta+A", "Backspace"}:
            self.page.caption = ""

    async def insert_text(self, value):
        assert self.page.caption_focused
        self.page.caption = value
        if self.page.show_upload_status_after_caption:
            self.page.body_text = f"{self.page.file_identity['name']} Uploaded (413.42KB)"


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
async def test_prepare_profile_opens_and_selects_verified_tiktok_upload_tab(monkeypatch):
    page = FakePage()
    page.url = "https://www.tiktok.com/creator-center"
    install_playwright_fake(monkeypatch, page)
    client = GenLoginClient()

    async def fake_connect(_playwright, profile_id):
        assert profile_id == "profile-42"
        return FakeBrowser(page)

    monkeypatch.setattr(client, "_connect_to_profile", fake_connect)
    result = await client.prepare_tiktok_tab("profile-42")
    assert result["status"] == "ready"
    assert page.url == "https://www.tiktok.com/tiktokstudio/upload"
    assert page.brought_to_front


@pytest.mark.asyncio
async def test_prepare_profile_does_not_claim_ready_when_upload_input_missing(monkeypatch):
    page = FakePage()
    page.file_count = 0
    page.picker_button_visible = False
    speed_up_waits(monkeypatch)
    install_playwright_fake(monkeypatch, page)
    client = GenLoginClient()

    async def fake_connect(_playwright, _profile_id):
        return FakeBrowser(page)

    monkeypatch.setattr(client, "_connect_to_profile", fake_connect)
    result = await client.prepare_tiktok_tab("profile-42")
    assert result["status"] == "manual_review"
    assert "video" in result["message"].lower()
    assert page.url == "https://www.tiktok.com/tiktokstudio/upload"
    assert page.brought_to_front


@pytest.mark.asyncio
async def test_caption_fill_uses_explicit_page_keyboard_not_locator_page():
    page = FakePage(caption_visible=True)
    locator = FakeLocator(page, "caption")

    class LocatorWithoutPage:
        def __getattr__(self, name):
            if name == "page":
                raise AttributeError("Playwright Locator has no page attribute")
            return getattr(locator, name)

    await GenLoginClient()._fill_caption(LocatorWithoutPage(), "exact caption", page)

    assert page.caption == "exact caption"


@pytest.mark.asyncio
async def test_upload_enters_exact_caption_and_never_clicks_post_in_test(monkeypatch, tmp_path):
    page = FakePage(processing_remaining=2)
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    caption = "  Tiếng Việt giữ nguyên ✨ — dấu câu!  "
    milestones = []
    result = await client.upload_to_tiktok("fake-profile", mock_video_path(tmp_path), caption,
        on_file_injected=lambda _at: milestones.append("file_selected"),
        on_tiktok_processing=lambda _at: milestones.append("processing"),
        on_post_ready=lambda _at: milestones.append("ready"),
        allow_post_click=False)

    assert result["status"] == "ready_to_publish"
    assert page.select_count == 1
    assert page.click_count == 0
    assert page.caption == caption
    assert milestones.index("processing") < milestones.index("ready")
    assert page.intent_events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "ambiguous", "not_focused", "mismatch"])
async def test_caption_editor_failure_never_clicks_post(monkeypatch, failure, tmp_path):
    page = FakePage()
    if failure == "missing":
        page.caption_count = 0
    elif failure == "ambiguous":
        page.caption_count = 2
    elif failure == "not_focused":
        page.focus_on_click = False
    elif failure == "mismatch":
        page.caption_readback_override = "wrong caption"
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    completed = []
    result = await client.upload_to_tiktok("fake-profile", mock_video_path(tmp_path), "exact title",
        on_upload_complete=lambda _at: completed.append(True), allow_post_click=False)
    assert result["status"] == "manual_review"
    assert result["stage"] == "caption"
    assert "caption" in result["message"].lower()
    assert completed == []
    assert page.click_count == 0
    assert page.intent_events == []


@pytest.mark.asyncio
async def test_upload_processing_or_disabled_post_button_never_clicks(monkeypatch, tmp_path):
    page = FakePage(processing_remaining=10_000)
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()
    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"
    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok("fake-profile", mock_video_path(tmp_path), "caption",
        on_publish_intent=lambda _at: page.intent_events.append("intent"))
    assert result["status"] == "manual_review"
    assert page.click_count == 0
    assert page.intent_events == []

    page = FakePage(post_enabled=False)
    install_playwright_fake(monkeypatch, page)
    client = GenLoginClient()
    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok("fake-profile", mock_video_path(tmp_path), "caption",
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


@pytest.mark.asyncio
async def test_error_resets_removed_input_composer_to_upload_without_reselecting(monkeypatch, tmp_path):
    page = FakePage(post_enabled=False)
    page.remove_input_after_selection = True
    page.hide_preview_after_selection = True
    page.processing_remaining = 2
    page.change_url_after_selection = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    milestones = []
    caption = "  Nail art  #nailart ✨ Tiếng Việt 😀  "
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), caption,
        on_file_injected=lambda _at: milestones.append("file_selected"),
        on_tiktok_processing=lambda _at: milestones.append("processing"),
        on_caption_confirmed=lambda _at: milestones.append("caption_confirmed"),
        allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "upload"
    assert "upload" in result["message"].lower()
    assert "chưa xác nhận file đã được chọn" not in result["message"].lower()
    assert milestones == ["file_selected", "processing", "caption_confirmed"]
    assert page.select_count == 1
    assert page.caption == caption
    assert page.reads_after_input_removal == 0
    assert page.url == "https://www.tiktok.com/tiktokstudio/upload"
    assert page.goto_calls == 1
    assert result["upload_page_reset"] is True
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_retry_resumes_existing_composer_without_selecting_file_again(monkeypatch, tmp_path):
    page = FakePage(caption_visible=True, preview_visible=True)
    page.file_selected = True
    page.media_filename = "clip.mp4"
    page.input_removed = True
    page.file_count = 0
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    caption = "  Nail art  #nailart ✨ Tiếng Việt 😀  "
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), caption,
        resume_existing_upload=True, allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert page.select_count == 0
    assert page.reads_after_input_removal == 0
    assert page.goto_calls == 0
    assert page.caption == caption
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_empty_composer_selects_exact_job_file_before_file_selected(monkeypatch, tmp_path):
    page = FakePage(caption_visible=True)
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    events = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        on_composer_empty=lambda _at: events.append("composer_empty"),
        on_file_selection_started=lambda _at: events.append("selection_started"),
        on_file_injected=lambda _at: events.append("file_selected"),
        allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert events == ["composer_empty", "selection_started", "file_selected"]
    assert page.select_count == 1
    assert page.file_identity == {"name": "clip.mp4", "size": 2048}
    assert page.click_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", ["video/*", ".mp4,.mov"])
async def test_video_input_accept_mime_and_extension_forms_are_recognized(accept):
    page = FakePage()
    page.file_accepts = [accept]
    page.input_visible = False

    video_input = await GenLoginClient._find_video_input(page, timeout=10)

    assert video_input.index == 0
    assert page.picker_button_clicks == 0


@pytest.mark.asyncio
async def test_upload_diagnostics_keep_only_safe_page_and_input_metadata():
    page = FakePage()
    page.url = "https://www.tiktok.com/tiktokstudio/upload?session=private"
    page.input_visible = False

    details = await GenLoginClient._safe_tiktok_page_diagnostics(page, "needs_login")

    assert details == {
        "url_path": "/tiktokstudio/upload",
        "page_title": "TikTok Studio",
        "login_state": "needs_login",
        "file_input_count": 1,
        "file_inputs": [{"accept": "video/*", "visible": False, "enabled": True}],
    }
    assert "session" not in str(details)
    assert "cookie" not in str(details).lower()


@pytest.mark.asyncio
async def test_file_input_attached_after_video_picker_click_is_used_once(monkeypatch, tmp_path):
    page = FakePage()
    page.file_count = 0
    page.file_accepts = []
    page.file_after_picker_click = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    events = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        on_file_picker_opened=lambda _at: events.append("picker_opened"),
        on_file_selection_method=lambda method: events.append(("selection_method", method)),
        on_file_injected=lambda _at: events.append("file_selected"),
        allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert events == ["picker_opened", ("selection_method", "playwright_set_input_files_after_picker"),
                      "file_selected"]
    assert page.picker_button_clicks == 1
    assert page.select_count == 1
    assert page.selected_input_index == 0
    assert page.goto_calls == 0
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_hidden_video_input_prefers_visible_tiktok_picker(monkeypatch, tmp_path):
    page = FakePage()
    page.input_visible = False
    page.file_chooser_on_click = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    events = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        on_file_picker_opened=lambda _at: events.append("picker_opened"),
        on_file_selection_method=lambda method: events.append(("selection_method", method)),
        on_file_injected=lambda _at: events.append("file_selected"),
        allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert events == ["picker_opened", ("selection_method", "playwright_file_chooser"), "file_selected"]
    assert page.picker_button_clicks == 1
    assert page.select_count == 1
    assert page.selected_input_index == 0
    assert page.goto_calls == 0
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_file_chooser_event_is_used_when_no_input_exists_yet(monkeypatch, tmp_path):
    page = FakePage()
    page.file_count = 0
    page.file_accepts = []
    page.file_chooser_on_click = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    events = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        on_file_picker_opened=lambda _at: events.append("picker_opened"),
        on_file_selection_method=lambda method: events.append(("selection_method", method)),
        on_file_injected=lambda _at: events.append("file_selected"),
        allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert events == ["picker_opened", ("selection_method", "playwright_file_chooser"), "file_selected"]
    assert page.picker_button_clicks == 1
    assert page.select_count == 1
    assert page.goto_calls == 0
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_image_input_is_never_selected_as_video_picker(monkeypatch, tmp_path):
    page = FakePage()
    page.file_accepts = ["image/*"]
    page.picker_button_visible = False
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption", allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "picker"
    assert result["reason"] == "picker_not_found"
    assert page.select_count == 0
    assert page.goto_calls == 1
    assert result["upload_page_reset"] is True
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_video_input_is_selected_when_image_and_video_inputs_coexist(monkeypatch, tmp_path):
    page = FakePage()
    page.file_count = 2
    page.file_accepts = ["image/*", ".mp4,.mov"]
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption", allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert page.selected_input_index == 1
    assert page.select_count == 1
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_multiple_video_inputs_stop_without_guessing_or_selecting(monkeypatch, tmp_path):
    page = FakePage()
    page.file_count = 2
    page.file_accepts = ["video/*", "video/mp4"]
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption", allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "picker"
    assert result["reason"] == "picker_ambiguous"
    assert page.select_count == 0
    assert page.picker_button_clicks == 0
    assert page.click_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "body", "reason"),
    [
        ("https://www.tiktok.com/login", "", "needs_login"),
        ("https://www.tiktok.com/tiktokstudio/upload", "Security verification", "challenge"),
        ("https://verify.tiktok.com/verify", "", "challenge"),
    ],
)
async def test_login_or_challenge_stops_before_navigation_or_file_selection(
    monkeypatch, tmp_path, url, body, reason,
):
    page = FakePage()
    page.url = url
    page.body_text = body
    install_playwright_fake(monkeypatch, page)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption", allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "profile"
    assert result["reason"] == reason
    assert page.goto_calls == 0
    assert page.select_count == 0
    assert page.picker_button_clicks == 0
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_composer_with_different_video_stops_without_replacing_it(monkeypatch, tmp_path):
    page = FakePage(preview_visible=True)
    page.media_filename = "other-video.mp4"
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    selected = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        on_file_injected=lambda _at: selected.append(True), allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "upload"
    assert page.select_count == 0
    assert selected == []
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_unrelated_tiktok_studio_promo_video_is_not_treated_as_composer_media():
    page = PageWithTikTokPromoVideo()
    assert await GenLoginClient._has_media_preview(page) is False


@pytest.mark.asyncio
async def test_tiktok_local_blob_video_preview_confirms_selected_media():
    page = PageWithTikTokBlobPreview()
    assert await GenLoginClient._has_media_preview(page) is True


@pytest.mark.asyncio
async def test_exact_filename_and_tiktok_uploaded_status_confirm_file(monkeypatch, tmp_path):
    page = FakePage()
    page.hide_preview_after_selection = True
    page.show_upload_status_on_file_selection = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption", allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert page.caption == "exact caption"
    assert page.select_count == 1
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_late_uploaded_receipt_during_caption_wait_confirms_media(monkeypatch, tmp_path):
    page = FakePage()
    page.hide_preview_after_selection = True
    page.show_upload_status_after_caption = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    milestones = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "YouTube exact title",
        on_caption_confirmed=lambda _at: milestones.append("caption_confirmed"),
        on_upload_complete=lambda _at: milestones.append("upload_complete"),
        on_publish_intent=lambda _at: milestones.append("publish_intent"),
        allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert page.caption == "YouTube exact title"
    assert milestones == ["caption_confirmed", "upload_complete"]
    assert page.select_count == 1
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_caption_editor_alone_does_not_resume_as_uploaded_media(monkeypatch, tmp_path):
    page = FakePage(caption_visible=True, preview_visible=False)
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    resumed = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        resume_existing_upload=True,
        on_upload_resumed=lambda _at: resumed.append(True), allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "upload"
    assert page.select_count == 0
    assert resumed == []
    assert page.caption == ""
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_exact_file_input_does_not_claim_tiktok_received_video(monkeypatch, tmp_path):
    page = FakePage(caption_visible=True, preview_visible=False, processing_remaining=2, post_enabled=False)
    page.file_selected = True
    page.processing_in_upload_context = False
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    milestones = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        resume_existing_upload=True,
        on_upload_resumed=lambda _at: milestones.append("file_selected"),
        on_tiktok_processing=lambda _at: milestones.append("tiktok_processing"),
        on_caption_confirmed=lambda _at: milestones.append("caption_confirmed"),
        on_upload_complete=lambda _at: milestones.append("upload_complete"),
        allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "upload"
    assert "Đã điền và xác minh caption" in result["message"]
    assert milestones == ["file_selected", "caption_confirmed"]
    assert page.caption == "exact caption"
    assert page.select_count == 0
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_caption_is_filled_but_never_published_without_tiktok_receipt(monkeypatch, tmp_path):
    page = FakePage(caption_visible=True, preview_visible=False, post_enabled=False)
    page.hide_preview_after_selection = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    events = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "YouTube exact title",
        on_caption_confirmed=lambda _at: events.append("caption_confirmed"),
        on_publish_intent=lambda _at: events.append("publish_intent"),
        allow_post_click=True,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "upload"
    assert "Đã điền và xác minh caption" in result["message"]
    assert page.caption == "YouTube exact title"
    assert events == ["caption_confirmed"]
    assert page.select_count == 1
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_job_file_caption_and_stable_enabled_post_button_confirm_upload(monkeypatch, tmp_path):
    page = FakePage(caption_visible=True, preview_visible=False)
    page.hide_preview_after_selection = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    milestones = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "YouTube exact title",
        on_caption_confirmed=lambda _at: milestones.append("caption_confirmed"),
        on_upload_complete=lambda _at: milestones.append("upload_complete"),
        on_publish_intent=lambda _at: milestones.append("publish_intent"),
        allow_post_click=False,
    )

    assert result["status"] == "ready_to_publish"
    assert page.caption == "YouTube exact title"
    assert milestones == ["caption_confirmed", "upload_complete"]
    assert page.select_count == 1
    assert page.click_count == 0


@pytest.mark.asyncio
async def test_upload_timeout_reports_unverified_tiktok_receipt_not_missing_file(monkeypatch, tmp_path):
    page = FakePage()
    page.composer_never_appears = True
    install_playwright_fake(monkeypatch, page)
    speed_up_waits(monkeypatch)
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    client = GenLoginClient()

    async def fake_run_profile(_profile_id):
        return "ws://127.0.0.1/mock"

    monkeypatch.setattr(client, "run_profile", fake_run_profile)
    milestones = []
    result = await client.upload_to_tiktok(
        "fake-profile", mock_video_path(tmp_path), "exact caption",
        on_file_injected=lambda _at: milestones.append("file_selected"),
        on_upload_complete=lambda _at: milestones.append("upload_complete"),
        allow_post_click=False,
    )

    assert result["status"] == "manual_review"
    assert result["stage"] == "upload"
    assert "TikTok chưa xác nhận nhận file và chưa thấy ô mô tả" in result["message"]
    assert milestones == ["file_selected"]
    assert page.select_count == 1
    assert page.click_count == 0


def mock_video_path(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"x" * 2048)
    return str(path)
