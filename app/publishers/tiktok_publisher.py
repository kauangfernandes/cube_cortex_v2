"""Publicador preparado para TikTok, com execução local em sandbox."""

from pathlib import Path

from app.publishers.base_publisher import BasePublisher, PublishResult


class TikTokPublisher(BasePublisher):
    """Valida credenciais e limites antes de preparar a Content Posting API v2."""

    platform = "tiktok"
    upload_endpoint = "https://open.tiktokapis.com/v2/post/publish/video/init/"
    caption_limit = 2200
    hashtag_limit = 5

    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        if not isinstance(credentials, dict):
            return False, "As credenciais do TikTok devem ser um objeto."
        if not _has_text(credentials.get("client_key")) or not _has_text(
            credentials.get("client_secret")
        ):
            return False, "Informe client_key e client_secret do TikTok."
        if not _has_text(credentials.get("access_token")):
            return True, "Credenciais do aplicativo válidas; publicação em modo sandbox."
        return True, "Credenciais do TikTok válidas localmente."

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
        if len(normalized_hashtags) > self.hashtag_limit:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                f"O TikTok aceita no máximo {self.hashtag_limit} hashtags por publicação.",
            )

        caption = " ".join(
            part.strip()
            for part in (title, description, *normalized_hashtags)
            if part.strip()
        )
        if len(caption) > self.caption_limit:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                f"A legenda do TikTok excede {self.caption_limit} caracteres.",
            )
        return PublishResult(
            False,
            self.platform,
            None,
            None,
            (
                "Modo sandbox: a legenda foi validada para "
                f"{self.upload_endpoint}, mas nenhum vídeo foi enviado."
            ),
        )


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())
