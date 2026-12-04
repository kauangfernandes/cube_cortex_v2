"""Contratos compartilhados pelos provedores de conteúdo."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import logging
from typing import Any, Literal
from urllib.parse import quote, urlparse


logger = logging.getLogger(__name__)


def channel_avatar_url(
    metadata: dict[str, Any], channel_name: str, *, is_media: bool = False
) -> str:
    """Escolhe a imagem disponível do canal ou um avatar gerado."""
    for key in (
        "avatar_url", "profile_pic", "profile_image_url", "channel_avatar",
        "uploader_avatar",
    ):
        value = metadata.get(key)
        if _is_http_url(value):
            return value
    for thumbnail in metadata.get("thumbnails") or []:
        if (
            isinstance(thumbnail, dict)
            and "avatar" in str(thumbnail.get("id") or "").lower()
            and _is_http_url(thumbnail.get("url"))
        ):
            return thumbnail["url"]
    if not (is_media or metadata.get("duration") or metadata.get("is_live") or metadata.get("live_status") == "is_live"):
        thumbnail = metadata.get("thumbnail")
        if _is_http_url(thumbnail):
            return thumbnail
    name = quote(channel_name.strip() or "Canal", safe="")
    return f"https://ui-avatars.com/api/?name={name}&background=161b26&color=00e5ff"


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def is_placeholder_avatar(value: Any) -> bool:
    """Identifica imagens ausentes, inválidas ou avatares genéricos conhecidos."""
    if not _is_http_url(value):
        return True
    parsed = urlparse(value)
    if (parsed.hostname or "").lower() == "ui-avatars.com":
        return True
    path = parsed.path.lower()
    return any(marker in path for marker in (
        "default_profile_image", "default-avatar", "default_avatar",
        "placeholder", "previews-ttv", "channel_offline_image",
    ))


def enrich_channel_avatar(
    metadata: dict[str, Any], domains: set[str], *, is_media: bool = False,
    ydl_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Consulta metadados do perfil quando a imagem da mídia não é um avatar."""
    if not (is_media or metadata.get("duration") or metadata.get("is_live") or metadata.get("live_status") == "is_live"):
        return metadata
    if not channel_avatar_url(metadata, "", is_media=True).startswith("https://ui-avatars.com/api/"):
        return metadata
    profile_url = metadata.get("channel_url") or metadata.get("uploader_url")
    if not _is_http_url(profile_url) or (urlparse(profile_url).hostname or "").lower() not in domains:
        return metadata

    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    try:
        with YoutubeDL({
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "playlistend": 1,
            "socket_timeout": 5,
            **(ydl_options or {}),
        }) as ydl:
            profile = ydl.extract_info(profile_url, download=False) or {}
    except DownloadError as exc:
        logger.warning("Não foi possível consultar a foto do canal %s: %s", profile_url, exc)
        return metadata
    if not isinstance(profile, dict):
        logger.warning("Metadados de perfil inválidos para %s", profile_url)
        return metadata
    avatar = channel_avatar_url(profile, "")
    if avatar.startswith("https://ui-avatars.com/api/"):
        return metadata
    return {**metadata, "avatar_url": avatar}


@dataclass
class MediaContext:
    """Representa os metadados normalizados de um canal ou mídia."""

    platform: str
    content_type: Literal["live", "vod", "channel"]
    media_id: str
    title: str
    channel_name: str
    channel_handle: str
    avatar_url: str
    stream_or_video_url: str
    is_live: bool
    duration_seconds: int
    chat_available: bool
    raw_metadata: dict[str, Any]


class BaseProvider(ABC):
    """Interface mínima para provedores de plataformas."""

    @abstractmethod
    def can_handle(self, url_or_query: str) -> bool:
        """Indica se o provedor reconhece a URL ou consulta."""

    @abstractmethod
    def resolve_context(self, url_or_query: str) -> MediaContext:
        """Resolve uma URL ou consulta em metadados normalizados."""
