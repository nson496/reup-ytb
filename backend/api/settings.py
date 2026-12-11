import shutil
import re
import ipaddress
from urllib.parse import urlparse
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.security import mask_secret
from backend.database import get_db
from backend.api.auth import get_current_user
from backend.models.database_models import User, SystemSetting, TikTokAccount, Channel
from backend.models.schemas import (
    SettingsOut, SettingsUpdate, TunnelTestRequest, TunnelTestOut,
    UpdateCheckOut, UpdateApplyRequest
)
from backend.services.quota_governor import QuotaGovernor
from backend.services.websub_client import WebSubClient
from backend.services.updater import AppUpdater

router = APIRouter(prefix="/api/settings", tags=["Settings"])

def sanitize_and_validate_tunnel_url(raw_url: str) -> str:
    """
    Validates that the URL is a valid public HTTPS endpoint.
    Strips trailing slashes and accidental webhook path suffixes.
    Rejects localhost and private/internal IP addresses.
    """
    if not raw_url:
        return ""
    
    url = raw_url.strip().rstrip("/")
    
    # Strip accidental webhook path suffixes (e.g. /api/webhook/websub or /api/webhook)
    for suffix in ["/api/webhook/websub", "/api/webhook"]:
        if url.endswith(suffix):
            url = url[:-len(suffix)].rstrip("/")
    
    if not url.startswith("https://"):
        raise HTTPException(
            status_code=400,
            detail="URL phải sử dụng giao thức bảo mật HTTPS (ví dụ: https://xxxx.trycloudflare.com)"
        )
    
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        raise HTTPException(status_code=400, detail="URL không chứa tên miền hợp lệ.")
    
    # Reject loopback and internal IPs
    if hostname.lower() in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        raise HTTPException(
            status_code=400,
            detail="Không chấp nhận địa chỉ localhost hoặc nội bộ. Google WebSub yêu cầu URL công khai từ Internet."
        )
    
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise HTTPException(
                status_code=400,
                detail=f"Địa chỉ IP {hostname} là mạng nội bộ, Google WebSub không thể kết nối tới."
            )
    except ValueError:
        # Hostname is a domain name (e.g. trycloudflare.com), which is expected
        pass
        
    return url

def _persist_setting(db: Session, key: str, value: str, is_secret: bool = False, description: str = ""):
    """Helper to upsert a system setting in SQLite database."""
    item = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if item:
        item.value = value
        if is_secret:
            item.is_secret = True
    else:
        item = SystemSetting(key=key, value=value, is_secret=is_secret, description=description)
        db.add(item)
    db.commit()

