"""Testes do módulo de publicações multi-plataforma."""

import base64
import hashlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from flask import Flask

from app.database import init_db
from app.publishers import (
    InstagramPublisher,
    PublishResult,
    TikTokPublisher,
    YouTubePublisher,
)
from app.routes import main_bp
from app.routes import publications as publications_routes
from app.services.publisher_accounts import create_account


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


class PublisherFormattingTests(unittest.TestCase):
    def test_youtube_title_with_shorts_respects_100_characters(self) -> None:
        tags = ["gameplay", "clutch", "fps", "viral", "gaming", "#shorts"]
        metadata = YouTubePublisher().format_metadata("x" * 300, "descrição", tags)
        self.assertLessEqual(len(metadata["title"]), 100)
        self.assertTrue(metadata["title"].endswith("#Shorts"))
        self.assertEqual(metadata["title"].lower().count("#shorts"), 1)
        self.assertIn("#Shorts", metadata["description"])

    def test_youtube_description_is_capped_at_5000(self) -> None:
        metadata = YouTubePublisher().format_metadata("t", "d" * 9000, [])
        self.assertLessEqual(len(metadata["description"]), 5000)

    def test_youtube_upload_hides_public_stats(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "clip.mp4"
            video.write_bytes(b"video")
            token = root / "youtube_token.json"
            token.write_text("{}", encoding="utf-8")
            service = MagicMock()
            service.videos.return_value.insert.return_value.next_chunk.return_value = (None, {"id": "abc"})
            creds = MagicMock(expired=False)
            with patch.object(YouTubePublisher, "token_path", token), \
                 patch("google.oauth2.credentials.Credentials.from_authorized_user_file", return_value=creds), \
                 patch("googleapiclient.discovery.build", return_value=service), \
                 patch("googleapiclient.http.MediaFileUpload"):
                for scheduled_at in (None, "2030-01-01T10:00:00Z"):
                    with self.subTest(scheduled_at=scheduled_at):
                        result = YouTubePublisher().publish_clip(
                            video, {"title": "Short"}, {}, privacy="public", scheduled_at=scheduled_at
                        )
                        self.assertTrue(result.success)
                        args = service.videos.return_value.insert.call_args.kwargs
                        self.assertEqual(args["part"], "snippet,status")
                        self.assertIs(args["body"]["status"]["publicStatsViewable"], False)
                        self.assertEqual(args["body"]["status"]["privacyStatus"], "private" if scheduled_at else "public")
                        if scheduled_at:
                            self.assertEqual(args["body"]["status"]["publishAt"], scheduled_at)

    def test_tiktok_limits_caption_and_hashtags(self) -> None:
        tags = [f"#tag{i}" for i in range(9)]
        metadata = TikTokPublisher().format_metadata("y" * 300, "", tags)
        self.assertLessEqual(len(metadata["caption"]), 100)
        self.assertLessEqual(len(metadata["hashtags"]), 5)
        self.assertEqual(metadata["hashtags"], tags[: len(metadata["hashtags"])])

    def test_instagram_caption_up_to_2200_keeps_hashtags_and_cover(self) -> None:
        metadata = InstagramPublisher().format_metadata(
            "Título", "z" * 5000, ["gaming", "reels"], cover_image="/media/cover.jpg"
        )
        self.assertLessEqual(len(metadata["caption"]), 2200)
        self.assertTrue(metadata["caption"].endswith("#gaming #reels"))
        self.assertEqual(metadata["cover_image"], "/media/cover.jpg")

    def test_unauthenticated_publishers_fall_back_to_assisted_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "clip.mp4"
            video.write_bytes(b"v" * (10 * 1024))
            with patch.object(TikTokPublisher, "token_path", Path(directory) / "tiktok_token.json"):
                result = TikTokPublisher().publish_clip(video, {"title": "t"}, {}, "public")
                self.assertEqual(TikTokPublisher().get_status({})["mode"], "assisted")
        self.assertFalse(result.success)
        self.assertIn("assistido", result.message.lower())

    def test_validate_clip_rejects_missing_file(self) -> None:
        self.assertFalse(TikTokPublisher().validate_clip(Path("nao-existe.mp4"))[0])
        self.assertFalse(TikTokPublisher().validate_clip(None)[0])


class PublicationRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database_path = self.root / "test.db"
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"v" * (10 * 1024))
        chunks_patcher = patch("app.publishers.tiktok_publisher.CHUNKS_DIR", self.root / "temp_chunks")
        chunks_patcher.start()
        self.addCleanup(chunks_patcher.stop)

        def fake_ffmpeg(command, **_kwargs):
            Path(command[-1]).write_bytes(b"normalized" * 1500)
            return subprocess.CompletedProcess(command, 0)

        ffmpeg_patcher = patch("app.publishers.tiktok_publisher.subprocess.run", side_effect=fake_ffmpeg)
        self.ffmpeg = ffmpeg_patcher.start()
        self.addCleanup(ffmpeg_patcher.stop)
        token_patcher = patch.object(TikTokPublisher, "token_path", self.root / "tiktok_token.json")
        token_patcher.start()
        self.addCleanup(token_patcher.stop)
        instagram_patcher = patch.object(InstagramPublisher, "token_path", self.root / "instagram_token.json")
        instagram_patcher.start()
        self.addCleanup(instagram_patcher.stop)

        patcher = patch.object(
            publications_routes,
            "DatabaseManager",
            lambda: _TemporaryDatabaseManager(self.database_path),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch(
            "app.database.DatabaseManager",
            lambda: _TemporaryDatabaseManager(self.database_path),
        ):
            init_db()
        connection = sqlite3.connect(self.database_path)
        connection.execute(
            """INSERT INTO clips (id, source_type, title, file_path, status, hashtags_json)
               VALUES (1, 'live', 'Clipe', ?, 'edited', ?)""",
            (str(self.video), json.dumps(["gaming", "fps"])),
        )
        connection.commit()
        connection.close()

        app = Flask(__name__)
        app.register_blueprint(publications_routes.publications_bp)
        self.client = app.test_client()

    def _create(self, **overrides):
        body = {"clip_id": 1, "platforms": ["youtube", "tiktok", "instagram"], **overrides}
        return self.client.post("/api/publications", json=body)

    def _account(self, platform, token):
        with _TemporaryDatabaseManager(self.database_path) as connection:
            return create_account(connection, platform, token, None, None)

    def test_creates_one_publication_per_platform_with_platform_rules(self) -> None:
        response = self._create(title="t" * 200, hashtags=[f"h{i}" for i in range(8)])
        self.assertEqual(response.status_code, 201)
        items = {p["platform"]: p for p in response.json["data"]["publications"]}
        self.assertEqual(set(items), {"youtube", "tiktok", "instagram"})
        self.assertLessEqual(len(items["youtube"]["title"]), 100)
        self.assertLessEqual(len(items["tiktok"]["title"]), 100)
        self.assertLessEqual(len(items["tiktok"]["hashtags"]), 5)
        self.assertTrue(all(p["status"] == "draft" for p in items.values()))

    def test_schedule_sets_scheduled_status_and_validates_input(self) -> None:
        account = self._account("youtube", {"refresh_token": "refresh"})
        scheduled = self._create(platforms=["youtube"], scheduled_at="2030-01-01T10:00",
                                 account_ids={"youtube": account})
        self.assertEqual(scheduled.json["data"]["publications"][0]["status"], "scheduled")
        self.assertEqual(self._create(platforms=["twitter"]).status_code, 400)
        self.assertEqual(self._create(privacy="secret").status_code, 400)
        self.assertEqual(self._create(scheduled_at="amanhã").status_code, 400)
        self.assertEqual(self._create(clip_id=99).status_code, 404)

    def test_list_filters_by_platform_and_status(self) -> None:
        self._create()
        response = self.client.get("/api/publications?platform=tiktok&status=draft")
        items = response.json["data"]["publications"]
        self.assertEqual([item["platform"] for item in items], ["tiktok"])
        self.assertEqual(
            self.client.get("/api/publications?status=published").json["data"]["publications"],
            [],
        )

    def test_publish_now_success_and_assisted_failure(self) -> None:
        accounts = {
            "youtube": self._account("youtube", {"refresh_token": "refresh"}),
            "tiktok": self._account("tiktok", {"access_token": "expired"}),
        }
        created = self._create(platforms=["youtube", "tiktok"]).json["data"]["publications"]
        by_platform = {p["platform"]: p["id"] for p in created}

        class FakePublisher(YouTubePublisher):
            def publish_clip(self, *args, **kwargs):
                return PublishResult(True, "youtube", "abc", "https://youtube.com/shorts/abc", "ok")

        real_get = publications_routes.PublisherRegistry.get_publisher
        with patch.object(
            publications_routes.PublisherRegistry,
            "get_publisher",
            side_effect=lambda p: FakePublisher() if p == "youtube" else real_get(p),
        ):
            done = self.client.post(f"/api/publications/{by_platform['youtube']}/publish-now", json={"account_id": accounts["youtube"]})
            failed = self.client.post(f"/api/publications/{by_platform['tiktok']}/publish-now", json={"account_id": accounts["tiktok"]})
        self.assertEqual(done.json["data"]["publication"]["status"], "published")
        self.assertEqual(
            done.json["data"]["publication"]["external_url"], "https://youtube.com/shorts/abc"
        )
        failure = failed.json["data"]["publication"]
        self.assertEqual(failure["status"], "failed")
        self.assertIn("assistido", failure["error_message"].lower())
        self.assertEqual(self.client.post("/api/publications/999/publish-now", json={"account_id": accounts["youtube"]}).status_code, 404)

    def test_open_folder_uses_startfile_on_video_directory(self) -> None:
        publication_id = self._create(platforms=["tiktok"]).json["data"]["publications"][0]["id"]
        with patch.object(publications_routes.os, "startfile", create=True) as startfile:
            response = self.client.post(f"/api/publications/{publication_id}/open-folder")
        self.assertEqual(response.status_code, 200)
        startfile.assert_called_once_with(str(self.video.parent))

    def test_youtube_authorize_requires_client_secret_and_starts_flow(self) -> None:
        secret = {"installed": {"client_id": "id.apps.googleusercontent.com", "client_secret": "s"}}
        with patch.object(YouTubePublisher, "token_path", self.root / "youtube_token.json"):
            missing = self.client.post("/api/publications/accounts/youtube/authorize")
            self.assertEqual(missing.status_code, 400)

            invalid = self.client.post(
                "/api/publications/accounts/youtube",
                json={"credentials": {"client_secret_json": {"installed": {}}}},
            )
            self.assertEqual(invalid.status_code, 400)

            saved = self.client.post(
                "/api/publications/accounts/youtube",
                json={"credentials": {
                    "client_secret_json": secret, "client_id": "id", "client_secret": "s",
                }},
            )
            self.assertTrue(saved.json["data"]["authorization_required"])
            self.assertTrue((self.root / "client_secret.json").is_file())

            def fake_authorize(self_) -> tuple[str, str]:
                self_.token_path.write_text(
                    json.dumps({"token": "t", "refresh_token": "r"}), encoding="utf-8"
                )
                return "Krausverse", "@krausverse"

            with patch.object(YouTubePublisher, "authorize", fake_authorize), patch.object(
                publications_routes.threading, "Thread",
                lambda target, args, daemon: type("T", (), {"start": lambda s: target(*args)})(),
            ):
                started = self.client.post("/api/publications/accounts/youtube/authorize")
            self.assertEqual(started.status_code, 202)
            state = self.client.get("/api/publications/accounts/youtube/authorize").json["data"]
            self.assertEqual(state["status"], "done")
            accounts = self.client.get("/api/publications/accounts").json["data"]["accounts"]
        youtube = next(a for a in accounts if a["platform"] == "youtube")
        self.assertEqual((youtube["status"], youtube["handle"]), ("connected", "@krausverse"))

    def test_accounts_hide_credentials_and_support_connect_and_disconnect(self) -> None:
        token_file = self.root / "tiktok_token.json"
        token_file.write_text(
            json.dumps({"access_token": "secret-token", "expires_at": 9999999999}), encoding="utf-8"
        )
        with patch.object(YouTubePublisher, "token_path", self.root / "missing.json"), patch.object(
            TikTokPublisher, "token_path", token_file
        ):
            saved = self.client.post(
                "/api/publications/accounts/tiktok",
                json={"account_name": "Conta", "credentials": {"client_key": "k", "client_secret": "s3cret"}},
            )
            self.assertEqual(saved.json["data"]["status"], "connected")
            accounts = self.client.get("/api/publications/accounts")
        self.assertNotIn("secret-token", accounts.get_data(as_text=True))
        self.assertNotIn("s3cret", accounts.get_data(as_text=True))
        by_platform = {a["platform"]: a for a in accounts.json["data"]["accounts"]}
        self.assertEqual(by_platform["tiktok"]["mode"], "connected")
        self.assertEqual(by_platform["youtube"]["mode"], "assisted")
        self.assertEqual(self.client.post("/api/publications/accounts/tiktok", json={"action": "disconnect"}).status_code, 409)
        self.assertEqual(
            self.client.post("/api/publications/accounts/twitch", json={}).status_code, 404
        )

    def test_tiktok_oauth_url_callback_and_token_exchange(self) -> None:
        token_file = self.root / "tiktok_token.json"
        with patch.object(TikTokPublisher, "token_path", token_file):
            saved = self.client.post(
                "/api/publications/accounts/tiktok",
                json={"credentials": {"client_key": "ck", "client_secret": "cs"}},
            )
            data = saved.json["data"]
            self.assertTrue(data["authorization_required"])
            url = data["authorization_url"]
            self.assertTrue(url.startswith("https://www.tiktok.com/v2/auth/authorize/?client_key=ck"))
            self.assertIn("scope=user.info.basic,video.upload,video.publish", url)
            self.assertIn("code_challenge_method=S256", url)
            challenge = url.split("code_challenge=")[1].split("&")[0]
            self.assertRegex(challenge, r"^[A-Za-z0-9_-]{43}$")
            state = url.split("state=")[1].split("&")[0]
            self.assertIn("redirect_uri=https%3A%2F%2Fcubecortex.local%3A5000%2Fapi%2Fpublications", url)
            self.assertTrue((self.root / "tiktok_credentials.json").is_file())

            self.assertEqual(
                self.client.get("/api/publications/accounts/tiktok/callback?code=x&state=bad").status_code, 400
            )
            reply = type("R", (), {"json": lambda s: {
                "access_token": "real-token", "refresh_token": "rt", "expires_in": 86400, "open_id": "o",
            }})()
            with patch("app.publishers.tiktok_publisher.requests.post", return_value=reply) as post:
                done = self.client.get(
                    f"/api/publications/accounts/tiktok/callback?code=abc&state={state}",
                    base_url="http://localhost:5000",
                )
            self.assertEqual(done.status_code, 200)
            form = post.call_args.kwargs["data"]
            self.assertEqual(
                form["redirect_uri"], "https://cubecortex.local:5000/api/publications/accounts/tiktok/callback"
            )
            self.assertEqual(
                (form["grant_type"], form["code"], form["client_secret"]), ("authorization_code", "abc", "cs")
            )
            digest = hashlib.sha256(form["code_verifier"].encode("ascii")).digest()
            self.assertEqual(base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"), challenge)
            self.assertEqual(json.loads(token_file.read_text())["access_token"], "real-token")
            accounts = self.client.get("/api/publications/accounts").json["data"]["accounts"]
        tiktok = next(a for a in accounts if a["platform"] == "tiktok")
        self.assertEqual((tiktok["status"], tiktok["connected"]), ("connected", True))

    def test_tiktok_falls_back_to_private_then_inbox_when_unaudited(self) -> None:
        token_file = self.root / "tiktok_token.json"
        token_file.write_text(json.dumps({"access_token": "tok", "expires_at": 9999999999}), encoding="utf-8")

        def reply(code: str, data: dict | None = None):
            body = {"error": {"code": code, "message": code}, "data": data or {}}
            return MagicMock(json=lambda: body)

        ok = {"upload_url": "https://upload", "publish_id": "p1"}
        calls = [
            reply("unaudited_client_can_only_post_to_private_accounts"),
            reply("privacy_level_option_mismatch"),
            reply("ok", ok),
            reply("ok", {"status": "SEND_TO_USER_INBOX"}),
        ]
        publisher = TikTokPublisher()
        with patch.object(TikTokPublisher, "token_path", token_file), patch(
            "app.publishers.tiktok_publisher.requests.post", side_effect=calls
        ) as post, patch.object(TikTokPublisher, "_upload"):
            result = publisher.publish_clip(self.video, {"title": "t"}, {}, privacy="public")
        self.assertTrue(result.success)
        self.assertIn("Inbox", result.message)
        endpoints = [call.args[0] for call in post.call_args_list]
        self.assertEqual(endpoints, [
            publisher.upload_endpoint, publisher.upload_endpoint, publisher.inbox_endpoint, publisher.status_endpoint
        ])
        levels = [c.kwargs["json"].get("post_info", {}).get("privacy_level") for c in post.call_args_list[:3]]
        self.assertEqual(levels, ["PUBLIC_TO_EVERYONE", "SELF_ONLY", None])
        self.assertTrue(all(c.kwargs["headers"]["Authorization"] == "Bearer tok" for c in post.call_args_list))

    def test_tiktok_single_chunk_upload_and_confirmed_status(self) -> None:
        init = MagicMock(json=lambda: {"error": {"code": "ok"}, "data": {
            "publish_id": "p1", "upload_url": "https://upload.example/video",
        }})
        processing = MagicMock(json=lambda: {"data": {"status": "PROCESSING_UPLOAD"}})
        complete = MagicMock(json=lambda: {"data": {"status": "PUBLISH_COMPLETE"}})
        session = MagicMock()
        session.put.return_value.status_code = 201
        with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
             patch("app.publishers.tiktok_publisher.requests.post", side_effect=[init, processing, complete]) as post, \
             patch("app.publishers.tiktok_publisher.requests.Session") as factory, \
             patch("app.publishers.tiktok_publisher.time.sleep"):
            factory.return_value.__enter__.return_value = session
            result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
        self.assertTrue(result.success)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["source_info"], {
            "source": "FILE_UPLOAD", "video_size": 15000, "chunk_size": 15000, "total_chunk_count": 1,
        })
        self.assertEqual(session.put.call_args.kwargs["headers"], {
            "Content-Type": "video/mp4", "Content-Length": "15000", "Content-Range": "bytes 0-14999/15000",
        })
        self.assertEqual(session.put.call_args.kwargs["data"], b"normalized" * 1500)
        command = self.ffmpeg.call_args.args[0]
        self.assertEqual(command[command.index("-i") + 1], str(self.video))
        for option, value in (
            ("-c:v", "libx264"), ("-preset", "veryfast"), ("-crf", "21"),
            ("-pix_fmt", "yuv420p"), ("-profile:v", "high"), ("-level", "4.1"),
            ("-c:a", "aac"), ("-b:a", "128k"), ("-ar", "44100"), ("-movflags", "+faststart"),
        ):
            self.assertEqual(command[command.index(option) + 1], value)
        self.assertEqual(Path(command[-1]).parent, self.root / "temp_chunks")
        self.assertFalse(Path(command[-1]).exists())
        self.assertTrue(self.video.exists())
        self.assertEqual(session.put.call_args.kwargs["timeout"], 120)
        adapter = session.mount.call_args.args[1]
        self.assertEqual(adapter.max_retries.total, 3)
        self.assertIn("PUT", adapter.max_retries.allowed_methods)

    def test_tiktok_rejects_small_file_before_api(self) -> None:
        self.video.write_bytes(b"x" * (10 * 1024 - 1))
        with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
             patch("app.publishers.tiktok_publisher.requests.post") as post:
            result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
        self.assertFalse(result.success)
        self.assertIn("10 KB", result.message)
        post.assert_not_called()
        self.ffmpeg.assert_not_called()

    def test_tiktok_ffmpeg_failure_stops_upload_and_cleans_temp(self) -> None:
        def fail_ffmpeg(command, **_kwargs):
            Path(command[-1]).write_bytes(b"partial")
            raise subprocess.CalledProcessError(1, command, stderr="arquivo corrompido")

        self.ffmpeg.side_effect = fail_ffmpeg
        with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
             patch("app.publishers.tiktok_publisher.requests.post") as post:
            result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
        self.assertFalse(result.success)
        self.assertIn("arquivo corrompido", result.message)
        post.assert_not_called()
        self.assertEqual(list((self.root / "temp_chunks").iterdir()), [])
        self.assertTrue(self.video.exists())

    def test_tiktok_missing_ffmpeg_or_empty_output_stops_upload(self) -> None:
        for failure in (FileNotFoundError("ffmpeg não encontrado"), None):
            with self.subTest(failure=failure):
                self.ffmpeg.side_effect = failure
                with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
                     patch("app.publishers.tiktok_publisher.requests.post") as post:
                    result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
                self.assertFalse(result.success)
                self.assertIn("ffmpeg", result.message.lower())
                post.assert_not_called()
                self.assertEqual(list((self.root / "temp_chunks").iterdir()), [])

    def test_tiktok_temp_file_removed_when_api_fails(self) -> None:
        with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
             patch("app.publishers.tiktok_publisher.requests.post", side_effect=requests.ConnectionError):
            result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
        self.assertFalse(result.success)
        self.assertEqual(list((self.root / "temp_chunks").iterdir()), [])
        self.assertTrue(self.video.exists())

    def test_tiktok_multiple_chunks_include_final_remainder(self) -> None:
        self.video.write_bytes(b"0123456789abcdefg")
        session = MagicMock()
        session.put.return_value.status_code = 206
        with patch("app.publishers.tiktok_publisher.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            TikTokPublisher._upload(self.video, "https://upload", 17, 5, 3)
        calls = session.put.call_args_list
        self.assertEqual([call.kwargs["headers"]["Content-Range"] for call in calls], [
            "bytes 0-4/17", "bytes 5-9/17", "bytes 10-16/17",
        ])
        self.assertEqual([call.kwargs["headers"]["Content-Length"] for call in calls], ["5", "5", "7"])
        self.assertEqual(b"".join(call.kwargs["data"] for call in calls), b"0123456789abcdefg")

    def test_tiktok_status_pending_or_failed_is_not_published(self) -> None:
        init = MagicMock(json=lambda: {"data": {"publish_id": "p1", "upload_url": "https://upload"}})
        for data, expected in (
            ({"status": "FAILED", "fail_reason": "file_format_check_failed"}, "file_format_check_failed"),
            ({"status": "PROCESSING_UPLOAD"}, "processamento ainda não concluído"),
        ):
            status = MagicMock(json=lambda: {"data": data})
            with self.subTest(data=data), patch.object(TikTokPublisher, "access_token", return_value="tok"), \
                 patch.object(TikTokPublisher, "_upload"), patch("app.publishers.tiktok_publisher.time.sleep"), \
                 patch("app.publishers.tiktok_publisher.requests.post", side_effect=[init] + [status] * 10):
                result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
            self.assertFalse(result.success)
            self.assertIn(expected, result.message)
            self.assertIn("p1", result.message)

    def test_tiktok_http_error_is_persisted_in_queue(self) -> None:
        account = self._account("tiktok", {"access_token": "token"})
        publication_id = self._create(platforms=["tiktok"]).json["data"]["publications"][0]["id"]
        response = requests.Response()
        response.status_code = 403
        response._content = b'{"error":{"code":"denied","message":"no permission","log_id":"log123"}}'
        with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
             patch("app.publishers.tiktok_publisher.requests.post", side_effect=requests.HTTPError(response=response)):
            result = self.client.post(f"/api/publications/{publication_id}/publish-now", json={"account_id": account})
        publication = result.json["data"]["publication"]
        self.assertEqual(publication["status"], "failed")
        self.assertIn("no permission", publication["error_message"])
        self.assertIn("log123", publication["error_message"])

    def test_tiktok_scope_error_falls_back_to_inbox(self) -> None:
        denied = MagicMock(json=lambda: {"error": {"code": "scope_not_authorized"}})
        init = MagicMock(json=lambda: {"data": {"publish_id": "p1", "upload_url": "https://upload"}})
        status = MagicMock(json=lambda: {"data": {"status": "SEND_TO_USER_INBOX"}})
        with patch.object(TikTokPublisher, "access_token", return_value="tok"), \
             patch.object(TikTokPublisher, "_upload"), \
             patch("app.publishers.tiktok_publisher.requests.post", side_effect=[denied, denied, init, status]) as post:
            result = TikTokPublisher().publish_clip(self.video, {"title": "t"}, {})
        self.assertTrue(result.success)
        self.assertEqual(post.call_args_list[2].args[0], TikTokPublisher.inbox_endpoint)

    def test_instagram_account_accepts_pasted_user_id_and_token(self) -> None:
        with patch.dict("os.environ", {"IG_ACCESS_TOKEN": "", "IG_USER_ID": ""}):
            saved = self.client.post(
                "/api/publications/accounts/instagram",
                json={
                    "handle": "@krausverse",
                    "credentials": {"ig_user_id": "123", "access_token": "tok"},
                },
            )
            self.assertEqual(saved.json["data"]["status"], "connected")
            kept = self.client.post(
                "/api/publications/accounts/instagram", json={"action": "test", "credentials": {}}
            )
        self.assertTrue(kept.json["data"]["authenticated"])

    def test_adapt_copy_respects_platform_limits(self) -> None:
        response = self.client.post(
            "/api/publications/adapt", json={"clip_id": 1, "platform": "tiktok"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.json["data"]["caption"]), 100)


class LegalPagesTests(unittest.TestCase):
    def test_terms_and_privacy_pages(self) -> None:
        app = Flask("app")
        app.register_blueprint(main_bp)
        client = app.test_client()
        for path, title in (("/terms", "Termos de Serviço"), ("/privacy", "Política de Privacidade")):
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(title, response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
