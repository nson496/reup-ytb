import pytest
from datetime import datetime, timezone
from backend.models.database_models import Channel, Video
from backend.services.downloader import VideoDownloader
from backend.services.processor import VideoProcessor
from backend.core.security import mask_secret

def test_downloader_enforces_rights_confirmed(test_db):
    """
    Test requirement: Video download MUST be blocked if user has not confirmed
    they own or have distribution rights to the channel's content.
    """
    channel = Channel(
        channel_id="UC_UNCONFIRMED",
        title="Unconfirmed Channel",
        uploads_playlist_id="UU_UNCONFIRMED",
        rights_confirmed=False, # NOT CONFIRMED
        is_active=True
    )
    test_db.add(channel)
    test_db.commit()

    video = Video(
        channel_id=channel.id,
        youtube_video_id="unconfirmed_vid",
        title="Unconfirmed Video",
        youtube_url="https://youtube.com/watch?v=unconfirmed_vid",
        detection_source="api_playlist",
        status="queued"
    )
    test_db.add(video)
    test_db.commit()

    ok, msg = VideoDownloader.download(test_db, video)
    assert ok is False
    assert "chưa được người dùng xác nhận sở hữu" in msg
    assert video.status == "failed"

def test_safe_filename_generation():
    """Verify that file path sanitization strips dangerous characters and path traversals."""
    raw_path = VideoDownloader.get_raw_filepath("UC123;rm -rf /", "vid_456..//..")
    assert ";" not in raw_path
    assert ".." not in Path(raw_path).name
    assert raw_path.endswith("_raw.mp4")

def test_mask_secret_protects_credentials():
    """Verify API keys and tokens are securely masked in logs and responses."""
    assert mask_secret("AIzaSyD-1234567890abcdef") == "AIza...cdef"
    assert mask_secret("12345") == "********"
    assert mask_secret("") == ""
    assert mask_secret(None) == ""
from pathlib import Path
