"""Provedor de metadados do Instagram via yt-dlp."""

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.providers.base_provider import (
    BaseProvider, MediaContext, channel_avatar_url, enrich_channel_avatar,
)


class InstagramProvider(BaseProvider):
    """Reconhece perfis, lives, Reels e publicações do Instagram."""

    platform = "instagram"
    slug = "ig"
    badge_color = "#E1306C"
    supports_live = True
    supports_vod = True
    suporta_live = True
    suporta_vod = True

    _DOMAINS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
    _MEDIA_PATHS = {"reel", "reels", "p", "tv"}

    def can_handle(self, url_or_query: str) -> bool:
        value = url_or_query.strip()
        if not value:
            return False
        candidate = value if "://" in value else f"https://{value}"
        return (urlparse(candidate).hostname or "").lower() in self._DOMAINS

    def resolve_context(self, url_or_query: str) -> MediaContext:
        url = self._normalize_url(url_or_query)
        from yt_dlp.utils import DownloadError

        try:
            metadata = self._extract_info(url)
        except DownloadError:
            return self._fallback_context(url)
        parts = [part for part in urlparse(url).path.split("/") if part]
        metadata = enrich_channel_avatar(
            metadata, self._DOMAINS, is_media=bool(parts and parts[0].lower() in self._MEDIA_PATHS)
        )
        return self._context_from_metadata(url, metadata)

    def verificar_status_live(self, url_or_query: str) -> bool:
        """Consulta os metadados extraídos para identificar uma transmissão ativa."""
        metadata = self._extract_info(self._normalize_url(url_or_query))
        return bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"

    def obter_stream_live(self, url_or_query: str) -> str | None:
        """Retorna a URL direta da transmissão quando o Instagram a expõe."""
        metadata = self._extract_info(self._normalize_url(url_or_query))
        if not (metadata.get("is_live") or metadata.get("live_status") == "is_live"):
            return None
        return str(metadata.get("url") or "") or None

    def listar_videos_ou_clipes(self, url_or_query: str) -> list[dict[str, Any]]:
        """Lista entradas de perfil, incluindo Reels e vídeos, sem baixá-los."""
        url = self._normalize_url(url_or_query)
        from yt_dlp import YoutubeDL

        with YoutubeDL(
            {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "skip_download": True,
            }
        ) as ydl:
            metadata = ydl.extract_info(url, download=False) or {}
        entries = metadata.get("entries") or []
        return [entry for entry in entries if isinstance(entry, dict)]

    def baixar_midia(self, url_or_query: str, output_path: Path) -> Path:
        """Baixa um vídeo/Reel localmente, mesclando a saída em MP4."""
        from yt_dlp import YoutubeDL

        output_path.parent.mkdir(parents=True, exist_ok=True)
        template = output_path.with_suffix("")
        with YoutubeDL(
            {
                "quiet": True,
                "no_warnings": True,
                "format": "bestvideo+bestaudio/best",
                "merge_output_format": "mp4",
                "outtmpl": str(template),
            }
        ) as ydl:
            result = ydl.download([self._normalize_url(url_or_query)])
        if result:
            raise RuntimeError("O yt-dlp não conseguiu baixar a mídia do Instagram.")
        downloaded_path = template.with_suffix(".mp4")
        if not downloaded_path.is_file():
            raise FileNotFoundError("O vídeo baixado não foi encontrado no destino esperado.")
        return downloaded_path

    @staticmethod
    def _normalize_url(url_or_query: str) -> str:
        value = url_or_query.strip()
        return value if "://" in value else f"https://{value}"

    @staticmethod
    def _extract_info(url: str) -> dict[str, Any]:
        from yt_dlp import YoutubeDL

        with YoutubeDL(
            {"quiet": True, "no_warnings": True, "extract_flat": False}
        ) as ydl:
            return ydl.extract_info(url, download=False) or {}

    def _context_from_metadata(
        self, url: str, metadata: dict[str, Any]
    ) -> MediaContext:
        is_live = bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"
        channel = str(metadata.get("channel") or metadata.get("uploader") or "")
        handle = str(metadata.get("uploader_id") or "")
        if handle and not handle.startswith("@"):
            handle = f"@{handle}"
        path_parts = [part for part in urlparse(url).path.split("/") if part]
        is_media_url = bool(path_parts and path_parts[0].lower() in self._MEDIA_PATHS)
        duration = int(metadata.get("duration") or 0)
        webpage_url = str(metadata.get("webpage_url") or url)
        return MediaContext(
            platform=self.platform,
            content_type="live" if is_live else "vod" if duration or is_media_url else "channel",
            media_id=str(metadata.get("id") or ""),
            title=str(metadata.get("title") or channel or url),
            channel_name=channel,
            channel_handle=handle,
            avatar_url=channel_avatar_url(metadata, channel or handle, is_media=is_media_url),
            stream_or_video_url=str(metadata.get("url") or webpage_url),
            is_live=is_live,
            duration_seconds=duration,
            chat_available=False,
            raw_metadata=metadata,
        )

    def _fallback_context(self, url: str) -> MediaContext:
        path_parts = [part for part in urlparse(url).path.split("/") if part]
        is_media_url = bool(path_parts and path_parts[0].lower() in self._MEDIA_PATHS)
        handle = path_parts[0] if path_parts and not is_media_url else ""
        if handle.lower() == "live":
            handle = path_parts[0] if path_parts else ""
        return MediaContext(
            platform=self.platform,
            content_type="vod" if is_media_url else "channel",
            media_id=path_parts[1] if is_media_url and len(path_parts) > 1 else "",
            title=handle.lstrip("@") or url,
            channel_name=handle.lstrip("@"),
            channel_handle=handle if handle.startswith("@") else f"@{handle}" if handle else "",
            avatar_url=channel_avatar_url({}, handle.lstrip("@")),
            stream_or_video_url=url,
            is_live=False,
            duration_seconds=0,
            chat_available=False,
            raw_metadata={},
        )
