import os
import shutil
import logging
from pathlib import Path
from typing import Tuple, Dict, Any
from backend.core.config import settings

logger = logging.getLogger(__name__)

class StorageManager:
    """
    Monitors storage capacity, enforces retention policies,
    and safeguards against disk exhaustion.
    """

    @classmethod
    def get_storage_stats(cls) -> Dict[str, Any]:
        storage_path = Path(settings.STORAGE_DIR)
        os.makedirs(storage_path, exist_ok=True)

        try:
            total, used, free = shutil.disk_usage(storage_path)
            # Calculate directory size specifically
            dir_size_bytes = 0
            file_count = 0
            for root, dirs, files in os.walk(storage_path):
                for f in files:
                    fp = os.path.join(root, f)
                    try:
                        dir_size_bytes += os.path.getsize(fp)
                        file_count += 1
                    except OSError:
                        pass

            dir_size_gb = dir_size_bytes / (1024 ** 3)
            max_limit_gb = float(settings.MAX_STORAGE_GB)
            usage_pct = (dir_size_gb / max_limit_gb) * 100 if max_limit_gb > 0 else 0

            return {
                "storage_dir": str(storage_path),
                "total_disk_gb": round(total / (1024 ** 3), 2),
                "free_disk_gb": round(free / (1024 ** 3), 2),
                "used_by_app_gb": round(dir_size_gb, 3),
                "max_app_storage_gb": max_limit_gb,
                "app_storage_usage_percent": round(usage_pct, 1),
                "file_count": file_count,
                "retention_policy": settings.RETENTION_POLICY,
            }
        except Exception as e:
            logger.error(f"Error calculating storage stats: {e}")
            return {
                "storage_dir": str(storage_path),
                "total_disk_gb": 0,
                "free_disk_gb": 0,
                "used_by_app_gb": 0,
                "max_app_storage_gb": settings.MAX_STORAGE_GB,
                "app_storage_usage_percent": 0,
                "file_count": 0,
                "retention_policy": settings.RETENTION_POLICY,
            }

    @classmethod
    def check_disk_space(cls) -> Tuple[bool, str]:
        stats = cls.get_storage_stats()
        # Check overall drive free space: require at least 1 GB
        if stats["free_disk_gb"] < 1.0:
            return False, f"Ổ đĩa lưu trữ sắp đầy (Còn lại {stats['free_disk_gb']} GB < 1.0 GB yêu cầu)"

        # Check app storage limit
        if stats["used_by_app_gb"] >= stats["max_app_storage_gb"]:
            return False, f"Thư mục ứng dụng đã đạt hạn mức tối đa ({stats['used_by_app_gb']} GB / {stats['max_app_storage_gb']} GB)"

        return True, "Dung lượng đĩa khả dụng"

    @classmethod
    def apply_retention(cls, video, event: str):
        """
        Applies retention policy based on pipeline event:
        - event == 'processed': delete raw video if policy is delete_raw_keep_processed
        - event == 'posted': delete raw & processed if policy is delete_all_after_post
        """
        policy = settings.RETENTION_POLICY

        try:
            if event == "processed":
                if policy in ["delete_raw_keep_processed", "delete_all_after_post"]:
                    if (video.raw_file_path and video.raw_file_path != video.processed_file_path
                            and os.path.exists(video.raw_file_path)):
                        os.remove(video.raw_file_path)
                        logger.info(f"Deleted raw file {video.raw_file_path} according to policy '{policy}'")
                        video.raw_file_path = None

            elif event == "posted":
                if policy == "delete_all_after_post":
                    raw_path = video.raw_file_path
                    processed_path = video.processed_file_path
                    for file_path in dict.fromkeys((raw_path, processed_path)):
                        if file_path and os.path.exists(file_path):
                            os.remove(file_path)
                    if raw_path:
                        video.raw_file_path = None
                    if processed_path:
                        logger.info(f"Deleted processed file {video.processed_file_path} after posting")
                        video.processed_file_path = None
        except Exception as e:
            logger.error(f"Error applying retention policy: {e}")
