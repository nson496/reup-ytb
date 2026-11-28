from typing import Dict, Any, List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import func, desc

from backend.core.config import settings
from backend.database import get_db
from backend.api.auth import get_current_user
from backend.models.database_models import User, Channel, Video, VideoLog, TikTokAccount
from backend.models.schemas import SystemStatusOut, WorkerHealthOut
from backend.services.storage_manager import StorageManager
from backend.services.quota_governor import QuotaGovernor
from backend.services.queue_worker import queue_worker
from backend.services.poller_scheduler import poller_scheduler

router = APIRouter(prefix="/api/system", tags=["System"])

@router.get("/status", response_model=SystemStatusOut)
def get_system_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    total_channels = db.query(func.count(Channel.id)).scalar() or 0
    active_channels = db.query(func.count(Channel.id)).filter(Channel.is_active == True).scalar() or 0
    total_videos = db.query(func.count(Video.id)).scalar() or 0

    # Queue status breakdown
    statuses = ["detected", "queued", "downloading", "downloaded", "processing", "ready", "waiting_profile", "waiting_login", "uploading", "sent_pending_verification", "published", "draft", "dry_run", "needs_review", "failed", "skipped"]
    queue_counts = {}
    for st in statuses:
        count = db.query(func.count(Video.id)).filter(Video.status == st).scalar() or 0
        queue_counts[st] = count

    storage_stats = StorageManager.get_storage_stats()
    quota_stats = QuotaGovernor.get_stats(db, active_channel_count=active_channels)

    tiktok_account = db.query(TikTokAccount).filter(TikTokAccount.is_active == True).first()
    tiktok_status = {
        "connected": tiktok_account is not None,
        "account_name": tiktok_account.display_name if tiktok_account else None,
        "expires_at": tiktok_account.expires_at.isoformat() if tiktok_account and tiktok_account.expires_at else None,
        "scopes": tiktok_account.scopes if tiktok_account else None,
    }

    workers = WorkerHealthOut(
        poller_status="running" if poller_scheduler.is_running else "stopped",
        queue_worker_status="running" if queue_worker.is_running else "stopped",
        last_poller_run=poller_scheduler.last_run,
        last_worker_run=queue_worker.last_run
    )

    # Fetch recent errors
    error_logs = db.query(VideoLog).filter(VideoLog.status == "error").order_by(desc(VideoLog.created_at)).limit(10).all()
    recent_errors = []
    for el in error_logs:
        recent_errors.append({
            "id": el.id,
            "video_id": el.video_id,
            "step": el.step,
            "message": el.message,
            "timestamp": el.created_at.isoformat()
        })

    from backend.services.websub_client import WebSubClient
    callback_url = WebSubClient.get_callback_url()

    return SystemStatusOut(
        app_version=settings.APP_VERSION,
        env=settings.ENV,
        dry_run=settings.EFFECTIVE_DRY_RUN,
        websub_port=settings.WEBSUB_PORT,
        webhook_base_url=settings.WEBHOOK_BASE_URL,
        websub_callback_url=callback_url,
        total_channels=total_channels,
        active_channels=active_channels,
        total_videos=total_videos,
        queue_stats=queue_counts,
        storage_usage=storage_stats,
        quota_stats=quota_stats,
        tiktok_status=tiktok_status,
        workers=workers,
        recent_errors=recent_errors
    )
