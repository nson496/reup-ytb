import asyncio
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.database import SessionLocal
from backend.models.database_models import Channel
from backend.services.youtube_detector import YouTubeDetector
from backend.services.quota_governor import QuotaGovernor
from backend.services.websub_client import WebSubClient
from backend.api.webhook import process_pending_websub_events

logger = logging.getLogger(__name__)

def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class PollerScheduler:
    """
    24/7 background scheduler that coordinates:
    - Startup sweep / backfill for all active channels
    - Adaptive YouTube Data API polling with Quota Governor auto-throttling
    - Fallback Atom RSS feed polling
    - WebSub lease renewal maintenance
    """

    def __init__(self):
        self.is_running = False
        self.last_run = None
        self._task: Optional[asyncio.Task] = None
        self._last_websub_check: Optional[datetime] = None

    async def startup_sweep(self):
        """
        When the server starts or recovers from downtime, sweep recent uploads
        for all active channels to backfill any videos missed during the downtime.
        """
        logger.info("Starting initial sweep for missed YouTube videos across all active channels...")
        db = SessionLocal()
        try:
            channels = db.query(Channel).filter(Channel.is_active == True).all()
            for ch in channels:
                logger.info(f"Sweeping recent videos for channel: {ch.title} ({ch.channel_id})")
                if settings.YOUTUBE_API_KEY and ch.api_status != "quota_exceeded":
                    await YouTubeDetector.poll_youtube_api(
                        db=db,
                        channel=ch,
                        max_results=50,
                        is_startup_sweep=True
                    )
                if not settings.YOUTUBE_API_KEY or ch.api_status in {"quota_exceeded", "error"}:
                    await YouTubeDetector.poll_atom_feed(db=db, channel=ch)
        except Exception as e:
            logger.error("Startup backfill failed (%s).", type(e).__name__)
        finally:
            db.close()

    async def run_loop(self):
        self.is_running = True
        logger.info("Starting PollerScheduler 24/7 channel monitoring loop...")

        # Replay durable WebSub inbox rows before any network backfill.
        await asyncio.to_thread(process_pending_websub_events)

        # Run one quota-conscious startup backfill.
        await self.startup_sweep()

        while self.is_running:
            self.last_run = datetime.now(timezone.utc)
            db = SessionLocal()
            try:
                # Replay durable notifications before doing any quota-consuming backfill.
                await asyncio.to_thread(process_pending_websub_events)
                # 1. Check WebSub lease renewals once every hour
                now = datetime.now(timezone.utc)
                if not self._last_websub_check or (now - _as_utc(self._last_websub_check)) > timedelta(hours=1):
                    self._last_websub_check = now
                    await WebSubClient.check_and_renew_expiring_leases(db)

                # 2. Query active channels
                active_channels = db.query(Channel).filter(Channel.is_active == True).all()
                active_count = len(active_channels)

                if active_count > 0:
                    for channel in active_channels:
                        # WebSub is the primary signal. Backfill is deliberately low frequency.
                        # WebSub-active channels need only hourly backfill; channels
                        # without a working subscription get the configured minimum.
                        minimum_interval = 3600 if channel.webhook_status == "active" else 900
                        base_interval = max(minimum_interval, channel.polling_interval or minimum_interval)
                        effective_interval, reason = QuotaGovernor.calculate_effective_interval(db=db, base_interval=base_interval, active_channels_count=active_count)

                        # Check if it's time to poll this channel
                        should_poll = False
                        last_polled = _as_utc(channel.last_polled_at)
                        if not last_polled:
                            should_poll = True
                        else:
                            time_since = (now - last_polled).total_seconds()
                            if time_since >= effective_interval:
                                should_poll = True

                        if should_poll:
                            try:
                                # Primary source: YouTube Data API (playlistItems.list)
                                if settings.YOUTUBE_API_KEY and channel.api_status not in {"quota_exceeded", "error"} and reason != "quota_exhausted_fallback_to_feeds":
                                    await YouTubeDetector.poll_youtube_api(
                                        db=db,
                                        channel=channel,
                                        max_results=15,
                                        is_startup_sweep=False
                                    )
                                else:
                                    # Fallback source: Atom Feed
                                    await YouTubeDetector.poll_atom_feed(
                                        db=db,
                                        channel=channel
                                    )
                            except Exception:
                                logger.exception("Poller failed for channel %s", channel.channel_id)

            except Exception:
                logger.exception("Poller scheduler loop failed")
            finally:
                db.close()

            # Poll tick every 3 seconds to check intervals
            await asyncio.sleep(3)

    def start(self):
        if not self.is_running:
            self._task = asyncio.create_task(self.run_loop())

    def stop(self):
        self.is_running = False
        if self._task:
            self._task.cancel()

poller_scheduler = PollerScheduler()
