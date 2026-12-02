"""Testes dos canais pesquisados e dos avatares dos provedores."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

from app.database import DatabaseManager, init_db
from app.providers import InstagramProvider, KickProvider, TikTokProvider, TwitchProvider, YouTubeProvider
from app.providers.base_provider import MediaContext, channel_avatar_url, enrich_channel_avatar
from app.providers.twitch_hls import TwitchHLSError, TwitchHLSResolver
from app.routes import clips_routes, studio_routes
from app.services.live_alerts import LiveAlerts


class ProviderAvatarTests(unittest.TestCase):
    def test_twitch_prefers_metadata_avatar_and_square_thumbnail(self) -> None:
        cases = [
            {"uploader_avatar": "https://example.test/avatar.jpg"},
            {"channel_avatar": "https://example.test/avatar.jpg"},
            {"thumbnails": [
                {"url": "https://example.test/preview.jpg", "width": 1920, "height": 1080},
                {"url": "https://example.test/avatar.jpg", "width": 300, "height": 300},
            ]},
        ]
        for metadata in cases:
            with self.subTest(metadata=metadata), patch("yt_dlp.YoutubeDL") as ydl, \
                    patch("app.providers.twitch_provider.requests.get") as get:
                ydl.return_value.__enter__.return_value.extract_info.return_value = {
                    "channel": "Canal", "uploader_id": "canal", "is_live": True, **metadata,
                }
                context = TwitchProvider().resolve_context("https://twitch.tv/canal")
                self.assertEqual(context.avatar_url, "https://example.test/avatar.jpg")
                get.assert_not_called()

    def test_twitch_profile_lookup_rejects_preview_and_extracts_actual_profile(self) -> None:
        metadata = {
            "channel": "Canal", "uploader_id": "canal", "is_live": True,
            "uploader_avatar": "https://ui-avatars.com/api/?name=Canal",
            "thumbnails": [{"url": "https://example.test/live.jpg", "width": 1280, "height": 720}],
        }
        html = (
            '<meta property="og:image" content="https://static-cdn.jtvnw.net/previews-ttv/live.jpg">'
            '<meta content="https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png?x=1&amp;y=2" property="og:image">'
        )
        with patch("yt_dlp.YoutubeDL") as ydl, patch("app.providers.twitch_provider.requests.get") as get:
            ydl.return_value.__enter__.return_value.extract_info.return_value = metadata
            get.return_value.text = html
            context = TwitchProvider().resolve_context("https://twitch.tv/canal")
        self.assertEqual(context.avatar_url, "https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png?x=1&y=2")
        self.assertEqual(get.call_args.args[0], "https://www.twitch.tv/canal")
        self.assertEqual(get.call_args.kwargs["timeout"], 5)

    def test_twitch_profile_failure_uses_generated_avatar(self) -> None:
        import requests
        with patch("yt_dlp.YoutubeDL") as ydl, patch("app.providers.twitch_provider.requests.get") as get:
            ydl.return_value.__enter__.return_value.extract_info.return_value = {
                "channel": "Canal", "uploader_id": "canal", "is_live": True,
            }
            get.side_effect = requests.Timeout("timeout")
            context = TwitchProvider().resolve_context("https://twitch.tv/canal")
        self.assertIn("ui-avatars.com", context.avatar_url)

    def test_twitch_does_not_use_previews_or_request_invalid_handles(self) -> None:
        provider = TwitchProvider()
        with patch("yt_dlp.YoutubeDL") as ydl, patch("app.providers.twitch_provider.requests.get") as get:
            ydl.return_value.__enter__.return_value.extract_info.return_value = {
                "channel": "Canal", "uploader_id": "canal", "is_live": True,
                "thumbnails": [{"url": "https://static-cdn.jtvnw.net/previews-ttv/live.jpg",
                                "width": 300, "height": 300}],
            }
            get.return_value.text = '<meta property="og:image" content="https://example.test/preview.jpg">'
            context = provider.resolve_context("https://twitch.tv/canal")
            self.assertIn("ui-avatars.com", context.avatar_url)
            self.assertEqual(provider._fetch_twitch_avatar("../outro"), "")
            self.assertEqual(get.call_count, 1)

    def test_twitch_profile_lookup_is_attempted_when_ytdlp_fails(self) -> None:
        with patch("yt_dlp.YoutubeDL") as ydl, patch("app.providers.twitch_provider.requests.get") as get:
            ydl.return_value.__enter__.return_value.extract_info.side_effect = RuntimeError("offline")
            get.return_value.text = (
                '<meta property="og:image" '
                'content="https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png">'
            )
            context = TwitchProvider().resolve_context("https://twitch.tv/canal")
        self.assertEqual(context.avatar_url, "https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png")

    def test_metadata_avatars_and_fallbacks(self) -> None:
        providers = [
            (YouTubeProvider(), "https://youtube.com/@canal"),
            (TwitchProvider(), "https://twitch.tv/canal"),
            (TikTokProvider(), "https://tiktok.com/@canal"),
            (InstagramProvider(), "https://instagram.com/canal"),
        ]
        for provider, url in providers:
            with self.subTest(provider=type(provider).__name__):
                context = provider._context_from_metadata(
                    url,
                    {
                        "channel": "Canal & nome",
                        "thumbnail": "https://example.test/thumbnail.jpg",
                        "profile_image_url": "https://example.test/profile.jpg",
                    },
                )
                self.assertEqual(context.avatar_url, "https://example.test/profile.jpg")
                fallback = provider._context_from_metadata(url, {"channel": "Canal & nome"})
                self.assertEqual(
                    fallback.avatar_url,
                    "https://ui-avatars.com/api/?name=Canal%20%26%20nome&background=161b26&color=00e5ff",
                )

        kick = KickProvider()
        self.assertEqual(
            kick._context_from_api("canal", {"user": {"profile_pic": "https://example.test/kick.jpg"}}).avatar_url,
            "https://example.test/kick.jpg",
        )
        self.assertIn("name=canal", kick._fallback_context("https://kick.com/canal", "canal").avatar_url)
        self.assertIn(
            "name=canal",
            kick._context_from_ytdlp("https://kick.com/canal", "canal", {}).avatar_url,
        )

    def test_provider_fallback_contexts_have_avatars(self) -> None:
        cases = [
            YouTubeProvider()._fallback_context("https://youtube.com/@canal", "@canal"),
            TwitchProvider()._fallback_context("https://twitch.tv/canal"),
            TikTokProvider()._fallback_context("https://tiktok.com/@canal"),
            InstagramProvider()._fallback_context("https://instagram.com/canal"),
        ]
        for context in cases:
            with self.subTest(platform=context.platform):
                self.assertIn("name=canal", context.avatar_url)

    def test_video_thumbnail_is_not_mistaken_for_a_profile(self) -> None:
        metadata = {
            "duration": 30,
            "thumbnail": "https://example.test/video.jpg",
            "uploader_url": "https://www.youtube.com/@canal",
        }
        self.assertIn("ui-avatars.com", channel_avatar_url(metadata, "Canal"))
        with patch("yt_dlp.YoutubeDL") as youtube_dl:
            youtube_dl.return_value.__enter__.return_value.extract_info.return_value = {
                "thumbnails": [
                    {"id": "banner", "url": "https://example.test/banner.jpg"},
                    {"id": "avatar_uncropped", "url": "https://example.test/profile.jpg"},
                ]
            }
            enriched = enrich_channel_avatar(metadata, {"www.youtube.com"})
        self.assertEqual(channel_avatar_url(enriched, "Canal"), "https://example.test/profile.jpg")
        youtube_dl.return_value.__enter__.return_value.extract_info.assert_called_once_with(
            "https://www.youtube.com/@canal", download=False,
        )

        instagram = InstagramProvider()._context_from_metadata(
            "https://instagram.com/reel/123",
            {"channel": "Canal", "thumbnail": "https://example.test/reel.jpg"},
        )
        self.assertIn("ui-avatars.com", instagram.avatar_url)

    def test_profile_lookup_failure_uses_generated_avatar(self) -> None:
        from yt_dlp.utils import DownloadError

        metadata = {
            "duration": 30,
            "uploader_url": "https://www.youtube.com/@canal",
            "thumbnail": "https://example.test/video.jpg",
        }
        with patch("yt_dlp.YoutubeDL") as youtube_dl:
            youtube_dl.return_value.__enter__.return_value.extract_info.side_effect = DownloadError("offline")
            enriched = enrich_channel_avatar(metadata, {"www.youtube.com"})
        self.assertIn("name=Canal", channel_avatar_url(enriched, "Canal"))


class StudioChannelRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "studio.db"
        factory = lambda: DatabaseManager(path)
        with patch("app.database.DatabaseManager", factory):
            init_db()
        patcher = patch("app.routes.studio_routes.DatabaseManager", factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        clips_patcher = patch("app.routes.clips_routes.DatabaseManager", factory)
        clips_patcher.start()
        self.addCleanup(clips_patcher.stop)
        self.factory = factory
        app = Flask(__name__)
        app.register_blueprint(studio_routes.studio_bp)
        app.register_blueprint(clips_routes.clips_bp)
        self.client = app.test_client()

    def test_twitch_hls_resolves_and_caches_live_stream(self) -> None:
        resolver = TwitchHLSResolver()
        info = {
            "is_live": True,
            "url": "https://sae.playlist.ttvnw.net/live.m3u8?token=test",
            "protocol": "m3u8_native",
            "http_headers": {"User-Agent": "test-agent", "Cookie": "secret"},
        }
        with patch.object(studio_routes, "_twitch_hls", resolver), \
             patch("app.providers.twitch_hls.YoutubeDL") as ydl, \
             patch("app.providers.twitch_hls.time.monotonic", return_value=100) as clock:
            ydl.return_value.__enter__.return_value.extract_info.return_value = info
            first = self.client.get("/api/studio/twitch-hls?channel=Canal")
            second = self.client.get("/api/studio/twitch-hls?channel=canal")
            clock.return_value = 161
            third = self.client.get("/api/studio/twitch-hls?channel=canal")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        data = first.json["data"]
        self.assertEqual(data["url"], info["url"])
        self.assertEqual(data["headers"], {"User-Agent": "test-agent"})
        self.assertTrue(data["playback_url"].startswith("/api/studio/twitch-hls/resource/"))
        self.assertEqual(data["playback_url"], second.json["data"]["playback_url"])
        self.assertEqual(third.status_code, 200)
        self.assertEqual(ydl.return_value.__enter__.return_value.extract_info.call_count, 2)
        ydl.return_value.__enter__.return_value.extract_info.assert_called_with(
            "https://www.twitch.tv/canal", download=False)

    def test_twitch_hls_offline_and_invalid_channel_are_explicit_errors(self) -> None:
        from yt_dlp.utils import DownloadError, UserNotLive

        resolver = TwitchHLSResolver()
        with patch.object(studio_routes, "_twitch_hls", resolver), \
             patch("app.providers.twitch_hls.YoutubeDL") as ydl:
            offline_error = UserNotLive(video_id="canal")
            ydl.return_value.__enter__.return_value.extract_info.side_effect = DownloadError(
                "offline", (UserNotLive, offline_error, None))
            offline = self.client.get("/api/studio/twitch-hls?channel=canal")
            invalid = self.client.get("/api/studio/twitch-hls?channel=..%2Foutro")
        self.assertEqual(offline.status_code, 404)
        self.assertEqual(offline.json["error"]["code"], "twitch_offline")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json["error"]["code"], "invalid_channel")

    def test_twitch_hls_proxy_rewrites_playlist_and_forwards_range(self) -> None:
        resolver = TwitchHLSResolver()
        token = resolver.register("https://cdn.ttvnw.net/live/index.m3u8", {"User-Agent": "agent"})
        manifest = MagicMock(status_code=200, is_redirect=False, headers={"Content-Type": "application/vnd.apple.mpegurl"})
        manifest.iter_content.return_value = iter([
            b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n#EXTINF:5,\nseg.ts\n'
        ])
        segment = MagicMock(status_code=206, is_redirect=False, headers={
            "Content-Type": "video/mp2t", "Content-Range": "bytes 0-3/8", "Content-Length": "4",
        })
        segment.iter_content.return_value = iter([b"data"])
        with patch.object(studio_routes, "_twitch_hls", resolver), \
             patch("app.routes.studio_routes.requests.get", side_effect=[manifest, segment]) as get:
            response = self.client.get(f"/api/studio/twitch-hls/resource/{token}")
            self.assertEqual(response.status_code, 200)
            lines = response.get_data(as_text=True).splitlines()
            self.assertIn('URI="/api/studio/twitch-hls/resource/', lines[1])
            self.assertTrue(lines[3].startswith("/api/studio/twitch-hls/resource/"))
            media = self.client.get(lines[3], headers={"Range": "bytes=0-3", "Origin": "https://example.test"})
            self.assertEqual(media.status_code, 206)
            self.assertEqual(media.data, b"data")
            self.assertEqual(media.headers["Content-Range"], "bytes 0-3/8")
            self.assertEqual(get.call_args.args[0], "https://cdn.ttvnw.net/live/seg.ts")
            self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=0-3")
            self.assertNotIn("Origin", get.call_args.kwargs["headers"])
            segment.close.assert_called_once()

    def test_twitch_hls_proxy_rejects_external_resources_and_redirects(self) -> None:
        resolver = TwitchHLSResolver()
        token = resolver.register("https://cdn.ttvnw.net/index.m3u8", {})
        redirect = MagicMock(status_code=302, is_redirect=True, headers={"Location": "http://127.0.0.1/private"})
        with patch.object(studio_routes, "_twitch_hls", resolver), \
             patch("app.routes.studio_routes.requests.get", return_value=redirect) as get:
            response = self.client.get(f"/api/studio/twitch-hls/resource/{token}")
        self.assertEqual(response.status_code, 502)
        get.assert_called_once()
        redirect.close.assert_called_once()
        with self.assertRaises(TwitchHLSError):
            resolver.register("https://example.com/stream.m3u8", {})

    def test_gameplay_layout_is_persisted_and_returned_in_clip_metadata(self) -> None:
        with self.factory() as connection:
            clip_id = connection.execute(
                "INSERT INTO clips (source_type, title) VALUES ('vod', 'Gameplay')"
            ).lastrowid
        layout = {
            "gameplay_crop": {"x": 0.1, "y": 0.0, "width": 0.8, "height": 1.0},
            "facecam_crop": {"x": 0.0, "y": 0.0, "width": 0.25, "height": 0.3},
        }
        response = self.client.post(f"/api/clips/{clip_id}/gameplay-layout", json=layout)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["data"], layout)
        media = self.client.get("/api/clips").json["data"]["clips"][0]["media"]
        self.assertEqual(media["gameplay_crop"], layout["gameplay_crop"])
        self.assertEqual(media["facecam_crop"], layout["facecam_crop"])
        self.assertEqual(self.client.post("/api/clips/999/gameplay-layout", json=layout).status_code, 404)

    def test_gameplay_layout_rejects_invalid_rectangles_without_updating(self) -> None:
        with self.factory() as connection:
            clip_id = connection.execute(
                "INSERT INTO clips (source_type, title) VALUES ('vod', 'Gameplay')"
            ).lastrowid
        valid = {"x": 0, "y": 0, "width": 0.5, "height": 0.5}
        invalid_rectangles = [
            {"x": -0.1, "y": 0, "width": 0.5, "height": 0.5},
            {"x": 0.9, "y": 0, "width": 0.5, "height": 0.5},
            {"x": 0, "y": 0, "width": 0, "height": 0.5},
            {"x": True, "y": 0, "width": 0.5, "height": 0.5},
            {"x": 0, "y": 0, "width": float("nan"), "height": 0.5},
        ]
        for invalid in invalid_rectangles:
            with self.subTest(invalid=invalid):
                response = self.client.post(
                    f"/api/clips/{clip_id}/gameplay-layout",
                    json={"gameplay_crop": valid, "facecam_crop": invalid},
                )
                self.assertEqual(response.status_code, 400)
        media = self.client.get("/api/clips").json["data"]["clips"][0]["media"]
        self.assertIsNone(media["gameplay_crop"])
        self.assertIsNone(media["facecam_crop"])

    def test_search_saves_updates_and_lists_channel(self) -> None:
        context = MediaContext(
            platform="twitch",
            content_type="channel",
            media_id="",
            title="Canal",
            channel_name="Canal",
            channel_handle="canal",
            avatar_url="https://example.test/old.jpg",
            stream_or_video_url="https://example.test/stream.m3u8",
            is_live=False,
            duration_seconds=0,
            chat_available=False,
            raw_metadata={},
        )
        with patch.object(studio_routes._provider_registry, "resolve", return_value=context), \
                patch.object(studio_routes._live_engine, "add_or_focus_stream"):
            first = self.client.post("/api/studio/search", json={"query": "twitch.tv/canal"})
            context.avatar_url = "https://example.test/new.jpg"
            second = self.client.post("/api/studio/search", json={"query": "twitch.tv/canal"})

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        channel_id = first.json["data"]["channel_id"]
        self.assertEqual(second.json["data"]["channel_id"], channel_id)
        expected = [{
            "id": channel_id,
            "platform": "twitch",
            "channel_name": "Canal",
            "channel_handle": "canal",
            "channel_url": "https://www.twitch.tv/canal",
            "avatar_url": "https://example.test/new.jpg",
            "clips_count": 0,
        }]
        self.assertEqual(second.json["data"]["channels"], expected)
        self.assertEqual(self.client.get("/api/studio/channels").json["data"]["channels"], expected)

    def test_search_replaces_placeholder_but_preserves_avatar_on_lookup_failure(self) -> None:
        context = MediaContext(
            platform="twitch", content_type="channel", media_id="", title="Canal",
            channel_name="Canal", channel_handle="canal",
            avatar_url="https://ui-avatars.com/api/?name=Canal",
            stream_or_video_url="https://twitch.tv/canal", is_live=False,
            duration_seconds=0, chat_available=False, raw_metadata={},
        )
        with patch.object(studio_routes._provider_registry, "resolve", return_value=context), \
                patch.object(studio_routes._live_engine, "add_or_focus_stream"):
            first = self.client.post("/api/studio/search", json={"query": "twitch.tv/canal"})
            context.avatar_url = "https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png"
            second = self.client.post("/api/studio/search", json={"query": "twitch.tv/canal"})
            context.avatar_url = "https://ui-avatars.com/api/?name=Canal"
            third = self.client.post("/api/studio/search", json={"query": "twitch.tv/canal"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json["data"]["channels"][0]["avatar_url"],
                         "https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png")
        self.assertEqual(third.json["data"]["channels"][0]["avatar_url"],
                         "https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png")
        self.assertEqual(third.json["data"]["context"]["avatar_url"],
                         "https://static-cdn.jtvnw.net/jtv_user_pictures/avatar.png")

    def test_live_alerts_are_nonblocking_cached_and_do_not_change_channel_state(self) -> None:
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_handle, channel_url, channel_name, is_live) "
                "VALUES ('twitch', 'canal', 'https://twitch.tv/canal', 'Canal', 0)"
            ).lastrowid
        alerts = LiveAlerts()
        started = threading.Event()
        release = threading.Event()

        def check(_channel):
            started.set()
            if not release.wait(5):
                raise TimeoutError("Teste não liberou a consulta.")
            return True

        self.addCleanup(release.set)
        with patch.object(studio_routes, "_live_alerts", alerts), \
                patch.object(alerts, "_check_channel", side_effect=check) as lookup:
            first = self.client.get("/api/studio/channels/live-alerts").json["data"]["channels"][0]
            self.assertTrue(started.wait(5))
            self.assertIsNone(first["is_live"])
            self.assertTrue(first["checking"])
            release.set()
            alerts._queue.join()
            second = self.client.get("/api/studio/channels/live-alerts").json["data"]["channels"][0]
            self.assertTrue(second["is_live"])
            self.assertFalse(second["checking"])
            self.assertEqual(lookup.call_count, 1)
            key = next(iter(alerts._cache))
            alerts._cache[key] = (alerts._cache[key][0] - 46, True)
            alerts._check_channel.side_effect = None
            alerts._check_channel.return_value = False
            self.client.get("/api/studio/channels/live-alerts")
            alerts._queue.join()
            third = self.client.get("/api/studio/channels/live-alerts").json["data"]["channels"][0]
            self.assertFalse(third["is_live"])
            self.assertEqual(lookup.call_count, 2)
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT is_live FROM channels WHERE id = ?", (channel_id,)).fetchone()[0], 0)

    def test_live_alert_lookup_handles_offline_unknown_and_kick(self) -> None:
        from yt_dlp.utils import DownloadError

        twitch = {"id": 1, "platform": "twitch", "channel_handle": "canal",
                  "channel_url": "https://twitch.tv/canal"}
        with patch("yt_dlp.YoutubeDL") as ydl:
            extractor = ydl.return_value.__enter__.return_value
            extractor.extract_info.return_value = {"live_status": "is_live"}
            self.assertTrue(LiveAlerts._check_channel(twitch))
            extractor.extract_info.return_value = {}
            self.assertIsNone(LiveAlerts._check_channel(twitch))
            extractor.extract_info.side_effect = DownloadError("channel is offline")
            self.assertFalse(LiveAlerts._check_channel(twitch))
            extractor.extract_info.side_effect = DownloadError("network error")
            with self.assertRaises(DownloadError):
                LiveAlerts._check_channel(twitch)
        kick = {**twitch, "platform": "kick", "channel_url": "https://kick.com/canal"}
        with patch("app.services.live_alerts.KickProvider._request_channel",
                   return_value={"livestream": {"id": 1}}):
            self.assertTrue(LiveAlerts._check_channel(kick))
        with self.assertRaises(ValueError):
            LiveAlerts._check_channel({**twitch, "channel_url": "https://example.test/canal"})

    def test_delete_blocks_channel_with_clips_and_reports_missing_channel(self) -> None:
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Teste')"
            ).lastrowid
            connection.execute(
                "INSERT INTO clips (channel_id, source_type, title) VALUES (?, 'vod', 'Guardado')",
                (channel_id,),
            )
        response = self.client.delete(f"/api/studio/channels/{channel_id}")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["status"], "blocked")
        self.assertEqual(response.json["reason"], "has_clips")
        self.assertEqual(response.json["clips_count"], 1)
        self.assertEqual(response.json["channel"]["channel_name"], "Teste")
        with self.factory() as connection:
            clip = connection.execute("SELECT title, channel_id FROM clips").fetchone()
            self.assertEqual(clip["title"], "Guardado")
            self.assertEqual(clip["channel_id"], channel_id)
        channels = self.client.get("/api/studio/channels").json["data"]["channels"]
        self.assertEqual(channels[0]["clips_count"], 1)
        self.assertEqual(self.client.delete("/api/studio/channels/99999").status_code, 404)

    def test_confirmed_delete_removes_clips_files_and_channel(self) -> None:
        root = Path(self.directory.name)
        raw, edited, thumbs = (root / name for name in ("raw", "edited", "thumbs"))
        for directory in (raw, edited, thumbs):
            directory.mkdir()
        original, video, cover = raw / "original.mp4", edited / "edited.mp4", thumbs / "cover.jpg"
        for path in (original, video, cover):
            path.write_bytes(b"fixture")
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Teste')"
            ).lastrowid
            clip_id = connection.execute(
                "INSERT INTO clips (channel_id, source_type, file_path, edited_video_path, thumbnail_path) "
                "VALUES (?, 'vod', ?, ?, ?)", (channel_id, str(original), str(video), str(cover)),
            ).lastrowid
            connection.execute(
                "INSERT INTO publications (clip_id, platform) VALUES (?, 'youtube')", (clip_id,),
            )
        with patch.object(studio_routes, "CLIPS_RAW_DIR", raw), \
             patch.object(studio_routes, "CLIPS_EDITED_DIR", edited), \
             patch.object(studio_routes, "THUMBS_DIR", thumbs):
            response = self.client.delete(f"/api/studio/channels/{channel_id}?delete_clips=true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["deleted_clip_ids"], [clip_id])
        self.assertTrue(all(not path.exists() for path in (original, video, cover)))
        with self.factory() as connection:
            for table in ("clips", "channels", "publications"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_delete_preserves_shared_files_and_blocks_active_stream(self) -> None:
        raw = Path(self.directory.name) / "raw"
        raw.mkdir()
        shared = raw / "shared.mp4"
        shared.write_bytes(b"fixture")
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Teste')"
            ).lastrowid
            other = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Outro')"
            ).lastrowid
            for channel in (channel_id, other):
                connection.execute(
                    "INSERT INTO clips (channel_id, source_type, file_path) VALUES (?, 'vod', ?)",
                    (channel, str(shared)),
                )
        with patch.object(studio_routes, "CLIPS_RAW_DIR", raw), \
             patch.object(studio_routes._live_engine, "has_channel", return_value=True):
            blocked = self.client.delete(f"/api/studio/channels/{channel_id}?delete_clips=true")
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json["error"]["code"], "stream_active")
        with patch.object(studio_routes, "CLIPS_RAW_DIR", raw), \
             patch.object(studio_routes._live_engine, "has_channel", return_value=False):
            response = self.client.delete(f"/api/studio/channels/{channel_id}?delete_clips=true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(shared.read_bytes(), b"fixture")
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT channel_id FROM clips").fetchone()[0], other)

    def test_delete_restores_files_if_a_delete_fails(self) -> None:
        raw = Path(self.directory.name) / "raw"
        raw.mkdir()
        first, second = raw / "a.mp4", raw / "b.mp4"
        first.write_bytes(b"first")
        second.write_bytes(b"second")
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Teste')"
            ).lastrowid
            connection.execute(
                "INSERT INTO clips (channel_id, source_type, file_path, edited_video_path) "
                "VALUES (?, 'vod', ?, ?)", (channel_id, str(first), str(second)),
            )
        unlink = Path.unlink
        def fail_second(path, *args, **kwargs):
            if path == second:
                raise PermissionError("arquivo em uso")
            return unlink(path, *args, **kwargs)
        with patch.object(studio_routes, "CLIPS_RAW_DIR", raw), patch.object(Path, "unlink", fail_second):
            response = self.client.delete(f"/api/studio/channels/{channel_id}?delete_clips=true")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(first.read_bytes(), b"first")
        self.assertEqual(second.read_bytes(), b"second")
        self.assertEqual(sorted(path.name for path in raw.iterdir()), ["a.mp4", "b.mp4"])
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM channels").fetchone()[0], 1)

    def test_delete_rejects_external_file_and_removes_empty_channel(self) -> None:
        outside = Path(self.directory.name) / "outside.mp4"
        outside.write_bytes(b"fixture")
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Teste')"
            ).lastrowid
            empty_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Vazio')"
            ).lastrowid
            connection.execute(
                "INSERT INTO clips (channel_id, source_type, file_path) VALUES (?, 'vod', ?)",
                (channel_id, str(outside)),
            )
        response = self.client.delete(f"/api/studio/channels/{channel_id}?delete_clips=true")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(outside.read_bytes(), b"fixture")
        self.assertEqual(self.client.delete(f"/api/studio/channels/{empty_id}").json, {"ok": True})

    def test_delete_restores_files_when_database_delete_fails(self) -> None:
        raw = Path(self.directory.name) / "raw"
        raw.mkdir()
        video = raw / "clip.mp4"
        video.write_bytes(b"fixture")
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name) VALUES ('youtube', 'Teste')"
            ).lastrowid
            connection.execute(
                "INSERT INTO clips (channel_id, source_type, file_path) VALUES (?, 'vod', ?)",
                (channel_id, str(video)),
            )
            connection.execute(
                "CREATE TRIGGER reject_channel_delete BEFORE DELETE ON channels "
                "BEGIN SELECT RAISE(ABORT, 'delete failed'); END"
            )
        with patch.object(studio_routes, "CLIPS_RAW_DIR", raw):
            response = self.client.delete(f"/api/studio/channels/{channel_id}?delete_clips=true")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(video.read_bytes(), b"fixture")
        self.assertEqual([path.name for path in raw.iterdir()], ["clip.mp4"])
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM channels").fetchone()[0], 1)

    def test_clip_library_returns_channel_metadata_and_unassigned_clips(self) -> None:
        with self.factory() as connection:
            channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name, channel_handle, avatar_url) VALUES (?, ?, ?, ?)",
                ("kick", "Streamer", "streamer", "https://example.test/avatar.jpg"),
            ).lastrowid
            connection.execute(
                "INSERT INTO clips (channel_id, source_type, title, status) VALUES (?, 'live', 'Com canal', 'captured')",
                (channel_id,),
            )
            connection.execute(
                "INSERT INTO clips (source_type, title, status) VALUES ('vod', 'Avulso', 'captured')"
            )
        clips = self.client.get("/api/clips?status=captured").json["data"]["clips"]
        by_title = {clip["title"]: clip for clip in clips}
        channel = by_title["Com canal"]
        self.assertEqual((channel["channel_id"], channel["channel_name"], channel["channel_handle"],
                          channel["channel_platform"], channel["channel_avatar"], channel["platform"]),
                         (channel_id, "Streamer", "streamer", "kick", "https://example.test/avatar.jpg", "kick"))
        unassigned = by_title["Avulso"]
        self.assertEqual(unassigned["channel_name"], "Sem canal / Avulso")
        self.assertIsNone(unassigned["channel_platform"])
        self.assertIsNone(unassigned["channel_avatar"])
        self.assertEqual(len(self.client.get("/api/clips?status=captured&platform=kick").json["data"]["clips"]), 1)


if __name__ == "__main__":
    unittest.main()
