import os
import asyncio
import pytest
from datetime import datetime, timezone, timedelta
from backend.models.database_models import Channel, Video, VideoLog, TikTokAccount, GenLoginProfile, ChannelProfileLink, VideoDelivery
from backend.services.youtube_detector import YouTubeDetector
from backend.services.queue_worker import QueueWorker

def test_full_pipeline_dry_run(test_db, tmp_path, monkeypatch):
    """
    End-to-end verification of the full pipeline:
    Detection -> Queue -> Download -> FFmpeg Process -> TikTok Post (Mock) -> Audit Logs.
    """
    async def _run():
        monkeypatch.setattr("backend.core.config.settings.DRY_RUN", True)
        # 1. Setup Channel
        channel = Channel(
            channel_id="UC_E2E_TEST_001",
            title="E2E Channel",
            uploads_playlist_id="UU_E2E_TEST_001",
            rights_confirmed=True,
            polling_interval=15,
            posting_mode="draft",
            video_processing_mode="original",
            caption_template="{title} #testshorts",
            is_active=True
        )
        test_db.add(channel)
        test_db.commit()

        # 2. Setup mock TikTok Account
        account = TikTokAccount(
            open_id="e2e_tt_user",
            display_name="E2ECreator",
            access_token="mock_access",
            refresh_token="mock_refresh",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            scopes="user.info.basic,video.upload,video.publish",
            is_active=True
        )
        test_db.add(account)
        test_db.commit()
        profile = GenLoginProfile(profile_id="e2e-profile")
        test_db.add(profile)
        test_db.commit()
        test_db.add(ChannelProfileLink(channel_id=channel.id, profile_id=profile.id))
        test_db.commit()

        # 3. Detect video
        now = datetime.now(timezone.utc)
        video = YouTubeDetector.process_detected_video(
            db=test_db,
            channel=channel,
            video_id="e2e_vid_123",
            title="Test E2E Video Title",
            description="Test Desc",
            published_at=now,
            source="websub"
        )

        assert video is not None
        assert video.status == "queued"

        # 4. Create dummy media file to simulate downloaded and processed media
        dummy_media = tmp_path / "simulated_video.mp4"
        dummy_media.write_bytes(b"Simulated MP4 content bytes 1234567890" * 100)

        # Mock VideoDownloader.download and VideoProcessor.process_video
        def mock_download(db, v):
            v.raw_file_path = str(dummy_media)
            v.raw_file_size = os.path.getsize(str(dummy_media))
            v.status = "downloaded"
            db.add(VideoLog(video_id=v.id, step="download", status="success", message="Mock download ok", created_at=datetime.now(timezone.utc)))
            db.commit()
            return True, "Download ok"

        def mock_process(db, v):
            v.processed_file_path = str(dummy_media)
            v.processed_file_size = os.path.getsize(str(dummy_media))
            v.duration_seconds = 45.0
            v.width = 1080
            v.height = 1920
            v.status = "ready"
            db.add(VideoLog(video_id=v.id, step="process", status="success", message="Mock FFmpeg 9:16 ok", created_at=datetime.now(timezone.utc)))
            db.commit()
            return True, "Process ok"

        monkeypatch.setattr("backend.services.queue_worker.VideoDownloader.download", mock_download)
        monkeypatch.setattr("backend.services.queue_worker.VideoProcessor.process_video", mock_process)
        monkeypatch.setattr("backend.services.queue_worker.VideoProcessor.probe_short_format", lambda *_: True)

        # 5. Run queue worker on this single video passing test_db directly
        worker = QueueWorker()
        await worker.process_single_video(video.id, db=test_db)

        # 6. Verify final state
        test_db.refresh(video)
        assert video.status == "dry_run"
        assert test_db.query(VideoDelivery).filter_by(video_id=video.id, status="dry_run").count() == 1

        # Verify caption generation
        expected_caption = worker.generate_caption(video, channel)
        assert "Test E2E Video Title" in expected_caption
        assert "#testshorts" in expected_caption

        # Dry-Run records discovery and processing but makes no upload attempt.
        logs = test_db.query(VideoLog).filter(VideoLog.video_id == video.id).order_by(VideoLog.created_at.asc()).all()
        steps = [l.step for l in logs]
        assert "detected" in steps
        assert "download" in steps
        assert "process" in steps
        assert "upload" not in steps

    asyncio.run(_run())
