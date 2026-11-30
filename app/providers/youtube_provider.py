"""Provedor de metadados do YouTube via yt-dlp."""

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.providers.base_provider import (
    BaseProvider, MediaContext, channel_avatar_url, enrich_channel_avatar,
)


class YouTubeProvider(BaseProvider):
    """Reconhece canais, transmissões e vídeos do YouTube."""

    _DOMAINS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}

    def can_handle(self, url_or_query: str) -> bool:
        value = url_or_query.strip()
        if not value:
            return False
        if value.startswith("@"):
            return True

        candidate = value if "://" in value else f"https://{value}"
        return (urlparse(candidate).hostname or "").lower() in self._DOMAINS

    def resolve_context(self, url_or_query: str) -> MediaContext:
        query = url_or_query.strip()
        url = self._normalize_url(query)
        from yt_dlp import YoutubeDL

        try:
            with YoutubeDL(
                {"quiet": True, "no_warnings": True, "extract_flat": False}
            ) as ydl:
                metadata = ydl.extract_info(url, download=False) or {}
        except Exception:
            return self._fallback_context(url, query)
        metadata = enrich_channel_avatar(
            metadata, self._DOMAINS, is_media=bool(self._extract_video_id(url))
        )
        return self._context_from_metadata(url, metadata)

    @classmethod
    def _normalize_url(cls, query: str) -> str:
        if query.startswith("@"):
            return f"https://www.youtube.com/{query}"
        candidate = query if "://" in query else f"https://{query}"
        if (urlparse(candidate).hostname or "").lower() in cls._DOMAINS:
            return candidate
        return f"https://www.youtube.com/{query}"

    def _context_from_metadata(
        self, url: str, metadata: dict[str, Any]
    ) -> MediaContext:
        is_live = bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"
        channel = str(metadata.get("channel") or metadata.get("uploader") or "")
        handle = str(metadata.get("uploader_id") or metadata.get("channel_id") or "")
        if handle and not handle.startswith("@") and not handle.startswith("UC"):
            handle = f"@{handle}"
        webpage_url = str(metadata.get("webpage_url") or url)
        media_id = (
            self._extract_video_id(metadata.get("id"))
            or self._extract_video_id(webpage_url)
            or self._extract_video_id(url)
        )
        return MediaContext(
            platform="youtube",
            content_type="live" if is_live else "vod" if metadata.get("duration") else "channel",
            media_id=media_id,
            title=str(metadata.get("title") or channel or url),
            channel_name=channel,
            channel_handle=handle,
            avatar_url=channel_avatar_url(metadata, channel or handle, is_media=bool(media_id)),
            stream_or_video_url=str(metadata.get("url") or webpage_url),
            is_live=is_live,
            duration_seconds=int(metadata.get("duration") or 0),
            chat_available=is_live,
            raw_metadata=metadata,
        )

    def _fallback_context(self, url: str, query: str) -> MediaContext:
        handle = query if query.startswith("@") else ""
        return MediaContext(
            platform="youtube",
            content_type="channel",
            media_id=self._extract_video_id(url),
            title=handle or query,
            channel_name=handle.lstrip("@"),
            channel_handle=handle,
            avatar_url=channel_avatar_url({}, handle.lstrip("@")),
            stream_or_video_url=url,
            is_live=False,
            duration_seconds=0,
            chat_available=False,
            raw_metadata={},
        )

    @staticmethod
    def _extract_video_id(value: Any) -> str:
        candidate = str(value or "").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            return candidate

        url = candidate if "://" in candidate else f"https://www.youtube.com/{candidate}"
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower()
        path_parts = [part for part in parsed.path.split("/") if part]
        if hostname in {"youtu.be", "www.youtu.be"}:
            candidate = path_parts[0] if path_parts else ""
        elif parsed.path == "/watch":
            candidate = parse_qs(parsed.query).get("v", [""])[0]
        else:
            media_route = next(
                (
                    index
                    for index, part in enumerate(path_parts)
                    if part.lower() in {"live", "shorts", "embed", "v"}
                ),
                -1,
            )
            candidate = path_parts[media_route + 1] if media_route >= 0 and media_route + 1 < len(path_parts) else ""
        return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else ""
