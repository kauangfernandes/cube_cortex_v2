"""Captura e análise isoladas de segmentos de uma transmissão ao vivo."""

import logging
import json
import math
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from app.database import DatabaseManager
from app.providers.base_provider import MediaContext
from app.providers.instagram_provider import InstagramProvider
from app.services.ai_manager import AIManager
from app.services.chat_analyzer import ChatAnalyzer
from app.services.gameplay_capture import channel_frame_areas
from config import CHUNKS_DIR, CLIPS_RAW_DIR, LIVE_HIGHLIGHT_SCORE_THRESHOLD, THUMBS_DIR

logger = logging.getLogger(__name__)


def _can_auto_edit() -> bool:
    from app.services.license_service import LicenseError, has_feature

    try:
        return has_feature("editor")
    except LicenseError:
        logger.exception("Não foi possível verificar a licença de autoedição.")
        return False

MIN_CLIP_DURATION = 15
MAX_CLIP_DURATION = 45
LIVE_BUFFER_DURATION = 45
CLIP_COOLDOWN_SECONDS = 25
EVENT_MERGE_GAP_SECONDS = 12
PRE_ROLL_SECONDS = 8
POST_ROLL_SECONDS = 15
IDEAL_MIN_CLIP_DURATION = 25


class CaptureStopped(RuntimeError):
    """A captura foi cancelada pela troca de canal ou pelo desligamento."""


