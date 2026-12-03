from datetime import datetime, timedelta, timezone
import asyncio
import json

from backend.api.videos import RetryDeliveryRequest, retry_delivery
from backend.api.videos import _deliveries
from backend.core.config import settings
from backend.models.database_models import (
    Channel,
    ChannelProfileLink,
    GenLoginProfile,
    Video,
    VideoDelivery,
    VideoLog,
)
from backend.services.queue_worker import QueueWorker
from backend.services.queue_worker import has_file_selection_attempt
from backend.services.queue_worker import _caption_for, _ensure_video_title
from backend.services.youtube_detector import YouTubeDetector


def _upload_job(test_db, tmp_path, *, status="retry", attempt_id="attempt-resume-1"):
    channel = Channel(
        channel_id="UC_RESUME_TEST",
        title="Resume test",
        uploads_playlist_id="UU_RESUME_TEST",
        rights_confirmed=True,
        posting_mode="direct",
    )
    profile = GenLoginProfile(profile_id="resume-profile")
    test_db.add_all([channel, profile])
    test_db.commit()
    video = Video(
        channel_id=channel.id,
        youtube_video_id="RESUME01",
        title="  Nail art  #nailart ✨ Tiếng Việt 😀  ",
        youtube_url="https://youtu.be/RESUME01",
        detection_source="api_playlist",
        status="ready",
    )
    test_db.add(video)
    test_db.commit()
    test_db.add(ChannelProfileLink(channel_id=channel.id, profile_id=profile.id))
    test_db.commit()
    video_file = tmp_path / "resume.mp4"
    video_file.write_bytes(b"mock video bytes")
    video.processed_file_path = str(video_file)
    now = datetime.now(timezone.utc)
    delivery = VideoDelivery(
        video_id=video.id,
        profile_id=profile.id,
        status=status,
        caption=video.title,
        attempt_id=attempt_id,
        attempt_count=1,
        max_attempts=3,
        attempt_started_at=now - timedelta(minutes=1),
        profile_prepared_at=now - timedelta(seconds=30),
        file_injected_at=now - timedelta(seconds=20),
        next_attempt_at=now - timedelta(seconds=1),
    )
    test_db.add(delivery)
    test_db.commit()
    return video, profile, delivery


def _selection_event(test_db, video, delivery, status="file_selection_pending"):
    test_db.add(VideoLog(video_id=video.id, step="upload", status="info", message=status,
        details_json=json.dumps({"attempt_id": delivery.attempt_id, "new_status": status}),
        created_at=datetime.now(timezone.utc)))
    test_db.commit()


def test_websub_and_caption_keep_original_unicode_whitespace():
    title = "  Nail art  #nailart ✨ Tiếng Việt 😀  "
    xml = (
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:yt="http://www.youtube.com/xml/schemas/2015">'
        '<entry><yt:videoId>EXACT01</yt:videoId><yt:channelId>UC_EXACT</yt:channelId>'
        f"<title>{title}</title><published>2026-12-01T00:00:00Z</published></entry></feed>"
    )
    parsed = YouTubeDetector.parse_websub_xml(xml)

    assert parsed[0]["title"] == title
    assert _caption_for(type("Video", (), {"title": title})(), None)[0] == title


def test_title_api_refresh_returns_exact_existing_title_without_trimming():
    title = "  Nail art  #nailart ✨ Tiếng Việt 😀  "
    video = type("Video", (), {"title": title, "youtube_video_id": "EXACT01"})()

    assert asyncio.run(_ensure_video_title(None, video)) == title


def test_selection_guard_is_derived_from_audit_and_scoped_to_attempt_id(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path)
    delivery.file_injected_at = None
    _selection_event(test_db, video, delivery)

    assert has_file_selection_attempt(test_db, delivery)
    delivery.attempt_id = "different-attempt"
    assert not has_file_selection_attempt(test_db, delivery)


