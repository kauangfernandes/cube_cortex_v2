"""Contrato comum para publicação de vídeos."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass
class PublishResult:
    """Resultado normalizado de uma tentativa de publicação."""

    success: bool
    platform: str
    external_id: str | None
    published_url: str | None
    message: str


class BasePublisher(ABC):
    """Interface mínima para publicadores desacoplados da aplicação."""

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
