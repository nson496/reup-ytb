import pytest
from datetime import datetime, timezone
from backend.models.database_models import Channel, Video, VideoLog
from backend.services.youtube_detector import YouTubeDetector

def test_webhook_and_api_same_video_deduplication(test_db):
    """
    Test 1 & 8: Verify that when both WebSub Webhook and YouTube API report
    the same video ID, only ONE video record is created and zero duplicates occur.
    """
    # Create channel
    channel = Channel(
        channel_id="UC1234567890123456789012",
        title="Test Channel",
        uploads_playlist_id="UU1234567890123456789012",
        rights_confirmed=True,
        is_active=True
    )
    test_db.add(channel)
    test_db.commit()
    test_db.refresh(channel)

    video_id = "test_vid_xyz_999"
    now = datetime.now(timezone.utc)

    # 1. First signal from Webhook
    v1 = YouTubeDetector.process_detected_video(
        db=test_db,
        channel=channel,
        video_id=video_id,
        title="Video Title Original",
        description="Description 1",
        published_at=now,
        source="websub"
    )

    assert v1 is not None
    assert v1.youtube_video_id == video_id
    assert v1.status == "queued"
    assert v1.detection_source == "websub"

    # Count videos in DB
    total_videos = test_db.query(Video).filter(Video.channel_id == channel.id).count()
    assert total_videos == 1

    # 2. Second signal from YouTube Data API for the EXACT same video
    v2 = YouTubeDetector.process_detected_video(
        db=test_db,
        channel=channel,
        video_id=video_id,
        title="Video Title Original",
        description="Description 2",
        published_at=now,
        source="api_playlist"
    )

    # Must return the same video instance without creating a second row
    assert v2.id == v1.id
    total_videos_after = test_db.query(Video).filter(Video.channel_id == channel.id).count()
    assert total_videos_after == 1

    # 3. Third signal: YouTube sends a title edit notification for old video
    v3 = YouTubeDetector.process_detected_video(
        db=test_db,
        channel=channel,
        video_id=video_id,
        title="Video Title EDITED",
        description="Description edited",
        published_at=now,
        source="websub"
    )

    assert v3.id == v1.id
    assert test_db.query(Video).filter(Video.channel_id == channel.id).count() == 1
    # Check that title was updated without resetting status or duplicating
    assert v3.title == "Video Title EDITED"

    # Verify audit logs record the duplicate ping gracefully
    logs = test_db.query(VideoLog).filter(VideoLog.video_id == v1.id).all()
    assert len(logs) >= 2 # Initial detection + duplicate notices
