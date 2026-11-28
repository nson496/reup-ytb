"""GenLogin Local API adapter. Reads the installed API schema before selecting routes."""
import logging
from urllib.parse import quote, urlparse, urlunsplit

import httpx

from backend.core.config import settings

logger = logging.getLogger(__name__)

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
            return []
        data = body.get("data", body)
        if isinstance(data, dict):
            for key in ("profiles", "lst_profile", "items"):
                if isinstance(data.get(key), list):
                    return data[key]
        return data if isinstance(data, list) else []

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
        return []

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
        for row in await self._running_profiles_raw():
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
                    response.raise_for_status()
                    body = response.json()
                    if isinstance(body, list):
                        return body
                    if not isinstance(body, dict):
                        continue
                    data = body.get("data", body)
                    if isinstance(data, list):
                        return data
                    if isinstance(data, dict):
                        for key in ("profiles", "lst_profile", "items"):
                            if isinstance(data.get(key), list):
                                return data[key]
                except (httpx.HTTPError, ValueError):
                    continue
        raise RuntimeError(f"Không đọc được danh sách profile GenLogin ({self.base_url}); mở /api-docs của ứng dụng để kiểm tra Local API.")

    async def list_profiles(self):
        """Return safe display fields only; never expose profile cookies/config."""
        profiles = await self._list_profiles_raw()
        try:
            running_rows = await self._running_profiles_raw()
        except Exception:
            running_rows = []
        running_ids = {self._profile_id(row) for row in running_rows if self._profile_id(row)}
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
                "is_running": (profile_id in running_ids or bool(profile.get("is_running") or profile.get("running")
                                or self._find_ws_endpoint(profile))),
            })
        return safe_profiles

    async def prepare_tiktok_tab(self, profile_id: str):
        """Open or keep a ready TikTok upload tab in an already running profile."""
        endpoint = await self.run_profile(profile_id)
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Thiếu Playwright. Cài dependencies bằng pip install -r requirements.txt.") from exc
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(endpoint, timeout=30000)
            if not browser.contexts:
                return {"status": "needs_login", "message": "GenLogin profile chưa mở browser context; hãy mở profile trong GenLogin."}
            context = browser.contexts[0]
            pages = list(context.pages)
            page = next((candidate for candidate in pages
                if "tiktok.com" in candidate.url.lower() and "/upload" in candidate.url.lower()), None)
            if page is None:
                page = next((candidate for candidate in pages if "tiktok.com" in candidate.url.lower()), None)
            if page is None:
                page = await context.new_page()
            if "tiktok.com" not in page.url.lower() or "/upload" not in page.url.lower():
                await page.goto("https://www.tiktok.com/upload", wait_until="domcontentloaded", timeout=60000)
            try:
                await page.locator('input[type="file"]').first.wait_for(state="attached", timeout=90000)
            except Exception:
                return {"status": "needs_login", "message": "Không thấy biểu mẫu TikTok upload; kiểm tra đăng nhập và trạng thái profile."}
            return {"status": "ready", "message": "Profile đang mở và tab TikTok upload đã sẵn sàng."}

    async def upload_to_tiktok(self, profile_id: str, file_path: str, caption: str,
                               on_post_clicked=None, on_file_injected=None, on_post_ready=None):
        """Attach to the existing GenLogin profile and reuse its TikTok upload tab."""
        endpoint = await self.run_profile(profile_id)
        try:
            from playwright.async_api import async_playwright, expect
        except ImportError as exc:
            raise RuntimeError("Thiếu Playwright. Cài dependencies bằng pip install -r requirements.txt.") from exc
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(endpoint, timeout=30000)
            try:
                if not browser.contexts:
                    return {"status": "needs_login", "message": "GenLogin profile chưa mở browser context; hãy mở profile trong GenLogin."}
                context = browser.contexts[0]
                pages = list(context.pages)
                page = next((candidate for candidate in pages
                    if "tiktok.com" in candidate.url.lower() and "/upload" in candidate.url.lower()), None)
                if page is None:
                    page = next((candidate for candidate in pages if "tiktok.com" in candidate.url.lower()), None)
                if page is None:
                    page = await context.new_page()
                if "tiktok.com" not in page.url.lower() or "/upload" not in page.url.lower():
                    await page.goto("https://www.tiktok.com/upload", wait_until="domcontentloaded", timeout=60000)
                file_input = page.locator('input[type="file"]').first
                try:
                    await file_input.wait_for(state="attached", timeout=90000)
                except Exception:
                    return {"status": "needs_login", "message": "Không thấy biểu mẫu tải video trên tab TikTok; profile cần đăng nhập hoặc giao diện cần xử lý."}
                await file_input.set_input_files(file_path)
                from datetime import datetime, timezone
                injected_at = datetime.now(timezone.utc)
                if on_file_injected:
                    on_file_injected(injected_at)

                caption_box = None
                for selector in ('[contenteditable="true"]', '[data-text="true"]', 'textarea'):
                    boxes = page.locator(selector)
                    for index in range(await boxes.count()):
                        candidate = boxes.nth(index)
                        if await candidate.is_visible():
                            caption_box = candidate
                            break
                    if caption_box:
                        break
                if caption_box is None:
                    return {"status": "needs_login", "message": "TikTok chưa hiển thị ô caption; hãy kiểm tra trạng thái đăng nhập của profile."}
                await caption_box.fill(caption)
                post_button = page.get_by_role("button", name=__import__("re").compile(r"^(Post|Đăng|Publish)$", __import__("re").I))
                await expect(post_button).to_be_visible(timeout=180000)
                await expect(post_button).to_be_enabled(timeout=180000)
                post_ready_at = datetime.now(timezone.utc)
                if on_post_ready:
                    on_post_ready(post_ready_at)
                await post_button.click(timeout=30000)
                clicked_at = datetime.now(timezone.utc)
                if on_post_clicked:
                    on_post_clicked(clicked_at)
                verification_url = None
                if "/video/" in page.url:
                    verification_url = page.url
                else:
                    links = page.locator('a[href*="/video/"]')
                    for index in range(await links.count()):
                        href = await links.nth(index).get_attribute("href")
                        if href and "/video/" in href and ("tiktok.com/" in href or href.startswith("/@")):
                            verification_url = href if href.startswith("http") else "https://www.tiktok.com" + href
                            break
                if verification_url:
                    parsed_url = urlparse(verification_url)
                    if parsed_url.hostname not in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}:
                        verification_url = None
                    else:
                        verification_url = urlunsplit(("https", "www.tiktok.com", parsed_url.path, "", ""))
                post_match = __import__("re").search(r"/video/(\d+)(?:/|$)", urlparse(verification_url).path) if verification_url else None
                return {"status": "sent_pending_verification",
                    "message": "Đã bấm Post; đang chờ bước theo dõi xác minh bài công khai.",
                    "clicked_at": clicked_at, "verification_url": verification_url,
                    "tiktok_video_id": post_match.group(1) if post_match else None}
            finally:
                # Do not close the user's GenLogin browser/profile; it is managed by GenLogin.
                pass
