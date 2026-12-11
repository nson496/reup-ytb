from datetime import datetime
from typing import Optional, List, Any
from pydantic import BaseModel, Field, ConfigDict, field_validator

VALID_DOWNLOAD_MODES = {"direct_only", "ffmpeg_merge_if_needed"}

# Auth schemas
class LoginRequest(BaseModel):
    username: str
    password: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str

class UserOut(BaseModel):
    id: int
    username: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

# Channel schemas
class ChannelResolveRequest(BaseModel):
    url_or_handle: str

class ChannelResolveResponse(BaseModel):
    channel_id: str
    handle: Optional[str] = None
    title: str
    description: Optional[str] = None
    thumbnail_url: Optional[str] = None
    custom_url: Optional[str] = None
    uploads_playlist_id: str
    subscriber_count: Optional[int] = None
    video_count: Optional[int] = None

class ChannelCreate(BaseModel):
    channel_id: str
    handle: Optional[str] = None
    title: str
    description: Optional[str] = None
    thumbnail_url: Optional[str] = None
    custom_url: Optional[str] = None
    uploads_playlist_id: str
    rights_confirmed: bool = Field(..., description="User confirms they own or have permission to distribute content")
    polling_interval: int = 900
    posting_mode: str = "draft"
    download_mode: str = "direct_only"
    video_processing_mode: str = "original"
    clip_start_seconds: float = 0.0
    clip_duration_seconds: float = 60.0
    caption_template: str = "{title}"
    fast_path_enabled: bool = True

    @field_validator("download_mode")
    @classmethod
    def validate_download_mode(cls, v: str) -> str:
        if v not in VALID_DOWNLOAD_MODES:
            raise ValueError("Chế độ tải không hợp lệ; chỉ chấp nhận 'direct_only' hoặc 'ffmpeg_merge_if_needed'.")
        return v

