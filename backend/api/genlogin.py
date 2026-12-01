import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel

from backend.api.auth import get_current_user
from backend.database import get_db
from backend.models.database_models import Channel, User, GenLoginProfile, ChannelProfileLink, Video, VideoDelivery, VideoLog
from backend.services.queue_worker import queue_worker
from backend.services.genlogin_client import GenLoginClient, GenLoginProfileDiscoveryError

router = APIRouter(prefix="/api/genlogin", tags=["GenLogin"])

class ProfileRequest(BaseModel):
    profile_id: str
    label: str | None = None

class LinkRequest(BaseModel):
    profile_ids: list[str]

@router.get("/profiles")
async def list_profiles(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    profiles = db.query(GenLoginProfile).order_by(GenLoginProfile.id).all()
    return [{"profile_id": p.profile_id, "label": p.label, "is_active": p.is_active} for p in profiles]

@router.get("/local-profiles")
async def discover_local_profiles(user: User = Depends(get_current_user)):
    try:
        return {"profiles": await GenLoginClient().list_profiles()}
    except GenLoginProfileDiscoveryError as exc:
        raise HTTPException(503, detail={"code": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise HTTPException(503, detail={"code": "genlogin_unexpected_error",
                                         "message": f"Không thể đọc profile từ GenLogin ({type(exc).__name__})."}) from exc


def _require_upload_ready(result):
    if not isinstance(result, dict) or result.get("status") != "ready":
        status = result.get("status", "profile_not_ready") if isinstance(result, dict) else "profile_not_ready"
        message = result.get("message") if isinstance(result, dict) else None
        raise HTTPException(409, detail={
            "code": status,
            "message": message or "Không xác nhận được tab TikTok upload đã sẵn sàng.",
        })
    return result


async def _prepare_profile_upload(profile_id: str, db: Session, require_saved_profile: bool = True):
    client = GenLoginClient()
    if require_saved_profile:
        profile = db.query(GenLoginProfile).filter_by(profile_id=profile_id, is_active=True).first()
        if not profile:
            raise HTTPException(404, "Profile chưa được thêm hoặc đang tắt")
        profile_id = profile.profile_id
    try:
        if not require_saved_profile:
            local_profiles = await client.list_profiles()
            if not any(profile.get("profile_id") == profile_id for profile in local_profiles):
                raise HTTPException(404, detail={
                    "code": "profile_not_found",
                    "message": "Profile ID không còn trong danh sách GenLogin Local API.",
                })
        return _require_upload_ready(await client.prepare_tiktok_tab(profile_id))
    except HTTPException:
        raise
    except GenLoginProfileDiscoveryError as exc:
        raise HTTPException(503, detail={"code": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise HTTPException(503, detail={"code": "profile_open_failed",
                                         "message": f"Không thể mở profile hoặc tab TikTok upload ({type(exc).__name__})."}) from exc


@router.post("/profiles/{profile_id}/prepare")
async def prepare_profile_upload(profile_id: str, user: User = Depends(get_current_user),
                                 db: Session = Depends(get_db)):
    return await _prepare_profile_upload(profile_id, db)


@router.post("/profiles/{profile_id}/open-upload")
async def open_upload_tab(profile_id: str, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    return await _prepare_profile_upload(profile_id, db, require_saved_profile=False)

@router.post("/profiles")
def add_profile(req: ProfileRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pid = req.profile_id.strip()
    if not pid:
        raise HTTPException(400, "Cần nhập GenLogin profile ID")
    profile = db.query(GenLoginProfile).filter_by(profile_id=pid).first()
    if profile is None:
        profile = GenLoginProfile(profile_id=pid, label=req.label or pid)
        db.add(profile)
    else:
        profile.label = req.label or profile.label
        profile.is_active = True
    db.commit()
    return {"profile_id": profile.profile_id, "label": profile.label, "is_active": profile.is_active}

@router.put("/channels/{channel_id}/profiles")
def set_channel_profiles(channel_id: int, req: LinkRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    channel = db.query(Channel).filter_by(id=channel_id).first()
    if not channel:
        raise HTTPException(404, "Không tìm thấy kênh YouTube")
    wanted = set(req.profile_ids)
    profiles = db.query(GenLoginProfile).filter(GenLoginProfile.profile_id.in_(wanted)).all() if wanted else []
    if {p.profile_id for p in profiles} != wanted:
        raise HTTPException(400, "Hãy thêm từng profile vào danh sách trước khi gắn kênh")
    previous_ids = {row[0] for row in db.query(ChannelProfileLink.profile_id).filter_by(channel_id=channel.id).all()}
    db.query(ChannelProfileLink).filter_by(channel_id=channel.id).delete()
    db.add_all([ChannelProfileLink(channel_id=channel.id, profile_id=p.id) for p in profiles])
    db.flush()
    removed_ids = previous_ids - {profile.id for profile in profiles}
    if removed_ids:
        for delivery in db.query(VideoDelivery).join(Video).filter(
                Video.channel_id == channel.id, VideoDelivery.profile_id.in_(removed_ids),
                VideoDelivery.status.in_(("pending", "retry", "preparing_profile"))).all():
            profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
            video = db.query(Video).filter_by(id=delivery.video_id).first()
            old_status = delivery.status
            delivery.status = "skipped"
            delivery.error = "GenLogin profile đã được gỡ khỏi cấu hình của kênh."
            delivery.next_attempt_at = None
            db.add(VideoLog(video_id=delivery.video_id, step="upload", status="warning",
                message=f"Bỏ qua job {delivery.id}: profile {profile.profile_id if profile else delivery.profile_id} đã được gỡ khỏi kênh.",
                details_json=json.dumps({"youtube_video_id": video.youtube_video_id if video else None,
                    "job_id": delivery.id, "profile_id": profile.profile_id if profile else delivery.profile_id,
                    "profile_label": profile.label if profile else None, "profile_db_id": delivery.profile_id,
                    "attempt_id": delivery.attempt_id, "old_status": old_status,
                    "new_status": "skipped", "reason": "profile_unlinked"}, ensure_ascii=False)))
    db.query(Video).filter(Video.channel_id == channel.id, Video.status == "waiting_profile").update({"status": "ready"})
    from backend.services.queue_worker import QueueWorker
    worker = QueueWorker()
    for video in db.query(Video).filter(Video.channel_id == channel.id).all():
        worker.ensure_delivery_rows(db, video, channel)
    db.commit()
    queue_worker.wake()
    return {"channel_id": channel.id, "profile_ids": sorted(wanted)}

@router.get("/channels/{channel_id}/profiles")
def get_channel_profiles(channel_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"profile_id": p.profile_id, "label": p.label} for p in db.query(GenLoginProfile).join(ChannelProfileLink).filter(ChannelProfileLink.channel_id == channel_id).all()]
