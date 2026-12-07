import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.database import DatabaseManager, init_db
from app.engines.video_engine import VideoEngine
from app.providers import InstagramProvider, ProviderRegistry
from app.publishers import InstagramPublisher
from app.routes import publications, studio_routes


@pytest.fixture
def instagram_env(tmp_path, monkeypatch):
    monkeypatch.setattr(InstagramPublisher, "token_path", tmp_path / "instagram_token.json")
    monkeypatch.setattr(InstagramProvider, "cookies_path", tmp_path / "instagram_cookies.txt")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "")
    monkeypatch.setenv("IG_USER_ID", "")
    db = tmp_path / "test.db"
    manager = lambda: DatabaseManager(db)
    monkeypatch.setattr("app.database.DatabaseManager", manager)
    monkeypatch.setattr(publications, "DatabaseManager", manager)
    monkeypatch.setattr(studio_routes, "DatabaseManager", manager)
    init_db()
    app = Flask(__name__)
    app.register_blueprint(publications.publications_bp)
    app.register_blueprint(studio_routes.studio_bp)
    return app.test_client()


def test_resolution_and_explicit_handle_selection(instagram_env):
    provider = InstagramProvider()
    assert provider._normalize_url("@creator") == "https://www.instagram.com/creator/"
    for path in ("creator/", "creator/live/", "reel/Abc/", "p/Abc/", "live/"):
        assert provider.can_handle("https://www.instagram.com/" + path)
    with pytest.raises(ValueError):
        provider._normalize_url("https://instagram.com.evil.test/reel/1")
    with patch.object(InstagramProvider, "_extract_info", return_value={"uploader": "Creator"}):
        context = ProviderRegistry().resolve("@creator", platform="instagram")
    assert context.channel_handle == "@creator"
    assert context.platform == "instagram"


def test_listing_uses_optional_cookies(instagram_env):
    InstagramProvider.cookies_path.write_text("cookies", encoding="utf-8")
    ydl = MagicMock()
    ydl.__enter__.return_value = ydl
    ydl.extract_info.return_value = {"entries": [{"id": "1"}, None]}
    with patch("yt_dlp.YoutubeDL", return_value=ydl) as factory:
        assert InstagramProvider().listar_videos_ou_clipes("@creator") == [{"id": "1"}]
    assert factory.call_args.args[0]["cookiefile"] == str(InstagramProvider.cookies_path)

def test_live_status_checks_live_path(instagram_env):
    with patch.object(InstagramProvider, "_extract_info", return_value={"is_live": True}) as extract:
        assert InstagramProvider().verificar_status_live("@creator")
    assert extract.call_args.args[0] == "https://www.instagram.com/creator/live/"


def test_download_normalizes_and_cuts(instagram_env, tmp_path):
    def factory(options):
        ydl = MagicMock()
        ydl.__enter__.return_value = ydl
        source = Path(options["outtmpl"].replace("%(ext)s", "mp4"))
        source.write_bytes(b"video")
        ydl.extract_info.return_value = {"id": "1"}
        ydl.prepare_filename.return_value = str(source)
        return ydl

    output = tmp_path / "clip.mp4"
    with patch("yt_dlp.YoutubeDL", side_effect=factory), patch("app.providers.instagram_provider.subprocess.run") as run:
        assert InstagramProvider().baixar_midia("@creator", output, 2, 5) == output
    command = run.call_args.args[0]
    assert command[command.index("-ss") + 1] == "2"
    assert command[command.index("-t") + 1] == "5"
    assert "libx264" in command and "aac" in command


def test_graph_reel_flow_and_cover(instagram_env, tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"video")
    publisher = InstagramPublisher()
    responses = [{"id": "container"}, {"success": True}, {"status_code": "IN_PROGRESS"},
                 {"status_code": "FINISHED"}, {"id": "media"}]
    with patch.object(publisher, "_request_json", side_effect=responses) as request, \
         patch("app.publishers.instagram_publisher.time.sleep"):
        result = publisher.publish_clip(video, {"caption": "Legenda #reels", "thumb_offset": 1500},
                                        {"access_token": "token", "ig_user_id": "123"})
    assert result.success
    assert request.call_args_list[0].kwargs["data"]["thumb_offset"] == "1500"
    assert request.call_args_list[-1].args[1].endswith("/media_publish")
    with patch.object(publisher, "_request_json", side_effect=[{"id": "c"}, {"success": True},
                                                               {"status_code": "ERROR"}]):
        assert not publisher.publish_clip(video, {"caption": "x"}, {"access_token": "t", "ig_user_id": "1"}).success


def test_studio_cut_uses_instagram_downloader(instagram_env, tmp_path, monkeypatch):
    monkeypatch.setattr("app.engines.video_engine.DatabaseManager", lambda: DatabaseManager(tmp_path / "test.db"))
    monkeypatch.setattr("app.engines.video_engine.CLIPS_RAW_DIR", tmp_path)
    with DatabaseManager(tmp_path / "test.db") as db:
        db.execute("INSERT INTO channels (id, platform) VALUES (1, 'instagram')")

    def download(_url, output, _start, _duration):
        output.write_bytes(b"video")
        return output

    with patch.object(InstagramProvider, "baixar_midia", side_effect=download) as mocked, \
         patch("app.engines.video_engine.AIManager") as ai:
        ai.return_value.score_clip.return_value = 1.0
        clip = VideoEngine().create_manual_clip(
            "https://www.instagram.com/reel/abc/", "vod", "Reel", 1, 4, 1)
    assert Path(clip["file_path"]).is_file()
    assert mocked.call_args.args[2:] == (1, 3)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg indisponível")
