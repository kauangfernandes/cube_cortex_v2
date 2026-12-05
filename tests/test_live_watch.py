"""Testes da captura de live e do ciclo de vigilância."""

import json
import io
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
from flask import Flask

from app.database import DatabaseManager, init_db
from app.engines.live_engine import LiveEngine
from app.engines import video_engine
from app.providers.base_provider import MediaContext
from app.routes import clips_routes, services_routes, studio_routes
from app.services import ai_manager, chat_analyzer, live_watch_worker, resource_monitor


def live_context() -> MediaContext:
    return MediaContext(
        platform="twitch", content_type="live", media_id="1", title="Live",
        channel_name="Canal", channel_handle="canal", avatar_url="",
        stream_or_video_url="https://twitch.tv/canal", is_live=True,
        duration_seconds=0, chat_available=True, raw_metadata={},
    )


class LiveWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        factory = lambda: DatabaseManager(self.root / "test.db")
        with patch("app.database.DatabaseManager", factory):
            init_db()
        for module in (live_watch_worker,):
            patcher = patch.object(module, "DatabaseManager", factory)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("CHUNKS_DIR", "CLIPS_RAW_DIR", "THUMBS_DIR"):
            directory = self.root / name
            directory.mkdir()
            patcher = patch.object(live_watch_worker, name, directory)
            patcher.start()
            self.addCleanup(patcher.stop)
        with factory() as connection:
            connection.execute(
                "INSERT INTO channels (platform, channel_handle, current_stream_url) VALUES (?, ?, ?)",
                ("twitch", "canal", "https://twitch.tv/canal"),
            )
        self.factory = factory

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg indisponível")
    def test_konva_frames_and_thumbnail_save_routes(self) -> None:
        raw = self.root / "CLIPS_RAW_DIR"
        edited = self.root / "edited"
        thumbs = self.root / "THUMBS_DIR"
        edited.mkdir()
        source = raw / "clip.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=128x72:rate=5", "-t", "3", "-c:v", "mpeg4", str(source)],
                       check=True, capture_output=True)
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO clips (id, channel_id, source_type, title, file_path, duration_seconds) "
                "VALUES (7, 1, 'live', 'Teste', ?, 3)", (str(source),))
        app = Flask(__name__)
        app.register_blueprint(clips_routes.clips_bp)
        app.register_blueprint(services_routes.services_bp)
        with patch.object(clips_routes, "DatabaseManager", self.factory), \
                patch.object(clips_routes, "CLIPS_RAW_DIR", raw), \
                patch.object(clips_routes, "CLIPS_EDITED_DIR", edited), \
                patch.object(clips_routes, "THUMBS_DIR", thumbs), \
                patch.object(clips_routes, "STORAGE_DIR", self.root), \
                patch.object(clips_routes, "_MEDIA_DIRECTORIES",
                             {"CLIPS_RAW_DIR": raw, "edited": edited, "THUMBS_DIR": thumbs}):
            client = app.test_client()
            response = client.get("/api/editor/frames/7")
            self.assertEqual(response.status_code, 200)
            frames = response.json["data"]["frames"]
            self.assertGreaterEqual(len(frames), 2)
            self.assertTrue(all(frame["data_url"].startswith("data:image/jpeg;base64,") for frame in frames))
            self.assertEqual(client.get("/api/editor/frames/999").status_code, 404)
            with patch.object(clips_routes.subprocess, "run", side_effect=FileNotFoundError):
                self.assertEqual(client.get("/api/editor/frames/7").status_code, 503)
            self.assertEqual(client.post("/api/editor/thumbnail/7", data={
                "video": (io.BytesIO(b"video"), "clip.mp4")}).status_code, 400)
            upload = client.post("/api/editor/thumbnail/7", data={
                "thumbnail": (io.BytesIO(b"jpeg test"), "thumbnail.jpg")})
            self.assertEqual(upload.status_code, 200)
            self.assertEqual(upload.json["data"]["kind"], "thumbnail")
            with self.factory() as connection:
                row = connection.execute("SELECT thumbnail_path, status FROM clips WHERE id = 7").fetchone()
            self.assertTrue(Path(row["thumbnail_path"]).is_file())
            self.assertEqual(row["status"], "edited")
            png_upload = client.post("/api/clips/7/save-edited", data={
                "thumbnail": (io.BytesIO(b"png test"), "thumbnail.png")})
            self.assertEqual(png_upload.status_code, 200)
            self.assertTrue(png_upload.json["data"]["media_url"].endswith(".png"))
            with self.factory() as connection:
                row = connection.execute("SELECT thumbnail_path, thumbnail_is_edited FROM clips WHERE id = 7").fetchone()
            self.assertEqual(Path(row["thumbnail_path"]).suffix, ".png")
            self.assertEqual(row["thumbnail_is_edited"], 1)
            hashtag = client.post("/api/ferramentas/hashtags", json={
                "ferramenta": "thumbnail_imagem", "platform": "YT", "title": "Jogada incrível"})
            self.assertEqual(hashtag.status_code, 200)
            self.assertIn("platform_specific_tags", hashtag.json["data"])
            self.assertEqual(client.post("/api/ferramentas/hashtags", json={
                "ferramenta": "inválido", "platform": "YT", "title": "Teste"}).status_code, 400)
            with self.factory() as connection:
                connection.execute("UPDATE clips SET file_path = ? WHERE id = 7",
                                   (str(self.root / "fora.mp4"),))
            self.assertEqual(client.get("/api/editor/frames/7").status_code, 404)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_worker_creates_precise_clip_and_thumbnail_and_cleans_buffer(self) -> None:
        source = self.root / "sample.ts"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=128x72:rate=10", "-t", "45", "-c:v", "mpeg2video", str(source)],
            check=True, capture_output=True,
        )
        stop = threading.Event()
        calls = 0

        def capture(context, output, duration, signal):
            nonlocal calls
            calls += 1
            if calls == 1:
                shutil.copyfile(source, output)
                return 45.0
            else:
                signal.set()
                raise live_watch_worker.CaptureStopped()

        worker = live_watch_worker.LiveWatchWorker()
        with patch.object(live_watch_worker, "capture_segment", side_effect=capture), \
                patch.object(live_watch_worker.AIManager, "is_enabled", return_value=True), \
                patch.object(live_watch_worker.AIManager, "analyze_highlights", return_value=[
                    {"start": 12.0, "end": 14.0, "score": 0.9, "reason": "teste", "audio_score": 0.9},
                    {"start": 0.0, "end": 3.0, "score": 0.4, "reason": "baixo"},
                ]), \
                patch.object(live_watch_worker.ChatAnalyzer, "status", return_value={
                    "spikes": [{"start": time.time() - 35, "end": time.time() - 30, "score": 0.8}],
                    "recent_messages": [], "chat_warning": None}):
            worker._watch(live_context(), stop)
        status = worker.status()
        self.assertEqual((status["cycles"], status["clips_count"]), (1, 1))
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips").fetchone()
        self.assertEqual((row["source_type"], row["status"]), ("live", "captured"))
        self.assertIn("teste", row["ai_summary"])
        self.assertTrue(json.loads(row["hashtags_json"]))
        self.assertNotEqual(row["title"], "Live")
        self.assertEqual(row["viral_score"], 4.8)
        self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertTrue(Path(row["thumbnail_path"]).is_file())
        duration = float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", row["file_path"]], text=True,
        ).strip())
        self.assertGreaterEqual(duration, 25)
        self.assertLessEqual(duration, 30)
        self.assertEqual(list(live_watch_worker.CHUNKS_DIR.iterdir()), [])

    def test_offline_channel_stops_its_worker(self) -> None:
        engine = LiveEngine()
        live = live_context()
        offline = live_context()
        offline.is_live = False
        with patch.object(engine, "_update_channel_state"), \
                patch.object(engine.watch_worker, "reset_session") as reset, \
                patch.object(engine.watch_worker, "start_watching", return_value=True) as start, \
                patch.object(engine, "_worker_limit", return_value=2), \
                patch("app.engines.live_engine.ChatAnalyzer.is_enabled", return_value=False), \
                patch("app.engines.live_engine.AIManager.is_enabled", return_value=True):
            engine.switch_channel(live)
            engine.switch_channel(offline)
        reset.assert_called_once()
        start.assert_called_once_with(live)
        self.assertFalse(engine.is_live)

    def test_worker_retries_a_failed_segment_and_ignores_low_scores(self) -> None:
        class NoDelayEvent(threading.Event):
            def wait(self, timeout=None):
                return self.is_set()

        stop = NoDelayEvent()
        calls = 0

        def capture(context, output, duration, signal):
            nonlocal calls
            calls += 1
            if calls == 1:
                output.write_bytes(b"partial")
                raise subprocess.CalledProcessError(1, ["ffmpeg"])
            if calls == 2:
                output.write_bytes(b"valid")
                return 35.0
            signal.set()
            raise live_watch_worker.CaptureStopped()

        worker = live_watch_worker.LiveWatchWorker()
        with patch.object(live_watch_worker, "capture_segment", side_effect=capture), \
                patch.object(live_watch_worker.AIManager, "is_enabled", return_value=True), \
                patch.object(live_watch_worker.AIManager, "analyze_highlights", return_value=[
                    {"start": 0.0, "end": 1.0, "score": 0.2, "reason": "baixo"},
                ]), \
                patch.object(live_watch_worker.ChatAnalyzer, "is_enabled", return_value=True), \
                patch.object(live_watch_worker, "save_live_clip") as save:
            worker._watch(live_context(), stop)
        status = worker.status()
        self.assertEqual((calls, status["cycles"], status["clips_count"]), (3, 1, 0))
        self.assertIsNone(status["error"])
        self.assertIsNone(status["chat_warning"])
        save.assert_not_called()
        self.assertEqual(list(live_watch_worker.CHUNKS_DIR.iterdir()), [])

    def test_live_clips_keep_their_own_channel_identity(self) -> None:
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO channels (platform, channel_handle, current_stream_url) VALUES (?, ?, ?)",
                ("twitch", "outro", "https://twitch.tv/outro"),
            )
        first = live_context()
        second = MediaContext(**{**vars(first), "channel_handle": "outro",
                                 "channel_name": "Outro", "stream_or_video_url": "https://twitch.tv/outro"})

        def fake_ffmpeg(command, stop, timeout):
            Path(command[-1]).write_bytes(b"fixture")
            return ""

        with patch.object(live_watch_worker, "run_capture_command", side_effect=fake_ffmpeg):
            clips = [live_watch_worker.save_live_clip(
                item, self.root / "source.ts", 0, 20, threading.Event(),
                item.title, threading.Lock()) for item in (first, second)]
        self.assertEqual([(clip["channel_id"], clip["channel_name"]) for clip in clips],
                         [(1, "Canal"), (2, "Outro")])
        with self.factory() as connection:
            rows = connection.execute("SELECT channel_id FROM clips ORDER BY id").fetchall()
        self.assertEqual([row["channel_id"] for row in rows], [1, 2])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_worker_persists_audio_peak_without_optional_ai_dependencies(self) -> None:
        source = self.root / "sample.ts"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=128x72:rate=10", "-f", "lavfi", "-i",
             "aevalsrc=if(between(t\\,12\\,13)\\,0.8*sin(2*PI*440*t)\\,0.01*sin(2*PI*440*t)):s=16000",
             "-t", "45", "-c:v", "mpeg2video", "-c:a", "mp2", str(source)],
            check=True, capture_output=True,
        )
        stop = threading.Event()
        calls = 0
        persisted_before_next_capture = False

        def capture(context, output, duration, signal):
            nonlocal calls, persisted_before_next_capture
            calls += 1
            if calls == 1:
                shutil.copyfile(source, output)
                self.assertEqual(duration, 45)
                return 45.0
            signal.set()
            with self.factory() as connection:
                persisted_before_next_capture = (
                    connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0] == 1
                )
            raise live_watch_worker.CaptureStopped()

        worker = live_watch_worker.LiveWatchWorker()
        with patch.object(live_watch_worker, "capture_segment", side_effect=capture), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "_get_active_profile", return_value="auto"), \
                patch.object(ai_manager.AIManager, "get_whisper_model", side_effect=ImportError("faster_whisper")), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(live_watch_worker.ChatAnalyzer, "is_enabled", return_value=False), \
                patch.object(live_watch_worker, "save_live_clip", wraps=live_watch_worker.save_live_clip) as save:
            worker._watch(live_context(), stop)
        self.assertEqual(worker.status()["clips_count"], 1)
        self.assertTrue(persisted_before_next_capture)
        self.assertAlmostEqual(save.call_args.args[2], 4.0, delta=1.0)
        self.assertGreaterEqual(save.call_args.args[3] - save.call_args.args[2], 25)
        with self.factory() as connection:
            row = connection.execute("SELECT * FROM clips").fetchone()
        self.assertTrue(Path(row["file_path"]).is_file())
        self.assertEqual(Path(row["file_path"]).parent, live_watch_worker.CLIPS_RAW_DIR)
        self.assertEqual(row["status"], "captured")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_audio_fallback_ignores_silence_and_handles_model_load_failure(self) -> None:
        source = self.root / "silence.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "anullsrc=r=16000:cl=mono", "-t", "4", str(source)],
            check=True, capture_output=True,
        )
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "get_whisper_model", side_effect=RuntimeError("model load")), \
                patch.dict(sys.modules, {"cv2": None}):
            self.assertEqual(ai_manager.AIManager().analyze_highlights(source, "lite"), [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_audio_peak_survives_whisper_failures_and_supports_transcription(self) -> None:
        source = self.root / "peak.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "aevalsrc=if(between(t\\,4\\,5)\\,0.8*sin(2*PI*440*t)\\,0.01*sin(2*PI*440*t)):s=16000",
             "-t", "8", str(source)],
            check=True, capture_output=True,
        )

        def broken_segments():
            raise RuntimeError("erro durante transcrição")
            yield

        models = [
            RuntimeError("erro ao carregar modelo"),
            SimpleNamespace(transcribe=lambda path: (broken_segments(), None)),
            SimpleNamespace(transcribe=lambda path: (
                [SimpleNamespace(start=4.0, end=5.0, text="momento importante")], None)),
        ]
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager, "DatabaseManager", self.factory), \
                patch.dict(sys.modules, {"cv2": None, "faster_whisper": None}):
            missing = ai_manager.AIManager().analyze_highlights(source, "lite")
            self.assertTrue(any(item["reason"] == "pico de áudio" for item in missing))
            for model in models:
                with self.subTest(model=model):
                    if isinstance(model, Exception):
                        model_patch = patch.object(ai_manager.AIManager, "get_whisper_model", side_effect=model)
                    else:
                        model_patch = patch.object(ai_manager.AIManager, "get_whisper_model", return_value=model)
                    with model_patch:
                        highlights = ai_manager.AIManager().analyze_highlights(source, "lite")
                    self.assertTrue(any("pico de áudio" in item["reason"] for item in highlights))
                    self.assertGreaterEqual(float(highlights[0]["score"]), 0.6)
            self.assertIn("fala transcrita", highlights[0]["reason"])

    def test_audio_analysis_surfaces_ffmpeg_errors(self) -> None:
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(ai_manager.subprocess, "run",
                             side_effect=subprocess.CalledProcessError(1, ["ffprobe"])):
            with self.assertRaises(subprocess.CalledProcessError):
                ai_manager.AIManager().analyze_highlights(self.root / "missing.ts", "lite")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_whisper_receives_pcm_samples_and_temporary_wav_is_removed(self) -> None:
        import wave

        source = self.root / "input.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "sine=frequency=440:sample_rate=44100:duration=1", "-ac", "2", str(source)],
            check=True, capture_output=True,
        )
        real_run = subprocess.run
        created = []

        def capture_run(command, **kwargs):
            result = real_run(command, **kwargs)
            if command[0] == "ffmpeg" and command[-1].endswith("audio.wav"):
                created.append(Path(command[-1]))
                with wave.open(command[-1], "rb") as wav:
                    self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 1, 2))
            return result

        def transcribe(audio):
            self.assertIsInstance(audio, np.ndarray)
            self.assertEqual(audio.dtype, np.float32)
            self.assertEqual(len(audio), 16000)
            self.assertTrue(created[0].is_file())
            return iter([SimpleNamespace(start=0.1, end=0.5, text="momento")]), None

        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(ai_manager.AIManager, "get_whisper_model",
                             return_value=SimpleNamespace(transcribe=transcribe)), \
                patch.object(ai_manager.subprocess, "run", side_effect=capture_run):
            transcript = []
            ai_manager.AIManager().analyze_highlights(source, "lite", transcript=transcript)
        self.assertEqual(transcript[0]["text"], "momento")
        self.assertFalse(created[0].exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_video_without_audio_still_returns_scene_changes(self) -> None:
        source = self.root / "silent.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=128x72:rate=10", "-t", "4", str(source)],
            check=True, capture_output=True,
        )
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": SimpleNamespace()}), \
                patch.object(ai_manager.AIManager, "_detect_scene_changes", return_value=[(1.0, 3.0)]), \
                patch.object(ai_manager.AIManager, "get_whisper_model") as model:
            highlights = ai_manager.AIManager().analyze_highlights(source, "lite")
        self.assertEqual(highlights[0]["reason"], "mudança de cena")
        self.assertGreaterEqual(float(highlights[0]["score"]), 0.72)
        model.assert_not_called()

    def test_worker_clamps_scene_change_to_buffer_end(self) -> None:
        stop = threading.Event()
        calls = 0

        def capture(context, output, duration, signal):
            nonlocal calls
            calls += 1
            if calls == 1:
                return 35.7
            signal.set()
            raise live_watch_worker.CaptureStopped()

        worker = live_watch_worker.LiveWatchWorker()
        with patch.object(live_watch_worker, "capture_segment", side_effect=capture), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "analyze_highlights", return_value=[
                    {"start": 33.0, "end": 37.0, "score": 0.72, "reason": "mudança de cena"},
                ]), \
                patch.object(live_watch_worker.ChatAnalyzer, "is_enabled", return_value=False), \
                patch.object(live_watch_worker, "save_live_clip", return_value={"id": 1}) as save:
            worker._watch(live_context(), stop)
        self.assertEqual(save.call_args.args[2:4], (10.0, 35.7))

    def test_select_clip_window_coalesces_and_respects_boundaries(self) -> None:
        def highlight(start, end, score=0.8):
            return {"start": start, "end": end, "score": score, "reason": "pico"}

        select = live_watch_worker.select_live_clip_window
        self.assertEqual(select([highlight(12, 14)], 45), (4, 29))
        self.assertEqual(select([highlight(0, 1)], 45), (0, 25))
        self.assertEqual(select([highlight(44, 45)], 45), (20, 45))
        self.assertEqual(select([highlight(12, 14), highlight(25, 26)], 45), (4, 41))
        self.assertEqual(select([highlight(1, 2, 0.9), highlight(14, 15, 0.8)], 45), (0, 25))
        self.assertEqual(select([highlight(1, 2), highlight(13, 14), highlight(25, 26),
                                 highlight(37, 38)], 45), (0, 45))
        self.assertIsNone(select([highlight(2, 3, 0.719)], 45))
        self.assertIsNone(select([highlight(2, 3)], 14.9))
        self.assertIsNotNone(select([highlight(2, 3, 0.72)], 45))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_automatic_clip_validates_actual_duration_before_database_insert(self) -> None:
        source = self.root / "short.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=128x72:rate=10", "-t", "4", str(source)],
            check=True, capture_output=True,
        )
        with self.assertRaisesRegex(RuntimeError, "fora dos limites"):
            live_watch_worker.save_live_clip(
                live_context(), source, 0, 25, threading.Event(), "teste",
                threading.Lock(), automatic=True,
            )
        with self.factory() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0], 0)
        self.assertEqual(list(live_watch_worker.CLIPS_RAW_DIR.iterdir()), [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_automatic_clip_accepts_maximum_duration_with_audio(self) -> None:
        source = self.root / "long.ts"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=128x72:rate=10", "-f", "lavfi", "-i",
             "sine=frequency=440:sample_rate=48000", "-t", "50",
             "-c:v", "mpeg2video", "-c:a", "mp2", str(source)],
            check=True, capture_output=True,
        )
        clip = live_watch_worker.save_live_clip(
            live_context(), source, 0, 45, threading.Event(), "teste",
            threading.Lock(), automatic=True,
        )
        self.assertGreaterEqual(clip["duration_seconds"], 15)
        self.assertLessEqual(clip["duration_seconds"], 45)

    def test_worker_cooldown_does_not_block_capture(self) -> None:
        stop = threading.Event()
        clock = [100.0]
        captures = []

        def capture(context, output, duration, signal):
            captures.append(duration)
            if len(captures) == 1:
                clock[0] = 100
            elif len(captures) == 2:
                clock[0] = 124.9
            elif len(captures) == 3:
                clock[0] = 125
            else:
                signal.set()
                raise live_watch_worker.CaptureStopped()
            return 45.0

        worker = live_watch_worker.LiveWatchWorker()
        with patch.object(live_watch_worker, "capture_segment", side_effect=capture), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "analyze_highlights", return_value=[
                    {"start": 12, "end": 14, "score": 0.8, "reason": "pico"},
                ]), \
                patch.object(live_watch_worker.ChatAnalyzer, "is_enabled", return_value=False), \
                patch.object(live_watch_worker, "save_live_clip", return_value={"id": 1}) as save, \
                patch.object(live_watch_worker.time, "monotonic", side_effect=lambda: clock[0]):
            worker._watch(live_context(), stop)
        self.assertEqual(captures, [45, 45, 45, 45])
        self.assertEqual(save.call_count, 2)

    def test_common_speech_stays_below_threshold_and_peak_is_not_lost(self) -> None:
        model = SimpleNamespace(transcribe=lambda path: (
            [SimpleNamespace(start=5.0, end=6.0, text=" ".join(["palavra"] * 30))], None))
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks",
                             return_value=([], True)), \
                patch.object(ai_manager.AIManager, "_whisper_audio", return_value=nullcontext("audio")), \
                patch.object(ai_manager.AIManager, "get_whisper_model", return_value=model):
            highlights = ai_manager.AIManager().analyze_highlights(self.root / "sample", "lite")
        self.assertLess(float(highlights[0]["score"]), 0.72)

        model = SimpleNamespace(transcribe=lambda path: (
            [SimpleNamespace(start=5.0, end=6.0, text="sim")], None))
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks",
                             return_value=([(5.0, 7.0, 0.9)], True)), \
                patch.object(ai_manager.AIManager, "_whisper_audio", return_value=nullcontext("audio")), \
                patch.object(ai_manager.AIManager, "get_whisper_model", return_value=model):
            highlights = ai_manager.AIManager().analyze_highlights(self.root / "sample", "lite")
        self.assertTrue(any(float(item["score"]) >= 0.9 and float(item["end"]) >= 7
                            for item in highlights))

    def test_analysis_reuses_transcription_and_reports_audio_fallback(self) -> None:
        model = SimpleNamespace(transcribe=lambda path: (
            [SimpleNamespace(start=2.0, end=3.0, text=" Olá, chat! ")], None))
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([], True)), \
                patch.object(ai_manager.AIManager, "_whisper_audio", return_value=nullcontext("audio")), \
                patch.object(ai_manager.AIManager, "get_whisper_model", return_value=model):
            transcript = []
            ai_manager.AIManager().analyze_highlights(self.root / "sample", "lite", transcript=transcript)
        self.assertEqual(transcript, [{"start": 2.0, "end": 3.0, "text": "Olá, chat!"}])
        with patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([], True)), \
                patch.object(ai_manager.AIManager, "get_whisper_model", side_effect=ImportError("whisper")):
            transcript = []
            ai_manager.AIManager().analyze_highlights(self.root / "sample", "lite", transcript=transcript)
        self.assertIn("análise de áudio", transcript[0]["text"])

    def test_transcript_is_bounded_marks_saved_highlight_and_resets_on_switch(self) -> None:
        worker = live_watch_worker.LiveWatchWorker()
        stop = threading.Event()
        calls = 0

        def capture(context, output, duration, signal):
            nonlocal calls
            calls += 1
            if calls == 1:
                return 45.0
            signal.set()
            raise live_watch_worker.CaptureStopped()

        def analyze(path, *, transcript):
            transcript.extend({"start": float(i), "end": float(i) + 0.5, "text": f"fala {i}"}
                              for i in range(40))
            return [{"start": 20.0, "end": 20.5, "score": 0.9, "reason": "pico"}]

        with patch.object(live_watch_worker, "capture_segment", side_effect=capture), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "analyze_highlights", side_effect=analyze), \
                patch.object(live_watch_worker, "save_live_clip", return_value={"id": 1}):
            worker._watch(live_context(), stop)
        lines = worker.status()["live_transcript"]
        self.assertEqual(len(lines), 30)
        self.assertEqual(lines[0]["text"], "fala 10")
        self.assertRegex(lines[0]["time"], r"^\d\d:\d\d:\d\d$")
        self.assertTrue(next(line for line in lines if line["text"] == "fala 20")["highlight"])
        self.assertFalse(next(line for line in lines if line["text"] == "fala 21")["highlight"])
        worker.reset_session()
        self.assertEqual(worker.status()["live_transcript"], [])

    def test_chat_stream_deduplicates_analyzes_and_stops(self) -> None:
        analyzer = chat_analyzer.ChatAnalyzer()
        self.addCleanup(analyzer.stop)
        context = live_context()
        context.platform = "youtube"
        context.media_id = "abcdefghijk"
        timestamp = int(time.time() // 10) * 10 + 1
        actions = []
        for i in range(3):
            renderer = {"id": str(i), "authorName": {"simpleText": f"user{i}"},
                        "timestampUsec": str(timestamp * 1_000_000),
                        "message": {"runs": [{"text": "kkk" if i == 0 else "oi"}]}}
            actions.append({"replayChatItemAction": {"actions": [
                {"addChatItemAction": {"item": {"liveChatTextMessageRenderer": renderer}}}
            ]}})
        output = "\n".join(json.dumps(action) for action in [*actions, actions[0]]) + "\n"
        real_popen = subprocess.Popen

        def launch(command, **kwargs):
            return real_popen([sys.executable, "-u", "-c",
                               f"import sys,time; sys.stdout.write({output!r}); "
                               "sys.stdout.flush(); time.sleep(20)"], **kwargs)

        with patch.object(chat_analyzer.subprocess, "Popen", side_effect=launch), \
                patch.object(chat_analyzer.ChatAnalyzer, "is_enabled", return_value=True):
            analyzer.start(context)
            deadline = time.monotonic() + 5
            while len(analyzer.status()["recent_messages"]) < 3 and time.monotonic() < deadline:
                time.sleep(0.02)
            status = analyzer.status()
            self.assertEqual(len(status["recent_messages"]), 3)
            self.assertTrue(all(message["highlight"] for message in status["recent_messages"]))
            self.assertEqual(status["spikes"][0]["message_count"], 3)
            self.assertIsNone(status["chat_warning"])
            analyzer.stop()
            self.assertEqual(analyzer.status()["recent_messages"], [])
            self.assertIsNone(analyzer._thread)

    def test_youtube_chat_downloader_uses_live_subtitle_stream(self) -> None:
        from app.services import youtube_chat_stream

        chat = {"protocol": "youtube_live_chat", "video_id": "abcdefghijk", "url": "https://youtube.test"}
        downloader = MagicMock()
        downloader.download.return_value = (True, True)
        ydl = MagicMock()
        ydl.__enter__.return_value = ydl
        ydl.extract_info.return_value = {"subtitles": {"live_chat": [chat]}}
        with patch.object(youtube_chat_stream, "YoutubeDL", return_value=ydl), \
                patch.object(youtube_chat_stream, "YoutubeLiveChatFD", return_value=downloader):
            self.assertEqual(youtube_chat_stream.main("abcdefghijk"), 0)
        downloader.download.assert_called_once_with("-", chat, subtitle=True)

    def test_chat_unavailable_and_channel_change_clear_feeds(self) -> None:
        engine = LiveEngine()
        with patch.object(engine, "_update_channel_state"), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=False), \
                patch.object(chat_analyzer.ChatAnalyzer, "is_enabled", return_value=False):
            engine.switch_channel(live_context())
            engine.watch_worker._transcript.append({"time": "10:00:00", "text": "antigo", "highlight": False})
            engine.watch_worker._chat_analyzer._messages.append(
                {"id": "1", "author": "usuario", "text": "oi", "timestamp": time.time()})
            engine.watch_worker._chat_analyzer._kick_seen_ids.add("1")
            offline = live_context()
            offline.is_live = False
            engine.switch_channel(offline)
        status = engine.watch_worker.status()
        self.assertEqual(status["live_transcript"], [])
        self.assertEqual(status["recent_messages"], [])
        self.assertEqual(engine.watch_worker._chat_analyzer._kick_seen_ids, set())
        analyzer = chat_analyzer.ChatAnalyzer()
        analyzer.start(live_context())
        self.assertIn("não está disponível", analyzer.status()["chat_warning"])

    def test_chat_starts_independently_of_ai_and_toggle_syncs(self) -> None:
        engine = LiveEngine()
        with patch.object(engine, "_update_channel_state"), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=False), \
                patch.object(chat_analyzer.ChatAnalyzer, "is_enabled", return_value=True), \
                patch.object(engine.watch_worker, "start_watching") as ai_start, \
                patch.object(engine.watch_worker, "start_chat") as chat_start:
            engine.switch_channel(live_context())
        ai_start.assert_not_called()
        chat_start.assert_called_once()

        app = Flask(__name__)
        app.register_blueprint(services_routes.services_bp)
        with patch.object(services_routes._chat_analyzer, "set_enabled", return_value={"enabled": True}), \
                patch.object(studio_routes._live_engine, "sync_chat_watching") as sync:
            response = app.test_client().post("/api/chat-analyzer/toggle", json={"enabled": True})
        self.assertEqual(response.status_code, 200)
        sync.assert_called_once_with(True)

    def test_kick_subscribes_to_public_websocket(self) -> None:
        analyzer = chat_analyzer.ChatAnalyzer()
        self.addCleanup(analyzer.stop)
        context = live_context()
        context.platform = "kick"
        context.raw_metadata = {"chatroom_id": 88}
        opened = threading.Event()
        closed = threading.Event()

        class FakeSocket:
            def __init__(self, url, *, on_open, on_message, on_error):
                self.url = url
                self.sock = None
                self.on_open = on_open
                self.on_message = on_message
                self.on_error = on_error
                self.sent = []

            def send(self, value):
                self.sent.append(json.loads(value))

            def run_forever(self, **kwargs):
                self.on_open(self)
                opened.set()
                closed.wait(3)

            def close(self, **kwargs):
                closed.set()

        with patch.dict(sys.modules, {"websocket": SimpleNamespace(WebSocketApp=FakeSocket)}):
            analyzer.start(context)
            self.assertTrue(opened.wait(2))
            socket = analyzer._socket
            self.assertEqual(socket.url, "wss://ws-us2.pusher.com/app/32cbd69e4b950bf97679?protocol=7&client=js&version=8.4.0-rc2&flash=false")
            self.assertEqual(socket.sent, [{"event": "pusher:subscribe", "data": {
                "auth": "", "channel": "chatrooms.88.v2"}}])
            analyzer.reset()
            self.assertTrue(closed.is_set())

    def test_kick_websocket_messages_are_bounded_deduplicated_and_streamed(self) -> None:
        analyzer = chat_analyzer.ChatAnalyzer()
        self.addCleanup(analyzer.stop)
        context = live_context()
        context.platform = "kick"
        context.raw_metadata = {"chatroom_id": 88}
        opened = threading.Event()
        closed = threading.Event()

        class FakeSocket:
            def __init__(self, url, *, on_open, on_message, on_error):
                self.sock = None
                self.on_open = on_open
                self.on_message = on_message
                self.sent = []

            def send(self, value):
                self.sent.append(json.loads(value))

            def run_forever(self, **kwargs):
                self.on_open(self)
                opened.set()
                closed.wait(5)

            def close(self, **kwargs):
                closed.set()

        def event(identifier, text="oi", author="Ana"):
            return json.dumps({"event": "App\\Events\\ChatMessageEvent", "channel": "chatrooms.88.v2",
                               "data": json.dumps({"id": identifier, "sender": {"username": author},
                                                   "content": text, "created_at": "2020-01-01T00:00:00Z"})})

        with patch.dict(sys.modules, {"websocket": SimpleNamespace(WebSocketApp=FakeSocket)}), \
                patch.object(chat_analyzer.ChatAnalyzer, "is_enabled", return_value=True):
            analyzer.start(context)
            self.assertTrue(opened.wait(2))
            socket = analyzer._socket
            revision = analyzer.wait_for_update(-1)
            for i in range(52):
                socket.on_message(socket, event(i, "gg" if i == 51 else "oi"))
            socket.on_message(socket, event(0))
            socket.on_message(socket, event(51, "gg"))
            socket.on_message(socket, json.dumps({"event": "unrelated", "data": "{}"}))
            with self.assertLogs(chat_analyzer.logger, level="WARNING"):
                socket.on_message(socket, "invalid json")
                socket.on_message(socket, json.dumps({"event": "App\\Events\\ChatMessageEvent", "data": "{}"}))
            socket.on_message(socket, json.dumps({"event": "pusher:ping", "data": {}}))
            self.assertEqual(socket.sent[-1]["event"], "pusher:pong")
            self.assertNotEqual(analyzer.wait_for_update(revision, timeout=0), revision)
            status = analyzer.status()
            self.assertEqual([item["id"] for item in status["recent_messages"]], [str(i) for i in range(2, 52)])
            self.assertEqual(status["recent_messages"][-1]["author"], "Ana")
            self.assertTrue(status["recent_messages"][-1]["highlight"])
            self.assertTrue(status["spikes"])
            self.assertEqual(analyzer._messages[-1]["timestamp"], 1577836800)
            app = Flask(__name__)
            app.register_blueprint(studio_routes.studio_bp)
            worker = live_watch_worker.LiveWatchWorker()
            worker._chat_analyzer = analyzer
            with patch.object(studio_routes._live_engine, "watch_worker", worker):
                client = app.test_client()
                self.assertEqual(client.get("/api/studio/live-watch/status").json["data"]["recent_messages"],
                                 status["recent_messages"])
                response = client.get("/api/studio/live-watch/chat/stream", buffered=False)
                self.assertEqual(json.loads(next(response.response).decode().removeprefix("data: ")),
                                 status)
                received = []
                waiting = threading.Event()

                def receive_update():
                    waiting.set()
                    received.append(json.loads(next(response.response).decode().removeprefix("data: ")))

                listener = threading.Thread(target=receive_update)
                listener.start()
                self.assertTrue(waiting.wait(1))
                socket.on_message(socket, event(52, "clip"))
                listener.join(timeout=2)
                self.assertFalse(listener.is_alive())
                self.assertEqual(received[0]["recent_messages"][-1]["id"], "52")
                response.close()
            analyzer.reset()
            self.assertTrue(closed.is_set())
            socket.on_message(socket, event(99, author="antigo"))
            self.assertEqual(analyzer.status()["recent_messages"], [])
            self.assertFalse(analyzer._kick_seen_ids)

    def test_kick_missing_room_or_websocket_is_reported(self) -> None:
        analyzer = chat_analyzer.ChatAnalyzer()
        context = live_context()
        context.platform = "kick"
        analyzer.start(context)
        self.assertIn("identificador", analyzer.status()["chat_warning"])
        context.raw_metadata = {"chatroom_id": 88}
        with patch.dict(sys.modules, {"websocket": None}):
            analyzer.start(context)
            analyzer._thread.join(timeout=2)
            self.assertIn("websocket-client", analyzer.status()["chat_warning"])
        analyzer.stop()

    def test_kick_reset_interrupts_socket_connecting(self) -> None:
        analyzer = chat_analyzer.ChatAnalyzer()
        context = live_context()
        context.platform = "kick"
        context.raw_metadata = {"chatroom_id": 88}
        connecting = threading.Event()
        shutdown = threading.Event()
        closed = threading.Event()

        class FakeTransport:
            connected = False

            def shutdown(self):
                shutdown.set()

        class FakeSocket:
            def __init__(self, url, *, on_open, on_message, on_error):
                self.sock = FakeTransport()
                self.on_open = on_open
                self.sent = []

            def run_forever(self, **kwargs):
                connecting.set()
                shutdown.wait(3)
                self.on_open(self)

            def send(self, value):
                self.sent.append(value)

            def close(self, **kwargs):
                closed.set()

        module = SimpleNamespace(WebSocketApp=FakeSocket, WebSocketException=OSError)
        with patch.dict(sys.modules, {"websocket": module}):
            analyzer.start(context)
            self.assertTrue(connecting.wait(2))
            socket = analyzer._socket
            analyzer.reset()
            self.assertTrue(shutdown.is_set())
            self.assertTrue(closed.is_set())
            self.assertEqual(socket.sent, [])

    def test_kick_retries_with_current_pusher_key_when_old_key_is_rejected(self) -> None:
        analyzer = chat_analyzer.ChatAnalyzer()
        self.addCleanup(analyzer.stop)
        context = live_context()
        context.platform = "kick"
        context.raw_metadata = {"chatroom_id": 88}
        connected = threading.Event()
        closed = threading.Event()
        urls = []

        class FakeSocket:
            def __init__(self, url, *, on_open, on_message, on_error):
                self.sock = None
                self.on_open = on_open
                self.on_message = on_message
                urls.append(url)

            def send(self, value):
                pass

            def run_forever(self, **kwargs):
                self.on_open(self)
                if len(urls) == 1:
                    self.on_message(self, json.dumps({"event": "pusher:error", "data": {"code": 4001}}))
                else:
                    self.on_message(self, json.dumps({"event": "pusher_internal:subscription_succeeded",
                                                      "channel": "chatrooms.88.v2", "data": "{}"}))
                    connected.set()
                    closed.wait(3)

            def close(self, **kwargs):
                if len(urls) > 1:
                    closed.set()

        module = SimpleNamespace(WebSocketApp=FakeSocket, WebSocketException=OSError)
        with patch.dict(sys.modules, {"websocket": module}):
            analyzer.start(context)
            self.assertTrue(connected.wait(2))
            self.assertEqual(urls, [chat_analyzer.KICK_PUSHER_URL, chat_analyzer.KICK_PUSHER_CURRENT_URL])
            self.assertIsNone(analyzer.status()["chat_warning"])
            analyzer.stop()

    def test_kick_disconnect_retries_and_switch_ignores_old_events(self) -> None:
        engine = LiveEngine()
        analyzer = engine.watch_worker._chat_analyzer
        self.addCleanup(analyzer.stop)
        context = live_context()
        context.platform = "kick"
        context.raw_metadata = {"chatroom_id": 88}
        connected = threading.Event()
        retrying = threading.Event()
        proceed = threading.Event()
        sockets = []

        class FakeSocket:
            def __init__(self, url, *, on_open, on_message, on_error):
                self.sock = None
                self.on_open = on_open
                self.on_message = on_message
                self.on_error = on_error
                self.closed = threading.Event()
                sockets.append(self)

            def send(self, value):
                pass

            def run_forever(self, **kwargs):
                self.on_open(self)
                if len(sockets) == 1:
                    self.on_error(self, OSError("disconnected"))
                    retrying.set()
                    return
                connected.set()
                if proceed.wait(3):
                    self.on_message(self, json.dumps({
                        "event": "pusher_internal:subscription_succeeded",
                        "channel": "chatrooms.88.v2", "data": "{}",
                    }))
                self.closed.wait(3)

            def close(self, **kwargs):
                self.closed.set()
                proceed.set()

        module = SimpleNamespace(WebSocketApp=FakeSocket, WebSocketException=OSError)
        with patch.dict(sys.modules, {"websocket": module}), \
                patch.object(chat_analyzer, "KICK_CHAT_RETRY_SECONDS", 0.02), \
                patch.object(chat_analyzer.ChatAnalyzer, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=False), \
                patch.object(engine, "_update_channel_state"):
            try:
                engine.switch_channel(context)
                self.assertTrue(retrying.wait(2))
                self.assertTrue(connected.wait(2))
                self.assertIn("indisponível", analyzer.status()["chat_warning"])
                proceed.set()
                deadline = time.monotonic() + 2
                while analyzer.status()["chat_warning"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIsNone(analyzer.status()["chat_warning"])
                old_socket = sockets[-1]
                offline = MediaContext(**vars(context))
                offline.is_live = False
                engine.switch_channel(offline)
                self.assertTrue(old_socket.closed.is_set())
                old_socket.on_message(old_socket, json.dumps({
                    "event": "App\\Events\\ChatMessageEvent",
                    "data": json.dumps({"id": "stale", "sender": {"username": "old"}, "content": "gg"}),
                }))
                self.assertEqual(analyzer.status()["recent_messages"], [])
            finally:
                proceed.set()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg indisponível")
    def test_manual_capture_from_local_hls_without_ai(self) -> None:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=size=128x72:rate=10", "-t", "5", "-c:v", "libx264",
             "-g", "10", "-f", "hls", "-hls_time", "1",
             "-hls_list_size", "0", str(self.root / "stream.m3u8")],
            check=True, capture_output=True,
        )
        handler = partial(SimpleHTTPRequestHandler, directory=str(self.root))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            context = live_context()
            context.stream_or_video_url = f"http://127.0.0.1:{server.server_port}/stream.m3u8"
            engine = LiveEngine()
            engine.is_live = True
            engine.active_context = context
            with patch("app.engines.live_engine.CHUNKS_DIR", live_watch_worker.CHUNKS_DIR), \
                    patch.object(live_watch_worker.AIManager, "is_enabled", return_value=False), \
                    patch.object(live_watch_worker.AIManager, "get_whisper_model",
                                 side_effect=AssertionError("IA usada")):
                clip = engine.capture_live_instant_clip(2)
            self.assertTrue(Path(clip["file_path"]).is_file())
            self.assertTrue(Path(clip["thumbnail_path"]).is_file())
            with self.factory() as connection:
                row = connection.execute("SELECT source_type, status, viral_score, created_at FROM clips").fetchone()
            self.assertEqual((row["source_type"], row["status"]), ("live", "captured"))
            self.assertEqual(row["viral_score"], 0.0)
            self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertEqual(list(live_watch_worker.CHUNKS_DIR.iterdir()), [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_running_capture_process_can_be_cancelled(self) -> None:
        stop = threading.Event()
        timer = threading.Timer(0.2, stop.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(live_watch_worker.CaptureStopped):
                live_watch_worker.run_capture_command(
                    [sys.executable, "-c", "import time; time.sleep(20)"], stop, 30,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 5)

    def test_resolver_supports_separate_video_and_audio(self) -> None:
        with patch.object(live_watch_worker, "run_capture_command",
                          return_value="https://example.test/video\nhttps://example.test/audio\n"):
            streams = live_watch_worker.resolve_stream(live_context(), threading.Event())
        self.assertEqual(streams, ["https://example.test/video", "https://example.test/audio"])

    def test_frozen_resolver_invokes_bundled_yt_dlp(self) -> None:
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(live_watch_worker, "run_capture_command", return_value="https://example.test/live.m3u8") as command:
            streams = live_watch_worker.resolve_stream(live_context(), threading.Event())
        self.assertEqual(streams, ["https://example.test/live.m3u8"])
        self.assertEqual(command.call_args.args[0][:2], [sys.executable, "--cube-yt-dlp"])

    def test_frozen_youtube_chat_invokes_bundled_worker(self) -> None:
        stop = threading.Event()

        def stop_process(*args, **kwargs):
            stop.set()
            raise OSError("Teste")

        with patch.object(sys, "frozen", True, create=True), \
                patch.object(chat_analyzer.subprocess, "Popen", side_effect=stop_process) as process:
            chat_analyzer.ChatAnalyzer()._collect_youtube("abcdefghijk", stop)
        self.assertEqual(process.call_args.args[0], [sys.executable, "--cube-youtube-chat", "abcdefghijk"])

    def test_import_does_not_load_ai_models(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys; import app.engines.live_engine; "
             "assert 'cv2' not in sys.modules and 'faster_whisper' not in sys.modules"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ultra_whisper_falls_back_to_cached_cpu_when_cuda_unavailable(self) -> None:
        model = MagicMock()
        with patch.object(ai_manager.AIManager, "_instance", None), \
                patch.object(ai_manager, "DatabaseManager", self.factory), \
                patch.object(resource_monitor.ResourceMonitor, "_has_gpu", return_value=False):
            manager = ai_manager.AIManager()
            first = manager._load_whisper_model(model, "ultra_gpu")
            second = manager._load_whisper_model(model, "ultra_gpu")
        self.assertIs(first, second)
        model.assert_called_once_with("base", device="cpu", compute_type="int8", cpu_threads=6)

    def test_cuda_model_load_failure_retries_cpu(self) -> None:
        model = MagicMock(side_effect=[RuntimeError("CUDA driver version is insufficient"), object()])
        with patch.object(ai_manager.AIManager, "_instance", None), \
                patch.object(ai_manager, "DatabaseManager", self.factory), \
                patch.object(resource_monitor.ResourceMonitor, "_has_gpu", return_value=True):
            manager = ai_manager.AIManager()
            manager._load_whisper_model(model, "ultra_gpu")
            manager._load_whisper_model(model, "ultra_gpu")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(model.call_args_list[1].kwargs,
                         {"device": "cpu", "compute_type": "int8", "cpu_threads": 6})

    def test_cuda_transcription_failure_retries_on_cpu(self) -> None:
        def broken_segments():
            raise RuntimeError("CUDA driver version is insufficient")
            yield

        gpu = SimpleNamespace(transcribe=lambda path: (broken_segments(), None))
        cpu = SimpleNamespace(transcribe=lambda path: (
            iter([SimpleNamespace(start=1.0, end=2.0, text="fala recuperada")]), None))
        model = MagicMock(side_effect=[gpu, cpu])
        with patch.object(ai_manager.AIManager, "_instance", None), \
                patch.object(ai_manager, "DatabaseManager", self.factory), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=True), \
                patch.object(ai_manager.AIManager, "_get_active_profile", return_value="ultra_gpu"), \
                patch.object(ai_manager.AIManager, "_detect_audio_peaks", return_value=([], True)), \
                patch.object(ai_manager.AIManager, "_whisper_audio", return_value=nullcontext("audio")), \
                patch.object(resource_monitor.ResourceMonitor, "_has_gpu", return_value=True), \
                patch.dict(sys.modules, {"cv2": None, "faster_whisper": SimpleNamespace(WhisperModel=model)}):
            manager = ai_manager.AIManager()
            transcript = []
            manager.analyze_highlights(self.root / "sample", transcript=transcript)
            manager.get_whisper_model("ultra_gpu")
        self.assertEqual(transcript[0]["text"], "fala recuperada")
        self.assertEqual(model.call_count, 2)
        self.assertEqual(model.call_args_list[1].kwargs,
                         {"device": "cpu", "compute_type": "int8", "cpu_threads": 6})

    def test_cuda_probe_checks_allocation_after_device_count(self) -> None:
        monitor = resource_monitor.ResourceMonitor
        storage = MagicMock()
        count = MagicMock(return_value=0)
        ct2 = SimpleNamespace(get_cuda_device_count=count,
                              StorageView=SimpleNamespace(from_array=lambda value: storage),
                              Device=SimpleNamespace(cuda="cuda"))
        with patch.dict(sys.modules, {"ctranslate2": ct2}):
            monitor._has_gpu.cache_clear()
            self.addCleanup(monitor._has_gpu.cache_clear)
            self.assertFalse(monitor._has_gpu())
            storage.to_device.assert_not_called()
            count.return_value = 1
            storage.to_device.side_effect = RuntimeError("CUDA driver version is insufficient")
            monitor._has_gpu.cache_clear()
            self.assertFalse(monitor._has_gpu())
            storage.to_device.side_effect = None
            monitor._has_gpu.cache_clear()
            self.assertTrue(monitor._has_gpu())
        self.assertEqual(storage.to_device.call_count, 2)

    def test_unrelated_whisper_load_error_is_not_silenced(self) -> None:
        model = MagicMock(side_effect=RuntimeError("modelo inválido"))
        with patch.object(ai_manager.AIManager, "_instance", None), \
                patch.object(ai_manager, "DatabaseManager", self.factory), \
                patch.object(resource_monitor.ResourceMonitor, "_has_gpu", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "modelo inválido"):
                ai_manager.AIManager()._load_whisper_model(model, "ultra_gpu")
        self.assertEqual(model.call_count, 1)

    def test_gpu_counter_groups_processes_by_engine(self) -> None:
        output = json.dumps({"name": "Radeon", "samples": [
            {"instance": "pid_1_luid_0x0_phys_0_eng_0_engtype_3d", "value": 20},
            {"instance": "pid_2_luid_0x0_phys_0_eng_0_engtype_3d", "value": 15},
            {"instance": "pid_1_luid_0x0_phys_0_eng_1_engtype_3d", "value": 10},
        ]})
        with patch.object(resource_monitor.subprocess, "run",
                          return_value=SimpleNamespace(stdout=output)) as run:
            result = resource_monitor.ResourceMonitor._query_windows_gpu()
        self.assertEqual(result, (35.0, "Radeon"))
        self.assertEqual(run.call_args.kwargs["timeout"], 1.5)

    def test_gpu_fallback_and_nonblocking_cache(self) -> None:
        monitor = resource_monitor.ResourceMonitor
        started = threading.Event()
        release = threading.Event()

        def slow_query():
            started.set()
            release.wait(2)
            return None, "Radeon"

        with patch.object(resource_monitor.os, "name", "nt"), \
                patch.object(monitor, "_gpu_metrics", (0.0, "")), \
                patch.object(monitor, "_gpu_last_refresh", 0.0), \
                patch.object(monitor, "_gpu_refreshing", False), \
                patch.object(monitor, "_query_windows_gpu", side_effect=slow_query) as query, \
                patch.object(monitor, "_query_nvidia_gpu", return_value=(26.2, "NVIDIA")):
            try:
                before = time.monotonic()
                self.assertEqual(monitor._get_gpu_metrics(), (0.0, ""))
                self.assertLess(time.monotonic() - before, 0.5)
                self.assertTrue(started.wait(1))
                monitor._get_gpu_metrics()
                query.assert_called_once()
            finally:
                release.set()
            deadline = time.monotonic() + 2
            while monitor._gpu_refreshing and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(monitor._get_gpu_metrics(), (26.2, "NVIDIA"))
            query.assert_called_once()

    def test_gpu_unavailable_returns_zero_and_preserves_known_name(self) -> None:
        monitor = resource_monitor.ResourceMonitor
        with patch.object(resource_monitor.os, "name", "nt"), \
                patch.object(monitor, "_gpu_metrics", (15.0, "anterior")), \
                patch.object(monitor, "_gpu_last_refresh", 0.0), \
                patch.object(monitor, "_gpu_refreshing", True), \
                patch.object(monitor, "_query_windows_gpu", return_value=(None, "Radeon")), \
                patch.object(resource_monitor.subprocess, "run", side_effect=FileNotFoundError):
            monitor._refresh_gpu_metrics()
            self.assertEqual(monitor._gpu_metrics, (0.0, "Radeon"))

    def test_gpu_cache_refreshes_after_four_seconds(self) -> None:
        monitor = resource_monitor.ResourceMonitor
        clock = SimpleNamespace(monotonic=MagicMock(return_value=103.99))
        with patch.object(resource_monitor, "time", clock), \
                patch.object(monitor, "_gpu_metrics", (12.0, "GPU")), \
                patch.object(monitor, "_gpu_last_refresh", 100.0), \
                patch.object(monitor, "_gpu_refreshing", False), \
                patch.object(resource_monitor.threading, "Thread") as thread:
            self.assertEqual(monitor._get_gpu_metrics(), (12.0, "GPU"))
            thread.assert_not_called()
            clock.monotonic.return_value = 104.0
            monitor._get_gpu_metrics()
            thread.return_value.start.assert_called_once()

    def test_manual_capture_is_cancelled_when_channel_changes(self) -> None:
        engine = LiveEngine()
        context = live_context()
        with patch.object(engine, "_update_channel_state"), \
                patch.object(ai_manager.AIManager, "is_enabled", return_value=False), \
                patch.object(chat_analyzer.ChatAnalyzer, "is_enabled", return_value=False):
            engine.switch_channel(context)

        def change_channel(context, output, duration, stop):
            with patch.object(engine, "_update_channel_state"):
                engine.switch_channel(MediaContext(**{**vars(context), "is_live": False}))
            self.assertTrue(stop.is_set())
            raise live_watch_worker.CaptureStopped()

        with patch("app.engines.live_engine.capture_segment", side_effect=change_channel):
            with self.assertRaises(live_watch_worker.CaptureStopped):
                engine.capture_live_instant_clip(2)

    def test_live_manual_route_and_ai_toggle(self) -> None:
        app = Flask(__name__)
        app.register_blueprint(studio_routes.studio_bp)
        app.register_blueprint(services_routes.services_bp)
        client = app.test_client()
        context = live_context()
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO clips (id, channel_id, source_type, title, description, ai_summary, hashtags_json) "
                "VALUES (3, 1, 'live', 'Corte', 'Descrição', 'Resumo.', '[\"#live\"]')"
            )
        with patch.object(studio_routes._live_engine, "active_context", context), \
                patch.object(studio_routes, "DatabaseManager", self.factory), \
                patch.object(studio_routes._live_engine, "capture_live_instant_clip", return_value={"id": 3}) as capture:
            response = client.post("/api/studio/clip/manual", json={
                "source_url": context.stream_or_video_url, "source_type": "live",
                "title": "Corte", "start_sec": 0, "end_sec": 30, "channel_id": 1,
            })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["data"]["hashtags"], ["#live"])
        self.assertEqual(response.json["data"]["channel"]["id"], 1)
        capture.assert_called_once_with(30, "Corte")
        with patch.object(services_routes._ai_manager, "set_enabled", return_value={"enabled": True}), \
                patch.object(studio_routes._live_engine, "sync_ai_watching") as sync:
            response = client.post("/api/ai/toggle", json={"enabled": True})
        self.assertEqual(response.status_code, 200)
        sync.assert_called_once_with(True)
        status = client.get("/api/studio/live-watch/status")
        self.assertEqual(status.status_code, 200)
        self.assertIn("cycles", status.json["data"])
        self.assertIn("clips", status.json["data"])
        self.assertIn("live_transcript", status.json["data"])
        self.assertIn("recent_messages", status.json["data"])
        self.assertIn("spikes", status.json["data"])

    def test_metadata_uses_event_speech_and_handles_missing_transcription(self) -> None:
        manager = ai_manager.AIManager()
        metadata = manager.generate_clip_metadata("Consegui vencer a partida!", "Ana", "kick", "pico de áudio")
        self.assertIn("Consegui vencer", metadata["title"])
        self.assertIn("Consegui vencer", metadata["description"])
        self.assertIn("pico de áudio", metadata["ai_summary"])
        self.assertIn("#kick", metadata["hashtags"])
        fallback = manager.generate_clip_metadata("", "Ana", "kick", "mudança de cena")
        self.assertIn("mudança de cena", fallback["ai_summary"])
        self.assertNotEqual(fallback["title"], "Live")

    def test_viral_score_combines_signals_and_keeps_highlight_scale(self) -> None:
        manager = ai_manager.AIManager()
        baseline = manager.calculate_viral_score()
        audio = manager.calculate_viral_score(audio_score=0.9)
        speech = manager.calculate_viral_score("Vitória incrível! GANHEI!", 2, 0.9)
        chat = manager.calculate_viral_score("Vitória incrível! GANHEI!", 2, 0.9, 0.8)
        self.assertEqual(baseline, 0.0)
        self.assertLess(audio, speech)
        self.assertLess(speech, chat)
        self.assertGreaterEqual(chat, 0)
        self.assertLessEqual(chat, 10)
        self.assertEqual(chat, round(chat, 1))
        self.assertEqual(manager.chat_peak_score([
            {"start": 10, "end": 20, "score": 0.9},
            {"start": 30, "end": 40, "score": 0.6},
        ], 31, 35), 0.6)
        with patch.object(manager, "is_enabled", return_value=True), \
                patch.dict(sys.modules, {"cv2": None}), \
                patch.object(manager, "_detect_audio_peaks", return_value=([(1, 2, 0.9)], False)):
            highlight = manager.analyze_highlights(self.root / "sample", "lite")[0]
        self.assertEqual(highlight["score"], 0.9)
        self.assertEqual(highlight["viral_score"], audio)

    def test_clip_migration_adds_columns_and_backfills_null_dates(self) -> None:
        from app.database import _migrate_clip_metadata

        with sqlite3.connect(":memory:") as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY, thumbnail_path TEXT)")
            connection.execute("INSERT INTO clips (id) VALUES (1)")
            _migrate_clip_metadata(connection)
            _migrate_clip_metadata(connection)
            row = connection.execute("SELECT created_at, viral_score FROM clips").fetchone()
            self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertEqual(row["viral_score"], 0.0)
            connection.execute("UPDATE clips SET created_at = NULL, viral_score = 15")
            _migrate_clip_metadata(connection)
            row = connection.execute("SELECT created_at, viral_score FROM clips").fetchone()
            self.assertIsNotNone(row["created_at"])
            self.assertEqual(row["viral_score"], 10.0)

    def test_manual_scoring_keeps_audio_when_transcription_fails(self) -> None:
        manager = ai_manager.AIManager()
        def analyze(_path, *, transcript):
            transcript.append({"start": 1.0, "end": 2.0, "text": "Vitória incrível!"})
            return [{"reason": "mudança de cena"}]

        with patch.object(manager, "_detect_audio_peaks", return_value=([(1, 2, 0.9)], True)), \
                patch.object(manager, "is_enabled", return_value=True), \
                patch.object(manager, "analyze_highlights", side_effect=analyze):
            combined = manager.score_clip(self.root / "sample", 2, 0.8)
        with patch.object(manager, "_detect_audio_peaks", return_value=([(1, 2, 0.9)], True)), \
                patch.object(manager, "is_enabled", return_value=True), \
                patch.object(manager, "analyze_highlights", side_effect=RuntimeError("falhou")):
            with self.assertLogs("app.services.ai_manager", level="WARNING"):
                fallback = manager.score_clip(self.root / "sample", 2, 0.8)
        self.assertEqual(fallback, 4.8)
        self.assertGreater(combined, fallback)

    def test_manual_vod_saves_score_and_local_creation_time(self) -> None:
        with patch.object(video_engine, "DatabaseManager", self.factory), \
                patch.object(video_engine, "CLIPS_RAW_DIR", self.root / "CLIPS_RAW_DIR"), \
                patch.object(video_engine.subprocess, "run"), \
                patch.object(video_engine.AIManager, "score_clip", return_value=8.7) as score:
            clip = video_engine.VideoEngine().create_manual_clip(
                "video.mp4", "vod", "Teste", 0, 25, channel_id=1,
            )
        score.assert_called_once_with(Path(clip["file_path"]), 25)
        with self.factory() as connection:
            row = connection.execute("SELECT viral_score, created_at FROM clips WHERE id = ?", (clip["id"],)).fetchone()
        self.assertEqual(row["viral_score"], 8.7)
        self.assertEqual(row["created_at"], clip["created_at"])

    def test_clip_lists_are_newest_first_with_id_tie_break(self) -> None:
        with self.factory() as connection:
            connection.executemany(
                "INSERT INTO clips (id, source_type, created_at, viral_score) VALUES (?, 'live', ?, ?)",
                [(1, "2026-11-29 23:59:00", 2.4), (2, "2026-11-30 00:14:00", 8.7),
                 (3, "2026-11-30 00:14:00", 5.2)],
            )
        app = Flask(__name__)
        app.register_blueprint(clips_routes.clips_bp)
        app.register_blueprint(studio_routes.studio_bp)
        status = {"clips": [{"id": 1}, {"id": 2}, {"id": 3}],
                  "active_streams": [{"clips": [{"id": 1}, {"id": 3}, {"id": 2}]}]}
        with patch.object(clips_routes, "DatabaseManager", self.factory), \
                patch.object(studio_routes, "DatabaseManager", self.factory), \
                patch.object(studio_routes._live_engine, "status", return_value=status):
            client = app.test_client()
            library = client.get("/api/clips").json["data"]["clips"]
            watched = client.get("/api/studio/live-watch/status").json["data"]
        self.assertEqual([clip["id"] for clip in library], [3, 2, 1])
        self.assertEqual([clip["id"] for clip in watched["clips"]], [3, 2, 1])
        self.assertEqual([clip["id"] for clip in watched["active_streams"][0]["clips"]], [3, 2, 1])
        self.assertEqual(library[1]["viral_score"], 8.7)
        self.assertEqual(library[1]["created_at"], "2026-11-30 00:14:00")

    def test_clip_payload_matches_status_and_manual_routes(self) -> None:
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO clips (id, channel_id, source_type, title, description, ai_summary, "
                "hashtags_json, gameplay_crop_json) VALUES "
                "(3, 1, 'live', 'Corte', 'Descrição', 'Resumo.', '[\"#live\"]', '{\"x\":12}')"
            )
        app = Flask(__name__)
        app.register_blueprint(clips_routes.clips_bp)
        app.register_blueprint(studio_routes.studio_bp)
        worker_status = {"clips": [{"id": 3}], "active_streams": [{"clips": [{"id": 3}]}]}
        with patch.object(clips_routes, "DatabaseManager", self.factory), \
                patch.object(studio_routes, "DatabaseManager", self.factory), \
                patch.object(studio_routes._live_engine, "status", return_value=worker_status), \
                patch.object(studio_routes._live_engine, "active_context", live_context()), \
                patch.object(studio_routes._live_engine, "capture_live_instant_clip", return_value={"id": 3}):
            client = app.test_client()
            library = client.get("/api/clips").json["data"]["clips"][0]
            status = client.get("/api/studio/live-watch/status").json["data"]
            manual = client.post("/api/studio/clip/manual", json={
                "source_url": "https://twitch.tv/canal", "source_type": "live",
                "title": "Corte", "start_sec": 0, "end_sec": 30, "channel_id": 1,
            }).json["data"]
        self.assertEqual(status["clips"][0], library)
        self.assertEqual(status["active_streams"][0]["clips"][0], library)
        self.assertEqual(manual, library)
        self.assertEqual(library["media"]["gameplay_crop"], {"x": 12})
        self.assertIsNone(library["media"]["facecam_crop"])

    def test_saving_edited_video_preserves_original_and_returns_both_urls(self) -> None:
        raw = self.root / "CLIPS_RAW_DIR"
        edited = self.root / "edited"
        thumbs = self.root / "THUMBS_DIR"
        original = raw / "original.mp4"
        original.write_bytes(b"original")
        with self.factory() as connection:
            connection.execute(
                "INSERT INTO clips (id, channel_id, source_type, title, file_path) "
                "VALUES (3, 1, 'live', 'Corte', ?)", (str(original),)
            )
        app = Flask(__name__)
        app.register_blueprint(clips_routes.clips_bp)
        with patch.object(clips_routes, "DatabaseManager", self.factory), \
                patch.object(clips_routes, "CLIPS_RAW_DIR", raw), \
                patch.object(clips_routes, "CLIPS_EDITED_DIR", edited), \
                patch.object(clips_routes, "THUMBS_DIR", thumbs), \
                patch.object(clips_routes, "STORAGE_DIR", self.root), \
                patch.object(clips_routes, "_MEDIA_DIRECTORIES",
                             {"CLIPS_RAW_DIR": raw, "edited": edited, "THUMBS_DIR": thumbs}):
            client = app.test_client()
            response = client.post("/api/clips/3/save-edited", data={
                "video": (io.BytesIO(b"editado"), "editado.mp4")})
            self.assertEqual(response.status_code, 200)
            clip = client.get("/api/clips").json["data"]["clips"][0]
            self.assertEqual(clip["media"]["original_video"], "/media/CLIPS_RAW_DIR/original.mp4")
            self.assertEqual(clip["media"]["edited_video"], response.json["data"]["media_url"])
            self.assertEqual(clip["file_url"], clip["media"]["edited_video"])
        with self.factory() as connection:
            row = connection.execute("SELECT file_path, edited_video_path FROM clips WHERE id = 3").fetchone()
        self.assertEqual(Path(row["file_path"]), original)
        self.assertTrue(Path(row["edited_video_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
