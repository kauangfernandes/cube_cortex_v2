"""Registro de provedores disponíveis para resolução de mídia."""

from app.providers.base_provider import BaseProvider, MediaContext
from app.providers.instagram_provider import InstagramProvider
from app.providers.kick_provider import KickProvider
from app.providers.tiktok_provider import TikTokProvider
from app.providers.twitch_provider import TwitchProvider
from app.providers.youtube_provider import YouTubeProvider


class ProviderRegistry:
    """Seleciona o provedor compatível para uma URL ou nome de canal."""

    def __init__(self) -> None:
        self._providers: list[BaseProvider] = []
        self.register(YouTubeProvider())
        self.register(TikTokProvider())
        self.register(TwitchProvider())
        self.register(InstagramProvider())
        self.register(KickProvider())

    def register(self, provider: BaseProvider) -> None:
        """Adiciona um provedor à lista de resolução."""
        self._providers.append(provider)

    def resolve(self, url_or_query: str, platform: str | None = None) -> MediaContext:
        """Resolve a consulta no primeiro provedor compatível."""
        query = url_or_query.strip()
        if not query:
            raise ValueError("A consulta não pode estar vazia.")
        if platform:
            if platform != "instagram":
                raise ValueError("Filtro de plataforma não suportado.")
            if not query.startswith("@") and "://" not in query and "." not in query:
                query = f"@{query}"
            provider = next(p for p in self._providers if isinstance(p, InstagramProvider))
            if not provider.can_handle(query):
                raise ValueError("Informe uma URL ou @handle válido do Instagram.")
            return provider.resolve_context(query)
        if (
            "://" not in query
            and "." not in query
            and ":" not in query
            and not query.startswith("@")
        ):
            query = f"@{query}"

        for provider in self._providers:
            if provider.can_handle(query):
                return provider.resolve_context(query)
        raise ValueError("Nenhum provedor reconhece a URL ou consulta informada.")