def test_download_output_codecs_and_duration(instagram_env, tmp_path):
    source = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=64x64:rate=10", "-f", "lavfi", "-i", "sine=frequency=440",
                    "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(source)], check=True, capture_output=True)
    ydl = MagicMock()
    ydl.__enter__.return_value = ydl
    ydl.extract_info.return_value = {"id": "1"}
    ydl.prepare_filename.return_value = str(source)
    output = tmp_path / "result.mp4"
    with patch("yt_dlp.YoutubeDL", return_value=ydl):
        InstagramProvider().baixar_midia("@creator", output, 0.5, 1)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_name:format=duration", "-of", "json", str(output)],
                           check=True, capture_output=True, text=True)
    result = json.loads(probe.stdout)
    assert {stream["codec_name"] for stream in result["streams"]} == {"h264", "aac"}
    assert 0.9 <= float(result["format"]["duration"]) <= 1.1


def test_account_storage_search_and_manual_package(instagram_env, tmp_path):
    client = instagram_env
    cookies = ".instagram.com\tTRUE\t/\tTRUE\t2000000000\tsessionid\tvalue\n"
    result = client.post("/api/publications/accounts/instagram", json={
        "credentials": {"ig_user_id": "123", "access_token": "token", "cookies_txt": cookies}})
    assert result.status_code == 200
    assert json.loads(InstagramPublisher.token_path.read_text())["ig_user_id"] == "123"
    assert InstagramProvider.cookies_path.read_text() == cookies
    accounts = client.get("/api/publications/accounts").json["data"]["accounts"]
    assert next(a for a in accounts if a["platform"] == "instagram")["connected"]
    assert "token" not in json.dumps(accounts)
    with DatabaseManager(tmp_path / "test.db") as db:
        assert "token" not in db.execute("SELECT credentials_json FROM social_accounts WHERE platform='instagram'").fetchone()[0]
        account_id = db.execute("SELECT account_id FROM publisher_accounts WHERE platform='instagram'").fetchone()[0]
        video = tmp_path / "video.mp4"
        video.write_bytes(b"video")
        db.execute("INSERT INTO clips (id, source_type, file_path, title) VALUES (1, 'vod', ?, 'Reel')", (str(video),))
    result = client.post("/api/publications", json={"clip_id": 1, "platforms": ["instagram"],
                                                   "caption": "Olá", "hashtags": ["reels"], "thumb_offset": 500})
    item = result.json["data"]["publications"][0]
    assert item["thumb_offset"] == 500
    package = client.get(f"/api/publications/{item['id']}/manual-package")
    with zipfile.ZipFile(io.BytesIO(package.data)) as archive:
        assert archive.read("reel.mp4") == b"video"
        assert "#reels" in archive.read("legenda.txt").decode()
    with patch.object(InstagramPublisher, "_request_json", side_effect=[
        {"id": "container"}, {"success": True}, {"status_code": "FINISHED"}, {"id": "media"}
    ]) as graph:
        published = client.post(f"/api/publications/{item['id']}/publish-now", json={"account_id": account_id})
    assert published.json["data"]["publication"]["status"] == "published"
    assert graph.call_args_list[0].kwargs["data"]["thumb_offset"] == "500"
    with patch.object(InstagramProvider, "_extract_info", return_value={"uploader": "Creator"}):
        result = client.post("/api/studio/search", json={"query": "@creator", "platform": "instagram"})
    assert result.status_code == 200
    assert result.json["data"]["context"]["channel_handle"] == "@creator"
    with patch.object(InstagramProvider, "listar_videos_ou_clipes", return_value=[{"id": "abc", "title": "Reel"}]):
        listing = client.get("/api/studio/instagram/videos?query=@creator")
    assert listing.json["data"]["videos"][0]["url"] == "https://www.instagram.com/reel/abc/"


def test_api_rejects_bad_credentials_and_offsets(instagram_env):
    client = instagram_env
    assert client.post("/api/publications/accounts/instagram", json={"credentials": {"cookies_txt": "bad"}}).status_code == 400
    assert client.post("/api/publications", json={"clip_id": 1, "platforms": ["instagram"], "thumb_offset": -1}).status_code == 400
    cookies = ".instagram.com\tTRUE\t/\tTRUE\t2000000000\tsessionid\tvalue\n"
    saved = client.post("/api/publications/accounts/instagram", json={"credentials": {"cookies_txt": cookies}})
    assert saved.status_code == 200
    assert saved.json["data"]["status"] == "disconnected"
    assert InstagramProvider.cookies_path.exists()


def test_extreme_hashtags_fit_caption(instagram_env):
    metadata = InstagramPublisher().format_metadata("title", "", ["x" * 2199, "extra"])
    assert len(metadata["caption"]) <= 2200
    assert metadata["warnings"]
