import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple
import httpx
from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.models.database_models import Channel

logger = logging.getLogger(__name__)

HUB_URL = "https://pubsubhubbub.appspot.com/subscribe"

class WebSubClient:
    """
    Manages WebSub (PubSubHubbub) subscriptions with Google's hub for YouTube channels.
    Handles subscribe, unsubscribe, and auto-renewal before lease expiration.
    """

    @classmethod
    def get_topic_url(cls, channel_id: str) -> str:
        return f"https://www.youtube.com/xml/feeds/videos.xml?channel_id={channel_id}"

    @classmethod
    def get_callback_url(cls) -> Optional[str]:
        if not settings.WEBHOOK_BASE_URL:
            return None
        base = settings.WEBHOOK_BASE_URL.rstrip('/')
        return f"{base}/api/webhook/websub"

    @classmethod
    async def subscribe(
        cls, 
        db: Session, 
        channel: Channel,
        lease_seconds: int = 864000 # 10 days
    ) -> Tuple[bool, str]:
        """
        Sends an asynchronous subscribe request to Google PubSubHubbub Hub.
        """
        callback_url = cls.get_callback_url()
        if not callback_url:
            return False, "Chưa cấu hình WEBHOOK_BASE_URL (Cần HTTPS URL công khai hoặc qua Cloudflare Tunnel / Ngrok)"

        if callback_url and not callback_url.lower().startswith("https://"):
            channel.webhook_status = "failed"
            db.commit()
            return False, "URL callback WebSub phải là HTTPS công khai và ổn định."

        topic_url = cls.get_topic_url(channel.channel_id)
        
        # Ensure channel has a webhook secret
        if not channel.webhook_secret:
            channel.webhook_secret = settings.WEBHOOK_SECRET

        form_data = {
            "hub.callback": callback_url,
            "hub.mode": "subscribe",
            "hub.topic": topic_url,
            "hub.verify": "async",
            "hub.secret": channel.webhook_secret,
            "hub.lease_seconds": str(lease_seconds)
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(HUB_URL, data=form_data)
                # Google hub returns HTTP 202 Accepted when verification request is queued
                if resp.status_code in [200, 202, 204]:
                    channel.webhook_status = "pending"
                    db.commit()
                    logger.info(f"WebSub subscribe request sent for channel {channel.title} ({channel.channel_id})")
                    return True, "Đã gửi yêu cầu đăng ký WebSub đến Google Hub. Đang chờ xác thực callback."
                else:
                    channel.webhook_status = "failed"
                    db.commit()
                    err = f"Google Hub trả về lỗi HTTP {resp.status_code}."
                    logger.error(err)
                    return False, err
        except Exception as e:
            channel.webhook_status = "failed"
            db.commit()
            logger.error("WebSub subscribe request failed for channel %s (%s).", channel.channel_id, type(e).__name__)
            return False, f"Không gửi được yêu cầu WebSub ({type(e).__name__})."

    @classmethod
    async def unsubscribe(cls, db: Session, channel: Channel) -> Tuple[bool, str]:
        callback_url = cls.get_callback_url()
        if not callback_url:
            return False, "Chưa cấu hình WEBHOOK_BASE_URL"

        topic_url = cls.get_topic_url(channel.channel_id)
        form_data = {
            "hub.callback": callback_url,
            "hub.mode": "unsubscribe",
            "hub.topic": topic_url,
            "hub.verify": "async"
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(HUB_URL, data=form_data)
                channel.webhook_status = "unregistered"
                channel.webhook_lease_expires_at = None
                db.commit()
                return True, "Đã hủy đăng ký WebSub"
        except Exception as e:
            logger.error("WebSub unsubscribe request failed (%s).", type(e).__name__)
            return False, f"Không hủy được đăng ký WebSub ({type(e).__name__})."

    @classmethod
    async def check_and_renew_expiring_leases(cls, db: Session):
        """
        Scans all active channels. If lease is within 24 hours of expiration
        or expired, automatically re-subscribes.
        """
        now = datetime.now(timezone.utc)
        threshold = now + timedelta(hours=24)
        
        if not cls.get_callback_url():
            return
        channels = db.query(Channel).filter(Channel.is_active == True).all()

        for ch in channels:
            expires_at = ch.webhook_lease_expires_at
            if expires_at and expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if (ch.webhook_status != "active" or not ch.webhook_secret or not expires_at or expires_at <= threshold):
                logger.info("Renewing or retrying WebSub subscription for a tracked channel.")
                await cls.subscribe(db, ch)
