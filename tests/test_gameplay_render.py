"""Testes de renderização real e integração da composição de gameplay."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from app.database import DatabaseManager, init_db
from app.engines import video_engine
from app.routes import clips_routes


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg e ffprobe necessários")
class GameplayRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.raw = root / "clips_raw"
        self.edited = root / "clips_edited"
        self.raw.mkdir()
        self.edited.mkdir()
        self.factory = lambda: DatabaseManager(root / "test.db")
        with patch("app.database.DatabaseManager", self.factory):
            init_db()
        for target, value in (
            ("app.engines.video_engine.DatabaseManager", self.factory),
            ("app.engines.video_engine.CLIPS_RAW_DIR", self.raw),
            ("app.engines.video_engine.CLIPS_EDITED_DIR", self.edited),
            ("app.routes.clips_routes.DatabaseManager", self.factory),
            ("app.routes.clips_routes.CLIPS_EDITED_DIR", self.edited),
            ("app.routes.clips_routes.STORAGE_DIR", root),
            ("app.routes.clips_routes._MEDIA_DIRECTORIES",
             {"clips_raw": self.raw, "clips_edited": self.edited}),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.source = self.raw / "source.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error",
             "-f", "lavfi", "-i", "color=red:s=320x180:r=10:d=2",
             "-f", "lavfi", "-i", "color=green:s=320x180:r=10:d=2",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
             "-filter_complex", "[0:v][1:v]hstack=inputs=2[v]",
             "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(self.source)],
            check=True, capture_output=True, timeout=30,
        )
        with self.factory() as connection:
            self.clip_id = connection.execute(
                "INSERT INTO clips (source_type, title, file_path, duration_seconds) VALUES ('vod', ?, ?, 2)",
                ("Teste", str(self.source)),
            ).lastrowid
        app = Flask(__name__)
        app.register_blueprint(clips_routes.clips_bp)
        self.client = app.test_client()
        self.camera = {"x": 0, "y": 0, "w": 0.5, "h": 1}
        self.game = {"x": 0.5, "y": 0, "width": 0.5, "height": 1}

    def test_rendered_mp4_has_split_colors_audio_duration_and_updated_clip(self) -> None:
        response = self.client.post(f"/api/clips/{self.clip_id}/render-composition", json={
            "gameplay_crop": self.game, "facecam_crop": self.camera,
            "trim_start": 0.3, "trim_end": 1.4, "overlay_text": "Corte: 100% %{teste}",
        })
        self.assertEqual(response.status_code, 200, response.json)
        clip = response.json["data"]["clip"]
        self.assertEqual(clip["status"], "edited")
        self.assertTrue(clip["media"]["edited_video"].startswith("/media/clips_edited/"))
        self.assertEqual(clip["media"]["gameplay_crop"], self.game)
        self.assertEqual(clip["media"]["facecam_crop"], {
            "x": 0.0, "y": 0.0, "width": 0.5, "height": 1.0,
        })
        with self.factory() as connection:
            path = Path(connection.execute(
                "SELECT edited_video_path FROM clips WHERE id = ?", (self.clip_id,)
            ).fetchone()["edited_video_path"])
        self.assertTrue(path.is_file())
        probe = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout)
        video = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
        audio = next(stream for stream in probe["streams"] if stream["codec_type"] == "audio")
        self.assertEqual((video["codec_name"], video["width"], video["height"]), ("h264", 1080, 1920))
        self.assertEqual(audio["codec_name"], "aac")
        self.assertAlmostEqual(float(probe["format"]["duration"]), 1.1, delta=0.15)
        for y, dominant in ((320, 0), (1200, 1)):
            pixels = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"crop=2:2:540:{y}",
                 "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                check=True, capture_output=True, timeout=30,
            ).stdout
            self.assertGreater(pixels[dominant], pixels[1 - dominant] * 2)

    def test_direct_edit_uses_selected_edited_source_without_audio(self) -> None:
        silent = self.edited / "silent.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi",
             "-i", "color=blue:s=320x180:r=10:d=1", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(silent)],
            check=True, capture_output=True, timeout=30,
        )
        with self.factory() as connection:
            connection.execute(
                "UPDATE clips SET edited_video_path = ? WHERE id = ?", (str(silent), self.clip_id)
            )
        response = self.client.post(f"/api/clips/{self.clip_id}/render-composition", json={
            "source": "edited", "vertical": False, "trim_start": 0, "trim_end": 0.8, "volume": 0.5,
        })
        self.assertEqual(response.status_code, 200, response.json)
        with self.factory() as connection:
            path = connection.execute(
                "SELECT edited_video_path FROM clips WHERE id = ?", (self.clip_id,)
            ).fetchone()["edited_video_path"]
        streams = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", path],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout)["streams"]
        self.assertEqual([(s["codec_type"], s["width"], s["height"]) for s in streams],
                         [("video", 1920, 1080)])
        pixel = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", path, "-vf", "crop=2:2:960:540",
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
            check=True, capture_output=True, timeout=30,
        ).stdout
        self.assertGreater(pixel[2], pixel[0] * 2)

    def test_composition_method_saves_the_result(self) -> None:
        path = video_engine.VideoEngine().compose_gameplay_split_video(
            self.clip_id, self.game, self.camera, trim_start=0, trim_end=0.3,
        )
        self.assertTrue(path.is_file())
        self.assertEqual(path.suffix, ".mp4")
        with self.factory() as connection:
            row = connection.execute(
                "SELECT edited_video_path, status FROM clips WHERE id = ?", (self.clip_id,)
            ).fetchone()
        self.assertEqual((row["edited_video_path"], row["status"]), (str(path), "edited"))

    def test_gameplay_preview_streams_vertical_video_without_changing_clip(self) -> None:
        with self.factory() as connection:
            connection.execute(
                "UPDATE clips SET edited_video_path = ?, status = 'edited' WHERE id = ?",
                (str(self.source), self.clip_id),
            )
        response = self.client.post(f"/api/clips/{self.clip_id}/gameplay-preview", json={
            "gameplay_crop": self.game, "facecam_crop": self.camera,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "video/mp4")
        preview = Path(self.temp.name) / "preview.mp4"
        preview.write_bytes(response.get_data())
        response.close()
        stream = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "json", str(preview)],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout)["streams"][0]
        self.assertEqual((stream["width"], stream["height"]), (1080, 1920))
        with self.factory() as connection:
            row = connection.execute(
                "SELECT edited_video_path, status FROM clips WHERE id = ?", (self.clip_id,)
            ).fetchone()
        self.assertEqual((row["edited_video_path"], row["status"]), (str(self.source), "edited"))
        self.assertEqual(list(self.edited.iterdir()), [])

    def test_gameplay_preview_rejects_invalid_layout(self) -> None:
        response = self.client.post(f"/api/clips/{self.clip_id}/gameplay-preview", json={
            "gameplay_crop": self.game, "facecam_crop": {"x": 0, "y": 0, "width": -1, "height": 1},
        })
        self.assertEqual(response.status_code, 400)

    def test_gameplay_preview_reports_render_failure(self) -> None:
        with patch.object(video_engine.VideoEngine, "render_edited_video",
                          side_effect=subprocess.CalledProcessError(1, ["ffmpeg"])):
            response = self.client.post(f"/api/clips/{self.clip_id}/gameplay-preview", json={
                "gameplay_crop": self.game, "facecam_crop": self.camera,
            })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json["error"]["code"], "render_error")

    def test_invalid_input_and_render_failure_preserve_previous_video(self) -> None:
        with self.factory() as connection:
            connection.execute(
                "UPDATE clips SET edited_video_path = ?, status = 'edited' WHERE id = ?",
                (str(self.source), self.clip_id),
            )
        invalid = self.client.post(f"/api/clips/{self.clip_id}/render-composition", json={
            "gameplay_crop": self.game, "facecam_crop": {"x": 0, "y": 0, "w": -1, "h": 1},
        })
        self.assertEqual(invalid.status_code, 400)
        for invalid_options in (
            {"trim_start": None},
            {"trim_start": True},
            {"trim_start": 1, "trim_end": 3},
            {"source": "remote"},
            {"gameplay_crop": self.game},
        ):
            with self.subTest(options=invalid_options):
                result = self.client.post(f"/api/clips/{self.clip_id}/render-composition", json=invalid_options)
                self.assertEqual(result.status_code, 400)
        real_run = subprocess.run

        def fail_render(command, **kwargs):
            if command[0] == "ffmpeg":
                raise subprocess.CalledProcessError(1, command)
            return real_run(command, **kwargs)

        with patch.object(video_engine.subprocess, "run", side_effect=fail_render):
            failed = self.client.post(f"/api/clips/{self.clip_id}/render-composition", json={
                "gameplay_crop": self.game, "facecam_crop": self.camera,
            })
        self.assertEqual(failed.status_code, 422)
        with self.factory() as connection:
            row = connection.execute(
                "SELECT edited_video_path, status FROM clips WHERE id = ?", (self.clip_id,)
            ).fetchone()
        self.assertEqual((row["edited_video_path"], row["status"]), (str(self.source), "edited"))
        self.assertEqual(list(self.edited.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
