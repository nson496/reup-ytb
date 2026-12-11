import os
import asyncio
import logging
import json
import re
import uuid
import httpx
from datetime import datetime, timezone, timedelta
from typing import Optional
from sqlalchemy import and_, or_

from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.database import SessionLocal
from backend.models.database_models import Video, Channel, VideoLog, ChannelProfileLink, GenLoginProfile, VideoDelivery
from backend.services.downloader import VideoDownloader
from backend.services.genlogin_client import GenLoginClient
from backend.services.storage_manager import StorageManager

logger = logging.getLogger(__name__)
_PROFILE_UPLOAD_LOCKS = {}
CAPTION_MAX_UTF16_UNITS = 2200
VIDEO_CLAIM_LEASE_SECONDS = 120
DELIVERY_CLAIM_LEASE_SECONDS = 600


def _as_utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _elapsed_seconds(started_at, ended_at):
    started_at = _as_utc(started_at)
    ended_at = _as_utc(ended_at)
    return max(0.0, (ended_at - started_at).total_seconds()) if started_at and ended_at else 0.0


def has_file_selection_attempt(db, delivery):
    """Find a durable selection-attempt audit event for this exact attempt ID."""
    if not delivery or not delivery.attempt_id:
        return False
    rows = db.query(VideoLog.details_json).filter(
        VideoLog.video_id == delivery.video_id,
        VideoLog.step == "upload",
        VideoLog.details_json.like(f"%{delivery.attempt_id}%"),
    ).all()
    selection_states = {
        "file_selection_pending", "file_picker_opened", "file_selected", "tiktok_processing",
        "caption_confirmed", "upload_complete", "ready_to_publish",
    }
    for (details_json,) in rows:
        try:
            details = json.loads(details_json or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if (details.get("attempt_id") == delivery.attempt_id and
                details.get("new_status") in selection_states):
            return True
    return False


def _profile_upload_lock(profile_id):
    key = str(profile_id)
    if key not in _PROFILE_UPLOAD_LOCKS:
        _PROFILE_UPLOAD_LOCKS[key] = asyncio.Lock()
    return _PROFILE_UPLOAD_LOCKS[key]


def _utf16_units(value):
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _caption_for(video, channel=None):
    """
    Uses the exact YouTube video title as TikTok caption:
    - Retains exact content, casing, Vietnamese accents, emoji, punctuation.
    - Never adds hashtags, promotional copy, channel name, links, or auto-generated text.
    - Never applies caption templates.
    - Never silently truncates.
    - If title exceeds TikTok limit (2200 UTF-16 code units), marks as invalid and transfers to manual review.
    """
    title = video.title or ""
    original_units = _utf16_units(title)
    
    if not title.strip():
        return "", 0, 0, "Chưa có tiêu đề video YouTube để đặt caption; cần kiểm tra thủ công."

    if original_units > CAPTION_MAX_UTF16_UNITS:
        reason = f"Tiêu đề YouTube vượt quá giới hạn 2200 ký tự của TikTok ({original_units} UTF-16 units); không tự động cắt ngắn, cần kiểm tra thủ công."
        return title, original_units, 0, reason

    return title, original_units, original_units, None


async def _ensure_video_title(db: Session, video: Video) -> str:
    """Ensure video has a genuine YouTube title from WebSub/Atom or YouTube Data API before publishing."""
    current_title = video.title or ""
    if current_title.strip() and not current_title.startswith("Video ") and current_title != video.youtube_video_id:
        return current_title

    # Query YouTube Data API if configured
    if settings.YOUTUBE_API_KEY:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    "https://www.googleapis.com/youtube/v3/videos",
                    params={
                        "part": "snippet",
                        "id": video.youtube_video_id,
                        "key": settings.YOUTUBE_API_KEY
                    }
                )
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    if items and "snippet" in items[0]:
                        api_title = items[0]["snippet"].get("title", "")
                        if api_title.strip():
                            video.title = api_title
                            db.commit()
                            return api_title
        except Exception as e:
            logger.warning("Could not fetch YouTube title via Data API for %s: %s", video.youtube_video_id, e)

    return video.title or ""

