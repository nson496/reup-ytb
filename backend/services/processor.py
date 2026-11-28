import os
import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple, Dict, Any, Optional

from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.models.database_models import Video, VideoLog
from backend.services.storage_manager import StorageManager
from backend.services.downloader import VideoDownloader

logger = logging.getLogger(__name__)

class VideoProcessor:
    """
    Processes video using FFmpeg:
    - Re-encoding to MP4 / H.264 / AAC
    - Clipping (start time and duration)
    - 9:16 vertical conversion (center crop or blurred background padding)
    - Pre-publishing validation (duration, file size, format)
    """

    @classmethod
    def is_short_format(cls, duration: float, width: int | None, height: int | None) -> bool:
        """Conservative Shorts candidate: 3–180 seconds and square/vertical frame."""
        return bool(duration and 3 <= float(duration) <= 180 and width and height and int(height) >= int(width))

    @classmethod
    def probe_short_format(cls, file_path: str) -> bool | None:
        ok, data, _ = cls.probe_media(file_path)
        if not ok or not data:
            return None
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        if not video:
            return None
        try:
            return cls.is_short_format(float(fmt.get("duration") or 0), video.get("width"), video.get("height"))
        except (TypeError, ValueError):
            return None

    @classmethod
    def get_processed_filepath(cls, channel_id: str, video_id: str) -> str:
        clean_ch = "".join(c for c in channel_id if c.isalnum() or c in "_-")
        clean_vid = "".join(c for c in video_id if c.isalnum() or c in "_-")
        filename = f"{clean_ch}_{clean_vid}_processed.mp4"
        return str(Path(settings.STORAGE_DIR) / filename)

    @classmethod
    def probe_media(cls, file_path: str) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """Runs ffprobe on a video file to inspect streams and duration."""
        cmd = [
            "ffprobe",
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            file_path
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, shell=False)
            if res.returncode != 0:
                return False, None, res.stderr.strip()
            data = json.loads(res.stdout)
            return True, data, ""
        except Exception as e:
            return False, None, str(e)

    @classmethod
    def process_video(cls, db: Session, video: Video) -> Tuple[bool, str]:
        """
        Executes FFmpeg processing based on channel configuration.
        """
        now = datetime.now(timezone.utc)
        channel = video.channel

        if not video.raw_file_path or not os.path.exists(video.raw_file_path):
            msg = "Không tìm thấy file video gốc để xử lý"
            video.status = "failed"
            video.error_message = msg
            db.commit()
            return False, msg

        video.status = "processing"
        db.add(VideoLog(
            video_id=video.id,
            step="process",
            status="info",
            message=f"Bắt đầu xử lý video với chế độ: '{channel.video_processing_mode}'...",
            created_at=now
        ))
        db.commit()

        target_file = cls.get_processed_filepath(channel.channel_id, video.youtube_video_id)
        mode = channel.video_processing_mode
        # In keep-original mode, use the original downloaded file when TikTok can
        # accept it. Avoid both a lossy encode and a redundant full-file copy.
        if mode in {"original", "keep_original", "keep-original"}:
            ok, raw_info, probe_error = cls.probe_media(video.raw_file_path)
            streams = (raw_info or {}).get("streams", [])
            video_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
            audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
            fmt = (raw_info or {}).get("format", {})
            duration = float(fmt.get("duration") or 0)
            compatible = (ok and os.path.getsize(video.raw_file_path) >= 1024 and "mp4" in (fmt.get("format_name") or "") and
                          video_stream.get("codec_name") == "h264" and
                          audio_stream.get("codec_name") == "aac" and 3 <= duration <= 600 and
                          os.path.getsize(video.raw_file_path) <= 4 * 1024 * 1024 * 1024)
            if compatible:
                size = os.path.getsize(video.raw_file_path)
                # Do not scan a multi-GB file again on the no-transcode path.
                checksum = video.raw_file_sha256
                video.processed_file_path = video.raw_file_path
                video.processed_file_size = size
                video.processed_file_sha256 = checksum
                video.duration_seconds = duration
                video.width = video_stream.get("width")
                video.height = video_stream.get("height")
                video.status = "ready"
                video.error_message = None
                db.add(VideoLog(video_id=video.id, step="process", status="success",
                    message="MP4 H.264/AAC tương thích; dùng nguyên file tải về, bỏ qua FFmpeg.",
                    details_json=json.dumps({"transcoded": False, "copied": False,
                        "size_bytes": size, "sha256": checksum}),
                    created_at=datetime.now(timezone.utc)))
                db.commit()
                StorageManager.apply_retention(video, event="processed")
                db.commit()
                return True, "Video tương thích; dùng nguyên file tải về"
        # Remove existing processed file if re-processing
        if os.path.exists(target_file):
            try:
                os.remove(target_file)
            except OSError:
                pass

        clip_start = channel.clip_start_seconds or 0.0
        clip_duration = channel.clip_duration_seconds or 60.0

        # Build FFmpeg command with safe argument list
        cmd = ["ffmpeg", "-y"]

        # If clipping, add seek and duration
        if mode == "clip" or clip_start > 0 or clip_duration > 0:
            if clip_start > 0:
                cmd.extend(["-ss", str(clip_start)])
            if clip_duration > 0 and (mode == "clip" or mode.startswith("convert_9_16")):
                cmd.extend(["-t", str(clip_duration)])

        # Input file
        cmd.extend(["-i", video.raw_file_path])

        # Filter graphs for video transformation
        if mode == "convert_9_16_crop":
            # Scale height to 1920 with proportional width, then crop 1080x1920 center
            vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
            cmd.extend(["-vf", vf])
        elif mode == "convert_9_16_blur":
            # 9:16 vertical canvas with blurred stretched background and centered foreground
            filter_complex = (
                "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[bg];"
                "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease[fg];"
                "[bg][fg]overlay=(W-w)/2:(H-h)/2"
            )
            cmd.extend(["-filter_complex", filter_complex])
        else:
            # Mode 'original' or simple 'clip': ensure standard H.264 / AAC compatibility
            pass

        # Codec and container parameters
        cmd.extend([
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            target_file
        ])

        logger.info(f"Running FFmpeg: {' '.join(cmd[:6])} ... -> {target_file}")

        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=600,
                shell=False
            )

            if res.returncode != 0:
                err_text = res.stderr.strip()
                # Tail last 300 chars of FFmpeg error
                msg = f"FFmpeg xử lý thất bại: {err_text[-300:] if len(err_text) > 300 else err_text}"
                video.status = "failed"
                video.error_message = msg
                db.add(VideoLog(
                    video_id=video.id,
                    step="process",
                    status="error",
                    message=msg,
                    created_at=datetime.now(timezone.utc)
                ))
                db.commit()
                return False, msg

            if not os.path.exists(target_file) or os.path.getsize(target_file) < 1024:
                msg = "FFmpeg hoàn thành nhưng không tạo được tập tin đầu ra"
                video.status = "failed"
                video.error_message = msg
                db.commit()
                return False, msg

            # Inspect processed file with ffprobe
            ok, probe_data, probe_err = cls.probe_media(target_file)
            if not ok or not probe_data:
                msg = f"Không thể đọc thông tin video đã xử lý: {probe_err}"
                video.status = "failed"
                video.error_message = msg
                db.commit()
                return False, msg

            # Validate TikTok constraints
            format_info = probe_data.get("format", {})
            duration = float(format_info.get("duration", 0.0))
            size_bytes = int(format_info.get("size", os.path.getsize(target_file)))

            # 1. Size constraint: TikTok max 4GB
            if size_bytes > 4 * 1024 * 1024 * 1024:
                msg = f"Video quá lớn ({round(size_bytes / (1024**3), 2)} GB). TikTok chỉ cho phép tối đa 4GB."
                video.status = "failed"
                video.error_message = msg
                db.commit()
                return False, msg

            # 2. Duration constraint: TikTok recommends 3s - 600s (10 min)
            if duration < 3.0:
                msg = f"Thời lượng video quá ngắn ({round(duration, 1)}s < 3s yêu cầu tối thiểu)."
                video.status = "failed"
                video.error_message = msg
                db.commit()
                return False, msg

            if duration > 600.0:
                msg = f"Thời lượng video ({round(duration / 60, 1)} phút) vượt quá giới hạn 10 phút của TikTok."
                video.status = "failed"
                video.error_message = msg
                db.commit()
                return False, msg

            checksum = VideoDownloader.calculate_sha256(target_file)
            
            # Find video stream dimensions
            v_streams = [s for s in probe_data.get("streams", []) if s.get("codec_type") == "video"]
            width = v_streams[0].get("width") if v_streams else None
            height = v_streams[0].get("height") if v_streams else None

            video.processed_file_path = target_file
            video.processed_file_size = size_bytes
            video.processed_file_sha256 = checksum
            video.duration_seconds = duration
            video.width = width
            video.height = height
            video.status = "ready"
            video.error_message = None

            db.add(VideoLog(
                video_id=video.id,
                step="process",
                status="success",
                message=f"Xử lý FFmpeg thành công ({width}x{height}, {round(duration, 1)}s, {round(size_bytes / (1024*1024), 2)} MB). Trạng thái: Sẵn sàng đăng.",
                details_json=json.dumps({
                    "mode": mode,
                    "resolution": f"{width}x{height}",
                    "duration_sec": duration,
                    "size_mb": round(size_bytes / (1024*1024), 2),
                    "sha256": checksum
                }),
                created_at=datetime.now(timezone.utc)
            ))
            db.commit()

            # Apply retention policy (e.g. delete raw original if delete_raw_keep_processed)
            StorageManager.apply_retention(video, event="processed")
            db.commit()

            return True, "Xử lý video hoàn tất"

        except subprocess.TimeoutExpired:
            msg = "Xử lý FFmpeg quá thời gian chờ (Timeout 10 phút)"
            video.status = "failed"
            video.error_message = msg
            db.commit()
            return False, msg
        except Exception as e:
            msg = f"Lỗi ngoại lệ khi xử lý video: {str(e)}"
            video.status = "failed"
            video.error_message = msg
            db.commit()
            return False, msg
