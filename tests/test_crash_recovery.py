import pytest
from backend.models.database_models import Channel, Video, VideoLog
from backend.services.queue_worker import QueueWorker

def test_crash_recovery_resumption(test_db):
    """
    Test 2: Verify worker restart recovery of interrupted jobs without duplication.
    """
    channel = Channel(
        channel_id="UC9876543210987654321098",
        title="Recovery Channel",
        uploads_playlist_id="UU9876543210987654321098",
        rights_confirmed=True,
        is_active=True
    )
    test_db.add(channel)
    test_db.commit()

    # Video 1: Crashed while downloading
    v1 = Video(
        channel_id=channel.id,
        youtube_video_id="crash_vid_1",
        title="Crash Video 1",
        youtube_url="https://youtube.com/watch?v=crash_vid_1",
        detection_source="api_playlist",
        status="downloading" # Mid-download
    )
    # Video 2: Crashed while FFmpeg processing
    v2 = Video(
        channel_id=channel.id,
        youtube_video_id="crash_vid_2",
        title="Crash Video 2",
        youtube_url="https://youtube.com/watch?v=crash_vid_2",
        detection_source="websub",
        status="processing",
        raw_file_path=None # Raw file missing
    )
    # Video 3: Crashed while uploading to TikTok
    v3 = Video(
        channel_id=channel.id,
        youtube_video_id="crash_vid_3",
        title="Crash Video 3",
        youtube_url="https://youtube.com/watch?v=crash_vid_3",
        detection_source="api_playlist",
        status="uploading"
    )

    test_db.add_all([v1, v2, v3])
    test_db.commit()

    worker = QueueWorker()
    # Pass test_db directly
    worker.recover_interrupted_jobs(db=test_db)

    # Verify recovery state
    test_db.refresh(v1)
    test_db.refresh(v2)
    test_db.refresh(v3)

    assert v1.status == "queued"
    assert "Khôi phục sau khi worker khởi động lại" in v1.error_message

    assert v2.status == "queued" # Since raw file was missing, queued to re-download

    assert v3.status == "needs_review" # Ambiguous post is never submitted again automatically

    # Verify logs created
    v1_logs = test_db.query(VideoLog).filter(VideoLog.video_id == v1.id).all()
    assert len(v1_logs) > 0
    assert v1_logs[0].step == "system"
