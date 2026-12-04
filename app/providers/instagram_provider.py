"""Provedor de metadados do Instagram via yt-dlp."""

import logging
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.providers.base_provider import (
    BaseProvider, MediaContext, channel_avatar_url, enrich_channel_avatar,
)
from config import STORAGE_DIR

logger = logging.getLogger(__name__)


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
    cookies_path = STORAGE_DIR / "credentials" / "instagram_cookies.txt"

    def can_handle(self, url_or_query: str) -> bool:
        value = url_or_query.strip()
        if not value:
            return False
        if value.startswith("@"):
            return bool(re.fullmatch(r"@[A-Za-z0-9._]{1,30}", value))
        candidate = value if "://" in value else f"https://{value}"
        return (urlparse(candidate).hostname or "").lower() in self._DOMAINS

    def resolve_context(self, url_or_query: str) -> MediaContext:
        url = self._normalize_url(url_or_query)
        from yt_dlp.utils import DownloadError

        try:
            metadata = self._extract_info(url)
        except DownloadError as exc:
            logger.warning("Não foi possível consultar os metadados do Instagram: %s", exc)
            return self._fallback_context(url)
        parts = [part for part in urlparse(url).path.split("/") if part]
        metadata = enrich_channel_avatar(
            metadata, self._DOMAINS, is_media=bool(parts and parts[0].lower() in self._MEDIA_PATHS),
            ydl_options=self._cookie_options(),
        )
        return self._context_from_metadata(url, metadata)

    def verificar_status_live(self, url_or_query: str) -> bool:
        """Consulta os metadados extraídos para identificar uma transmissão ativa."""
        metadata = self._extract_info(self._live_url(url_or_query))
        return bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"

    def obter_stream_live(self, url_or_query: str) -> str | None:
        """Retorna a URL direta da transmissão quando o Instagram a expõe."""
        metadata = self._extract_info(self._live_url(url_or_query))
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
                "playlistend": 20,
                **self._cookie_options(),
            }
        ) as ydl:
            metadata = ydl.extract_info(url, download=False) or {}
        entries = metadata.get("entries") or []
        return [entry for entry in entries if isinstance(entry, dict)]

    def baixar_midia(
        self, url_or_query: str, output_path: Path, start_sec: float = 0,
        duration_seconds: float | None = None,
    ) -> Path:
        """Baixa e converte um vídeo/Reel para MP4 H.264/AAC."""
        from yt_dlp import YoutubeDL

        if start_sec < 0 or duration_seconds is not None and duration_seconds <= 0:
            raise ValueError("O intervalo do corte é inválido.")
        if output_path.suffix.lower() != ".mp4":
            raise ValueError("O destino deve ser um arquivo MP4.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="cube-instagram-") as workdir:
            template = str(Path(workdir) / "source.%(ext)s")
            with YoutubeDL({
                "quiet": True, "no_warnings": True,
                "format": "bestvideo+bestaudio/best",
                "merge_output_format": "mp4", "outtmpl": template,
                **self._cookie_options(),
            }) as ydl:
                info = ydl.extract_info(self._normalize_url(url_or_query), download=True)
                downloaded_path = Path(ydl.prepare_filename(info))
                if not downloaded_path.is_file():
                    downloaded_path = downloaded_path.with_suffix(".mp4")
            if not downloaded_path.is_file():
                raise FileNotFoundError("O vídeo baixado não foi encontrado.")
            command = ["ffmpeg", "-nostdin", "-y", "-ss", str(start_sec),
                       "-i", str(downloaded_path)]
            if duration_seconds is not None:
                command += ["-t", str(duration_seconds)]
            command += ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags",
                        "+faststart", str(output_path)]
            try:
                subprocess.run(command, check=True, capture_output=True)
            except (OSError, subprocess.SubprocessError):
                output_path.unlink(missing_ok=True)
                raise
        return output_path

    @classmethod
    def _normalize_url(cls, url_or_query: str) -> str:
        value = url_or_query.strip()
        if value.startswith("@") and re.fullmatch(r"@[A-Za-z0-9._]{1,30}", value):
            return f"https://www.instagram.com/{value[1:]}/"
        candidate = value if "://" in value else f"https://{value}"
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in cls._DOMAINS or parsed.username or parsed.password:
            raise ValueError("Informe uma URL ou @handle válido do Instagram.")
        return candidate

    @classmethod
    def _cookie_options(cls) -> dict[str, str]:
        return {"cookiefile": str(cls.cookies_path)} if cls.cookies_path.is_file() else {}

    @classmethod
    def _live_url(cls, value: str) -> str:
        url = cls._normalize_url(value)
        parts = [part for part in urlparse(url).path.split("/") if part]
        if len(parts) == 1 and parts[0].lower() not in cls._MEDIA_PATHS | {"live"}:
            return f"https://www.instagram.com/{parts[0]}/live/"
        return url

    @classmethod
    def _extract_info(cls, url: str) -> dict[str, Any]:
        from yt_dlp import YoutubeDL

        with YoutubeDL(
            {"quiet": True, "no_warnings": True, "extract_flat": False, **cls._cookie_options()}
        ) as ydl:
            return ydl.extract_info(url, download=False) or {}

    def _context_from_metadata(
        self, url: str, metadata: dict[str, Any]
    ) -> MediaContext:
        is_live = bool(metadata.get("is_live")) or metadata.get("live_status") == "is_live"
        channel = str(metadata.get("channel") or metadata.get("uploader") or "")
        handle = str(metadata.get("uploader_id") or "")
        path_parts = [part for part in urlparse(url).path.split("/") if part]
        if not handle and path_parts and path_parts[0].lower() not in self._MEDIA_PATHS | {"live"}:
            handle = path_parts[0]
        if not channel and handle:
            channel = handle.lstrip("@")
        if handle and not handle.startswith("@"):
            handle = f"@{handle}"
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
        handle = path_parts[0] if path_parts and not is_media_url and path_parts[0].lower() != "live" else ""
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
