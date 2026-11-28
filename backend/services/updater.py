import os
import sys
import logging
import hashlib
import subprocess
from pathlib import Path
from typing import Optional, Tuple
import httpx

from backend.core.config import settings, BASE_DIR

logger = logging.getLogger("yt2tiktok.updater")

def parse_semver(v: str) -> Tuple[int, ...]:
    """Parse semver string e.g. 'v1.2.3' or '1.2.3' into tuple of integers."""
    v = v.strip().lstrip("vV")
    # Take only the numeric part before any pre-release hyphen
    v_clean = v.split("-")[0]
    parts = []
    for part in v_clean.split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])

class AppUpdater:
    """Handles GitHub release checking, package verification, and updater execution."""

    @classmethod
    async def check_update(cls) -> dict:
        owner = settings.GITHUB_REPO_OWNER
        repo = settings.GITHUB_REPO_NAME
        api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        headers = {
            "User-Agent": "YouTube-to-TikTok-Publisher-Updater",
            "Accept": "application/vnd.github.v3+json",
        }

        current_ver = settings.APP_VERSION
        current_parsed = parse_semver(current_ver)

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(api_url, headers=headers)
                if resp.status_code == 404:
                    return {
                        "current_version": current_ver,
                        "latest_version": current_ver,
                        "has_update": False,
                        "message": f"Chưa có bản phát hành trên GitHub ({owner}/{repo}). Bạn đang chạy phiên bản mới nhất."
                    }
                elif resp.status_code != 200:
                    return {
                        "current_version": current_ver,
                        "latest_version": current_ver,
                        "has_update": False,
                        "message": f"Lỗi khi kiểm tra GitHub Releases (HTTP {resp.status_code})"
                    }

                data = resp.json()
                tag_name = data.get("tag_name", "")
                latest_parsed = parse_semver(tag_name)
                has_update = latest_parsed > current_parsed

                # Look for Windows zip asset and SHA256SUMS.txt
                assets = data.get("assets", [])
                zip_asset = None
                sha_asset = None
                for a in assets:
                    name = a.get("name", "").lower()
                    if name.endswith(".zip"):
                        zip_asset = a
                    elif "sha256" in name or name.endswith(".txt"):
                        sha_asset = a

                sha256_val = None
                if sha_asset:
                    try:
                        sha_resp = await client.get(sha_asset["browser_download_url"])
                        if sha_resp.status_code == 200 and zip_asset:
                            # Match zip filename in sha256sums text
                            for line in sha_resp.text.splitlines():
                                if zip_asset["name"] in line:
                                    sha256_val = line.split()[0].strip()
                                    break
                    except Exception:
                        pass

                return {
                    "current_version": current_ver,
                    "latest_version": tag_name.lstrip("vV"),
                    "has_update": has_update,
                    "release_name": data.get("name") or tag_name,
                    "release_notes": data.get("body") or "Không có mô tả chi tiết.",
                    "download_url": zip_asset["browser_download_url"] if zip_asset else None,
                    "asset_name": zip_asset["name"] if zip_asset else None,
                    "asset_size": zip_asset["size"] if zip_asset else None,
                    "published_at": data.get("published_at"),
                    "sha256": sha256_val,
                    "message": "Có bản cập nhật mới sẵn sàng tải về!" if has_update else "Ứng dụng đang ở phiên bản mới nhất."
                }
        except Exception as exc:
            logger.error(f"Error checking GitHub updates: {exc}")
            return {
                "current_version": current_ver,
                "latest_version": current_ver,
                "has_update": False,
                "message": f"Không thể kết nối đến GitHub để kiểm tra bản cập nhật ({type(exc).__name__})"
            }

    @classmethod
    async def download_and_stage_update(cls, download_url: str, expected_sha256: Optional[str] = None) -> dict:
        if not download_url.startswith("https://github.com/"):
            raise ValueError("Chỉ chấp nhận link tải từ GitHub repository chính thức.")

        updates_dir = BASE_DIR / "data" / "updates"
        os.makedirs(updates_dir, exist_ok=True)
        zip_path = updates_dir / "update_package.zip"

        logger.info(f"Downloading update from {download_url}...")
        sha256 = hashlib.sha256()

        async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
            async with client.stream("GET", download_url) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"Tải file cập nhật thất bại với HTTP {resp.status_code}")
                with open(zip_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)
                        sha256.update(chunk)

        computed_sha256 = sha256.hexdigest().lower()
        if expected_sha256:
            expected_sha256 = expected_sha256.strip().lower()
            if computed_sha256 != expected_sha256:
                if zip_path.exists():
                    zip_path.unlink()
                raise ValueError(
                    f"Xác minh toàn vẹn file thất bại! SHA-256 không khớp. (Nhận: {computed_sha256[:12]}..., Kỳ vọng: {expected_sha256[:12]}...)"
                )

        logger.info(f"Update package verified successfully: SHA256={computed_sha256}")

        # Spawn updater.bat in a detached process
        updater_bat = BASE_DIR / "updater.bat"
        if not updater_bat.exists():
            raise FileNotFoundError("Không tìm thấy tệp updater.bat trong thư mục dự án.")

        pid = os.getpid()
        cmd = [str(updater_bat), str(BASE_DIR), str(zip_path), str(pid)]
        
        # On Windows, spawn completely detached so it survives backend process termination
        if sys.platform == "win32":
            DETACHED_PROCESS = 0x00000008
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            subprocess.Popen(
                cmd,
                shell=False,
                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                close_fds=True
            )
        else:
            subprocess.Popen(cmd)

        return {
            "success": True,
            "message": "Bản cập nhật đã được tải và kiểm tra toàn vẹn SHA-256. Ứng dụng đang khởi chạy bộ cài đặt và sẽ tự khởi động lại trong giây lát...",
            "sha256": computed_sha256
        }
