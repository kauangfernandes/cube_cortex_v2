"""Acesso ao banco SQLite local do Cube Cortex v2."""

import sqlite3
from pathlib import Path
from types import TracebackType

from config import DB_PATH


class DatabaseManager:
    """Gerencia uma conexão SQLite e seu ciclo de vida por contexto."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> sqlite3.Connection:
        self.connection = sqlite3.connect(self.db_path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        return self.connection

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.connection is None:
            return

        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
            self.connection = None


def init_db() -> None:
    """Cria o esquema local e insere as configurações padrão."""
    with DatabaseManager() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY,
                platform TEXT NOT NULL
                    CHECK (platform IN ('youtube', 'tiktok', 'twitch', 'instagram', 'kick')),
                channel_url TEXT,
                channel_handle TEXT,
                channel_name TEXT,
                avatar_url TEXT,
                gameplay_crop_json TEXT,
                facecam_crop_json TEXT,
                gameplay_layout_json TEXT,
                is_live INTEGER NOT NULL DEFAULT 0,
                current_stream_url TEXT,
                last_checked_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS clips (
                id INTEGER PRIMARY KEY,
                channel_id INTEGER REFERENCES channels(id) ON DELETE SET NULL,
                source_type TEXT NOT NULL CHECK (source_type IN ('live', 'vod')),
                source_url TEXT,
                title TEXT,
                description TEXT,
                ai_summary TEXT,
                file_path TEXT,
                edited_video_path TEXT,
                edited_file_path TEXT,
                layout_video_path TEXT,
                layout_preset_json TEXT,
                frame_areas_json TEXT,
                gameplay_render_status TEXT,
                gameplay_render_error TEXT,
                gameplay_render_job_id TEXT,
                thumbnail_path TEXT,
                thumbnail_is_edited INTEGER NOT NULL DEFAULT 0,
                gameplay_crop_json TEXT,
                facecam_crop_json TEXT,
                duration_seconds REAL,
                status TEXT NOT NULL DEFAULT 'captured'
                    CHECK (status IN ('captured', 'edited', 'published')),
                hashtags_json TEXT,
                viral_score REAL NOT NULL DEFAULT 0.0 CHECK (viral_score BETWEEN 0.0 AND 10.0),
                score_breakdown_json TEXT,
                suggested_title TEXT,
                suggested_trim_start REAL,
                suggested_trim_end REAL,
                analysis_summary TEXT,
                chat_signals_json TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS platform_connections (
                platform TEXT PRIMARY KEY,
                is_connected INTEGER NOT NULL DEFAULT 0,
                account_name TEXT,
                credentials_json TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS social_accounts (
                id INTEGER PRIMARY KEY,
                platform TEXT NOT NULL UNIQUE
                    CHECK (platform IN ('youtube', 'tiktok', 'instagram')),
                account_name TEXT,
                handle TEXT,
                status TEXT NOT NULL DEFAULT 'disconnected'
                    CHECK (status IN ('connected', 'disconnected', 'expired')),
                credentials_json TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS publications (
                id INTEGER PRIMARY KEY,
                clip_id INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
                platform TEXT NOT NULL
                    CHECK (platform IN ('youtube', 'tiktok', 'instagram')),
                account_id TEXT,
                title TEXT,
                caption TEXT,
                hashtags TEXT,
                thumb_offset INTEGER,
                privacy TEXT NOT NULL DEFAULT 'public',
                scheduled_at TEXT,
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'scheduled', 'publishing', 'published', 'failed')),
                external_url TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                published_at TEXT
            );

            CREATE TABLE IF NOT EXISTS publisher_accounts (
                account_id TEXT PRIMARY KEY,
                platform TEXT NOT NULL CHECK (platform IN ('youtube', 'tiktok', 'instagram')),
                display_name TEXT,
                handle TEXT,
                token_file TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            INSERT OR IGNORE INTO app_settings (key, value) VALUES
                ('ai_enabled', '0'),
                ('chat_analysis_enabled', '0'),
                ('auto_edit_on_capture', '0'),
                ('performance_profile', 'auto'),
                ('whisper_model', 'base');
            """
        )
        connection.commit()
        _migrate_channel_platform_support(connection)
        _migrate_channel_crops(connection)
        _migrate_clip_metadata(connection)
        if "thumb_offset" not in {row["name"] for row in connection.execute("PRAGMA table_info(publications)")}:
            connection.execute("ALTER TABLE publications ADD COLUMN thumb_offset INTEGER")
        if "account_id" not in {row["name"] for row in connection.execute("PRAGMA table_info(publications)")}:
            connection.execute("ALTER TABLE publications ADD COLUMN account_id TEXT")
        from app.services.publisher_accounts import migrate_legacy

        migrate_legacy(connection)


