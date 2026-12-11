import os
import sys
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
ENV_PATH = BASE_DIR / ".env"
if ENV_PATH.exists():
    load_dotenv(ENV_PATH)

class Settings:
    APP_NAME: str = "YouTube to TikTok 24/7 Monitor & Publisher"
    APP_VERSION: str = "1.1.6"
    ENV: str = os.getenv("ENV", "production")
    DEBUG: bool = os.getenv("DEBUG", "false").lower() == "true"
    
    # Dual-Port Network Configuration
    # Local management server binds strictly to 127.0.0.1 (loopback)
    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = int(os.getenv("PORT", "8000"))
    
    # WebSub callback server binds to 127.0.0.1:8001 by default for Cloudflare Tunnel
    WEBSUB_HOST: str = os.getenv("WEBSUB_HOST", "127.0.0.1")
    WEBSUB_PORT: int = int(os.getenv("WEBSUB_PORT", "8001"))
    
    # GitHub Repository for In-App Updates
    GITHUB_REPO_OWNER: str = os.getenv("GITHUB_REPO_OWNER", "nson496")
    GITHUB_REPO_NAME: str = os.getenv("GITHUB_REPO_NAME", "reup-ytb")
    
    # Security & Auth
    SECRET_KEY: str = os.getenv("SECRET_KEY", "yt2tiktok-super-secret-key-change-in-production-2026")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days
    ADMIN_USERNAME: str = os.getenv("ADMIN_USERNAME", "admin")
    DEFAULT_ADMIN_PASSWORD: str = os.getenv("DEFAULT_ADMIN_PASSWORD", "admin123")
    
    # Database & Storage
    DATABASE_URL: str = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'data' / 'app.db'}")
    STORAGE_DIR: str = os.getenv("STORAGE_DIR", str(BASE_DIR / "data" / "storage"))
    MAX_STORAGE_GB: float = float(os.getenv("MAX_STORAGE_GB", "50.0"))
    # Policies: 'keep_all', 'delete_raw_keep_processed', 'delete_all_after_post'
    RETENTION_POLICY: str = os.getenv("RETENTION_POLICY", "delete_raw_keep_processed")
    
    # Mode
    DRY_RUN: bool = os.getenv("DRY_RUN", "true").lower() == "true"
    # Real posting must be explicitly armed from the authenticated settings UI
    # after every backend restart, even if an old .env contains DRY_RUN=false.
    REAL_POSTING_ARMED: bool = False

    @property
    def EFFECTIVE_DRY_RUN(self) -> bool:
        return self.DRY_RUN or not self.REAL_POSTING_ARMED
    
    # YouTube API & WebSub
    YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "")
    DAILY_QUOTA_LIMIT: int = int(os.getenv("DAILY_QUOTA_LIMIT", "10000"))
    WEBHOOK_BASE_URL: str = os.getenv("WEBHOOK_BASE_URL", "")  # e.g. https://xxxx.trycloudflare.com
    WEBHOOK_SECRET: str = os.getenv("WEBHOOK_SECRET", "websub-secret-token-key-2026")
    GENLOGIN_BASE_URL: str = os.getenv("GENLOGIN_BASE_URL", "http://127.0.0.1:55550")
    GENLOGIN_API_TOKEN: str = os.getenv("GENLOGIN_API_TOKEN", "")
    GENLOGIN_MAX_CONCURRENT: int = int(os.getenv("GENLOGIN_MAX_CONCURRENT", "1"))
    DEFAULT_POLLING_INTERVAL: int = int(os.getenv("DEFAULT_POLLING_INTERVAL", "900"))  # minimum backfill seconds
    
    # TikTok API
    TIKTOK_CLIENT_KEY: str = os.getenv("TIKTOK_CLIENT_KEY", "")
    TIKTOK_CLIENT_SECRET: str = os.getenv("TIKTOK_CLIENT_SECRET", "")
    TIKTOK_REDIRECT_URI: str = os.getenv("TIKTOK_REDIRECT_URI", "http://localhost:8000/api/tiktok/oauth/callback")
    TIKTOK_POSTING_MODE_DEFAULT: str = os.getenv("TIKTOK_POSTING_MODE_DEFAULT", "draft")
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")
    
    # Executable paths
    PYTHON_EXE: str = sys.executable
    FFMPEG_EXE: str = os.getenv("FFMPEG_EXE", "ffmpeg")

settings = Settings()

def load_persisted_settings(db) -> None:
    """Load settings stored in SQLite system_settings table, overriding defaults."""
    try:
        from backend.models.database_models import SystemSetting
        items = db.query(SystemSetting).all()
        for item in items:
            if item.key == "youtube_api_key" and item.value is not None:
                settings.YOUTUBE_API_KEY = item.value.strip()
            elif item.key == "webhook_base_url" and item.value is not None:
                settings.WEBHOOK_BASE_URL = item.value.strip().rstrip("/")
            elif item.key == "retention_policy" and item.value is not None:
                settings.RETENTION_POLICY = item.value.strip()
            elif item.key == "max_storage_gb" and item.value is not None:
                try:
                    settings.MAX_STORAGE_GB = float(item.value)
                except ValueError:
                    pass
            elif item.key == "telegram_bot_token" and item.value is not None:
                settings.TELEGRAM_BOT_TOKEN = item.value.strip()
            elif item.key == "telegram_chat_id" and item.value is not None:
                settings.TELEGRAM_CHAT_ID = item.value.strip()
    except Exception:
        pass

# Ensure directories exist
os.makedirs(settings.STORAGE_DIR, exist_ok=True)
os.makedirs(BASE_DIR / "data" / "backups", exist_ok=True)
os.makedirs(BASE_DIR / "data" / "updates", exist_ok=True)
db_path = settings.DATABASE_URL.replace("sqlite:///", "")
if db_path.endswith(".db"):
    os.makedirs(Path(db_path).parent, exist_ok=True)
