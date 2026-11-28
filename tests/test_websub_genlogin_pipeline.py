import asyncio
import hashlib
import hmac
from datetime import datetime, timezone, timedelta
import httpx
import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import webhook
from backend.core.config import settings
from backend.models.database_models import (
    Channel, Video, WebSubEvent, GenLoginProfile, ChannelProfileLink, VideoDelivery,
)
from backend.services.queue_worker import QueueWorker
from backend.services.processor import VideoProcessor
from backend.services.downloader import VideoDownloader
from backend.services.tiktok_verifier import TikTokPostVerifier, tiktok_verification_worker
from backend.services.genlogin_client import GenLoginClient
from backend.services.youtube_detector import YouTubeDetector
from backend.services.youtube_detector import YouTubeDetector
from types import SimpleNamespace

ATOM = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
<entry><yt:videoId>VIDEO123</yt:videoId><yt:channelId>UC_TEST_123</yt:channelId><title>First title</title>
<published>2026-11-25T08:00:00Z</published></entry></feed>""".encode()


@pytest.mark.asyncio
async def test_genlogin_reattaches_running_profile_by_id(monkeypatch):
    class Response:
        status_code = 200
        def json(self):
            return {"data": {"wsEndpoint": "ws://127.0.0.1:9222/devtools/browser/test"}}
        def raise_for_status(self):
            pass
    class NotFound(Response):
        status_code = 404
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def get(self, url):
            if url.endswith(("/backend/profiles/running", "/profiles/running", "/profiles/active")):
                return NotFound()
            assert url.endswith("/backend/profiles/running/profile-42")
            return Response()
    monkeypatch.setattr(GenLoginClient, "_list_profiles_raw", lambda self: asyncio.sleep(0, result=[]))
    monkeypatch.setattr("backend.services.genlogin_client.httpx.AsyncClient", Client)
    assert await GenLoginClient().run_profile("profile-42") == "ws://127.0.0.1:9222/devtools/browser/test"


@pytest.mark.asyncio
async def test_genlogin_start_uses_put_and_empty_json(monkeypatch):
    class Response:
        status_code = 200
        def json(self):
            return {"data": {"wsEndpoint": "ws://127.0.0.1:9222/devtools/browser/test"}}
        def raise_for_status(self):
            pass
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def request(self, method, url, **kwargs):
            assert method == "PUT"
            assert url.endswith("/backend/profiles/profile-42/start")
            assert kwargs == {"json": {}}
            return Response()
    async def no_schema(self):
        return {}
    monkeypatch.setattr(GenLoginClient, "_schema", no_schema)
    monkeypatch.setattr("backend.services.genlogin_client.httpx.AsyncClient", Client)
    result = await GenLoginClient()._request_profile_operation("profile-42", "run")
    assert GenLoginClient._find_ws_endpoint(result).startswith("ws://")


def test_backfill_does_not_queue_older_uploads(test_db):
    channel = Channel(channel_id="UC_BACKFILL_123", title="Backfill", uploads_playlist_id="UU_BACKFILL_123", rights_confirmed=True)
    test_db.add(channel)
    test_db.commit()
    old = YouTubeDetector.process_detected_video(test_db, channel, "OLDVIDEO123", "Old", "", channel.created_at - timedelta(days=1), "manual_sweep")
    assert old is None
    old_websub = YouTubeDetector.process_detected_video(test_db, channel, "OLDWEB12345", "Old edit", "", channel.created_at - timedelta(days=1), "websub")
    assert old_websub is None
    assert test_db.query(Video).count() == 0


@pytest.mark.asyncio
async def test_genlogin_profile_list_accepts_documented_response_without_leaking_fields(monkeypatch):
    class FakeResponse:
        def __init__(self, body, status_code=200):
            self.body, self.status_code = body, status_code
        def json(self):
            return self.body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("mock", request=None, response=None)

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        async def get(self, url):
            if url.endswith("openapi.json"):
                return FakeResponse({"paths": {}})
            if (url.endswith("/backend/profiles") or url.endswith("/backend/profiles/running")
                    or url.endswith("/profiles/running") or url.endswith("/profiles/active")):
                return FakeResponse({}, 404)
            return FakeResponse({"success": True, "data": {"lst_profile": [{
                "id": "local-42", "name": "TikTok main", "status": 1,
                "profile_data": {"cookies": "must not escape"}
            }]}})

    monkeypatch.setattr("backend.services.genlogin_client.httpx.AsyncClient", FakeAsyncClient)
    profiles = await GenLoginClient(base_url="http://127.0.0.1:55550").list_profiles()
    assert profiles == [{"profile_id": "local-42", "label": "TikTok main", "status": 1, "is_running": False}]


@pytest.mark.asyncio
async def test_genlogin_455_running_collection_reuses_ws_endpoint_and_nested_profile_name(monkeypatch):
    calls = []
    endpoint = "ws://127.0.0.1:55550/devtools/browser/mock-endpoint"
    profile_id = "26951297"

    class FakeResponse:
        def __init__(self, body, status_code=200):
            self.body, self.status_code = body, status_code
        def json(self):
            return self.body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("mock", request=None, response=None)

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        async def get(self, url):
            calls.append(("GET", url))
            if url.endswith("openapi.json"):
                return FakeResponse({"paths": {}})
            if url.endswith("/profiles/"):
                return FakeResponse({}, 404)
            if url.endswith("/backend/profiles"):
                return FakeResponse({"success": True, "data": {"items": [{
                    "id": profile_id, "status": 2, "profile_data": {"name": "1", "cookies": "private"}
                }]}})
            if url.endswith("/backend/profiles/running"):
                return FakeResponse({"success": True, "data": {"items": [{"id": profile_id, "wsEndpoint": endpoint}]}})
            if "/running/" in url:
                return FakeResponse({}, 404)
            return FakeResponse({}, 404)
        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return FakeResponse({}, 404)

    monkeypatch.setattr("backend.services.genlogin_client.httpx.AsyncClient", FakeAsyncClient)
    client = GenLoginClient(base_url="http://127.0.0.1:55550")
    profiles = await client.list_profiles()
    assert profiles == [{"profile_id": profile_id, "label": "1", "status": 2, "is_running": True}]
    assert await client.run_profile(profile_id) == endpoint
    assert not any(method in {"PUT", "POST"} for method, *_ in calls)


def test_upload_published_before_channel_added_is_not_queued(test_db, monkeypatch):
    added_at = datetime.now(timezone.utc)
    channel = Channel(channel_id="UC_OLDTEST", title="Old video test", uploads_playlist_id="UU_OLDTEST",
        rights_confirmed=True, created_at=added_at)
    test_db.add(channel)
    test_db.commit()
    wakes = []
    monkeypatch.setattr("backend.services.queue_worker.queue_worker.wake", lambda: wakes.append(True))
    result = YouTubeDetector.process_detected_video(test_db, channel, "OLDVID123", "Old upload", "",
        added_at - timedelta(days=1), "manual_sweep")
    assert result is None
    assert test_db.query(Video).filter_by(channel_id=channel.id, youtube_video_id="OLDVID123").count() == 0
    assert wakes == []

def test_real_posting_is_disarmed_after_restart(monkeypatch):
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", False)
    assert settings.EFFECTIVE_DRY_RUN is True
    settings.REAL_POSTING_ARMED = True
    assert settings.EFFECTIVE_DRY_RUN is False

def test_shorts_filter_requires_short_duration_and_square_or_vertical():
    assert VideoProcessor.is_short_format(30, 720, 1280)
    assert VideoProcessor.is_short_format(180, 1080, 1080)
    assert not VideoProcessor.is_short_format(181, 720, 1280)
    assert not VideoProcessor.is_short_format(30, 1920, 1080)
    assert not VideoProcessor.is_short_format(2, 720, 1280)

def test_websub_persists_signed_delivery_and_deduplicates(test_db, monkeypatch):
    monkeypatch.setattr(webhook, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "")
    channel = Channel(channel_id="UC_TEST_123", title="Test", uploads_playlist_id="UU_TEST_123",
        rights_confirmed=True, webhook_secret="test-secret", webhook_status="active",
        created_at=datetime(2026, 11, 24, tzinfo=timezone.utc))
    test_db.add(channel)
    test_db.commit()
    signature = "sha1=" + hmac.new(b"test-secret", ATOM, hashlib.sha1).hexdigest()
    app = FastAPI()
    app.include_router(webhook.router)
    with TestClient(app) as client:
        assert client.post("/api/webhook/websub", content=ATOM, headers={"X-Hub-Signature": signature}).status_code == 204
        assert client.post("/api/webhook/websub", content=ATOM, headers={"X-Hub-Signature": signature}).status_code == 204
    assert test_db.query(WebSubEvent).count() == 1
    webhook.process_pending_websub_events()
    assert test_db.query(WebSubEvent).filter_by(status="processed").count() == 1
    assert test_db.query(Video).filter_by(youtube_video_id="VIDEO123").count() == 1


def test_websub_title_edit_is_idempotent_and_skips_videos_list(test_db, monkeypatch):
    monkeypatch.setattr(webhook, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "configured-test-key")
    wakes = []
    monkeypatch.setattr("backend.services.queue_worker.queue_worker.wake", lambda: wakes.append(True))
    def forbidden_videos_list(*args, **kwargs):
        raise AssertionError("WebSub must not make a YouTube videos.list request")
    monkeypatch.setattr(httpx, "get", forbidden_videos_list)
    channel = Channel(channel_id="UC_TEST_123", title="Test", uploads_playlist_id="UU_TEST_123",
        rights_confirmed=True, webhook_secret="test-secret", webhook_status="active",
        created_at=datetime(2026, 11, 24, tzinfo=timezone.utc))
    test_db.add(channel)
    test_db.commit()
    app = FastAPI()
    app.include_router(webhook.router)
    with TestClient(app) as client:
        for title in ("First title", "Edited title"):
            body = ATOM.replace(b"First title", title.encode())
            signature = "sha1=" + hmac.new(b"test-secret", body, hashlib.sha1).hexdigest()
            response = client.post("/api/webhook/websub", content=body,
                headers={"X-Hub-Signature": signature})
            assert response.status_code == 204
    assert test_db.query(WebSubEvent).filter_by(status="processed").count() == 2
    videos = test_db.query(Video).filter_by(youtube_video_id="VIDEO123").all()
    assert len(videos) == 1
    assert videos[0].title == "Edited title"
    assert videos[0].status == "queued"
    assert wakes

def test_one_video_fans_out_to_profiles_and_dry_run_never_opens_browser(test_db, monkeypatch, tmp_path):
    channel = Channel(channel_id="UC_FANOUT", title="Fanout", uploads_playlist_id="UU_FANOUT",
        rights_confirmed=True, caption_template="{title} #{video_id}")
    test_db.add(channel)
    test_db.commit()
    video_file = tmp_path / "ready.mp4"
    video_file.write_bytes(b"mock video")
    video = Video(channel_id=channel.id, youtube_video_id="V1", title="Short", youtube_url="https://youtu.be/V1",
        detection_source="websub", status="ready", processed_file_path=str(video_file))
    profiles = [GenLoginProfile(profile_id="profile-a"), GenLoginProfile(profile_id="profile-b")]
    test_db.add_all([video, *profiles])
    test_db.commit()
    for profile in profiles:
        test_db.add(ChannelProfileLink(channel_id=channel.id, profile_id=profile.id))
    test_db.commit()

    async def fail_if_opened(*args, **kwargs):
        raise AssertionError("GenLogin must not open during Dry-Run")
    monkeypatch.setattr("backend.services.queue_worker.GenLoginClient.upload_to_tiktok", fail_if_opened)
    monkeypatch.setattr(settings, "DRY_RUN", True)
    asyncio.run(QueueWorker().distribute_ready_video(test_db, video, channel))
    asyncio.run(QueueWorker().distribute_ready_video(test_db, video, channel))
    assert test_db.query(VideoDelivery).filter_by(video_id=video.id, status="dry_run").count() == 2
    assert video.status == "dry_run"


def test_one_ready_file_is_sent_once_to_each_linked_profile(test_db, monkeypatch, tmp_path):
    channel = Channel(channel_id="UC_MULTI", title="Multi", uploads_playlist_id="UU_MULTI", rights_confirmed=True)
    test_db.add(channel)
    test_db.commit()
    file_path = tmp_path / "one-file.mp4"
    file_path.write_bytes(b"mock video")
    video = Video(channel_id=channel.id, youtube_video_id="MULTI123", title="Multi", youtube_url="https://youtu.be/MULTI123",
        detection_source="websub", status="ready", processed_file_path=str(file_path))
    profiles = [GenLoginProfile(profile_id="multi-a"), GenLoginProfile(profile_id="multi-b")]
    test_db.add_all([video, *profiles])
    test_db.commit()
    test_db.add_all([ChannelProfileLink(channel_id=channel.id, profile_id=p.id) for p in profiles])
    test_db.commit()
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    uploads = []
    async def fake_upload(self, profile_id, file_path, caption, on_post_clicked=None,
                          on_file_injected=None, on_post_ready=None):
        uploads.append(profile_id)
        now = datetime.now(timezone.utc)
        if on_file_injected:
            on_file_injected(now)
        if on_post_ready:
            on_post_ready(now)
        if on_post_clicked:
            on_post_clicked(now)
        return {"status": "sent_pending_verification", "message": "awaiting verification", "clicked_at": now}
    monkeypatch.setattr("backend.services.queue_worker.GenLoginClient.upload_to_tiktok", fake_upload)
    worker = QueueWorker()
    async def distribute_twice():
        await worker.distribute_ready_video(test_db, video, channel)
        await worker.distribute_ready_video(test_db, video, channel)
    asyncio.run(distribute_twice())
    assert sorted(uploads) == ["multi-a", "multi-b"]
    assert test_db.query(VideoDelivery).filter_by(video_id=video.id, status="sent_pending_verification").count() == 2
    assert video.status == "sent_pending_verification"


@pytest.mark.asyncio
async def test_queue_downloads_once_then_fans_out_after_metadata(test_db, monkeypatch, tmp_path):
    channel = Channel(channel_id="UC_ONCEDL", title="One download", uploads_playlist_id="UU_ONCEDL",
        rights_confirmed=True, video_processing_mode="original")
    test_db.add(channel)
    test_db.commit()
    profiles = [GenLoginProfile(profile_id="once-a"), GenLoginProfile(profile_id="once-b")]
    video = Video(channel_id=channel.id, youtube_video_id="ONCEDL1", title="Atom title",
        youtube_url="https://youtu.be/ONCEDL1", detection_source="websub", status="queued")
    test_db.add_all([video, *profiles])
    test_db.commit()
    test_db.add_all([ChannelProfileLink(channel_id=channel.id, profile_id=p.id) for p in profiles])
    test_db.commit()
    ready_file = tmp_path / "ready.mp4"
    ready_file.write_bytes(b"video data")
    downloads = []
    def fake_download(db, target_video):
        downloads.append(target_video.id)
        target_video.status = "downloaded"
        target_video.raw_file_path = str(ready_file)
        target_video.duration_seconds = 30
        target_video.width, target_video.height = 720, 1280
        target_video.title = "yt-dlp title"
        db.commit()
        return True, "downloaded"
    def fake_process(db, target_video):
        target_video.processed_file_path = str(ready_file)
        target_video.status = "ready"
        db.commit()
        return True, "ready"
    async def fake_upload(self, profile_id, file_path, caption, **kwargs):
        return {"status": "sent_pending_verification", "message": "awaiting verification",
            "clicked_at": datetime.now(timezone.utc)}
    monkeypatch.setattr(VideoDownloader, "download", staticmethod(fake_download))
    monkeypatch.setattr(VideoProcessor, "process_video", staticmethod(fake_process))
    monkeypatch.setattr("backend.services.queue_worker.GenLoginClient.upload_to_tiktok", fake_upload)
    monkeypatch.setattr(settings, "DRY_RUN", True)
    worker = QueueWorker()
    await worker.process_single_video(video.id, db=test_db)
    assert downloads == [video.id]
    assert test_db.query(VideoDelivery).filter_by(video_id=video.id).count() == 2
    assert video.title == "yt-dlp title"

def test_crash_before_or_after_post_click_never_retries_ambiguous_delivery(test_db):
    channel = Channel(channel_id="UC_CRASH", title="Crash", uploads_playlist_id="UU_CRASH", rights_confirmed=True)
    test_db.add(channel)
    test_db.commit()
    profile = GenLoginProfile(profile_id="crash-profile")
    video = Video(channel_id=channel.id, youtube_video_id="CRASH1", title="Crash", youtube_url="https://youtu.be/CRASH1",
        detection_source="websub", status="ready")
    test_db.add_all([profile, video])
    test_db.commit()
    before_click = VideoDelivery(video_id=video.id, profile_id=profile.id, status="uploading")
    after_click = VideoDelivery(video_id=video.id, profile_id=profile.id + 1, status="uploading", post_clicked_at=datetime.now(timezone.utc))
    # Create a second real profile so both sides of the click boundary are covered.
    profile2 = GenLoginProfile(profile_id="crash-profile-2")
    test_db.add(profile2)
    test_db.commit()
    after_click.profile_id = profile2.id
    test_db.add_all([before_click, after_click])
    test_db.commit()
    QueueWorker().recover_interrupted_jobs(db=test_db)
    assert test_db.query(VideoDelivery).filter_by(video_id=video.id, status="needs_review").count() == 1
    assert test_db.query(VideoDelivery).filter_by(video_id=video.id, status="sent_pending_verification").count() == 1
    assert video.status == "needs_review"


def test_restart_after_post_click_does_not_submit_again(test_db, monkeypatch):
    channel = Channel(channel_id="UC_NORETRY", title="No retry", uploads_playlist_id="UU_NORETRY", rights_confirmed=True)
    profile = GenLoginProfile(profile_id="no-retry-profile")
    video = Video(channel_id=1, youtube_video_id="NORETRY1", title="No retry", youtube_url="https://youtu.be/NORETRY1",
        detection_source="websub", status="ready")
    test_db.add(channel)
    test_db.commit()
    video.channel_id = channel.id
    test_db.add_all([profile, video])
    test_db.commit()
    delivery = VideoDelivery(video_id=video.id, profile_id=profile.id, status="uploading",
        post_clicked_at=datetime.now(timezone.utc))
    test_db.add(delivery)
    test_db.commit()
    worker = QueueWorker()
    worker.recover_interrupted_jobs(db=test_db)
    assert delivery.status == "sent_pending_verification"
    async def forbidden_upload(*args, **kwargs):
        raise AssertionError("A delivery after Post must never be submitted again")
    monkeypatch.setattr("backend.services.queue_worker.GenLoginClient.upload_to_tiktok", forbidden_upload)
    asyncio.run(worker.process_single_video(video.id, db=test_db))
    assert delivery.status == "sent_pending_verification"

def test_compatible_original_mp4_skips_ffmpeg(test_db, tmp_path, monkeypatch):
    channel = Channel(channel_id="UC_COPY", title="Copy", uploads_playlist_id="UU_COPY",
        rights_confirmed=True, video_processing_mode="original")
    test_db.add(channel)
    test_db.commit()
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"x" * 2048)
    monkeypatch.setattr(VideoProcessor, "probe_media", lambda _: (True, {
        "format": {"format_name": "mov,mp4,m4a", "duration": "30", "size": str(raw.stat().st_size)},
        "streams": [{"codec_type": "video", "codec_name": "h264", "width": 720, "height": 1280},
                    {"codec_type": "audio", "codec_name": "aac"}]
    }, ""))
    def forbidden_ffmpeg(*args, **kwargs):
        raise AssertionError("FFmpeg must not run for a compatible original file")
    monkeypatch.setattr("backend.services.processor.subprocess.run", forbidden_ffmpeg)
    monkeypatch.setattr(VideoDownloader, "calculate_sha256", staticmethod(forbidden_ffmpeg))
    monkeypatch.setattr("backend.services.processor.StorageManager.apply_retention", lambda *_args, **_kwargs: None)
    video = Video(channel_id=channel.id, youtube_video_id="COPY1", title="Copy", youtube_url="https://youtu.be/COPY1",
        detection_source="websub", raw_file_path=str(raw), status="downloaded")
    test_db.add(video)
    test_db.commit()
    ok, _ = VideoProcessor.process_video(test_db, video)
    assert ok is True
    assert video.status == "ready"
    assert video.processed_file_path == str(raw)
    assert video.processed_file_sha256 is None
    assert raw.read_bytes() == b"x" * 2048

def test_downloader_prefers_combined_h264_aac_without_shell(test_db, tmp_path, monkeypatch):
    from backend.core.config import settings
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    channel = Channel(channel_id="UC_FORMAT", title="Formats", uploads_playlist_id="UU_FORMAT", rights_confirmed=True)
    test_db.add(channel)
    test_db.commit()
    video = Video(channel_id=channel.id, youtube_video_id="FMT1", title="Format", youtube_url="https://youtu.be/FMT1",
        detection_source="websub", status="queued")
    test_db.add(video)
    test_db.commit()
    calls = []
    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        target = command[command.index("--output") + 1]
        with open(target, "wb") as output:
            output.write(b"x" * 2048)
        with open(target.rsplit(".", 1)[0] + ".info.json", "w", encoding="utf-8") as info:
            info.write('{"duration": 30, "width": 720, "height": 1280, "fps": 30}')
        return SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr("backend.services.downloader.subprocess.run", fake_run)
    ok, _ = VideoDownloader.download(test_db, video)
    assert ok
    command, options = calls[0]
    selector = command[command.index("-f") + 1]
    assert "vcodec^=avc1" in selector and "acodec^=mp4a" in selector
    assert "bestvideo+bestaudio/best" in selector
    assert options["shell"] is False
    assert video.raw_file_size == 2048
    assert video.raw_file_sha256 is None


def test_non_fast_download_uses_merge_fallback_once(test_db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    channel = Channel(channel_id="UC_FALLBACK", title="Fallback", uploads_playlist_id="UU_FALLBACK",
        rights_confirmed=True, fast_path_enabled=False)
    test_db.add(channel)
    test_db.commit()
    video = Video(channel_id=channel.id, youtube_video_id="FMT22", title="Format", youtube_url="https://youtu.be/FMT22",
        detection_source="websub", status="queued")
    test_db.add(video)
    test_db.commit()
    calls = []
    def fake_run(command, **kwargs):
        calls.append(command)
        target = command[command.index("--output") + 1]
        with open(target, "wb") as output:
            output.write(b"x" * 2048)
        return SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr("backend.services.downloader.subprocess.run", fake_run)
    ok, _ = VideoDownloader.download(test_db, video)
    assert ok is True
    assert len(calls) == 1
    assert calls[0][calls[0].index("-f") + 1] == "bestvideo+bestaudio/best"
    assert "--skip-download" not in calls[0]


@pytest.mark.asyncio
async def test_queue_wakes_immediately_for_new_video(test_db, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    worker = QueueWorker()
    handled = asyncio.Event()
    monkeypatch.setattr(worker, "recover_interrupted_jobs", lambda: None)
    async def record_video(video_id):
        handled.set()
        worker.is_running = False
    monkeypatch.setattr(worker, "process_single_video", record_video)
    monkeypatch.setattr("backend.services.queue_worker.SessionLocal", sessionmaker(bind=test_db.bind))
    channel = Channel(channel_id="UC_WAKE", title="Wake", uploads_playlist_id="UU_WAKE", rights_confirmed=True)
    test_db.add(channel)
    test_db.commit()
    task = asyncio.create_task(worker.run_loop())
    await asyncio.sleep(0)
    video = Video(channel_id=channel.id, youtube_video_id="WAKE123", title="Wake", youtube_url="https://youtu.be/WAKE123",
        detection_source="websub", status="queued")
    test_db.add(video)
    test_db.commit()
    started = asyncio.get_running_loop().time()
    worker.wake()
    await asyncio.wait_for(handled.wait(), timeout=0.25)
    assert asyncio.get_running_loop().time() - started < 0.25
    await task


def test_public_verification_requires_matching_video_record():
    url = "https://www.tiktok.com/@creator/video/1234567890123456789"
    html = '<html>"itemStruct":{"id":"1234567890123456789","desc":"public video"}</html>'
    assert TikTokPostVerifier.has_public_video_evidence(url, html, "1234567890123456789")
    assert not TikTokPostVerifier.has_public_video_evidence(url, "<html>video currently unavailable</html>", "1234567890123456789")
    assert not TikTokPostVerifier.has_public_video_evidence("https://example.com/@creator/video/1234567890123456789", html, "1234567890123456789")


@pytest.mark.asyncio
async def test_only_follow_up_verifier_marks_delivery_public(test_db, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    channel = Channel(channel_id="UC_VERIFY", title="Verify", uploads_playlist_id="UU_VERIFY", rights_confirmed=True)
    profile = GenLoginProfile(profile_id="verify-profile")
    video = Video(channel_id=1, youtube_video_id="VERIFY1", title="Verify", youtube_url="https://youtu.be/VERIFY1",
        detection_source="websub", status="sent_pending_verification")
    test_db.add(channel)
    test_db.commit()
    video.channel_id = channel.id
    test_db.add_all([profile, video])
    test_db.commit()
    delivery = VideoDelivery(video_id=video.id, profile_id=profile.id, status="sent_pending_verification",
        tiktok_video_id="1234567890123456789",
        verification_url="https://www.tiktok.com/@creator/video/1234567890123456789",
        next_verification_at=datetime.now(timezone.utc))
    test_db.add(delivery)
    test_db.commit()
    VerifySession = sessionmaker(bind=test_db.bind, expire_on_commit=False)
    monkeypatch.setattr("backend.services.tiktok_verifier.SessionLocal", VerifySession)
    async def verified(cls, url, tiktok_video_id):
        assert tiktok_video_id == delivery.tiktok_video_id
        return True, "public evidence"
    monkeypatch.setattr(TikTokPostVerifier, "verify_url", classmethod(verified))
    processed = await tiktok_verification_worker.run_once()
    assert processed == 1
    stored_delivery = test_db.query(VideoDelivery).filter_by(id=delivery.id).one()
    stored_video = test_db.query(Video).filter_by(id=video.id).one()
    test_db.refresh(stored_delivery)
    test_db.refresh(stored_video)
    assert stored_delivery.status == "published"
    assert stored_delivery.confirmed_at is not None
    assert stored_video.status == "published"
