import pytest
from datetime import datetime, timezone
from backend.models.database_models import Channel, Video, DailyQuotaTracker
from backend.services.quota_governor import QuotaGovernor
from backend.services.youtube_detector import YouTubeDetector

def test_quota_governor_tracking_and_auto_throttle(test_db):
    """
    Test 4: Verify Quota Governor tracks consumption, calculates remaining units,
    and automatically dilates polling intervals or falls back when quota is exhausted.
    """
    # 1. Fresh quota tracker
    tracker = QuotaGovernor.get_or_create_tracker(test_db)
    assert tracker.units_used == 0
    assert tracker.units_limit == 10000

    # 2. Check consumption of units
    assert QuotaGovernor.can_consume(test_db, 1) is True
    ok = QuotaGovernor.consume(test_db, 1)
    assert ok is True
    assert tracker.units_used == 1

    # 3. Simulate high usage (e.g. 9600 units used)
    tracker.units_used = 9600
    test_db.commit()

    stats = QuotaGovernor.get_stats(test_db, active_channel_count=3)
    assert stats["units_remaining"] == 400
    assert stats["status"] == "exhausted" # Since > 95%

    # Effective interval calculation should detect exhaustion and switch to feed interval
    effective_interval, reason = QuotaGovernor.calculate_effective_interval(
        test_db,
        base_interval=15,
        active_channels_count=3
    )
    assert "quota_exhausted" in reason

    # 4. Normal moderate usage (e.g. 5 channels active, 5000 units remaining)
    tracker.units_used = 5000
    test_db.commit()
    eff_interval, reason = QuotaGovernor.calculate_effective_interval(
        test_db,
        base_interval=15,
        active_channels_count=5
    )
    assert eff_interval >= 15

def test_atom_xml_parser_for_websub_and_feed(test_db):
    """
    Test 3: Verify parsing of YouTube Atom XML feed format used in both
    WebSub webhook notifications and Atom RSS feeds.
    """
    sample_atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
      <link rel="hub" href="https://pubsubhubbub.appspot.com"/>
      <title>Mock Tech Channel</title>
      <entry>
        <id>yt:video:MOCK_VID_001</id>
        <yt:videoId>MOCK_VID_001</yt:videoId>
        <yt:channelId>UC1122334455667788990011</yt:channelId>
        <title>New iPhone Review 2026</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=MOCK_VID_001"/>
        <published>2026-11-19T08:30:00+00:00</published>
      </entry>
      <entry>
        <id>yt:video:MOCK_VID_002</id>
        <yt:videoId>MOCK_VID_002</yt:videoId>
        <yt:channelId>UC1122334455667788990011</yt:channelId>
        <title>AI Revolution Explained</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=MOCK_VID_002"/>
        <published>2026-11-19T09:00:00+00:00</published>
      </entry>
    </feed>
    """

    parsed = YouTubeDetector.parse_websub_xml(sample_atom_xml)
    assert len(parsed) == 2
    assert parsed[0]["video_id"] == "MOCK_VID_001"
    assert parsed[0]["title"] == "New iPhone Review 2026"
    assert parsed[0]["channel_id"] == "UC1122334455667788990011"
    assert parsed[1]["video_id"] == "MOCK_VID_002"
    assert parsed[1]["title"] == "AI Revolution Explained"