class QueueWorker:
    """
    24/7 background queue worker responsible for executing:
    queued -> downloading -> downloaded -> processing -> ready -> uploading -> published / draft.
    Includes startup crash recovery, state preservation, and safe resumption.
    """

    def __init__(self):
        self.is_running = False
        self.last_run = None
        self._task: Optional[asyncio.Task] = None
        self._wake_event = asyncio.Event()
        self._loop = None

    def wake(self):
        """Wake the queue immediately after a durable job is inserted."""
        loop = self._loop
        if loop and loop.is_running():
            loop.call_soon_threadsafe(self._wake_event.set)
        else:
            self._wake_event.set()

    def recover_interrupted_jobs(self, db: Optional[Session] = None):
        """
        Runs on worker startup to detect and recover any jobs interrupted by a crash or restart.
        Ensures idempotent continuation without duplicate posts.
        """
        should_close = False
        if db is None:
            db = SessionLocal()
            should_close = True
        try:
            now = datetime.now(timezone.utc)
            expired_claim = or_(Video.worker_lease_expires_at.is_(None), Video.worker_lease_expires_at <= now)
            # A live worker renews its lease. Only recover rows whose lease expired.
            stuck_downloads = db.query(Video).filter(Video.status == "downloading", expired_claim).all()
            for v in stuck_downloads:
                v.status = "queued"
                v.worker_claim_token = None
                v.worker_lease_expires_at = None
                v.error_message = "Khôi phục sau khi worker khởi động lại (đã reset về hàng chờ tải)."
                db.add(VideoLog(
                    video_id=v.id,
                    step="system",
                    status="warning",
                    message="Phát hiện tiến trình tải dở trước khi khởi động lại. Đã tự động đưa về hàng chờ tải.",
                    created_at=now
                ))
            
            # 2. Recover jobs stuck in 'processing' (legacy status, no FFmpeg now)
            stuck_processing = db.query(Video).filter(Video.status == "processing", expired_claim).all()
            for v in stuck_processing:
                if v.raw_file_path and os.path.exists(v.raw_file_path):
                    v.status = "ready"
                    v.error_message = "Khôi phục sau khi worker khởi động lại (sẵn sàng đăng file gốc, không dùng FFmpeg)."
                else:
                    v.status = "queued"
                    v.error_message = "Không tìm thấy file gốc sau khi khởi động lại. Đưa về hàng chờ tải lại."
                v.worker_claim_token = None
                v.worker_lease_expires_at = None
                db.add(VideoLog(
                    video_id=v.id,
                    step="system",
                    status="warning",
                    message="Phát hiện tiến trình dở dang. Đã khôi phục an toàn (bỏ qua FFmpeg).",
                    created_at=now
                ))

            # A crash after clicking Post is ambiguous. Never auto-submit again.
            stuck_uploads = db.query(Video).filter(Video.status == "uploading", expired_claim).all()
            for v in stuck_uploads:
                v.status = "needs_review"
                v.worker_claim_token = None
                v.worker_lease_expires_at = None
                v.error_message = "Tiến trình dừng trong lúc đăng; cần kiểm tra TikTok trước khi thử lại để tránh đăng trùng."
                db.add(VideoLog(
                    video_id=v.id,
                    step="system",
                    status="warning",
                    message="Tiến trình dừng trong lúc đăng. Chuyển sang 'cần kiểm tra'; không tự gửi lại.",
                    created_at=now
                ))

            interrupted_states = ("preparing_profile", "uploading", "upload_page_open", "composer_empty",
                                  "file_selection_pending", "file_picker_opened",
                                  "file_selected", "tiktok_processing",
                                  "caption_confirmed", "upload_complete", "ready_to_publish", "publish_clicking",
                                  "needs_login")
            interrupted_deliveries = db.query(VideoDelivery).join(Video, VideoDelivery.video_id == Video.id).filter(
                VideoDelivery.status.in_(interrupted_states),
                or_(VideoDelivery.attempt_lease_expires_at.is_(None), VideoDelivery.attempt_lease_expires_at <= now),
                # A long-running active worker may still own a valid video lease;
                # never let another process recover its delivery mid-upload.
                or_(Video.worker_claim_token.is_(None), Video.worker_lease_expires_at.is_(None),
                    Video.worker_lease_expires_at <= now)
            ).all()
            for delivery in interrupted_deliveries:
                old_status = delivery.status
                video = db.query(Video).filter_by(id=delivery.video_id).first()
                if delivery.post_clicked_at or delivery.publish_intent_at:
                    delivery.status = "sent_pending_verification"
                    delivery.next_verification_at = now if delivery.verification_url else None
                    delivery.error = "Kết quả thao tác Đăng không xác định sau khi worker dừng; cần xác minh, không gửi lại."
                elif delivery.status == "needs_login" or old_status == "needs_login":
                    delivery.status = "manual_review"
                    delivery.error = "Tài khoản TikTok cần đăng nhập lại; vui lòng mở GenLogin kiểm tra và đăng nhập trước khi thử lại thủ công."
                    delivery.next_attempt_at = None
                elif delivery.status in {"file_selection_pending", "file_picker_opened"} and not delivery.file_injected_at:
                    delivery.status = "manual_review"
                    delivery.error = "Đã mở picker/bắt đầu chọn file nhưng chưa xác minh TikTok nhận đúng video; cần kiểm tra composer, không chọn lại file tự động."
                    delivery.next_attempt_at = None
                elif delivery.file_injected_at:
                    delivery.status = "retry"
                    delivery.error = "Worker dừng sau khi chọn đúng file; sẽ xác minh media trong composer TikTok hiện tại và không gửi lại file."
                    delivery.next_attempt_at = now
                elif delivery.attempt_count < delivery.max_attempts:
                    delay = min(600, 30 * (2 ** max(0, delivery.attempt_count - 1)))
                    delivery.status = "retry"
                    delivery.next_attempt_at = now + timedelta(seconds=delay)
                    delivery.error = "Worker dừng trước khi chọn file; lên lịch thử lại an toàn."
                else:
                    delivery.status = "manual_review"
                    delivery.error = "Đã hết số lần thử trước khi chọn file; cần kiểm tra thủ công."
                delivery.attempt_lease_expires_at = None
                if video:
                    self._log_delivery_event(db, video, delivery, delivery.status,
                        "Phục hồi trạng thái giao hàng sau khi hết lease worker.", now, warning=True,
                        extra={"old_status": old_status})
            for video_id in {d.video_id for d in db.query(VideoDelivery).all()}:
                parent = db.query(Video).filter(Video.id == video_id).first()
                states = [d.status for d in db.query(VideoDelivery).filter_by(video_id=video_id).all()]
                if parent and not parent.worker_claim_token and parent.status not in {"skipped", "failed", "published"}:
                    self._update_parent_delivery_status(parent, states)

            db.commit()
            total_recovered = len(stuck_downloads) + len(stuck_processing) + len(stuck_uploads)
            if total_recovered > 0:
                logger.info(f"Crash recovery complete: Recovered {total_recovered} interrupted video job(s).")
        except Exception as e:
            logger.error("Crash recovery failed (%s).", type(e).__name__)
            db.rollback()
        finally:
            if should_close:
                db.close()

    @staticmethod
    def generate_caption(video: Video, channel: Channel) -> str:
        return _caption_for(video, channel)[0]

    @staticmethod
    def _log_delivery_event(db, video, delivery, new_status, message, event_at=None,
                            warning=False, extra=None):
        event_at = event_at or datetime.now(timezone.utc)
        profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
        details = {
            "event_at": event_at.isoformat(),
            "youtube_video_id": video.youtube_video_id,
            "profile_id": profile.profile_id if profile else delivery.profile_id,
            "profile_label": profile.label if profile else None,
            "profile_db_id": delivery.profile_id,
            "job_id": delivery.id,
            "attempt_id": delivery.attempt_id,
            "attempt": delivery.attempt_count,
            "attempt_max": delivery.max_attempts,
            "old_status": delivery.status,
            "new_status": new_status,
            "seconds_since_websub": round(_elapsed_seconds(video.detected_at, event_at), 3),
        }
        if extra:
            details.update(extra)
        db.add(VideoLog(video_id=video.id, step="upload",
            status="warning" if warning else "info", message=message,
            details_json=json.dumps(details, ensure_ascii=False), created_at=event_at))

    @staticmethod
    def _update_parent_delivery_status(video, states):
        if not states:
            return
        # Unlinked profiles are marked skipped and no longer participate in
        # this video's fan-out. They must not keep the parent stuck forever.
        required_states = [state for state in states if state != "skipped"]
        if not required_states:
            video.status = "skipped"
        elif all(state == "published" for state in required_states):
            video.status = "published"
        elif any(state in {"pending", "retry", "preparing_profile", "needs_login"} for state in required_states):
            # Keep fan-out moving for other linked profiles while one profile is
            # awaiting verification or manual review.
            video.status = "ready"
        elif any(state in {"uploading", "upload_page_open", "composer_empty", "file_selection_pending",
                           "file_picker_opened", "file_selected",
                           "tiktok_processing", "caption_confirmed",
                           "upload_complete"} for state in required_states):
            video.status = "uploading"
        elif any(state in {"sent_pending_verification", "publish_clicking"} for state in required_states):
            video.status = "sent_pending_verification"
        elif any(state in {"manual_review", "needs_review", "failed"} for state in required_states):
            video.status = "needs_review"
        elif any(state == "ready_to_publish" for state in required_states):
            video.status = "ready_to_publish"
        elif all(state == "dry_run" for state in required_states):
            video.status = "dry_run"

    def ensure_delivery_rows(self, db: Session, video: Video, channel: Channel):
        if not channel.rights_confirmed:
            return []
        links = db.query(ChannelProfileLink).join(GenLoginProfile).filter(
            ChannelProfileLink.channel_id == channel.id, GenLoginProfile.is_active.is_(True)).all()
        for link in links:
            delivery = db.query(VideoDelivery).filter_by(video_id=video.id, profile_id=link.profile_id).first()
            if delivery:
                continue
            profile = db.query(GenLoginProfile).filter_by(id=link.profile_id).first()
            caption, original_units, is_valid, reason = _caption_for(video, channel)
            initial_status = "pending" if is_valid else "manual_review"
            delivery = VideoDelivery(
                video_id=video.id,
                profile_id=link.profile_id,
                status=initial_status,
                caption=caption,
                error=reason if not is_valid else None,
                max_attempts=3
            )
            db.add(delivery)
            db.flush()
            db.add(VideoLog(video_id=video.id, step="caption",
                status="warning" if not is_valid else "info",
                message=(f"Caption lấy nguyên tiêu đề YouTube cho profile {profile.profile_id if profile else link.profile_id}: '{caption}'. "
                         f"{reason or 'Giữ nguyên 100% tiêu đề gốc.'}")[:450],
                details_json=json.dumps({"youtube_video_id": video.youtube_video_id,
                    "profile_id": profile.profile_id if profile else link.profile_id,
                    "profile_label": profile.label if profile else None,
                    "profile_db_id": link.profile_id, "job_id": delivery.id,
                    "caption": caption,
                    "caption_original_utf16_units": original_units,
                    "caption_final_utf16_units": original_units,
                    "limit_utf16_units": CAPTION_MAX_UTF16_UNITS,
                    "is_valid": is_valid,
                    "reason": reason}, ensure_ascii=False), created_at=datetime.now(timezone.utc)))
        db.commit()
        return db.query(VideoDelivery).filter_by(video_id=video.id).all()

    def _begin_profile_preparations(self, db, video, channel):
        if settings.EFFECTIVE_DRY_RUN:
            return []
        deliveries = self.ensure_delivery_rows(db, video, channel)
        active_profile_ids = {row.profile_id for row in db.query(ChannelProfileLink).join(GenLoginProfile).filter(
            ChannelProfileLink.channel_id == channel.id, GenLoginProfile.is_active.is_(True)).all()}
        now = datetime.now(timezone.utc)
        tasks = []
        for delivery in deliveries:
            if delivery.profile_id not in active_profile_ids or delivery.status not in {"pending", "retry"}:
                continue
            if delivery.publish_intent_at or delivery.post_clicked_at:
                continue
            if delivery.status == "retry" and delivery.next_attempt_at and _as_utc(delivery.next_attempt_at) > now:
                continue
            if has_file_selection_attempt(db, delivery) or delivery.file_injected_at:
                # A previous worker started selecting or confirmed this file. Let
                # the uploader inspect the current composer without preparing/reloading
                # a tab or selecting the file a second time.
                continue
            if delivery.profile_prepared_at and delivery.status == "pending":
                continue
            if delivery.attempt_count >= delivery.max_attempts:
                old_status = delivery.status
                delivery.status = "manual_review"
                delivery.error = "Đã hết số lần chuẩn bị profile; cần kiểm tra thủ công."
                self._log_delivery_event(db, video, delivery, delivery.status, delivery.error, now,
                                         warning=True, extra={"old_status": old_status})
                continue
            old_status = delivery.status
            delivery.attempt_count += 1
            delivery.attempt_id = str(uuid.uuid4())
            delivery.attempt_started_at = now
            delivery.attempt_lease_expires_at = now + timedelta(seconds=DELIVERY_CLAIM_LEASE_SECONDS)
            delivery.next_attempt_at = None
            delivery.status = "preparing_profile"
            self._log_delivery_event(db, video, delivery, "preparing_profile",
                f"Đang chuẩn bị trang tải TikTok trên profile {delivery.profile_id}.", now,
                extra={"old_status": old_status})
            profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
            if profile and profile.is_active:
                tasks.append((delivery.id, delivery.attempt_id, profile.profile_id,
                              asyncio.create_task(GenLoginClient().prepare_tiktok_tab(profile.profile_id))))
            else:
                delivery.status = "manual_review"
                delivery.error = "GenLogin profile chưa tồn tại hoặc đang tắt."
                delivery.attempt_lease_expires_at = None
                self._log_delivery_event(db, video, delivery, delivery.status, delivery.error, now, warning=True,
                                         extra={"old_status": old_status})
        db.commit()
        return tasks

    async def _finish_profile_preparations(self, db, video, tasks):
        if not tasks:
            return
        results = await asyncio.gather(*(row[3] for row in tasks), return_exceptions=True)
        now = datetime.now(timezone.utc)
        for (delivery_id, attempt_id, profile_id, _), result in zip(tasks, results):
            delivery = db.query(VideoDelivery).filter_by(id=delivery_id, attempt_id=attempt_id).first()
            if not delivery or delivery.status != "preparing_profile":
                continue
            old_status = delivery.status
            if isinstance(result, Exception):
                reason = self._safe_exception_message(result)
                if delivery.attempt_count < delivery.max_attempts:
                    delay = min(600, 30 * (2 ** max(0, delivery.attempt_count - 1)))
                    delivery.status = "retry"
                    delivery.next_attempt_at = now + timedelta(seconds=delay)
                    delivery.error = f"Chuẩn bị profile lỗi ({type(result).__name__}); thử lại sau {delay}s: {reason}"
                else:
                    delivery.status = "manual_review"
                    delivery.error = f"Đã hết số lần chuẩn bị profile: {reason}"
                delivery.attempt_lease_expires_at = None
                self._log_delivery_event(db, video, delivery, delivery.status, delivery.error, now, warning=True,
                                         extra={"old_status": old_status, "genlogin_profile_id": profile_id,
                                             "retry_reason": reason})
            elif result.get("status") == "ready":
                delivery.profile_prepared_at = now
                delivery.status = "pending"
                delivery.error = None
                delivery.attempt_lease_expires_at = None
                self._log_delivery_event(db, video, delivery, "pending",
                    f"Profile {profile_id} đã sẵn sàng; tab TikTok upload được tái sử dụng khi file hoàn tất.", now,
                    extra={"old_status": old_status, "genlogin_profile_id": profile_id})
            else:
                delivery.status = "manual_review"
                delivery.error = result.get("message") or "Không thể xác nhận profile và trang TikTok upload sẵn sàng."
                delivery.attempt_lease_expires_at = None
                self._log_delivery_event(db, video, delivery, delivery.status, delivery.error, now, warning=True,
                                         extra={"old_status": old_status, "genlogin_profile_id": profile_id})
        db.commit()

    @staticmethod
    def _safe_exception_message(exc):
        message = str(exc) or type(exc).__name__
        message = re.sub(r"(?im)(cookie\s*:\s*)[^\r\n]+", r"\1<redacted>", message)
        message = re.sub(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;]+",
                         r"\1<redacted>", message)
        message = re.sub(r"(?i)(token|password|secret)(\s*[:=]\s*)[^\s,;]+",
                         r"\1\2<redacted>", message)
        message = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+", r"\1<redacted>", message)
        message = re.sub(r"(?i)((?:sessionid|csrf|x-csrf-token|sid)\s*[=:]\s*)[^\s,;]+",
                         r"\1<redacted>", message)
        message = re.sub(r"https?://[^\s?]+\?[^\s]+", lambda match: match.group(0).split("?", 1)[0], message)
        return message[:700]

    async def distribute_ready_video(self, db: Session, video: Video, channel: Channel, caption_override: Optional[str] = None):
        links = db.query(ChannelProfileLink).join(GenLoginProfile).filter(
            ChannelProfileLink.channel_id == channel.id, GenLoginProfile.is_active.is_(True)).all()
        if not links:
            video.status = "waiting_profile"
            video.error_message = "Video đã sẵn sàng; đang chờ GenLogin profile được gắn với kênh."
            db.commit()
            return

        # Ensure authentic YouTube title is retrieved before publishing
        await _ensure_video_title(db, video)

        # Use raw downloaded video file directly (FFmpeg removed)
        file_path = video.raw_file_path or video.processed_file_path
        self.ensure_delivery_rows(db, video, channel)

        manual_caption_error = None
        if caption_override is not None:
            clean_override = caption_override.strip()
            if not clean_override:
                caption_override = None
            else:
                caption_override = clean_override
                units = _utf16_units(caption_override)
                if units > CAPTION_MAX_UTF16_UNITS:
                    manual_caption_error = f"Caption thủ công vượt giới hạn 2200 ký tự của TikTok ({units} UTF-16 units); không tự động cắt ngắn, cần kiểm tra thủ công."

        active_profile_ids = {link.profile_id for link in links}
        deliveries = db.query(VideoDelivery).filter(
            VideoDelivery.video_id == video.id, VideoDelivery.profile_id.in_(active_profile_ids)).all()
        for delivery in deliveries:
            if caption_override is not None and delivery.status in {"pending", "retry"} and not delivery.publish_intent_at:
                if manual_caption_error:
                    delivery.status = "manual_review"
                    delivery.error = manual_caption_error
                    delivery.next_attempt_at = None
                    self._log_delivery_event(db, video, delivery, "manual_review", manual_caption_error, datetime.now(timezone.utc), warning=True)
                else:
                    delivery.caption = caption_override
            elif caption_override is None and delivery.status in {"pending", "retry"} and not delivery.publish_intent_at:
                raw_caption, units, is_valid, reason = _caption_for(video, channel)
                delivery.caption = raw_caption
                if not is_valid:
                    delivery.status = "manual_review"
                    delivery.error = reason
                    delivery.next_attempt_at = None
                    self._log_delivery_event(db, video, delivery, "manual_review", reason, datetime.now(timezone.utc), warning=True)
        db.commit()
        now = datetime.now(timezone.utc)
        pending_deliveries = [d for d in deliveries if d.status in {"pending", "retry"}
            and d.post_clicked_at is None and d.publish_intent_at is None
            and (not d.next_attempt_at or _as_utc(d.next_attempt_at) <= now)]
        for delivery in pending_deliveries[:max(1, settings.GENLOGIN_MAX_CONCURRENT)]:
            if settings.EFFECTIVE_DRY_RUN:
                old_status = delivery.status
                delivery.status = "dry_run"
                delivery.error = "Dry-Run: GenLogin was not opened and no TikTok post was made."
                delivery.next_attempt_at = None
                self._log_delivery_event(db, video, delivery, "dry_run",
                    "Dry-Run: không mở profile, không tải file lên TikTok và không bấm Đăng.",
                    datetime.now(timezone.utc), extra={"old_status": old_status})
                db.commit()
                continue
            if not file_path or not os.path.isfile(file_path) or os.path.getsize(file_path) <= 0:
                old_status = delivery.status
                delivery.status, delivery.error = "failed", "Không tìm thấy file video hợp lệ để gửi."
                delivery.attempt_lease_expires_at = None
                self._log_delivery_event(db, video, delivery, "failed", delivery.error,
                    datetime.now(timezone.utc), warning=True, extra={"old_status": old_status})
                db.commit()
                continue
            async with _profile_upload_lock(delivery.profile_id):
                db.refresh(delivery)
                if delivery.status not in {"pending", "retry"} or delivery.post_clicked_at or delivery.publish_intent_at:
                    continue
                profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
                if not profile or not profile.is_active:
                    old_status = delivery.status
                    delivery.status = "manual_review"
                    delivery.error = "GenLogin profile chưa tồn tại hoặc đang tắt."
                    delivery.next_attempt_at = None
                    self._log_delivery_event(db, video, delivery, "manual_review", delivery.error,
                        datetime.now(timezone.utc), warning=True, extra={"old_status": old_status})
                    db.commit()
                    continue
                started_at = datetime.now(timezone.utc)
                previous_status = delivery.status
                was_prepared = bool(delivery.attempt_id and
                                    (delivery.profile_prepared_at or has_file_selection_attempt(db, delivery) or
                                     delivery.file_injected_at))
                next_count = delivery.attempt_count if was_prepared else delivery.attempt_count + 1
                if next_count > delivery.max_attempts:
                    old_status = delivery.status
                    delivery.status = "manual_review"
                    delivery.error = "Đã hết số lần gửi an toàn; cần kiểm tra thủ công."
                    delivery.next_attempt_at = None
                    self._log_delivery_event(db, video, delivery, "manual_review", delivery.error,
                        started_at, warning=True, extra={"old_status": old_status})
                    db.commit()
                    continue
                attempt_id = delivery.attempt_id if was_prepared else str(uuid.uuid4())
                old_status = delivery.status
                values = {
                    "status": "uploading", "error": None, "next_attempt_at": None,
                    "attempt_id": attempt_id, "attempt_count": next_count,
                    "attempt_started_at": delivery.attempt_started_at if was_prepared else started_at,
                    "attempt_lease_expires_at": started_at + timedelta(seconds=DELIVERY_CLAIM_LEASE_SECONDS),
                }
                claimed = db.query(VideoDelivery).filter(
                    VideoDelivery.id == delivery.id,
                    VideoDelivery.status.in_(("pending", "retry")),
                    VideoDelivery.post_clicked_at.is_(None),
                    VideoDelivery.publish_intent_at.is_(None),
                    or_(VideoDelivery.next_attempt_at.is_(None), VideoDelivery.next_attempt_at <= started_at)
                ).update(values, synchronize_session=False)
                if claimed != 1:
                    db.rollback()
                    continue
                db.commit()
                db.refresh(delivery)
                self._log_delivery_event(db, video, delivery, "uploading",
                    f"Bắt đầu lượt gửi {delivery.attempt_count}/{delivery.max_attempts} vào GenLogin profile {profile.profile_id}.",
                    started_at, extra={"old_status": old_status, "profile_label": profile.label})
                delivery.error = None
                db.commit()
                result = {}
                final_old_status = delivery.status
                try:
                    expected_file = {"name": os.path.basename(file_path), "size": os.path.getsize(file_path)}

                    def record_milestone(field, new_status, event_at, label, warning=False, extra=None):
                        old = delivery.status
                        if field:
                            setattr(delivery, field, event_at)
                        delivery.status = new_status
                        delivery.attempt_lease_expires_at = event_at + timedelta(seconds=DELIVERY_CLAIM_LEASE_SECONDS)
                        self._log_delivery_event(db, video, delivery, new_status,
                            f"{label} trên profile {profile.profile_id}.", event_at, warning=warning,
                            extra={"old_status": old, "profile_label": profile.label, **(extra or {})})
                        states = [row[0] for row in db.query(VideoDelivery.status).filter_by(video_id=video.id).all()]
                        self._update_parent_delivery_status(video, states)
                        db.commit()

                    def before_post_click(event_at):
                        old = delivery.status
                        delivery.publish_intent_at = event_at
                        delivery.status = "publish_clicking"
                        delivery.attempt_lease_expires_at = event_at + timedelta(seconds=DELIVERY_CLAIM_LEASE_SECONDS)
                        self._log_delivery_event(db, video, delivery, "publish_clicking",
                            "Đã ghi ý định bấm Đăng; nếu mất kết nối từ đây sẽ chờ xác minh và không bấm lần hai.",
                            event_at, warning=True, extra={"old_status": old, "profile_label": profile.label})
                        states = [row[0] for row in db.query(VideoDelivery.status).filter_by(video_id=video.id).all()]
                        self._update_parent_delivery_status(video, states)
                        db.commit()

                    selection_evidence = {"method": "playwright_set_input_files"}
                    upload_context = {}
                    result = await GenLoginClient().upload_to_tiktok(
                        profile.profile_id, file_path, delivery.caption or caption,
                        on_composer_empty=lambda at: record_milestone(None, "composer_empty", at,
                            "Composer TikTok đang mở nhưng chưa có video; chưa đánh dấu file đã chọn"),
                        on_file_selection_started=lambda at: record_milestone(
                            None, "file_selection_pending", at,
                            "Đã bắt đầu chọn file job trong TikTok; nếu trạng thái không xác định sẽ không tự chọn lại",
                            extra={"expected_file_name": expected_file["name"],
                                   "expected_file_size": expected_file["size"]}),
                        on_upload_page_opened=lambda at: record_milestone(None, "upload_page_open", at,
                            "Đã mở composer/trang TikTok upload; chưa xác nhận picker hoặc file",
                            extra={"tiktok_context": dict(upload_context)}),
                        on_upload_context=lambda details: upload_context.update(details),
                        on_file_picker_opened=lambda at: record_milestone(None, "file_picker_opened", at,
                            "Đã mở picker video TikTok; chưa xác nhận file được chọn"),
                        on_file_selection_method=lambda method: selection_evidence.update(method=method),
                        on_file_injected=lambda at: record_milestone("file_injected_at", "file_selected", at,
                            "Playwright đã chọn file đúng của job; đang chờ TikTok xác nhận đã nhận hoặc xử lý xong",
                            extra={"selection_evidence": selection_evidence["method"],
                                   "expected_file_name": expected_file["name"],
                                   "expected_file_size": expected_file["size"]}),
                        on_upload_resumed=lambda at: record_milestone(
                            "file_injected_at" if delivery.file_injected_at is None else None,
                            "file_selected", at,
                            "Đã xác minh tên/kích thước file trong composer khớp file job; TikTok receipt vẫn được kiểm tra riêng",
                            extra={"selection_evidence": "current_input_or_media_filename_match",
                                   "expected_file_name": expected_file["name"],
                                   "expected_file_size": expected_file["size"]}),
                        on_tiktok_processing=lambda at: record_milestone(None, "tiktok_processing", at,
                            "TikTok đang nhận hoặc xử lý file", extra={"tiktok_processing_visible": True}),
                        on_caption_confirmed=lambda at: record_milestone(None, "caption_confirmed", at,
                            "Caption editor đã khớp nguyên văn tiêu đề YouTube", extra={"caption_match": "exact"}),
                        on_upload_complete=lambda at: record_milestone(None, "upload_complete", at,
                            "TikTok đã hoàn tất xử lý file; chưa bấm Đăng", extra={"tiktok_receipt_confirmed": True}),
                        on_post_ready=lambda at: record_milestone("post_ready_at", "ready_to_publish", at,
                            "Caption, file và nút Đăng đã sẵn sàng"),
                        on_publish_intent=before_post_click,
                        on_post_confirmation_clicked=lambda at: record_milestone(
                            None, "publish_confirmation_clicked", at,
                            "TikTok yêu cầu xác nhận kiểm tra bản quyền; đã bấm Post now theo đúng hộp thoại này",
                            warning=True, extra={"confirmation": "copyright_check_incomplete"}),
                        on_post_clicked=lambda at: record_milestone("post_clicked_at", "sent_pending_verification", at,
                            "Đã hoàn tất thao tác Đăng (bao gồm Post now nếu TikTok yêu cầu); đang chờ xác minh bài công khai", warning=True),
                        allow_post_click=(channel.posting_mode == "direct"),
                        resume_existing_upload=bool(has_file_selection_attempt(db, delivery) or delivery.file_injected_at))
                    final_old_status = delivery.status
                    delivery.post_clicked_at = result.get("clicked_at") or delivery.post_clicked_at
                    delivery.tiktok_video_id = result.get("tiktok_video_id") or delivery.tiktok_video_id
                    delivery.verification_url = result.get("verification_url") or delivery.verification_url
                    if result.get("status") == "sent_pending_verification" and not delivery.publish_intent_at:
                        delivery.publish_intent_at = datetime.now(timezone.utc)
                    if delivery.publish_intent_at or delivery.post_clicked_at:
                        delivery.status = "sent_pending_verification"
                        delivery.error = result.get("message") or "TikTok UI chưa chứng minh bài đã công khai; đang chờ xác minh riêng."
                    elif result.get("status") == "manual_review":
                        delivery.status = "manual_review"
                        delivery.error = result.get("message") or "Cần kiểm tra profile TikTok thủ công."
                    elif result.get("status") == "ready_to_publish":
                        delivery.status = "ready_to_publish"
                        delivery.error = result.get("message") or "Đã tải và điền caption; đang chờ người dùng đăng thủ công."
                    elif result.get("status") == "dry_run":
                        delivery.status = "dry_run"
                        delivery.error = result.get("message") or "Dry-Run: không bấm Đăng."
                    elif result.get("status") in {"needs_login", "failed"}:
                        # Login, CAPTCHA, or a changed UI must be reviewed rather than retried blindly.
                        delivery.status = "manual_review"
                        delivery.error = result.get("message") or "GenLogin/TikTok cần kiểm tra thủ công."
                    if delivery.status == "sent_pending_verification":
                        delivery.next_verification_at = datetime.now(timezone.utc) + timedelta(seconds=30) if delivery.verification_url else None
                        delivery.next_attempt_at = None
                except Exception as exc:
                    final_old_status = delivery.status
                    safe_message = self._safe_exception_message(exc)
                    if delivery.publish_intent_at or delivery.post_clicked_at:
                        delivery.status = "sent_pending_verification"
                        delivery.error = f"Kết quả sau ý định bấm Đăng chưa xác định ({type(exc).__name__}); không gửi lại. {safe_message}"
                        delivery.next_verification_at = datetime.now(timezone.utc) + timedelta(seconds=30) if delivery.verification_url else None
                        delivery.next_attempt_at = None
                    elif delivery.status == "file_selection_pending" and not delivery.file_injected_at:
                        delivery.status = "manual_review"
                        delivery.error = f"Đã bắt đầu chọn file nhưng chưa xác minh TikTok nhận video ({type(exc).__name__}); cần kiểm tra composer và không chọn lại file. {safe_message}"
                        delivery.next_attempt_at = None
                    elif delivery.file_injected_at:
                        delivery.status = "manual_review"
                        delivery.error = f"File đã được chọn nhưng chưa xác minh TikTok xử lý xong video ({type(exc).__name__}); cần kiểm tra profile. {safe_message}"
                        delivery.next_attempt_at = None
                    elif delivery.attempt_count < delivery.max_attempts:
                        delay = min(600, 30 * (2 ** max(0, delivery.attempt_count - 1)))
                        delivery.status = "retry"
                        delivery.error = f"Lỗi trước khi chọn file ({type(exc).__name__}); thử lại sau {delay}s: {safe_message}"
                        delivery.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
                    else:
                        delivery.status = "manual_review"
                        delivery.error = f"Đã hết số lần thử trước khi chọn file ({type(exc).__name__}): {safe_message}"
                        delivery.next_attempt_at = None
                delivery.attempt_lease_expires_at = None
                if result.get("status") == "manual_review" and result.get("stage"):
                    failure_stage = result.get("stage")
                else:
                    failure_stage = None
                self._log_delivery_event(db, video, delivery, delivery.status,
                    delivery.error or "Hoàn tất bước gửi file; chờ trạng thái tiếp theo.", datetime.now(timezone.utc),
                    warning=delivery.status in {"manual_review", "retry", "sent_pending_verification"},
                    extra={"profile_label": profile.label, "old_status": final_old_status,
                           "failure_stage": failure_stage,
                           "failure_reason": result.get("reason") if failure_stage else None,
                           "tiktok_context": upload_context or None})
                db.commit()
                if delivery.post_clicked_at and delivery.attempt_id:
                    notification_exists = db.query(VideoLog.id).filter(
                        VideoLog.video_id == video.id,
                        VideoLog.step == "upload",
                        VideoLog.details_json.like(f"%{delivery.attempt_id}%"),
                        VideoLog.details_json.like('%"telegram_notification"%'),
                    ).first()
                    if not notification_exists:
                        from backend.services.telegram_notifier import TelegramNotifier
                        elapsed = _elapsed_seconds(video.detected_at, delivery.post_clicked_at)
                        ok, notification_message = await TelegramNotifier().send_post_notification(
                            title=video.title or "(không có tiêu đề)",
                            channel=channel.title or channel.channel_id,
                            video_id=video.youtube_video_id,
                            profile_id=profile.profile_id,
                            seconds_since_websub=elapsed,
                            clicked_at=delivery.post_clicked_at,
                        )
                        self._log_delivery_event(db, video, delivery, delivery.status,
                            "Đã gửi thông báo Telegram sau thao tác Post." if ok else
                            f"Không gửi được thông báo Telegram: {notification_message}",
                            datetime.now(timezone.utc), warning=not ok,
                            extra={"telegram_notification": "sent" if ok else "failed",
                                   "seconds_since_websub_to_post": round(elapsed, 3)})
                        db.commit()
        states = [d.status for d in db.query(VideoDelivery).filter(
            VideoDelivery.video_id == video.id, VideoDelivery.profile_id.in_(active_profile_ids)).all()]
        self._update_parent_delivery_status(video, states)
        if video.status in {"ready", "ready_to_publish"}:
            due_times = [d.next_attempt_at for d in deliveries if d.status == "retry" and d.next_attempt_at]
            video.next_retry_at = min(due_times) if due_times else None
        else:
            video.next_retry_at = None
        db.commit()
        if "sent_pending_verification" in states:
            from backend.services.tiktok_verifier import tiktok_verification_worker
            tiktok_verification_worker.wake()

    def _claim_video(self, db, video_id):
        now = datetime.now(timezone.utc)
        token = str(uuid.uuid4())
        claimed = db.query(Video).filter(
            Video.id == video_id,
            Video.status.in_(("queued", "downloaded", "ready")),
            or_(Video.worker_lease_expires_at.is_(None), Video.worker_lease_expires_at <= now),
            or_(Video.next_retry_at.is_(None), Video.next_retry_at <= now)
        ).update({"worker_claim_token": token,
                  "worker_lease_expires_at": now + timedelta(seconds=VIDEO_CLAIM_LEASE_SECONDS)},
                 synchronize_session=False)
        db.commit()
        return token if claimed == 1 else None

    async def _renew_video_claim(self, video_id, claim_token):
        while True:
            await asyncio.sleep(VIDEO_CLAIM_LEASE_SECONDS / 4)
            hb_db = SessionLocal()
            try:
                now = datetime.now(timezone.utc)
                renewed = hb_db.query(Video).filter(
                    Video.id == video_id, Video.worker_claim_token == claim_token
                ).update({"worker_lease_expires_at": now + timedelta(seconds=VIDEO_CLAIM_LEASE_SECONDS)},
                         synchronize_session=False)
                hb_db.commit()
                if not renewed:
                    return
            except Exception:
                hb_db.rollback()
                logger.warning("Could not renew a worker lease for video %s.", video_id)
            finally:
                hb_db.close()

    async def process_single_video(self, video_id: int, db: Optional[Session] = None):
        should_close = False
        if db is None:
            db = SessionLocal()
            should_close = True
        claim_token = None
        heartbeat = None
        preparation_tasks = []
        preparations_finished = False
        try:
            video = db.query(Video).filter(Video.id == video_id).first()
            if not video:
                return
            claim_token = self._claim_video(db, video_id)
            if not claim_token:
                return
            db.refresh(video)
            if should_close:
                heartbeat = asyncio.create_task(self._renew_video_claim(video_id, claim_token))
            channel = video.channel
            worker_started = datetime.now(timezone.utc)
            video.worker_started_at = worker_started
            db.add(VideoLog(video_id=video.id, step="worker", status="info",
                message=f"Worker bắt đầu xử lý job video {video.youtube_video_id} (+{_elapsed_seconds(video.detected_at, worker_started):.1f}s từ WebSub).",
                details_json=json.dumps({"worker_started_at": worker_started.isoformat(),
                    "youtube_video_id": video.youtube_video_id, "worker_attempt_id": claim_token,
                    "seconds_since_websub": round(_elapsed_seconds(video.detected_at, worker_started), 3)}),
                created_at=worker_started))
            db.commit()

            if not channel.rights_confirmed:
                video.status = "failed"
                video.error_message = "Chưa xác nhận quyền sử dụng và phân phối video của kênh."
                db.commit()
                return

            # Open the target profile's TikTok upload page in parallel with download.
            # Dry-Run deliberately does not access GenLogin or a TikTok account.
            preparation_tasks = self._begin_profile_preparations(db, video, channel)

            # ---------------------------------------------------------
            # Step 1: Download if queued
            # ---------------------------------------------------------
            if video.status == "queued":
                now = datetime.now(timezone.utc)
                if video.next_retry_at and _as_utc(video.next_retry_at) > now:
                    if preparation_tasks:
                        await self._finish_profile_preparations(db, video, preparation_tasks)
                        preparations_finished = True
                    return
                ok, msg = await asyncio.to_thread(VideoDownloader.download, db, video)
                if not ok:
                    if preparation_tasks:
                        await self._finish_profile_preparations(db, video, preparation_tasks)
                        preparations_finished = True
                    return

            # Refresh video instance
            db.refresh(video)

            # ---------------------------------------------------------
            # Step 2: Transition directly to ready (FFmpeg processing removed)
            # ---------------------------------------------------------
            if video.status == "downloaded":
                video.status = "ready"
                db.add(VideoLog(
                    video_id=video.id,
                    step="worker",
                    status="info",
                    message="Video gốc đã tải xong; sẵn sàng để gửi trực tiếp lên TikTok (không qua FFmpeg).",
                    created_at=datetime.now(timezone.utc)
                ))
                db.commit()

            db.refresh(video)
            if preparation_tasks:
                await self._finish_profile_preparations(db, video, preparation_tasks)
                preparations_finished = True

            # ---------------------------------------------------------
            # Step 3: distribute only after media and profile prep have completed.
            if video.status in {"ready"}:
                await self.distribute_ready_video(db, video, channel)

        except Exception as e:
            logger.error("Processing video %s failed (%s).", video_id, type(e).__name__)
            try:
                if preparation_tasks and not preparations_finished:
                    await self._finish_profile_preparations(db, video, preparation_tasks)
                    preparations_finished = True
                video = db.query(Video).filter(Video.id == video_id).first()
                if video and video.status in {"queued", "downloaded", "ready", "processing"}:
                    video.retry_count = (video.retry_count or 0) + 1
                    if video.retry_count <= video.max_retries:
                        delay = min(1800, 30 * (2 ** (video.retry_count - 1)))
                        video.status = "queued" if not video.raw_file_path else "downloaded"
                        video.next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
                        video.error_message = f"Worker lỗi trước khi gửi bài ({type(e).__name__}); thử lại sau {delay}s (lần {video.retry_count}/{video.max_retries})."
                    else:
                        video.status = "failed"
                        video.error_message = f"Đã hết số lần thử worker ({type(e).__name__}); cần kiểm tra thủ công."
                    db.add(VideoLog(video_id=video.id, step="worker", status="warning",
                        message=video.error_message, details_json=json.dumps({"worker_attempt_id": claim_token,
                            "youtube_video_id": video.youtube_video_id, "error_type": type(e).__name__}),
                        created_at=datetime.now(timezone.utc)))
                    db.commit()
            except Exception:
                db.rollback()
        finally:
            if preparation_tasks and not preparations_finished:
                try:
                    await self._finish_profile_preparations(db, video, preparation_tasks)
                except Exception:
                    db.rollback()
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if claim_token:
                try:
                    db.query(Video).filter(Video.id == video_id, Video.worker_claim_token == claim_token).update(
                        {"worker_claim_token": None, "worker_lease_expires_at": None}, synchronize_session=False)
                    db.commit()
                except Exception:
                    db.rollback()
            if should_close:
                db.close()

    async def run_loop(self):
        """Worker loop that runs continuously 24/7."""
        self.is_running = True
        self._loop = asyncio.get_running_loop()
        logger.info("Starting QueueWorker 24/7 processing loop...")
        
        # Run crash recovery first and periodically to reclaim expired work leases.
        self.recover_interrupted_jobs()
        last_recovery = asyncio.get_running_loop().time()

        while self.is_running:
            # Clear before querying: a notification arriving during the query sets
            # the event and cannot be lost between the empty result and wait().
            self._wake_event.clear()
            self.last_run = datetime.now(timezone.utc)
            db = SessionLocal()
            try:
                now = datetime.now(timezone.utc)
                if asyncio.get_running_loop().time() - last_recovery >= 30:
                    db.close()
                    self.recover_interrupted_jobs()
                    last_recovery = asyncio.get_running_loop().time()
                    db = SessionLocal()
                video = db.query(Video).filter(
                    Video.status.in_(["queued", "downloaded", "ready"]),
                    or_(Video.next_retry_at.is_(None), Video.next_retry_at <= now),
                    or_(Video.worker_lease_expires_at.is_(None), Video.worker_lease_expires_at <= now)
                ).order_by(Video.created_at.asc()).first()

                if video:
                    vid_id = video.id
                    db.close() # Close session during processing
                    await self.process_single_video(vid_id)
                else:
                    db.close()
                    try:
                        # WebSub wakes this event immediately; a short poll also
                        # sees jobs claimed or inserted by another app process.
                        await asyncio.wait_for(self._wake_event.wait(), timeout=3.0)
                    except asyncio.TimeoutError:
                        pass

            except Exception as e:
                logger.error("Queue worker loop failed (%s).", type(e).__name__)
                if 'db' in locals():
                    db.close()
                await asyncio.sleep(5)

    def start(self):
        if not self.is_running:
            self._task = asyncio.create_task(self.run_loop())

    def stop(self):
        self.is_running = False
        if self._task:
            self._task.cancel()

queue_worker = QueueWorker()
