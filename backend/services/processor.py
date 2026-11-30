import os
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple, Dict, Any, Optional

from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.models.database_models import Video, VideoLog

logger = logging.getLogger(__name__)

class VideoProcessor:
    """
    Video processor stub: FFmpeg processing has been completely removed.
    The original raw video file is used directly for TikTok publishing.
    """

    @classmethod
    def is_short_format(cls, duration: float, width: int | None, height: int | None) -> bool:
        """Conservative Shorts candidate: 3–180 seconds and square/vertical frame."""
        return bool(duration and 3 <= float(duration) <= 180 and width and height and int(height) >= int(width))

    @classmethod
    def probe_short_format(cls, file_path: str) -> bool | None:
        return True

    @classmethod
    def get_processed_filepath(cls, channel_id: str, video_id: str) -> str:
        clean_ch = "".join(c for c in channel_id if c.isalnum() or c in "_-")
        clean_vid = "".join(c for c in video_id if c.isalnum() or c in "_-")
        filename = f"{clean_ch}_{clean_vid}_processed.mp4"
        return str(Path(settings.STORAGE_DIR) / filename)

    @classmethod
    def probe_media(cls, file_path: str) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """FFmpeg/ffprobe calls removed. Returns success without calling external binaries."""
        if not file_path or not os.path.exists(file_path):
            return False, None, "File không tồn tại"
        return True, {"format": {"duration": 0}, "streams": [{"codec_type": "video"}]}, ""

    @classmethod
    def process_video(cls, db: Session, video: Video) -> Tuple[bool, str]:
        """
        FFmpeg processing removed: original downloaded file is used directly.
        """
        now = datetime.now(timezone.utc)
        if not video.raw_file_path or not os.path.exists(video.raw_file_path):
            msg = "Không tìm thấy file video gốc để xử lý"
            video.status = "failed"
            video.error_message = msg
            db.commit()
            return False, msg

        video.processed_file_path = video.raw_file_path
        video.status = "ready"
        db.add(VideoLog(
            video_id=video.id,
            step="process",
            status="info",
            message="Dùng trực tiếp file video gốc; không gọi FFmpeg chuyển mã.",
            created_at=now
        ))
        db.commit()
        return True, "Dùng trực tiếp file gốc (bỏ qua FFmpeg)"
