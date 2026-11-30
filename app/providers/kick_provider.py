"""Provider de canais e vídeos da Kick."""

import logging
import re
from typing import Any
from urllib.parse import quote, urlparse

import requests

from app.providers.base_provider import (
    BaseProvider, MediaContext, channel_avatar_url, enrich_channel_avatar,
)

logger = logging.getLogger(__name__)


class KickProvider(BaseProvider):
    """Resolve metadados públicos da Kick com fallback local via yt-dlp."""

    _DOMAINS = {"kick.com", "www.kick.com"}
    _HANDLE_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
    _USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    def can_handle(self, url_or_query: str) -> bool:
        value = url_or_query.strip()
        if value.lower().startswith("kick:"):
            handle = value[5:].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
            return bool(self._HANDLE_PATTERN.fullmatch(handle))
        if not value:
            return False
        candidate = value if "://" in value else f"https://{value}"
        return (urlparse(candidate).hostname or "").lower() in self._DOMAINS

    def resolve_context(self, url_or_query: str) -> MediaContext:
        url = self._normalize_url(url_or_query.strip())
        handle = self._channel_handle(url)
        if not handle:
            return self._fallback_context(url, "")

        if self._is_vod_url(url):
            metadata = self._extract_with_ytdlp(url)
            if metadata is not None:
                return self._context_from_ytdlp(url, handle, metadata)

        try:
            payload = self._request_channel(handle)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Kick API indisponível para %s: %s", handle, exc)
            payload = None

        if payload is not None:
            return self._context_from_api(handle, payload)

        metadata = self._extract_with_ytdlp(url)
        if metadata is not None:
            return self._context_from_ytdlp(url, handle, metadata)
        return self._fallback_context(url, handle)

    @classmethod
    def _normalize_url(cls, value: str) -> str:
        if value.lower().startswith("kick:"):
            return f"https://kick.com/{value[5:].lstrip('/')}"
        candidate = value if "://" in value else f"https://{value}"
        if (urlparse(candidate).hostname or "").lower() in cls._DOMAINS:
            return candidate
        return f"https://kick.com/{value.lstrip('/')}"

    @classmethod
    def _channel_handle(cls, url: str) -> str:
        parts = [part for part in urlparse(url).path.split("/") if part]
        if not parts or parts[0].lower() in {"video", "videos"}:
            return ""
        handle = parts[0]
        return handle if cls._HANDLE_PATTERN.fullmatch(handle) else ""

    @staticmethod
    def _is_vod_url(url: str) -> bool:
        parts = [part.lower() for part in urlparse(url).path.split("/") if part]
        return len(parts) > 1 and any(part in {"video", "videos"} for part in parts[1:])

    @staticmethod
    def _request_channel(handle: str) -> dict[str, Any]:
        response = requests.get(
            f"https://kick.com/api/v2/channels/{quote(handle, safe='')}",
            headers=KickProvider.browser_headers(handle),
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("A API da Kick retornou metadados inválidos.")
        return payload

    @classmethod
    def browser_headers(cls, handle: str) -> dict[str, str]:
        if not cls._HANDLE_PATTERN.fullmatch(handle):
            raise ValueError("Identificador de canal Kick inválido.")
        return {
            "User-Agent": cls._USER_AGENT,
            "Accept": "application/json",
            "Referer": f"https://kick.com/{handle}",
        }

    @staticmethod
    def _extract_with_ytdlp(url: str) -> dict[str, Any] | None:
        try:
            from yt_dlp import YoutubeDL
            from yt_dlp.utils import DownloadError
        except ImportError:
            logger.warning("yt-dlp indisponível para o fallback da Kick.")
            return None

        try:
            with YoutubeDL(
                {"quiet": True, "no_warnings": True, "extract_flat": False}
            ) as ydl:
                metadata = ydl.extract_info(url, download=False) or {}
        except DownloadError as exc:
            logger.warning("yt-dlp não resolveu %s: %s", url, exc)
            return None
        return metadata if isinstance(metadata, dict) else None

    def _context_from_api(self, handle: str, payload: dict[str, Any]) -> MediaContext:
        data = payload.get("data")
        channel = data if isinstance(data, dict) else payload
        nested_channel = channel.get("channel")
        if isinstance(nested_channel, dict):
            channel = nested_channel
        chatroom = channel.get("chatroom")
        if not isinstance(chatroom, dict) and isinstance(data, dict):
            chatroom = data.get("chatroom")
        if not isinstance(chatroom, dict):
            chatroom = payload.get("chatroom")
        chatroom_id = chatroom.get("id") if isinstance(chatroom, dict) else None
        user = channel.get("user")
        user = user if isinstance(user, dict) else {}
        livestream = channel.get("livestream")
        live_data = livestream if isinstance(livestream, dict) else {}
        is_live = livestream is not None
        channel_name = str(
            user.get("username") or channel.get("name") or handle
        )
        title = str(
            live_data.get("session_title") or channel.get("name") or channel_name
        )
        return MediaContext(
            platform="kick",
            content_type="live" if is_live else "channel",
            media_id=str(live_data.get("slug") or handle),
            title=title,
            channel_name=channel_name,
            channel_handle=handle,
            avatar_url=channel_avatar_url(user, channel_name),
            stream_or_video_url=f"https://kick.com/{handle}",
            is_live=is_live,
            duration_seconds=self._duration_seconds(live_data.get("duration")),
            chat_available=is_live,
            raw_metadata={**payload, "chatroom_id": chatroom_id},
        )

    def _context_from_ytdlp(
        self, url: str, handle: str, metadata: dict[str, Any]
    ) -> MediaContext:
        metadata = enrich_channel_avatar(metadata, self._DOMAINS, is_media=self._is_vod_url(url))
        is_live = bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"
        channel_name = str(metadata.get("channel") or metadata.get("uploader") or handle)
        duration = self._duration_seconds(metadata.get("duration"))
        return MediaContext(
            platform="kick",
            content_type="live" if is_live else "vod" if duration or self._is_vod_url(url) else "channel",
            media_id=str(metadata.get("id") or metadata.get("display_id") or handle),
            title=str(metadata.get("title") or channel_name),
            channel_name=channel_name,
            channel_handle=handle,
            avatar_url=channel_avatar_url(metadata, channel_name, is_media=self._is_vod_url(url)),
            stream_or_video_url=str(metadata.get("webpage_url") or url),
            is_live=is_live,
            duration_seconds=duration,
            chat_available=is_live,
            raw_metadata=metadata,
        )

    @staticmethod
    def _duration_seconds(value: Any) -> int:
        try:
            return max(0, int(float(value or 0)))
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _fallback_context(url: str, handle: str) -> MediaContext:
        channel_url = f"https://kick.com/{handle}" if handle else url
        return MediaContext(
            platform="kick",
            content_type="channel",
            media_id=handle,
            title=handle or url,
            channel_name=handle,
            channel_handle=handle,
            avatar_url=channel_avatar_url({}, handle),
            stream_or_video_url=channel_url,
            is_live=False,
            duration_seconds=0,
            chat_available=False,
            raw_metadata={},
        )
