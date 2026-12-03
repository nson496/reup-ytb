import logging
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional
import httpx
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from backend.core.config import settings
from backend.models.database_models import (Channel, Video, VideoLog, ChannelProfileLink,
    GenLoginProfile, VideoDelivery)
from backend.services.quota_governor import QuotaGovernor

logger = logging.getLogger(__name__)

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015"
}

class YouTubeDetector:
    """
    Unified 3-source detection engine for new YouTube videos:
    1. WebSub / PubSubHubbub Webhooks
    2. YouTube Data API playlistItems.list
    3. Channel Atom RSS Feed
    All sources feed into an idempotent deduplication pipeline.
    """

    @classmethod
    def process_detected_video(
        cls,
        db: Session,
        channel: Channel,
        video_id: str,
        title: str,
        description: Optional[str],
        published_at: Optional[datetime],
        source: str
    ) -> Optional[Video]:
        """
        Unified idempotent video ingestion.
        Ensures a video is never duplicated or re-posted.
        """
        if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id):
            return None

        # 1. Check if video already exists for this channel
        existing = db.query(Video).filter(
            Video.channel_id == channel.id,
            Video.youtube_video_id == video_id
        ).first()

        now = datetime.now(timezone.utc)

        if existing:
            # Video already recorded!
            # If title or description edited, update metadata only if not yet published
            if existing.status in ["detected", "queued", "failed"]:
                if title and existing.title != title:
                    existing.title = title
                if description and existing.description != description:
                    existing.description = description
                from backend.services.queue_worker import QueueWorker
                caption = QueueWorker.generate_caption(existing, channel)
                for delivery in db.query(VideoDelivery).filter_by(video_id=existing.id).all():
                    if delivery.status in {"pending", "retry"} and not delivery.publish_intent_at:
                        delivery.caption = caption
                db.commit()
            
            # Record duplicate ping log for diagnostic visibility
            log = VideoLog(
                video_id=existing.id,
                step="detected",
                status="info",
                message=f"Tín hiệu lặp lại từ nguồn '{source}' cho video đã có trong hệ thống (Trạng thái hiện tại: {existing.status}). Bỏ qua để không đăng trùng.",
                details_json=json.dumps({"source": source, "youtube_video_id": video_id,
                    "old_status": existing.status, "new_status": existing.status,
                    "duplicate_notification": True}),
                created_at=now
            )
            db.add(log)
            db.commit()
            return existing

        # A newly added channel may already have dozens of uploads. Backfill must
        # recover videos missed during downtime without posting its older catalog.
        if published_at and channel.created_at:
            published_utc = published_at.replace(tzinfo=published_at.tzinfo or timezone.utc).astimezone(timezone.utc)
            added_at = channel.created_at.replace(tzinfo=channel.created_at.tzinfo or timezone.utc).astimezone(timezone.utc)
            if published_utc < added_at:
                logger.info("Ignoring pre-subscription upload %s on channel %s", video_id, channel.channel_id)
                return None

        # 2. Insert new video record
        video_url = f"https://www.youtube.com/watch?v={video_id}"
        thumbnail_url = f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"
        
        # Determine initial status
        # If channel rights are not confirmed, mark as 'failed' or 'detected' with a warning
        initial_status = "queued" if channel.rights_confirmed else "detected"

        new_video = Video(
            channel_id=channel.id,
            youtube_video_id=video_id,
            title=title or f"Video {video_id}",
            description=description or "",
            youtube_url=video_url,
            thumbnail_url=thumbnail_url,
            published_at=published_at or now,
            detection_source=source,
            detected_at=now,
            status=initial_status,
            retry_count=0,
            max_retries=5
        )

        try:
            db.add(new_video)
            channel.last_detected_at = now
            db.flush()
            if channel.rights_confirmed:
                from backend.services.queue_worker import QueueWorker, _caption_for, CAPTION_MAX_UTF16_UNITS
                links = db.query(ChannelProfileLink).join(GenLoginProfile).filter(
                    ChannelProfileLink.channel_id == channel.id,
                    GenLoginProfile.is_active.is_(True)).all()
                for link in links:
                    profile = db.query(GenLoginProfile).filter_by(id=link.profile_id).first()
                    caption, original_units, final_units, reason = _caption_for(new_video, channel)
                    delivery = VideoDelivery(video_id=new_video.id, profile_id=link.profile_id,
                        status="pending", caption=caption, max_attempts=3)
                    db.add(delivery)
                    db.flush()
                    db.add(VideoLog(video_id=new_video.id, step="caption",
                        status="warning" if reason else "info",
                        message=(f"Caption đã chuẩn bị cho GenLogin profile {profile.profile_id if profile else link.profile_id}. "
                                 f"{reason or 'Giữ nguyên tiêu đề theo mẫu cấu hình.'}"),
                        details_json=json.dumps({"youtube_video_id": video_id,
                            "profile_id": profile.profile_id if profile else link.profile_id,
                            "profile_label": profile.label if profile else None,
                            "profile_db_id": link.profile_id, "job_id": delivery.id,
                            "old_status": None, "new_status": "pending", "attempt_count": 0,
                            "caption_original_utf16_units": original_units,
                            "caption_final_utf16_units": final_units,
                            "limit_utf16_units": CAPTION_MAX_UTF16_UNITS,
                            "reason": reason}, ensure_ascii=False), created_at=now))
            jobs = []
            for delivery in db.query(VideoDelivery).filter_by(video_id=new_video.id).all():
                profile = db.query(GenLoginProfile).filter_by(id=delivery.profile_id).first()
                jobs.append({"job_id": delivery.id,
                    "profile_id": profile.profile_id if profile else delivery.profile_id,
                    "profile_label": profile.label if profile else None,
                    "profile_db_id": delivery.profile_id, "new_status": delivery.status})
            db.add(VideoLog(
                video_id=new_video.id,
                step="detected",
                status="success" if channel.rights_confirmed else "warning",
                message=(f"WebSub nhận video mới lúc {now.isoformat()}." if source == "websub" and channel.rights_confirmed
                         else f"Phát hiện video mới thành công qua nguồn: {source}." if channel.rights_confirmed
                         else f"Phát hiện video mới qua {source}. Tạm dừng vì chưa xác nhận quyền sử dụng và phân phối."),
                details_json=json.dumps({"source": source, "youtube_video_id": video_id,
                    "detected_at": now.isoformat(), "published_at": published_at.isoformat() if published_at else None,
                    "old_status": None, "new_status": initial_status, "jobs": jobs}),
                created_at=now))
            db.commit()
            db.refresh(new_video)
        except IntegrityError:
            # Race condition handling (e.g. Webhook and API poll arrived at the same exact millisecond)
            db.rollback()
            return db.query(Video).filter(
                Video.channel_id == channel.id,
                Video.youtube_video_id == video_id
            ).first()

        logger.info(f"[{channel.title}] Detected new video: {title} ({video_id}) via {source} -> status: {initial_status}")
        if initial_status == "queued":
            # Import lazily to avoid a module cycle during application startup.
            from backend.services.queue_worker import queue_worker
            queue_worker.wake()
        return new_video

    # -------------------------------------------------------------
    # Source A: WebSub / PubSubHubbub XML Payload Parser
    # -------------------------------------------------------------
    @classmethod
    def parse_websub_xml(cls, xml_content: str) -> List[Dict[str, Any]]:
        """
        Parses PubSubHubbub Atom XML notifications into structured video dicts.
        Handles namespace properly.
        """
        videos = []
        try:
            root = ET.fromstring(xml_content)
            entries = root.findall("atom:entry", ATOM_NS)
            if not entries:
                entries = root.findall("{http://www.w3.org/2005/Atom}entry")
            
            for entry in entries:
                video_id_elem = entry.find("yt:videoId", ATOM_NS)
                if video_id_elem is None:
                    video_id_elem = entry.find("{http://www.youtube.com/xml/schemas/2015}videoId")

                channel_id_elem = entry.find("yt:channelId", ATOM_NS)
                if channel_id_elem is None:
                    channel_id_elem = entry.find("{http://www.youtube.com/xml/schemas/2015}channelId")

                title_elem = entry.find("atom:title", ATOM_NS)
                if title_elem is None:
                    title_elem = entry.find("{http://www.w3.org/2005/Atom}title")

                published_elem = entry.find("atom:published", ATOM_NS)
                if published_elem is None:
                    published_elem = entry.find("{http://www.w3.org/2005/Atom}published")

                if video_id_elem is not None and video_id_elem.text:
                    video_id = video_id_elem.text.strip()
                    channel_id = channel_id_elem.text.strip() if channel_id_elem is not None and channel_id_elem.text else ""
                    source_title = title_elem.text if title_elem is not None and title_elem.text else ""
                    title = source_title if source_title.strip() else f"Video {video_id}"
                    
                    pub_dt = None
                    if published_elem is not None and published_elem.text:
                        try:
                            pub_dt = datetime.fromisoformat(published_elem.text.replace("Z", "+00:00"))
                        except Exception:
                            pub_dt = datetime.now(timezone.utc)

                    videos.append({
                        "video_id": video_id,
                        "channel_id": channel_id,
                        "title": title,
                        "published_at": pub_dt,
                        "source": "websub"
                    })
        except Exception as e:
            logger.error(f"Error parsing WebSub XML: {e}")
        return videos

    # -------------------------------------------------------------
    # Source B: YouTube Data API Poller (playlistItems.list)
    # -------------------------------------------------------------
    @classmethod
    async def poll_youtube_api(
        cls,
        db: Session,
        channel: Channel,
        api_key: Optional[str] = None,
        max_results: int = 15,
        is_startup_sweep: bool = False
    ) -> List[Video]:
        """
        Polls YouTube Data API playlistItems.list for channel's uploads playlist.
        Only consumes 1 quota unit per call!
        Compares all returned video IDs against the database.
        """
        api_key = api_key or settings.YOUTUBE_API_KEY
        if not api_key:
            channel.api_status = "error"
            channel.api_error_message = "Chưa cấu hình YouTube API Key"
            db.commit()
            return []

        # Check quota governor
        if not QuotaGovernor.can_consume(db, units=1):
            channel.api_status = "quota_exceeded"
            channel.last_polled_at = datetime.now(timezone.utc)
            channel.api_error_message = "Hạn mức YouTube API trong ngày đã cạn. Đang chuyển sang Feed dự phòng."
            db.commit()
            logger.warning(f"API quota exceeded for channel {channel.title}, falling back to feed.")
            return []

        url = "https://www.googleapis.com/youtube/v3/playlistItems"
        params = {
            "part": "snippet,contentDetails",
            "playlistId": channel.uploads_playlist_id,
            "maxResults": min(max_results, 50),
            "key": api_key
        }

        created_videos = []
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, params=params)
                QuotaGovernor.consume(db, units=1)

                if resp.status_code == 200:
                    data = resp.json()
                    items = data.get("items", [])
                    channel.api_status = "ok"
                    channel.api_error_message = None
                    channel.last_polled_at = datetime.now(timezone.utc)
                    db.commit()

                    for item in items:
                        snippet = item.get("snippet", {})
                        content_details = item.get("contentDetails", {})
                        video_id = content_details.get("videoId") or snippet.get("resourceId", {}).get("videoId")
                        
                        if not video_id:
                            continue

                        title = snippet.get("title", "")
                        desc = snippet.get("description", "")
                        pub_str = content_details.get("videoPublishedAt") or snippet.get("publishedAt")
                        
                        pub_dt = None
                        if pub_str:
                            try:
                                pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
                            except Exception:
                                pub_dt = datetime.now(timezone.utc)

                        source = "manual_sweep" if is_startup_sweep else "api_playlist"
                        vid = cls.process_detected_video(
                            db=db,
                            channel=channel,
                            video_id=video_id,
                            title=title,
                            description=desc,
                            published_at=pub_dt,
                            source=source
                        )
                        if vid and vid.created_at == vid.updated_at:
                            created_videos.append(vid)

                elif resp.status_code == 403:
                    data = resp.json()
                    err_msg = data.get("error", {}).get("message", "403 Forbidden")
                    channel.api_status = "quota_exceeded" if "quota" in err_msg.lower() else "error"
                    channel.api_error_message = err_msg
                    channel.last_polled_at = datetime.now(timezone.utc)
                    db.commit()
                else:
                    channel.api_status = "error"
                    channel.api_error_message = f"HTTP {resp.status_code}: {resp.text[:200]}"
                    channel.last_polled_at = datetime.now(timezone.utc)
                    db.commit()

        except Exception as e:
            channel.api_status = "error"
            channel.api_error_message = str(e)
            channel.last_polled_at = datetime.now(timezone.utc)
            db.commit()
            logger.error("YouTube playlist backfill failed for channel %s (%s).", channel.channel_id, type(e).__name__)

        return created_videos

    # -------------------------------------------------------------
    # Source C: YouTube Atom RSS Feed Poller (Backup)
    # -------------------------------------------------------------
    @classmethod
    async def poll_atom_feed(cls, db: Session, channel: Channel) -> List[Video]:
        """
        Polls YouTube Atom RSS Feed:
        https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}
        Serves as backup when API is unavailable or quota is exhausted.
        """
        feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel.channel_id}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ReupYTB/1.0",
            "Accept": "application/atom+xml,application/xml,text/xml"
        }

        created_videos = []
        try:
            async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
                resp = await client.get(feed_url)
                if resp.status_code == 200:
                    channel.feed_status = "ok"
                    channel.last_polled_at = datetime.now(timezone.utc)
                    db.commit()
                    
                    parsed = cls.parse_websub_xml(resp.text)
                    for item in parsed:
                        vid = cls.process_detected_video(
                            db=db,
                            channel=channel,
                            video_id=item["video_id"],
                            title=item["title"],
                            description="",
                            published_at=item["published_at"],
                            source="atom_feed"
                        )
                        if vid and vid.created_at == vid.updated_at:
                            created_videos.append(vid)
                else:
                    channel.feed_status = "error"
                    channel.last_polled_at = datetime.now(timezone.utc)
                    db.commit()
        except Exception as e:
            channel.feed_status = "error"
            channel.last_polled_at = datetime.now(timezone.utc)
            db.commit()
            logger.error("Atom feed backfill failed for channel %s (%s).", channel.channel_id, type(e).__name__)

        return created_videos
