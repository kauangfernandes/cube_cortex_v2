"""Testes de coordenadas, esquema e renderização de gameplay."""

import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from app.database import DatabaseManager, init_db
from app.engines import video_engine
from app.engines.gameplay_frame_composer import compose_gameplay_video, crop_pixels, display_dimensions, gameplay_filter
from app.providers.base_provider import MediaContext
from app.routes import clips_routes, studio_routes
from app.services import auto_editor, gameplay_capture, live_watch_worker


class GameplayFrameComposerTests(unittest.TestCase):
    def test_crop_pixels_converts_normalized_coordinates(self):
        self.assertEqual(crop_pixels({"x": 0.1, "y": 0.25, "w": 0.3, "h": 0.5}, 1920, 1080),
                         (576, 540, 192, 270))
        with self.assertRaises(ValueError):
            crop_pixels({"x": 0.9, "y": 0, "w": 0.2, "h": 1}, 1920, 1080)
        areas = {"cam_rect": {"x": 0.1, "y": 0.25, "w": 0.3, "h": 0.5},
                 "gameplay_rect": {"x": 0, "y": 0, "w": 1, "h": 1}, "split_ratio": 0.35}
        filters = gameplay_filter(areas, 1920, 1080)
        self.assertIn("crop=576:540:192:270:exact=1", filters)
        self.assertIn("scale=1080:672:", filters)
        self.assertIn("scale=1080:1248:", filters)
        self.assertEqual(display_dimensions({"width": 1920, "height": 1080,
                                             "side_data_list": [{"rotation": -90}]}), (1080, 1920))

    def test_layout_columns_are_persistent_and_migrations_are_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = lambda: DatabaseManager(Path(directory) / "test.db")
            with patch("app.database.DatabaseManager", factory):
                init_db()
                init_db()
            layout = json.dumps({"enabled": True, "split_ratio": 0.35})
            areas = json.dumps({"capture_style": "gameplay"})
            with factory() as connection:
                channel_id = connection.execute(
                    "INSERT INTO channels (platform, gameplay_layout_json) VALUES ('youtube', ?)", (layout,)
                ).lastrowid
                clip_id = connection.execute(
                    "INSERT INTO clips (channel_id, source_type, file_path, frame_areas_json, edited_file_path) "
                    "VALUES (?, 'vod', ?, ?, ?)",
                    (channel_id, "clips_raw/original.mp4", areas, "clips_edited/vertical.mp4"),
                ).lastrowid
            with factory() as connection:
                channel = connection.execute(
                    "SELECT gameplay_layout_json FROM channels WHERE id = ?", (channel_id,)
                ).fetchone()
                clip = connection.execute(
                    "SELECT file_path, frame_areas_json, edited_file_path FROM clips WHERE id = ?", (clip_id,)
                ).fetchone()
            self.assertEqual(channel["gameplay_layout_json"], layout)
            self.assertEqual(tuple(clip), ("clips_raw/original.mp4", areas, "clips_edited/vertical.mp4"))

    def test_legacy_channel_rebuild_preserves_existing_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = lambda: DatabaseManager(Path(directory) / "legacy.db")
            with factory() as connection:
                connection.execute(
                    """CREATE TABLE channels (
                        id INTEGER PRIMARY KEY,
                        platform TEXT CHECK (platform IN ('youtube', 'twitch')),
                        channel_url TEXT, channel_handle TEXT, channel_name TEXT, avatar_url TEXT,
                        gameplay_crop_json TEXT, facecam_crop_json TEXT, gameplay_layout_json TEXT,
                        is_live INTEGER NOT NULL DEFAULT 0, current_stream_url TEXT,
                        last_checked_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )"""
                )
                connection.execute(
                    "INSERT INTO channels (platform, gameplay_layout_json) VALUES ('youtube', ?)",
                    ('{"enabled":true}',),
                )
            with patch("app.database.DatabaseManager", factory):
                init_db()
            with factory() as connection:
                row = connection.execute("SELECT gameplay_layout_json FROM channels").fetchone()
            self.assertEqual(row["gameplay_layout_json"], '{"enabled":true}')

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg e ffprobe necessários")
    def test_composition_keeps_original_and_creates_vertical_derivative(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "clips_raw" / "source.mp4"
            source.parent.mkdir()
            output = root / "clips_edited" / "vertical.mp4"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "testsrc2=s=320x180:r=3:d=1", "-c:v", "libx264", str(source)],
                check=True, capture_output=True, timeout=30,
            )
            original = source.read_bytes()
            areas = {"cam_rect": {"x": 0, "y": 0, "w": 0.3, "h": 0.3},
                     "gameplay_rect": {"x": 0, "y": 0, "w": 1, "h": 1}, "split_ratio": 0.35}
            compose_gameplay_video(source, output, areas)
            self.assertEqual(source.read_bytes(), original)
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=width,height", "-of", "json", str(output)],
                check=True, capture_output=True, text=True, timeout=30,
            )
            stream = json.loads(probe.stdout)["streams"][0]
            self.assertEqual((stream["width"], stream["height"]), (1080, 1920))


class CaptureVariantTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.raw = self.root / "clips_raw"
        self.edited = self.root / "clips_edited"
        self.thumbs = self.root / "thumbnails"
        self.raw.mkdir()
        self.edited.mkdir()
        self.thumbs.mkdir()
        self.source = self.raw / "original.mp4"
        self.source.write_bytes(b"original")
        self.previous_edit = self.edited / "existing.mp4"
        self.previous_edit.write_bytes(b"existing edit")
        self.factory = lambda: DatabaseManager(self.root / "test.db")
        with patch("app.database.DatabaseManager", self.factory):
            init_db()
        for module, name, value in (
            (studio_routes, "DatabaseManager", self.factory),
            (clips_routes, "DatabaseManager", self.factory),
            (gameplay_capture, "DatabaseManager", self.factory),
            (live_watch_worker, "DatabaseManager", self.factory),
            (gameplay_capture, "CLIPS_RAW_DIR", self.raw),
            (gameplay_capture, "CLIPS_EDITED_DIR", self.edited),
            (live_watch_worker, "CLIPS_RAW_DIR", self.raw),
            (live_watch_worker, "THUMBS_DIR", self.thumbs),
            (clips_routes, "CLIPS_RAW_DIR", self.raw),
            (clips_routes, "CLIPS_EDITED_DIR", self.edited),
            (clips_routes, "STORAGE_DIR", self.root),
            (clips_routes, "_MEDIA_DIRECTORIES", {"clips_raw": self.raw, "clips_edited": self.edited}),
        ):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.factory() as connection:
            self.channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_name, channel_handle) VALUES ('youtube', 'Canal', 'creator')"
            ).lastrowid
            self.clip_id = connection.execute(
                "INSERT INTO clips (channel_id, source_type, title, file_path, edited_video_path, edited_file_path) "
                "VALUES (?, 'live', 'Original', ?, ?, ?)",
                (self.channel_id, str(self.source), str(self.previous_edit), str(self.previous_edit)),
            ).lastrowid
        self.areas = {"cam_rect": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.3},
                      "gameplay_rect": {"x": 0, "y": 0, "w": 1, "h": 1}, "split_ratio": 0.35}
        app = Flask(__name__)
        app.register_blueprint(studio_routes.studio_bp)
        app.register_blueprint(clips_routes.clips_bp)
        self.client = app.test_client()

    def test_channel_preset_is_validated_and_disabled_layout_is_ignored(self):
        url = f"/api/studio/channels/{self.channel_id}/gameplay-layout"
        self.assertIsNone(self.client.get(url).json["data"]["layout"])
        response = self.client.post(url, json={"enabled": True, **self.areas})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(url).json["data"]["layout"]["cam_rect"], self.areas["cam_rect"])
        self.assertEqual(self.client.post(url, json={
            "enabled": True, **self.areas, "cam_rect": {"x": 0.9, "y": 0, "w": 0.2, "h": 1},
        }).status_code, 400)
        self.assertEqual(self.client.post(url, json={"enabled": False, **self.areas}).status_code, 200)
        with self.factory() as connection:
            self.assertIsNone(gameplay_capture.channel_frame_areas(connection, self.channel_id))

    def test_manual_capture_uses_enabled_channel_preset(self):
        self.client.post(f"/api/studio/channels/{self.channel_id}/gameplay-layout",
                         json={"enabled": True, **self.areas})
        payload = {
            "source_url": "https://example.test/video", "source_type": "vod", "title": "Original",
            "start_sec": 0, "end_sec": 1, "channel_id": self.channel_id,
        }
        with patch.object(studio_routes._video_engine, "create_manual_clip", return_value={"id": self.clip_id}), \
             patch.object(studio_routes._live_engine.watch_worker, "_schedule_auto_edit", return_value=True) as schedule:
            response = self.client.post("/api/studio/clip/manual", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["data"]["media"]["frame_areas"]["cam_rect"], self.areas["cam_rect"])
        schedule.assert_called_once()

    def test_composition_attaches_variant_without_replacing_existing_edit(self):
        normalized = gameplay_capture.normalize_frame_areas(self.areas)
        serialized = json.dumps(normalized)
        with self.factory() as connection:
            connection.execute("UPDATE clips SET frame_areas_json = ? WHERE id = ?", (serialized, self.clip_id))

        def render(source, output, areas):
            self.assertEqual(source, self.source.resolve())
            self.assertEqual(areas, normalized)
            output.write_bytes(b"variant")
            return output

        with patch.object(gameplay_capture, "compose_gameplay_video", side_effect=render):
            output = gameplay_capture.compose_clip(self.clip_id, serialized)
        with self.factory() as connection:
            changed = gameplay_capture.normalize_frame_areas({**self.areas, "split_ratio": 0.5})
            connection.execute("UPDATE clips SET frame_areas_json = ? WHERE id = ?",
                               (json.dumps(changed), self.clip_id))
        clip = self.client.get("/api/clips").json["data"]["clips"][0]
        self.assertEqual(clip["title"], "Original")
        self.assertEqual(clip["media"]["original_video"], "/media/clips_raw/original.mp4")
        self.assertEqual(clip["media"]["edited_video"], "/media/clips_edited/existing.mp4")
        self.assertEqual(clip["layout_clip"], {
            "path": str(output), "url": f"/media/clips_edited/{output.name}",
            "preset": normalized, "width": 1080, "height": 1920,
        })
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(self.previous_edit.read_bytes(), b"existing edit")

    def test_removing_clip_removes_variant_without_deleting_shared_files(self):
        variant = self.edited / "variant.mp4"
        variant.write_bytes(b"variant")
        with self.factory() as connection:
            connection.execute(
                "UPDATE clips SET layout_video_path = ?, layout_preset_json = ? WHERE id = ?",
                (str(variant), json.dumps(self.areas), self.clip_id),
            )
            connection.execute(
                "INSERT INTO clips (source_type, file_path) VALUES ('live', ?)", (str(self.source),)
            )
        self.assertEqual(self.client.delete(f"/api/clips/{self.clip_id}").status_code, 200)
        self.assertFalse(variant.exists())
        self.assertFalse(self.previous_edit.exists())
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_no_layout_leaves_original_and_variant_unchanged(self):
        clip = self.client.get("/api/clips").json["data"]["clips"][0]
        self.assertIsNone(clip["layout_clip"])
        self.assertEqual(clip["media"]["original_video"], "/media/clips_raw/original.mp4")
        with self.assertRaises(ValueError):
            gameplay_capture.compose_clip(self.clip_id)
        with patch.object(gameplay_capture, "compose_gameplay_video") as render:
            worker = live_watch_worker.LiveWatchWorker()
            self.assertTrue(worker._schedule_auto_edit(self.clip_id, threading.Event()))
            render.assert_not_called()
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_composition_failure_keeps_original_and_reports_error(self):
        with self.factory() as connection:
            connection.execute("UPDATE clips SET frame_areas_json = ? WHERE id = ?",
                               (json.dumps(self.areas), self.clip_id))
        with patch.object(gameplay_capture, "compose_gameplay_video", side_effect=OSError("FFmpeg indisponível")):
            worker = live_watch_worker.LiveWatchWorker()
            self.assertTrue(worker._schedule_auto_edit(self.clip_id, threading.Event()))
            live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
        clip = self.client.get("/api/clips").json["data"]["clips"][0]
        self.assertEqual(clip["gameplay_render_status"], "failed")
        self.assertIn("FFmpeg indisponível", clip["gameplay_render_error"])
        self.assertIsNone(clip["layout_clip"])
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(self.previous_edit.read_bytes(), b"existing edit")

    def test_automatic_capture_composes_variant_even_with_auto_editor_enabled(self):
        response = self.client.post(f"/api/studio/channels/{self.channel_id}/gameplay-layout",
                                    json={"enabled": True, **self.areas})
        self.assertEqual(response.status_code, 200)
        with self.factory() as connection:
            connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'auto_edit_on_capture'")
        context = MediaContext(
            "youtube", "live", "live-id", "Live", "Canal", "creator", "",
            "https://example.test/live", True, 0, False, {},
        )

        def capture(command, _stop, _timeout):
            if command[0] == "ffprobe":
                return "30"
            Path(command[-1]).write_bytes(b"capture")
            return ""

        def render(_source, output, _areas):
            output.write_bytes(b"variant")
            return output

        metadata = {"viral_score": 5, "description": "", "ai_summary": "", "hashtags": []}
        with patch.object(live_watch_worker, "run_capture_command", side_effect=capture), \
             patch.object(gameplay_capture, "compose_gameplay_video", side_effect=render), \
             patch.object(auto_editor.AutoEditorService, "auto_edit_clip") as auto_edit:
            clip = live_watch_worker.save_live_clip(
                context, self.source, 0, 30, threading.Event(), "Live", threading.Lock(),
                automatic=True, metadata=metadata,
            )
            worker = live_watch_worker.LiveWatchWorker()
            self.assertTrue(worker._schedule_auto_edit(clip["id"], threading.Event()))
            live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
            auto_edit.assert_called_once()
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id = ?", (clip["id"],)).fetchone()
        self.assertEqual(row["gameplay_render_status"], "done")
        self.assertEqual(Path(row["file_path"]).read_bytes(), b"capture")
        self.assertEqual(Path(row["layout_video_path"]).read_bytes(), b"variant")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg e ffprobe necessários")
class GameplayCaptureFlowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.raw = self.root / "clips_raw"
        self.edited = self.root / "clips_edited"
        self.thumbs = self.root / "thumbnails"
        self.chunks = self.root / "chunks"
        for directory in (self.raw, self.edited, self.thumbs, self.chunks):
            directory.mkdir()
        self.factory = lambda: DatabaseManager(self.root / "test.db")
        with patch("app.database.DatabaseManager", self.factory):
            init_db()
        for module in (studio_routes, clips_routes, live_watch_worker, gameplay_capture, auto_editor, video_engine):
            patcher = patch.object(module, "DatabaseManager", self.factory)
            patcher.start()
            self.addCleanup(patcher.stop)
        for module, name, value in (
            (gameplay_capture, "CLIPS_RAW_DIR", self.raw),
            (gameplay_capture, "CLIPS_EDITED_DIR", self.edited),
            (live_watch_worker, "CLIPS_RAW_DIR", self.raw),
            (live_watch_worker, "THUMBS_DIR", self.thumbs),
            (auto_editor, "CLIPS_RAW_DIR", self.raw),
            (auto_editor, "CLIPS_EDITED_DIR", self.edited),
            (auto_editor, "THUMBS_DIR", self.thumbs),
            (auto_editor, "CHUNKS_DIR", self.chunks),
            (video_engine, "CLIPS_RAW_DIR", self.raw),
            (video_engine, "CLIPS_EDITED_DIR", self.edited),
            (clips_routes, "CLIPS_RAW_DIR", self.raw),
            (clips_routes, "CLIPS_EDITED_DIR", self.edited),
            (clips_routes, "STORAGE_DIR", self.root),
            (clips_routes, "_MEDIA_DIRECTORIES", {"clips_raw": self.raw, "clips_edited": self.edited}),
        ):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.source = self.raw / "original.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc2=s=320x180:r=3:d=1", "-c:v", "libx264", str(self.source)],
            check=True, capture_output=True, timeout=30,
        )
        self.original = self.source.read_bytes()
        self.areas = {"cam_rect": {"x": 0, "y": 0, "w": 0.3, "h": 0.3},
                      "gameplay_rect": {"x": 0, "y": 0, "w": 1, "h": 1}, "split_ratio": 0.35}
        with self.factory() as connection:
            self.channel_id = connection.execute(
                "INSERT INTO channels (platform, channel_handle, current_stream_url) VALUES ('youtube', 'creator', ?)",
                ("https://example.test/live",),
            ).lastrowid
        app = Flask(__name__)
        app.register_blueprint(studio_routes.studio_bp)
        app.register_blueprint(clips_routes.clips_bp)
        self.client = app.test_client()

    def create_manual(self, **_kwargs):
        with self.factory() as connection:
            clip_id = connection.execute(
                "INSERT INTO clips (channel_id, source_type, file_path, duration_seconds) VALUES (?, 'vod', ?, 1)",
                (self.channel_id, str(self.source)),
            ).lastrowid
        return {"id": clip_id}

    def assert_vertical(self, path):
        stream = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "json", str(path)],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout)["streams"][0]
        self.assertEqual((stream["width"], stream["height"]), (1080, 1920))

    def test_manual_capture_saves_preset_and_composes_original_in_background(self):
        url = f"/api/studio/channels/{self.channel_id}/gameplay-layout"
        saved = self.client.post(url, json={"enabled": True, **self.areas})
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(self.client.get(url).json["data"]["layout"]["split_ratio"], 0.35)
        invalid = self.client.post(url, json={"enabled": True, **self.areas, "cam_rect": {"x": -1}})
        self.assertEqual(invalid.status_code, 400)
        with patch.object(studio_routes._video_engine, "create_manual_clip", side_effect=self.create_manual):
            response = self.client.post("/api/studio/clip/manual", json={
                "source_url": "https://example.test/video", "source_type": "vod", "title": "Teste",
                "start_sec": 0, "end_sec": 1, "channel_id": self.channel_id,
                "capture_style": "gameplay", "frame_areas": self.areas,
            })
            self.assertEqual(response.status_code, 201, response.json)
            clip_id = response.json["data"]["id"]
            live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        self.assertEqual(json.loads(row["frame_areas_json"])["capture_style"], "gameplay")
        self.assertEqual(row["file_path"], str(self.source))
        self.assertEqual(row["edited_video_path"], row["edited_file_path"])
        self.assertEqual(row["gameplay_render_status"], "done")
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assert_vertical(row["edited_file_path"])
        changed = {**self.areas, "split_ratio": 0.4}
        rerendered = self.client.post(f"/api/clips/{clip_id}/compose-gameplay", json=changed)
        self.assertEqual(rerendered.status_code, 200, rerendered.json)
        self.assertEqual(rerendered.json["data"]["clip"]["media"]["frame_areas"]["split_ratio"], 0.4)
        self.assertEqual(self.source.read_bytes(), self.original)
        edited = self.client.post(f"/api/clips/{clip_id}/render-composition", json={
            "gameplay_crop": self.areas["gameplay_rect"], "facecam_crop": self.areas["cam_rect"],
            "split_ratio": 0.4, "trim_start": 0, "trim_end": 0.8,
        })
        self.assertEqual(edited.status_code, 200, edited.json)
        self.assertEqual(edited.json["data"]["clip"]["media"]["frame_areas"]["split_ratio"], 0.4)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_automatic_capture_snapshots_channel_layout(self):
        self.client.post(f"/api/studio/channels/{self.channel_id}/gameplay-layout",
                         json={"enabled": True, **self.areas})
        context = MediaContext(
            "youtube", "live", "live-id", "Live", "Creator", "creator", "",
            "https://example.test/live", True, 0, False, {},
        )

        def capture(command, _stop, _timeout):
            if command[0] == "ffprobe":
                return "30"
            target = Path(command[-1])
            if target.suffix == ".jpg":
                target.write_bytes(b"thumbnail")
            else:
                shutil.copyfile(self.source, target)
            return ""

        metadata = {"viral_score": 5, "description": "", "ai_summary": "", "hashtags": []}
        with patch.object(live_watch_worker, "run_capture_command", side_effect=capture):
            clip = live_watch_worker.save_live_clip(
                context, self.source, 0, 30, threading.Event(), "Live", threading.Lock(),
                automatic=True, metadata=metadata,
            )
        worker = live_watch_worker.LiveWatchWorker()
        worker._schedule_auto_edit(clip["id"], threading.Event())
        live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id = ?", (clip["id"],)).fetchone()
        self.assertEqual(json.loads(row["frame_areas_json"])["split_ratio"], 0.35)
        self.assertEqual(Path(row["file_path"]).read_bytes(), self.original)
        self.assertEqual(row["gameplay_render_status"], "done")
        self.assert_vertical(row["edited_file_path"])

    def test_real_manual_capture_preserves_complete_source_frame(self):
        with patch.object(video_engine.AIManager, "score_clip", return_value=0):
            response = self.client.post("/api/studio/clip/manual", json={
                "source_url": str(self.source), "source_type": "vod", "title": "Original",
                "start_sec": 0, "end_sec": 1, "channel_id": self.channel_id,
                "capture_style": "gameplay", "frame_areas": self.areas,
            })
            self.assertEqual(response.status_code, 201, response.json)
            live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id = ?", (response.json["data"]["id"],)).fetchone()
        original = Path(row["file_path"])
        self.assertTrue(original.is_relative_to(self.raw))
        dimensions = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "json", str(original)],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout)["streams"][0]
        self.assertEqual((dimensions["width"], dimensions["height"]), (320, 180))
        self.assertEqual(row["gameplay_render_status"], "done", row["gameplay_render_error"])
        self.assert_vertical(row["edited_file_path"])

    def test_autoedit_keeps_gameplay_layout_and_original(self):
        with self.factory() as connection:
            connection.execute("UPDATE app_settings SET value = '1' WHERE key = 'auto_edit_on_capture'")
        with patch.object(studio_routes._video_engine, "create_manual_clip", side_effect=self.create_manual):
            response = self.client.post("/api/studio/clip/manual", json={
                "source_url": "https://example.test/video", "source_type": "vod", "title": "Teste",
                "start_sec": 0, "end_sec": 1, "channel_id": self.channel_id,
                "capture_style": "gameplay", "frame_areas": self.areas,
            })
            self.assertEqual(response.status_code, 201, response.json)
            live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id = ?", (response.json["data"]["id"],)).fetchone()
        self.assertEqual(row["gameplay_render_status"], "done", row["gameplay_render_error"])
        self.assertEqual(Path(row["file_path"]).read_bytes(), self.original)
        self.assertEqual(row["edited_video_path"], row["edited_file_path"])
        self.assert_vertical(row["edited_file_path"])

    def test_frame_endpoint_extracts_png_from_selected_content(self):
        context = MediaContext(
            "youtube", "vod", "video-id", "Vídeo", "Creator", "creator", "",
            "https://example.test/video", False, 1, False, {},
        )
        with patch.dict(studio_routes._searched_contexts, {(self.channel_id, "vod"): context}, clear=True), \
                patch.object(studio_routes, "resolve_stream", return_value=[str(self.source)]):
            response = self.client.get(f"/api/studio/channels/{self.channel_id}/gameplay-frame?kind=vod")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_background_failure_preserves_raw_and_exposes_error(self):
        with patch.object(studio_routes._video_engine, "create_manual_clip", side_effect=self.create_manual), \
                patch.object(gameplay_capture, "compose_gameplay_video", side_effect=RuntimeError("falha de teste")):
            response = self.client.post("/api/studio/clip/manual", json={
                "source_url": "https://example.test/video", "source_type": "vod", "title": "Teste",
                "start_sec": 0, "end_sec": 1, "channel_id": self.channel_id,
                "capture_style": "gameplay", "frame_areas": self.areas,
            })
            self.assertEqual(response.status_code, 201, response.json)
            clip_id = response.json["data"]["id"]
            live_watch_worker.LiveWatchWorker._auto_edit_queue.join()
        status = self.client.get(f"/api/clips/{clip_id}/gameplay-status")
        self.assertEqual(status.json["data"]["clip"]["gameplay_render_status"], "failed")
        self.assertIn("falha de teste", status.json["data"]["clip"]["gameplay_render_error"])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_superseded_job_cannot_replace_newer_edit(self):
        areas = json.dumps({**self.areas, "capture_style": "gameplay"})
        with self.factory() as connection:
            clip_id = connection.execute(
                "INSERT INTO clips (channel_id, source_type, file_path, frame_areas_json, gameplay_render_job_id) "
                "VALUES (?, 'vod', ?, ?, 'old')", (self.channel_id, str(self.source), areas)
            ).lastrowid
        real_compose = gameplay_capture.compose_gameplay_video

        def supersede(source, output, frame_areas):
            real_compose(source, output, frame_areas)
            with self.factory() as connection:
                connection.execute("UPDATE clips SET gameplay_render_job_id = 'new' WHERE id = ?", (clip_id,))

        with patch.object(gameplay_capture, "compose_gameplay_video", side_effect=supersede):
            with self.assertRaises(RuntimeError):
                gameplay_capture.compose_clip(clip_id, areas, "old")
        with self.factory() as connection:
            row = connection.execute("SELECT edited_file_path, gameplay_render_job_id FROM clips WHERE id = ?",
                                     (clip_id,)).fetchone()
        self.assertIsNone(row["edited_file_path"])
        self.assertEqual(row["gameplay_render_job_id"], "new")
        self.assertEqual(list(self.edited.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
