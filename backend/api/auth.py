from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.security import verify_password, hash_password, create_access_token, decode_access_token
from backend.database import get_db
from backend.models.database_models import User
from backend.models.schemas import LoginRequest, TokenResponse, UserOut

router = APIRouter(prefix="/api/auth", tags=["Auth"])
security = HTTPBearer(auto_error=False)

def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    """
    Local-first security:
    The management API binds strictly to 127.0.0.1 (loopback) and is protected from Internet access
    by the dual-port architecture. No login credentials are required for local UI operations.
    Returns the active local admin user.
    """
    user = db.query(User).filter(User.username == settings.ADMIN_USERNAME).first()
    if not user:
        user = db.query(User).first()
    if not user:
        user = User(
            id=1,
            username=settings.ADMIN_USERNAME,
            password_hash=hash_password(settings.DEFAULT_ADMIN_PASSWORD)
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    return user

@router.post("/login", response_model=TokenResponse)
def login(req: LoginRequest, db: Session = Depends(get_db)):
    """Optional backward-compatible login endpoint."""
    user = db.query(User).filter(User.username == req.username).first()
    if not user and req.username == settings.ADMIN_USERNAME:
        if req.password == settings.DEFAULT_ADMIN_PASSWORD:
            user = User(
                username=settings.ADMIN_USERNAME,
                password_hash=hash_password(settings.DEFAULT_ADMIN_PASSWORD)
            )
            db.add(user)
            db.commit()
            db.refresh(user)

    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tên đăng nhập hoặc mật khẩu không chính xác"
        )

    token = create_access_token(data={"sub": user.username})
    return TokenResponse(access_token=token, username=user.username)

@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)):
    return current_user
