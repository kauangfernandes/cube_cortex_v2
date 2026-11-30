"""Publicador preparado para YouTube Shorts, com execução local em sandbox."""

from pathlib import Path

from app.publishers.base_publisher import BasePublisher, PublishResult


class YouTubePublisher(BasePublisher):
    """Valida credenciais do YouTube e prepara metadados para a Data API v3."""

    platform = "youtube"
    upload_endpoint = "https://www.googleapis.com/upload/youtube/v3/videos"

    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        if not isinstance(credentials, dict):
            return False, "As credenciais do YouTube devem ser um objeto."
        if not _has_text(credentials.get("client_id")) or not _has_text(
            credentials.get("client_secret")
        ):
            return False, "Informe client_id e client_secret do YouTube."
        if not _has_text(credentials.get("refresh_token")) and not _has_text(
            credentials.get("access_token")
        ):
            return True, "Credenciais do aplicativo válidas; publicação em modo sandbox."
        return True, "Credenciais do YouTube válidas localmente."

    def publish(
        self,
        video_path: Path,
        title: str,
        description: str,
        hashtags: list[str],
        credentials: dict,
    ) -> PublishResult:
        valid, message = self.validate_credentials(credentials)
        if not valid:
            return PublishResult(False, self.platform, None, None, message)
        if not video_path.is_file():
            return PublishResult(
                False, self.platform, None, None, "O arquivo de vídeo não existe."
            )

        normalized_hashtags = [
            tag.strip() if tag.strip().startswith("#") else f"#{tag.strip()}"
            for tag in hashtags
            if tag.strip()
        ]
        shorts_title = _ensure_shorts(title)
        shorts_description = _ensure_shorts(
            " ".join((description, *normalized_hashtags))
        )
        return PublishResult(
            False,
            self.platform,
            None,
            None,
            (
                "Modo sandbox: os metadados foram preparados para "
                f"{self.upload_endpoint}, mas nenhum vídeo foi enviado. "
                f"Título: {shorts_title}. Descrição: {shorts_description}"
            ),
        )


def _ensure_shorts(text: str) -> str:
    """Garante #Shorts sem duplicar uma tag já presente."""
    if "#shorts" in text.lower():
        return text
    return f"{text.rstrip()} #Shorts".strip()


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())
