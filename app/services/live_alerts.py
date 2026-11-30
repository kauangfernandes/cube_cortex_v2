"""Consulta limitada e em cache do estado público dos canais salvos."""

import logging
import queue
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

from app.providers.kick_provider import KickProvider

logger = logging.getLogger(__name__)


class LiveAlerts:
    CACHE_SECONDS = 45
    _DOMAINS = {
        "youtube": {"youtube.com", "www.youtube.com", "m.youtube.com"},
        "twitch": {"twitch.tv", "www.twitch.tv", "m.twitch.tv"},
        "tiktok": {"tiktok.com", "www.tiktok.com", "m.tiktok.com"},
        "instagram": {"instagram.com", "www.instagram.com", "m.instagram.com"},
        "kick": {"kick.com", "www.kick.com"},
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple, tuple[float, bool | None]] = {}
        self._pending: set[tuple] = set()
        self._queue: queue.Queue[tuple[tuple, dict[str, Any]]] = queue.Queue()
        self._thread: threading.Thread | None = None

    def get(self, channels: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = time.monotonic()
        results = []
        with self._lock:
            keys = {(item["id"], item["platform"], item["channel_url"], item["channel_handle"])
                    for item in channels}
            self._cache = {key: value for key, value in self._cache.items() if key in keys}
            for channel in channels:
                key = (channel["id"], channel["platform"], channel["channel_url"], channel["channel_handle"])
                cached = self._cache.get(key)
                if (cached is None or now - cached[0] >= self.CACHE_SECONDS) and key not in self._pending:
                    self._pending.add(key)
                    self._queue.put((key, channel.copy()))
                results.append({**channel, "is_live": cached[1] if cached else None,
                                "checking": key in self._pending})
            if self._pending and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, daemon=True, name="live-alerts")
                self._thread.start()
        return results

    def _run(self) -> None:
        while True:
            key, channel = self._queue.get()
            try:
                try:
                    status = self._check_channel(channel)
                except Exception:
                    logger.exception("Falha ao consultar o canal %s para alertas.", channel["id"])
                    status = None
                with self._lock:
                    self._cache[key] = (time.monotonic(), status)
                    self._pending.discard(key)
            finally:
                self._queue.task_done()

    @classmethod
    def _check_channel(cls, channel: dict[str, Any]) -> bool | None:
        platform = channel["platform"]
        url = channel.get("channel_url") or ""
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or (parsed.hostname or "").lower() not in cls._DOMAINS.get(platform, set())):
            raise ValueError("URL do canal inválida para verificação de live.")
        if platform == "kick":
            handle = (channel.get("channel_handle") or "").lstrip("@")
            if not re.fullmatch(r"[A-Za-z0-9_-]+", handle):
                raise ValueError("Identificador de canal Kick inválido.")
            payload = KickProvider._request_channel(handle)
            data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            data = data.get("channel") if isinstance(data.get("channel"), dict) else data
            if "livestream" not in data:
                raise ValueError("Resposta Kick sem estado da transmissão.")
            return data["livestream"] is not None

        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError

        target = url
        if platform in {"youtube", "tiktok"}:
            target = f"https://{parsed.netloc}{parsed.path.rstrip('/')}/live"
        try:
            with YoutubeDL({
                "quiet": True, "no_warnings": True, "skip_download": True,
                "extract_flat": True, "playlistend": 1, "socket_timeout": 5,
                "retries": 0, "extractor_retries": 0,
            }) as ydl:
                metadata = ydl.extract_info(target, download=False) or {}
        except DownloadError as exc:
            message = str(exc).lower()
            if any(text in message for text in ("is offline", "is not currently live", "is not live")):
                return False
            raise
        if not isinstance(metadata, dict):
            raise ValueError("Metadados de live inválidos.")
        entries = metadata.get("entries")
        candidates = [metadata]
        if isinstance(entries, list):
            candidates.extend(item for item in entries if isinstance(item, dict))
        if any(item.get("is_live") is True or item.get("live_status") == "is_live" for item in candidates):
            return True
        if any(item.get("is_live") is False or item.get("live_status") in
               {"not_live", "was_live", "is_upcoming", "post_live"} for item in candidates):
            return False
        logger.info("Estado de live não disponível para o canal %s.", channel["id"])
        return None
