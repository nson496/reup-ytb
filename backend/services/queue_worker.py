import os
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional
from sqlalchemy import or_

from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.database import SessionLocal
from backend.models.database_models import Video, Channel, VideoLog, ChannelProfileLink, GenLoginProfile, VideoDelivery
from backend.services.downloader import VideoDownloader
from backend.services.processor import VideoProcessor
from backend.services.genlogin_client import GenLoginClient
from backend.services.storage_manager import StorageManager

logger = logging.getLogger(__name__)
_PROFILE_UPLOAD_LOCKS = {}


def _as_utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _elapsed_seconds(started_at, ended_at):
    started_at = _as_utc(started_at)
    ended_at = _as_utc(ended_at)
    return max(0.0, (ended_at - started_at).total_seconds()) if started_at and ended_at else 0.0


def _profile_upload_lock(profile_id):
    key = str(profile_id)
    if key not in _PROFILE_UPLOAD_LOCKS:
        _PROFILE_UPLOAD_LOCKS[key] = asyncio.Lock()
    return _PROFILE_UPLOAD_LOCKS[key]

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
            # 1. Recover jobs stuck in 'downloading'
            stuck_downloads = db.query(Video).filter(Video.status == "downloading").all()
            for v in stuck_downloads:
                v.status = "queued"
                v.error_message = "Khôi phục sau khi worker khởi động lại (đã reset về hàng chờ tải)."
                db.add(VideoLog(
                    video_id=v.id,
                    step="system",
                    status="warning",
                    message="Phát hiện tiến trình tải dở trước khi khởi động lại. Đã tự động đưa về hàng chờ tải.",
                    created_at=now
                ))
            
            # 2. Recover jobs stuck in 'processing'
            stuck_processing = db.query(Video).filter(Video.status == "processing").all()
            for v in stuck_processing:
                if v.raw_file_path and os.path.exists(v.raw_file_path):
                    v.status = "downloaded"
                    v.error_message = "Khôi phục sau khi worker khởi động lại (reset về trạng thái đã tải để chạy lại FFmpeg)."
                else:
                    v.status = "queued"
                    v.error_message = "Không tìm thấy file gốc sau khi khởi động lại. Đưa về hàng chờ tải lại."
                db.add(VideoLog(
                    video_id=v.id,
                    step="system",
                    status="warning",
                    message="Phát hiện tiến trình xử lý FFmpeg dở dang. Đã khôi phục an toàn.",
                    created_at=now
                ))

            # A crash after clicking Post is ambiguous. Never auto-submit again.
            stuck_uploads = db.query(Video).filter(Video.status == "uploading").all()
            for v in stuck_uploads:
                v.status = "needs_review"
                v.error_message = "Tiến trình dừng trong lúc đăng; cần kiểm tra TikTok trước khi thử lại để tránh đăng trùng."
                db.add(VideoLog(
                    video_id=v.id,
                    step="system",
                    status="warning",
                    message="Tiến trình dừng trong lúc đăng. Chuyển sang 'cần kiểm tra'; không tự gửi lại.",
                    created_at=now
                ))

            for delivery in db.query(VideoDelivery).filter(VideoDelivery.status == "uploading").all():
                if delivery.post_clicked_at:
                    delivery.status = "sent_pending_verification"
                    delivery.next_verification_at = now
                    delivery.error = "Đã bấm Post trước khi backend dừng; đang chờ xác minh, không gửi lại."
                else:
                    delivery.status = "needs_review"
                    delivery.error = "Backend dừng trong lúc tải lên; cần kiểm tra profile trước khi thử lại."
            for video_id in {d.video_id for d in db.query(VideoDelivery).all()}:
                parent = db.query(Video).filter(Video.id == video_id).first()
                states = [d.status for d in db.query(VideoDelivery).filter_by(video_id=video_id).all()]
                if parent and not any(s in {"pending", "retry", "uploading"} for s in states):
                    if "needs_review" in states or "failed" in states:
                        parent.status = "needs_review"
                    elif "sent_pending_verification" in states:
                        parent.status = "sent_pending_verification"
                    elif "needs_login" in states:
                        parent.status = "waiting_login"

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

    def generate_caption(self, video: Video, channel: Channel) -> str:
        template = channel.caption_template or "{title}"
        caption = template.replace("{title}", video.title or "")
        caption = caption.replace("{channel_title}", channel.title or "")
        caption = caption.replace("{channel_id}", channel.channel_id or "")
        caption = caption.replace("{video_id}", video.youtube_video_id or "")
        return caption.strip()

    async def distribute_ready_video(self, db: Session, video: Video, channel: Channel, caption_override: Optional[str] = None):
        links = db.query(ChannelProfileLink).join(GenLoginProfile).filter(
            ChannelProfileLink.channel_id == channel.id, GenLoginProfile.is_active == True).all()
        if not links:
            video.status = "waiting_profile"
            video.error_message = "Video is ready; waiting for a linked GenLogin profile."
            db.commit()
            return
        file_path = video.processed_file_path or video.raw_file_path
        caption = caption_override or self.generate_caption(video, channel)
        for link in links:
            delivery = db.query(VideoDelivery).filter_by(video_id=video.id, profile_id=link.profile_id).first()
            if delivery is None:
                db.add(VideoDelivery(video_id=video.id, profile_id=link.profile_id, status="pending", caption=caption))
            elif caption_override and delivery.status in {"pending", "retry"}:
                delivery.caption = caption_override
        db.commit()
        deliveries = db.query(VideoDelivery).filter_by(video_id=video.id).all()
        now = datetime.now(timezone.utc)
        pending_deliveries = [d for d in deliveries if d.status in {"pending", "retry", "needs_login"}
            and d.post_clicked_at is None and (not d.next_attempt_at or _as_utc(d.next_attempt_at) <= now)]
        for delivery in pending_deliveries[:max(1, settings.GENLOGIN_MAX_CONCURRENT)]:
            if settings.EFFECTIVE_DRY_RUN:
                delivery.status = "dry_run"
                delivery.error = "Dry-Run: GenLogin was not opened and no TikTok post was made."
                delivery.next_attempt_at = None
                db.commit()
                continue
            if not file_path or not os.path.isfile(file_path) or os.path.getsize(file_path) <= 0:
                delivery.status, delivery.error = "failed", "Processed video file was not found."
                db.commit()
                continue
            async with _profile_upload_lock(delivery.profile_id):
                # Another path (for example, a manual-post request) may have
                # claimed this profile while this worker waited for its lock.
                db.refresh(delivery)
                if delivery.status not in {"pending", "retry", "needs_login"} or delivery.post_clicked_at:
                    continue
                profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
                if not profile or not profile.is_active:
                    delivery.status = "needs_login"
                    delivery.error = "GenLogin profile chưa tồn tại hoặc đang tắt."
                    delivery.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=60)
                    db.commit()
                    continue

                # Save before external side effect; ambiguous crashes are never auto-retried.
                started_at = datetime.now(timezone.utc)
                delivery.status = "uploading"
                delivery.error = None
                delivery.next_attempt_at = None
                db.add(VideoLog(video_id=video.id, step="upload", status="info",
                    message=f"Bắt đầu gửi file vào GenLogin profile {delivery.profile_id}.",
                    details_json=__import__("json").dumps({"event_at": started_at.isoformat(), "profile_id": delivery.profile_id}),
                    created_at=started_at))
                db.commit()
                try:
                    def record_milestone(field, event_at, label):
                        setattr(delivery, field, event_at)
                        elapsed = _elapsed_seconds(video.worker_started_at or video.detected_at, event_at)
                        db.add(VideoLog(video_id=video.id, step="upload", status="warning",
                            message=f"{label} trên profile {delivery.profile_id} (+{elapsed:.1f}s từ lúc worker bắt đầu).",
                            details_json=__import__("json").dumps({"event_at": event_at.isoformat(),
                                "profile_id": delivery.profile_id, "elapsed_seconds": round(elapsed, 3)}),
                            created_at=event_at))
                        db.commit()
                    result = await GenLoginClient().upload_to_tiktok(
                        profile.profile_id, file_path, delivery.caption or caption,
                        on_file_injected=lambda at: record_milestone("file_injected_at", at, "Đã chọn file trong TikTok"),
                        on_post_ready=lambda at: record_milestone("post_ready_at", at, "Nút Post đã sẵn sàng"),
                        on_post_clicked=lambda at: record_milestone("post_clicked_at", at, "Đã bấm Post; chờ xác minh công khai"))
                    delivery.status = result["status"]
                    delivery.error = result.get("message")
                    delivery.post_clicked_at = result.get("clicked_at") or delivery.post_clicked_at
                    delivery.tiktok_video_id = result.get("tiktok_video_id") or delivery.tiktok_video_id
                    delivery.verification_url = result.get("verification_url") or delivery.verification_url
                    if delivery.post_clicked_at or delivery.status == "published":
                        # The composer UI cannot prove public visibility; only the
                        # separate verifier may set this state.
                        delivery.status = "sent_pending_verification"
                        delivery.error = delivery.error or "TikTok UI chưa phải bằng chứng bài đã công khai; đang chờ xác minh riêng."
                    if delivery.status == "sent_pending_verification":
                        delivery.next_verification_at = datetime.now(timezone.utc) + timedelta(seconds=30) if delivery.verification_url else None
                        delivery.next_attempt_at = None
                    elif delivery.status == "needs_login":
                        delivery.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=60)
                except Exception as exc:
                    delivery.status = "sent_pending_verification" if delivery.post_clicked_at else "needs_login"
                    safe_message = str(exc) if isinstance(exc, RuntimeError) else "GenLogin hoặc TikTok UI phát sinh lỗi; xem cấu hình và trạng thái profile."
                    delivery.error = f"{type(exc).__name__}: {safe_message[:900]}"
                    if delivery.post_clicked_at:
                        delivery.next_verification_at = datetime.now(timezone.utc) + timedelta(seconds=30)
                    else:
                        delivery.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=60)
                db.commit()
        states = [d.status for d in db.query(VideoDelivery).filter_by(video_id=video.id).all()]
        video.status = "published" if states and all(s == "published" for s in states) else (
            "dry_run" if states and all(s == "dry_run" for s in states) else
            "ready" if any(s in {"pending", "retry", "uploading"} for s in states) else
            "waiting_login" if "needs_login" in states else
            "sent_pending_verification" if "sent_pending_verification" in states else
            "needs_review" if any(s in {"needs_review", "failed"} for s in states) else "ready")
        if video.status == "waiting_login":
            due_times = [d.next_attempt_at for d in db.query(VideoDelivery).filter_by(video_id=video.id).all()
                         if d.status == "needs_login" and d.next_attempt_at]
            video.next_retry_at = min(due_times) if due_times else None
        else:
            video.next_retry_at = None
        db.commit()
        if "sent_pending_verification" in states:
            from backend.services.tiktok_verifier import tiktok_verification_worker
            tiktok_verification_worker.wake()

    async def process_single_video(self, video_id: int, db: Optional[Session] = None):
        should_close = False
        if db is None:
            db = SessionLocal()
            should_close = True
        try:
            video = db.query(Video).filter(Video.id == video_id).first()
            if not video:
                return

            channel = video.channel
            worker_started = datetime.now(timezone.utc)
            video.worker_started_at = worker_started
            db.add(VideoLog(video_id=video.id, step="worker", status="info",
                message=f"Worker bắt đầu xử lý (+{_elapsed_seconds(video.detected_at, worker_started):.1f}s từ WebSub).",
                details_json=__import__("json").dumps({"worker_started_at": worker_started.isoformat(),
                    "seconds_since_detection": round(_elapsed_seconds(video.detected_at, worker_started), 3)}),
                created_at=worker_started))
            db.commit()

            # ---------------------------------------------------------
            # Step 1: Download if queued
            # ---------------------------------------------------------
            if video.status == "queued":
                if not channel.rights_confirmed:
                    video.status = "failed"
                    video.error_message = "Chưa xác nhận quyền sở hữu nội dung kênh."
                    db.commit()
                    return

                # Check retry backoff
                now = datetime.now(timezone.utc)
                if video.next_retry_at and _as_utc(video.next_retry_at) > now:
                    # Still in backoff window
                    return

                ok, msg = await asyncio.to_thread(VideoDownloader.download, db, video)
                if not ok:
                    # Download failed or rescheduled with backoff
                    return

            # Refresh video instance
            db.refresh(video)

            # ---------------------------------------------------------
            # Step 2: FFmpeg processing if downloaded
            # ---------------------------------------------------------
            if video.status == "downloaded":
                # Prefer the metadata written by this same yt-dlp download. Only
                # invoke ffprobe if yt-dlp omitted duration or dimensions.
                if video.duration_seconds and video.width and video.height:
                    is_short = VideoProcessor.is_short_format(video.duration_seconds, video.width, video.height)
                else:
                    is_short = await asyncio.to_thread(VideoProcessor.probe_short_format, video.raw_file_path)
                if is_short is None:
                    video.retry_count += 1
                    if video.retry_count <= video.max_retries:
                        backoff = min(1800, 30 * (2 ** (video.retry_count - 1)))
                        video.status = "queued"
                        video.next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=backoff)
                        video.error_message = f"ffprobe chưa đọc được video mới; thử lại sau {backoff}s."
                    else:
                        video.status = "failed"
                        video.error_message = "Không thể đọc file video sau nhiều lần thử."
                    db.add(VideoLog(video_id=video.id, step="process", status="warning",
                        message=video.error_message, created_at=datetime.now(timezone.utc)))
                    db.commit()
                    return
                if not is_short:
                    video.status = "skipped"
                    video.error_message = "Không phải Shorts đủ điều kiện: chỉ xử lý video 3–180 giây, khung hình vuông hoặc dọc."
                    db.add(VideoLog(video_id=video.id, step="process", status="info",
                        message=video.error_message, created_at=datetime.now(timezone.utc)))
                    db.commit()
                    return
                ok, msg = await asyncio.to_thread(VideoProcessor.process_video, db, video)
                if not ok:
                    return

            db.refresh(video)

            # ---------------------------------------------------------
            # Step 3: distribute once to each linked GenLogin profile
            if video.status in {"ready", "waiting_login"}:
                await self.distribute_ready_video(db, video, channel)

        except Exception as e:
            logger.error("Processing video %s failed (%s).", video_id, type(e).__name__)
        finally:
            if should_close:
                db.close()

    async def run_loop(self):
        """Worker loop that runs continuously 24/7."""
        self.is_running = True
        self._loop = asyncio.get_running_loop()
        logger.info("Starting QueueWorker 24/7 processing loop...")
        
        # Run crash recovery first
        self.recover_interrupted_jobs()

        while self.is_running:
            # Clear before querying: a notification arriving during the query sets
            # the event and cannot be lost between the empty result and wait().
            self._wake_event.clear()
            self.last_run = datetime.now(timezone.utc)
            db = SessionLocal()
            try:
                now = datetime.now(timezone.utc)
                video = db.query(Video).filter(
                    Video.status.in_(["queued", "downloaded", "ready", "waiting_login"]),
                    or_(Video.next_retry_at.is_(None), Video.next_retry_at <= now)
                ).order_by(Video.created_at.asc()).first()

                if video:
                    vid_id = video.id
                    db.close() # Close session during processing
                    await self.process_single_video(vid_id)
                else:
                    next_retry = db.query(Video.next_retry_at).filter(
                        Video.status.in_(["queued", "ready", "waiting_login"]),
                        Video.next_retry_at.is_not(None)
                    ).order_by(Video.next_retry_at.asc()).first()
                    db.close()
                    if next_retry and next_retry[0]:
                        delay = max(0.05, _elapsed_seconds(datetime.now(timezone.utc), _as_utc(next_retry[0])))
                        try:
                            await asyncio.wait_for(self._wake_event.wait(), timeout=delay)
                        except asyncio.TimeoutError:
                            pass
                    else:
                        await self._wake_event.wait()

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
