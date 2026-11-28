import os
import json
import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Tuple, Optional
import httpx
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.models.database_models import TikTokAccount, Video, VideoLog
from backend.services.storage_manager import StorageManager

logger = logging.getLogger(__name__)

class BaseTikTokPublisher(ABC):
    @abstractmethod
    async def publish_video(
        self,
        db: Session,
        video: Video,
        account: TikTokAccount,
        mode: str,
        caption: str
    ) -> Tuple[bool, str, Optional[str]]:
        """Returns (success, message, publish_id)."""
        pass

    @abstractmethod
    async def fetch_creator_info(self, db: Session, account: TikTokAccount) -> Dict[str, Any]:
        pass

    @abstractmethod
    async def refresh_token(self, db: Session, account: TikTokAccount) -> bool:
        pass


class OfficialTikTokPublisher(BaseTikTokPublisher):
    """
    Official TikTok Content Posting API implementation according to TikTok developer documentation:
    - OAuth token management and auto-refresh
    - Creator Info query (/v2/post/publish/creator_info/query/)
    - Method A: Upload API (Draft / Inbox)
    - Method B: Direct Post API (video.publish)
    """

    OAUTH_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
    USER_INFO_URL = "https://open.tiktokapis.com/v2/user/info/"
    CREATOR_INFO_URL = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"
    INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
    DIRECT_POST_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
    STATUS_FETCH_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"

    async def ensure_valid_token(self, db: Session, account: TikTokAccount) -> bool:
        """Check if access token is expired or expiring within 10 minutes; refresh if needed."""
        now = datetime.now(timezone.utc)
        if account.expires_at:
            exp = account.expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= (now + timedelta(minutes=10)):
                logger.info("TikTok token expiring soon. Refreshing...")
                return await self.refresh_token(db, account)
        return True

    async def refresh_token(self, db: Session, account: TikTokAccount) -> bool:
        data = {
            "client_key": settings.TIKTOK_CLIENT_KEY,
            "client_secret": settings.TIKTOK_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": account.refresh_token
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(self.OAUTH_TOKEN_URL, data=data, headers=headers)
                if resp.status_code == 200:
                    payload = resp.json().get("data", {})
                    account.access_token = payload.get("access_token")
                    account.refresh_token = payload.get("refresh_token")
                    exp_sec = payload.get("expires_in", 86400)
                    ref_exp_sec = payload.get("refresh_expires_in", 31536000)
                    now = datetime.now(timezone.utc)
                    account.expires_at = now + timedelta(seconds=exp_sec)
                    account.refresh_expires_at = now + timedelta(seconds=ref_exp_sec)
                    db.commit()
                    logger.info("Successfully refreshed TikTok access token")
                    return True
                else:
                    logger.error("Failed to refresh TikTok token (HTTP %s).", resp.status_code)
                    return False
        except Exception as e:
            logger.error("Exception refreshing TikTok token (%s).", type(e).__name__)
            return False

    async def fetch_creator_info(self, db: Session, account: TikTokAccount) -> Dict[str, Any]:
        await self.ensure_valid_token(db, account)
        headers = {
            "Authorization": f"Bearer {account.access_token}",
            "Content-Type": "application/json; charset=UTF-8"
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(self.CREATOR_INFO_URL, json={}, headers=headers)
                if resp.status_code == 200:
                    data = resp.json().get("data", {})
                    account.max_video_post_duration_sec = data.get("max_video_post_duration_sec", 600)
                    privacy_opts = data.get("privacy_level_options", ["PUBLIC_TO_EVERYONE", "SELF_ONLY"])
                    account.privacy_level_options = json.dumps(privacy_opts)
                    account.comment_disabled = bool(data.get("comment_disabled", False))
                    account.duet_disabled = bool(data.get("duet_disabled", False))
                    account.stitch_disabled = bool(data.get("stitch_disabled", False))
                    db.commit()
                    return data
                else:
                    logger.warning("Could not fetch creator info (HTTP %s).", resp.status_code)
                    return {}
        except Exception as e:
            logger.error("Error querying creator info (%s).", type(e).__name__)
            return {}

    async def publish_video(
        self,
        db: Session,
        video: Video,
        account: TikTokAccount,
        mode: str,
        caption: str
    ) -> Tuple[bool, str, Optional[str]]:
        video_file = video.processed_file_path or video.raw_file_path
        if not video_file or not os.path.exists(video_file):
            return False, "Không tìm thấy tập tin video để tải lên TikTok", None

        file_size = os.path.getsize(video_file)
        await self.ensure_valid_token(db, account)

        # Verify duration against creator info
        if video.duration_seconds and video.duration_seconds > account.max_video_post_duration_sec:
            return False, f"Thời lượng video ({video.duration_seconds}s) vượt quá giới hạn tài khoản TikTok ({account.max_video_post_duration_sec}s)", None

        headers = {
            "Authorization": f"Bearer {account.access_token}",
            "Content-Type": "application/json; charset=UTF-8"
        }

        # Check permissions for Direct Post vs Draft (Inbox)
        scopes = (account.scopes or "").split(",")
        has_direct_post = "video.publish" in scopes

        if mode == "direct" and not has_direct_post:
            msg = "Tài khoản TikTok chưa có quyền 'video.publish' để đăng trực tiếp. Chuyển sang chế độ Bản nháp (Inbox Upload)."
            logger.warning(msg)
            mode = "draft"
            db.add(VideoLog(
                video_id=video.id,
                step="upload",
                status="warning",
                message=msg,
                created_at=datetime.now(timezone.utc)
            ))
            db.commit()

        # Step 1: Initialize upload
        init_url = self.DIRECT_POST_INIT_URL if mode == "direct" else self.INBOX_INIT_URL
        
        init_payload: Dict[str, Any] = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": file_size,
                "chunk_size": file_size,
                "total_chunk_count": 1
            }
        }

        if mode == "direct":
            init_payload["post_info"] = {
                "title": caption[:150], # TikTok caption limit
                "privacy_level": "PUBLIC_TO_EVERYONE",
                "disable_duet": account.duet_disabled,
                "disable_stitch": account.stitch_disabled,
                "disable_comment": account.comment_disabled,
                "video_cover_timestamp_ms": 1000
            }

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                init_res = await client.post(init_url, json=init_payload, headers=headers)
                if init_res.status_code != 200:
                    err = f"Lỗi khởi tạo upload TikTok ({init_res.status_code}): {init_res.text}"
                    return False, err, None

                res_json = init_res.json()
                data = res_json.get("data", {})
                publish_id = data.get("publish_id")
                upload_url = data.get("upload_url")

                if not upload_url:
                    return False, f"TikTok không trả về upload_url: {init_res.text}", publish_id

                # Step 2: Upload binary chunk to TikTok's upload_url
                with open(video_file, "rb") as vf:
                    file_bytes = vf.read()

                upload_headers = {
                    "Content-Range": f"bytes 0-{file_size - 1}/{file_size}",
                    "Content-Type": "video/mp4"
                }

                upload_res = await client.put(upload_url, content=file_bytes, headers=upload_headers)
                if upload_res.status_code not in [200, 201, 204]:
                    return False, f"Lỗi tải binary lên TikTok ({upload_res.status_code}): {upload_res.text}", publish_id

                # Success
                final_msg = "Đã đăng trực tiếp lên TikTok thành công" if mode == "direct" else "Đã chuyển video vào Bản nháp (Inbox) TikTok của tài khoản thành công"
                return True, final_msg, publish_id

        except Exception as e:
            logger.error("TikTok publishing exception (%s).", type(e).__name__)
            return False, f"TikTok request failed ({type(e).__name__}).", None


