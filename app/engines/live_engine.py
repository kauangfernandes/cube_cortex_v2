"""Gerenciamento de estado e captura de transmissões ao vivo."""

import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.database import DatabaseManager
from app.providers.base_provider import MediaContext
from app.services.ai_manager import AIManager
from app.services.chat_analyzer import ChatAnalyzer
from app.services.live_watch_worker import LiveWatchWorker, capture_segment, save_live_clip
from app.services.resource_monitor import ResourceMonitor
from config import CHUNKS_DIR


@dataclass
class _StreamSession:
    context: MediaContext
    channel_id: int | None
    worker: LiveWatchWorker
    stop: threading.Event = field(default_factory=threading.Event)
    started_at: float = field(default_factory=time.monotonic)
    capture_process: subprocess.Popen[str] | None = None


class LiveEngine:
    """Mantém lives independentes e uma fila de vigilância limitada pelo perfil."""

    def __init__(self) -> None:
        self.active_context: MediaContext | None = None
        self.active_stream: str | None = None
        self.is_live = False
        self.started_at: float | None = None
        self.watch_worker = LiveWatchWorker()
        self._session_lock = threading.RLock()
        self._session_stop = threading.Event()
        self._idle_worker = self.watch_worker
        self._sessions: dict[str, _StreamSession] = {}
        self._running_workers: set[LiveWatchWorker] = set()
        self._focused_key: str | None = None
        self._ai_watching_enabled = False

    def switch_channel(self, context: MediaContext) -> None:
        """Mantém compatibilidade com os chamadores de busca existentes."""
        self.add_or_focus_stream(context)

    @staticmethod
    def channel_key(context: MediaContext) -> str:
        platform = context.platform.strip()
        handle = context.channel_handle.strip()
        return f"{platform}:{handle}" if platform and handle else ""

    def add_or_focus_stream(self, context: MediaContext, channel_id: int | None = None) -> None:
        """Adiciona ou foca uma live sem interromper as outras."""
        with self._session_lock:
            key = self.channel_key(context)
            if not context.is_live:
                if context.content_type != "vod" and key in self._sessions:
                    self.remove_stream(key)
                elif context.content_type != "vod":
                    self._update_channel_state(context, False, None)
                elif key in self._sessions:
                    live = self._sessions[key].context
                    self._update_channel_state(live, True, live.stream_or_video_url or None)
                return
            if not key:
                raise ValueError("A transmissão precisa de plataforma e identificador do canal.")
            if key not in self._sessions:
                if len(self._sessions) >= 3:
                    raise ValueError("O limite é de 3 transmissões abertas.")
                worker = self._idle_worker if not self._sessions and not self._running_workers else LiveWatchWorker()
                worker._on_finished = self._worker_finished
                session = _StreamSession(context, channel_id, worker)
                self._sessions[key] = session
                self._update_channel_state(context, True, context.stream_or_video_url or None)
                self._ai_watching_enabled = AIManager().is_enabled()
                if ChatAnalyzer().is_enabled():
                    worker.start_chat(context)
                self._schedule_watching()
            elif channel_id is not None:
                self._sessions[key].channel_id = channel_id
            self.focus_stream(key)

    def focus_stream(self, channel_key: str) -> None:
        with self._session_lock:
            session = self._sessions.get(channel_key)
            if session is None:
                raise ValueError("Transmissão não encontrada.")
            self._focused_key = channel_key
            self.active_context = session.context
            self.active_stream = session.context.stream_or_video_url or None
            self.started_at = session.started_at
            self.is_live = True
            self.watch_worker = session.worker
            self._session_stop = session.stop

    def remove_stream(self, channel_key: str) -> None:
        with self._session_lock:
            session = self._sessions.pop(channel_key, None)
            if session is None:
                raise ValueError("Transmissão não encontrada.")
            session.stop.set()
            session.worker.reset_session()
            if session.capture_process is not None and session.capture_process.poll() is None:
                session.capture_process.terminate()
            self._update_channel_state(session.context, False, None)
            if self._focused_key == channel_key:
                if self._sessions:
                    self.focus_stream(next(reversed(self._sessions)))
                else:
                    self._focused_key = None
                    self.active_context = None
                    self.active_stream = None
                    self.started_at = None
                    self.is_live = False
                    self.watch_worker = self._idle_worker
                    self._session_stop = threading.Event()
            self._schedule_watching()

    def _worker_limit(self) -> int:
        profile = AIManager()._get_active_profile()
        config = ResourceMonitor().get_profile_config(profile)
        return min(3, max(1, int(config["max_workers"])))

    def _schedule_watching(self) -> None:
        if not self._ai_watching_enabled:
            return
        limit = self._worker_limit()
        active = [s for s in self._sessions.values() if s.worker in self._running_workers]
        for session in active[limit:]:
            session.worker.stop_watching()
        for session in self._sessions.values():
            if len(self._running_workers) >= limit:
                break
            if session.worker not in self._running_workers:
                self._running_workers.add(session.worker)
                if not session.worker.start_watching(session.context):
                    self._running_workers.discard(session.worker)

    def _worker_finished(self, worker: LiveWatchWorker) -> None:
        with self._session_lock:
            self._running_workers.discard(worker)
            self._schedule_watching()

    def status(self) -> dict:
        with self._session_lock:
            streams = []
            for key, session in self._sessions.items():
                worker_status = session.worker.status()
                streams.append({
                    "channel_key": key, "channel_id": session.channel_id,
                    "context": asdict(session.context),
                    "queued": self._ai_watching_enabled and not worker_status["active"],
                    **worker_status,
                })
            focused = self.watch_worker.status()
            return {**focused, "focused_key": self._focused_key, "active_streams": streams}

    def get_stream_worker(self, channel_key: str) -> LiveWatchWorker | None:
        with self._session_lock:
            session = self._sessions.get(channel_key)
            return session.worker if session else None

    def has_channel(self, channel_id: int) -> bool:
        with self._session_lock:
            return any(session.channel_id == channel_id for session in self._sessions.values())

    def sync_ai_watching(self, enabled: bool) -> None:
        """Sincroniza a vigilância de todas as sessões com o estado da IA."""
        with self._session_lock:
            self._ai_watching_enabled = enabled
            if enabled:
                self._schedule_watching()
            else:
                for worker in self._running_workers:
                    worker.stop_watching()

    def refresh_watch_limit(self) -> None:
        with self._session_lock:
            self._schedule_watching()

    def sync_chat_watching(self, enabled: bool) -> None:
        with self._session_lock:
            for session in self._sessions.values():
                if enabled:
                    session.worker.start_chat(session.context)
                else:
                    session.worker.stop_chat()

    def capture_live_instant_clip(self, duration_seconds: int = 30, title: str | None = None) -> dict:
        """Captura os próximos segundos da live, independentemente da IA."""
        if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int) or not 1 <= duration_seconds <= 600:
            raise ValueError("A duração deve estar entre 1 e 600 segundos.")
        with self._session_lock:
            if not self.is_live or self.active_context is None:
                raise RuntimeError("Não há uma transmissão ao vivo ativa.")
            context = self.active_context
            stop = self._session_stop
            worker = self.watch_worker
        buffer = CHUNKS_DIR / f"manual_live_{uuid.uuid4().hex}.ts"
        try:
            actual_duration = capture_segment(context, buffer, duration_seconds, stop)
            capture_end = time.time()
            spikes = worker.chat_status()["spikes"] if worker else []
            chat_score = AIManager.chat_peak_score(spikes, capture_end - duration_seconds, capture_end)
            return save_live_clip(context, buffer, 0, float(duration_seconds), stop,
                                  title or context.title or "Corte da live", self._session_lock,
                                  automatic=False, chat_score=chat_score,
                                  chat_signals=worker.chat_signals_for_interval(
                                      capture_end - actual_duration,
                                      capture_end - actual_duration + duration_seconds) if worker else None)
        finally:
            buffer.unlink(missing_ok=True)

    def capture_clip(
        self,
        output_path: Path,
        start_sec: int = 0,
        duration_seconds: int = 60,
    ) -> Path:
        """Captura um trecho da live ativa diretamente com FFmpeg."""
        if start_sec < 0 or duration_seconds <= 0:
            raise ValueError("O início e a duração do trecho são inválidos.")

        with self._session_lock:
            session = self._sessions.get(self._focused_key or "")
            if session is None or not session.context.stream_or_video_url:
                raise RuntimeError("Não há uma transmissão ao vivo ativa.")
            if session.capture_process is not None:
                raise RuntimeError("Já existe uma captura em andamento nesta transmissão.")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            command = [
                "ffmpeg", "-y", "-ss", str(start_sec), "-i",
                session.context.stream_or_video_url, "-t", str(duration_seconds),
                "-c", "copy", str(output_path),
            ]
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            session.capture_process = process
        try:
            _, stderr = process.communicate()
            if process.returncode:
                raise subprocess.CalledProcessError(
                    process.returncode,
                    command,
                    stderr=stderr,
                )
        finally:
            with self._session_lock:
                if session.capture_process is process:
                    session.capture_process = None
        return output_path

    @staticmethod
    def _update_channel_state(
        context: MediaContext,
        is_live: bool,
        stream_url: str | None,
    ) -> None:
        """Persiste o estado da sessão sem afetar outros canais."""
        with DatabaseManager() as connection:
            if context.channel_handle:
                connection.execute(
                    """
                    UPDATE channels
                    SET is_live = ?, current_stream_url = ?
                    WHERE platform = ? AND channel_handle = ?
                    """,
                    (int(is_live), stream_url, context.platform, context.channel_handle),
                )
            else:
                connection.execute(
                    """
                    UPDATE channels
                    SET is_live = ?, current_stream_url = ?
                    WHERE platform = ? AND channel_url = ?
                    """,
                    (int(is_live), stream_url, context.platform, context.stream_or_video_url),
                )
