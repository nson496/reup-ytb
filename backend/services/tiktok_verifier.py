"""Follow-up verification for TikTok posts submitted through GenLogin."""
import asyncio
import json
import logging
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

import httpx
from sqlalchemy import func

from backend.database import SessionLocal
from backend.models.database_models import Video, VideoDelivery, VideoLog
from backend.services.storage_manager import StorageManager

logger = logging.getLogger(__name__)
MAX_VERIFICATION_ATTEMPTS = 8


class TikTokPostVerifier:
    """Only treats a public video page with matching embedded video data as proof."""

    @staticmethod
    def video_id_from_url(url: str):
        match = re.search(r"/video/(\d+)(?:/|[?#]|$)", urlparse(url).path)
        return match.group(1) if match else None

    @staticmethod
    def has_public_video_evidence(url: str, html: str, tiktok_video_id: str) -> bool:
        parsed = urlparse(url)
        if parsed.hostname not in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}:
            return False
        if not re.search(rf"/video/{re.escape(tiktok_video_id)}(?:[/?#]|$)", parsed.path):
            return False
        lowered = html.lower()
        if any(text in lowered for text in ("video currently unavailable", "this video is private",
                                            "couldn't find this account", "video has been removed")):
            return False
        # TikTok's public page embeds its video record in server-rendered state.
        embedded_id = re.search(rf'"(?:id|videoId|itemId)"\s*:\s*"?{re.escape(tiktok_video_id)}"?', html, re.I)
        has_video_state = any(marker in lowered for marker in ("iteminfo", "itemstruct", "og:video", "playaddr", "play_addr"))
        return bool(embedded_id and has_video_state)

    @classmethod
    async def verify_url(cls, url: str, tiktok_video_id: str):
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36"}) as client:
                response = await client.get(url)
        except httpx.HTTPError as exc:
            return False, f"Chưa truy cập được trang công khai ({type(exc).__name__})."
        if response.status_code != 200:
            return False, f"Trang bài đăng chưa công khai hoặc chưa truy cập được (HTTP {response.status_code})."
        if not cls.has_public_video_evidence(str(response.url), response.text, tiktok_video_id):
            return False, "Trang TikTok chưa cung cấp dữ liệu video công khai khớp ID để xác minh."
        return True, "Đã xác minh trang video TikTok công khai có dữ liệu video khớp ID."


