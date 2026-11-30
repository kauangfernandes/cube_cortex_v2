"""Provedor de metadados da Twitch via yt-dlp."""

from html.parser import HTMLParser
import logging
import re
from typing import Any
from urllib.parse import urlparse

import requests

from app.providers.base_provider import (
    BaseProvider, MediaContext, channel_avatar_url, is_placeholder_avatar,
)

logger = logging.getLogger(__name__)


class _ProfileImageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        attributes = dict(attrs)
        if (attributes.get("property") or "").lower() == "og:image":
            content = attributes.get("content")
            if content:
                self.images.append(content)


class TwitchProvider(BaseProvider):
    """Reconhece canais ao vivo e VODs da Twitch."""

    _DOMAINS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}
    _HANDLE_PATTERN = re.compile(r"[A-Za-z0-9_]{1,25}")
    _USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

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
            context = self._fallback_context(url)
            avatar = self._fetch_twitch_avatar(context.channel_handle)
            if avatar:
                context.avatar_url = avatar
            return context
        context = self._context_from_metadata(url, metadata)
        handle = context.channel_handle
        if not self._HANDLE_PATTERN.fullmatch(handle):
            handle = self._fallback_context(url).channel_handle
        avatar = self._metadata_avatar(metadata) or self._fetch_twitch_avatar(handle)
        context.avatar_url = avatar or channel_avatar_url({}, context.channel_name or context.channel_handle)
        return context

    @staticmethod
    def _metadata_avatar(metadata: dict[str, Any]) -> str:
        for key in ("uploader_avatar", "channel_avatar", "avatar_url", "profile_pic", "profile_image_url"):
            value = metadata.get(key)
            if not is_placeholder_avatar(value):
                return value
        for thumbnail in metadata.get("thumbnails") or []:
            if not isinstance(thumbnail, dict):
                continue
            width, height = thumbnail.get("width"), thumbnail.get("height")
            is_square = isinstance(width, (int, float)) and width > 0 and width == height
            thumbnail_id = str(thumbnail.get("id") or "").lower()
            if "preview" not in thumbnail_id and (is_square or "avatar" in thumbnail_id) \
                    and not is_placeholder_avatar(thumbnail.get("url")):
                return thumbnail["url"]
        return ""

    def _fetch_twitch_avatar(self, channel_handle: str) -> str:
        if not self._HANDLE_PATTERN.fullmatch(channel_handle):
            return ""
        try:
            response = requests.get(
                f"https://www.twitch.tv/{channel_handle}",
                headers={"User-Agent": self._USER_AGENT},
                timeout=5,
            )
            response.raise_for_status()
            parser = _ProfileImageParser()
            parser.feed(response.text)
        except requests.RequestException as exc:
            logger.warning("Não foi possível consultar a foto Twitch de %s: %s", channel_handle, exc)
            return ""
        for image in parser.images:
            if is_placeholder_avatar(image):
                continue
            parsed = urlparse(image)
            if (parsed.hostname or "").lower() == "static-cdn.jtvnw.net" \
                    and parsed.path.lower().startswith("/jtv_user_pictures/"):
                return image
        logger.info("Foto de perfil Twitch não encontrada para %s.", channel_handle)
        return ""

    def _context_from_metadata(
        self, url: str, metadata: dict[str, Any]
    ) -> MediaContext:
        is_live = bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"
        channel = str(metadata.get("channel") or metadata.get("uploader") or "")
        handle = str(metadata.get("uploader_id") or channel)
        return MediaContext(
            platform="twitch",
            content_type="live" if is_live else "vod" if metadata.get("duration") else "channel",
            media_id=str(metadata.get("id") or ""),
            title=str(metadata.get("title") or channel or url),
            channel_name=channel,
            channel_handle=handle,
            avatar_url=channel_avatar_url(
                metadata, channel or handle, is_media="/videos/" in urlparse(url).path.lower()
            ),
            stream_or_video_url=str(metadata.get("url") or metadata.get("webpage_url") or url),
            is_live=is_live,
            duration_seconds=int(metadata.get("duration") or 0),
            chat_available=is_live,
            raw_metadata=metadata,
        )

    def _fallback_context(self, url: str) -> MediaContext:
        parts = [part for part in urlparse(url).path.split("/") if part]
        handle = parts[0] if parts and parts[0].lower() != "videos" else ""
        return MediaContext(
            platform="twitch",
            content_type="channel",
            media_id="",
            title=handle or url,
            channel_name=handle,
            channel_handle=handle,
            avatar_url=channel_avatar_url({}, handle),
            stream_or_video_url=url,
            is_live=False,
            duration_seconds=0,
            chat_available=False,
            raw_metadata={},
        )