def test_retry_api_keeps_attempt_and_file_milestone_to_resume_current_composer(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path, status="manual_review")
    original_attempt = delivery.attempt_id
    original_file_time = delivery.file_injected_at

    result = retry_delivery(
        video.id,
        delivery.id,
        RetryDeliveryRequest(),
        current_user=None,
        db=test_db,
    )

    assert result["status"] == "retry"
    assert result["attempt_id"] == original_attempt
    assert delivery.attempt_id == original_attempt
    assert delivery.attempt_count == 1
    assert delivery.file_injected_at == original_file_time
    assert "không chọn lại file" in result["message"].lower()
    assert _deliveries(test_db, video.id)[0]["file_selection_attempted"] is False


def test_retry_api_preserves_uncertain_selection_guard(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path, status="manual_review")
    delivery.file_injected_at = None
    _selection_event(test_db, video, delivery)
    original_attempt = delivery.attempt_id
    test_db.commit()

    result = retry_delivery(
        video.id,
        delivery.id,
        RetryDeliveryRequest(),
        current_user=None,
        db=test_db,
    )

    assert result["status"] == "retry"
    assert result["attempt_id"] == original_attempt
    assert delivery.file_injected_at is None
    assert "không chọn lại file" in result["message"].lower()


def test_retry_api_starts_new_attempt_only_after_explicit_clear_confirmation(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path, status="manual_review")

    result = retry_delivery(
        video.id,
        delivery.id,
        RetryDeliveryRequest(confirmed_clear=True),
        current_user=None,
        db=test_db,
    )

    assert result["status"] == "retry"
    assert result["attempt_id"] is None
    assert delivery.file_injected_at is None
    assert delivery.attempt_count == 0


def test_worker_resume_reuses_same_attempt_without_file_injection(test_db, tmp_path, monkeypatch):
    _video, profile, delivery = _upload_job(test_db, tmp_path)
    original_attempt = delivery.attempt_id
    original_file_time = delivery.file_injected_at
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)
    calls = []

    async def fake_upload(self, profile_id, file_path, caption, **kwargs):
        current = test_db.query(VideoDelivery).filter_by(id=delivery.id).one()
        calls.append({
            "profile_id": profile_id,
            "attempt_id": current.attempt_id,
            "attempt_count": current.attempt_count,
            "resume_existing_upload": kwargs.get("resume_existing_upload"),
            "file_path": file_path,
            "caption": caption,
        })
        return {"status": "manual_review", "stage": "upload", "message": "Upload still processing"}

    monkeypatch.setattr("backend.services.queue_worker.GenLoginClient.upload_to_tiktok", fake_upload)
    asyncio.run(QueueWorker().distribute_ready_video(test_db, _video, _video.channel))

    assert calls == [{
        "profile_id": profile.profile_id,
        "attempt_id": original_attempt,
        "attempt_count": 1,
        "resume_existing_upload": True,
        "file_path": _video.processed_file_path,
        "caption": _video.title,
    }]
    assert delivery.status == "manual_review"
    assert delivery.attempt_id == original_attempt
    assert delivery.attempt_count == 1
    assert delivery.file_injected_at == original_file_time
    assert delivery.error == "Upload still processing"


