"""GenLogin Local API adapter. Reads the installed API schema before selecting routes."""
import asyncio
import logging
import os
import re
import time
from urllib.parse import quote, urlparse, urlunsplit

import httpx

from backend.core.config import settings

logger = logging.getLogger(__name__)
_MONOTONIC = time.monotonic
_ASYNC_SLEEP = asyncio.sleep
TIKTOK_STUDIO_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload"


class TikTokVideoPickerNotFound(RuntimeError):
    """No TikTok video-specific input or picker could be identified safely."""


class TikTokVideoPickerAmbiguous(RuntimeError):
    """More than one TikTok video input is present; selecting one would be unsafe."""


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

    @classmethod
    async def _tiktok_gate_state(cls, page):
        """Return a safe gate category without recording page content or credentials."""
        parsed = urlparse(page.url)
        path = parsed.path.lower()
        if any(marker in path for marker in ("/login", "/signup", "/passport/login")):
            return "needs_login"
        if re.search(r"/(?:captcha|verify|challenge)(?:/|$)", path):
            return "challenge"
        if await cls._has_protection_interstitial(page):
            return "challenge"
        try:
            password_fields = await page.locator('input[type="password"]').count()
            login_buttons = page.get_by_role(
                "button", name=re.compile(r"^(log\s*in|sign\s*in|đăng nhập)$", re.I)
            )
            if password_fields and await login_buttons.count():
                return "needs_login"
        except Exception:
            pass
        return None

    @staticmethod
    def _accepts_video_file(accept):
        """Recognize TikTok video MIME accepts and explicit video extensions."""
        video_extensions = {
            ".mp4", ".mov", ".m4v", ".webm", ".mpeg", ".mpg", ".mkv", ".avi", ".3gp",
        }
        tokens = [token.strip().casefold() for token in (accept or "").split(",") if token.strip()]
        return any(token == "video/*" or token.startswith("video/") or token in video_extensions
                   for token in tokens)

    @classmethod
    async def _file_input_diagnostics(cls, page):
        """Return non-sensitive metadata only; never inspect selected file contents."""
        inputs = page.locator('input[type="file"]')
        rows = []
        for index in range(await inputs.count()):
            item = inputs.nth(index)
            try:
                accept = (await item.get_attribute("accept")) or ""
                visible = await item.is_visible()
                enabled = await item.is_enabled()
            except Exception:
                continue
            rows.append({"index": index, "accept": accept[:100], "visible": visible, "enabled": enabled})
        return rows

    @classmethod
    async def _safe_tiktok_page_diagnostics(cls, page, gate_state=None):
        """Capture upload-page metadata without query strings, media names, or account text."""
        parsed = urlparse(page.url)
        path = parsed.path.rstrip("/").lower()
        safe_path = path if path in {"/upload", "/tiktokstudio/upload"} else "other_tiktok_path"
        try:
            page_title = (await page.title()).strip().casefold()
        except Exception:
            page_title = ""
        safe_title = ("TikTok Studio" if page_title == "tiktok studio" else
                      "TikTok" if page_title == "tiktok" else "nonstandard_or_unavailable")
        inputs = await cls._file_input_diagnostics(page)
        return {
            "url_path": safe_path,
            "page_title": safe_title,
            "login_state": gate_state or "no_gate_detected",
            "file_input_count": len(inputs),
            "file_inputs": [
                {"accept": row["accept"], "visible": row["visible"], "enabled": row["enabled"]}
                for row in inputs
            ],
        }

    @classmethod
    async def _find_video_input(cls, page, timeout=60000):
        deadline = _MONOTONIC() + max(0, timeout) / 1000
        diagnostics = []
        while True:
            inputs = page.locator('input[type="file"]')
            video_inputs = []
            diagnostics = await cls._file_input_diagnostics(page)
            for item in diagnostics:
                if cls._accepts_video_file(item["accept"]) and item["enabled"]:
                    video_inputs.append(inputs.nth(item["index"]))
            if len(video_inputs) > 1:
                raise TikTokVideoPickerAmbiguous(
                    "TikTok có nhiều input nhận video; không thể chọn an toàn."
                )
            if video_inputs:
                # Hidden but attached/enabled video inputs are supported by Playwright.
                return video_inputs[0]
            remaining = deadline - _MONOTONIC()
            if remaining <= 0:
                summary = ", ".join(
                    f"accept={row['accept'] or '(trống)'}/visible={row['visible']}/enabled={row['enabled']}"
                    for row in diagnostics
                ) or "không có input[type=file]"
                raise TikTokVideoPickerNotFound(
                    f"Không tìm thấy input dành cho video sau khi chờ; {summary}."
                )
            await _ASYNC_SLEEP(min(0.25, remaining))

    @classmethod
    async def _wait_for_video_picker_control(cls, page, timeout=20000):
        """Wait for TikTok Studio hydration to expose a video input or picker button."""
        deadline = _MONOTONIC() + max(0, timeout) / 1000
        last_diagnostics = []
        while True:
            last_diagnostics = await cls._file_input_diagnostics(page)
            video_inputs = []
            inputs = page.locator('input[type="file"]')
            for item in last_diagnostics:
                if cls._accepts_video_file(item["accept"]) and item["enabled"]:
                    video_inputs.append(inputs.nth(item["index"]))
            if len(video_inputs) > 1:
                raise TikTokVideoPickerAmbiguous(
                    "TikTok có nhiều input nhận video; không thể chọn an toàn."
                )
            if video_inputs:
                return video_inputs[0], None
            trigger = await cls._video_picker_trigger(page)
            if trigger is not None:
                return None, trigger
            remaining = deadline - _MONOTONIC()
            if remaining <= 0:
                summary = ", ".join(
                    f"accept={row['accept'] or '(trống)'}/visible={row['visible']}/enabled={row['enabled']}"
                    for row in last_diagnostics
                ) or "không có input[type=file]"
                raise TikTokVideoPickerNotFound(
                    f"Trang TikTok upload chưa hiện input video hoặc nút Select video sau khi chờ; {summary}."
                )
            await _ASYNC_SLEEP(min(0.25, remaining))

    @staticmethod
    def _video_picker_button_name():
        # TikTok Studio's observed upload button is "Select video". Exclude the
        # generic "Upload" control, which is not evidence of a video picker.
        return re.compile(
            r"^(select|choose|browse)\s+(?:a\s+)?video$|^upload\s+video$|^(chọn|tải)\s+video$",
            re.I,
        )

    @classmethod
    async def _video_picker_trigger(cls, page):
        button_candidates = page.get_by_role("button", name=cls._video_picker_button_name())
        buttons = []
        for index in range(await button_candidates.count()):
            button = button_candidates.nth(index)
            if await button.is_visible() and await button.is_enabled():
                buttons.append(button)
        if len(buttons) > 1:
            raise TikTokVideoPickerAmbiguous("Có nhiều nút chọn video; dừng để tránh chọn nhầm.")
        if buttons:
            return buttons[0]

        # Some Studio layouts use a visible label instead of a button. Only
        # accept a label whose complete text names a video picker.
        labels = page.locator("label")
        label_matches = []
        name = cls._video_picker_button_name()
        for index in range(await labels.count()):
            label = labels.nth(index)
            try:
                text = (await label.inner_text()).strip()
                if name.fullmatch(text) and await label.is_visible() and await label.is_enabled():
                    label_matches.append(label)
            except Exception:
                continue
        if len(label_matches) > 1:
            raise TikTokVideoPickerAmbiguous("Có nhiều nhãn chọn video; dừng để tránh chọn nhầm.")
        return label_matches[0] if label_matches else None

    @classmethod
    async def _set_job_video_file(cls, page, file_path, file_input, on_picker_opened=None):
        # TikTok Studio exposes an enabled hidden input alongside its visible
        # "Select video" control. Prefer the real UI path in that case so the
        # site's React upload flow receives the file-chooser event. Directly
        # assigning the hidden input can appear successful to Playwright while
        # Studio never starts its upload state machine.
        if file_input is not None and await file_input.is_visible():
            await file_input.set_input_files(file_path)
            return file_input, "playwright_set_input_files"

        trigger = await cls._video_picker_trigger(page)
        if trigger is None and file_input is not None:
            # Some localized/variant layouts have no identifiable button. The
            # attached enabled video input remains a safe, single fallback.
            await file_input.set_input_files(file_path)
            return file_input, "playwright_set_input_files_hidden_fallback"
        if trigger is None:
            details = await cls._file_input_diagnostics(page)
            summary = ", ".join(
                f"accept={row['accept'] or '(trống)'}/visible={row['visible']}/enabled={row['enabled']}"
                for row in details
            ) or "không có input[type=file]"
            raise TikTokVideoPickerNotFound(
                f"Không tìm thấy input video hoặc nút/nhãn chọn video; {summary}."
            )

        try:
            async with page.expect_file_chooser(timeout=5000) as chooser_info:
                await trigger.click()
            chooser = await chooser_info.value
            if on_picker_opened:
                on_picker_opened()
            await chooser.set_files(file_path)
            return chooser.element, "playwright_file_chooser"
        except Exception as exc:
            # Some Studio versions attach their hidden input only after the
            # button click instead of raising a native chooser event. In that
            # case, use the exact existing/new video input once. Never perform
            # both chooser.set_files and set_input_files for the same job.
            if type(exc).__name__ not in {"TimeoutError", "TimeoutErrorImpl"}:
                raise
            late_input = file_input
            if late_input is None:
                late_input = await cls._find_video_input(page, timeout=1500)
            if on_picker_opened:
                on_picker_opened()
            await late_input.set_input_files(file_path)
            return late_input, "playwright_set_input_files_after_picker"

    @staticmethod
    async def _upload_surface(page):
        main = page.get_by_role("main")
        return main.first if await main.count() == 1 else page

    @staticmethod
    def _caption_candidates(surface):
        # TikTok's upload caption uses Draft.js in the current UI. Only consider
        # caption-specific editors; never pick an unrelated comment/search textarea.
        selector = (
            '.caption-editor [contenteditable="true"], '
            '.DraftEditor-root [contenteditable="true"], '
            '.public-DraftEditor-content[contenteditable="true"], '
            '[data-testid*="caption" i] [contenteditable="true"], '
            '[data-e2e*="caption" i] [contenteditable="true"], '
            '[data-e2e*="description" i] [contenteditable="true"], '
            '[contenteditable="true"][aria-label*="caption" i], '
            '[contenteditable="true"][aria-label*="describe your video" i], '
            '[contenteditable="true"][aria-label*="video description" i], '
            '[contenteditable="true"][data-placeholder*="caption" i], '
            '[contenteditable="true"][data-placeholder*="describe your video" i], '
            '[contenteditable="true"][data-placeholder*="video description" i], '
            '[contenteditable="true"][data-placeholder*="mô tả video" i], '
            '.caption-editor textarea, '
            'textarea[aria-label*="caption" i], textarea[placeholder*="caption" i], '
            'textarea[placeholder*="describe your video" i], '
            'textarea[placeholder*="video description" i], '
            'textarea[name*="caption" i]'
        )
        return surface.locator(selector)

    @classmethod
    async def _caption_box(cls, surface):
        candidates = cls._caption_candidates(surface)
        if await candidates.count() != 1:
            return None
        candidate = candidates.first
        return candidate if await candidate.is_visible() else None

    @classmethod
    async def _caption_editor_visible(cls, surface):
        candidates = cls._caption_candidates(surface)
        for index in range(await candidates.count()):
            if await candidates.nth(index).is_visible():
                return True
        return False

    async def _fill_caption(self, caption_box, caption, page):
        await caption_box.click()
        focused = await caption_box.evaluate(
            "el => document.activeElement === el || el.contains(document.activeElement)"
        )
        if not focused:
            raise RuntimeError("Không xác nhận được focus đang ở đúng ô caption TikTok; đã dừng trước khi nhập.")
        # Playwright fill dispatches the input/change events React editors need
        # in one operation. Keep keyboard fallback for older/custom locators.
        fill = getattr(caption_box, "fill", None)
        if fill is not None:
            await fill(caption, timeout=5000)
        else:
            await page.keyboard.press('ControlOrMeta+A')
            await page.keyboard.press('Backspace')
            await page.keyboard.insert_text(caption)
        current = await self._locator_value(caption_box)
        if current != caption:
            raise RuntimeError("Caption TikTok không khớp nguyên văn sau khi nhập; đã dừng trước khi bấm Đăng.")


    @staticmethod
    async def _locator_value(locator):
        return await locator.evaluate("el => ('value' in el ? el.value : el.innerText)")

    @staticmethod
    async def _processing_visible(surface):
        # Generic page-level busy/progress indicators can belong to unrelated
        # TikTok UI. Only count indicators inside an upload/media container.
        upload_scope = (
            "[data-testid*='upload-progress' i], [data-e2e*='upload-progress' i], "
            "[data-testid*='video-preview' i], [data-testid*='upload-preview' i], "
            "[data-e2e*='video-upload' i], [class*='upload-progress' i], "
            "[class*='upload-video-card' i], [class*='video-preview' i], [class*='file-card' i]"
        )
        upload_scope_js = upload_scope.replace("'", "\\'")
        candidates = [
            surface.locator(f"{upload_scope} [role='progressbar'], {upload_scope}[role='progressbar']"),
            surface.locator(f"{upload_scope} [aria-busy='true'], {upload_scope}[aria-busy='true']"),
            surface.locator(f"{upload_scope} [data-testid*='progress' i], {upload_scope}[data-testid*='progress' i]"),
            surface.locator(f"{upload_scope} [class*='progress' i], {upload_scope}[class*='progress' i]"),
            surface.get_by_text(re.compile(r"(uploading|processing video|upload in progress|đang tải lên|đang xử lý video)", re.I)),
        ]
        for locator in candidates:
            for index in range(await locator.count()):
                item = locator.nth(index)
                if not await item.is_visible():
                    continue
                try:
                    if await item.evaluate(
                        f"el => Boolean(el.closest('{upload_scope_js}'))"
                    ):
                        return True
                except Exception:
                    # Explicit upload-scoped selectors above are sufficient even
                    # when a detached indicator cannot be inspected again.
                    if locator is not candidates[-1]:
                        return True
        return False

    @staticmethod
    async def _selected_file_identity(file_input):
        """Read the selected file's browser name and size without retaining its path."""
        try:
            return await file_input.evaluate(
                """el => {
                    const file = el.files && el.files.length === 1 ? el.files[0] : null;
                    return file ? {name: file.name, size: file.size} : null;
                }"""
            )
        except Exception:
            # TikTok can remove its input as soon as the change event is handled.
            return None

    @staticmethod
    async def _selected_file_count(file_input):
        if file_input is None:
            return 0
        try:
            return await file_input.evaluate("el => el.files ? el.files.length : 0")
        except Exception:
            return None

    @staticmethod
    def _expected_file_identity(file_path):
        return {"name": os.path.basename(file_path), "size": os.path.getsize(file_path)}

    @staticmethod
    def _identity_matches(candidate, expected):
        return bool(candidate and expected and
                    candidate.get("name", "").casefold() == expected["name"].casefold() and
                    int(candidate.get("size", -1)) == expected["size"])

    @classmethod
    async def _media_card_matches_file(cls, surface, expected):
        """Only treat a TikTok media/file card as job media when its filename matches."""
        selectors = (
            "[data-file-name], [data-filename], [data-testid*='file' i], "
            "[data-testid*='video-preview' i], [data-testid*='upload-preview' i], "
            "[class*='upload-video-card' i], [class*='video-preview' i], [class*='file-card' i]"
        )
        candidates = surface.locator(selectors)
        expected_name = re.compile(
            rf"(?<![a-z0-9_.-]){re.escape(expected['name'].casefold())}(?![a-z0-9_.-])"
        )
        for index in range(await candidates.count()):
            item = candidates.nth(index)
            try:
                if not await item.is_visible():
                    continue
                details = await item.evaluate("""el => ({
                    name: el.getAttribute('data-file-name') || el.getAttribute('data-filename') || '',
                    label: el.getAttribute('aria-label') || '',
                    title: el.getAttribute('title') || '',
                    text: el.innerText || ''
                })""")
                visible_text = " ".join(str(value or "") for value in details.values()).casefold()
                if expected_name.search(visible_text):
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    async def _visible_file_upload_state(page, expected):
        """Read TikTok's visible filename/status pair without logging page text."""
        try:
            # The uploaded filename/status card can sit outside role=main in
            # some TikTok Studio layouts, so read the whole visible page text.
            page_text = await page.locator("body").inner_text(timeout=1000)
        except Exception:
            return None
        expected_name = expected.get("name", "")
        if not expected_name:
            return None
        name_start = page_text.casefold().find(expected_name.casefold())
        if name_start < 0:
            return None
        # Status text should be adjacent to this exact job filename; unrelated
        # page copy must not count as upload progress.
        nearby = page_text[max(0, name_start - 160):name_start + len(expected_name) + 160]
        if re.search(r"\b(uploaded|đã tải lên)\b", nearby, re.I):
            return "uploaded"
        if re.search(r"\b(uploading|processing|đang tải lên|đang xử lý)\b", nearby, re.I):
            return "processing"
        return None

    @staticmethod
    async def _has_media_preview(surface):
        """Detect media in TikTok's upload UI, excluding unrelated site videos/promos."""
        for selector in (
            "[data-testid*='video-preview' i]",
            "[data-testid*='upload-preview' i]",
            "[class*='upload-video-card' i]",
            "[class*='video-preview' i]",
            "[class*='file-card' i]",
            # TikTok Studio commonly renders the selected local clip with a
            # blob: URL. This is stronger evidence than an arbitrary <video>
            # element (which can be a marketing/promo asset elsewhere on page).
            "video[src^='blob:']",
            "video source[src^='blob:']",
        ):
            candidates = surface.locator(selector)
            for index in range(await candidates.count()):
                try:
                    if await candidates.nth(index).is_visible():
                        return True
                except Exception:
                    continue
        return False

    @classmethod
    async def _has_upload_composer(cls, page):
        """Require a real upload control/editor; the URL alone is not a composer."""
        try:
            surface = await cls._upload_surface(page)
            if await cls._caption_editor_visible(surface):
                return True
            if await cls._processing_visible(surface) or await cls._has_media_preview(surface):
                return True
            if cls._is_tiktok_upload_page(page):
                try:
                    await cls._wait_for_video_picker_control(page, timeout=0)
                    return True
                except (TikTokVideoPickerNotFound, TikTokVideoPickerAmbiguous):
                    return False
            return False
        except Exception:
            return False

    @staticmethod
    async def _unsaved_edit_prompt_visible(page):
        """Detect TikTok Studio's banner for an abandoned upload draft."""
        try:
            text = (await page.locator("body").inner_text(timeout=3000)).casefold()
        except Exception:
            return False
        return (("video you were editing wasn’t saved" in text or
                 "video you were editing wasn't saved" in text) and
                "continue editing?" in text)

    @classmethod
    async def _discard_unsaved_edit_prompt(cls, page, timeout=10000):
        """Clear only TikTok's explicit unsaved-edit banner before a fresh upload."""
        if not await cls._unsaved_edit_prompt_visible(page):
            return "not_present"
        candidates = page.get_by_role("button", name=re.compile(r"^Discard$", re.I))
        visible = []
        for index in range(await candidates.count()):
            button = candidates.nth(index)
            if await button.is_visible() and await button.is_enabled():
                visible.append(button)
        if len(visible) != 1:
            return "discard_button_ambiguous"
        await visible[0].click(timeout=5000)
        deadline = _MONOTONIC() + max(0, timeout) / 1000
        while _MONOTONIC() < deadline:
            if not await cls._unsaved_edit_prompt_visible(page):
                return "discarded"
            await _ASYNC_SLEEP(0.25)
        return "discard_prompt_still_visible"

    @classmethod
    async def _replace_existing_video(cls, page, file_path, on_picker_opened=None):
        """Replace the current TikTok composer media with the new job's file."""
        candidates = page.get_by_role(
            "button", name=re.compile(r"^(replace|replace video|thay thế|thay video)$", re.I)
        )
        visible = []
        for index in range(await candidates.count()):
            button = candidates.nth(index)
            if await button.is_visible() and await button.is_enabled():
                visible.append(button)
        if len(visible) != 1:
            raise TikTokVideoPickerNotFound(
                "TikTok đang có video cũ nhưng không thấy duy nhất một nút Replace để thay an toàn."
            )
        try:
            async with page.expect_file_chooser(timeout=7000) as chooser_info:
                await visible[0].click(timeout=5000)
            chooser = await chooser_info.value
            if on_picker_opened:
                on_picker_opened()
            await chooser.set_files(file_path)
            return chooser.element, "playwright_replace_file_chooser"
        except Exception as exc:
            if type(exc).__name__ not in {"TimeoutError", "TimeoutErrorImpl"}:
                raise
            # Replace may clear the old media and expose the normal Select video
            # control without a native chooser. Continue through that control once.
            file_input, _trigger = await cls._wait_for_video_picker_control(page, timeout=10000)
            if file_input is None:
                file_input = await cls._find_video_input(page, timeout=10000)
            if on_picker_opened:
                on_picker_opened()
            await file_input.set_input_files(file_path)
            return file_input, "playwright_replace_then_set_input_files"

    @staticmethod
    async def _post_now_confirmation_state(page):
        """Return (state, button) only for TikTok's explicit copyright-check dialog."""
        dialogs = page.get_by_role("dialog")
        visible_dialogs = []
        for index in range(await dialogs.count()):
            dialog = dialogs.nth(index)
            try:
                if await dialog.is_visible():
                    visible_dialogs.append(dialog)
            except Exception:
                continue
        if not visible_dialogs:
            return "none", None
        if len(visible_dialogs) != 1:
            return "unknown", None
        dialog = visible_dialogs[0]
        try:
            text = (await dialog.inner_text(timeout=1500)).casefold()
        except Exception:
            return "unknown", None
        title_matches = ("continue to post?" in text or "tiếp tục đăng?" in text)
        copyright_matches = ("copyright check is incomplete" in text or
                             "continue posting before the check is complete" in text or
                             "kiểm tra bản quyền chưa hoàn tất" in text or
                             "trước khi kiểm tra hoàn tất" in text)
        if not (title_matches and copyright_matches):
            return "unknown", None
        buttons = dialog.get_by_role("button", name=re.compile(r"^(Post now|Đăng ngay)$", re.I))
        if await buttons.count() != 1:
            return "unknown", None
        button = buttons.first
        if not await button.is_visible() or not await button.is_enabled():
            return "unknown", None
        return "post_now", button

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
    def _is_tiktok_domain(hostname):
        hostname = (hostname or "").casefold().rstrip(".")
        return hostname == "tiktok.com" or hostname.endswith(".tiktok.com")

    @staticmethod
    def _is_tiktok_upload_page(page):
        parsed = urlparse(page.url)
        return (parsed.hostname in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}
                and parsed.path.rstrip("/").lower() in {"/upload", "/tiktokstudio/upload"})

    @classmethod
    async def _open_tiktok_upload_page(cls, browser, *, allow_navigation=True):
        if not browser.contexts:
            raise RuntimeError("GenLogin profile đã chạy nhưng chưa có browser context.")
        context = browser.contexts[0]
        pages = list(context.pages)
        tiktok_pages = [candidate for candidate in pages
                        if cls._is_tiktok_domain(urlparse(candidate.url).hostname)]
        page = None
        for candidate in tiktok_pages:
            if await cls._has_upload_composer(candidate):
                page = candidate
                break
        if page is None:
            page = next((candidate for candidate in tiktok_pages if cls._is_tiktok_upload_page(candidate)), None)
        if page is None and tiktok_pages:
            page = tiktok_pages[0]
        if page is None and allow_navigation:
            page = await context.new_page()
        if page is None:
            return None
        # Never navigate away from a login or security challenge page.
        if await cls._tiktok_gate_state(page):
            await page.bring_to_front()
            return page
        if not cls._is_tiktok_upload_page(page) and not await cls._has_upload_composer(page) and allow_navigation:
            await page.goto(TIKTOK_STUDIO_UPLOAD_URL, wait_until="domcontentloaded", timeout=30000)
        if not cls._is_tiktok_upload_page(page) and not await cls._has_upload_composer(page) and allow_navigation:
            raise RuntimeError("TikTok chuyển hướng khỏi trang TikTok Studio upload; không xác nhận được đúng trang.")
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
            gate = await self._tiktok_gate_state(page)
            diagnostics = await self._safe_tiktok_page_diagnostics(page, gate)
            if gate == "challenge":
                return {"status": "manual_review", "stage": "profile", "reason": gate,
                        "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật; cần người dùng xử lý thủ công.",
                        "diagnostics": diagnostics}
            if gate == "needs_login":
                return {"status": "manual_review", "stage": "profile", "reason": gate,
                        "message": "TikTok chưa đăng nhập; cần người dùng đăng nhập thủ công trước khi chọn video.",
                        "diagnostics": diagnostics}
            try:
                unsaved_state = await self._discard_unsaved_edit_prompt(page)
            except Exception:
                unsaved_state = "discard_failed"
            if unsaved_state not in {"not_present", "discarded"}:
                return {"status": "manual_review", "stage": "picker", "reason": "unsaved_edit",
                        "message": "TikTok Studio có banner draft cũ nhưng không thể bấm duy nhất nút Discard; chưa chọn file job mới.",
                        "diagnostics": diagnostics}
            surface = await self._upload_surface(page)
            if await self._processing_visible(surface) or await self._has_media_preview(surface):
                return {"status": "ready", "stage": "media_present", "media_status": "unverified",
                        "message": "Đã thấy media/tiến trình trong composer TikTok; file job chưa được xác minh.",
                        "diagnostics": diagnostics}
            try:
                await self._wait_for_video_picker_control(page, timeout=20000)
            except TikTokVideoPickerNotFound:
                try:
                    trigger = await self._video_picker_trigger(page)
                except TikTokVideoPickerAmbiguous as exc:
                    return {"status": "manual_review", "stage": "picker", "reason": "picker_ambiguous",
                            "message": str(exc)}
                if trigger is None:
                    return {"status": "manual_review", "stage": "picker", "reason": "picker_not_found",
                            "message": "TikTok upload mở nhưng chưa tìm thấy input hoặc nút chọn video; chưa chọn file.",
                            "diagnostics": diagnostics}
                return {"status": "ready", "stage": "picker_available",
                        "message": "Composer TikTok đang mở; đã nhận diện nút chọn video, chưa chọn file.",
                        "diagnostics": diagnostics}
            except TikTokVideoPickerAmbiguous as exc:
                return {"status": "manual_review", "stage": "picker", "reason": "picker_ambiguous",
                        "message": str(exc), "diagnostics": diagnostics}
            return {"status": "ready", "stage": "picker_available",
                    "message": "Composer TikTok đang mở; đã nhận diện input video hoặc nút Select video, chưa chọn file.",
                    "diagnostics": diagnostics}

    async def _reset_tiktok_upload_page_after_failure(self, profile_id: str):
        """Reset a failed pre-publish composer so a later job starts cleanly."""
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await self._connect_to_profile(p, profile_id)
                page = await self._open_tiktok_upload_page(browser, allow_navigation=True)
                if page is None or await self._tiktok_gate_state(page):
                    return False
                await page.goto(TIKTOK_STUDIO_UPLOAD_URL, wait_until="domcontentloaded", timeout=30000)
                if not self._is_tiktok_upload_page(page):
                    return False
                await page.bring_to_front()
                return True
        except Exception as exc:
            logger.warning("Could not reset TikTok profile to upload page after a pre-publish error (%s)",
                           type(exc).__name__)
            return False

    async def upload_to_tiktok(self, profile_id: str, file_path: str, caption: str, *args, **kwargs):
        """Run one delivery and reset TikTok to a clean upload page after pre-publish errors."""
        publish_intent_recorded = False
        publish_callback = kwargs.get("on_publish_intent")
        if publish_callback:
            def track_publish_intent(*callback_args, **callback_kwargs):
                nonlocal publish_intent_recorded
                publish_intent_recorded = True
                return publish_callback(*callback_args, **callback_kwargs)

            kwargs["on_publish_intent"] = track_publish_intent

        try:
            result = await self._upload_to_tiktok_impl(profile_id, file_path, caption, *args, **kwargs)
        except Exception:
            if not publish_intent_recorded and not settings.EFFECTIVE_DRY_RUN:
                await self._reset_tiktok_upload_page_after_failure(profile_id)
            raise

        reset_reason = (result.get("status") == "manual_review" and
                        result.get("reason") not in {"needs_login", "challenge", "unsaved_edit"})
        if reset_reason and not publish_intent_recorded:
            reset = await self._reset_tiktok_upload_page_after_failure(profile_id)
            result["upload_page_reset"] = reset
            if reset:
                result["message"] += " Đã đưa TikTok về trang Upload để job sau không nhận nhầm composer cũ."
            else:
                result["message"] += " Chưa thể tự đưa TikTok về trang Upload; cần kiểm tra profile thủ công."
        return result

    async def _upload_to_tiktok_impl(self, profile_id: str, file_path: str, caption: str,
                               on_post_clicked=None, on_file_injected=None, on_post_ready=None,
                               on_tiktok_processing=None, on_upload_ready=None,
                               on_publish_intent=None, allow_post_click=True,
                               on_upload_resumed=None, on_caption_confirmed=None,
                               on_upload_complete=None, resume_existing_upload=False,
                               on_composer_empty=None, on_file_selection_started=None,
                               on_file_picker_opened=None, on_upload_page_opened=None,
                               on_file_selection_method=None, on_upload_context=None,
                               on_post_confirmation_clicked=None):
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
                page = await self._open_tiktok_upload_page(browser, allow_navigation=not resume_existing_upload)
                if page is None:
                    return {"status": "manual_review", "stage": "upload",
                        "message": "Attempt trước đã gửi file nhưng không tìm thấy tab TikTok hiện tại; dừng để kiểm tra, không gửi file lần nữa."}
                gate = await self._tiktok_gate_state(page)
                diagnostics = await self._safe_tiktok_page_diagnostics(page, gate)
                if on_upload_context:
                    on_upload_context(diagnostics)
                if gate == "challenge":
                    return {"status": "manual_review", "stage": "profile", "reason": gate,
                            "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật; không tự động tiếp tục."}
                if gate == "needs_login":
                    return {"status": "manual_review", "stage": "profile", "reason": gate,
                            "message": "TikTok chưa đăng nhập; cần người dùng đăng nhập thủ công trước khi chọn video."}
                try:
                    unsaved_state = await self._discard_unsaved_edit_prompt(page)
                except Exception:
                    unsaved_state = "discard_failed"
                if unsaved_state not in {"not_present", "discarded"}:
                    return {"status": "manual_review", "stage": "picker", "reason": "unsaved_edit",
                            "message": "TikTok Studio có banner draft cũ nhưng không thể bấm duy nhất nút Discard; chưa chọn file job mới."}
                from datetime import datetime, timezone
                if on_upload_page_opened:
                    on_upload_page_opened(datetime.now(timezone.utc))
                surface = await self._upload_surface(page)

                expected_file = self._expected_file_identity(file_path)
                processing_reported = False
                tik_tok_media_confirmed = False
                job_file_selected = False
                file_upload_state = await self._visible_file_upload_state(page, expected_file)
                media_name_matches = (await self._media_card_matches_file(surface, expected_file) or
                                      file_upload_state in {"processing", "uploaded"})
                has_preview = await self._has_media_preview(surface)
                processing_reported = await self._processing_visible(surface)
                file_input = None
                if media_name_matches:
                    # The current composer already contains this job's file.
                    tik_tok_media_confirmed = True
                    if on_upload_resumed:
                        on_upload_resumed(datetime.now(timezone.utc))
                else:
                    # If an old clip is present, don't wait for the empty-composer
                    # picker. Replace it directly with this job's video. Otherwise
                    # wait for TikTok's real Select video/input control to hydrate.
                    has_existing_media = bool(has_preview or processing_reported)
                    if not has_existing_media:
                        try:
                            file_input, _picker_trigger = await self._wait_for_video_picker_control(
                                page, timeout=20000)
                        except TikTokVideoPickerNotFound:
                            file_input = None
                        except TikTokVideoPickerAmbiguous as exc:
                            return {"status": "manual_review", "stage": "picker", "reason": "picker_ambiguous",
                                "message": str(exc)}
                    input_identity = await self._selected_file_identity(file_input) if file_input else None
                    input_file_count = await self._selected_file_count(file_input) if file_input else 0
                    input_matches = self._identity_matches(input_identity, expected_file)
                    if resume_existing_upload and not input_matches:
                        return {"status": "manual_review", "stage": "upload",
                            "reason": "resume_file_unverified",
                            "message": "Retry đang ở chế độ tiếp tục composer hiện tại nhưng không xác minh được đúng file của job; không chọn lại file hoặc bấm Đăng."}
                    if input_matches:
                        # A matching input is a resume signal, but TikTok's own
                        # preview/receipt is still required before publish.
                        if on_upload_resumed:
                            on_upload_resumed(datetime.now(timezone.utc))
                    else:
                        has_existing_media = bool(has_existing_media or input_identity or input_file_count)
                        picker_callback = (lambda: on_file_picker_opened(datetime.now(timezone.utc))) \
                            if on_file_picker_opened else None
                        try:
                            if has_existing_media:
                                if on_file_selection_started:
                                    on_file_selection_started(datetime.now(timezone.utc))
                                file_input, selection_method = await self._replace_existing_video(
                                    page, file_path, on_picker_opened=picker_callback)
                            else:
                                if not await self._has_upload_composer(page):
                                    return {"status": "manual_review", "stage": "picker", "reason": "picker_not_found",
                                        "message": "Trang TikTok đã mở nhưng chưa thấy input video, nút Select video hoặc editor upload sau khi chờ; chưa chọn file."}
                                if on_composer_empty:
                                    on_composer_empty(datetime.now(timezone.utc))
                                if on_file_selection_started:
                                    on_file_selection_started(datetime.now(timezone.utc))
                                file_input, selection_method = await self._set_job_video_file(
                                    page, file_path, file_input, on_picker_opened=picker_callback)
                        except TikTokVideoPickerNotFound as exc:
                            return {"status": "manual_review", "stage": "picker", "reason": "picker_not_found",
                                "message": f"{exc} Chưa chọn file job."}
                        except TikTokVideoPickerAmbiguous as exc:
                            return {"status": "manual_review", "stage": "picker", "reason": "picker_ambiguous",
                                "message": str(exc)}
                        except Exception:
                            return {"status": "manual_review", "stage": "upload",
                                "message": "TikTok chưa mở được picker hoặc xác nhận file job mới; không thử gửi lại lần hai."}
                        input_identity = None
                        input_still_attached = False
                        # Do not query the detached input again; TikTok may remove it
                        # in response to the successful selection event.
                        try:
                            if await file_input.count() > 0:
                                input_still_attached = True
                                input_identity = await self._selected_file_identity(file_input)
                        except Exception:
                            input_identity = None
                        input_file_count = (await self._selected_file_count(file_input)
                                            if input_still_attached else 0)
                        if input_identity and not self._identity_matches(input_identity, expected_file):
                            return {"status": "manual_review", "stage": "upload",
                                "message": "File TikTok nhận được không khớp tên/kích thước file của job; dừng và không gửi lại."}
                        if input_file_count and not input_identity:
                            return {"status": "manual_review", "stage": "upload",
                                "message": "TikTok có file trong input nhưng không đọc được tên/kích thước để xác minh job; dừng và không gửi lại."}
                        selected_at = datetime.now(timezone.utc)
                        # The Playwright action succeeded for this exact local file.
                        # Its basename and byte size are known even if TikTok removed
                        # the input during the change event; this confirms selection,
                        # not TikTok upload completion.
                        if on_file_selection_method:
                            on_file_selection_method(selection_method)
                        if on_file_injected:
                            on_file_injected(selected_at)
                        job_file_selected = True

                # Composer/editor presence alone is never upload evidence. After a
                # fresh selection, look for TikTok progress or its own media preview.
                if not tik_tok_media_confirmed:
                    evidence_deadline = _MONOTONIC() + 60
                    while _MONOTONIC() < evidence_deadline:
                        if await self._has_protection_interstitial(page):
                            return {"status": "manual_review", "stage": "profile",
                                "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật sau khi chọn file; không tải lại file."}
                        processing_now = await self._processing_visible(surface)
                        preview_now = await self._has_media_preview(surface)
                        file_upload_state = await self._visible_file_upload_state(page, expected_file)
                        if processing_now or file_upload_state in {"processing", "uploaded"}:
                            tik_tok_media_confirmed = True
                            if not processing_reported:
                                processing_reported = True
                                if on_tiktok_processing:
                                    on_tiktok_processing(datetime.now(timezone.utc))
                        elif preview_now:
                            tik_tok_media_confirmed = True
                        if tik_tok_media_confirmed:
                            break
                        # Do not make the user wait for the full receipt timeout
                        # before filling the caption. A unique caption field is
                        # safe to populate, but cannot by itself unlock posting.
                        if await self._caption_box(surface):
                            break
                        await _ASYNC_SLEEP(0.5)
                # A unique TikTok description editor is enough to safely fill
                # the requested caption, but it is not proof that the video
                # upload completed. Keep that distinction for the publish gate.

                caption_box = None
                field_deadline = _MONOTONIC() + 60
                while _MONOTONIC() < field_deadline:
                    if await self._has_protection_interstitial(page):
                        return {"status": "manual_review", "stage": "profile", "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật trong composer hiện tại."}
                    processing_now = await self._processing_visible(surface)
                    file_upload_state = await self._visible_file_upload_state(page, expected_file)
                    processing_now = processing_now or file_upload_state == "processing"
                    preview_now = await self._has_media_preview(surface)
                    matching_media_now = await self._media_card_matches_file(surface, expected_file)
                    # TikTok can render the caption editor before it publishes its
                    # upload receipt. Keep observing while the caption field loads;
                    # otherwise late "Uploaded" / preview evidence is read but
                    # never promoted to the media-confirmed state.
                    if (processing_now or file_upload_state == "uploaded" or preview_now or
                            matching_media_now):
                        tik_tok_media_confirmed = True
                    if processing_now and not processing_reported:
                        processing_reported = True
                        if on_tiktok_processing:
                            on_tiktok_processing(datetime.now(timezone.utc))
                    caption_box = await self._caption_box(surface)
                    if caption_box:
                        break
                    await _ASYNC_SLEEP(0.5)
                if caption_box is None:
                    if not tik_tok_media_confirmed:
                        return {"status": "manual_review", "stage": "upload",
                            "message": "Đã chọn file đúng cho job nhưng TikTok chưa xác nhận nhận file và chưa thấy ô mô tả; dừng, không gửi lại file hoặc đăng."}
                    return {"status": "manual_review", "stage": "caption", "message": "TikTok đã mở composer nhưng chưa xác định được duy nhất caption editor; dừng trước khi đăng."}
                try:
                    await self._fill_caption(caption_box, caption, page)
                except Exception as exc:
                    return {"status": "manual_review", "stage": "caption", "message":
                            f"Không thể nhập và xác minh nguyên văn caption trong đúng editor ({type(exc).__name__}); dừng trước khi đăng."}

                if await self._locator_value(caption_box) != caption:
                    return {"status": "manual_review", "stage": "caption", "message": "Caption editor không khớp chính xác với tiêu đề nguồn sau khi nhập; dừng trước khi đăng."}
                if on_caption_confirmed:
                    on_caption_confirmed(datetime.now(timezone.utc))

                # TikTok Studio may only show the filename + "Uploaded" receipt
                # after the caption editor has finished its React update. Re-read
                # job-specific upload evidence at this boundary before declaring
                # the upload unverified.
                if not tik_tok_media_confirmed:
                    file_upload_state = await self._visible_file_upload_state(page, expected_file)
                    processing_now = await self._processing_visible(surface)
                    preview_now = await self._has_media_preview(surface)
                    matching_media_now = await self._media_card_matches_file(surface, expected_file)
                    if (file_upload_state in {"processing", "uploaded"} or processing_now or
                            preview_now or matching_media_now):
                        tik_tok_media_confirmed = True
                    if processing_now and not processing_reported:
                        processing_reported = True
                        if on_tiktok_processing:
                            on_tiktok_processing(datetime.now(timezone.utc))

                # Some TikTok Studio layouts hide the filename/preview receipt
                # after the React composer takes over. If Playwright selected
                # this exact job file and TikTok enables its unique Post button
                # with the verified caption and no active processing indicator,
                # that is a job-bound completion signal. Require it to remain
                # stable across checks before allowing the normal publish gate.
                if not tik_tok_media_confirmed and job_file_selected:
                    receipt_deadline = _MONOTONIC() + 60
                    stable_receipt_checks = 0
                    while _MONOTONIC() < receipt_deadline:
                        if await self._has_protection_interstitial(page):
                            return {"status": "manual_review", "stage": "profile",
                                "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật sau khi nhập caption; không bấm Đăng."}
                        processing_now = await self._processing_visible(surface)
                        file_upload_state = await self._visible_file_upload_state(page, expected_file)
                        preview_now = await self._has_media_preview(surface)
                        matching_media_now = await self._media_card_matches_file(surface, expected_file)
                        if (processing_now or file_upload_state in {"processing", "uploaded"} or
                                preview_now or matching_media_now):
                            tik_tok_media_confirmed = True
                            break
                        candidate_button = await self._post_button(surface)
                        ready_receipt = (candidate_button is not None and
                                         await candidate_button.is_visible() and
                                         await candidate_button.is_enabled() and
                                         await self._locator_value(caption_box) == caption)
                        stable_receipt_checks = stable_receipt_checks + 1 if ready_receipt else 0
                        if stable_receipt_checks >= 3:
                            tik_tok_media_confirmed = True
                            break
                        await _ASYNC_SLEEP(0.5)

                if not tik_tok_media_confirmed:
                    return {"status": "manual_review", "stage": "upload", "message":
                            "Đã điền và xác minh caption YouTube trong TikTok, nhưng chưa có bằng chứng TikTok nhận/xử lý video; đã dừng an toàn, chưa bấm Đăng."}

                ready_deadline = _MONOTONIC() + 180
                stable_ready_checks = 0
                post_button = None
                while _MONOTONIC() < ready_deadline:
                    if await self._has_protection_interstitial(page):
                        return {"status": "manual_review", "stage": "profile", "message": "TikTok yêu cầu CAPTCHA hoặc xác minh bảo mật trong lúc xử lý file."}
                    processing_now = await self._processing_visible(surface)
                    if processing_now and not processing_reported:
                        processing_reported = True
                        if on_tiktok_processing:
                            on_tiktok_processing(datetime.now(timezone.utc))
                    post_button = await self._post_button(surface)
                    ready = (tik_tok_media_confirmed and post_button is not None and await post_button.is_visible() and
                             await post_button.is_enabled() and not processing_now and
                             await self._locator_value(caption_box) == caption)
                    stable_ready_checks = stable_ready_checks + 1 if ready else 0
                    if stable_ready_checks >= 3:
                        break
                    await _ASYNC_SLEEP(1)
                if stable_ready_checks < 3:
                    return {"status": "manual_review", "stage": "upload", "message": "Hết thời gian chờ TikTok upload/xử lý xong file hoặc nút Đăng chưa sẵn sàng; không gửi lại file và không bấm Đăng."}

                post_ready_at = datetime.now(timezone.utc)
                if on_upload_complete:
                    on_upload_complete(post_ready_at)
                if on_upload_ready:
                    on_upload_ready(post_ready_at)
                if on_post_ready:
                    on_post_ready(post_ready_at)
                if not allow_post_click:
                    return {"status": "ready_to_publish", "message": "File và caption đã sẵn sàng; cấu hình không cho phép tự bấm Đăng."}

                # Recheck unique button state immediately before the single click.
                post_button = await self._post_button(surface)
                if post_button is None or not await post_button.is_visible() or not await post_button.is_enabled():
                    return {"status": "manual_review", "stage": "publish", "message": "Nút Đăng không còn duy nhất, hiển thị hoặc bật; không bấm."}
                if await self._locator_value(caption_box) != caption:
                    return {"status": "manual_review", "stage": "caption", "message": "Caption TikTok đã thay đổi hoặc không còn khớp với tiêu đề nguồn; không bấm Đăng."}
                if on_publish_intent is None:
                    return {"status": "manual_review", "stage": "publish", "message": "Không có bộ ghi trạng thái bền vững trước khi bấm Đăng; đã dừng an toàn."}
                if on_publish_intent:
                    on_publish_intent(datetime.now(timezone.utc))
                await post_button.click(timeout=30000)
                first_click_at = datetime.now(timezone.utc)
                clicked_at = None
                confirmation_deadline = _MONOTONIC() + 3
                while _MONOTONIC() < confirmation_deadline:
                    confirmation_state, confirmation_button = await self._post_now_confirmation_state(page)
                    if confirmation_state == "post_now":
                        await confirmation_button.click(timeout=10000)
                        clicked_at = datetime.now(timezone.utc)
                        if on_post_confirmation_clicked:
                            on_post_confirmation_clicked(clicked_at)
                        break
                    if confirmation_state == "unknown":
                        return {"status": "manual_review", "stage": "publish", "reason": "unrecognized_publish_confirmation",
                            "message": "Sau khi bấm Đăng, TikTok mở hộp xác nhận không khớp cảnh báo bản quyền đã nhận diện; không tự bấm nút trong hộp. Cần kiểm tra profile."}
                    if await self._public_video_url(page, surface):
                        clicked_at = first_click_at
                        break
                    await _ASYNC_SLEEP(0.25)
                if clicked_at is None:
                    # No confirmation dialog appeared, so the first click was the
                    # final submit action. Timestamp the click itself, not the end
                    # of the dialog-detection wait.
                    clicked_at = first_click_at
                if on_post_clicked:
                    on_post_clicked(clicked_at)
                verification_url = None
                try:
                    verification_url = await self._public_video_url(page, surface)
                except Exception:
                    verification_url = None
                post_match = re.search(r"/video/(\d+)(?:/|$)", urlparse(verification_url).path) if verification_url else None
                upload_page_reset = False
                try:
                    await page.goto(TIKTOK_STUDIO_UPLOAD_URL, wait_until="commit", timeout=10000)
                    upload_page_reset = self._is_tiktok_upload_page(page)
                    if upload_page_reset:
                        await page.bring_to_front()
                except Exception as exc:
                    logger.warning("Could not return TikTok to Upload after Post (%s).", type(exc).__name__)
                return {"status": "sent_pending_verification",
                    "message": "Đã bấm Đăng đúng một lần; tab TikTok đã được đưa về Upload và hệ thống sẽ xác minh bài ở nền.",
                    "clicked_at": clicked_at, "verification_url": verification_url,
                    "tiktok_video_id": post_match.group(1) if post_match else None,
                    "upload_page_reset": upload_page_reset}
            finally:
                # The GenLogin browser/profile belongs to the user and stays open.
                pass
