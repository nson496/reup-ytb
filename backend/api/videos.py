import json
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import desc
from pydantic import BaseModel

from backend.database import get_db
from backend.api.auth import get_current_user
from backend.models.database_models import Video, VideoLog, User, VideoDelivery, GenLoginProfile
from backend.models.schemas import VideoOut, VideoLogOut, VideoManualPostRequest
from backend.services.queue_worker import QueueWorker, has_file_selection_attempt, queue_worker
from backend.core.config import settings

router = APIRouter(prefix="/api/videos", tags=["Videos"])


class VerificationURLRequest(BaseModel):
    verification_url: str


class RetryDeliveryRequest(BaseModel):
    confirmed_clear: bool = False

def _deliveries(db: Session, video_id: int):
    rows = db.query(VideoDelivery, GenLoginProfile).join(GenLoginProfile, VideoDelivery.profile_id == GenLoginProfile.id).filter(VideoDelivery.video_id == video_id).all()
    return [{"id": delivery.id, "profile_id": profile.profile_id, "label": profile.label, "status": delivery.status,
        "error": delivery.error, "caption": delivery.caption,
        "composer_conflict": bool(
            delivery.status == "manual_review" and delivery.error and
            delivery.error.startswith("Composer TikTok đang có media hoặc tiến trình không khớp file job")
        ),
        "attempt_id": delivery.attempt_id, "attempt_count": delivery.attempt_count,
        "max_attempts": delivery.max_attempts, "next_attempt_at": delivery.next_attempt_at,
        "publish_intent_at": delivery.publish_intent_at,
        "file_selection_attempted": has_file_selection_attempt(db, delivery),
        "file_injected_at": delivery.file_injected_at,
        "post_ready_at": delivery.post_ready_at, "post_clicked_at": delivery.post_clicked_at,
        "confirmed_at": delivery.confirmed_at, "tiktok_video_id": delivery.tiktok_video_id,
        "verification_url": delivery.verification_url}
        for delivery, profile in rows]


