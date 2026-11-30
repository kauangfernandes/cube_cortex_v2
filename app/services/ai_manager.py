"""Gerenciamento sob demanda dos recursos de inteligência artificial."""

from __future__ import annotations

import gc
import logging
import math
import re
import statistics
import subprocess
import threading
import warnings
import tempfile
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.database import DatabaseManager
from app.services.hashtag_analyzer import HashtagAnalyzer
from app.services.resource_monitor import ResourceMonitor

logger = logging.getLogger(__name__)


class AIDisabledError(RuntimeError):
    """Indica que uma operação de IA foi solicitada com a IA desligada."""


class AIManager:
    """Singleton que carrega e libera modelos de IA sob demanda."""

    _instance: AIManager | None = None
    _instance_lock = threading.Lock()

    def __new__(cls) -> AIManager:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._whisper_model = None
                cls._instance._model_cache_key = None
                cls._instance._cuda_disabled = False
                cls._instance._lock = threading.RLock()
            return cls._instance

    def is_enabled(self) -> bool:
        """Lê o estado da IA diretamente das configurações persistidas."""
        with DatabaseManager() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'ai_enabled'"
            ).fetchone()
        return row is not None and row["value"] == "1"

    def set_enabled(self, enabled: bool) -> dict[str, bool]:
        """Persiste o estado da IA e libera o modelo ao desligá-la."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled deve ser um valor booleano.")

        with self._lock:
            with DatabaseManager() as connection:
                connection.execute(
                    """
                    INSERT INTO app_settings (key, value) VALUES ('ai_enabled', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    ("1" if enabled else "0",),
                )
            if not enabled:
                self._whisper_model = None
                self._model_cache_key = None
                gc.collect()
        return {"enabled": enabled}

    def get_whisper_model(self, profile_name: str | None = None) -> Any:
        """Carrega o modelo Whisper somente se a IA estiver habilitada."""
        with self._lock:
            if not self.is_enabled():
                raise AIDisabledError("A IA está desativada nas configurações.")
            active_profile = self._get_active_profile()
            selected_profile = (
                active_profile
                if profile_name is None or profile_name == "auto"
                else profile_name
            )
            if selected_profile == "auto":
                selected_profile = ResourceMonitor().detect_best_profile()
            if not isinstance(selected_profile, str) or selected_profile not in {
                "lite",
                "balanced",
                "ultra_gpu",
            }:
                raise ValueError(f"Perfil de desempenho inválido: {selected_profile}")

            from faster_whisper import WhisperModel

            return self._load_whisper_model(WhisperModel, selected_profile)

    def analyze_highlights(
        self, media_path: Path, profile: str = "auto", *,
        transcript: list[dict[str, float | str]] | None = None,
    ) -> list[dict[str, float | str]]:
        """Sugere momentos relevantes por fala, picos de áudio e mudanças de cena."""
        if not self.is_enabled():
            warnings.warn(
                "Análise de destaques ignorada porque a IA está desativada.",
                RuntimeWarning,
                stacklevel=2,
            )
            return []

        selected_profile = self._get_active_profile() if profile == "auto" else profile
        if selected_profile == "auto":
            selected_profile = ResourceMonitor().detect_best_profile()
        if not isinstance(selected_profile, str) or selected_profile not in {
            "lite",
            "balanced",
            "ultra_gpu",
        }:
            raise ValueError(f"Perfil de desempenho inválido: {profile}")

        try:
            import cv2
        except ImportError:
            warnings.warn(
                "OpenCV indisponível; análise visual desativada.",
                RuntimeWarning,
                stacklevel=2,
            )
            cv2 = None

        profile_config = ResourceMonitor().get_profile_config(selected_profile)
        scene_changes = (
            self._detect_scene_changes(
                media_path, cv2, int(profile_config["opencv_fps_sample"])
            )
            if cv2 is not None
            else []
        )
        audio_peaks, has_audio = self._detect_audio_peaks(media_path)
        segments: list[Any] = []
        transcription_available = False
        if has_audio:
            try:
                with self._lock:
                    model = self.get_whisper_model(selected_profile)
                with self._whisper_audio(media_path) as audio:
                    try:
                        transcription, _ = model.transcribe(audio)
                        segments = list(transcription)
                    except RuntimeError as exc:
                        with self._lock:
                            if not self._is_cuda_error(exc) or not (
                                self._cuda_disabled or (
                                    self._model_cache_key and self._model_cache_key[1] == "cuda"
                                )
                            ):
                                raise
                            logger.warning("Falha CUDA na transcrição (%s); usando CPU.", exc)
                            self._cuda_disabled = True
                            model = self.get_whisper_model(selected_profile)
                        transcription, _ = model.transcribe(audio)
                        segments = list(transcription)
                transcription_available = True
            except AIDisabledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Transcrição indisponível (%s); usando picos de áudio do FFmpeg.",
                    exc,
                )

        suggestions: list[dict[str, float | str]] = []
        for segment in segments:
            text = str(getattr(segment, "text", "")).strip()
            if not text:
                continue
            start = float(segment.start)
            end = float(segment.end)
            if transcript is not None:
                transcript.append({"start": start, "end": end, "text": text})
            reasons = ["fala transcrita"]
            score = 0.45 + min(len(text.split()), 17) * 0.015
            overlapping_peaks = [
                peak_score for peak_start, peak_end, peak_score in audio_peaks
                if start <= peak_end and end >= peak_start
            ]
            if overlapping_peaks:
                reasons.append("pico de áudio")
                score = max(score + 0.2, max(overlapping_peaks))
            if self._overlaps(start, end, scene_changes):
                reasons.append("mudança de cena")
                score = max(0.72, score + 0.2)
            suggestions.append(
                {
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "score": round(min(score, 1.0), 3),
                    "reason": ", ".join(reasons),
                    "audio_score": max(overlapping_peaks, default=0.0),
                    "viral_score": self.calculate_viral_score(
                        text, end - start, max(overlapping_peaks, default=0.0),
                        scene_change=self._overlaps(start, end, scene_changes),
                    ),
                }
            )

        if transcript is not None and not transcript:
            if not has_audio:
                message = "Trecho sem áudio disponível."
            elif transcription_available:
                message = "Nenhuma fala detectada no trecho."
            else:
                message = "Transcrição indisponível; análise de áudio por picos."
            transcript.append({"start": 0.0, "end": 0.0, "text": message})

        for start, end, score in audio_peaks:
            if not self._covered_by_suggestion(start, end, score, suggestions):
                suggestions.append(
                    {
                        "start": round(start, 2),
                        "end": round(end, 2),
                        "score": round(score, 3),
                        "reason": "pico de áudio",
                        "audio_score": score,
                        "viral_score": self.calculate_viral_score(audio_score=score),
                    }
                )

        for start, end in scene_changes:
            if not self._covered_by_suggestion(start, end, 0.72, suggestions):
                suggestions.append(
                    {
                        "start": round(start, 2),
                        "end": round(end, 2),
                        "score": 0.72,
                        "reason": "mudança de cena",
                        "audio_score": 0.0,
                        "viral_score": self.calculate_viral_score(scene_change=True),
                    }
                )

        return sorted(
            suggestions,
            key=lambda suggestion: float(suggestion["score"]),
            reverse=True,
        )[:20]

    def generate_clip_metadata(
        self, transcript: str, channel_name: str, platform: str, reason: str,
        *, duration: float = 0.0, audio_score: float = 0.0,
        chat_score: float = 0.0, scene_change: bool = False,
    ) -> dict[str, Any]:
        """Prepara metadados locais a partir da fala e dos sinais detectados."""
        speech = " ".join(transcript.split())
        channel = (" ".join(channel_name.split()) or "Canal")[:32]
        signal = " ".join(reason.split()) or "destaque detectado"
        excerpt = re.split(r"(?<=[.!?])\s+", speech, maxsplit=1)[0].strip()
        if len(excerpt) > 65:
            excerpt = excerpt[:62].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
        if excerpt:
            title = f"{channel}: {excerpt}"
            description = f"Confira este momento de {channel}: {speech[:350]}"
            summary = f'No trecho, {channel} diz: "{excerpt.rstrip(".!?")}". Sinal detectado: {signal.rstrip(".!?")}.'
        else:
            title = f"{channel}: destaque na live"
            description = f"Confira este momento da transmissão de {channel}."
            summary = f"Um destaque foi detectado na transmissão de {channel}. Sinal detectado: {signal.rstrip('.!?')}."
        platform_code = {
            "youtube": "YT", "tiktok": "TTK", "instagram": "IG",
            "twitch": "Twitch", "kick": "Kick",
        }.get(platform.lower())
        if platform_code is None:
            raise ValueError(f"Plataforma inválida para hashtags: {platform}")
        tags = HashtagAnalyzer().analyze("corte_live", platform_code, title, speech)
        return {
            "title": title[:100],
            "description": description,
            "ai_summary": summary,
            "hashtags": [*tags["niche_tags"], *tags["viral_tags"], *tags["platform_specific_tags"]],
            "viral_score": self.calculate_viral_score(
                speech, duration, audio_score, chat_score, scene_change,
            ),
        }

    @staticmethod
    def calculate_viral_score(
        transcript: str = "", duration: float = 0.0, audio_score: float = 0.0,
        chat_score: float = 0.0, scene_change: bool = False,
    ) -> float:
        """Estima interesse a partir dos sinais observados, sem prever alcance real."""
        def normalized(value: float) -> float:
            return max(0.0, min(1.0, value)) if math.isfinite(value) else 0.0

        words = re.findall(r"\b[\wÀ-ÿ]+\b", transcript.lower())
        density = min(len(words) / max(duration, 1.0) / 3.0, 1.0)
        impact_terms = {
            "absurdo", "incrível", "inacreditável", "insano", "impossível", "surpresa",
            "vitória", "venceu", "vencer", "ganhou", "ganhei", "clutch", "gg", "wtf",
            "nossa", "caramba", "chocante", "histórico", "melhor", "gol",
        }
        impact = min(sum(word in impact_terms for word in words) / 2.0, 1.0)
        emotion = min(transcript.count("!") / 2.0 + sum(
            word.isupper() and len(word) > 2 for word in transcript.split()
        ) / 3.0, 1.0)
        score = (4.0 * normalized(audio_score) + 2.0 * density + emotion
                 + 1.5 * impact + 1.5 * normalized(chat_score)
                 + (1.0 if scene_change else 0.0))
        return round(min(10.0, score), 1)

    @staticmethod
    def chat_peak_score(spikes: list[dict], start: float, end: float) -> float:
        return max((float(spike["score"]) for spike in spikes
                    if float(spike["start"]) < end and float(spike["end"]) > start),
                   default=0.0)

    def score_clip(self, media_path: Path, duration: float, chat_score: float = 0.0) -> float:
        """Pontua um corte manual com os sinais disponíveis no arquivo."""
        peaks, _ = self._detect_audio_peaks(media_path)
        audio_score = max((peak[2] for peak in peaks), default=0.0)
        speech = ""
        scene_change = False
        if self.is_enabled():
            transcript: list[dict[str, float | str]] = []
            try:
                highlights = self.analyze_highlights(media_path, transcript=transcript)
                speech = " ".join(str(item["text"]) for item in transcript
                                  if float(item["end"]) > float(item["start"]))
                scene_change = any("mudança de cena" in str(item["reason"]) for item in highlights)
            except (OSError, RuntimeError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
                logger.warning("Análise de fala e cena indisponível para o corte manual: %s", exc)
        return self.calculate_viral_score(speech, duration, audio_score, chat_score, scene_change)

    def _get_active_profile(self) -> str:
        with DatabaseManager() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'performance_profile'"
            ).fetchone()
        profile = str(row["value"]) if row is not None else "auto"
        if profile not in {"auto", "lite", "balanced", "ultra_gpu"}:
            raise ValueError(f"Perfil de desempenho inválido no banco: {profile}")
        return profile

    def _load_whisper_model(self, model_class: Any, profile_name: str) -> Any:
        profile_config = ResourceMonitor().get_profile_config(profile_name)
        with DatabaseManager() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'whisper_model'"
            ).fetchone()

        model_name = str(row["value"]) if row is not None and row["value"] else str(
            profile_config["whisper_model"]
        )
        wants_cuda = profile_config["compute_type"] == "float16"
        device = "cuda" if wants_cuda and not self._cuda_disabled and ResourceMonitor._has_gpu() else "cpu"
        compute_type = "float16" if device == "cuda" else "int8"
        cpu_threads = 6 if wants_cuda and device == "cpu" else None
        cache_key = (model_name, device, compute_type, cpu_threads)
        if self._whisper_model is not None and self._model_cache_key == cache_key:
            return self._whisper_model

        if wants_cuda and device == "cpu":
            logger.info("CUDA indisponível; carregando Whisper em CPU com int8 e 6 threads.")
        kwargs: dict[str, str | int] = {"device": device, "compute_type": compute_type}
        if cpu_threads is not None:
            kwargs["cpu_threads"] = cpu_threads
        try:
            self._whisper_model = model_class(model_name, **kwargs)
        except RuntimeError as exc:
            if device != "cuda" or not self._is_cuda_error(exc):
                raise
            logger.warning("Falha CUDA ao carregar Whisper (%s); usando CPU.", exc)
            self._cuda_disabled = True
            return self._load_whisper_model(model_class, profile_name)
        self._model_cache_key = cache_key
        return self._whisper_model

    @staticmethod
    def _is_cuda_error(exc: RuntimeError) -> bool:
        message = str(exc).lower()
        return any(term in message for term in ("cuda", "cudnn", "cublas"))

    @staticmethod
    @contextmanager
    def _whisper_audio(media_path: Path):
        import numpy as np

        with tempfile.TemporaryDirectory(prefix="whisper_audio_") as directory:
            wav_path = Path(directory) / "audio.wav"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(media_path),
                 "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", str(wav_path)],
                check=True, capture_output=True, timeout=120,
            )
            with wave.open(str(wav_path), "rb") as wav:
                audio = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            yield audio

    @staticmethod
    def _detect_audio_peaks(media_path: Path) -> tuple[list[tuple[float, float, float]], bool]:
        audio_streams = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=index", "-of", "csv=p=0", str(media_path)],
            check=True, capture_output=True, text=True, timeout=120,
        )
        if not audio_streams.stdout.strip():
            return [], False

        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(media_path),
             "-map", "0:a:0", "-af",
             "aresample=16000,asetpts=PTS-STARTPTS,asetnsamples=n=16000:p=0,"
             "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
             "-f", "null", "-"],
            check=True, capture_output=True, text=True, timeout=120,
        )
        prefix = "lavfi.astats.Overall.RMS_level="
        rms_values = [
            10 ** (float(line[len(prefix):]) / 20)
            for line in result.stdout.splitlines() if line.startswith(prefix)
        ]
        if not rms_values:
            raise RuntimeError("FFmpeg não retornou níveis de áudio para análise.")
        if len(rms_values) < 3:
            return [], True

        median = statistics.median(rms_values)
        deviation = statistics.pstdev(rms_values)
        threshold = median + max(deviation * 1.5, 0.03)
        peaks: list[tuple[float, float, float]] = []
        for index, rms in enumerate(rms_values):
            if rms <= threshold:
                continue
            start = float(index)
            end = float(index + 1)
            score = min(0.95, 0.6 + (rms - threshold) / max(threshold, 0.05))
            if peaks and start <= peaks[-1][1]:
                previous = peaks[-1]
                peaks[-1] = (previous[0], end, max(previous[2], score))
            else:
                peaks.append((start, end, score))
        return peaks, True

    @staticmethod
    def _detect_scene_changes(
        media_path: Path, cv2_module: Any, sample_fps: int
    ) -> list[tuple[float, float]]:
        capture = cv2_module.VideoCapture(str(media_path))
        if not capture.isOpened():
            capture.release()
            raise ValueError(f"Não foi possível abrir o vídeo: {media_path}")

        changes: list[tuple[float, float]] = []
        fps = float(capture.get(cv2_module.CAP_PROP_FPS) or 0)
        frame_step = max(1, round(fps / sample_fps)) if fps > 0 else 1
        frame_index = 0
        previous_frame = None
        try:
            while True:
                success, frame = capture.read()
                if not success:
                    break
                if frame_index % frame_step == 0:
                    gray = cv2_module.cvtColor(frame, cv2_module.COLOR_BGR2GRAY)
                    if previous_frame is not None:
                        difference = cv2_module.absdiff(previous_frame, gray)
                        if cv2_module.mean(difference)[0] > 28:
                            timestamp = frame_index / fps if fps > 0 else float(frame_index)
                            changes.append(
                                (max(0.0, timestamp - 2.5), timestamp + 2.5)
                            )
                    previous_frame = gray
                frame_index += 1
        finally:
            capture.release()
        return changes

    @staticmethod
    def _covered_by_suggestion(
        start: float, end: float, score: float,
        suggestions: list[dict[str, float | str]],
    ) -> bool:
        return any(
            float(item["start"]) <= start and float(item["end"]) >= end
            and float(item["score"]) >= score
            for item in suggestions
        )

    @staticmethod
    def _overlaps(
        start: float,
        end: float,
        intervals: list[tuple[float, float] | tuple[float, float, float]]
        | list[dict[str, float | str]],
    ) -> bool:
        for interval in intervals:
            interval_start = (
                float(interval["start"]) if isinstance(interval, dict) else interval[0]
            )
            interval_end = (
                float(interval["end"]) if isinstance(interval, dict) else interval[1]
            )
            if start <= interval_end and end >= interval_start:
                return True
        return False
