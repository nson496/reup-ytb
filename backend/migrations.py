"""Small, additive migrations for the existing SQLAlchemy database.

The project intentionally keeps its current SQLite file and user rows.  This
runner only adds missing columns and can be run at every application startup.
"""
from sqlalchemy import inspect, text


_ADDITIVE_COLUMNS = {
    "channels": {
        "fast_path_enabled": "BOOLEAN NOT NULL DEFAULT 1",
        "download_mode": "VARCHAR(40) NOT NULL DEFAULT 'direct_only'",
    },
    "videos": {
        "worker_started_at": "DATETIME NULL",
        "yt_dlp_started_at": "DATETIME NULL",
        "yt_dlp_finished_at": "DATETIME NULL",
        "worker_claim_token": "VARCHAR(36) NULL",
        "worker_lease_expires_at": "DATETIME NULL",
    },
    "video_deliveries": {
        "attempt_id": "VARCHAR(36) NULL",
        "attempt_count": "INTEGER NOT NULL DEFAULT 0",
        "max_attempts": "INTEGER NOT NULL DEFAULT 3",
        "attempt_started_at": "DATETIME NULL",
        "attempt_lease_expires_at": "DATETIME NULL",
        "profile_prepared_at": "DATETIME NULL",
        "publish_intent_at": "DATETIME NULL",
        "file_injected_at": "DATETIME NULL",
        "post_ready_at": "DATETIME NULL",
        "tiktok_video_id": "VARCHAR(40) NULL",
        "verification_url": "VARCHAR(500) NULL",
        "verification_attempts": "INTEGER NOT NULL DEFAULT 0",
        "next_verification_at": "DATETIME NULL",
        "next_attempt_at": "DATETIME NULL",
    },
}


def run_safe_migrations(engine):
    """Add columns that ``create_all`` does not add to pre-existing tables."""
    inspector = inspect(engine)
    with engine.begin() as connection:
        for table_name, columns in _ADDITIVE_COLUMNS.items():
            if not inspector.has_table(table_name):
                continue
            existing = {column["name"] for column in inspect(connection).get_columns(table_name)}
            for column_name, definition in columns.items():
                if column_name not in existing:
                    connection.execute(text(
                        f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {definition}'
                    ))
                    existing.add(column_name)