@router.post("/{video_id}/deliveries/{delivery_id}/verify")
def set_verification_url(video_id: int, delivery_id: int, req: VerificationURLRequest,
                         current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    delivery = db.query(VideoDelivery).filter_by(id=delivery_id, video_id=video_id).first()
    if not delivery:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt giao video/profile")
    if delivery.status != "sent_pending_verification":
        raise HTTPException(status_code=409, detail="Lượt giao này chưa ở trạng thái chờ xác minh")
    import re
    from urllib.parse import urlparse, urlunsplit
    parsed = urlparse(req.verification_url.strip())
    match = re.search(r"/video/(\d+)(?:/|$)", parsed.path)
    if parsed.hostname not in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"} or not match:
        raise HTTPException(status_code=400, detail="Nhập URL bài video công khai trên TikTok")
    delivery.tiktok_video_id = match.group(1)
    delivery.verification_url = urlunsplit(("https", "www.tiktok.com", parsed.path, "", ""))
    delivery.next_verification_at = datetime.now(timezone.utc)
    db.add(VideoLog(video_id=video_id, step="verify", status="info",
        message="Đã nhận URL TikTok để bước theo dõi kiểm tra; trạng thái chưa được đánh dấu công khai.",
        created_at=datetime.now(timezone.utc)))
    db.commit()
    from backend.services.tiktok_verifier import tiktok_verification_worker
    tiktok_verification_worker.wake()
    return {"status": delivery.status, "message": "Đã xếp URL vào bước xác minh công khai."}

@router.get("", response_model=List[VideoOut])
def list_videos(
    channel_id: Optional[int] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    query = db.query(Video)
    if channel_id:
        query = query.filter(Video.channel_id == channel_id)
    if status:
        query = query.filter(Video.status == status)
    if search:
        search_filter = f"%{search}%"
        query = query.filter((Video.title.ilike(search_filter)) | (Video.youtube_video_id.ilike(search_filter)))

    videos = query.order_by(desc(Video.detected_at)).offset(skip).limit(limit).all()
    
    out = []
    for v in videos:
        v_dict = {c.name: getattr(v, c.name) for c in v.__table__.columns}
        v_dict["channel_title"] = v.channel.title if v.channel else ""
        v_dict["logs"] = [] # Don't load all logs in list query for performance
        v_dict["deliveries"] = _deliveries(db, v.id)
        out.append(VideoOut(**v_dict))
    return out

@router.get("/{video_id}", response_model=VideoOut)
def get_video(
    video_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    video = db.query(Video).filter(Video.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Không tìm thấy video")

    v_dict = {c.name: getattr(video, c.name) for c in video.__table__.columns}
    v_dict["channel_title"] = video.channel.title if video.channel else ""
    v_dict["logs"] = [VideoLogOut.model_validate(l) for l in video.logs]
    v_dict["deliveries"] = _deliveries(db, video.id)
    return VideoOut(**v_dict)

@router.post("/{video_id}/retry", response_model=VideoOut)
def retry_video(
    video_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    video = db.query(Video).filter(Video.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Không tìm thấy video")

    now = datetime.now(timezone.utc)
    deliveries = db.query(VideoDelivery).filter_by(video_id=video.id).all()
    if any(d.post_clicked_at or d.publish_intent_at or d.status in {"sent_pending_verification", "published"}
           for d in deliveries):
        raise HTTPException(status_code=409, detail="Đã bấm Đăng hoặc chưa rõ kết quả; không thử lại toàn video để tránh đăng trùng. Hãy xác minh từng profile.")
    if any(d.status in {"manual_review", "needs_review"} for d in deliveries):
        raise HTTPException(status_code=409, detail="Có profile cần kiểm tra thủ công. Dùng nút thử lại riêng sau khi đã kiểm tra trạng thái TikTok.")
    # If video raw file exists, set to 'downloaded' or 'ready'; otherwise 'queued'
    if video.processed_file_path:
        video.status = "ready"
    elif video.raw_file_path:
        video.status = "downloaded"
    else:
        video.status = "queued"

    video.error_message = None
    video.retry_count = 0
    video.next_retry_at = None
    # Explicit user retry is safe only when no Post click was recorded.
    for delivery in deliveries:
        if delivery.status in {"failed", "needs_login", "dry_run"} and delivery.post_clicked_at is None and delivery.publish_intent_at is None and not has_file_selection_attempt(db, delivery) and delivery.file_injected_at is None:
            delivery.status = "retry"
            delivery.error = None

    db.add(VideoLog(
        video_id=video.id,
        step="system",
        status="info",
        message=f"Người dùng yêu cầu thử lại video thủ công. Trạng thái mới: {video.status}",
        created_at=now
    ))
    db.commit()
    db.refresh(video)
    queue_worker.wake()

    v_dict = {c.name: getattr(video, c.name) for c in video.__table__.columns}
    v_dict["channel_title"] = video.channel.title if video.channel else ""
    v_dict["logs"] = [VideoLogOut.model_validate(l) for l in video.logs]
    return VideoOut(**v_dict)


@router.post("/{video_id}/deliveries/{delivery_id}/retry")
def retry_delivery(video_id: int, delivery_id: int, req: RetryDeliveryRequest,
                   current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    delivery = db.query(VideoDelivery).filter_by(id=delivery_id, video_id=video_id).first()
    if not delivery:
        raise HTTPException(status_code=404, detail="Không tìm thấy lượt giao video/profile")
    if delivery.post_clicked_at or delivery.publish_intent_at or delivery.status in {"sent_pending_verification", "published"}:
        raise HTTPException(status_code=409, detail="Đã bấm Đăng hoặc kết quả chưa xác định; không thể gửi lại.")
    if delivery.status not in {"failed", "manual_review", "needs_review", "needs_login", "retry"}:
        raise HTTPException(status_code=409, detail=f"Không thể thử lại lượt giao ở trạng thái {delivery.status}.")
    video = db.query(Video).filter_by(id=video_id).first()
    if not video or not video.channel.rights_confirmed:
        raise HTTPException(status_code=409, detail="Chưa xác nhận quyền sử dụng và phân phối video.")
    now = datetime.now(timezone.utc)
    old_status = delivery.status
    old_attempt_id = delivery.attempt_id
    profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
    delivery.status = "retry"
    delivery.error = None
    delivery.next_attempt_at = now
    resuming_current_upload = bool(
        (has_file_selection_attempt(db, delivery) or delivery.file_injected_at) and not req.confirmed_clear
    )
    if not resuming_current_upload:
        delivery.file_injected_at = None
        delivery.post_ready_at = None
        delivery.profile_prepared_at = None
        delivery.attempt_id = None
        delivery.attempt_count = 0
    delivery.attempt_lease_expires_at = None
    video.status = "ready"
    video.next_retry_at = None
    db.add(VideoLog(video_id=video.id, step="upload", status="info",
        message=(f"Tiếp tục kiểm tra composer TikTok hiện tại trên profile {profile.profile_id if profile else delivery.profile_id}; "
                 f"không tự chọn lại file cho job {delivery.id}." if resuming_current_upload else
                 f"Người dùng xác nhận đã kiểm tra/dọn composer profile {profile.profile_id if profile else delivery.profile_id}; "
                 f"xếp lượt giao mới {delivery.id} sau trạng thái {old_status}."),
        details_json=json.dumps({"youtube_video_id": video.youtube_video_id,
            "job_id": delivery.id, "profile_id": profile.profile_id if profile else delivery.profile_id,
            "profile_label": profile.label if profile else None, "profile_db_id": delivery.profile_id,
            "attempt_id": old_attempt_id, "old_status": old_status,
            "new_status": "retry", "manual_retry": True,
            "resume_existing_upload": resuming_current_upload}, ensure_ascii=False),
        created_at=now))
    db.commit()
    queue_worker.wake()
    return {"status": delivery.status, "job_id": delivery.id, "attempt_id": delivery.attempt_id,
            "message": ("Đã xếp kiểm tra composer TikTok hiện tại; attempt ID được giữ nguyên và ứng dụng sẽ không chọn lại file."
                        if resuming_current_upload else
                        "Đã xếp lượt giao mới vào hàng chờ sau khi xác nhận trạng thái profile; sẽ kiểm tra composer trước khi chọn file.")}

@router.post("/{video_id}/skip", response_model=VideoOut)
def skip_video(
    video_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    video = db.query(Video).filter(Video.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Không tìm thấy video")

    now = datetime.now(timezone.utc)
    video.status = "skipped"
    video.error_message = "Đã bỏ qua theo yêu cầu người dùng"

    db.add(VideoLog(
        video_id=video.id,
        step="system",
        status="info",
        message="Người dùng đã đánh dấu bỏ qua video này.",
        created_at=now
    ))
    db.commit()
    db.refresh(video)

    v_dict = {c.name: getattr(video, c.name) for c in video.__table__.columns}
    v_dict["channel_title"] = video.channel.title if video.channel else ""
    v_dict["logs"] = [VideoLogOut.model_validate(l) for l in video.logs]
    return VideoOut(**v_dict)

@router.post("/{video_id}/manual-post")
async def manual_post_video(
    video_id: int,
    req: VideoManualPostRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    video = db.query(Video).filter(Video.id == video_id).first()
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    if not (video.processed_file_path or video.raw_file_path):
        raise HTTPException(status_code=400, detail="Video has not been downloaded or processed")
    if not db.query(VideoDelivery).filter_by(video_id=video.id).count():
        raise HTTPException(status_code=400, detail="Attach at least one GenLogin profile to this YouTube channel first")
    if video.status in {"needs_review", "published", "sent_pending_verification", "ready_to_publish"}:
        raise HTTPException(status_code=409, detail="This video needs review and cannot be submitted again automatically")
    if video.status == "dry_run" and not settings.EFFECTIVE_DRY_RUN:
        video.status = "ready"
    await QueueWorker().distribute_ready_video(db, video, video.channel, req.custom_caption)
    return {"accepted": True, "published": video.status == "published",
            "message": "Đã cập nhật luồng gửi cho từng profile; trạng thái sẽ hiển thị riêng. Chưa xác nhận đã đăng.",
            "status": video.status}
