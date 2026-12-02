"""Resolução e registro de recursos HLS de transmissões públicas da Twitch."""

import secrets
import threading
import time
from urllib.parse import urlparse

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, UserNotLive

from app.providers.twitch_provider import TwitchProvider


class TwitchHLSOffline(Exception):
    """O canal não está ao vivo."""


class TwitchHLSError(Exception):
    """Não foi possível resolver ou acessar o HLS da Twitch."""


def validate_twitch_hls_url(url: str) -> str:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        valid_port = parsed.port in (None, 443)
    except ValueError as exc:
        raise TwitchHLSError("A Twitch retornou um endereço HLS inválido.") from exc
    if (
        parsed.scheme != "https"
        or not host.endswith(".ttvnw.net")
        or parsed.username is not None
        or parsed.password is not None
        or not valid_port
    ):
        raise TwitchHLSError("A Twitch retornou um endereço HLS não permitido.")
    return url


class TwitchHLSResolver:
    """Mantém um cache curto e identificadores opacos para os recursos do CDN."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict]] = {}
        self._resources: dict[str, tuple[float, str, dict[str, str]]] = {}
        self._tokens: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
        self._last_prune = 0.0

    def resolve(self, channel: str) -> dict:
        channel = channel.strip().lower()
        if not TwitchProvider._HANDLE_PATTERN.fullmatch(channel):
            raise ValueError("Informe um nome de canal Twitch válido.")
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(channel)
            if cached and now - cached[0] < 60:
                return cached[1].copy()

        try:
            with YoutubeDL({
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "socket_timeout": 15,
                "format": "best[protocol^=m3u8][vcodec^=avc1]/best[protocol^=m3u8]",
            }) as ydl:
                info = ydl.extract_info(f"https://www.twitch.tv/{channel}", download=False)
        except DownloadError as exc:
            if exc.exc_info and isinstance(exc.exc_info[1], UserNotLive):
                raise TwitchHLSOffline("O canal da Twitch não está ao vivo.") from exc
            raise TwitchHLSError("Não foi possível obter a transmissão da Twitch.") from exc
        if not info or not (info.get("is_live") or info.get("live_status") == "is_live"):
            raise TwitchHLSOffline("O canal da Twitch não está ao vivo.")
        url = info.get("url")
        if not isinstance(url, str) or not str(info.get("protocol", "")).startswith("m3u8"):
            raise TwitchHLSError("A Twitch não retornou uma playlist HLS.")
        validate_twitch_hls_url(url)
        raw_headers = info.get("http_headers") or {}
        headers = {
            key: value for key, value in raw_headers.items()
            if key.lower() in {"user-agent", "accept", "accept-language", "sec-fetch-mode"}
            and isinstance(value, str) and "\r" not in value and "\n" not in value
        }
        data = {"url": url, "headers": headers, "token": self.register(url, headers)}
        with self._lock:
            self._cache = {key: value for key, value in self._cache.items() if now - value[0] < 60}
            self._cache[channel] = (time.monotonic(), data)
        return data.copy()

    def register(self, url: str, headers: dict[str, str]) -> str:
        validate_twitch_hls_url(url)
        now = time.monotonic()
        key = (url, tuple(sorted(headers.items())))
        with self._lock:
            if now - self._last_prune >= 30:
                for token, (last_used, old_url, old_headers) in list(self._resources.items()):
                    if now - last_used >= 180:
                        del self._resources[token]
                        self._tokens.pop((old_url, tuple(sorted(old_headers.items()))), None)
                self._last_prune = now
            token = self._tokens.get(key)
            if token is None:
                if len(self._resources) >= 10000:
                    raise TwitchHLSError("Muitos recursos HLS ativos; tente novamente.")
                token = secrets.token_urlsafe(24)
                self._tokens[key] = token
            self._resources[token] = (now, url, headers.copy())
            return token

    def resource(self, token: str) -> tuple[str, dict[str, str]]:
        now = time.monotonic()
        with self._lock:
            entry = self._resources.get(token)
            if not entry or now - entry[0] >= 180:
                raise KeyError(token)
            _, url, headers = entry
            self._resources[token] = (now, url, headers)
            return url, headers.copy()
