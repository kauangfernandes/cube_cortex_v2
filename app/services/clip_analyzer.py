"""Enriquecimento local de clipes e fila sequencial de análise."""

import json
import logging
import re
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

from app.database import DatabaseManager
from app.engines.video_engine import ClipNotFoundError, VideoSourceError
from app.services.ai_manager import AIManager
from app.services.clip_scoring_engine import ClipScoringEngine
from app.services.hashtag_analyzer import HashtagAnalyzer
from app.services.resource_monitor import ResourceMonitor
from config import CLIPS_RAW_DIR

logger = logging.getLogger(__name__)


class AnalysisBusyError(RuntimeError):
    """Já existe uma análise em andamento."""


class ClipAnalyzerService:
    def analyze_and_enrich_clip(self, clip_id: int) -> dict:
        with DatabaseManager() as connection:
            row = connection.execute(
                """SELECT c.file_path, c.title, c.duration_seconds, c.source_type,
                          c.chat_signals_json, ch.channel_name, ch.channel_handle, ch.platform
                   FROM clips c LEFT JOIN channels ch ON ch.id = c.channel_id
                   WHERE c.id = ?""", (clip_id,),
            ).fetchone()
        if row is None:
            raise ClipNotFoundError("Clipe não encontrado.")
        if not row["file_path"]:
            raise VideoSourceError("O vídeo original do clipe não está disponível.")
        source = Path(row["file_path"]).resolve()
        if not source.is_relative_to(CLIPS_RAW_DIR.resolve()) or not source.is_file():
            raise VideoSourceError("O vídeo original do clipe não está disponível na pasta autorizada.")

        manager = AIManager()
        peaks, has_audio = manager._detect_audio_peaks(source)
        audio_score = max((peak[2] for peak in peaks), default=0.0)
        speech = ""
        transcript: list[dict] = []
        warnings: list[str] = []
        ai_enabled = manager.is_enabled()
        profile = manager._get_active_profile() if ai_enabled else "lite"
        if profile == "auto":
            profile = ResourceMonitor().detect_best_profile()
        if has_audio and ai_enabled:
            try:
                model = manager.get_whisper_model(profile)
                with manager._whisper_audio(source) as audio:
                    segments, _ = model.transcribe(audio)
                    for segment in segments:
                        text = str(segment.text).strip()
                        if text:
                            transcript.append({"text": text, "start": getattr(segment, "start", None),
                                               "end": getattr(segment, "end", None)})
                    speech = " ".join(item["text"] for item in transcript)
            except (ImportError, OSError, RuntimeError, ValueError, TypeError, MemoryError,
                    AttributeError, subprocess.SubprocessError) as exc:
                logger.warning("Transcrição do clipe %s indisponível: %s", clip_id, exc)
                warnings.append("Transcrição indisponível; foram usados sinais de áudio e contexto.")
        elif has_audio:
            warnings.append("IA desligada; foram usados sinais de áudio e contexto.")

        channel = row["channel_name"] or row["channel_handle"] or "Canal"
        platform = row["platform"] or "youtube"
        reason = "picos de áudio" if peaks else "áudio sem picos destacados" if has_audio else "sem faixa de áudio"
        duration = float(row["duration_seconds"] or 0)
        metadata = manager.generate_clip_metadata(
            speech, channel, platform, reason, duration=duration, audio_score=audio_score,
        )
        if not speech:
            old_title = " ".join((row["title"] or "").split())
            prefix = f"{channel}:"
            if old_title.casefold().startswith(prefix.casefold()):
                old_title = old_title[len(prefix):].strip()
            generic = re.search(
                r"destaque na live|corte autom[aá]tico|trecho da transmiss[aã]o|^live$|^corte$",
                old_title, re.I,
            )
            context = old_title if old_title and not generic and old_title.casefold() != channel.casefold() else ""
            metadata["title"] = (f"{channel}: {context}" if context else f"{channel}: trecho da transmissão")[:100]
            audio_description = (
                "Foram detectados picos de energia no áudio." if peaks
                else "Não foram detectados picos de energia no áudio." if has_audio
                else "O clipe não possui faixa de áudio."
            )
            metadata["ai_summary"] = f"A fala não está disponível para transcrição. {audio_description}"
            metadata["description"] = f"Confira este trecho de {channel}" + (f": {context}." if context else ".")

        tag_platform = {"youtube": "YT", "tiktok": "TTK", "instagram": "IG",
                        "twitch": "Twitch", "kick": "Kick"}.get(row["platform"])
        tags = HashtagAnalyzer().analyze(
            "corte_live" if row["source_type"] == "live" else "video_vod",
            tag_platform or "YT", metadata["title"], f"{speech} {row['title'] or ''}",
        )
        metadata["hashtags"] = [
            *tags["niche_tags"], *tags["viral_tags"],
            *(tags["platform_specific_tags"] if tag_platform else []),
        ]
        chat_signals = json.loads(row["chat_signals_json"]) if row["chat_signals_json"] else None
        if chat_signals is not None and not isinstance(chat_signals, dict):
            raise ValueError(f"Sinais de chat inválidos no clipe {clip_id}.")
        scoring = ClipScoringEngine().analyze(
            source, duration, transcript, row["title"] or "", channel, profile,
            has_audio, chat_signals, use_llm=ai_enabled,
        )
        with DatabaseManager() as connection:
            cursor = connection.execute(
                """UPDATE clips SET title = ?, ai_summary = ?, description = ?,
                   hashtags_json = ?, viral_score = ?, score_breakdown_json = ?,
                   suggested_title = ?, suggested_trim_start = ?, suggested_trim_end = ?,
                   analysis_summary = ? WHERE id = ?""",
                (metadata["title"], metadata["ai_summary"], metadata["description"],
                 json.dumps(metadata["hashtags"], ensure_ascii=False), scoring["viral_score"],
                 json.dumps(scoring["score_breakdown"], ensure_ascii=False), scoring["suggested_title"],
                 scoring["suggested_trim_start"], scoring["suggested_trim_end"],
                 scoring["analysis_summary"], clip_id),
            )
            if cursor.rowcount != 1:
                raise ClipNotFoundError("Clipe removido durante a análise.")
            from app.routes.clips_routes import _clip_rows, _serialize_clip

            clip = _serialize_clip(_clip_rows(connection, "WHERE c.id = ?", (clip_id,))[0])
        clip["analysis_warnings"] = warnings
        return clip


