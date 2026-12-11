from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from backend.core.config import settings

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Send plain-text post notifications without logging Telegram credentials."""

    async def send_text(self, text: str) -> tuple[bool, str]:
        token = (settings.TELEGRAM_BOT_TOKEN or "").strip()
        chat_id = (settings.TELEGRAM_CHAT_ID or "").strip()
        if not token or not chat_id:
            return False, "Chưa cấu hình Telegram Bot Token và Chat ID trong Cài đặt."

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(url, json={"chat_id": chat_id, "text": text[:4000]})
                response.raise_for_status()
                payload = response.json()
            if payload.get("ok") is True:
                return True, "Đã gửi tin nhắn kiểm tra tới Telegram."
            # Telegram's error payload can contain request details; return a short
            # generic error and never include the tokenized URL in logs or UI.
            return False, "Telegram từ chối gửi tin nhắn. Hãy kiểm tra Bot Token và Chat ID."
        except httpx.HTTPStatusError as exc:
            logger.warning("Telegram notification failed with HTTP %s.", exc.response.status_code)
            return False, "Telegram trả lỗi HTTP. Hãy kiểm tra Bot Token, Chat ID và kết nối mạng."
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Telegram notification failed (%s).", type(exc).__name__)
            return False, "Không kết nối được Telegram; hãy kiểm tra mạng rồi thử lại."

    async def send_post_notification(self, *, title: str, channel: str, video_id: str,
                                     profile_id: str, seconds_since_websub: float,
                                     clicked_at: datetime | None = None) -> tuple[bool, str]:
        clicked_at = clicked_at or datetime.now(timezone.utc)
        stamp = clicked_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        text = (
            "✅ Đã bấm Post trên TikTok\n"
            f"Kênh: {channel}\n"
            f"Video: {title}\n"
            f"YouTube ID: {video_id}\n"
            f"GenLogin profile: {profile_id}\n"
            f"WebSub nhận → bấm Post: {seconds_since_websub:.1f} giây\n"
            f"Thời điểm bấm: {stamp}\n"
            "Trạng thái: TikTok đang được xác minh độc lập; thông báo này xác nhận thao tác bấm Post, chưa khẳng định video đã công khai."
        )
        return await self.send_text(text)