class TikTokVerificationWorker:
    def __init__(self):
        self.is_running = False
        self._task = None
        self._loop = None
        self._wake_event = asyncio.Event()

    def wake(self):
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._wake_event.set)
        else:
            self._wake_event.set()

    async def run_once(self, limit: int = 20):
        db = SessionLocal()
        now = datetime.now(timezone.utc)
        try:
            deliveries = db.query(VideoDelivery).filter(
                VideoDelivery.status == "sent_pending_verification",
                VideoDelivery.verification_url.is_not(None),
                (VideoDelivery.next_verification_at.is_(None) | (VideoDelivery.next_verification_at <= now))
            ).order_by(VideoDelivery.post_clicked_at.asc()).limit(limit).all()
            for delivery in deliveries:
                video = db.query(Video).filter_by(id=delivery.video_id).first()
                if not video:
                    continue
                tiktok_video_id = delivery.tiktok_video_id or TikTokPostVerifier.video_id_from_url(delivery.verification_url)
                if not tiktok_video_id:
                    delivery.error = "URL không chứa TikTok video ID; cần xác minh thủ công bằng link bài công khai."
                    delivery.next_verification_at = None
                    continue
                verified, message = await TikTokPostVerifier.verify_url(
                    delivery.verification_url, tiktok_video_id)
                checked_at = datetime.now(timezone.utc)
                post_clicked_at = delivery.post_clicked_at
                if post_clicked_at and post_clicked_at.tzinfo is None:
                    post_clicked_at = post_clicked_at.replace(tzinfo=timezone.utc)
                seconds_since_post = max(0.0, (checked_at - post_clicked_at).total_seconds()) if post_clicked_at else None
                delivery.verification_attempts = (delivery.verification_attempts or 0) + 1
                delivery.error = None if verified else message
                old_status = delivery.status
                db.add(VideoLog(video_id=video.id, step="verify",
                    status="success" if verified else "info",
                    message=f"{message} ({seconds_since_post:.1f}s sau Post)." if seconds_since_post is not None else message,
                    details_json=json.dumps({"youtube_video_id": video.youtube_video_id,
                        "profile_id": delivery.profile_id, "job_id": delivery.id,
                        "attempt_id": delivery.attempt_id, "attempt": delivery.verification_attempts,
                        "old_status": old_status,
                        "checked_at": checked_at.isoformat(), "attempt": delivery.verification_attempts,
                        "seconds_since_post": round(seconds_since_post, 3) if seconds_since_post is not None else None}),
                    created_at=checked_at))
                if verified:
                    delivery.status = "published"
                    delivery.confirmed_at = checked_at
                    delivery.next_verification_at = None
                    delivery.error = None
                else:
                    if delivery.verification_attempts >= MAX_VERIFICATION_ATTEMPTS:
                        delivery.status = "manual_review"
                        delivery.next_verification_at = None
                        delivery.error = f"Chưa xác minh được sau {MAX_VERIFICATION_ATTEMPTS} lần kiểm tra: {message}"
                    else:
                        delay = min(3600, 30 * (2 ** min(delivery.verification_attempts, 7)))
                        delivery.next_verification_at = checked_at + timedelta(seconds=delay)

                db.flush()
                states = [row[0] for row in db.query(VideoDelivery.status).filter_by(video_id=video.id).all()]
                required_states = [state for state in states if state != "skipped"]
                if not required_states:
                    video.status = "skipped"
                elif all(state == "published" for state in required_states):
                    video.status = "published"
                    video.tiktok_published_at = checked_at
                elif any(state == "sent_pending_verification" for state in required_states):
                    video.status = "sent_pending_verification"
                elif any(state == "manual_review" for state in required_states):
                    video.status = "needs_review"
                elif all(state == "dry_run" for state in required_states):
                    video.status = "dry_run"
                db.add(VideoLog(video_id=video.id, step="verify",
                    status="success" if delivery.status == "published" else "warning" if delivery.status == "manual_review" else "info",
                    message=("Bài đã được xác minh công khai; trạng thái chuyển sang published."
                             if delivery.status == "published" else
                             "Đã hết số lần xác minh tự động; cần kiểm tra thủ công." if delivery.status == "manual_review" else
                             "Kết quả chưa xác định; đã lên lịch xác minh tiếp theo."),
                    details_json=json.dumps({"youtube_video_id": video.youtube_video_id,
                        "profile_id": delivery.profile_id, "job_id": delivery.id,
                        "attempt_id": delivery.attempt_id, "old_status": old_status,
                        "new_status": delivery.status, "seconds_since_websub":
                            max(0.0, (checked_at - (video.detected_at.replace(tzinfo=timezone.utc) if video.detected_at and video.detected_at.tzinfo is None else video.detected_at or checked_at)).total_seconds())}),
                    created_at=checked_at))
            db.commit()
            # The post row and audit record are durable before any configured file deletion.
            for delivery in deliveries:
                if delivery.status == "published":
                    parent = db.query(Video).filter_by(id=delivery.video_id).first()
                    states = [row[0] for row in db.query(VideoDelivery.status).filter_by(video_id=delivery.video_id).all()]
                    required_states = [state for state in states if state != "skipped"]
                    if parent and required_states and all(state == "published" for state in required_states):
                        StorageManager.apply_retention(parent, event="posted")
            db.commit()
            return len(deliveries)
        except Exception as exc:
            db.rollback()
            logger.error("TikTok post verification pass failed (%s).", type(exc).__name__)
            return 0
        finally:
            db.close()

    async def _seconds_until_next(self):
        db = SessionLocal()
        try:
            next_at = db.query(func.min(VideoDelivery.next_verification_at)).filter(
                VideoDelivery.status == "sent_pending_verification",
                VideoDelivery.verification_url.is_not(None),
                VideoDelivery.next_verification_at.is_not(None)).scalar()
            if not next_at:
                return None
            if next_at.tzinfo is None:
                next_at = next_at.replace(tzinfo=timezone.utc)
            return max(0.05, (next_at - datetime.now(timezone.utc)).total_seconds())
        finally:
            db.close()

    async def run_loop(self):
        self.is_running = True
        self._loop = asyncio.get_running_loop()
        while self.is_running:
            self._wake_event.clear()
            await self.run_once()
            delay = await self._seconds_until_next()
            if delay is None:
                await self._wake_event.wait()
            else:
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass

    def start(self):
        if not self.is_running:
            self._task = asyncio.create_task(self.run_loop())

    def stop(self):
        self.is_running = False
        if self._task:
            self._task.cancel()


tiktok_verification_worker = TikTokVerificationWorker()