class ClipAnalysisQueue:
    """Uma única análise por vez, inclusive entre chamadas individuais e lotes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy = False
        self._status = self._empty_status()

    @staticmethod
    def _empty_status() -> dict:
        return {"running": False, "total": 0, "completed": 0, "current_title": "",
                "failed": [], "warnings": [], "updated_ids": []}

    def status(self) -> dict:
        with self._lock:
            return {**self._status, "failed": list(self._status["failed"]),
                    "warnings": list(self._status["warnings"]),
                    "updated_ids": list(self._status["updated_ids"])}

    @contextmanager
    def reserve(self):
        with self._lock:
            if self._busy:
                raise AnalysisBusyError("Já existe uma análise de clipes em andamento.")
            self._busy = True
        try:
            yield
        finally:
            with self._lock:
                self._busy = False

    def analyze_one(self, clip_id: int) -> dict:
        with self.reserve():
            return ClipAnalyzerService().analyze_and_enrich_clip(clip_id)

    def start(self, clip_ids: list[int]) -> dict:
        with self._lock:
            if self._busy:
                raise AnalysisBusyError("Já existe uma análise de clipes em andamento.")
            self._status = self._empty_status()
            self._status["total"] = len(clip_ids)
            if not clip_ids:
                return dict(self._status)
            self._busy = True
            self._status["running"] = True
            thread = threading.Thread(target=self._run, args=(clip_ids,), daemon=True)
            try:
                thread.start()
            except RuntimeError:
                self._busy = False
                self._status["running"] = False
                raise
            return {**self._status, "failed": [], "warnings": [], "updated_ids": []}

    def _run(self, clip_ids: list[int]) -> None:
        try:
            for clip_id in clip_ids:
                try:
                    with DatabaseManager() as connection:
                        row = connection.execute("SELECT title FROM clips WHERE id = ?", (clip_id,)).fetchone()
                    with self._lock:
                        self._status["current_title"] = (row["title"] if row else None) or f"Clipe #{clip_id}"
                    result = ClipAnalyzerService().analyze_and_enrich_clip(clip_id)
                    with self._lock:
                        self._status["updated_ids"].append(clip_id)
                        if result["analysis_warnings"]:
                            self._status["warnings"].append({"id": clip_id, "messages": result["analysis_warnings"]})
                except Exception as exc:
                    logger.exception("Falha ao analisar clipe %s na fila", clip_id)
                    with self._lock:
                        self._status["failed"].append({"id": clip_id, "message": str(exc)})
                finally:
                    with self._lock:
                        self._status["completed"] += 1
        finally:
            with self._lock:
                self._status["current_title"] = ""
                self._status["running"] = False
                self._busy = False