def run_capture_command(command: list[str], stop: threading.Event, timeout: float) -> str:
    """Executa um processo cancelável, sem deixar pipes bloquearem."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + timeout
        while True:
            if stop.is_set():
                raise CaptureStopped("Captura cancelada.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                stdout, stderr = process.communicate(timeout=min(0.5, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
        return stdout
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def resolve_stream(context: MediaContext, stop: threading.Event) -> list[str]:
    """Resolve novamente a página para evitar URLs HLS expiradas."""
    source = context.raw_metadata.get("webpage_url") or context.stream_or_video_url
    if not isinstance(source, str) or not source:
        raise ValueError("A transmissão não possui URL de origem.")
    if urlparse(source).path.lower().endswith(".m3u8"):
        return [source]
    cookies = []
    if context.platform == "instagram" and InstagramProvider.cookies_path.is_file():
        cookies = ["--cookies", str(InstagramProvider.cookies_path)]
    yt_dlp_command = (
        [sys.executable, "--cube-yt-dlp"]
        if getattr(sys, "frozen", False)
        else [sys.executable, "-m", "yt_dlp"]
    )
    output = run_capture_command(
        [*yt_dlp_command, "--no-playlist", "--socket-timeout", "15", *cookies,
         "-f", "best[protocol*=m3u8][vcodec^=avc1]/best[protocol*=m3u8]/best/bestvideo+bestaudio",
         "-g", "--", source],
        stop, 60,
    )
    urls = [line.strip() for line in output.splitlines() if line.strip()]
    if len(urls) not in {1, 2} or any(urlparse(url).scheme not in {"http", "https"} for url in urls):
        raise ValueError("yt-dlp não retornou URLs válidas para a transmissão.")
    return urls


def capture_segment(context: MediaContext, output: Path, duration: int, stop: threading.Event) -> float:
    streams = resolve_stream(context, stop)
    output.parent.mkdir(parents=True, exist_ok=True)
    inputs = []
    for stream in streams:
        inputs.extend(["-rw_timeout", "15000000", "-i", stream])
    mapping = ["-map", "0:v:0", "-map", "1:a:0"] if len(streams) == 2 else [
        "-map", "0:v:0", "-map", "0:a:0?",
    ]
    run_capture_command(
        ["ffmpeg", "-nostdin", "-y", *inputs, "-t", str(duration),
         *mapping, "-c", "copy", str(output)],
        stop, duration + 60,
    )
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("FFmpeg não produziu um segmento válido.")
    measured = run_capture_command(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(output)],
        stop, 20,
    )
    try:
        actual_duration = float(measured.strip())
    except ValueError as exc:
        raise RuntimeError("Não foi possível verificar a duração do segmento.") from exc
    if not math.isfinite(actual_duration) or actual_duration < duration - 0.25:
        raise RuntimeError(f"Segmento incompleto: {actual_duration:.1f} de {duration} segundos.")
    return actual_duration


def save_live_clip(
    context: MediaContext, source: Path, start: float, end: float,
    stop: threading.Event, title: str, commit_lock: threading.Lock, *,
    automatic: bool = False, metadata: dict | None = None, chat_score: float = 0.0,
    chat_signals: dict | None = None,
) -> dict:
    """Recorta com precisão, cria a thumbnail e persiste os arquivos juntos."""
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
        raise ValueError("Intervalo de destaque inválido.")
    if automatic and not MIN_CLIP_DURATION <= end - start <= MAX_CLIP_DURATION:
        raise ValueError("Duração inválida para um corte automático.")
    CLIPS_RAW_DIR.mkdir(parents=True, exist_ok=True)
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    identifier = uuid.uuid4().hex
    output = CLIPS_RAW_DIR / f"live_{identifier}.mp4"
    thumbnail = THUMBS_DIR / f"live_{identifier}.jpg"
    try:
        run_capture_command(
            ["ffmpeg", "-nostdin", "-y", "-i", str(source), "-ss", str(start),
             "-t", str(end - start), "-map", "0:v:0", "-map", "0:a:0?",
             "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac",
             "-movflags", "+faststart", str(output)],
            stop, 180,
        )
        clip_duration = end - start
        if automatic:
            measured = run_capture_command(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(output)],
                stop, 20,
            )
            try:
                clip_duration = float(measured.strip())
            except ValueError as exc:
                raise RuntimeError("Não foi possível verificar a duração do corte.") from exc
            if not math.isfinite(clip_duration) or not MIN_CLIP_DURATION <= clip_duration <= MAX_CLIP_DURATION:
                raise RuntimeError(f"Duração do corte automático fora dos limites: {clip_duration:.3f}s.")
        run_capture_command(
            ["ffmpeg", "-nostdin", "-y", "-i", str(output), "-frames:v", "1",
             "-update", "1", str(thumbnail)],
            stop, 30,
        )
        if metadata is not None:
            viral_score = metadata["viral_score"]
        else:
            try:
                viral_score = AIManager().score_clip(output, clip_duration, chat_score)
            except (OSError, RuntimeError, ValueError, AttributeError, sqlite3.Error,
                    subprocess.SubprocessError) as exc:
                logger.warning("Não foi possível pontuar o corte manual: %s", exc)
                viral_score = 0.0
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with commit_lock:
            if stop.is_set():
                raise CaptureStopped("Captura cancelada antes de salvar.")
            with DatabaseManager() as connection:
                channel = connection.execute(
                    """SELECT id FROM channels WHERE platform = ? AND
                       ((channel_handle <> '' AND channel_handle = ?) OR current_stream_url = ?)
                       ORDER BY id DESC LIMIT 1""",
                    (context.platform, context.channel_handle, context.stream_or_video_url),
                ).fetchone()
                if channel is None:
                    raise RuntimeError("O canal da transmissão não está cadastrado.")
                areas = channel_frame_areas(connection, channel["id"]) if automatic else None
                cursor = connection.execute(
                    """INSERT INTO clips (channel_id, source_type, source_url, title,
                       file_path, thumbnail_path, duration_seconds, status,
                       description, ai_summary, hashtags_json, viral_score, created_at, chat_signals_json,
                       frame_areas_json)
                       VALUES (?, 'live', ?, ?, ?, ?, ?, 'captured', ?, ?, ?, ?, ?, ?, ?)""",
                    (channel["id"], context.stream_or_video_url, title, str(output),
                     str(thumbnail), clip_duration, metadata["description"] if metadata else None,
                     metadata["ai_summary"] if metadata else None,
                     json.dumps(metadata["hashtags"], ensure_ascii=False) if metadata else None,
                     viral_score, created_at, json.dumps(chat_signals) if chat_signals is not None else None,
                     json.dumps(areas) if areas else None),
                )
                clip_id = int(cursor.lastrowid)
        return {"id": clip_id, "channel_id": channel["id"],
                "channel_name": context.channel_name, "source_type": "live", "title": title,
                "file_path": str(output), "thumbnail_path": str(thumbnail),
                "duration_seconds": clip_duration, "status": "captured",
                "viral_score": viral_score, "created_at": created_at}
    except Exception:
        output.unlink(missing_ok=True)
        thumbnail.unlink(missing_ok=True)
        raise


def select_live_clip_window(
    highlights: list[dict[str, float | str]], duration: float,
) -> tuple[float, float] | None:
    """Seleciona e contextualiza o grupo de eventos mais relevante do buffer."""
    selection = _select_live_clip_event(highlights, duration)
    return selection[:2] if selection is not None else None


def _select_live_clip_event(
    highlights: list[dict[str, float | str]], duration: float,
) -> tuple[float, float, float, float] | None:
    if not math.isfinite(duration) or duration < MIN_CLIP_DURATION:
        return None

    events: list[tuple[float, float, float]] = []
    for highlight in highlights:
        start, end, score = (
            float(highlight["start"]), float(highlight["end"]),
            float(highlight["score"]),
        )
        if (math.isfinite(start) and math.isfinite(end) and math.isfinite(score)
                and score >= LIVE_HIGHLIGHT_SCORE_THRESHOLD
                and 0 <= start < min(end, duration)):
            events.append((start, min(end, duration), score))

    groups: list[tuple[float, float, float]] = []
    for start, end, score in sorted(events):
        if (groups and start - groups[-1][1] < EVENT_MERGE_GAP_SECONDS
                and max(end, groups[-1][1]) - groups[-1][0] <= MAX_CLIP_DURATION):
            first, previous_end, previous_score = groups[-1]
            groups[-1] = (first, max(previous_end, end), max(previous_score, score))
        else:
            groups.append((start, end, score))
    if not groups:
        return None

    event_start, event_end, _ = max(groups, key=lambda group: group[2])
    target = min(
        duration, MAX_CLIP_DURATION,
        max(IDEAL_MIN_CLIP_DURATION, event_end - event_start + PRE_ROLL_SECONDS + POST_ROLL_SECONDS),
    )
    start = max(0.0, min(event_start - PRE_ROLL_SECONDS, duration - target))
    start = max(start, event_end - target)
    return start, start + target, event_start, event_end


class LiveWatchWorker:
    """Vigia uma live por vez sem compartilhar o processo de captura do editor."""

    _auto_edit_queue: queue.Queue[tuple["LiveWatchWorker", int, threading.Event, str | None, str | None, bool]] = queue.Queue()
    _auto_edit_lock = threading.Lock()
    _auto_edit_thread: threading.Thread | None = None

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._analysis_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cycles = 0
        self._clips_count = 0
        self._clips: list[dict] = []
        self._transcript: deque[dict] = deque(maxlen=30)
        self._chat_analyzer = ChatAnalyzer()
        self._error: str | None = None
        self._on_finished: Callable[["LiveWatchWorker"], None] | None = None

    def start_chat(self, context: MediaContext) -> None:
        self._chat_analyzer.start(context)

    def stop_chat(self) -> None:
        self._chat_analyzer.stop()

    def chat_status(self) -> dict:
        return self._chat_analyzer.status()

    def chat_signals_for_interval(self, start: float, end: float) -> dict | None:
        return self._chat_analyzer.signals_for_interval(start, end)

    def wait_for_chat_update(self, revision: int, timeout: float = 15) -> int:
        return self._chat_analyzer.wait_for_update(revision, timeout)

    def _schedule_auto_edit(self, clip_id: int, stop: threading.Event) -> bool:
        job_id = None
        try:
            with DatabaseManager() as connection:
                row = connection.execute(
                    "SELECT value FROM app_settings WHERE key = 'auto_edit_on_capture'"
                ).fetchone()
                clip = connection.execute("SELECT frame_areas_json FROM clips WHERE id = ?", (clip_id,)).fetchone()
                frame_areas = clip["frame_areas_json"] if clip else None
                gameplay = bool(frame_areas)
                auto_edit = bool(row and row["value"] == "1") and _can_auto_edit()
                job_id = uuid.uuid4().hex if gameplay else None
                if gameplay:
                    connection.execute(
                        "UPDATE clips SET gameplay_render_status = 'queued', gameplay_render_error = NULL, "
                        "gameplay_render_job_id = ? WHERE id = ?", (job_id, clip_id),
                    )
            if not gameplay and not auto_edit:
                return True
            cls = type(self)
            with cls._auto_edit_lock:
                if cls._auto_edit_thread is None or not cls._auto_edit_thread.is_alive():
                    cls._auto_edit_thread = threading.Thread(target=cls._run_auto_edits, daemon=True)
                    cls._auto_edit_thread.start()
                cls._auto_edit_queue.put((self, clip_id, stop, frame_areas, job_id, auto_edit))
            return True
        except (sqlite3.Error, RuntimeError):
            logger.exception("Não foi possível agendar a edição do clipe %s.", clip_id)
            if job_id:
                try:
                    with DatabaseManager() as connection:
                        connection.execute(
                            "UPDATE clips SET gameplay_render_status = 'failed', gameplay_render_error = ? "
                            "WHERE id = ? AND gameplay_render_job_id = ?",
                            ("Não foi possível agendar a composição.", clip_id, job_id),
                        )
                except sqlite3.Error:
                    logger.exception("Não foi possível registrar a falha de agendamento do clipe %s", clip_id)
            with self._lock:
                if not stop.is_set():
                    self._error = "Não foi possível agendar a autoedição do clipe."
            return False

    @classmethod
    def _run_auto_edits(cls) -> None:
        from app.services.auto_editor import AutoEditorService
        from app.services.gameplay_capture import compose_clip

        while True:
            worker, clip_id, stop, frame_areas, job_id, auto_edit = cls._auto_edit_queue.get()
            gameplay = bool(frame_areas)
            try:
                if gameplay:
                    with DatabaseManager() as connection:
                        result = connection.execute(
                            "UPDATE clips SET gameplay_render_status = 'rendering' "
                            "WHERE id = ? AND frame_areas_json = ? AND gameplay_render_job_id = ?",
                            (clip_id, frame_areas, job_id)
                        )
                        if not result.rowcount:
                            continue
                if auto_edit and _can_auto_edit():
                    if gameplay:
                        AutoEditorService().auto_edit_clip(clip_id, expected_gameplay_job_id=job_id)
                    else:
                        AutoEditorService().auto_edit_clip(clip_id)
                elif gameplay:
                    compose_clip(clip_id, frame_areas, job_id)
                if gameplay:
                    with DatabaseManager() as connection:
                        connection.execute(
                            "UPDATE clips SET gameplay_render_status = 'done', gameplay_render_error = NULL "
                            "WHERE id = ? AND frame_areas_json = ? AND gameplay_render_job_id = ?",
                            (clip_id, frame_areas, job_id)
                        )
            except Exception as exc:
                logger.exception("Falha na autoedição automática do clipe %s", clip_id)
                if gameplay:
                    try:
                        with DatabaseManager() as connection:
                            connection.execute(
                                "UPDATE clips SET gameplay_render_status = 'failed', gameplay_render_error = ? "
                                "WHERE id = ? AND frame_areas_json = ? AND gameplay_render_job_id = ?",
                                (str(exc) or "Falha na composição.", clip_id, frame_areas, job_id)
                            )
                    except sqlite3.Error:
                        logger.exception("Não foi possível registrar a falha de composição do clipe %s", clip_id)
                with worker._lock:
                    if not stop.is_set():
                        worker._error = f"Falha na autoedição do clipe {clip_id}."
            finally:
                cls._auto_edit_queue.task_done()

    def start_watching(self, context: MediaContext) -> bool:
        if not context.is_live or not AIManager().is_enabled():
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and not self._stop.is_set():
                return False
            self._stop = threading.Event()
            self._error = None
            self._thread = threading.Thread(target=self._run, args=(context, self._stop), daemon=True)
            self._thread.start()
            return True

    def _run(self, context: MediaContext, stop: threading.Event) -> None:
        try:
            self._watch(context, stop)
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
            if self._on_finished is not None:
                self._on_finished(self)

    def stop_watching(self) -> None:
        with self._lock:
            self._stop.set()

    def reset_session(self) -> None:
        with self._lock:
            self._stop.set()
            self._cycles = 0
            self._clips_count = 0
            self._clips = []
            self._transcript.clear()
            self._error = None
        self._chat_analyzer.reset()

    def status(self) -> dict:
        with self._lock:
            status = {"active": bool(self._thread and self._thread.is_alive() and not self._stop.is_set()),
                      "cycles": self._cycles, "clips_count": self._clips_count,
                      "clips": list(self._clips), "error": self._error,
                      "live_transcript": [line.copy() for line in self._transcript]}
        status.update(self._chat_analyzer.status())
        return status

    def _watch(self, context: MediaContext, stop: threading.Event) -> None:
        last_clip_time: float | None = None
        while not stop.is_set() and context.is_live:
            buffer = CHUNKS_DIR / f"live_{uuid.uuid4().hex}.ts"
            try:
                if not AIManager().is_enabled():
                    break
                duration = capture_segment(context, buffer, LIVE_BUFFER_DURATION, stop)
                capture_start = datetime.now().astimezone() - timedelta(seconds=duration)
                transcript: list[dict[str, float | str]] = []
                with self._analysis_lock:
                    if stop.is_set() or not AIManager().is_enabled():
                        break
                    highlights = AIManager().analyze_highlights(buffer, transcript=transcript)
                if stop.is_set() or not AIManager().is_enabled():
                    break
                lines = [
                    {"time": (capture_start + timedelta(seconds=float(item["start"]))).strftime("%H:%M:%S"),
                     "text": str(item["text"]), "highlight": False}
                    for item in transcript
                ]
                with self._lock:
                    if stop.is_set():
                        break
                    self._cycles += 1
                    self._error = None
                    self._transcript.extend(lines)
                selection = _select_live_clip_event(highlights, duration)
                if selection and (last_clip_time is None
                               or time.monotonic() - last_clip_time >= CLIP_COOLDOWN_SECONDS):
                    start, end, event_start, event_end = selection
                    def speech_between(left: float, right: float) -> str:
                        return " ".join(
                            str(item["text"]) for item in transcript
                            if float(item["end"]) > float(item["start"])
                            and float(item["start"]) < right and float(item["end"]) > left
                        )

                    speech = speech_between(event_start, event_end) or speech_between(start, end)
                    matching = [
                        h for h in highlights
                        if float(h["start"]) <= event_end and float(h["end"]) >= event_start
                        and float(h["score"]) >= LIVE_HIGHLIGHT_SCORE_THRESHOLD
                    ]
                    reason = str(max(matching, key=lambda h: float(h["score"]))["reason"])
                    chat_score = AIManager.chat_peak_score(
                        self._chat_analyzer.status()["spikes"],
                        capture_start.timestamp() + event_start,
                        capture_start.timestamp() + event_end,
                    )
                    metadata = AIManager().generate_clip_metadata(
                        speech, context.channel_name or context.channel_handle, context.platform, reason,
                        duration=event_end - event_start,
                        audio_score=max((float(h.get("audio_score", 0.0)) for h in matching), default=0.0),
                        chat_score=chat_score,
                        scene_change=any("mudança de cena" in str(h["reason"]) for h in matching),
                    )
                    clip = save_live_clip(context, buffer, start, end,
                                          stop, metadata["title"], self._lock,
                                          automatic=True, metadata=metadata,
                                          chat_signals=self._chat_analyzer.signals_for_interval(
                                              capture_start.timestamp() + start, capture_start.timestamp() + end))
                    last_clip_time = time.monotonic()
                    with self._lock:
                        if not stop.is_set():
                            self._clips.append(clip)
                            self._clips_count += 1
                            del self._clips[:-50]
                            for item, line in zip(transcript, lines):
                                line_start, line_end = float(item["start"]), float(item["end"])
                                line["highlight"] = line_end > line_start and any(
                                    float(h["score"]) >= LIVE_HIGHLIGHT_SCORE_THRESHOLD
                                    and float(h["start"]) <= line_end
                                    and float(h["end"]) >= line_start
                                    and float(h["start"]) <= event_end
                                    and float(h["end"]) >= event_start
                                    for h in highlights
                                )
                    self._schedule_auto_edit(clip["id"], stop)
            except CaptureStopped:
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                logger.warning("Falha temporária de captura ou processamento da live %s (%s).",
                               context.channel_handle, type(exc).__name__)
                with self._lock:
                    if not stop.is_set():
                        self._error = "Falha na captura ou processamento da live; tentando novamente."
                if stop.wait(5):
                    break
            except Exception as exc:
                logger.exception("Falha na vigilância da live %s", context.channel_handle)
                with self._lock:
                    if not stop.is_set():
                        self._error = str(exc)
                if stop.wait(5):
                    break
            finally:
                try:
                    buffer.unlink(missing_ok=True)
                except OSError:
                    logger.exception("Não foi possível remover o segmento temporário %s", buffer)
