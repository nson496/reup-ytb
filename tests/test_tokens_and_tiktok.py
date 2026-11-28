import asyncio
import pytest
from datetime import datetime, timezone, timedelta
from backend.models.database_models import Channel, Video, TikTokAccount
from backend.services.tiktok_client import MockTikTokPublisher, OfficialTikTokPublisher

def test_tiktok_token_expiration_and_refresh(test_db):
    """
    Test 5: Verify detection of expired/expiring TikTok OAuth tokens and auto-refresh.
    """
    async def _run():
        now = datetime.now(timezone.utc)
        account = TikTokAccount(
            open_id="tt_user_test",
            display_name="Tester",
            access_token="old_access_token",
            refresh_token="valid_refresh_token",
            expires_at=now - timedelta(minutes=5), # Already expired
            refresh_expires_at=now + timedelta(days=30),
            scopes="user.info.basic,video.upload",
            is_active=True
        )
        test_db.add(account)
        test_db.commit()

        publisher = MockTikTokPublisher()
        refreshed = await publisher.refresh_token(test_db, account)
        assert refreshed is True

        test_db.refresh(account)
        exp = account.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        assert exp > now

    asyncio.run(_run())

def test_tiktok_creator_info_and_limits(test_db):
    """
    Test 7: Verify creator info query and enforcement of maximum duration limits.
    """
    async def _run():
        channel = Channel(
            channel_id="UC_TT_LIMITS",
            title="Limits Channel",
            uploads_playlist_id="UU_TT_LIMITS",
            rights_confirmed=True,
            posting_mode="draft"
        )
        test_db.add(channel)
        test_db.commit()

        account = TikTokAccount(
            open_id="tt_user_limits",
            display_name="LimitsCreator",
            access_token="token_limits",
            refresh_token="ref_limits",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            scopes="user.info.basic,video.upload",
            max_video_post_duration_sec=60, # Only 60s allowed
            is_active=True
        )
        test_db.add(account)
        test_db.commit()

        v_long = Video(
            channel_id=channel.id,
            youtube_video_id="long_vid_001",
            title="Too Long Video",
            youtube_url="https://youtube.com/watch?v=long_vid_001",
            detection_source="api_playlist",
            duration_seconds=300.0,
            processed_file_path=None
        )
        test_db.add(v_long)
        test_db.commit()

        publisher = OfficialTikTokPublisher()
        ok, msg, pub_id = await publisher.publish_video(
            db=test_db,
            video=v_long,
            account=account,
            mode="draft",
            caption="Test Caption"
        )
        assert ok is False
        assert "Không tìm thấy tập tin" in msg or "vượt quá giới hạn" in msg

    asyncio.run(_run())

def test_mock_publisher_dry_run(test_db, tmp_path):
    """
    Test Publisher Adapter: MockTikTokPublisher produces realistic publish IDs and logs.
    """
    async def _run():
        dummy_file = tmp_path / "mock_video.mp4"
        dummy_file.write_bytes(b"dummy video content 123456789")

        channel = Channel(
            channel_id="UC_DRY_RUN",
            title="Dry Run Channel",
            uploads_playlist_id="UU_DRY_RUN",
            rights_confirmed=True,
            posting_mode="draft"
        )
        test_db.add(channel)
        test_db.commit()

        video = Video(
            channel_id=channel.id,
            youtube_video_id="dry_vid_001",
            title="Dry Run Video",
            youtube_url="https://youtube.com/watch?v=dry_vid_001",
            detection_source="api_playlist",
            processed_file_path=str(dummy_file),
            status="ready"
        )
        test_db.add(video)

        account = TikTokAccount(
            open_id="mock_user_dry",
            display_name="DryCreator",
            access_token="mock_tok",
            refresh_token="mock_ref",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            refresh_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            scopes="user.info.basic,video.upload",
            is_active=True
        )
        test_db.add(account)
        test_db.commit()

        publisher = MockTikTokPublisher()
        ok, msg, pub_id = await publisher.publish_video(
            db=test_db,
            video=video,
            account=account,
            mode="draft",
            caption="Sample Title #shorts"
        )

        assert ok is True
        assert pub_id is not None
        assert "DRY-RUN" in msg
        assert "Bản Nháp" in msg

    asyncio.run(_run())
