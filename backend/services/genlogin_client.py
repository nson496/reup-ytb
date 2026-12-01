"""GenLogin Local API adapter. Reads the installed API schema before selecting routes."""
import asyncio
import logging
import re
import time
from urllib.parse import quote, urlparse, urlunsplit

import httpx

from backend.core.config import settings

logger = logging.getLogger(__name__)
_MONOTONIC = time.monotonic
_ASYNC_SLEEP = asyncio.sleep


class GenLoginProfileDiscoveryError(RuntimeError):
    """A categorized failure reading profiles from the local GenLogin API."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class GenLoginClient:
    _profile_endpoints = {}

    def __init__(self, base_url: str | None = None, timeout: float = 15):
        self.base_url = (base_url or settings.GENLOGIN_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.headers = {"Authorization": f"Bearer {settings.GENLOGIN_API_TOKEN}"} if settings.GENLOGIN_API_TOKEN else {}

    async def _schema(self):
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            for path in ("/openapi.json", "/api-docs/openapi.json"):
                try:
                    response = await client.get(self.base_url + path)
                    if response.status_code == 200 and "paths" in response.json():
                        return response.json()
                except (httpx.HTTPError, ValueError):
                    continue
        return {}

    async def _request_profile_operation(self, profile_id: str, operation: str):
        schema = await self._schema()
        paths = schema.get("paths", {})
        # Use the running GenLogin version's OpenAPI description where available.
        candidates = []
        for path, methods in paths.items():
            if "profile" not in path.lower() or not isinstance(methods, dict):
                continue
            for method, spec in methods.items():
                text = (path + " " + str(spec.get("operationId", "")) + " " + str(spec.get("summary", ""))).lower()
                matches_operation = (any(name in text for name in ("run", "start", "open"))
                                     if operation in {"run", "start", "open"} else operation in text)
                if matches_operation and method.lower() in ({"post", "put"} if operation in {"run", "start", "open"} else {"get"}):
                    candidates.append((method.upper(), path))
        encoded_id = quote(str(profile_id), safe="")
        if operation in {"run", "start", "open"}:
            # GenLogin desktop's local API uses PUT with an empty JSON body.
            candidates.append(("PUT", f"/backend/profiles/{encoded_id}/start"))
            candidates += [(method, path) for path in (
                f"/backend/profiles/{encoded_id}/run", f"/backend/profiles/{encoded_id}/start",
                f"/profiles/{encoded_id}/run", f"/profiles/{encoded_id}/start",
                f"/backend/profiles/run/{encoded_id}", f"/profiles/run/{encoded_id}",
                f"/backend/profiles/start/{encoded_id}", f"/profiles/start/{encoded_id}")
                for method in ("PUT", "POST", "GET")]
        else:
            candidates += [("POST", f"/profiles/{encoded_id}/{operation}"),
                           ("POST", f"/backend/profiles/{encoded_id}/{operation}")]
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            last_error = None
            for method, path in candidates:
                url = self.base_url + path.replace("{profile_id}", quote(profile_id, safe='')).replace("{id}", quote(profile_id, safe=''))
                try:
                    response = await client.request(method, url, **({"json": {}} if method in {"PUT", "POST"} else {}))
                    if response.status_code == 404 or response.status_code == 405:
                        continue
                    response.raise_for_status()
                    return response.json()
                except (httpx.HTTPError, ValueError) as exc:
                    last_error = exc
            if isinstance(last_error, httpx.ConnectError):
                raise last_error
            reason = type(last_error).__name__ if last_error else "không tìm thấy endpoint"
            raise RuntimeError(f"GenLogin không cung cấp thao tác {operation} cho profile {profile_id} ({reason}).")

    @staticmethod
    def _find_ws_endpoint(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).lower() in {"wsendpoint", "ws_endpoint"} and isinstance(item, str) and item.startswith(("ws://", "wss://")):
                    return item
            for item in value.values():
                endpoint = GenLoginClient._find_ws_endpoint(item)
                if endpoint:
                    return endpoint
        elif isinstance(value, list):
            for item in value:
                endpoint = GenLoginClient._find_ws_endpoint(item)
                if endpoint:
                    return endpoint
        return None

    @staticmethod
    def _profile_rows(body):
        if isinstance(body, list):
            return body
        if not isinstance(body, dict):
            return None
        data = body.get("data", body)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("profiles", "lst_profile", "items"):
                if isinstance(data.get(key), list):
                    return data[key]
        return None

    @staticmethod
    def _profile_id(row):
        if not isinstance(row, dict):
            return None
        for key in ("id", "profile_id", "profileId"):
            if row.get(key) is not None:
                return str(row[key])
        return None

    async def _running_profiles_raw(self):
        """Read the installed Local API's running-profile list, without logging endpoint values."""
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            for route in ("/backend/profiles/running", "/profiles/running", "/profiles/active"):
                try:
                    response = await client.get(self.base_url + route)
                    if response.status_code in (404, 405):
                        continue
                    response.raise_for_status()
                    return self._profile_rows(response.json())
                except (httpx.HTTPError, ValueError):
                    continue
        return None

    async def _running_endpoint(self, profile_id: str):
        try:
            rows = await self._list_profiles_raw()
        except Exception:
            rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if self._profile_id(row) == str(profile_id):
                endpoint = self._find_ws_endpoint(row)
                if endpoint:
                    return endpoint
        # GenLogin 4.5.5 exposes active CDP endpoints on this collection route;
        # its per-ID /running/{id} routes return 404.
        for row in (await self._running_profiles_raw() or []):
            if self._profile_id(row) == str(profile_id):
                endpoint = self._find_ws_endpoint(row)
                if endpoint:
                    return endpoint
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            encoded_id = quote(str(profile_id), safe="")
            for route in (f"/backend/profiles/running/{encoded_id}", f"/profiles/running/{encoded_id}"):
                try:
                    response = await client.get(self.base_url + route)
                    if response.status_code in (404, 405):
                        continue
                    response.raise_for_status()
                    endpoint = self._find_ws_endpoint(response.json())
                    if endpoint:
                        return endpoint
                except (httpx.HTTPError, ValueError):
                    continue
        return None

    async def run_profile(self, profile_id: str) -> str:
        cache_key = (self.base_url, str(profile_id))
        if self._profile_endpoints.get(cache_key):
            return self._profile_endpoints[cache_key]
        # Reattach to an already-running profile after a backend restart.
        endpoint = await self._running_endpoint(profile_id)
        if endpoint:
            self._profile_endpoints[cache_key] = endpoint
            return endpoint
        try:
            result = await self._request_profile_operation(profile_id, "run")
        except httpx.ConnectError as exc:
            raise RuntimeError(f"Không kết nối được GenLogin tại {self.base_url}; ứng dụng phải chạy trên cùng máy với backend.") from exc
        endpoint = self._find_ws_endpoint(result)
        if not endpoint:
            raise RuntimeError("GenLogin không trả về wsEndpoint; kiểm tra phiên bản Local API và profile.")
        self._profile_endpoints[cache_key] = endpoint
        return endpoint

    async def _connect_to_profile(self, playwright, profile_id: str):
        """Connect to the profile, refresh a stale cached endpoint once, then stop safely."""
        cache_key = (self.base_url, str(profile_id))
        endpoint = await self.run_profile(profile_id)
        try:
            return await playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
        except Exception:
            self._profile_endpoints.pop(cache_key, None)
            endpoint = await self.run_profile(profile_id)
            try:
                return await playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
            except Exception as exc:
                self._profile_endpoints.pop(cache_key, None)
                raise RuntimeError(f"GenLogin profile {profile_id} chưa sẵn sàng để kết nối CDP ({type(exc).__name__}).") from exc

    async def _list_profiles_raw(self):
        schema = await self._schema()
        paths = schema.get("paths", {})
        paths_to_try = [p for p, m in paths.items() if "profile" in p.lower() and isinstance(m, dict) and "get" in m and "{" not in p]
        paths_to_try += ["/profiles/", "/backend/profiles"]
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            for path in paths_to_try:
                try:
                    response = await client.get(self.base_url + path)
                    if response.status_code in (404, 405):
                        continue
                    if response.status_code >= 400:
                        raise GenLoginProfileDiscoveryError(
                            "genlogin_http_error",
                            f"GenLogin Local API trả về HTTP {response.status_code} khi đọc danh sách profile.",
                        )
                    rows = self._profile_rows(response.json())
                    if rows is None:
                        raise GenLoginProfileDiscoveryError(
                            "genlogin_invalid_response",
                            "Cấu trúc response danh sách profile của GenLogin không đúng định dạng được hỗ trợ.",
                        )
                    return rows
                except httpx.ConnectError as exc:
                    raise GenLoginProfileDiscoveryError(
                        "genlogin_not_running", "Không kết nối được GenLogin Local API; hãy mở GenLogin rồi thử lại."
                    ) from exc
                except httpx.TimeoutException as exc:
                    raise GenLoginProfileDiscoveryError(
                        "genlogin_timeout", "GenLogin Local API timeout; hãy kiểm tra GenLogin rồi thử lại."
                    ) from exc
                except ValueError as exc:
                    raise GenLoginProfileDiscoveryError(
                        "genlogin_invalid_response", "GenLogin Local API trả JSON không hợp lệ khi đọc danh sách profile."
                    ) from exc
                except httpx.HTTPError as exc:
                    raise GenLoginProfileDiscoveryError(
                        "genlogin_http_error", f"Lỗi HTTP khi gọi GenLogin Local API ({type(exc).__name__})."
                    ) from exc
        raise GenLoginProfileDiscoveryError(
            "genlogin_route_not_found",
            f"Không tìm thấy route đọc profile trong GenLogin Local API ({self.base_url}); kiểm tra API docs GenLogin.",
        )

    async def list_profiles(self):
        """Return safe display fields only; never expose profile cookies/config."""
        profiles = await self._list_profiles_raw()
        try:
            running_rows = await self._running_profiles_raw()
        except Exception:
            running_rows = None
        running_ids = {self._profile_id(row) for row in (running_rows or []) if self._profile_id(row)}
        safe_profiles = []
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            profile_data = profile.get("profile_data") if isinstance(profile.get("profile_data"), dict) else {}
            metadata = profile.get("profile_metadata") if isinstance(profile.get("profile_metadata"), dict) else {}
            profile_id = self._profile_id(profile) or ""
            label = (profile.get("name") or profile.get("label") or profile.get("title")
                     or profile_data.get("name") or profile_data.get("label") or profile_data.get("title")
                     or metadata.get("name") or metadata.get("label") or "")
            safe_profiles.append({
                "profile_id": profile_id,
                "label": str(label),
                "status": profile.get("status") if profile.get("status") is not None else "unknown",
                "is_running": (True if profile_id in running_ids or bool(
                    profile.get("is_running") or profile.get("running") or self._find_ws_endpoint(profile))
                    else False if running_rows is not None else None),
            })
        if profiles and not safe_profiles:
            raise GenLoginProfileDiscoveryError(
                "genlogin_invalid_response", "GenLogin trả profile nhưng không có profile ID hợp lệ để hiển thị."
            )
        return safe_profiles

    @staticmethod
    async def _has_protection_interstitial(page):
        try:
            text = (await page.locator("body").inner_text(timeout=5000)).lower()
        except Exception:
            return False
        return any(marker in text for marker in (
            "captcha", "security verification", "verify it's you", "verify you are human",
            "confirm it's you", "robot check", "xác minh bảo mật", "xác minh danh tính"))

    @staticmethod
    async def _find_video_input(page, timeout=60000):
        video_inputs = page.locator('input[type="file"][accept*="video"]')
        try:
            await video_inputs.first.wait_for(state="attached", timeout=timeout)
            return video_inputs.first
        except Exception:
            all_inputs = page.locator('input[type="file"]')
            if await all_inputs.count() != 1:
                raise RuntimeError("Không nhận diện được duy nhất ô file video.")
            await all_inputs.first.wait_for(state="attached", timeout=timeout)
            return all_inputs.first

    @staticmethod
    async def _upload_surface(page):
        main = page.get_by_role("main")
        return main.first if await main.count() == 1 else page

    @staticmethod
    async def _caption_box(surface):
        # TikTok's upload caption uses Draft.js in the current UI. Only consider
        # caption-specific editors; never pick an unrelated comment/search textarea.
        selector = (
            '.caption-editor [contenteditable="true"], '
            '.DraftEditor-root [contenteditable="true"], '
            '.public-DraftEditor-content[contenteditable="true"], '
            '[data-testid*="caption" i] [contenteditable="true"], '
            '[contenteditable="true"][aria-label*="caption" i], '
            '[contenteditable="true"][data-placeholder*="caption" i], '
            '.caption-editor textarea, '
            'textarea[aria-label*="caption" i], textarea[placeholder*="caption" i], '
            'textarea[name*="caption" i]'
        )
        candidates = surface.locator(selector)
        if await candidates.count() != 1:
            return None
        candidate = candidates.first
        return candidate if await candidate.is_visible() else None

    async def _fill_caption(self, caption_box, caption, surface):
        await caption_box.click()
        focused = await caption_box.evaluate(
            "el => document.activeElement === el || el.contains(document.activeElement)"
        )
        if not focused:
            raise RuntimeError("Không xác nhận được focus đang ở đúng ô caption TikTok; đã dừng trước khi nhập.")
        await surface.page.keyboard.press('ControlOrMeta+A')
        await surface.page.keyboard.press('Backspace')
        await surface.page.keyboard.insert_text(caption)
        current = await self._locator_value(caption_box)
        if current != caption:
            raise RuntimeError("Caption TikTok không khớp nguyên văn sau khi nhập; đã dừng trước khi bấm Đăng.")


    @staticmethod
    async def _locator_value(locator):
        return await locator.evaluate("el => ('value' in el ? el.value : el.innerText)")

    @staticmethod
    async def _processing_visible(surface):
        candidates = [surface.locator('[role="progressbar"]'), surface.locator('[aria-busy="true"]'),
                      surface.locator('[data-testid*="progress"]'),
                      surface.get_by_text(re.compile(r"(uploading|processing video|upload in progress|đang tải lên|đang xử lý video)", re.I))]
        for locator in candidates:
            for index in range(await locator.count()):
                if await locator.nth(index).is_visible():
                    return True
        return False

    @staticmethod
    async def _post_button(surface):
        button = surface.get_by_role("button", name=re.compile(r"^(Post|Đăng|Publish)$", re.I))
        return button.first if await button.count() == 1 else None

    @staticmethod
    async def _public_video_url(page, surface):
        if "/video/" in page.url:
            return page.url
        links = surface.locator('a[href*="/video/"]')
        for index in range(await links.count()):
            href = await links.nth(index).get_attribute("href")
            if href and "/video/" in href and ("tiktok.com/" in href or href.startswith("/@")):
                candidate = href if href.startswith("http") else "https://www.tiktok.com" + href
                parsed = urlparse(candidate)
                if parsed.hostname in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}:
                    return urlunsplit(("https", "www.tiktok.com", parsed.path, "", ""))
        return None

    @staticmethod
    def _is_tiktok_upload_page(page):
        parsed = urlparse(page.url)
        return (parsed.hostname in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}
                and parsed.path.rstrip("/").lower() == "/upload")

    @classmethod
    async def _open_tiktok_upload_page(cls, browser):
        if not browser.contexts:
            raise RuntimeError("GenLogin profile đã chạy nhưng chưa có browser context.")
        context = browser.contexts[0]
        pages = list(context.pages)
        page = next((candidate for candidate in pages if cls._is_tiktok_upload_page(candidate)), None)
        if page is None:
            page = next((candidate for candidate in pages
                         if urlparse(candidate.url).hostname in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}), None)
        if page is None:
            page = await context.new_page()
        if not cls._is_tiktok_upload_page(page):
            await page.goto("https://www.tiktok.com/upload", wait_until="domcontentloaded", timeout=30000)
        if not cls._is_tiktok_upload_page(page):
            raise RuntimeError("TikTok chuyển hướng khỏi /upload; không xác nhận được đúng trang upload.")
        await page.bring_to_front()
        return page

    async def prepare_tiktok_tab(self, profile_id: str):
        """Start/reuse the requested profile and leave a TikTok upload tab ready."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Thiếu Playwright. Cài dependencies bằng pip install -r requirements.txt.") from exc
        async with async_playwright() as p:
            browser = await self._connect_to_profile(p, profile_id)
            page = await self._open_tiktok_upload_page(browser)
            if await self._has_protection_interstitial(page):
                return {"status": "manual_review", "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật; cần người dùng xử lý thủ công."}
            try:
                await self._find_video_input(page, timeout=60000)
            except Exception as exc:
                return {"status": "manual_review", "message": f"Không tìm thấy ô chọn video trên trang TikTok upload ({type(exc).__name__}); kiểm tra đăng nhập hoặc giao diện profile."}
            return {"status": "ready", "message": "Profile đang mở và tab TikTok upload đã sẵn sàng."}

    async def upload_to_tiktok(self, profile_id: str, file_path: str, caption: str,
                               on_post_clicked=None, on_file_injected=None, on_post_ready=None,
                               on_tiktok_processing=None, on_upload_ready=None,
                               on_publish_intent=None, allow_post_click=True):
        """Select one file, verify TikTok processing and caption, and click at most once."""
        if settings.EFFECTIVE_DRY_RUN:
            return {"status": "dry_run", "message": "Dry-Run đang bật; GenLogin không được mở và nút Đăng không được bấm."}
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Thiếu Playwright. Cài dependencies bằng pip install -r requirements.txt.") from exc
        async with async_playwright() as p:
            browser = await self._connect_to_profile(p, profile_id)
            try:
                page = await self._open_tiktok_upload_page(browser)
                if await self._has_protection_interstitial(page):
                    return {"status": "manual_review", "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật; không tự động tiếp tục."}
                surface = await self._upload_surface(page)
                try:
                    file_input = await self._find_video_input(page, timeout=60000)
                except Exception:
                    return {"status": "manual_review", "message": "Không nhận diện được ô chọn video; kiểm tra đăng nhập và giao diện TikTok."}
                if await file_input.evaluate("el => Boolean(el.files && el.files.length)"):
                    return {"status": "manual_review", "message": "Trang TikTok đã có file được chọn; không chọn file lần nữa."}
                await file_input.set_input_files(file_path)
                from datetime import datetime, timezone
                selected_at = datetime.now(timezone.utc)
                if on_file_injected:
                    on_file_injected(selected_at)
                selected_info = await file_input.evaluate("el => ({name: el.files?.[0]?.name || '', size: el.files?.[0]?.size || 0})")
                if not selected_info.get("size"):
                    return {"status": "manual_review", "message": "TikTok chưa xác nhận file đã được chọn; cần kiểm tra profile."}
                if on_tiktok_processing:
                    on_tiktok_processing(datetime.now(timezone.utc))

                caption_box = None
                field_deadline = _MONOTONIC() + 60
                while _MONOTONIC() < field_deadline:
                    if await self._has_protection_interstitial(page):
                        return {"status": "manual_review", "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật sau khi chọn file."}
                    caption_box = await self._caption_box(surface)
                    if caption_box:
                        break
                    await _ASYNC_SLEEP(0.5)
                if caption_box is None:
                    return {"status": "manual_review", "message": "Không xác định được duy nhất ô caption trong form upload TikTok."}
                try:
                    await self._fill_caption(caption_box, caption, surface)
                except Exception as exc:
                    return {"status": "manual_review", "message":
                            f"Không thể nhập và xác minh nguyên văn caption trong đúng editor ({type(exc).__name__}): {exc}"}

                if await self._locator_value(caption_box) != caption:
                    return {"status": "manual_review", "message": "Caption trên TikTok không khớp chính xác với caption dự kiến."}

                ready_deadline = _MONOTONIC() + 180
                stable_ready_checks = 0
                post_button = None
                while _MONOTONIC() < ready_deadline:
                    if await self._has_protection_interstitial(page):
                        return {"status": "manual_review", "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật trong lúc xử lý file."}
                    post_button = await self._post_button(surface)
                    ready = (post_button is not None and await post_button.is_visible() and
                             await post_button.is_enabled() and not await self._processing_visible(surface) and
                             await self._locator_value(caption_box) == caption and
                             await file_input.evaluate("el => Boolean(el.files && el.files[0] && el.files[0].size > 0)"))
                    stable_ready_checks = stable_ready_checks + 1 if ready else 0
                    if stable_ready_checks >= 3:
                        break
                    await _ASYNC_SLEEP(1)
                if stable_ready_checks < 3:
                    return {"status": "manual_review", "message": "Hết thời gian chờ TikTok xử lý xong file hoặc nút Đăng chưa sẵn sàng; không bấm."}

                post_ready_at = datetime.now(timezone.utc)
                if on_upload_ready:
                    on_upload_ready(post_ready_at)
                if on_post_ready:
                    on_post_ready(post_ready_at)
                if not allow_post_click:
                    return {"status": "ready_to_publish", "message": "File và caption đã sẵn sàng; cấu hình không cho phép tự bấm Đăng."}

                # Recheck unique button state immediately before the single click.
                post_button = await self._post_button(surface)
                if post_button is None or not await post_button.is_visible() or not await post_button.is_enabled():
                    return {"status": "manual_review", "message": "Nút Đăng không còn duy nhất, hiển thị hoặc bật; không bấm."}
                if await self._locator_value(caption_box) != caption:
                    return {"status": "manual_review", "message": "Caption TikTok đã thay đổi hoặc không còn khớp; không bấm Đăng."}
                if on_publish_intent is None:
                    return {"status": "manual_review", "message": "Không có bộ ghi trạng thái bền vững trước khi bấm Đăng; đã dừng an toàn."}
                if on_publish_intent:
                    on_publish_intent(datetime.now(timezone.utc))
                await post_button.click(timeout=30000)
                clicked_at = datetime.now(timezone.utc)
                if on_post_clicked:
                    on_post_clicked(clicked_at)
                result_deadline = _MONOTONIC() + 30
                verification_url = None
                while _MONOTONIC() < result_deadline:
                    verification_url = await self._public_video_url(page, surface)
                    if verification_url:
                        break
                    await _ASYNC_SLEEP(1)
                post_match = re.search(r"/video/(\d+)(?:/|$)", urlparse(verification_url).path) if verification_url else None
                return {"status": "sent_pending_verification",
                    "message": "Đã bấm Đăng đúng một lần; đang chờ xác minh độc lập bài công khai.",
                    "clicked_at": clicked_at, "verification_url": verification_url,
                    "tiktok_video_id": post_match.group(1) if post_match else None}
            finally:
                # The GenLogin browser/profile belongs to the user and stays open.
                pass