def _migrate_clip_metadata(connection: sqlite3.Connection) -> None:
    """Adiciona metadados sem modificar os clipes existentes."""
    for column, column_type in (
        ("description", "TEXT"), ("ai_summary", "TEXT"), ("edited_video_path", "TEXT"),
        ("edited_file_path", "TEXT"), ("frame_areas_json", "TEXT"),
        ("layout_video_path", "TEXT"), ("layout_preset_json", "TEXT"),
        ("gameplay_render_status", "TEXT"), ("gameplay_render_error", "TEXT"),
        ("gameplay_render_job_id", "TEXT"),
        ("gameplay_crop_json", "TEXT"), ("facecam_crop_json", "TEXT"),
        ("score_breakdown_json", "TEXT"), ("suggested_title", "TEXT"),
        ("suggested_trim_start", "REAL"), ("suggested_trim_end", "REAL"),
        ("analysis_summary", "TEXT"), ("chat_signals_json", "TEXT"),
    ):
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(clips)")}
        if column in columns:
            continue
        try:
            connection.execute(f"ALTER TABLE clips ADD COLUMN {column} {column_type}")
        except sqlite3.OperationalError:
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(clips)")}
            if column not in columns:
                raise

    columns = {row["name"] for row in connection.execute("PRAGMA table_info(clips)")}
    if "thumbnail_is_edited" not in columns:
        connection.execute("ALTER TABLE clips ADD COLUMN thumbnail_is_edited INTEGER NOT NULL DEFAULT 0")
        connection.execute("UPDATE clips SET thumbnail_is_edited = 1 WHERE thumbnail_path IS NOT NULL")
    if "created_at" not in columns:
        connection.execute("ALTER TABLE clips ADD COLUMN created_at TEXT")
    if "viral_score" not in columns:
        connection.execute("ALTER TABLE clips ADD COLUMN viral_score REAL NOT NULL DEFAULT 0.0")
    connection.execute(
        "UPDATE clips SET created_at = datetime('now', 'localtime') WHERE created_at IS NULL OR created_at = ''"
    )
    connection.execute(
        "UPDATE clips SET edited_file_path = edited_video_path "
        "WHERE edited_file_path IS NULL AND edited_video_path IS NOT NULL"
    )
    connection.execute(
        """UPDATE clips SET viral_score = CASE
               WHEN typeof(viral_score) NOT IN ('integer', 'real') THEN 0.0
               ELSE round(max(0.0, min(10.0, viral_score)), 1) END
           WHERE viral_score IS NULL OR typeof(viral_score) NOT IN ('integer', 'real')
              OR viral_score < 0 OR viral_score > 10 OR viral_score != round(viral_score, 1)"""
    )


def _migrate_channel_crops(connection: sqlite3.Connection) -> None:
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(channels)")}
    for column in ("gameplay_crop_json", "facecam_crop_json", "gameplay_layout_json"):
        if column not in columns:
            try:
                connection.execute(f"ALTER TABLE channels ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError:
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(channels)")}
                if column not in columns:
                    raise


def _migrate_channel_platform_support(connection: sqlite3.Connection) -> None:
    """Rebuilds the channels table when a provider adds a supported platform."""
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'channels'"
    ).fetchone()
    schema = str(row["sql"] or "").lower() if row is not None else ""
    if "'instagram'" in schema and "'kick'" in schema:
        return

    columns = {row["name"] for row in connection.execute("PRAGMA table_info(channels)")}
    optional = ("gameplay_crop_json", "facecam_crop_json", "gameplay_layout_json")
    optional_values = ", ".join(column if column in columns else "NULL" for column in optional)
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        connection.execute("BEGIN")
        connection.execute(
            """
            CREATE TABLE channels_new (
                id INTEGER PRIMARY KEY,
                platform TEXT NOT NULL
                    CHECK (platform IN ('youtube', 'tiktok', 'twitch', 'instagram', 'kick')),
                channel_url TEXT,
                channel_handle TEXT,
                channel_name TEXT,
                avatar_url TEXT,
                gameplay_crop_json TEXT,
                facecam_crop_json TEXT,
                gameplay_layout_json TEXT,
                is_live INTEGER NOT NULL DEFAULT 0,
                current_stream_url TEXT,
                last_checked_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            f"""
            INSERT INTO channels_new (
                id, platform, channel_url, channel_handle, channel_name, avatar_url,
                gameplay_crop_json, facecam_crop_json, gameplay_layout_json,
                is_live, current_stream_url, last_checked_at, created_at
            )
            SELECT
                id, platform, channel_url, channel_handle, channel_name, avatar_url,
                {optional_values},
                is_live, current_stream_url, last_checked_at, created_at
            FROM channels
            """
        )
        connection.execute("DROP TABLE channels")
        connection.execute("ALTER TABLE channels_new RENAME TO channels")
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
