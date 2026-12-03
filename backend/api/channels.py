from datetime import datetime, timezone
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func

from backend.database import get_db
from backend.api.auth import get_current_user
from backend.models.database_models import Channel, Video, User, GenLoginProfile, ChannelProfileLink, VideoDelivery
from backend.models.schemas import (
    ChannelResolveRequest, ChannelResolveResponse,
    ChannelCreate, ChannelUpdate, ChannelOut
)
from backend.services.youtube_resolver import YouTubeResolver
from backend.services.websub_client import WebSubClient
from backend.services.youtube_detector import YouTubeDetector

router = APIRouter(prefix="/api/channels", tags=["Channels"])


def _profile_summaries(db: Session, channel_id: int):
    profiles = db.query(GenLoginProfile).join(ChannelProfileLink).filter(
        ChannelProfileLink.channel_id == channel_id).order_by(GenLoginProfile.id).all()
    summaries = []
    for profile in profiles:
        latest = db.query(VideoDelivery.status, VideoDelivery.error).join(
            Video, VideoDelivery.video_id == Video.id).filter(
                Video.channel_id == channel_id, VideoDelivery.profile_id == profile.id
            ).order_by(VideoDelivery.updated_at.desc()).first()
        summaries.append({"profile_id": profile.profile_id, "label": profile.label,
            "status": latest[0] if latest else "chưa đăng", "error": latest[1] if latest else None})
    return summaries

@router.post("/resolve", response_model=ChannelResolveResponse)
async def resolve_channel(
    req: ChannelResolveRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Resolves YouTube handle or URL into channel ID, title, avatar, and uploads playlist ID
    so the user can preview and verify before confirming.
    """
    try:
        data = await YouTubeResolver.resolve(req.url_or_handle)
        return ChannelResolveResponse(**data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("", response_model=List[ChannelOut])
def list_channels(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    channels = db.query(Channel).order_by(Channel.created_at.desc()).all()
    out = []
    for ch in channels:
        v_count = db.query(func.count(Video.id)).filter(Video.channel_id == ch.id).scalar() or 0
        ch_dict = {c.name: getattr(ch, c.name) for c in ch.__table__.columns}
        ch_dict["video_count"] = v_count
        ch_dict["genlogin_profiles"] = _profile_summaries(db, ch.id)
        out.append(ChannelOut(**ch_dict))
    return out

@router.post("", response_model=ChannelOut, status_code=status.HTTP_201_CREATED)
async def create_channel(
    data: ChannelCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    # Enforce rights confirmation requirement
    if not data.rights_confirmed:
        raise HTTPException(
            status_code=400,
            detail="Bạn phải xác nhận sở hữu video hoặc có quyền sử dụng/phân phối nội dung của kênh này trước khi theo dõi."
        )

    # Check if channel already added
    existing = db.query(Channel).filter(Channel.channel_id == data.channel_id).first()
    if existing:
        raise HTTPException(
            status_code=400,
            detail=f"Kênh '{existing.title}' ({existing.channel_id}) đã có trong hệ thống."
        )

    now = datetime.now(timezone.utc)
    channel = Channel(
        channel_id=data.channel_id,
        handle=data.handle,
        title=data.title,
        description=data.description,
        thumbnail_url=data.thumbnail_url,
        custom_url=data.custom_url,
        uploads_playlist_id=data.uploads_playlist_id,
        rights_confirmed=True,
        rights_confirmed_at=now,
        polling_interval=data.polling_interval,
        posting_mode=data.posting_mode,
        download_mode=data.download_mode,
        video_processing_mode=data.video_processing_mode,
        clip_start_seconds=data.clip_start_seconds,
        clip_duration_seconds=data.clip_duration_seconds,
        caption_template=data.caption_template,
        fast_path_enabled=data.fast_path_enabled,
        is_active=True,
        created_at=now,
        updated_at=now
    )
    db.add(channel)
    db.commit()
    db.refresh(channel)

    # Automatically attempt WebSub subscription if webhook URL configured
    await WebSubClient.subscribe(db, channel)

    ch_dict = {c.name: getattr(channel, c.name) for c in channel.__table__.columns}
    ch_dict["video_count"] = 0
    ch_dict["genlogin_profiles"] = []
    return ChannelOut(**ch_dict)

@router.get("/{channel_id}", response_model=ChannelOut)
def get_channel(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    channel = db.query(Channel).filter(Channel.id == channel_id).first()
    if not channel:
        raise HTTPException(status_code=404, detail="Không tìm thấy kênh")
    
    v_count = db.query(func.count(Video.id)).filter(Video.channel_id == channel.id).scalar() or 0
    ch_dict = {c.name: getattr(channel, c.name) for c in channel.__table__.columns}
    ch_dict["video_count"] = v_count
    return ChannelOut(**ch_dict)

@router.put("/{channel_id}", response_model=ChannelOut)
def update_channel(
    channel_id: int,
    data: ChannelUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    channel = db.query(Channel).filter(Channel.id == channel_id).first()
    if not channel:
        raise HTTPException(status_code=404, detail="Không tìm thấy kênh")

    update_data = data.model_dump(exclude_unset=True)
    rights_reconfirmed = update_data.get("rights_confirmed") is True
    for field, val in update_data.items():
        setattr(channel, field, val)
    if rights_reconfirmed:
        channel.rights_confirmed_at = datetime.now(timezone.utc)
        db.query(Video).filter(Video.channel_id == channel.id, Video.status.in_(["detected", "failed"]),
            Video.raw_file_path.is_(None)).update({"status": "queued", "error_message": None})

    channel.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(channel)
    if rights_reconfirmed:
        from backend.services.queue_worker import queue_worker
        queue_worker.wake()

    v_count = db.query(func.count(Video.id)).filter(Video.channel_id == channel.id).scalar() or 0
    ch_dict = {c.name: getattr(channel, c.name) for c in channel.__table__.columns}
    ch_dict["video_count"] = v_count
    ch_dict["genlogin_profiles"] = _profile_summaries(db, channel.id)
    return ChannelOut(**ch_dict)

@router.delete("/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    channel = db.query(Channel).filter(Channel.id == channel_id).first()
    if not channel:
        raise HTTPException(status_code=404, detail="Không tìm thấy kênh")

    # Try unsubscribing WebSub
    await WebSubClient.unsubscribe(db, channel)
    db.delete(channel)
    db.commit()
    return None

@router.post("/{channel_id}/subscribe-websub")
async def subscribe_websub(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    channel = db.query(Channel).filter(Channel.id == channel_id).first()
    if not channel:
        raise HTTPException(status_code=404, detail="Không tìm thấy kênh")

    ok, msg = await WebSubClient.subscribe(db, channel)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"message": msg, "webhook_status": channel.webhook_status}

@router.post("/{channel_id}/manual-poll")
async def manual_poll(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    channel = db.query(Channel).filter(Channel.id == channel_id).first()
    if not channel:
        raise HTTPException(status_code=404, detail="Không tìm thấy kênh")

    # Check API or Feed
    new_videos = await YouTubeDetector.poll_youtube_api(db, channel, max_results=15)
    if not new_videos and channel.api_status == "quota_exceeded":
        new_videos = await YouTubeDetector.poll_atom_feed(db, channel)

    return {
        "message": f"Quét kênh hoàn tất. Phát hiện {len(new_videos)} video mới.",
        "new_videos_count": len(new_videos)
    }
