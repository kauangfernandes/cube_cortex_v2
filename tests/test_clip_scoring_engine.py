import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import DatabaseManager, _migrate_clip_metadata
from app.services.chat_analyzer import ChatAnalyzer
from app.services.clip_scoring_engine import (
    ClipScoringEngine, audio_envelope, score_audio, score_chat, score_semantics, suggest_title, weighted_score,
)


class ClipScoringTests(unittest.TestCase):
    def test_weight_redistribution(self):
        scores = {"audio_score": 8, "semantic_score": 4, "visual_score": 6, "chat_score": 10}
        self.assertEqual(weighted_score(scores), 6.5)
        scores["visual_score"] = scores["chat_score"] = None
        self.assertEqual(weighted_score(scores), 5.8)
        with self.assertRaises(ValueError):
            weighted_score({key: None for key in scores})

    def test_silence_reduces_hook_and_yields_conservative_trim(self):
        score, start, end, silent = score_audio([0] * 8 + [0.1] * 24 + [0] * 8, 10)
        self.assertGreater(score, 0)
        self.assertEqual((start, end, silent), (1.75, 8.25, 2))
        segments = [{"start": 0.0, "end": 2.0, "text": "Nossa que jogada incrível!"}]
        normal, category = score_semantics(segments, 10, 0)
        delayed, _ = score_semantics(segments, 10, silent)
        self.assertGreater(normal, delayed)
        self.assertEqual(category, "Jogada/Clutch")
        self.assertEqual(score_audio([0] * 40, 10)[:3], (0.0, None, None))

    def test_title_bound_and_chat_scores(self):
        self.assertEqual(len(suggest_title("", "Streamer", "a" * 150)), 100)
        self.assertIsNone(score_chat(None))
        self.assertEqual(score_chat({"duration_seconds": 10, "message_count": 20,
                                     "reaction_count": 20, "peak_per_second": 5}), 10)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg indisponível")
    def test_real_audio_envelope_detects_silence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                 "sine=frequency=440:sample_rate=8000:duration=6",
                 "-af", "volume='if(between(t,2,4),1,0)':eval=frame", str(path)],
                check=True, capture_output=True,
            )
            _, start, end, silent = score_audio(audio_envelope(path), 6)
            self.assertGreaterEqual(silent, 1.5)
            self.assertGreaterEqual(start, 1.25)
            self.assertLess(end, 5)

    def test_analysis_includes_available_and_missing_pillars(self):
        engine = ClipScoringEngine()
        transcript = [{"start": 0, "end": 2, "text": "Nossa que clutch!"}]
        signals = {"duration_seconds": 10, "message_count": 20, "reaction_count": 10, "peak_per_second": 5}
        with patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0.1] * 40), \
                patch("app.services.clip_scoring_engine.score_visual", return_value=6):
            result = engine.analyze(Path("clip.mp4"), 10, transcript, "Clipe", "Ana", "balanced", True, signals)
        breakdown = result["score_breakdown"]
        self.assertEqual(result["viral_score"], weighted_score(breakdown))
        self.assertEqual(breakdown["visual_score"], 6)
        self.assertIsNotNone(breakdown["chat_score"])
        with patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0.1] * 40), \
                patch("app.services.clip_scoring_engine.score_visual") as visual:
            result = engine.analyze(Path("clip.mp4"), 10, transcript, "Clipe", "Ana", "lite", True)
        visual.assert_not_called()
        self.assertIsNone(result["score_breakdown"]["visual_score"])
        self.assertIsNone(result["score_breakdown"]["chat_score"])

    def test_silent_video_without_other_signals_is_not_treated_as_missing_audio_data(self):
        result = ClipScoringEngine().analyze(Path("clip.mp4"), 10, [], "", "Ana", "lite", False)
        self.assertEqual(result["viral_score"], 0)
        self.assertEqual(result["score_breakdown"]["audio_score"], 0)
        self.assertIsNone(result["suggested_trim_start"])
        self.assertIn("não possui faixa de áudio", result["analysis_summary"])

    def test_running_local_model_enriches_semantics_but_silence_still_penalizes(self):
        segments = [{"start": 2, "end": 4, "text": "Nossa, clutch!"}]
        llm = {"title": "Jogada incrível", "category": "Jogada/Clutch", "semantic_score": 10}
        with patch("app.services.clip_scoring_engine.audio_envelope", return_value=[0] * 8 + [0.1] * 32), \
                patch("app.services.clip_scoring_engine.score_visual", return_value=None), \
                patch("app.services.clip_scoring_engine.local_metadata", return_value=llm) as local:
            result = ClipScoringEngine().analyze(Path("clip.mp4"), 10, segments, "", "Ana",
                                                 "balanced", True, use_llm=True)
        local.assert_called_once_with(segments)
        self.assertEqual(result["suggested_title"], "Jogada incrível")
        self.assertEqual(result["score_breakdown"]["category"], "Jogada/Clutch")
        self.assertLess(result["score_breakdown"]["semantic_score"], 10)

    @patch.object(ChatAnalyzer, "is_enabled", return_value=True)
    def test_chat_snapshot_is_interval_scoped_and_unavailable_if_incomplete(self, _enabled):
        analyzer = ChatAnalyzer()
        analyzer._started_at = 100
        analyzer._thread = threading.current_thread()
        analyzer._messages.extend([
            {"timestamp": 101.2, "text": "KEKW"},
            {"timestamp": 101.5, "text": "kkkk"},
            {"timestamp": 105, "text": "fora"},
        ])
        self.assertIsNone(analyzer.signals_for_interval(99, 104))
        self.assertEqual(analyzer.signals_for_interval(100, 104), {
            "duration_seconds": 4, "message_count": 2, "reaction_count": 2, "peak_per_second": 2,
        })

    def test_migration_preserves_rows_and_persists_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.db"
            with DatabaseManager(path) as connection:
                connection.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY, title TEXT, thumbnail_path TEXT)")
                connection.execute("INSERT INTO clips (id, title) VALUES (1, 'original')")
                _migrate_clip_metadata(connection)
                _migrate_clip_metadata(connection)
                breakdown = {"audio_score": 8, "semantic_score": 7, "visual_score": None,
                             "chat_score": None, "category": "Humor/Fail"}
                connection.execute(
                    """UPDATE clips SET score_breakdown_json=?, suggested_title=?, suggested_trim_start=?,
                       suggested_trim_end=?, analysis_summary=? WHERE id=1""",
                    (json.dumps(breakdown), "Título", 1.5, 9.0, "Resumo"),
                )
            with DatabaseManager(path) as connection:
                row = connection.execute("SELECT * FROM clips WHERE id=1").fetchone()
                self.assertEqual(row["title"], "original")
                self.assertEqual(json.loads(row["score_breakdown_json"]), breakdown)
                self.assertEqual((row["suggested_title"], row["suggested_trim_start"],
                                  row["suggested_trim_end"], row["analysis_summary"]),
                                 ("Título", 1.5, 9.0, "Resumo"))


if __name__ == "__main__":
    unittest.main()
