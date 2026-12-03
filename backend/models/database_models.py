from datetime import datetime, timezone
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Float, 
    Text, ForeignKey, UniqueConstraint, BigInteger, Index
)
from sqlalchemy.orm import relationship
from backend.database import Base

def utc_now():
    return datetime.now(timezone.utc)

class SystemSetting(Base):
    __tablename__ = "system_settings"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=True)
    is_secret = Column(Boolean, default=False)
    description = Column(String(255), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)

class Channel(Base):
    __tablename__ = "channels"

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(String(50), unique=True, nullable=False, index=True)  # UC...
    handle = Column(String(100), nullable=True)                              # @handle
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    thumbnail_url = Column(String(500), nullable=True)
    custom_url = Column(String(255), nullable=True)
    uploads_playlist_id = Column(String(50), nullable=False)                # UU...
    
    is_active = Column(Boolean, default=True)
    rights_confirmed = Column(Boolean, default=False)  # Mandatory user confirmation
    rights_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    
    polling_interval = Column(Integer, default=900)    # Minimum backfill seconds
    last_polled_at = Column(DateTime(timezone=True), nullable=True)
    last_detected_at = Column(DateTime(timezone=True), nullable=True)
    
    # WebSub status: unregistered, active, pending, expired, failed
    webhook_status = Column(String(50), default="unregistered")
    webhook_lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    webhook_secret = Column(String(100), nullable=True)
    webhook_last_ping_at = Column(DateTime(timezone=True), nullable=True)
    
    # API & Feed status
    api_status = Column(String(50), default="ok")      # ok, quota_exceeded, error
    api_error_message = Column(Text, nullable=True)
    feed_status = Column(String(50), default="ok")     # ok, error
    
    # Posting configuration
    posting_mode = Column(String(50), default="draft") # draft, direct
    download_mode = Column(String(40), default="direct_only", nullable=False) # direct_only, ffmpeg_merge_if_needed
    video_processing_mode = Column(String(50), default="original") # original, clip, convert_9_16_crop, convert_9_16_blur
    clip_start_seconds = Column(Float, default=0.0)
    clip_duration_seconds = Column(Float, default=60.0)
    caption_template = Column(String(500), default="{title}")
    # The fast path prefers a combined MP4 stream and avoids processing when compatible.
    fast_path_enabled = Column(Boolean, default=True, nullable=False)
    
    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    videos = relationship("Video", back_populates="channel", cascade="all, delete-orphan")

class Video(Base):
    __tablename__ = "videos"

    id = Column(Integer, primary_key=True, index=True)
    channel_id = Column(Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False)
    youtube_video_id = Column(String(50), nullable=False, index=True)
    
    title = Column(String(500), nullable=False)
    description = Column(Text, nullable=True)
    youtube_url = Column(String(500), nullable=False)
    thumbnail_url = Column(String(500), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    
    # Detection details
    detection_source = Column(String(50), nullable=False) # websub, api_playlist, atom_feed, manual_sweep
    detected_at = Column(DateTime(timezone=True), default=utc_now)
    
    # Pipeline status:
    # detected -> queued -> downloading -> downloaded -> processing -> ready -> uploading -> published / draft / failed / skipped
    status = Column(String(50), default="detected", index=True)
    
    # File storage
    raw_file_path = Column(String(500), nullable=True)
    raw_file_size = Column(BigInteger, nullable=True)
    raw_file_sha256 = Column(String(64), nullable=True)
    
    processed_file_path = Column(String(500), nullable=True)
    processed_file_size = Column(BigInteger, nullable=True)
    processed_file_sha256 = Column(String(64), nullable=True)
    
    # Video properties
    duration_seconds = Column(Float, nullable=True)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    fps = Column(Float, nullable=True)
    
    # Error & Retry handling
    retry_count = Column(Integer, default=0)
    max_retries = Column(Integer, default=5)
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)

    # Wall-clock milestones used to measure real pipeline latency.
    worker_started_at = Column(DateTime(timezone=True), nullable=True)
    yt_dlp_started_at = Column(DateTime(timezone=True), nullable=True)
    yt_dlp_finished_at = Column(DateTime(timezone=True), nullable=True)

    # Database-backed lease prevents two app processes from claiming this video.
    worker_claim_token = Column(String(36), nullable=True, index=True)
    worker_lease_expires_at = Column(DateTime(timezone=True), nullable=True, index=True)
    
    # TikTok post details
    tiktok_publish_id = Column(String(100), nullable=True)
    tiktok_item_id = Column(String(100), nullable=True)
    tiktok_share_url = Column(String(500), nullable=True)
    tiktok_status_code = Column(String(50), nullable=True)
    tiktok_published_at = Column(DateTime(timezone=True), nullable=True)
    
    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    # Unique constraint ensures no video from same channel is ever recorded twice!
    __table_args__ = (
        UniqueConstraint("channel_id", "youtube_video_id", name="uq_channel_video"),
        Index("idx_channel_status", "channel_id", "status"),
    )

    channel = relationship("Channel", back_populates="videos")
    logs = relationship("VideoLog", back_populates="video", cascade="all, delete-orphan", order_by="VideoLog.created_at.desc()")