class ChannelUpdate(BaseModel):
    is_active: Optional[bool] = None
    polling_interval: Optional[int] = None
    posting_mode: Optional[str] = None
    download_mode: Optional[str] = None
    video_processing_mode: Optional[str] = None
    clip_start_seconds: Optional[float] = None
    clip_duration_seconds: Optional[float] = None
    caption_template: Optional[str] = None
    rights_confirmed: Optional[bool] = None
    fast_path_enabled: Optional[bool] = None

    @field_validator("download_mode")
    @classmethod
    def validate_download_mode(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in VALID_DOWNLOAD_MODES:
            raise ValueError("Chế độ tải không hợp lệ; chỉ chấp nhận 'direct_only' hoặc 'ffmpeg_merge_if_needed'.")
        return v

class ChannelOut(BaseModel):
    id: int
    channel_id: str
    handle: Optional[str]
    title: str
    description: Optional[str]
    thumbnail_url: Optional[str]
    custom_url: Optional[str]
    uploads_playlist_id: str
    is_active: bool
    rights_confirmed: bool
    rights_confirmed_at: Optional[datetime]
    polling_interval: int
    last_polled_at: Optional[datetime]
    last_detected_at: Optional[datetime]
    webhook_status: str
    webhook_lease_expires_at: Optional[datetime]
    webhook_last_ping_at: Optional[datetime]
    api_status: str
    api_error_message: Optional[str]
    feed_status: str
    posting_mode: str
    download_mode: str = "direct_only"
    video_processing_mode: str
    clip_start_seconds: float
    clip_duration_seconds: float
    caption_template: str
    fast_path_enabled: bool = True
    genlogin_profiles: List[dict] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    video_count: Optional[int] = 0
    model_config = ConfigDict(from_attributes=True)

# Video Log schemas
class VideoLogOut(BaseModel):
    id: int
    step: str
    status: str
    message: str
    details_json: Optional[str]
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

# Video schemas
class VideoOut(BaseModel):
    id: int
    channel_id: int
    channel_title: Optional[str] = None
    youtube_video_id: str
    title: str
    description: Optional[str]
    youtube_url: str
    thumbnail_url: Optional[str]
    published_at: Optional[datetime]
    detection_source: str
    detected_at: datetime
    status: str
    raw_file_path: Optional[str]
    raw_file_size: Optional[int]
    raw_file_sha256: Optional[str]
    processed_file_path: Optional[str]
    processed_file_size: Optional[int]
    processed_file_sha256: Optional[str]
    duration_seconds: Optional[float]
    width: Optional[int]
    height: Optional[int]
    fps: Optional[float]
    retry_count: int
    max_retries: int
    next_retry_at: Optional[datetime]
    error_message: Optional[str]
    worker_started_at: Optional[datetime] = None
    yt_dlp_started_at: Optional[datetime] = None
    yt_dlp_finished_at: Optional[datetime] = None
    deliveries: List[dict] = Field(default_factory=list)
    tiktok_publish_id: Optional[str]
    tiktok_item_id: Optional[str]
    tiktok_share_url: Optional[str]
    tiktok_status_code: Optional[str]
    tiktok_published_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    logs: Optional[List[VideoLogOut]] = []
    model_config = ConfigDict(from_attributes=True)

class VideoManualPostRequest(BaseModel):
    posting_mode: Optional[str] = None # 'draft' or 'direct'
    custom_caption: Optional[str] = None

# Settings schemas
class SettingsOut(BaseModel):
    youtube_api_key_configured: bool
    youtube_api_key_masked: str
    webhook_base_url: str
    websub_port: int = 8001
    websub_callback_url: Optional[str] = None
    app_version: str = "1.0.0"
    github_repo: str = "nson496/reup-ytb"
    tiktok_client_key_configured: bool
    tiktok_client_key_masked: str
    tiktok_redirect_uri: str
    tiktok_connected: bool
    tiktok_account_name: Optional[str]
    telegram_bot_token_configured: bool = False
    telegram_bot_token_masked: str = ""
    telegram_chat_id_configured: bool = False
    telegram_chat_id: str = ""
    storage_dir: str
    max_storage_gb: float
    retention_policy: str
    dry_run: bool
    daily_quota_limit: int
    daily_quota_used: int
    daily_quota_remaining: int
    daily_quota_estimated_end_of_day: int
    ffmpeg_available: bool

class SettingsUpdate(BaseModel):
    youtube_api_key: Optional[str] = None
    webhook_base_url: Optional[str] = None
    tiktok_client_key: Optional[str] = None
    tiktok_client_secret: Optional[str] = None
    storage_dir: Optional[str] = None
    max_storage_gb: Optional[float] = None
    retention_policy: Optional[str] = None
    dry_run: Optional[bool] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None

class TunnelTestRequest(BaseModel):
    url: Optional[str] = None

class TunnelTestOut(BaseModel):
    success: bool
    message: str
    target_url: str
    callback_url: str
    is_safe_port: bool
    details: Optional[dict] = None

class UpdateCheckOut(BaseModel):
    current_version: str
    latest_version: str
    has_update: bool
    release_name: Optional[str] = None
    release_notes: Optional[str] = None
    download_url: Optional[str] = None
    asset_name: Optional[str] = None
    asset_size: Optional[int] = None
    published_at: Optional[str] = None
    sha256: Optional[str] = None
    message: str

class UpdateApplyRequest(BaseModel):
    target_version: Optional[str] = None
    download_url: Optional[str] = None
    expected_sha256: Optional[str] = None

# System Status schemas
class WorkerHealthOut(BaseModel):
    poller_status: str
    queue_worker_status: str
    last_poller_run: Optional[datetime]
    last_worker_run: Optional[datetime]

class SystemStatusOut(BaseModel):
    app_version: str
    env: str
    dry_run: bool
    websub_port: int = 8001
    webhook_base_url: str = ""
    websub_callback_url: Optional[str] = None
    total_channels: int
    active_channels: int
    total_videos: int
    queue_stats: dict
    storage_usage: dict
    quota_stats: dict
    tiktok_status: dict
    workers: WorkerHealthOut
    recent_errors: List[dict]
