import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Tuple
from zoneinfo import ZoneInfo
from sqlalchemy.orm import Session
from backend.core.config import settings
from backend.models.database_models import DailyQuotaTracker

logger = logging.getLogger(__name__)

class QuotaGovernor:
    """
    Manages and tracks YouTube Data API daily quota (default: 10,000 units/day).
    Prevents quota exhaustion, projects end-of-day consumption, and dynamically
    throttles polling intervals when multiple channels are active.
    """

    @classmethod
    def get_today_str(cls) -> str:
        return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")

    @classmethod
    def get_or_create_tracker(cls, db: Session) -> DailyQuotaTracker:
        today_str = cls.get_today_str()
        tracker = db.query(DailyQuotaTracker).filter(DailyQuotaTracker.date_str == today_str).first()
        if not tracker:
            tracker = DailyQuotaTracker(
                date_str=today_str,
                units_used=0,
                units_limit=settings.DAILY_QUOTA_LIMIT,
                last_updated_at=datetime.now(timezone.utc)
            )
            db.add(tracker)
            db.commit()
            db.refresh(tracker)
        return tracker

    @classmethod
    def can_consume(cls, db: Session, units: int = 1) -> bool:
        tracker = cls.get_or_create_tracker(db)
        # Keep 5% buffer for manual operations/emergency sweep
        usable_limit = int(tracker.units_limit * 0.95)
        return (tracker.units_used + units) <= usable_limit

    @classmethod
    def consume(cls, db: Session, units: int = 1) -> bool:
        tracker = cls.get_or_create_tracker(db)
        if (tracker.units_used + units) > tracker.units_limit:
            logger.warning(f"YouTube API Quota exceeded! ({tracker.units_used}/{tracker.units_limit})")
            return False
        
        tracker.units_used += units
        tracker.last_updated_at = datetime.now(timezone.utc)
        db.commit()
        return True

    @classmethod
    def get_stats(cls, db: Session, active_channel_count: int = 1) -> Dict[str, Any]:
        tracker = cls.get_or_create_tracker(db)
        now = datetime.now(timezone.utc)
        # Google quota resets at midnight US Pacific time (including DST changes).
        pacific_now = now.astimezone(ZoneInfo("America/Los_Angeles"))
        next_midnight = (pacific_now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        seconds_remaining = max(1, int((next_midnight.astimezone(timezone.utc) - now).total_seconds()))
        today_midnight = pacific_now.replace(hour=0, minute=0, second=0, microsecond=0)
        seconds_elapsed = max(1, int((now - today_midnight.astimezone(timezone.utc)).total_seconds()))
        
        # Burn rate per second so far
        burn_rate = tracker.units_used / seconds_elapsed
        projected_end_of_day = int(tracker.units_used + (burn_rate * seconds_remaining))
        remaining_units = max(0, tracker.units_limit - tracker.units_used)
        
        # Determine health status
        usage_pct = (tracker.units_used / tracker.units_limit) * 100 if tracker.units_limit > 0 else 100
        if usage_pct >= 95:
            status = "exhausted"
        elif usage_pct >= 80:
            status = "throttled"
        else:
            status = "healthy"

        return {
            "date": tracker.date_str,
            "units_used": tracker.units_used,
            "units_limit": tracker.units_limit,
            "units_remaining": remaining_units,
            "usage_percent": round(usage_pct, 2),
            "projected_end_of_day": projected_end_of_day,
            "status": status,
            "seconds_remaining_today": seconds_remaining,
        }

    @classmethod
    def calculate_effective_interval(
        cls, 
        db: Session, 
        base_interval: int, 
        active_channels_count: int
    ) -> Tuple[int, str]:
        """
        Calculates safe interval in seconds for channel polling.
        If quota is low or there are many channels, automatically dilates interval.
        Returns: (effective_interval_seconds, reason)
        """
        if active_channels_count <= 0:
            return base_interval, "no_active_channels"

        stats = cls.get_stats(db, active_channels_count)
        remaining_units = stats["units_remaining"]
        seconds_remaining = stats["seconds_remaining_today"]

        # If quota is exhausted or < 100 units left, don't poll API
        if remaining_units <= 100 or stats["status"] == "exhausted":
            return 3600, "quota_exhausted_fallback_to_feeds"

        # Safe units we can spend: keep 500 units reserve
        safe_budget = max(50, remaining_units - 500)
        
        # How many total calls per second can we make across all channels?
        # calls_per_sec = safe_budget / seconds_remaining
        # interval per channel = active_channels_count / calls_per_sec
        # = (active_channels_count * seconds_remaining) / safe_budget
        min_safe_interval = int((active_channels_count * seconds_remaining) / safe_budget)
        
        # Ensure we don't go below user's configured base_interval (e.g. 15s)
        effective = max(base_interval, min_safe_interval)
        
        # Do not force a short polling ceiling: WebSub is primary and backfill is sparse.

        if effective > base_interval:
            reason = f"auto_dilated_from_{base_interval}s_to_{effective}s_for_{active_channels_count}_channels"
        else:
            reason = "normal"

        return effective, reason
