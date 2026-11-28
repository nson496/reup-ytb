import json
import secrets
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
import httpx
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.database import get_db
from backend.api.auth import get_current_user
from backend.models.database_models import TikTokAccount, User
from backend.services.tiktok_client import get_tiktok_publisher

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tiktok", tags=["TikTok OAuth"])

# In-memory CSRF states for OAuth
VALID_OAUTH_STATES = set()

@router.get("/oauth/authorize")
def get_authorization_url(
    current_user: User = Depends(get_current_user)
):
    """
    Generates TikTok OAuth 2.0 authorization URL.
    Scopes: user.info.basic, video.upload, video.publish
    """
    if not settings.TIKTOK_CLIENT_KEY:
        raise HTTPException(
            status_code=400,
            detail="Chưa cấu hình TIKTOK_CLIENT_KEY trong Cài đặt hệ thống."
        )

    state = secrets.token_hex(16)
    VALID_OAUTH_STATES.add(state)

    params = {
        "client_key": settings.TIKTOK_CLIENT_KEY,
        "scope": "user.info.basic,video.upload,video.publish",
        "response_type": "code",
        "redirect_uri": settings.TIKTOK_REDIRECT_URI,
        "state": state
    }
    auth_url = f"https://www.tiktok.com/v2/auth/authorize/?{urlencode(params)}"
    return {"auth_url": auth_url, "state": state}

@router.get("/oauth/callback")
async def oauth_callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    error_description: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    Handles TikTok OAuth redirect callback.
    Exchanges authorization code for access and refresh tokens.
    """
    if error:
        logger.error("TikTok OAuth authorization failed.")
        return RedirectResponse(url="/?tiktok_error=TikTok+authorization+failed")

    if not code:
        return RedirectResponse(url="/?tiktok_error=Missing+authorization+code")

    # Exchange code for access token
    token_url = "https://open.tiktokapis.com/v2/oauth/token/"
    payload = {
        "client_key": settings.TIKTOK_CLIENT_KEY,
        "client_secret": settings.TIKTOK_CLIENT_SECRET,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": settings.TIKTOK_REDIRECT_URI
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(token_url, data=payload, headers=headers)
            if resp.status_code != 200:
                logger.error("TikTok token exchange failed (HTTP %s).", resp.status_code)
                return RedirectResponse(url=f"/?tiktok_error=Token+exchange+failed")

            data = resp.json().get("data", {})
            access_token = data.get("access_token")
            refresh_token = data.get("refresh_token")
            open_id = data.get("open_id")
            scope = data.get("scope", "")
            expires_in = data.get("expires_in", 86400)
            refresh_expires_in = data.get("refresh_expires_in", 31536000)

            if not access_token or not open_id:
                return RedirectResponse(url="/?tiktok_error=Invalid+token+response")

            # Fetch user info: display_name, avatar_url
            user_info_url = "https://open.tiktokapis.com/v2/user/info/?fields=open_id,union_id,avatar_url,display_name"
            user_headers = {"Authorization": f"Bearer {access_token}"}
            user_resp = await client.get(user_info_url, headers=user_headers)
            user_data = user_resp.json().get("data", {}).get("user", {}) if user_resp.status_code == 200 else {}

            display_name = user_data.get("display_name") or f"TikTok User {open_id[:6]}"
            avatar_url = user_data.get("avatar_url")
            union_id = user_data.get("union_id")

            now = datetime.now(timezone.utc)
            expires_at = now + timedelta(seconds=expires_in)
            refresh_expires_at = now + timedelta(seconds=refresh_expires_in)

            # Check if account already exists
            account = db.query(TikTokAccount).filter(TikTokAccount.open_id == open_id).first()
            if not account:
                account = TikTokAccount(
                    open_id=open_id,
                    union_id=union_id,
                    display_name=display_name,
                    avatar_url=avatar_url,
                    access_token=access_token,
                    refresh_token=refresh_token,
                    expires_at=expires_at,
                    refresh_expires_at=refresh_expires_at,
                    scopes=scope,
                    is_active=True
                )
                db.add(account)
            else:
                account.display_name = display_name
                account.avatar_url = avatar_url
                account.access_token = access_token
                account.refresh_token = refresh_token
                account.expires_at = expires_at
                account.refresh_expires_at = refresh_expires_at
                account.scopes = scope
                account.is_active = True

            db.commit()
            db.refresh(account)

            # Fetch creator info
            publisher = get_tiktok_publisher()
            await publisher.fetch_creator_info(db, account)

            logger.info(f"Successfully connected TikTok account: {display_name} ({open_id})")
            return RedirectResponse(url="/?tiktok_connected=true")

    except Exception as e:
        logger.error("TikTok OAuth callback failed (%s).", type(e).__name__)
        return RedirectResponse(url="/?tiktok_error=OAuth+callback+failed")

@router.get("/account")
def get_connected_account(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    account = db.query(TikTokAccount).filter(TikTokAccount.is_active == True).first()
    if not account:
        return {"connected": False, "account": None}

    return {
        "connected": True,
        "account": {
            "display_name": account.display_name,
            "avatar_url": account.avatar_url,
            "open_id": account.open_id,
            "scopes": account.scopes.split(",") if account.scopes else [],
            "expires_at": account.expires_at.isoformat(),
            "max_video_post_duration_sec": account.max_video_post_duration_sec,
            "comment_disabled": account.comment_disabled,
            "duet_disabled": account.duet_disabled,
            "stitch_disabled": account.stitch_disabled,
        }
    }

@router.post("/disconnect")
def disconnect_account(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    account = db.query(TikTokAccount).filter(TikTokAccount.is_active == True).first()
    if account:
        account.is_active = False
        db.commit()
    return {"message": "Đã ngắt kết nối tài khoản TikTok"}
