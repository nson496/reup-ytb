import hashlib
import hmac
import logging
from datetime import datetime, timezone, timedelta
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request, Response, HTTPException, status, Query
from sqlalchemy.exc import IntegrityError

from backend.database import SessionLocal
from backend.models.database_models import Channel, WebSubEvent
from backend.services.youtube_detector import YouTubeDetector

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/webhook", tags=["Webhook"])
ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"

@router.get("/websub")
def verify_websub_subscription(
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_topic: str | None = Query(None, alias="hub.topic"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
    hub_lease_seconds: int | None = Query(None, alias="hub.lease_seconds"),
    probe: str | None = Query(None)
):
    # Support reachability probes from settings UI / health checks
    if probe == "1" or hub_mode == "probe":
        return Response(content="websub_probe_ok", media_type="text/plain", status_code=200)

    if not hub_challenge or hub_mode not in {"subscribe", "unsubscribe"} or not hub_topic:
        raise HTTPException(400, "Yêu cầu xác minh WebSub không hợp lệ")
    db = SessionLocal()
    try:
        channel_id = hub_topic.split("channel_id=")[-1].split("&")[0]
        channel = db.query(Channel).filter(Channel.channel_id == channel_id).first()
        if not channel:
            raise HTTPException(404, "Không tìm thấy kênh trong yêu cầu WebSub")
        if hub_mode == "subscribe":
            channel.webhook_status = "active"
            channel.webhook_lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=max(60, hub_lease_seconds or 864000))
        else:
            channel.webhook_status = "unregistered"
            channel.webhook_lease_expires_at = None
        db.commit()
    finally:
        db.close()
    return Response(content=hub_challenge, media_type="text/plain", status_code=200)

def _payload_ids(body: bytes):
    try:
        root = ET.fromstring(body)
        for entry in root.findall(f"{ATOM}entry"):
            vid = entry.findtext(f"{YT}videoId")
            cid = entry.findtext(f"{YT}channelId")
            if vid and cid:
                yield cid.strip(), vid.strip()
    except ET.ParseError as exc:
        raise HTTPException(400, "Atom XML không hợp lệ") from exc

@router.post("/websub")
async def receive_websub_notification(request: Request):
    body = await request.body()
    if len(body) > 1_000_000:
        raise HTTPException(413, "WebSub payload vượt quá giới hạn")
    signature = request.headers.get("X-Hub-Signature", "")
    db = SessionLocal()
    try:
        entries = list(dict.fromkeys(_payload_ids(body)))
        channel_ids = {cid for cid, _ in entries}
        channels = db.query(Channel).filter(Channel.channel_id.in_(channel_ids)).all() if channel_ids else []
        by_id = {ch.channel_id: ch for ch in channels}
        # Only accept notifications for tracked channels, and always require a valid signature.
        if not entries or any(cid not in by_id for cid, _ in entries):
            raise HTTPException(400, "WebSub payload không thuộc kênh đang theo dõi")
        # Verify every channel independently. A valid signature for one channel
        # must never authorize another channel in the same XML body.
        if any(not by_id[cid].webhook_secret or not hmac.compare_digest(
                f"sha1={hmac.new(by_id[cid].webhook_secret.encode(), body, hashlib.sha1).hexdigest()}",
                signature) for cid, _ in entries):
            raise HTTPException(403, "Chữ ký WebSub không hợp lệ hoặc chưa được cấu hình")

        received = datetime.now(timezone.utc)
        event_keys = []
        for cid, vid in entries:
            ch = by_id[cid]
            ch.webhook_last_ping_at = received
            key = hashlib.sha256(f"{cid}:{vid}:{hashlib.sha256(body).hexdigest()}".encode()).hexdigest()
            event_keys.append((key, cid, vid))
            if not db.query(WebSubEvent.id).filter_by(event_key=key).first():
                db.add(WebSubEvent(event_key=key, channel_id=cid, video_id=vid,
                    payload=body.decode("utf-8", "replace"), received_at=received, status="pending"))
        # Commit the durable inbox before creating queue rows or acknowledging the hub.
        try:
            db.commit()
        except IntegrityError:
            # Two identical hub deliveries can race between the existence
            # check and insert. The unique event key makes the second one a
            # harmless duplicate; keep the ping timestamp and replay below.
            db.rollback()
            for channel in db.query(Channel).filter(Channel.channel_id.in_(channel_ids)).all():
                channel.webhook_last_ping_at = received
            db.commit()

        queue_wake = False
        metadata = {(item["channel_id"], item["video_id"]): item
                    for item in YouTubeDetector.parse_websub_xml(body.decode("utf-8", "replace"))}
        for key, cid, vid in event_keys:
            item = metadata.get((cid, vid), {})
            YouTubeDetector.process_detected_video(
                db, by_id[cid], vid, item.get("title") or f"Video {vid}", "",
                item.get("published_at"), "websub")
            queue_wake = queue_wake or by_id[cid].rights_confirmed
            event = db.query(WebSubEvent).filter_by(event_key=key).first()
            if event:
                event.status = "processed"
                event.processed_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()
    if queue_wake:
        from backend.services.queue_worker import queue_worker
        queue_worker.wake()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

def process_pending_websub_events(limit: int = 100):
    """Process the durable inbox; safe to call on startup and periodically."""
    db = SessionLocal()
    try:
        events = db.query(WebSubEvent).filter(WebSubEvent.status == "pending").order_by(WebSubEvent.id).limit(limit).all()
        for event in events:
            try:
                channel = db.query(Channel).filter(Channel.channel_id == event.channel_id).first()
                if channel:
                    items = YouTubeDetector.parse_websub_xml(event.payload)
                    for item in items:
                        if item["channel_id"] == channel.channel_id:
                            # WebSub is a fast path: use Atom fields and let the
                            # single download invocation provide richer metadata.
                            YouTubeDetector.process_detected_video(db, channel, item["video_id"],
                                item["title"], "", item["published_at"], "websub")
                event.status = "processed"
                event.processed_at = datetime.now(timezone.utc)
                db.commit()
            except Exception as exc:
                db.rollback()
                pending = db.query(WebSubEvent).filter(WebSubEvent.id == event.id).first()
                if pending:
                    pending.status = "pending"
                    pending.error = str(exc)[:1000]
                    db.commit()
    finally:
        db.close()