def test_worker_audit_records_distinct_upload_evidence_stages(test_db, tmp_path, monkeypatch):
    video, _profile, delivery = _upload_job(test_db, tmp_path)
    delivery.file_injected_at = None
    delivery.profile_prepared_at = None
    test_db.commit()
    monkeypatch.setattr(settings, "DRY_RUN", False)
    monkeypatch.setattr(settings, "REAL_POSTING_ARMED", True)

    async def fake_upload(self, profile_id, file_path, caption, **kwargs):
        now = datetime.now(timezone.utc)
        kwargs["on_upload_context"]({
            "url_path": "/tiktokstudio/upload",
            "page_title": "TikTok Studio",
            "login_state": "no_gate_detected",
            "file_input_count": 1,
            "file_inputs": [{"accept": "video/*", "visible": False, "enabled": True}],
        })
        for callback in ("on_upload_page_opened", "on_composer_empty", "on_file_selection_started",
                         "on_file_picker_opened"):
            kwargs[callback](now)
        kwargs["on_file_selection_method"]("playwright_set_input_files")
        kwargs["on_file_injected"](now)
        for callback in ("on_tiktok_processing", "on_caption_confirmed", "on_upload_complete"):
            kwargs[callback](now)
        return {"status": "manual_review", "stage": "caption", "message": "Editor check stopped"}

    monkeypatch.setattr("backend.services.queue_worker.GenLoginClient.upload_to_tiktok", fake_upload)
    asyncio.run(QueueWorker().distribute_ready_video(test_db, video, video.channel))

    events = test_db.query(VideoLog).filter_by(video_id=video.id, step="upload").order_by(VideoLog.id).all()
    details = [(event.message, json.loads(event.details_json or "{}")) for event in events]
    transitions = [item[1].get("new_status") for item in details]
    for state in (
        "upload_page_open", "file_picker_opened", "composer_empty", "file_selection_pending",
        "file_selected", "tiktok_processing",
        "caption_confirmed", "upload_complete", "manual_review",
    ):
        assert state in transitions
    selected = next(extra for _message, extra in details if extra.get("new_status") == "file_selected")
    assert selected["selection_evidence"] == "playwright_set_input_files"
    assert selected["expected_file_name"] == "resume.mp4"
    assert selected["expected_file_size"] == len(b"mock video bytes")
    upload_opened = next(extra for _message, extra in details if extra.get("new_status") == "upload_page_open")
    assert upload_opened["tiktok_context"]["url_path"] == "/tiktokstudio/upload"
    assert upload_opened["tiktok_context"]["file_inputs"] == [
        {"accept": "video/*", "visible": False, "enabled": True}
    ]
    assert delivery.status == "manual_review"
    assert delivery.error == "Editor check stopped"


def test_worker_restart_recovers_interrupted_upload_as_same_attempt_resume(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path, status="tiktok_processing")
    original_attempt = delivery.attempt_id
    original_file_time = delivery.file_injected_at
    delivery.attempt_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    video.status = "uploading"
    test_db.commit()

    QueueWorker().recover_interrupted_jobs(db=test_db)

    assert delivery.status == "retry"
    assert delivery.attempt_id == original_attempt
    assert delivery.file_injected_at == original_file_time
    assert delivery.next_attempt_at is not None
    assert video.status == "ready"
    assert "không gửi lại file" in delivery.error.lower()


def test_worker_restart_does_not_retry_uncertain_file_selection(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path, status="file_selection_pending")
    delivery.file_injected_at = None
    _selection_event(test_db, video, delivery)
    delivery.attempt_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    video.status = "uploading"
    test_db.commit()

    QueueWorker().recover_interrupted_jobs(db=test_db)

    assert delivery.status == "manual_review"
    assert has_file_selection_attempt(test_db, delivery)
    assert delivery.file_injected_at is None
    assert delivery.next_attempt_at is None
    assert "không chọn lại file tự động" in delivery.error.lower()


def test_worker_restart_after_picker_open_requires_manual_review(test_db, tmp_path):
    video, _profile, delivery = _upload_job(test_db, tmp_path, status="file_picker_opened")
    delivery.file_injected_at = None
    _selection_event(test_db, video, delivery, status="file_picker_opened")
    delivery.attempt_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    video.status = "uploading"
    test_db.commit()

    QueueWorker().recover_interrupted_jobs(db=test_db)

    assert delivery.status == "manual_review"
    assert has_file_selection_attempt(test_db, delivery)
    assert delivery.file_injected_at is None
    assert delivery.next_attempt_at is None
    assert "không chọn lại file tự động" in delivery.error.lower()
