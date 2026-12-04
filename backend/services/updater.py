import os
import logging
import hashlib
import zipfile
import subprocess
from pathlib import Path
from typing import Optional, Tuple
import httpx

from backend.core.config import settings, BASE_DIR

logger = logging.getLogger("yt2tiktok.updater")

MAX_UPDATE_SIZE = 500 * 1024 * 1024  # 500 MB safety limit

def parse_semver(v: str) -> Tuple[int, ...]:
    """Parse semver string e.g. 'v1.2.3' or '1.2.3' into tuple of integers."""
    v = v.strip().lstrip("vV")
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
    """Handles GitHub release checking, server-side package verification, and updater execution."""

    @classmethod
    async def _fetch_release_data(cls, target_version: Optional[str] = None) -> dict:
        owner = settings.GITHUB_REPO_OWNER
        repo = settings.GITHUB_REPO_NAME
        headers = {
            "User-Agent": "YouTube-to-TikTok-Publisher-Updater",
            "Accept": "application/vnd.github.v3+json",
        }

        if target_version:
            tag = target_version if target_version.startswith("v") else f"v{target_version}"
            api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}"
        else:
            api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(api_url, headers=headers)
            if resp.status_code == 404:
                raise FileNotFoundError(f"Không tìm thấy bản phát hành trên GitHub ({owner}/{repo}).")
            elif resp.status_code != 200:
                raise RuntimeError(f"GitHub API phản hồi mã lỗi HTTP {resp.status_code}")
            return resp.json()

    @classmethod
    async def check_update(cls) -> dict:
        current_ver = settings.APP_VERSION
        current_parsed = parse_semver(current_ver)

        try:
            data = await cls._fetch_release_data()
            tag_name = data.get("tag_name", "")
            latest_parsed = parse_semver(tag_name)
            has_update = latest_parsed > current_parsed

            assets = data.get("assets", [])
            zip_assets = []
            sha_asset = None
            for a in assets:
                name = a.get("name", "").lower()
                if name.endswith(".zip"):
                    zip_assets.append(a)
                elif "sha256" in name or name.endswith(".txt"):
                    sha_asset = a

            zip_asset = next((a for a in zip_assets if "-update-" in a.get("name", "").lower()), None)
            zip_asset = zip_asset or next((a for a in zip_assets if "-windows-" in a.get("name", "").lower()), None)
            zip_asset = zip_asset or (zip_assets[0] if zip_assets else None)

            sha256_val = None
            if sha_asset and zip_asset:
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        sha_resp = await client.get(sha_asset["browser_download_url"])
                        if sha_resp.status_code == 200:
                            for line in sha_resp.text.splitlines():
                                if zip_asset["name"] in line:
                                    sha256_val = line.split()[0].strip().lower()
                                    break
                except Exception as exc:
                    logger.warning(f"Failed to fetch checksum from {sha_asset.get('name')}: {exc}")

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
        except FileNotFoundError:
            return {
                "current_version": current_ver,
                "latest_version": current_ver,
                "has_update": False,
                "message": f"Chưa có bản phát hành trên GitHub. Bạn đang chạy phiên bản mới nhất."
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
    async def download_and_stage_update(
        cls,
        target_version: Optional[str] = None,
        background_tasks=None,
        **kwargs,
    ) -> dict:
        """
        Secure server-driven update workflow:
        1. Fetch release metadata directly from official GitHub repository.
        2. Resolve asset URL and retrieve SHA256SUMS.txt directly from release (never trust client input).
        3. Enforce maximum file size limit (500 MB).
        4. Stream download and compute SHA-256 simultaneously.
        5. Verify SHA-256 against official checksum (mandatory).
        6. Validate ZIP contents against Zip Slip / Path Traversal attacks.
        7. Schedule updater.bat after the API response so the UI receives success
           before the helper stops the backend.
        """
        logger.info(f"Initiating secure update check (target_version={target_version})...")
        data = await cls._fetch_release_data(target_version)
        tag_name = data.get("tag_name", "latest")

        assets = data.get("assets", [])
        zip_assets = []
        sha_asset = None
        for a in assets:
            name = a.get("name", "").lower()
            if name.endswith(".zip"):
                zip_assets.append(a)
            elif "sha256" in name or name.endswith(".txt"):
                sha_asset = a

        zip_asset = next((a for a in zip_assets if "-update-" in a.get("name", "").lower()), None)
        zip_asset = zip_asset or next((a for a in zip_assets if "-windows-" in a.get("name", "").lower()), None)
        zip_asset = zip_asset or (zip_assets[0] if zip_assets else None)

        if not zip_asset:
            raise RuntimeError(f"Bản phát hành {tag_name} trên GitHub không có tệp cài đặt định dạng ZIP.")

        if not sha_asset:
            raise RuntimeError(
                f"Bảo mật: Bản phát hành {tag_name} thiếu tệp SHA256SUMS.txt. "
                "Ứng dụng từ chối cài đặt gói không có mã băm xác thực chính thức từ nhà phát triển."
            )

        # 1. Retrieve official authentic SHA-256 from SHA256SUMS.txt
        authentic_sha256 = None
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            sha_resp = await client.get(sha_asset["browser_download_url"])
            if sha_resp.status_code != 200:
                raise RuntimeError("Không thể tải tệp mã kiểm tra SHA256SUMS.txt từ GitHub Releases.")
            
            for line in sha_resp.text.splitlines():
                if zip_asset["name"] in line:
                    parts = line.strip().split()
                    if parts:
                        authentic_sha256 = parts[0].strip().lower()
                        break

        if not authentic_sha256 or len(authentic_sha256) != 64:
            raise RuntimeError(
                f"Tệp SHA256SUMS.txt không chứa mã băm 64 ký tự hợp lệ cho tệp {zip_asset['name']}."
            )

        # 2. Check asset size
        asset_size = zip_asset.get("size", 0)
        if asset_size > MAX_UPDATE_SIZE:
            raise ValueError(f"Dung lượng gói cập nhật ({asset_size} bytes) vượt quá giới hạn an toàn 500 MB.")

        download_url = zip_asset["browser_download_url"]
        updates_dir = BASE_DIR / "data" / "updates"
        os.makedirs(updates_dir, exist_ok=True)
        zip_path = updates_dir / f"update_{tag_name}.zip"

        logger.info(f"Downloading release asset '{zip_asset['name']}' from {download_url}...")
        sha256 = hashlib.sha256()
        total_downloaded = 0

        async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
            async with client.stream("GET", download_url) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"Tải tệp cập nhật thất bại với HTTP {resp.status_code}")
                
                content_len = resp.headers.get("content-length")
                if content_len and int(content_len) > MAX_UPDATE_SIZE:
                    raise ValueError(f"Dung lượng tải về ({content_len} bytes) vượt quá giới hạn 500 MB.")

                with open(zip_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        total_downloaded += len(chunk)
                        if total_downloaded > MAX_UPDATE_SIZE:
                            f.close()
                            if zip_path.exists():
                                zip_path.unlink()
                            raise ValueError("Dung lượng tải về thực tế vượt quá giới hạn 500 MB.")
                        f.write(chunk)
                        sha256.update(chunk)

        computed_sha256 = sha256.hexdigest().lower()
        if computed_sha256 != authentic_sha256:
            if zip_path.exists():
                zip_path.unlink()
            raise ValueError(
                f"XÁC MINH TOÀN VẸN THẤT BẠI! Mã SHA-256 của file tải về không khớp với GitHub.\n"
                f"File tải: {computed_sha256}\nKỳ vọng:  {authentic_sha256}"
            )

        logger.info(f"Update package integrity verified: SHA256={computed_sha256}")

        # 3. Zip Slip & Path Traversal Validation
        logger.info("Validating ZIP package against Zip Slip vulnerabilities...")
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                namelist = zf.namelist()
                if not namelist:
                    raise ValueError("Tệp ZIP rỗng.")
                
                for member in zf.infolist():
                    name = member.filename
                    # Reject dangerous characters or traversal patterns
                    norm = os.path.normpath(name)
                    if (
                        norm.startswith("..")
                        or os.path.isabs(norm)
                        or norm.startswith("/")
                        or norm.startswith("\\")
                        or ":" in norm
                        or member.filename.startswith("/")
                        or member.filename.startswith("\\")
                    ):
                        raise ValueError(f"Phát hiện lỗ hổng Zip Slip trong tệp '{name}'. Hủy cài đặt.")

                # Verify package contains critical application directories
                has_backend = any("backend" in name for name in namelist)
                has_frontend = any("frontend" in name for name in namelist)
                if not (has_backend and has_frontend):
                    raise ValueError("Gói ZIP không chứa đầy đủ thư mục backend và frontend hợp lệ.")
        except Exception as exc:
            if zip_path.exists():
                zip_path.unlink()
            raise ValueError(f"Kiểm tra tính an toàn của tệp ZIP thất bại: {exc}")

        # Start the helper after FastAPI has sent the response. Starting it
        # inline lets the helper terminate this backend before the UI receives
        # the result, leaving the update button stuck indefinitely.
        updater_bat = BASE_DIR / "updater.bat"
        if not updater_bat.exists():
            raise FileNotFoundError("Không tìm thấy tệp updater.bat trong thư mục cài đặt.")
        if background_tasks is not None:
            background_tasks.add_task(cls.launch_update_helper, str(zip_path))

        return {
            "success": True,
            "version": tag_name.lstrip("vV"),
            "sha256": computed_sha256,
            "message": (
                f"Bản cập nhật {tag_name} đã được tải và xác minh mã SHA-256 chính thức ({computed_sha256[:12]}...). "
                "Ứng dụng sẽ tự đóng, cài đặt bản mới và mở lại trong giây lát..."
            )
        }

    @classmethod
    def launch_update_helper(cls, zip_path: str) -> None:
        """Launch updater.bat after the API response has been sent to the UI."""
        updater_bat = BASE_DIR / "updater.bat"
        if not updater_bat.is_file():
            logger.error("Cannot start updater helper: updater.bat is missing.")
            return

        backend_pid = os.getpid()
        desktop_pid = os.getenv("DESKTOP_APP_PID", "")
        if os.name == "nt":
            comspec = os.environ.get("COMSPEC", "cmd.exe")
            # Do not put `start` inside a `cmd /c` argument. Nested quoting is
            # parsed by both Python and cmd.exe and can turn the batch path into
            # a bogus `\\` filename on Windows. Pass one canonical cmd.exe
            # command line: /s strips only the outer quotes, leaving the quoted
            # absolute batch path and arguments intact.
            batch_args = (str(updater_bat), str(BASE_DIR), str(zip_path),
                          str(backend_pid), str(desktop_pid or ""))
            command = " ".join(f'"{arg.replace(chr(34), chr(34) * 2)}"' for arg in batch_args)
            command_line = f'"{comspec}" /d /s /c "{command}"'
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            subprocess.Popen(
                command_line,
                cwd=str(BASE_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                close_fds=True,
            )
        else:
            subprocess.Popen([str(updater_bat), str(BASE_DIR), zip_path, str(backend_pid), desktop_pid])
        logger.info("Updater helper launched for staged package %s", zip_path)
