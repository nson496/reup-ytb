import subprocess
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from backend.database import get_db
from backend.main import app
from backend.migrations import run_safe_migrations
from backend.models.database_models import Channel, Video
from backend.services.downloader import VideoDownloader
from backend.services.websub_client import WebSubClient


@pytest.fixture
def client(test_db):
    app.dependency_overrides[get_db] = lambda: test_db
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_migration_adds_download_mode_preserving_existing_channels(tmp_path):
    db_file = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE channels ("
            "id INTEGER PRIMARY KEY, "
            "channel_id VARCHAR(50) NOT NULL, "
            "title VARCHAR(255) NOT NULL, "
            "uploads_playlist_id VARCHAR(50) NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO channels (id, channel_id, title, uploads_playlist_id) "
            "VALUES (1, 'UC_OLD_1', 'Old Channel', 'UU_OLD_1')"
        ))

    run_safe_migrations(engine)

    with engine.connect() as conn:
        row = conn.execute(text("SELECT channel_id, download_mode FROM channels WHERE id = 1")).fetchone()
        assert row == ("UC_OLD_1", "direct_only")


def test_channel_api_create_update_and_reject_invalid_download_mode(client, monkeypatch):
    async def fake_sub(db, channel):
        return True, "ok"

    monkeypatch.setattr(WebSubClient, "subscribe", fake_sub)

    payload = {
        "channel_id": "UC_MODE_TEST_1",
        "title": "Mode Test Channel",
        "uploads_playlist_id": "UU_MODE_TEST_1",
        "rights_confirmed": True,
        "download_mode": "ffmpeg_merge_if_needed",
    }
    res = client.post("/api/channels", json=payload)
    assert res.status_code == 201
    assert res.json()["download_mode"] == "ffmpeg_merge_if_needed"
    ch_id = res.json()["id"]

    res_upd = client.put(f"/api/channels/{ch_id}", json={"download_mode": "direct_only"})
    assert res_upd.status_code == 200
    assert res_upd.json()["download_mode"] == "direct_only"

    res_bad = client.put(f"/api/channels/{ch_id}", json={"download_mode": "invalid_mode"})
    assert res_bad.status_code == 422


def test_downloader_respects_per_channel_download_mode_and_classifies_errors(test_db, tmp_path, monkeypatch):
    monkeypatch.setattr("backend.services.downloader.settings.STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr("backend.services.downloader.StorageManager.check_disk_space", lambda: (True, "OK"))

    ch_direct = Channel(
        channel_id="UC_DIRECT",
        title="Direct",
        uploads_playlist_id="UU_DIRECT",
        rights_confirmed=True,
        download_mode="direct_only",
    )
    ch_merge = Channel(
        channel_id="UC_MERGE",
        title="Merge",
        uploads_playlist_id="UU_MERGE",
        rights_confirmed=True,
        download_mode="ffmpeg_merge_if_needed",
    )
    test_db.add_all([ch_direct, ch_merge])
    test_db.commit()

    vid_direct = Video(
        channel_id=ch_direct.id,
        youtube_video_id="VID_DIRECT_1",
        title="Direct Vid",
        youtube_url="https://www.youtube.com/watch?v=VID_DIRECT_1",
        detection_source="websub",
        status="queued",
    )
    vid_merge = Video(
        channel_id=ch_merge.id,
        youtube_video_id="VID_MERGE_1",
        title="Merge Vid",
        youtube_url="https://www.youtube.com/watch?v=VID_MERGE_1",
        detection_source="websub",
        status="queued",
    )
    test_db.add_all([vid_direct, vid_merge])
    test_db.commit()

    seen_cmds = []

    def fake_run_direct_fail(cmd, **_kwargs):
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: Requested format is not available")

    monkeypatch.setattr(subprocess, "run", fake_run_direct_fail)
    ok, msg = VideoDownloader.download(test_db, vid_direct)
    assert ok is False
    assert "không dùng FFmpeg" in msg
    assert "--merge-output-format" not in seen_cmds[-1]

    def fake_run_merge_no_ffmpeg(cmd, **_kwargs):
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: ffmpeg not found")

    monkeypatch.setattr(subprocess, "run", fake_run_merge_no_ffmpeg)
    ok2, msg2 = VideoDownloader.download(test_db, vid_merge)
    assert ok2 is False
    assert "FFmpeg" in msg2
    assert "--merge-output-format" in seen_cmds[-1]
    assert "bestvideo" in seen_cmds[-1][seen_cmds[-1].index("-f") + 1]
