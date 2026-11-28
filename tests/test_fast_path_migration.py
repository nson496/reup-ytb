from sqlalchemy import create_engine, inspect, text

from backend.migrations import run_safe_migrations


def test_safe_migration_adds_fast_path_columns_without_replacing_rows():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE channels (id INTEGER PRIMARY KEY, title VARCHAR(100))"))
        connection.execute(text("CREATE TABLE videos (id INTEGER PRIMARY KEY, title VARCHAR(100))"))
        connection.execute(text("CREATE TABLE video_deliveries (id INTEGER PRIMARY KEY, status VARCHAR(30))"))
        connection.execute(text("INSERT INTO channels (id, title) VALUES (1, 'kept')"))
        connection.execute(text("INSERT INTO videos (id, title) VALUES (7, 'kept video')"))
        connection.execute(text("INSERT INTO video_deliveries (id, status) VALUES (9, 'pending')"))

    run_safe_migrations(engine)
    inspector = inspect(engine)
    assert "fast_path_enabled" in {column["name"] for column in inspector.get_columns("channels")}
    assert "yt_dlp_started_at" in {column["name"] for column in inspector.get_columns("videos")}
    delivery_columns = {column["name"] for column in inspector.get_columns("video_deliveries")}
    assert {"file_injected_at", "post_ready_at", "tiktok_video_id", "verification_url", "next_attempt_at"} <= delivery_columns
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id, title, fast_path_enabled FROM channels")).one() == (1, "kept", 1)
        assert connection.execute(text("SELECT id, title FROM videos")).one() == (7, "kept video")
        assert connection.execute(text("SELECT id, status FROM video_deliveries")).one() == (9, "pending")