class VideoLog(Base):
    __tablename__ = "video_logs"

    id = Column(Integer, primary_key=True, index=True)
    video_id = Column(Integer, ForeignKey("videos.id", ondelete="CASCADE"), nullable=False, index=True)
    step = Column(String(50), nullable=False) # detected, download, process, upload, system
    status = Column(String(50), nullable=False) # info, warning, error, success
    message = Column(Text, nullable=False)
    details_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)

    video = relationship("Video", back_populates="logs")

class WebSubEvent(Base):
    """Durable inbox for signed WebSub deliveries; the worker can resume after restart."""
    __tablename__ = "websub_events"
    id = Column(Integer, primary_key=True)
    event_key = Column(String(128), unique=True, nullable=False, index=True)
    channel_id = Column(String(50), nullable=True, index=True)
    video_id = Column(String(50), nullable=True, index=True)
    payload = Column(Text, nullable=False)
    received_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(30), default="pending", nullable=False)
    error = Column(Text, nullable=True)

class GenLoginProfile(Base):
    __tablename__ = "genlogin_profiles"
    id = Column(Integer, primary_key=True)
    profile_id = Column(String(120), unique=True, nullable=False, index=True)
    label = Column(String(150), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)

class ChannelProfileLink(Base):
    __tablename__ = "channel_profile_links"
    id = Column(Integer, primary_key=True)
    channel_id = Column(Integer, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False)
    profile_id = Column(Integer, ForeignKey("genlogin_profiles.id", ondelete="CASCADE"), nullable=False)
    __table_args__ = (UniqueConstraint("channel_id", "profile_id", name="uq_channel_genlogin_profile"),)

class VideoDelivery(Base):
    """Independent, durable delivery state for one YouTube video/profile pair."""
    __tablename__ = "video_deliveries"
    id = Column(Integer, primary_key=True)
    video_id = Column(Integer, ForeignKey("videos.id", ondelete="CASCADE"), nullable=False)
    profile_id = Column(Integer, ForeignKey("genlogin_profiles.id", ondelete="CASCADE"), nullable=False)
    # pending -> preparing_profile -> uploading -> upload_page_open -> composer_empty ->
    # file_selection_pending -> file_picker_opened -> file_selected ->
    # tiktok_processing -> caption_confirmed -> upload_complete -> ready_to_publish -> publish_clicking ->
    # sent_pending_verification -> published / manual_review / failed / skipped
    status = Column(String(40), default="pending", nullable=False, index=True)
    caption = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    attempt_id = Column(String(36), nullable=True, index=True)
    attempt_count = Column(Integer, default=0, nullable=False)
    max_attempts = Column(Integer, default=3, nullable=False)
    attempt_started_at = Column(DateTime(timezone=True), nullable=True)
    attempt_lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    profile_prepared_at = Column(DateTime(timezone=True), nullable=True)
    post_clicked_at = Column(DateTime(timezone=True), nullable=True)
    # Persist before invoking the external click; a timeout after this point is ambiguous.
    publish_intent_at = Column(DateTime(timezone=True), nullable=True)
    file_injected_at = Column(DateTime(timezone=True), nullable=True)
    post_ready_at = Column(DateTime(timezone=True), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    tiktok_video_id = Column(String(40), nullable=True)
    verification_url = Column(String(500), nullable=True)
    verification_attempts = Column(Integer, default=0, nullable=False)
    next_verification_at = Column(DateTime(timezone=True), nullable=True)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
    __table_args__ = (UniqueConstraint("video_id", "profile_id", name="uq_video_profile_delivery"),)

class DailyQuotaTracker(Base):
    __tablename__ = "daily_quota_tracker"

    id = Column(Integer, primary_key=True)
    date_str = Column(String(20), unique=True, nullable=False, index=True) # YYYY-MM-DD
    units_used = Column(Integer, default=0)
    units_limit = Column(Integer, default=10000)
    last_updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

class TikTokAccount(Base):
    __tablename__ = "tiktok_accounts"

    id = Column(Integer, primary_key=True, index=True)
    open_id = Column(String(100), unique=True, nullable=False, index=True)
    union_id = Column(String(100), nullable=True)
    display_name = Column(String(100), nullable=False)
    avatar_url = Column(String(500), nullable=True)
    
    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    refresh_expires_at = Column(DateTime(timezone=True), nullable=False)
    scopes = Column(Text, nullable=False) # comma-separated
    
    is_active = Column(Boolean, default=True)
    
    # Creator info settings cached from TikTok API
    max_video_post_duration_sec = Column(Integer, default=600)
    privacy_level_options = Column(Text, nullable=True) # JSON list e.g. ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]
    comment_disabled = Column(Boolean, default=False)
    duet_disabled = Column(Boolean, default=False)
    stitch_disabled = Column(Boolean, default=False)
    
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
