import logging
from datetime import datetime, timezone

from backend.main import SecretRedactingFilter, redact_secrets
from backend.services.poller_scheduler import _as_utc


def test_as_utc_handles_naive_and_aware_datetimes():
    naive = datetime(2026, 12, 2, 12, 0, 0)
    aware_now = datetime(2026, 12, 2, 12, 5, 0, tzinfo=timezone.utc)
    normalized = _as_utc(naive)
    assert normalized is not None
    assert normalized.tzinfo == timezone.utc
    assert (aware_now - normalized).total_seconds() == 300
    assert _as_utc(None) is None


def test_secret_redacting_filter_masks_api_keys_and_tokens():
    fake_url = "https://www.googleapis.com/youtube/v3/channels?part=snippet&key=AIzaSyFakeSecretKey999&token=tok123"
    redacted = redact_secrets(fake_url)
    assert "AIzaSyFakeSecretKey999" not in redacted
    assert "tok123" not in redacted
    assert "key=<redacted>" in redacted
    assert "token=<redacted>" in redacted

    record = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="HTTP Request: GET %s",
        args=(fake_url,),
        exc_info=None,
    )
    assert SecretRedactingFilter().filter(record) is True
    formatted = record.getMessage()
    assert "AIzaSyFakeSecretKey999" not in formatted
    assert "tok123" not in formatted