@router.get("", response_model=SettingsOut)
def get_settings(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    quota_stats = QuotaGovernor.get_stats(db)
    tiktok_account = db.query(TikTokAccount).filter(TikTokAccount.is_active == True).first()
    ffmpeg_available = shutil.which("ffmpeg") is not None

    callback_url = WebSubClient.get_callback_url()

    return SettingsOut(
        youtube_api_key_configured=bool(settings.YOUTUBE_API_KEY),
        youtube_api_key_masked=mask_secret(settings.YOUTUBE_API_KEY),
        webhook_base_url=settings.WEBHOOK_BASE_URL,
        websub_port=settings.WEBSUB_PORT,
        websub_callback_url=callback_url,
        app_version=settings.APP_VERSION,
        github_repo=f"{settings.GITHUB_REPO_OWNER}/{settings.GITHUB_REPO_NAME}",
        tiktok_client_key_configured=bool(settings.TIKTOK_CLIENT_KEY),
        tiktok_client_key_masked=mask_secret(settings.TIKTOK_CLIENT_KEY),
        tiktok_redirect_uri=settings.TIKTOK_REDIRECT_URI,
        tiktok_connected=tiktok_account is not None,
        tiktok_account_name=tiktok_account.display_name if tiktok_account else None,
        telegram_bot_token_configured=bool(settings.TELEGRAM_BOT_TOKEN),
        telegram_bot_token_masked=mask_secret(settings.TELEGRAM_BOT_TOKEN),
        telegram_chat_id_configured=bool(settings.TELEGRAM_CHAT_ID),
        telegram_chat_id=settings.TELEGRAM_CHAT_ID,
        storage_dir=settings.STORAGE_DIR,
        max_storage_gb=settings.MAX_STORAGE_GB,
        retention_policy=settings.RETENTION_POLICY,
        dry_run=settings.EFFECTIVE_DRY_RUN,
        daily_quota_limit=quota_stats["units_limit"],
        daily_quota_used=quota_stats["units_used"],
        daily_quota_remaining=quota_stats["units_remaining"],
        daily_quota_estimated_end_of_day=quota_stats["projected_end_of_day"],
        ffmpeg_available=ffmpeg_available,
    )

@router.put("", response_model=SettingsOut)
async def update_settings(
    req: SettingsUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    old_webhook_url = settings.WEBHOOK_BASE_URL

    if req.youtube_api_key is not None:
        clean_key = req.youtube_api_key.strip()
        # Only update if changed and not just masked placeholder
        if clean_key and not clean_key.endswith("****"):
            settings.YOUTUBE_API_KEY = clean_key
            _persist_setting(db, "youtube_api_key", clean_key, is_secret=True, description="YouTube Data API Key v3")

    if req.webhook_base_url is not None:
        clean_url = sanitize_and_validate_tunnel_url(req.webhook_base_url)
        settings.WEBHOOK_BASE_URL = clean_url
        _persist_setting(db, "webhook_base_url", clean_url, is_secret=False, description="Public Cloudflare Tunnel URL")
        
        # If webhook URL changed and is valid, auto-re-subscribe all active channels to WebSub
        if clean_url and clean_url != old_webhook_url:
            active_channels = db.query(Channel).filter(Channel.is_active == True).all()
            for ch in active_channels:
                try:
                    await WebSubClient.subscribe(db, ch)
                except Exception:
                    pass

    if req.tiktok_client_key is not None:
        settings.TIKTOK_CLIENT_KEY = req.tiktok_client_key
    if req.tiktok_client_secret is not None:
        settings.TIKTOK_CLIENT_SECRET = req.tiktok_client_secret

    if req.telegram_bot_token is not None:
        clean_token = req.telegram_bot_token.strip()
        if clean_token and not clean_token.endswith("****"):
            settings.TELEGRAM_BOT_TOKEN = clean_token
            _persist_setting(db, "telegram_bot_token", clean_token, is_secret=True,
                             description="Telegram bot token for posting notifications")

    if req.telegram_chat_id is not None:
        clean_chat_id = req.telegram_chat_id.strip()
        settings.TELEGRAM_CHAT_ID = clean_chat_id
        _persist_setting(db, "telegram_chat_id", clean_chat_id, is_secret=False,
                         description="Telegram destination chat ID")

    if req.storage_dir is not None:
        settings.STORAGE_DIR = req.storage_dir
    if req.max_storage_gb is not None:
        settings.MAX_STORAGE_GB = req.max_storage_gb
        _persist_setting(db, "max_storage_gb", str(req.max_storage_gb), description="Max storage limit in GB")
    if req.retention_policy is not None:
        settings.RETENTION_POLICY = req.retention_policy
        _persist_setting(db, "retention_policy", req.retention_policy, description="Video retention policy")
    if req.dry_run is not None:
        settings.DRY_RUN = req.dry_run
        settings.REAL_POSTING_ARMED = not req.dry_run

    return get_settings(current_user=current_user, db=db)

@router.post("/test-telegram")
async def test_telegram_connection(current_user: User = Depends(get_current_user)):
    from backend.services.telegram_notifier import TelegramNotifier
    ok, message = await TelegramNotifier().send_text("YT → TikTok 24/7: kiểm tra kết nối Telegram thành công.")
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return {"success": True, "message": message}

@router.post("/test-tunnel", response_model=TunnelTestOut)
async def test_tunnel_connection(
    req: TunnelTestRequest,
    current_user: User = Depends(get_current_user)
):
    target_url = req.url if req.url else settings.WEBHOOK_BASE_URL
    if not target_url:
        raise HTTPException(
            status_code=400,
            detail="Chưa có URL để kiểm tra. Vui lòng nhập URL Cloudflare Quick Tunnel (ví dụ: https://xxxx.trycloudflare.com)"
        )
    
    clean_url = sanitize_and_validate_tunnel_url(target_url)
    callback_url = f"{clean_url}/api/webhook/websub"
    health_url = f"{clean_url}/healthz"

    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.get(health_url)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except Exception:
                    return TunnelTestOut(
                        success=False,
                        message="LỖI BẢO MẬT: Máy chủ phản hồi HTTP 200 nhưng nội dung không phải JSON từ WebSub Receiver. Không an toàn để sử dụng.",
                        target_url=clean_url,
                        callback_url=callback_url,
                        is_safe_port=False
                    )

                if data.get("service") == "websub_receiver":
                    return TunnelTestOut(
                        success=True,
                        message="Kết nối thành công tuyệt đối! Cổng WebSub (8001) đang hoạt động và có thể nhận thông báo từ Google Hub qua Cloudflare Tunnel.",
                        target_url=clean_url,
                        callback_url=callback_url,
                        is_safe_port=True,
                        details=data
                    )
                elif data.get("service") == "management_api":
                    return TunnelTestOut(
                        success=False,
                        message="CẢNH BÁO BẢO MẬT NGHIÊM TRỌNG: Tunnel đang trỏ nhầm vào cổng quản trị 8000 thay vì cổng WebSub 8001! Hãy chạy lại lệnh: cloudflared tunnel --url http://127.0.0.1:8001",
                        target_url=clean_url,
                        callback_url=callback_url,
                        is_safe_port=False,
                        details=data
                    )
                else:
                    return TunnelTestOut(
                        success=False,
                        message=f"Dịch vụ không hợp lệ ('{data.get('service')}'). Yêu cầu cổng WebSub trả về service=websub_receiver.",
                        target_url=clean_url,
                        callback_url=callback_url,
                        is_safe_port=False,
                        details=data
                    )
            elif resp.status_code == 403:
                return TunnelTestOut(
                    success=False,
                    message="CẢNH BÁO BẢO MẬT: Cổng quản trị 8000 đã chặn truy cập từ Tunnel (HTTP 403). Bạn đang trỏ Tunnel nhầm vào cổng quản trị 8000 thay vì cổng WebSub 8001! Hãy sửa lại lệnh tunnel: cloudflared tunnel --url http://127.0.0.1:8001",
                    target_url=clean_url,
                    callback_url=callback_url,
                    is_safe_port=False
                )
            else:
                return TunnelTestOut(
                    success=False,
                    message=f"Máy chủ phản hồi mã lỗi HTTP {resp.status_code}. Hãy kiểm tra xem Cloudflare Tunnel đã chạy chưa.",
                    target_url=clean_url,
                    callback_url=callback_url,
                    is_safe_port=False
                )
    except httpx.ConnectTimeout:
        return TunnelTestOut(
            success=False,
            message="Kết nối tới URL bị quá thời gian (Timeout). Có thể tunnel chưa chạy hoặc bị chặn bởi tường lửa.",
            target_url=clean_url,
            callback_url=callback_url,
            is_safe_port=False
        )
    except Exception as exc:
        return TunnelTestOut(
            success=False,
            message=f"Không thể kết nối đến URL ({type(exc).__name__}: {str(exc)}). Hãy đảm bảo cloudflared đang chạy trên máy.",
            target_url=clean_url,
            callback_url=callback_url,
            is_safe_port=False
        )

@router.post("/resubscribe-all")
async def resubscribe_all_channels(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if not settings.WEBHOOK_BASE_URL:
        raise HTTPException(400, "Chưa cấu hình URL Cloudflare Tunnel / Webhook Base URL.")
    
    channels = db.query(Channel).filter(Channel.is_active == True).all()
    results = []
    for ch in channels:
        success, msg = await WebSubClient.subscribe(db, ch)
        results.append({
            "channel_id": ch.channel_id,
            "title": ch.title,
            "success": success,
            "message": msg
        })
    return {"total": len(channels), "results": results}

@router.get("/check-update", response_model=UpdateCheckOut)
async def check_for_updates(current_user: User = Depends(get_current_user)):
    info = await AppUpdater.check_update()
    return UpdateCheckOut(**info)

@router.post("/apply-update")
async def apply_update(
    req: UpdateApplyRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user)
):
    result = await AppUpdater.download_and_stage_update(
        target_version=req.target_version,
        background_tasks=background_tasks,
    )
    return result
