"""Testes de publicação local e seus contratos HTTP."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from flask import Flask

from app.database import init_db
from app.providers import InstagramProvider, KickProvider, ProviderRegistry, YouTubeProvider
from app.publishers import (
    InstagramPublisher,
    PublishResult,
    PublisherRegistry,
    TikTokPublisher,
    YouTubePublisher,
)
from app.routes import api_routes, clips_routes, publish_routes
from app.services.hashtag_analyzer import HashtagAnalyzer


class _TemporaryDatabaseManager:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> sqlite3.Connection:
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        return self.connection

    def __exit__(self, exc_type, _exc_value, _traceback) -> None:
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


class PublisherTests(unittest.TestCase):
    def test_kick_provider_resolves_live_channel_through_registry(self) -> None:
        provider = KickProvider()
        response = Mock()
        response.json.return_value = {
            "name": "Juliramos",
            "user": {
                "username": "juliramos",
                "profile_pic": "https://cdn.example.test/avatar.jpg",
            },
            "chatroom": {"id": 12345},
            "livestream": {
                "slug": "live-session-42",
                "session_title": "Gameplay ao vivo",
            },
        }
        with patch(
            "app.providers.kick_provider.requests.get",
            return_value=response,
        ) as get:
            registry = ProviderRegistry()
            context = registry.resolve("https://kick.com/juliramos")
            explicit_context = registry.resolve("kick:juliramos")

        self.assertTrue(provider.can_handle("https://kick.com/juliramos"))
        self.assertTrue(provider.can_handle("kick:juliramos"))
        self.assertEqual(explicit_context.channel_handle, "juliramos")
        self.assertEqual(context.platform, "kick")
        self.assertEqual(context.channel_handle, "juliramos")
        self.assertEqual(context.media_id, "live-session-42")
        self.assertEqual(context.title, "Gameplay ao vivo")
        self.assertEqual(context.avatar_url, "https://cdn.example.test/avatar.jpg")
        self.assertTrue(context.is_live)
        self.assertEqual(context.raw_metadata["chatroom_id"], 12345)
        self.assertEqual(get.call_count, 2)
        for call in get.call_args_list:
            self.assertEqual(
                call.args,
                ("https://kick.com/api/v2/channels/juliramos",),
            )
            self.assertEqual(
                call.kwargs,
                {"headers": {"User-Agent": provider._USER_AGENT, "Accept": "application/json",
                             "Referer": "https://kick.com/juliramos"}, "timeout": 8},
            )

    def test_kick_chatroom_id_in_nested_channel_payload(self) -> None:
        context = KickProvider()._context_from_api(
            "canal", {"data": {"channel": {"livestream": {}}, "chatroom": {"id": 99}}}
        )
        self.assertEqual(context.raw_metadata["chatroom_id"], 99)

    def test_kick_provider_returns_offline_context_and_falls_back_to_ytdlp(self) -> None:
        provider = KickProvider()
        response = Mock()
        response.json.return_value = {
            "name": "Juliramos",
            "user": {"username": "juliramos", "profile_pic": "avatar"},
            "livestream": None,
        }
        with patch(
            "app.providers.kick_provider.requests.get",
            return_value=response,
        ):
            offline = provider.resolve_context("https://kick.com/juliramos")
        self.assertFalse(offline.is_live)
        self.assertEqual(offline.platform, "kick")
        self.assertEqual(offline.media_id, "juliramos")

        with patch(
            "app.providers.kick_provider.requests.get",
            side_effect=requests.Timeout("timeout"),
        ), patch.object(
            provider,
            "_extract_with_ytdlp",
            return_value={
                "id": "vod-123",
                "title": "Replay",
                "uploader": "juliramos",
                "duration": 120,
                "webpage_url": "https://kick.com/juliramos/videos/vod-123",
            },
        ):
            vod = provider.resolve_context("https://kick.com/juliramos/videos/vod-123")
        self.assertEqual(vod.content_type, "vod")
        self.assertEqual(vod.media_id, "vod-123")

        with patch(
            "app.providers.kick_provider.requests.get",
            side_effect=requests.Timeout("timeout"),
        ), patch.object(provider, "_extract_with_ytdlp", return_value=None):
            unavailable = provider.resolve_context("https://kick.com/juliramos")
        self.assertFalse(unavailable.is_live)
        self.assertEqual(unavailable.channel_handle, "juliramos")

    def test_youtube_provider_normalizes_video_ids_from_supported_urls(self) -> None:
        provider = YouTubeProvider()
        video_id = "OyMoMS4YFOk"
        urls = (
            f"https://www.youtube.com/live/{video_id}?si=share",
            f"https://www.youtube.com/watch?v={video_id}&feature=share",
            f"https://youtu.be/{video_id}?si=share",
        )

        for url in urls:
            with self.subTest(url=url):
                context = provider._context_from_metadata(url, {"id": ""})
                self.assertEqual(context.media_id, video_id)

        self.assertEqual(
            provider._normalize_url(f"youtu.be/{video_id}"),
            f"https://youtu.be/{video_id}",
        )
        fallback = provider._fallback_context(urls[0], urls[0])
        self.assertEqual(fallback.media_id, video_id)

    def test_youtube_sandbox_adds_shorts_to_title_and_description(self) -> None:
        publisher = YouTubePublisher()
        credentials = {"client_id": "id", "client_secret": "secret"}
        self.assertTrue(publisher.validate_credentials(credentials)[0])
        with tempfile.TemporaryDirectory() as empty_dir, patch.object(
            YouTubePublisher, "token_path", Path(empty_dir) / "none.json"
        ):
            self.assertFalse(publisher.validate_credentials({})[0])

        with tempfile.TemporaryDirectory() as directory:
            video_path = Path(directory) / "clip.mp4"
            video_path.write_bytes(b"video")
            result = publisher.publish(
                video_path,
                "Título",
                "Descrição",
                ["gameplay"],
                credentials,
            )

        self.assertFalse(result.success)
        self.assertIsNone(result.external_id)
        self.assertIsNone(result.published_url)
        self.assertEqual(result.message.count("#Shorts"), 2)
        self.assertIn("#gameplay", result.message)
        self.assertIn("sandbox", result.message.lower())

    def test_tiktok_enforces_caption_and_hashtag_limits(self) -> None:
        publisher = TikTokPublisher()
        credentials = {"client_key": "key", "client_secret": "secret"}
        self.assertTrue(publisher.validate_credentials(credentials)[0])

        with tempfile.TemporaryDirectory() as directory:
            video_path = Path(directory) / "clip.mp4"
            video_path.write_bytes(b"video")
            too_many_tags = publisher.publish(
                video_path,
                "title",
                "",
                ["#1", "#2", "#3", "#4", "#5", "#6"],
                credentials,
            )
            long_caption = publisher.publish(
                video_path, "x" * (publisher.caption_limit + 1), "", [], credentials
            )
            within_limit = publisher.publish(
                video_path, "x" * publisher.caption_limit, "", [], credentials
            )

        self.assertIn("hashtags", too_many_tags.message)
        self.assertIn("caracteres", long_caption.message)
        self.assertFalse(within_limit.success)
        self.assertIn("sandbox", within_limit.message.lower())

    def test_registry_rejects_unsupported_platform(self) -> None:
        with self.assertRaises(ValueError):
            PublisherRegistry.get_publisher("twitch")

    def test_instagram_provider_recognizes_profile_live_and_reel_urls(self) -> None:
        provider = InstagramProvider()
        urls = (
            "https://instagram.com/creator",
            "https://www.instagram.com/creator/live",
            "https://instagram.com/reel/AbC123",
            "https://instagram.com/p/AbC123",
        )
        self.assertTrue(all(provider.can_handle(url) for url in urls))
        self.assertTrue(provider.suporta_live)
        self.assertTrue(provider.suporta_vod)

        with patch.object(
            provider,
            "_extract_info",
            return_value={
                "id": "AbC123",
                "title": "Reel",
                "uploader": "creator",
                "duration": 12,
                "url": "https://cdn.example.test/reel.mp4",
            },
        ):
            context = provider.resolve_context(urls[2])
        self.assertEqual(context.platform, "instagram")
        self.assertEqual(context.content_type, "vod")
        self.assertEqual(context.stream_or_video_url, "https://cdn.example.test/reel.mp4")

    def test_instagram_reels_hashtag_recommendations_accept_both_slugs(self) -> None:
        analyzer = HashtagAnalyzer()
        by_slug = analyzer.analyze("edicao_video", "ig", "Dicas de gameplay")
        by_name = analyzer.analyze("edicao_video", "instagram", "Dicas de gameplay")
        self.assertEqual(by_slug, by_name)
        all_tags = (
            by_slug["niche_tags"]
            + by_slug["viral_tags"]
            + by_slug["platform_specific_tags"]
        )
        self.assertIn("#reels", all_tags)
        self.assertIn("#instagram", all_tags)

    def test_instagram_publisher_uses_resumable_reel_flow(self) -> None:
        publisher = InstagramPublisher()
        responses = [
            {"id": "container-1"},
            {"success": True},
            {"status_code": "FINISHED"},
            {"id": "media-1", "permalink": "https://instagram.com/reel/media-1/"},
        ]
        mocked_request = Mock(
            side_effect=[
                Mock(ok=True, json=Mock(return_value=payload)) for payload in responses
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            video_path = Path(directory) / "reel.mp4"
            video_path.write_bytes(b"video")
            with patch.dict(
                os.environ,
                {"IG_ACCESS_TOKEN": "test-token", "IG_USER_ID": "user-1"},
            ), patch("app.publishers.instagram_publisher.requests.request", mocked_request):
                result = publisher.publish(
                    video_path,
                    "Título",
                    "Descrição",
                    ["reels"],
                    {},
                )

        self.assertTrue(result.success)
        self.assertEqual(result.external_id, "media-1")
        self.assertEqual(result.published_url, "https://instagram.com/reel/media-1/")
        self.assertEqual(mocked_request.call_count, 4)
        create_request = mocked_request.call_args_list[0]
        self.assertEqual(create_request.args[0], "POST")
        self.assertEqual(create_request.kwargs["data"]["media_type"], "REELS")
        self.assertEqual(mocked_request.call_args_list[-1].args[1].split("/")[-1], "media_publish")

    def test_instagram_publisher_reports_missing_env_credentials(self) -> None:
        publisher = InstagramPublisher()
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(InstagramPublisher, "token_path", Path(directory) / "instagram_token.json"), \
                patch.dict(os.environ, {"IG_ACCESS_TOKEN": "", "IG_USER_ID": ""}):
            valid, message = publisher.validate_credentials({})
        self.assertFalse(valid)
        self.assertIn("IG_ACCESS_TOKEN", message)


class PublishRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        root = Path(self.temporary_directory.name)
        self.database_path = root / "test.db"
        self.media_directory = root / "edited"
        self.media_directory.mkdir()
        self.video_path = self.media_directory / "clip.mp4"
        self.video_path.write_bytes(b"video")
        self._create_database()

        def database_manager():
            return _TemporaryDatabaseManager(self.database_path)

        self._patches = (
            patch.object(publish_routes, "DatabaseManager", database_manager),
            patch.object(clips_routes, "DatabaseManager", database_manager),
            patch.object(publish_routes, "CLIPS_EDITED_DIR", self.media_directory),
        )
        for patcher in self._patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        app = Flask(__name__)
        app.register_blueprint(publish_routes.publish_bp)
        app.register_blueprint(clips_routes.clips_bp)
        app.register_blueprint(api_routes.api_bp)
        self.client = app.test_client()

    def _create_database(self) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            connection.executescript(
                """
                CREATE TABLE platform_connections (
                    platform TEXT PRIMARY KEY,
                    is_connected INTEGER NOT NULL,
                    account_name TEXT,
                    credentials_json TEXT,
                    updated_at TEXT
                );
                CREATE TABLE publisher_accounts (
                    account_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    display_name TEXT,
                    handle TEXT,
                    token_file TEXT NOT NULL
                );
                CREATE TABLE channels (
                    id INTEGER PRIMARY KEY,
                    platform TEXT,
                    channel_name TEXT,
                    channel_handle TEXT,
                    avatar_url TEXT
                );
                CREATE TABLE clips (
                    id INTEGER PRIMARY KEY,
                    file_path TEXT,
                    status TEXT,
                    channel_id INTEGER,
                    source_type TEXT,
                    source_url TEXT,
                    title TEXT,
                    description TEXT,
                    ai_summary TEXT,
                    thumbnail_path TEXT,
                    edited_video_path TEXT,
                    edited_file_path TEXT,
                    layout_video_path TEXT,
                    layout_preset_json TEXT,
                    frame_areas_json TEXT,
                    gameplay_render_status TEXT,
                    gameplay_render_error TEXT,
                    gameplay_render_job_id TEXT,
                    gameplay_crop_json TEXT,
                    facecam_crop_json TEXT,
                    duration_seconds REAL,
                    hashtags_json TEXT,
                    viral_score REAL NOT NULL DEFAULT 0.0,
                    score_breakdown_json TEXT,
                    suggested_title TEXT,
                    suggested_trim_start REAL,
                    suggested_trim_end REAL,
                    analysis_summary TEXT,
                    created_at TEXT
                );
                """
            )
            connection.execute(
                "INSERT INTO channels (id, platform, channel_name) VALUES (1, 'youtube', 'Canal teste')"
            )
            connection.execute(
                """
                INSERT INTO clips (
                    id, file_path, status, channel_id, source_type, title, created_at
                ) VALUES (1, ?, 'edited', 1, 'live', 'Clipe teste', CURRENT_TIMESTAMP)
                """,
                (str(self.video_path),),
            )
            connection.commit()
        finally:
            connection.close()

    def _connect_youtube(self):
        return self.client.post(
            "/api/connections/youtube/connect",
            json={
                "account_name": "Canal local",
                "credentials": {"client_id": "id", "client_secret": "secret"},
            },
        )

    def _account(self, platform):
        from app.services.publisher_accounts import create_account
        token = {"access_token": "test-token", "ig_user_id": "user-1"} if platform == "instagram" else {"refresh_token": "refresh"}
        with _TemporaryDatabaseManager(self.database_path) as connection:
            return create_account(connection, platform, token, None, None)

    def test_connections_do_not_return_credentials_and_disconnect_clears_them(self) -> None:
        self.assertEqual(self._connect_youtube().status_code, 200)
        response = self.client.get("/api/connections")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("secret", json.dumps(response.json))
        self.assertEqual(len(response.json["data"]["connections"]), 4)

        disconnected = self.client.post("/api/connections/youtube/disconnect")
        self.assertEqual(disconnected.status_code, 200)
        with _TemporaryDatabaseManager(self.database_path) as connection:
            row = connection.execute(
                "SELECT is_connected, credentials_json FROM platform_connections "
                "WHERE platform = 'youtube'"
            ).fetchone()
        self.assertFalse(row["is_connected"])
        self.assertIsNone(row["credentials_json"])

    def test_clip_library_accepts_kick_platform_filter(self) -> None:
        response = self.client.get("/api/clips?platform=kick")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["data"]["clips"], [])

    def test_sandbox_does_not_mark_clip_as_published(self) -> None:
        self._connect_youtube()
        account_id = self._account("youtube")
        response = self.client.post(
            "/api/clips/1/publish",
            json={
                "platform": "youtube",
                "account_id": account_id,
                "title": "Corte de teste",
                "description": "",
                "hashtags": [],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["data"]["success"])
        with _TemporaryDatabaseManager(self.database_path) as connection:
            status = connection.execute(
                "SELECT status FROM clips WHERE id = 1"
            ).fetchone()["status"]
        self.assertEqual(status, "edited")

    def test_successful_result_updates_status_and_stays_in_edited_library(self) -> None:
        self._connect_youtube()
        account_id = self._account("youtube")

        class SuccessfulPublisher:
            def validate_credentials(self, _credentials):
                return True, "ok"

            def publish(self, **_kwargs):
                return PublishResult(
                    True,
                    "youtube",
                    "video-id",
                    "https://example.test/video",
                    "Publicado",
                )

        with patch.object(
            PublisherRegistry, "get_publisher", return_value=SuccessfulPublisher()
        ):
            response = self.client.post(
                "/api/clips/1/publish",
                json={
                    "platform": "youtube",
                    "account_id": account_id,
                    "title": "Corte de teste",
                    "description": "",
                    "hashtags": [],
                },
            )

        self.assertTrue(response.json["data"]["success"])
        library = self.client.get("/api/clips?status=edited")
        self.assertEqual(library.json["data"]["clips"][0]["status"], "published")

    def test_instagram_connections_only_store_env_reference(self) -> None:
        with patch.dict(
            os.environ,
            {"IG_ACCESS_TOKEN": "do-not-return", "IG_USER_ID": "user-1"},
        ):
            connected = self.client.post(
                "/api/connections/instagram/connect",
                json={"account_name": "Instagram", "credentials": {}},
            )
            self.assertEqual(connected.status_code, 200, connected.json)
            listed = self.client.get("/api/connections")
        self.assertTrue(
            next(
                item for item in listed.json["data"]["connections"]
                if item["platform"] == "instagram"
            )["is_connected"]
        )
        self.assertNotIn("do-not-return", json.dumps(listed.json))
        with _TemporaryDatabaseManager(self.database_path) as connection:
            stored = connection.execute(
                "SELECT credentials_json FROM platform_connections "
                "WHERE platform = 'instagram'"
            ).fetchone()["credentials_json"]
        self.assertEqual(json.loads(stored), {})

    def test_instagram_compatibility_endpoints_publish_reels(self) -> None:
        account_id = self._account("instagram")
        with patch.dict(
            os.environ,
            {"IG_ACCESS_TOKEN": "test-token", "IG_USER_ID": "user-1"},
        ):
            status = self.client.get("/api/publicar/status")
        self.assertTrue(status.json["data"]["instagram"]["configured"])
        self.assertNotIn("test-token", json.dumps(status.json))

        class SuccessfulInstagramPublisher:
            def validate_credentials(self, _credentials):
                return True, "ok"

            def publish(self, **_kwargs):
                return PublishResult(True, "instagram", "media-1", None, "Reel publicado.")

        with patch.object(
            PublisherRegistry,
            "get_publisher",
            return_value=SuccessfulInstagramPublisher(),
        ):
            response = self.client.post(
                "/api/publicar/1",
                json={"title": "Reel", "description": "", "hashtags": [], "account_id": account_id},
            )
        self.assertTrue(response.json["data"]["success"])
        self.assertEqual(response.json["data"]["platform"], "instagram")


class DatabaseMigrationTests(unittest.TestCase):
    def test_init_db_migrates_existing_channels_without_losing_clip_relations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "legacy.db"
            connection = sqlite3.connect(database_path)
            try:
                connection.executescript(
                    """
                    CREATE TABLE channels (
                        id INTEGER PRIMARY KEY,
                        platform TEXT NOT NULL
                            CHECK (platform IN ('youtube', 'tiktok', 'twitch')),
                        channel_url TEXT,
                        channel_handle TEXT,
                        channel_name TEXT,
                        avatar_url TEXT,
                        is_live INTEGER NOT NULL DEFAULT 0,
                        current_stream_url TEXT,
                        last_checked_at TEXT,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE clips (
                        id INTEGER PRIMARY KEY,
                        channel_id INTEGER REFERENCES channels(id) ON DELETE SET NULL,
                        source_type TEXT NOT NULL CHECK (source_type IN ('live', 'vod')),
                        source_url TEXT,
                        title TEXT,
                        file_path TEXT,
                        thumbnail_path TEXT,
                        duration_seconds REAL,
                        status TEXT NOT NULL DEFAULT 'captured'
                            CHECK (status IN ('captured', 'edited', 'published')),
                        hashtags_json TEXT,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    INSERT INTO channels (id, platform, channel_name)
                    VALUES (1, 'youtube', 'Antigo');
                    INSERT INTO clips (id, channel_id, source_type, title)
                    VALUES (1, 1, 'vod', 'Clipe antigo');
                    """
                )
                connection.commit()
            finally:
                connection.close()

            factory = lambda: _TemporaryDatabaseManager(database_path)
            with patch("app.database.DatabaseManager", factory):
                init_db()
                init_db()

            with factory() as connection:
                connection.execute(
                    """
                    INSERT INTO channels (platform, channel_handle, channel_name)
                    VALUES ('instagram', '@novo', 'Novo canal')
                    """
                )
                connection.execute(
                    """
                    INSERT INTO channels (platform, channel_handle, channel_name)
                    VALUES ('kick', 'juliramos', 'Juliramos')
                    """
                )
                old_clip = connection.execute(
                    "SELECT channel_id, title, description, ai_summary, edited_video_path, "
                    "gameplay_crop_json, facecam_crop_json FROM clips WHERE id = 1"
                ).fetchone()
                violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            self.assertEqual(old_clip["channel_id"], 1)
            self.assertEqual(old_clip["title"], "Clipe antigo")
            for column in ("description", "ai_summary", "edited_video_path",
                           "gameplay_crop_json", "facecam_crop_json"):
                self.assertIsNone(old_clip[column])
            self.assertEqual(violations, [])

    def test_init_db_adds_kick_to_instagram_enabled_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "instagram.db"
            connection = sqlite3.connect(database_path)
            try:
                connection.execute(
                    """
                    CREATE TABLE channels (
                        id INTEGER PRIMARY KEY,
                        platform TEXT NOT NULL
                            CHECK (platform IN (
                                'youtube', 'tiktok', 'twitch', 'instagram'
                            )),
                        channel_url TEXT,
                        channel_handle TEXT,
                        channel_name TEXT,
                        avatar_url TEXT,
                        is_live INTEGER NOT NULL DEFAULT 0,
                        current_stream_url TEXT,
                        last_checked_at TEXT,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.commit()
            finally:
                connection.close()

            factory = lambda: _TemporaryDatabaseManager(database_path)
            with patch("app.database.DatabaseManager", factory):
                init_db()

            with factory() as connection:
                connection.execute(
                    """
                    INSERT INTO channels (platform, channel_handle)
                    VALUES ('kick', 'juliramos')
                    """
                )
                platforms = {
                    row["platform"]
                    for row in connection.execute(
                        "SELECT platform FROM channels"
                    ).fetchall()
                }
                violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            self.assertEqual(platforms, {"kick"})
            self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
