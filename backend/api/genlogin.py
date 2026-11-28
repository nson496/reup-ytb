from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel

from backend.api.auth import get_current_user
from backend.database import get_db
from backend.models.database_models import Channel, User, GenLoginProfile, ChannelProfileLink, Video
from backend.services.queue_worker import queue_worker
from backend.services.genlogin_client import GenLoginClient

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
    except Exception as exc:
        raise HTTPException(503, str(exc))


@router.post("/profiles/{profile_id}/prepare")
async def prepare_profile_upload(profile_id: str, user: User = Depends(get_current_user),
                                 db: Session = Depends(get_db)):
    profile = db.query(GenLoginProfile).filter_by(profile_id=profile_id, is_active=True).first()
    if not profile:
        raise HTTPException(404, "Profile chưa được thêm hoặc đang tắt")
    try:
        return await GenLoginClient().prepare_tiktok_tab(profile.profile_id)
    except Exception as exc:
        raise HTTPException(503, str(exc))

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
    db.query(ChannelProfileLink).filter_by(channel_id=channel.id).delete()
    db.add_all([ChannelProfileLink(channel_id=channel.id, profile_id=p.id) for p in profiles])
    db.query(Video).filter(Video.channel_id == channel.id, Video.status == "waiting_profile").update({"status": "ready"})
    db.commit()
    queue_worker.wake()
    return {"channel_id": channel.id, "profile_ids": sorted(wanted)}

@router.get("/channels/{channel_id}/profiles")
def get_channel_profiles(channel_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"profile_id": p.profile_id, "label": p.label} for p in db.query(GenLoginProfile).join(ChannelProfileLink).filter(ChannelProfileLink.channel_id == channel_id).all()]
