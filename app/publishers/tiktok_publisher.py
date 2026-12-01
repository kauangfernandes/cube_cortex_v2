"""Publicador do TikTok (Content Posting API v2) com fallback assistido."""

from pathlib import Path

import requests

from app.publishers.base_publisher import BasePublisher, PublishResult

_CHUNK_SIZE = 10 * 1024 * 1024
_SINGLE_UPLOAD_LIMIT = 64 * 1024 * 1024


class TikTokPublisher(BasePublisher):
    """Valida credenciais e limites e envia vídeos à Content Posting API v2."""

    platform = "tiktok"
    api_base_url = "https://open.tiktokapis.com"
    upload_endpoint = "https://open.tiktokapis.com/v2/post/publish/video/init/"
    inbox_endpoint = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
    caption_limit = 100
    title_limit = 100
    hashtag_limit = 5

    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        if not isinstance(credentials, dict):
            return False, "As credenciais do TikTok devem ser um objeto."
        if _has_text(credentials.get("access_token")):
            return True, "Credenciais do TikTok válidas localmente."
        if not _has_text(credentials.get("client_key")) or not _has_text(
            credentials.get("client_secret")
        ):
            return False, "Informe client_key e client_secret do TikTok."
        return True, "Credenciais do aplicativo válidas; publicação em modo sandbox."

    def is_authenticated(self, credentials: dict) -> bool:
        return isinstance(credentials, dict) and _has_text(credentials.get("access_token"))

    def publish_clip(
        self,
        video_path: Path,
        metadata: dict,
        credentials: dict,
        privacy: str = "public",
        scheduled_at: str | None = None,
    ) -> PublishResult:
        valid, message = self.validate_clip(video_path)
        if not valid:
            return PublishResult(False, self.platform, None, None, message)
        if not self.is_authenticated(credentials):
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "Modo assistido: TikTok sem access_token OAuth2. Copie a legenda e "
                "envie o vídeo manualmente.",
            )
        token = credentials["access_token"].strip()
        direct = privacy in ("public", "unlisted")
        size = video_path.stat().st_size
        chunk_size = size if size <= _SINGLE_UPLOAD_LIMIT else _CHUNK_SIZE
        total_chunks = max(1, size // chunk_size)
        body: dict = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunks,
            }
        }
        if direct:
            body["post_info"] = {
                "title": metadata["title"],
                "privacy_level": "PUBLIC_TO_EVERYONE" if privacy == "public" else "MUTUAL_FOLLOW_FRIENDS",
            }
        headers = {"Authorization": f"Bearer {token}"}
        try:
            init = requests.post(
                self.upload_endpoint if direct else self.inbox_endpoint,
                json=body,
                headers=headers,
                timeout=(15, 60),
            ).json()
            error = init.get("error") or {}
            if error.get("code") not in (None, "ok"):
                return PublishResult(
                    False,
                    self.platform,
                    None,
                    None,
                    f"TikTok recusou a solicitação: {error.get('message') or error.get('code')}",
                )
            data = init.get("data") or {}
            upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
            if not upload_url or not publish_id:
                return PublishResult(
                    False, self.platform, None, None, "O TikTok não retornou a URL de upload."
                )
            self._upload(video_path, upload_url, size, chunk_size, total_chunks)
        except (requests.RequestException, ValueError, OSError):
            return PublishResult(
                False, self.platform, None, None, "Falha de comunicação com a API do TikTok."
            )
        return PublishResult(
            True,
            self.platform,
            str(publish_id),
            None,
            "Vídeo publicado no TikTok." if direct else "Vídeo enviado para os Rascunhos (Inbox) do TikTok.",
        )

    @staticmethod
    def _upload(
        video_path: Path, upload_url: str, size: int, chunk_size: int, total_chunks: int
    ) -> None:
        with video_path.open("rb") as media:
            for index in range(total_chunks):
                start = index * chunk_size
                end = size - 1 if index == total_chunks - 1 else start + chunk_size - 1
                response = requests.put(
                    upload_url,
                    data=media.read(end - start + 1),
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Range": f"bytes {start}-{end}/{size}",
                    },
                    timeout=(15, 300),
                )
                if response.status_code not in (200, 201, 206):
                    raise OSError(f"Upload recusado ({response.status_code}).")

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
