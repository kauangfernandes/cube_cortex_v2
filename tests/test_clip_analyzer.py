"""Testes de enriquecimento individual e processamento sequencial."""

import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

from app.database import DatabaseManager, init_db
from app.routes import clips_routes
from app.services import ai_manager, clip_analyzer


class ClipAnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.factory = lambda: DatabaseManager(self.root / "test.db")
        with patch("app.database.DatabaseManager", self.factory):
            init_db()
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.source = self.raw / "clip.mp4"
        self.source.write_bytes(b"fixture")
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO channels (id, platform, channel_name) VALUES (1, 'kick', 'Ana')"
            )
            connection.executemany(
                """INSERT INTO clips (id, channel_id, source_type, file_path, title, duration_seconds,
                                      ai_summary, viral_score)
                   VALUES (?, 1, 'live', ?, ?, 20, ?, ?)""",
                [(1, str(self.source), "destaque na live", "", 0),
                 (2, str(self.source), "Jogando xadrez", "Resumo", 5),
                 (3, str(self.source), "Outro", "Resumo", 0)],
            )
        for module in (clip_analyzer, ai_manager, clips_routes):
            patcher = patch.object(module, "DatabaseManager", self.factory)
            patcher.start()
            self.addCleanup(patcher.stop)
        raw = patch.object(clip_analyzer, "CLIPS_RAW_DIR", self.raw)
        raw.start()
        self.addCleanup(raw.stop)
        self.app = Flask(__name__)
        self.app.register_blueprint(clips_routes.clips_bp)
        self.queue = clip_analyzer.ClipAnalysisQueue()
        queue = patch.object(clips_routes, "_clip_analysis_queue", self.queue)
        queue.start()
        self.addCleanup(queue.stop)
        self.client = self.app.test_client()

    def test_individual_transcribes_and_updates_metadata(self):
        model = SimpleNamespace(transcribe=lambda audio: (
            iter([SimpleNamespace(text="Vitória incrível! Consegui vencer.")]), None))
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "_get_active_profile", return_value="lite"), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([(1, 2, 0.9)], True)), \
                patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0.1] * 80), \
                patch.object(ai_manager.AIManager, "_whisper_audio", return_value=nullcontext("pcm")), \
                patch.object(ai_manager.AIManager, "get_whisper_model", return_value=model) as get_model:
            response = self.client.post("/api/clips/1/analyze")
        self.assertEqual(response.status_code, 200)
        get_model.assert_called_once_with("lite")
        clip = response.json["data"]["clip"]
        self.assertIn("Vitória incrível", clip["title"])
        self.assertIn("Vitória incrível", clip["description"])
        self.assertIn("Vitória incrível", clip["ai_summary"])
        self.assertIn("#kick", clip["hashtags"])
        self.assertGreater(clip["viral_score"], 0)
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id = 1").fetchone()
        self.assertEqual(row["title"], clip["title"])
        self.assertEqual(json.loads(row["hashtags_json"]), clip["hashtags"])
        self.assertEqual(row["viral_score"], clip["viral_score"])
        self.assertEqual(json.loads(row["score_breakdown_json"]), clip["score_breakdown"])
        self.assertEqual(row["suggested_title"], clip["suggested_title"])

    def test_analysis_uses_persisted_chat_for_this_clip(self):
        signals = {"duration_seconds": 20, "message_count": 40,
                   "reaction_count": 30, "peak_per_second": 5}
        with self.factory() as connection:
            connection.execute("UPDATE clips SET chat_signals_json=? WHERE id=1", (json.dumps(signals),))
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=False), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([], True)), \
                patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0] * 8 + [0.1] * 72):
            response = self.client.post("/api/clips/1/analyze")
        self.assertEqual(response.status_code, 200)
        clip = response.json["data"]["clip"]
        self.assertGreater(clip["score_breakdown"]["chat_score"], 0)
        self.assertEqual(clip["suggested_trim_start"], 1.75)
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips WHERE id=1").fetchone()
            self.assertEqual(row["suggested_trim_start"], clip["suggested_trim_start"])
            self.assertEqual(row["analysis_summary"], clip["analysis_summary"])

    def test_fallback_is_honest_and_missing_original_is_rejected(self):
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "_get_active_profile", return_value="lite"), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([(1, 2, 0.8)], True)), \
                patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0.1] * 80), \
                patch.object(ai_manager.AIManager, "get_whisper_model", side_effect=ImportError("whisper")):
            response = self.client.post("/api/clips/2/analyze")
        self.assertEqual(response.status_code, 200)
        result = response.json["data"]
        self.assertIn("Jogando xadrez", result["clip"]["title"])
        self.assertIn("não está disponível", result["clip"]["ai_summary"])
        self.assertIn("picos de energia", result["clip"]["ai_summary"])
        self.assertTrue(result["warnings"])
        with self.factory() as connection:
            connection.execute("UPDATE clips SET file_path = ? WHERE id = 1", (str(self.root / "outside.mp4"),))
        self.assertEqual(self.client.post("/api/clips/1/analyze").status_code, 404)
        self.assertEqual(self.client.post("/api/clips/999/analyze").status_code, 404)

    def test_repeated_fallback_does_not_duplicate_channel_name(self):
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=False), \
                patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0.1] * 80), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([(1, 2, 0.8)], True)):
            first = self.client.post("/api/clips/2/analyze").json["data"]["clip"]
            second = self.client.post("/api/clips/2/analyze").json["data"]["clip"]
        self.assertEqual(first["title"], "Ana: Jogando xadrez")
        self.assertEqual(second["title"], first["title"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_real_audio_analysis_without_whisper(self):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=128x72:rate=5",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "4",
             "-c:v", "mpeg4", "-c:a", "aac", str(self.source)],
            check=True, capture_output=True,
        )
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=False):
            response = self.client.post("/api/clips/1/analyze")
        self.assertEqual(response.status_code, 200)
        clip = response.json["data"]["clip"]
        self.assertIn("áudio", clip["ai_summary"])
        self.assertGreaterEqual(clip["viral_score"], 0)
        self.assertLessEqual(clip["viral_score"], 10)

    def test_batch_is_sequential_reports_errors_and_conflicts(self):
        entered = threading.Event()
        release = threading.Event()
        order = []

        def analyze(_service, clip_id):
            order.append(clip_id)
            if clip_id == 1:
                entered.set()
                self.assertTrue(release.wait(5))
            if clip_id == 2:
                raise ValueError("arquivo inválido")
            return {"id": clip_id, "analysis_warnings": []}

        with patch.object(clip_analyzer.ClipAnalyzerService, "analyze_and_enrich_clip", analyze):
            try:
                response = self.client.post("/api/clips/analyze-batch", json={"clip_ids": [1, 2, 3, 1]})
                self.assertEqual(response.status_code, 202)
                self.assertTrue(entered.wait(2))
                status = self.client.get("/api/clips/analyze-batch/status").json["data"]
                self.assertEqual((status["running"], status["total"], status["completed"]), (True, 3, 0))
                self.assertEqual(self.client.post("/api/clips/3/analyze").status_code, 409)
                self.assertEqual(self.client.post("/api/clips/analyze-batch", json={"clip_ids": [3]}).status_code, 409)
            finally:
                release.set()
            deadline = time.monotonic() + 5
            while self.queue.status()["running"] and time.monotonic() < deadline:
                time.sleep(0.01)
            status = self.queue.status()
        self.assertFalse(status["running"])
        self.assertEqual(order, [1, 2, 3])
        self.assertEqual(status["completed"], 3)
        self.assertEqual(status["updated_ids"], [1, 3])
        self.assertEqual(status["failed"][0]["id"], 2)
        self.assertIn("arquivo inválido", status["failed"][0]["message"])

    def test_pending_query_and_invalid_requests(self):
        with patch.object(self.queue, "start", return_value={"running": True}) as start:
            response = self.client.post("/api/clips/analyze-batch", json={"only_unscored": True})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(set(start.call_args.args[0]), {1, 3})
        for payload in ({}, {"clip_ids": []}, {"clip_ids": [True]}, {"clip_ids": [0]},
                        {"clip_ids": [1], "only_unscored": True}, {"only_unscored": False}):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post("/api/clips/analyze-batch", json=payload).status_code, 400)

    def test_delete_clips_preserves_shared_files_and_removes_publications(self):
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO publications (clip_id, platform) VALUES (1, 'youtube')"
            )
        with patch.object(clips_routes, "CLIPS_RAW_DIR", self.raw):
            response = self.client.post("/api/clips/bulk-delete", json={"clip_ids": [1, 2, 1]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["data"]["deleted_clip_ids"], [1, 2])
            self.assertTrue(self.source.exists())
            with self.factory() as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM publications").fetchone()[0], 0)
            self.assertEqual(self.client.delete("/api/clips/3").status_code, 200)
            self.assertFalse(self.source.exists())
            self.assertEqual(self.client.delete("/api/clips/3").status_code, 404)

    def test_delete_rejects_invalid_missing_and_unsafe_clips_without_changes(self):
        self.assertEqual(self.client.post("/api/clips/bulk-delete", json={"clip_ids": [True]}).status_code, 400)
        with patch.object(clips_routes, "CLIPS_RAW_DIR", self.raw):
            self.assertEqual(self.client.post("/api/clips/bulk-delete", json={"clip_ids": [1, 999]}).status_code, 404)
            with self.factory() as connection:
                connection.execute("UPDATE clips SET file_path = ? WHERE id = 2", (str(self.root / "outside.mp4"),))
            self.assertEqual(self.client.post("/api/clips/bulk-delete", json={"clip_ids": [1, 2]}).status_code, 500)
        self.assertTrue(self.source.exists())
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0], 3)

    def test_delete_refuses_while_analysis_is_running(self):
        with self.queue.reserve():
            response = self.client.delete("/api/clips/1")
        self.assertEqual(response.status_code, 409)
        self.assertTrue(self.source.exists())

    def test_delete_refuses_publishing_clip(self):
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO publications (clip_id, platform, status) VALUES (1, 'youtube', 'publishing')"
            )
        response = self.client.delete("/api/clips/1")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["error"]["code"], "publication_in_progress")
        self.assertTrue(self.source.exists())

    def test_delete_rolls_back_after_file_removal_failure(self):
        second = self.raw / "z-second.mp4"
        second.write_bytes(b"second")
        with self.factory() as connection:
            connection.execute("UPDATE clips SET file_path = ? WHERE id = 2", (str(second),))
        unlink = Path.unlink

        def fail_second(path, *args, **kwargs):
            if path == second:
                raise OSError("arquivo bloqueado")
            return unlink(path, *args, **kwargs)

        with patch.object(clips_routes, "CLIPS_RAW_DIR", self.raw), patch.object(Path, "unlink", fail_second):
            response = self.client.post("/api/clips/bulk-delete", json={"clip_ids": [1, 2, 3]})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.source.read_bytes(), b"fixture")
        self.assertEqual(second.read_bytes(), b"second")
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
