"""Contrato comum para publicação de vídeos."""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".m4v"}
PRIVACY_VALUES = ("public", "unlisted", "private")


@dataclass
class PublishResult:
    """Resultado normalizado de uma tentativa de publicação."""

    success: bool
    platform: str
    external_id: str | None
    published_url: str | None
    message: str


def normalize_hashtags(hashtags: list[str] | None) -> list[str]:
    """Normaliza hashtags com '#', sem espaços e sem duplicatas."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in hashtags or []:
        tag = re.sub(r"\s+", "", str(raw)).lstrip("#")
        if not tag or tag.lower() in seen:
            continue
        seen.add(tag.lower())
        result.append(f"#{tag}")
    return result


def truncate(text: str, limit: int) -> str:
    """Corta o texto em `limit` caracteres, usando reticências quando precisa."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def join_title_and_tags(
    title: str, tags: list[str], limit: int, suffix: str = ""
) -> tuple[str, list[str]]:
    """Monta `título #tags [suffix]` em até `limit` caracteres.

    Devolve o texto final e as hashtags que couberam. O título mantém ao menos
    parte do texto (até 10 caracteres) antes de aceitar mais hashtags.
    """
    title = title.strip()
    reserved = len(suffix) + (1 if suffix else 0)
    min_title = min(len(title), 10)
    fitted: list[str] = []
    for tag in tags:
        tags_text = " ".join([*fitted, tag])
        if len(tags_text) + 1 + min_title + reserved > limit:
            break
        fitted.append(tag)
    tags_text = " ".join(fitted)
    room = limit - reserved - len(tags_text) - (1 if tags_text else 0)
    parts = [truncate(title, room), tags_text, suffix]
    return " ".join(part for part in parts if part), fitted


class BasePublisher(ABC):
    """Interface comum para publicadores desacoplados da aplicação."""

    platform = ""
    title_limit = 100
    description_limit = 5000
    hashtag_limit: int | None = None

    @abstractmethod
    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        """Valida localmente a estrutura das credenciais recebidas."""

    @abstractmethod
    def publish(
        self,
        video_path: Path,
        title: str,
        description: str,
        hashtags: list[str],
        credentials: dict,
    ) -> PublishResult:
        """Publica um arquivo de vídeo ou informa claramente o modo sandbox."""

    def validate_clip(self, video_path: Path | str | None) -> tuple[bool, str]:
        """Confere se o arquivo local pode ser enviado."""
        if not video_path:
            return False, "O clipe não possui vídeo para publicar."
        path = Path(video_path)
        if not path.is_file():
            return False, "O arquivo de vídeo não existe."
        if path.suffix.lower() not in VIDEO_EXTENSIONS:
            return False, "Formato de vídeo não suportado."
        if path.stat().st_size == 0:
            return False, "O arquivo de vídeo está vazio."
        return True, "Vídeo válido."

    def format_metadata(
        self,
        title: str,
        description: str = "",
        hashtags: list[str] | None = None,
        cover_image: str | None = None,
    ) -> dict:
        """Aplica as regras da plataforma e devolve título, descrição e hashtags finais."""
        requested = normalize_hashtags(hashtags)
        tags = requested[: self.hashtag_limit] if self.hashtag_limit else requested
        caption, fitted = join_title_and_tags(title, tags, self.title_limit)
        warnings = []
        if len(fitted) < len(requested):
            warnings.append("Algumas hashtags foram removidas para caber nos limites.")
        return {
            "title": caption,
            "description": truncate(description, self.description_limit),
            "hashtags": fitted,
            "caption": caption,
            "cover_image": cover_image,
            "warnings": warnings,
        }

    def is_authenticated(self, credentials: dict) -> bool:
        """Indica se há token suficiente para publicar via API."""
        return False

    def get_status(self, credentials: dict | None = None) -> dict:
        """Informa se a conta publica via API ou em modo assistido."""
        credentials = credentials or {}
        valid, message = self.validate_credentials(credentials)
        connected = bool(valid and self.is_authenticated(credentials))
        return {
            "platform": self.platform,
            "connected": connected,
            "mode": "connected" if connected else "assisted",
            "message": message if connected else f"Modo assistido: {message}",
        }

    def publish_clip(
        self,
        video_path: Path,
        metadata: dict,
        credentials: dict,
        privacy: str = "public",
        scheduled_at: str | None = None,
    ) -> PublishResult:
        """Publica com metadados já formatados; por padrão delega a `publish`."""
        return self.publish(
            video_path,
            metadata["title"],
            metadata.get("description", ""),
            metadata.get("hashtags", []),
            credentials,
        )
