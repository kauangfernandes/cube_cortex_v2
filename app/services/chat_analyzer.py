"""Análise isolada de picos de mensagens e reações do chat."""

from collections import deque
from datetime import datetime, timezone
import json
import logging
import math
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from app.database import DatabaseManager
from app.providers.base_provider import MediaContext
from app.providers.kick_provider import KickProvider

logger = logging.getLogger(__name__)
KICK_CHAT_RETRY_SECONDS = 5
KICK_PUSHER_URL = (
    "wss://ws-us2.pusher.com/app/32cbd69e4b950bf97679"
    "?protocol=7&client=js&version=8.4.0-rc2&flash=false"
)
KICK_PUSHER_CURRENT_URL = (
    "wss://ws-us2.pusher.com/app/34bf7a0ff419a2a775b9"
    "?protocol=7&client=js&version=8.4.0-rc2&flash=false"
)


class ChatAnalyzer:
    """Controla e analisa sinais de engajamento sem afetar cortes."""

    _HIGHLIGHT_TERMS = {"kkk", "kkkk", "clips", "clip", "wtf", "carai", "mds", "gg"}
    _EMOTE_REPETITION = re.compile(r"\b([\w-]+)(?:\s+\1){2,}\b", re.IGNORECASE)
    _KICK_EMOTE_REPETITION = re.compile(r"(\[emote:\d+:[^\]]+\])(?:\s*\1)+", re.IGNORECASE)
    _EMOJI_REPETITION = re.compile(r"([\U0001f300-\U0001faff\u2600-\u27bf])\ufe0f?(?:\s*\1\ufe0f?)+")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._revision = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen[str] | None = None
        self._socket: Any = None
        self._messages: deque[dict[str, Any]] = deque(maxlen=100)
        self._kick_seen_ids: set[str] = set()
        self._warning: str | None = None
        self._started_at: float | None = None

    def start(self, context: MediaContext) -> None:
        """Inicia a coleta pública independentemente da vigilância de cortes."""
        self.stop()
        with self._lock:
            self._messages.clear()
            if not context.is_live or not context.chat_available:
                self._warning = "Chat público indisponível para esta transmissão."
                self._notify_change()
                return
            if context.platform == "youtube" and re.fullmatch(r"[A-Za-z0-9_-]{11}", context.media_id):
                self._messages = deque(maxlen=100)
                target = self._collect_youtube
                args = (context.media_id,)
            elif context.platform == "kick" and KickProvider._HANDLE_PATTERN.fullmatch(context.channel_handle):
                chatroom_id = context.raw_metadata.get("chatroom_id")
                if isinstance(chatroom_id, bool) or not str(chatroom_id).isdigit() or int(chatroom_id) <= 0:
                    self._warning = "Chat da Kick indisponível: identificador da sala não encontrado."
                    self._notify_change()
                    return
                self._messages = deque(maxlen=50)
                target = self._collect_kick
                args = (context.channel_handle, int(chatroom_id))
            else:
                self._warning = "A coleta de chat público não está disponível nesta plataforma."
                self._notify_change()
                return
            self._warning = None
            self._started_at = None
            stop = threading.Event()
            self._stop = stop
            self._thread = threading.Thread(
                target=target, args=(*args, stop), daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            process = self._process
            socket = self._socket
            thread = self._thread
            self._thread = None
            self._process = None
            self._socket = None
            self._messages.clear()
            self._warning = None
            self._started_at = None
            self._notify_change()
            if process is not None and process.poll() is None:
                process.terminate()
        if socket is not None:
            transport = socket.sock
            if transport is not None and not transport.connected:
                socket.keep_running = False
                transport.shutdown()
            else:
                socket.close(timeout=0)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)

    def reset(self) -> None:
        self.stop()
        with self._lock:
            self._kick_seen_ids.clear()

    def _notify_change(self) -> None:
        self._revision += 1
        self._changed.notify_all()

    def wait_for_update(self, revision: int, timeout: float = 15) -> int:
        with self._changed:
            self._changed.wait_for(lambda: self._revision != revision, timeout=timeout)
            return self._revision

    def status(self) -> dict[str, Any]:
        with self._lock:
            messages = list(self._messages)
            warning = self._warning
        if messages and not self.is_enabled():
            return {"recent_messages": [], "spikes": [], "chat_warning": None}
        spikes = self.analyze_chat_spikes(messages) if messages else []
        recent = [
            {
                "id": message["id"],
                "author": message["author"],
                "text": message["text"],
                "highlight": message.get("highlight", False) or self._is_highlight(message["text"]) or any(
                    float(spike["start"]) <= message["timestamp"] < float(spike["end"])
                    for spike in spikes
                ),
            }
            for message in messages
        ]
        return {"recent_messages": recent, "spikes": spikes, "chat_warning": warning}

    def signals_for_interval(self, start: float, end: float) -> dict[str, float | int] | None:
        """Obtém agregados somente quando a coleta cobre todo o intervalo."""
        if not self.is_enabled():
            return None
        with self._lock:
            messages = list(self._messages)
            if (self._started_at is None or start < self._started_at or end <= start
                    or self._thread is None or not self._thread.is_alive() or self._warning
                    or (len(messages) == self._messages.maxlen
                        and messages and min(float(item["timestamp"]) for item in messages) > start)):
                return None
        selected = [message for message in messages if start <= float(message["timestamp"]) < end]
        buckets: dict[int, int] = {}
        reactions = 0
        for message in selected:
            bucket = int(float(message["timestamp"]) - start)
            buckets[bucket] = buckets.get(bucket, 0) + 1
            if re.search(r"\b(?:k{3,}|kekw|lul|omegalul|mds|clips?)\b", message["text"], re.I):
                reactions += 1
        return {"duration_seconds": end - start, "message_count": len(selected),
                "reaction_count": reactions, "peak_per_second": max(buckets.values(), default=0)}

    def _collect_kick(self, handle: str, chatroom_id: int, stop: threading.Event) -> None:
        try:
            import websocket
        except ImportError as exc:
            logger.warning("websocket-client indisponível para o chat da Kick: %s", exc)
            with self._lock:
                if not stop.is_set():
                    self._warning = "Chat da Kick indisponível: instale websocket-client."
                    self._notify_change()
            return

        channel = f"chatrooms.{chatroom_id}.v2"
        url = KICK_PUSHER_URL
        retry_immediately = False

        def on_open(socket: Any) -> None:
            if stop.is_set():
                socket.close(timeout=0)
                return
            socket.send(json.dumps({
                "event": "pusher:subscribe", "data": {"auth": "", "channel": channel},
            }))

        def on_message(socket: Any, raw: str) -> None:
            nonlocal url, retry_immediately
            try:
                event = json.loads(raw)
                if not isinstance(event, dict):
                    raise ValueError("Evento não é um objeto.")
                name = event.get("event")
                if name == "pusher:ping":
                    if not stop.is_set():
                        socket.send(json.dumps({"event": "pusher:pong", "data": {}}))
                    return
                if name == "pusher_internal:subscription_succeeded" and event.get("channel") == channel:
                    with self._lock:
                        if not stop.is_set():
                            self._warning = None
                            self._started_at = time.time()
                            self._notify_change()
                    return
                if name in {"pusher:error", "pusher_internal:subscription_error"}:
                    detail = event.get("data")
                    if isinstance(detail, str):
                        detail = json.loads(detail)
                    on_error(socket, f"Erro Pusher: {detail}")
                    if (name == "pusher:error" and isinstance(detail, dict)
                            and detail.get("code") == 4001 and url == KICK_PUSHER_URL):
                        logger.warning("Chave Pusher antiga rejeitada; usando a chave pública atual da Kick.")
                        url = KICK_PUSHER_CURRENT_URL
                        retry_immediately = True
                    socket.close(timeout=0)
                    return
                if name != "App\\Events\\ChatMessageEvent" or event.get("channel", channel) != channel:
                    return
                payload = json.loads(event["data"])
                message = self._parse_kick_message(payload)
                if message is None:
                    raise ValueError("Mensagem incompleta.")
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Evento inválido do chat da Kick para %s: %s", handle, exc)
                return
            with self._lock:
                if not stop.is_set() and message["id"] not in self._kick_seen_ids:
                    self._kick_seen_ids.add(message["id"])
                    self._messages.append(message)
                    if self._started_at is None or self._warning:
                        self._started_at = time.time()
                    self._warning = None
                    self._notify_change()

        def on_error(_socket: Any, error: Any) -> None:
            if not stop.is_set():
                logger.warning("Falha no WebSocket do chat da Kick para %s: %s", handle, error)
                with self._lock:
                    if not stop.is_set():
                        self._warning = "Chat público da Kick indisponível; tentando novamente."
                        self._started_at = None
                        self._notify_change()

        while not stop.is_set():
            socket = websocket.WebSocketApp(
                url, on_open=on_open, on_message=on_message, on_error=on_error,
            )
            with self._lock:
                if stop.is_set():
                    return
                self._socket = socket
            try:
                socket.run_forever(ping_interval=30, ping_timeout=10)
            except (OSError, websocket.WebSocketException) as exc:
                on_error(socket, exc)
            finally:
                with self._lock:
                    if self._socket is socket:
                        self._socket = None
            if not stop.is_set():
                on_error(socket, "conexão encerrada")
            delay = 0 if retry_immediately else KICK_CHAT_RETRY_SECONDS
            retry_immediately = False
            if stop.wait(delay):
                return

    @classmethod
    def _parse_kick_message(cls, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        identifier = item.get("id")
        sender = item.get("sender")
        author = sender.get("username") if isinstance(sender, dict) else None
        text = item.get("content")
        if (isinstance(identifier, bool) or not isinstance(identifier, (str, int))
                or not str(identifier) or not isinstance(author, str) or not author.strip()
                or not isinstance(text, str) or not text.strip()):
            return None
        timestamp = time.time()
        created_at = item.get("created_at")
        if isinstance(created_at, str):
            try:
                parsed = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                timestamp = parsed.timestamp()
            except (ValueError, OverflowError, OSError):
                logger.warning("Timestamp inválido no chat da Kick: %s", created_at)
        text = text.strip()
        return {
            "id": str(identifier), "author": author.strip(), "text": text,
            "highlight": cls._is_highlight(text), "timestamp": timestamp,
        }

    def _collect_youtube(self, video_id: str, stop: threading.Event) -> None:
        command = (
            [sys.executable, "--cube-youtube-chat", video_id]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-u", str(Path(__file__).with_name("youtube_chat_stream.py")), video_id]
        )
        while not stop.is_set():
            try:
                with tempfile.TemporaryDirectory(prefix="cube-chat-") as directory, tempfile.TemporaryFile() as errors:
                    process = subprocess.Popen(
                        command, cwd=directory, stdout=subprocess.PIPE, stderr=errors,
                        text=True, encoding="utf-8", errors="replace",
                    )
                    with self._lock:
                        if stop.is_set():
                            process.terminate()
                        else:
                            self._process = process
                    assert process.stdout is not None
                    for line in process.stdout:
                        if stop.is_set():
                            break
                        try:
                            action = json.loads(line)
                        except json.JSONDecodeError:
                            logger.warning("Resposta inválida recebida do chat do YouTube.")
                            continue
                        message = self._parse_youtube_action(action)
                        if message is not None:
                            with self._lock:
                                if not stop.is_set() and not any(
                                    item["id"] == message["id"] for item in self._messages
                                ):
                                    self._messages.append(message)
                                    if self._started_at is None or self._warning:
                                        self._started_at = time.time()
                                    self._warning = None
                                    self._notify_change()
                    process.stdout.close()
                    if stop.is_set() and process.poll() is None:
                        process.terminate()
                    returncode = process.wait()
                    with self._lock:
                        if self._process is process:
                            self._process = None
                    if stop.is_set():
                        return
                    errors.seek(0)
                    detail = errors.read(4096).decode("utf-8", "replace").strip()
                    logger.warning("Coleta de chat do YouTube encerrada (%s): %s", returncode, detail)
            except OSError as exc:
                logger.warning("Falha na coleta de chat do YouTube: %s", exc)
            with self._lock:
                if not stop.is_set():
                    self._warning = "Chat público indisponível; tentando novamente."
                    self._started_at = None
                    self._notify_change()
            if stop.wait(15):
                return

    @staticmethod
    def _parse_youtube_action(action: Any) -> dict[str, Any] | None:
        if not isinstance(action, dict):
            return None
        replay = action.get("replayChatItemAction", {})
        if not isinstance(replay, dict):
            return None
        actions = replay.get("actions", [])
        if not isinstance(actions, list):
            return None
        for item in actions:
            if not isinstance(item, dict):
                continue
            add = item.get("addChatItemAction", {})
            renderer = add.get("item", {}) if isinstance(add, dict) else {}
            if not isinstance(renderer, dict):
                continue
            message = renderer.get("liveChatTextMessageRenderer") or renderer.get("liveChatPaidMessageRenderer")
            if not isinstance(message, dict):
                continue
            author_data = message.get("authorName", {})
            author = author_data.get("simpleText", "") if isinstance(author_data, dict) else ""
            body = message.get("message", {})
            runs = body.get("runs", []) if isinstance(body, dict) else []
            if not isinstance(runs, list):
                continue
            parts = []
            for run in runs:
                if not isinstance(run, dict):
                    continue
                if isinstance(run.get("text"), str):
                    parts.append(run["text"])
                elif isinstance(run.get("emoji"), dict):
                    shortcuts = run["emoji"].get("shortcuts")
                    if isinstance(shortcuts, list) and shortcuts and isinstance(shortcuts[0], str):
                        parts.append(shortcuts[0])
            text = "".join(parts).strip()
            identifier = message.get("id")
            if not isinstance(identifier, str) or not identifier or not isinstance(author, str) or not text:
                continue
            try:
                timestamp = int(message["timestampUsec"]) / 1_000_000
            except (KeyError, TypeError, ValueError, OverflowError):
                timestamp = time.time()
            return {"id": identifier, "author": author, "text": text, "timestamp": timestamp}
        return None

    @classmethod
    def _is_highlight(cls, text: str) -> bool:
        return bool(
            set(re.findall(r"\w+", text.lower())) & cls._HIGHLIGHT_TERMS
            or cls._EMOTE_REPETITION.search(text)
            or cls._KICK_EMOTE_REPETITION.search(text)
            or cls._EMOJI_REPETITION.search(text)
        )

    def is_enabled(self) -> bool:
        """Lê o estado da análise de chat no SQLite."""
        from app.services.license_service import LicenseError, has_feature

        try:
            if not has_feature("chat_analysis"):
                return False
        except LicenseError:
            logging.getLogger(__name__).exception("Não foi possível verificar a licença de análise de chat.")
            return False
        with DatabaseManager() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'chat_analysis_enabled'"
            ).fetchone()
        return row is not None and row["value"] == "1"

    def set_enabled(self, enabled: bool) -> dict[str, bool]:
        """Persiste o estado independente da análise de chat."""
        if not isinstance(enabled, bool):
            raise ValueError("enabled deve ser um valor booleano.")
        with DatabaseManager() as connection:
            connection.execute(
                """
                INSERT INTO app_settings (key, value)
                VALUES ('chat_analysis_enabled', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                ("1" if enabled else "0",),
            )
        return {"enabled": enabled}

    def analyze_chat_spikes(
        self, messages: list[dict[str, Any]]
    ) -> list[dict[str, float | int | str]]:
        """Agrupa mensagens em janelas de dez segundos e pontua picos."""
        if not self.is_enabled():
            return []

        buckets: dict[int, dict[str, Any]] = {}
        for message in messages:
            timestamp = self._message_timestamp(message)
            if timestamp is None:
                continue
            bucket_index = int(timestamp // 10)
            bucket = buckets.setdefault(
                bucket_index,
                {"count": 0, "reactions": 0, "signals": 0},
            )
            bucket["count"] += 1
            bucket["reactions"] += self._reaction_count(message)
            text = self._message_text(message)
            if self._is_highlight(text):
                bucket["signals"] += 1

        if not buckets:
            return []

        counts = [int(bucket["count"]) for bucket in buckets.values()]
        average = sum(counts) / len(counts)
        deviation = math.sqrt(
            sum((count - average) ** 2 for count in counts) / len(counts)
        )
        threshold = max(3, average + deviation)
        spikes: list[dict[str, float | int | str]] = []
        for bucket_index, bucket in sorted(buckets.items()):
            count = int(bucket["count"])
            reactions = int(bucket["reactions"])
            signals = int(bucket["signals"])
            if count < threshold and signals < 2 and reactions < 3:
                continue
            score = min(
                1.0,
                0.35
                + min(count / max(threshold, 1), 2) * 0.2
                + min(signals * 0.1, 0.2)
                + min(reactions * 0.02, 0.2),
            )
            reasons = [f"{count} mensagens em 10 s"]
            if signals:
                reasons.append(f"{signals} mensagens com termos/emotes de destaque")
            if reactions:
                reasons.append(f"{reactions} reações")
            spikes.append(
                {
                    "start": float(bucket_index * 10),
                    "end": float(bucket_index * 10 + 10),
                    "score": round(score, 3),
                    "message_count": count,
                    "reason": "; ".join(reasons),
                }
            )
        return sorted(spikes, key=lambda spike: float(spike["score"]), reverse=True)

    @staticmethod
    def _message_timestamp(message: dict[str, Any]) -> float | None:
        value = message.get("timestamp", message.get("time"))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    @staticmethod
    def _message_text(message: dict[str, Any]) -> str:
        for key in ("text", "message", "content"):
            value = message.get(key)
            if isinstance(value, str):
                return value
        return ""

    @staticmethod
    def _reaction_count(message: dict[str, Any]) -> int:
        value = message.get("reactions", message.get("reaction_count", 0))
        if isinstance(value, bool):
            return 0
        if isinstance(value, int):
            return max(0, value)
        if isinstance(value, dict):
            return sum(
                count
                for count in value.values()
                if isinstance(count, int) and not isinstance(count, bool) and count > 0
            )
        return 0
