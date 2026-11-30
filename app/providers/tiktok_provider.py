"""Provedor de metadados do TikTok via yt-dlp."""

from typing import Any
from urllib.parse import urlparse

from app.providers.base_provider import (
    BaseProvider, MediaContext, channel_avatar_url, enrich_channel_avatar,
)


class TikTokProvider(BaseProvider):
    """Reconhece perfis, lives e vídeos do TikTok."""

    _DOMAINS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com"}

    def can_handle(self, url_or_query: str) -> bool:
        value = url_or_query.strip()
        if not value or "://" not in value and "." not in value:
            return False
        candidate = value if "://" in value else f"https://{value}"
        return (urlparse(candidate).hostname or "").lower() in self._DOMAINS

    def resolve_context(self, url_or_query: str) -> MediaContext:
        url = url_or_query.strip()
        if "://" not in url:
            url = f"https://{url}"
        from yt_dlp import YoutubeDL

        try:
            with YoutubeDL(
                {"quiet": True, "no_warnings": True, "extract_flat": False}
            ) as ydl:
                metadata = ydl.extract_info(url, download=False) or {}
        except Exception:
            return self._fallback_context(url)
        metadata = enrich_channel_avatar(
            metadata, self._DOMAINS, is_media="/video/" in urlparse(url).path.lower()
        )
        return self._context_from_metadata(url, metadata)

    def _context_from_metadata(
        self, url: str, metadata: dict[str, Any]
    ) -> MediaContext:
        is_live = bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"
        channel = str(metadata.get("channel") or metadata.get("uploader") or "")
        handle = str(metadata.get("uploader_id") or "")
        if handle and not handle.startswith("@"):
            handle = f"@{handle}"
        return MediaContext(
            platform="tiktok",
            content_type="live" if is_live else "vod" if metadata.get("duration") else "channel",
            media_id=str(metadata.get("id") or ""),
            title=str(metadata.get("title") or channel or url),
            channel_name=channel,
            channel_handle=handle,
            avatar_url=channel_avatar_url(
                metadata, channel or handle, is_media="/video/" in urlparse(url).path.lower()
            ),
            stream_or_video_url=str(metadata.get("url") or metadata.get("webpage_url") or url),
            is_live=is_live,
            duration_seconds=int(metadata.get("duration") or 0),
            chat_available=is_live,
            raw_metadata=metadata,
        )

    def _fallback_context(self, url: str) -> MediaContext:
        path_parts = [part for part in urlparse(url).path.split("/") if part]
        handle = path_parts[0] if path_parts and path_parts[0].startswith("@") else ""
        return MediaContext(
            platform="tiktok",
            content_type="channel",
            media_id="",
            title=handle or url,
            channel_name=handle.lstrip("@"),
            channel_handle=handle,
            avatar_url=channel_avatar_url({}, handle.lstrip("@")),
            stream_or_video_url=url,
            is_live=False,
            duration_seconds=0,
            chat_available=False,
            raw_metadata={},
        )
