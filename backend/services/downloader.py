import os
import json
import hashlib
import logging
import shutil
import subprocess
from fractions import Fraction
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, Tuple, Optional

from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.models.database_models import Channel, Video, VideoLog
from backend.services.storage_manager import StorageManager

logger = logging.getLogger(__name__)

class VideoDownloader:
    """
    Downloads YouTube videos using yt-dlp via safe subprocess array calls.
    Enforces copyright ownership rights confirmation, checks disk space,
    calculates SHA256 checksums, and handles encoding backoffs.
    """

    @staticmethod
    def detect_js_runtime() -> Optional[Tuple[str, str]]:
        """Detect an available JavaScript runtime for yt-dlp YouTube extraction."""
        for runtime in ("node", "deno", "bun"):
            path = shutil.which(runtime)
            if path:
                return runtime, path
        return None

    @staticmethod
    def calculate_sha256(file_path: str) -> str:
        sha256 = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                sha256.update(chunk)
        return sha256.hexdigest()

    @classmethod
    def check_rights(cls, channel: Channel) -> bool:
        """Enforces copyright authorization requirement."""
        return bool(channel.rights_confirmed)

    @classmethod
    def get_raw_filepath(cls, channel_id: str, video_id: str) -> str:
        clean_ch = "".join(c for c in channel_id if c.isalnum() or c in "_-")
        clean_vid = "".join(c for c in video_id if c.isalnum() or c in "_-")
        filename = f"{clean_ch}_{clean_vid}_raw.mp4"
        return str(Path(settings.STORAGE_DIR) / filename)

    @classmethod
    def download(cls, db: Session, video: Video) -> Tuple[bool, str]:
        """
        Executes download of video. Returns (success, message).
        """
        now = datetime.now(timezone.utc)
        channel = video.channel

        # 1. Enforce rights confirmation
        if not cls.check_rights(channel):
            msg = "Kênh này chưa được người dùng xác nhận sở hữu hoặc có quyền sử dụng/phân phối nội dung. Tạm dừng tải."
            video.status = "failed"
            video.error_message = msg
            db.add(VideoLog(
                video_id=video.id,
                step="download",
                status="error",
                message=msg,
                created_at=now
            ))
            db.commit()
            return False, msg

        # 2. Check storage capacity before starting download
        has_space, space_msg = StorageManager.check_disk_space()
        if not has_space:
            video.status = "failed"
            video.error_message = space_msg
            db.add(VideoLog(
                video_id=video.id,
                step="download",
                status="error",
                message=f"Hết dung lượng lưu trữ: {space_msg}",
                created_at=now
            ))
            db.commit()
            return False, space_msg

        # 3. Update status to 'downloading'
        video.status = "downloading"
        start_at = datetime.now(timezone.utc)
        video.yt_dlp_started_at = start_at
        db.add(VideoLog(
            video_id=video.id,
            step="download",
            status="info",
            message=f"yt-dlp bắt đầu (+{max(0.0, (start_at - (video.detected_at.replace(tzinfo=timezone.utc) if video.detected_at and video.detected_at.tzinfo is None else video.detected_at or start_at)).total_seconds()):.1f}s từ WebSub).",
            details_json=json.dumps({"yt_dlp_started_at": start_at.isoformat()}),
            created_at=start_at
        ))
        db.commit()

        target_file = cls.get_raw_filepath(channel.channel_id, video.youtube_video_id)
        os.makedirs(os.path.dirname(target_file), exist_ok=True)
        existing_candidate = video.raw_file_path if video.raw_file_path and os.path.isfile(video.raw_file_path) else target_file
        if os.path.isfile(existing_candidate) and not os.path.exists(existing_candidate + ".part") and os.path.getsize(existing_candidate) > 1024:
            # A previous worker may have finished the file just before it
            # stopped. Reuse complete file directly without calling FFmpeg/ffprobe.
            old_status = video.status
            video.raw_file_path = existing_candidate
            video.raw_file_size = os.path.getsize(existing_candidate)
            video.status = "downloaded"
            video.error_message = None
            db.add(VideoLog(video_id=video.id, step="download", status="success",
                message="Đã kiểm tra lại và dùng file tải hoàn chỉnh còn trên máy; không tải đè file hiện có (không dùng FFmpeg).",
                details_json=json.dumps({"youtube_video_id": video.youtube_video_id,
                    "old_status": old_status, "new_status": "downloaded",
                    "file_path": existing_candidate, "size_bytes": video.raw_file_size,
                    "reused_existing_file": True}), created_at=datetime.now(timezone.utc)))
            db.commit()
            return True, "Dùng lại file tải hợp lệ đã có"
        if os.path.exists(target_file):
            # Preserve any unprobeable prior file and put this download attempt
            # at a fresh path so yt-dlp never overwrites the existing bytes.
            retry_stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
            target_file = str(Path(target_file).with_name(f"{Path(target_file).stem}_retry_{retry_stamp}.mp4"))
        for stale_path in (target_file, target_file + ".part", target_file + ".info.json",
                           target_file.rsplit(".", 1)[0] + ".info.json"):
            try:
                if os.path.isfile(stale_path):
                    os.remove(stale_path)
            except OSError:
                pass
        
        download_mode = getattr(channel, "download_mode", None) or "direct_only"
        if download_mode == "ffmpeg_merge_if_needed":
            format_selector = (
                "best[vcodec!=none][acodec!=none][ext=mp4]/"
                "best[vcodec!=none][acodec!=none]/"
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo+bestaudio/"
                "b[ext=mp4]/b"
            )
        else:
            format_selector = (
                "best[vcodec!=none][acodec!=none][ext=mp4]/"
                "best[vcodec!=none][acodec!=none]/"
                "b[ext=mp4]/b"
            )
        cmd = [
            settings.PYTHON_EXE, "-m", "yt_dlp",
            "--no-playlist",
            "--no-progress",
            # YouTube's current challenge solver is shipped as a remote EJS
            # component for the bundled yt-dlp Python package. Enabling Node
            # alone is insufficient when that component is not installed.
            "--remote-components", "ejs:github",
            "-f", format_selector,
            "--output", target_file,
            "--force-overwrites",
            "--write-info-json",
        ]
        if download_mode == "ffmpeg_merge_if_needed":
            cmd.extend(["--merge-output-format", "mp4"])
        js_runtime = cls.detect_js_runtime()
        if js_runtime:
            cmd.extend(["--js-runtimes", f"{js_runtime[0]}:{js_runtime[1]}"])
        cmd.append(video.youtube_url)

        logger.info(f"Running yt-dlp for video {video.youtube_video_id} (mode={download_mode})")

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=600, # 10 minutes max for download
                shell=False
            )

            finish_at = datetime.now(timezone.utc)
            video.yt_dlp_finished_at = finish_at
            elapsed = max(0.0, (finish_at - start_at).total_seconds())
            # A successful process exit and a complete, non-empty final file are
            # both required. Never pass yt-dlp's .part file downstream.
            if result.returncode == 0 and os.path.isfile(target_file) and not os.path.exists(target_file + ".part") and os.path.getsize(target_file) > 1024:
                file_size = os.path.getsize(target_file)
                # FAST PATH avoids a second full-file read after yt-dlp has
                # completed; video/profile database uniqueness is the dedupe
                # guard. Keep the legacy checksum behavior when FAST PATH is off.
                checksum = None if channel.fast_path_enabled else cls.calculate_sha256(target_file)

                # Read accompanying info.json if generated
                info_json_paths = [target_file + ".info.json", target_file.rsplit(".", 1)[0] + ".info.json"]
                info_json_path = next((path for path in info_json_paths if os.path.exists(path)), info_json_paths[0])
                duration = 0.0
                width, height, fps = None, None, None
                metadata_title = None
                metadata_description = None
                if os.path.exists(info_json_path):
                    try:
                        with open(info_json_path, "r", encoding="utf-8") as jf:
                            info_data = json.load(jf)
                            duration = float(info_data.get("duration", 0.0))
                            width = info_data.get("width")
                            height = info_data.get("height")
                            fps = float(info_data.get("fps", 0.0)) if info_data.get("fps") else None
                            metadata_title = info_data.get("title")
                            metadata_description = info_data.get("description")
                    except Exception as je:
                        logger.warning(f"Could not read info.json: {je}")
                    finally:
                        for path in set(info_json_paths):
                            try:
                                if os.path.isfile(path):
                                    os.remove(path)
                            except OSError:
                                pass

                video.raw_file_path = target_file
                video.raw_file_size = file_size
                video.raw_file_sha256 = checksum
                video.duration_seconds = duration
                video.width = width
                video.height = height
                video.fps = fps
                if metadata_title and (not video.title or not video.title.strip()):
                    video.title = str(metadata_title)
                if metadata_description and not video.description:
                    video.description = str(metadata_description)
                video.status = "downloaded"
                video.error_message = None

                db.add(VideoLog(
                    video_id=video.id,
                    step="download",
                    status="success",
                    message=f"yt-dlp hoàn tất sau {elapsed:.1f}s; tải xong {round(file_size / (1024*1024), 2)} MB file gốc (không dùng FFmpeg).",
                    details_json=json.dumps({
                        "yt_dlp_finished_at": finish_at.isoformat(),
                        "elapsed_seconds": round(elapsed, 3),
                        "size_bytes": file_size,
                        "duration_sec": duration,
                        "resolution": f"{width}x{height}",
                        "fps": fps,
                        "sha256": checksum
                    }),
                    created_at=datetime.now(timezone.utc)
                ))
                db.commit()
                return True, "Tải video thành công"

            else:
                err = result.stderr.strip() or "Tập tin không được tạo hoặc kích thước rỗng"
                for partial_path in (target_file, target_file + ".part", target_file + ".info.json",
                                     target_file.rsplit(".", 1)[0] + ".info.json"):
                    try:
                        if os.path.isfile(partial_path):
                            os.remove(partial_path)
                    except OSError:
                        pass
                
                # If cannot download direct combined file without FFmpeg, fail with clear error
                if ("requested format" in err.lower() or "no formats" in err.lower() or "ffmpeg" in err.lower()) and not any(
                    k in err.lower() for k in ("video is processing", "still being processed", "format is not ready")
                ):
                    fail_msg = f"Không thể tải video thành một file dùng trực tiếp có cả hình và tiếng mà không dùng FFmpeg: {err[:200]}"
                    video.status = "failed"
                    video.error_message = fail_msg
                    db.add(VideoLog(
                        video_id=video.id,
                        step="download",
                        status="error",
                        message=fail_msg,
                        details_json=json.dumps({"yt_dlp_finished_at": finish_at.isoformat(), "elapsed_seconds": round(elapsed, 3)}),
                        created_at=datetime.now(timezone.utc)
                    ))
                    db.commit()
                    return False, fail_msg
                
                # Check if video is newly published and format is not ready yet
                is_transient = any(phrase in err.lower() for phrase in [
                    "requested format not available", 
                    "format is not ready",
                    "video is processing",
                    "temporary error",
                    "video is still being processed",
                    "no formats found",
                    "not yet available"
                ])

                if is_transient and video.retry_count < video.max_retries:
                    video.retry_count += 1
                    backoff_secs = min(80, 5 * (2 ** (video.retry_count - 1)))
                    video.next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=backoff_secs)
                    video.status = "queued"
                    video.error_message = f"YouTube chưa hoàn tất xử lý/định dạng video ({err[:180]}). Thử lại sau {backoff_secs}s (lần {video.retry_count}/{video.max_retries})."
                    
                    db.add(VideoLog(
                        video_id=video.id,
                        step="download",
                        status="warning",
                        message=video.error_message,
                        details_json=json.dumps({"yt_dlp_finished_at": finish_at.isoformat(), "elapsed_seconds": round(elapsed, 3)}),
                        created_at=datetime.now(timezone.utc)
                    ))
                    db.commit()
                    return False, video.error_message

                # Otherwise permanent failure — classify error clearly
                err_lower = err.lower()
                if any(m in err_lower for m in ("javascript runtime", "js runtime", "challenge solver")):
                    video.error_message = f"Thiếu JavaScript runtime (Node/Deno/Bun) cho yt-dlp để giải mã YouTube: {err[:220]}"
                elif download_mode == "ffmpeg_merge_if_needed" and any(m in err_lower for m in ("ffmpeg", "ffprobe")):
                    video.error_message = f"Thiếu FFmpeg trên máy hoặc lỗi ghép luồng video/audio: {err[:220]}"
                elif download_mode == "direct_only" and any(m in err_lower for m in ("requested format is not available", "no formats found")):
                    video.error_message = f"Video cần ghép luồng nhưng kênh đang chọn chế độ không dùng FFmpeg (direct_only): {err[:200]}"
                else:
                    video.error_message = f"yt-dlp lỗi: {err[:300]}"
                video.status = "failed"
                db.add(VideoLog(
                    video_id=video.id,
                    step="download",
                    status="error",
                    message=video.error_message,
                    details_json=json.dumps({"yt_dlp_finished_at": finish_at.isoformat(), "elapsed_seconds": round(elapsed, 3), "download_mode": download_mode}),
                    created_at=datetime.now(timezone.utc)
                ))
                db.commit()
                return False, video.error_message

        except subprocess.TimeoutExpired:
            video.yt_dlp_finished_at = datetime.now(timezone.utc)
            for path in (target_file, target_file + ".part", target_file + ".info.json", target_file.rsplit(".", 1)[0] + ".info.json"):
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError:
                    pass
            msg = "Quá thời gian tải video (Timeout 10 phút)"
            video.status = "failed"
            video.error_message = msg
            db.add(VideoLog(
                video_id=video.id,
                step="download",
                status="error",
                message=msg,
                created_at=datetime.now(timezone.utc)
            ))
            db.commit()
            return False, msg

        except Exception as e:
            video.yt_dlp_finished_at = datetime.now(timezone.utc)
            for path in (target_file, target_file + ".part", target_file + ".info.json", target_file.rsplit(".", 1)[0] + ".info.json"):
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError:
                    pass
            msg = f"Lỗi ngoại lệ khi tải video: {str(e)}"
            video.status = "failed"
            video.error_message = msg
            db.add(VideoLog(
                video_id=video.id,
                step="download",
                status="error",
                message=msg,
                created_at=datetime.now(timezone.utc)
            ))
            db.commit()
            return False, msg