class MockTikTokPublisher(BaseTikTokPublisher):
    """
    Dry-run / Mock publisher that simulates the entire TikTok upload and publish flow.
    Used for local testing or when DRY_RUN is enabled in settings.
    """

    async def refresh_token(self, db: Session, account: TikTokAccount) -> bool:
        account.expires_at = datetime.now(timezone.utc) + timedelta(days=1)
        db.commit()
        return True

    async def fetch_creator_info(self, db: Session, account: TikTokAccount) -> Dict[str, Any]:
        return {
            "creator_avatar_url": "https://p16-va.tiktokcdn.com/mock-avatar.jpeg",
            "creator_username": account.display_name or "demo_creator",
            "creator_nickname": "Demo Creator (Dry-Run)",
            "privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
            "comment_disabled": False,
            "duet_disabled": False,
            "stitch_disabled": False,
            "max_video_post_duration_sec": 600
        }

    async def publish_video(
        self,
        db: Session,
        video: Video,
        account: TikTokAccount,
        mode: str,
        caption: str
    ) -> Tuple[bool, str, Optional[str]]:
        video_file = video.processed_file_path or video.raw_file_path
        if not video_file or not os.path.exists(video_file):
            return False, "Không tìm thấy tập tin video để tải lên TikTok", None

        file_size = os.path.getsize(video_file)
        publish_id = f"mock_pub_{video.youtube_video_id}_{int(datetime.now(timezone.utc).timestamp())}"

        logger.info(f"[DRY-RUN / MOCK TIKTOK] Publishing video {video.title} ({round(file_size/(1024*1024), 2)} MB) to @{account.display_name} in mode: {mode}")
        
        if mode == "direct":
            msg = f"[DRY-RUN] Mô phỏng Đăng Trực Tiếp TikTok thành công! Caption: '{caption}' (Publish ID: {publish_id})"
        else:
            msg = f"[DRY-RUN] Mô phỏng Chuyển Bản Nháp TikTok (Inbox) thành công! Caption: '{caption}' (Publish ID: {publish_id})"

        return True, msg, publish_id


def get_tiktok_publisher() -> BaseTikTokPublisher:
    """Factory to get official or mock publisher depending on DRY_RUN mode and configuration."""
    if settings.DRY_RUN or not settings.TIKTOK_CLIENT_KEY:
        return MockTikTokPublisher()
    return OfficialTikTokPublisher()
