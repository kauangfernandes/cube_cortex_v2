"""Registro de publicadores disponíveis na aplicação."""

from app.publishers.base_publisher import BasePublisher, PublishResult
from app.publishers.instagram_publisher import InstagramPublisher
from app.publishers.tiktok_publisher import TikTokPublisher
from app.publishers.youtube_publisher import YouTubePublisher


class PublisherRegistry:
    """Resolve o publicador disponível para cada plataforma."""

    _publishers: dict[str, type[BasePublisher]] = {
        "youtube": YouTubePublisher,
        "tiktok": TikTokPublisher,
        "instagram": InstagramPublisher,
        "ig": InstagramPublisher,
    }

    @classmethod
    def get_publisher(cls, platform: str) -> BasePublisher:
        """Cria um publicador para a plataforma informada."""
        normalized_platform = platform.strip().lower()
        publisher_class = cls._publishers.get(normalized_platform)
        if publisher_class is None:
            raise ValueError(f"Plataforma de publicação não suportada: {platform}")
        return publisher_class()


__all__ = [
    "BasePublisher",
    "InstagramPublisher",
    "PublishResult",
    "PublisherRegistry",
    "TikTokPublisher",
    "YouTubePublisher",
]
