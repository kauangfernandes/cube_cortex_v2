"""Testes de autoedição local com FFmpeg e modelos simulados."""

import builtins
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services import auto_editor
from app.services.live_watch_worker import LiveWatchWorker
from tests import test_gameplay_render


class FaceDetectionFallbackTests(unittest.TestCase):
    def test_incomplete_or_failing_opencv_returns_warning(self) -> None:
        class Capture:
            def isOpened(self):
                return True

            def release(self):
                pass

        def broken_classifier(_path):
            raise RuntimeError("classificador indisponível")

        cases = (
            types.SimpleNamespace(data=types.SimpleNamespace(haarcascades=".")),
            types.SimpleNamespace(CascadeClassifier=broken_classifier),
            types.SimpleNamespace(
                data=types.SimpleNamespace(haarcascades="."),
                CascadeClassifier=broken_classifier,
                VideoCapture=lambda _path: Capture(),
            ),
        )
        for cv2 in cases:
            with self.subTest(cv2=cv2), patch.dict(sys.modules, {"cv2": cv2}):
                warnings = []
                result = auto_editor.AutoEditorService._detect_face(Path("video.mp4"), 0, 1, warnings)
                self.assertIsNone(result)
                self.assertEqual(warnings, ["Detecção facial indisponível; usado fundo desfocado."])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg e ffprobe necessários")
class AutoEditorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_gameplay_render.GameplayRenderTests("test_rendered_mp4_has_split_colors_audio_duration_and_updated_clip")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        root = self.fixture.raw.parent
        self.thumbs = root / "thumbnails"
        self.chunks = root / "chunks"
        self.thumbs.mkdir()
        self.chunks.mkdir()
        for target, value in (
            ("app.services.auto_editor.DatabaseManager", self.fixture.factory),
            ("app.services.auto_editor.CLIPS_RAW_DIR", self.fixture.raw),
            ("app.services.auto_editor.CLIPS_EDITED_DIR", self.fixture.edited),
            ("app.services.auto_editor.THUMBS_DIR", self.thumbs),
            ("app.services.auto_editor.CHUNKS_DIR", self.chunks),
            ("app.routes.clips_routes._MEDIA_DIRECTORIES", {
                "clips_raw": self.fixture.raw, "clips_edited": self.fixture.edited, "thumbnails": self.thumbs,
            }),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _probe(self, path: str) -> dict:
        return json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout)

    def test_disabled_ai_trims_silence_renders_blurred_video_and_generates_cover(self) -> None:
        source = self.fixture.source
        old_cover = self.thumbs / "captured.jpg"
        old_cover.write_bytes(b"existing generated cover")
        with self.fixture.factory() as connection:
            connection.execute(
                "UPDATE clips SET thumbnail_path = ? WHERE id = ?", (str(old_cover), self.fixture.clip_id)
            )
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error",
             "-f", "lavfi", "-i", "color=red:s=320x180:r=10:d=4.5",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
             "-filter_complex", "[1:a]adelay=1400:all=1,apad=pad_dur=1.6[a]",
             "-map", "0:v", "-map", "[a]", "-t", "4.5", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
            check=True, capture_output=True, timeout=30,
        )
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name in {"cv2", "faster_whisper"}:
                raise AssertionError(f"Importação pesada indevida: {name}")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guarded_import):
            response = self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={})
        self.assertEqual(response.status_code, 200, response.json)
        clip = response.json["data"]["clip"]
        self.assertEqual(clip["status"], "edited")
        self.assertTrue(clip["media"]["cover_image"].startswith("/media/thumbnails/"))
        with self.fixture.factory() as connection:
            row = connection.execute(
                "SELECT edited_video_path, thumbnail_path FROM clips WHERE id = ?", (self.fixture.clip_id,)
            ).fetchone()
        self.assertTrue(Path(row["thumbnail_path"]).is_file())
        self.assertNotEqual(row["thumbnail_path"], str(old_cover))
        probe = self._probe(row["edited_video_path"])
        stream = next(item for item in probe["streams"] if item["codec_type"] == "video")
        self.assertEqual((stream["width"], stream["height"], stream["codec_name"]), (1080, 1920, "h264"))
        self.assertAlmostEqual(float(probe["format"]["duration"]), 1.5, delta=0.25)
        self.assertTrue(any(item["codec_type"] == "audio" for item in probe["streams"]))
        self.assertEqual(list(self.chunks.iterdir()), [])

    def test_conflicting_video_edit_is_preserved_and_auto_files_are_removed(self) -> None:
        real_run = subprocess.run

        def render_with_conflict(command, **kwargs):
            result = real_run(command, **kwargs)
            if command[0] == "ffmpeg" and str(command[-1]).endswith(".mp4"):
                with self.fixture.factory() as connection:
                    connection.execute(
                        "UPDATE clips SET edited_video_path = ? WHERE id = ?",
                        (str(self.fixture.source), self.fixture.clip_id),
                    )
            return result

        with patch.object(auto_editor.subprocess, "run", side_effect=render_with_conflict):
            response = self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={})
        self.assertEqual(response.status_code, 409, response.json)
        with self.fixture.factory() as connection:
            row = connection.execute(
                "SELECT edited_video_path, thumbnail_path FROM clips WHERE id = ?", (self.fixture.clip_id,)
            ).fetchone()
        self.assertEqual(row["edited_video_path"], str(self.fixture.source))
        self.assertIsNone(row["thumbnail_path"])
        self.assertEqual(list(self.fixture.edited.iterdir()), [])
        self.assertEqual(list(self.thumbs.iterdir()), [])
        self.assertEqual(list(self.chunks.iterdir()), [])

    def test_channel_layout_and_edited_cover_are_preserved(self) -> None:
        old_cover = self.thumbs / "existing.jpg"
        old_cover.write_bytes(b"edited cover")
        with self.fixture.factory() as connection:
            channel = connection.execute(
                "INSERT INTO channels (platform, gameplay_crop_json, facecam_crop_json) VALUES (?, ?, ?)",
                ("kick", json.dumps(self.fixture.game), json.dumps(self.fixture.camera)),
            ).lastrowid
            connection.execute(
                "UPDATE clips SET channel_id = ?, thumbnail_path = ?, thumbnail_is_edited = 1 WHERE id = ?",
                (channel, str(old_cover), self.fixture.clip_id),
            )
        response = self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["data"]["clip"]["media"]["cover_image"], "/media/thumbnails/existing.jpg")
        self.assertEqual(old_cover.read_bytes(), b"edited cover")
        with self.fixture.factory() as connection:
            path = connection.execute("SELECT edited_video_path FROM clips WHERE id = ?", (self.fixture.clip_id,)).fetchone()[0]
        for y, dominant in ((320, 0), (1200, 1)):
            pixel = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", path, "-vf", f"crop=2:2:540:{y}",
                 "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                check=True, capture_output=True, timeout=30,
            ).stdout
            self.assertGreater(pixel[dominant], pixel[1 - dominant] * 2)

    def test_ai_subtitles_use_cpu_words_and_are_rendered(self) -> None:
        with self.fixture.factory() as connection:
            connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'ai_enabled'")
        words = [
            types.SimpleNamespace(start=index * 0.3, end=index * 0.3 + 0.25, word=text)
            for index, text in enumerate(("teste", "um", "dois", "três", "quatro"))
        ]
        model = types.SimpleNamespace(transcribe=lambda *args, **kwargs: ([types.SimpleNamespace(words=words)], None))
        with patch("app.services.ai_manager.AIManager.get_whisper_model", return_value=model) as getter, \
                patch.object(auto_editor.AutoEditorService, "_detect_face", return_value=None):
            response = self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={})
        self.assertEqual(response.status_code, 200, response.json)
        getter.assert_called_once_with("lite")
        self.assertEqual(response.json["data"]["clip"]["auto_edit_warnings"], [])
        with self.fixture.factory() as connection:
            path = connection.execute(
                "SELECT edited_video_path FROM clips WHERE id = ?", (self.fixture.clip_id,)
            ).fetchone()[0]
        pixels = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", "0.5", "-i", path, "-vf", "crop=800:220:140:1500",
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
            check=True, capture_output=True, timeout=30,
        ).stdout
        self.assertTrue(any(pixels[i] > 200 and pixels[i + 1] > 200 and pixels[i + 2] > 200
                            for i in range(0, len(pixels), 3)))
        self.assertEqual(list(self.chunks.iterdir()), [])

        with tempfile.TemporaryDirectory(dir=self.chunks) as directory, \
                patch("app.services.ai_manager.AIManager.get_whisper_model", return_value=model):
            written = auto_editor.AutoEditorService._make_subtitles(
                self.fixture.source, 0.2, 1.8, Path(directory), [],
            )
            text = (Path(directory) / "subtitles.ass").read_text(encoding="utf-8")
        self.assertTrue(written)
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:00.95,Default,,0,0,0,,teste um dois três", text)
        self.assertIn("Dialogue: 0,0:00:01.00,0:00:01.25,Default,,0,0,0,,quatro", text)

    def test_capture_auto_edit_is_queued_only_when_enabled(self) -> None:
        worker = LiveWatchWorker()
        stop = threading.Event()
        with patch("app.services.live_watch_worker.DatabaseManager", self.fixture.factory), \
                patch("app.services.license_service.has_feature", return_value=True), \
                patch.object(auto_editor.AutoEditorService, "auto_edit_clip", return_value={}) as edit:
            worker._schedule_auto_edit(self.fixture.clip_id, stop)
            self.assertFalse(edit.called)
            with self.fixture.factory() as connection:
                connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'auto_edit_on_capture'")
            worker._schedule_auto_edit(self.fixture.clip_id, stop)
            LiveWatchWorker._auto_edit_queue.join()
            edit.assert_called_once_with(self.fixture.clip_id)

    def test_capture_auto_edit_is_skipped_without_pro(self) -> None:
        with self.fixture.factory() as connection:
            connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'auto_edit_on_capture'")
        with patch("app.services.live_watch_worker.DatabaseManager", self.fixture.factory), \
                patch("app.services.license_service.has_feature", return_value=False), \
                patch.object(auto_editor.AutoEditorService, "auto_edit_clip") as edit:
            self.assertTrue(LiveWatchWorker()._schedule_auto_edit(self.fixture.clip_id, threading.Event()))
            LiveWatchWorker._auto_edit_queue.join()
            edit.assert_not_called()

    def test_unavailable_ai_dependencies_fall_back_with_warnings(self) -> None:
        with self.fixture.factory() as connection:
            connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'ai_enabled'")
        original_import = builtins.__import__

        def missing_opencv(name, *args, **kwargs):
            if name == "cv2":
                raise ImportError("OpenCV indisponível")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=missing_opencv), \
                patch("app.services.ai_manager.AIManager.get_whisper_model", side_effect=RuntimeError("modelo indisponível")):
            response = self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={})
        self.assertEqual(response.status_code, 200, response.json)
        warnings = response.json["data"]["clip"]["auto_edit_warnings"]
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("Detecção facial" in warning for warning in warnings))
        self.assertTrue(any("Transcrição" in warning for warning in warnings))
        self.assertEqual(response.json["data"]["clip"]["status"], "edited")

    def test_incomplete_opencv_still_renders_vertical_video(self) -> None:
        with self.fixture.factory() as connection:
            connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'ai_enabled'")
        incomplete_cv2 = types.SimpleNamespace(data=types.SimpleNamespace(haarcascades="."))
        with patch.dict(sys.modules, {"cv2": incomplete_cv2}), \
                patch("app.services.ai_manager.AIManager.get_whisper_model", side_effect=RuntimeError("modelo indisponível")):
            response = self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={})
        self.assertEqual(response.status_code, 200, response.json)
        clip = response.json["data"]["clip"]
        self.assertIn("Detecção facial indisponível; usado fundo desfocado.", clip["auto_edit_warnings"])
        self.assertEqual(clip["status"], "edited")
        with self.fixture.factory() as connection:
            path = connection.execute(
                "SELECT edited_video_path FROM clips WHERE id = ?", (self.fixture.clip_id,)
            ).fetchone()[0]
        video = next(item for item in self._probe(path)["streams"] if item["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"]), (1080, 1920))

    def test_invalid_clip_and_overlapping_edit_are_explicit(self) -> None:
        self.assertEqual(self.fixture.client.post("/api/clips/999/auto-edit", json={}).status_code, 404)
        self.assertEqual(self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={"x": 1}).status_code, 400)
        auto_editor.AutoEditorService._active.add(self.fixture.clip_id)
        try:
            self.assertEqual(self.fixture.client.post(f"/api/clips/{self.fixture.clip_id}/auto-edit", json={}).status_code, 409)
        finally:
            auto_editor.AutoEditorService._active.discard(self.fixture.clip_id)


if __name__ == "__main__":
    unittest.main()
