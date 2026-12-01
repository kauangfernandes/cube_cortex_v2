"""Publicador preparado para YouTube Shorts, com execução local em sandbox."""

import json
from pathlib import Path

from app.publishers.base_publisher import (
    BasePublisher,
    PublishResult,
    join_title_and_tags,
    normalize_hashtags,
    truncate,
)
from config import STORAGE_DIR

CREDENTIALS_DIR = STORAGE_DIR / "credentials"
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
SHORTS_TAG = "#Shorts"


class YouTubePublisher(BasePublisher):
    """Valida credenciais do YouTube e publica Shorts pela Data API v3."""

    platform = "youtube"
    upload_endpoint = "https://www.googleapis.com/upload/youtube/v3/videos"
    title_limit = 100
    description_limit = 5000
    token_path = CREDENTIALS_DIR / "youtube_token.json"
    client_secret_path = CREDENTIALS_DIR / "client_secret.json"

    def is_authenticated(self, credentials: dict) -> bool:
        return self.token_path.is_file() or bool(
            isinstance(credentials, dict) and _has_text(credentials.get("refresh_token"))
        )

    def format_metadata(
        self,
        title: str,
        description: str = "",
        hashtags: list[str] | None = None,
        cover_image: str | None = None,
    ) -> dict:
        requested = [
            tag for tag in normalize_hashtags(hashtags) if tag.lower() != SHORTS_TAG.lower()
        ]
        caption, fitted = join_title_and_tags(title, requested, self.title_limit, SHORTS_TAG)
        extra_tags = [tag for tag in requested if tag not in fitted]
        description_text = " ".join(
            part for part in (description.strip(), " ".join(extra_tags), SHORTS_TAG) if part
        )
        return {
            "title": caption,
            "description": truncate(description_text, self.description_limit),
            "hashtags": [*fitted, SHORTS_TAG],
            "caption": caption,
            "cover_image": cover_image,
            "warnings": [],
        }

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
        if not self.token_path.is_file():
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "Modo assistido: YouTube ainda não autenticado. Salve "
                "storage/credentials/youtube_token.json (OAuth2) ou publique manualmente.",
            )
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
            from googleapiclient.errors import HttpError
            from googleapiclient.http import MediaFileUpload
        except ImportError:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "Modo assistido: instale google-api-python-client e google-auth-oauthlib.",
            )
        try:
            creds = Credentials.from_authorized_user_file(
                str(self.token_path), YOUTUBE_SCOPES
            )
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                self.token_path.write_text(creds.to_json(), encoding="utf-8")
            service = build("youtube", "v3", credentials=creds, cache_discovery=False)
            status: dict = {
                "privacyStatus": privacy if privacy in ("public", "unlisted", "private") else "private",
                "selfDeclaredMadeForKids": False,
            }
            if scheduled_at:
                status["privacyStatus"] = "private"
                status["publishAt"] = scheduled_at
            body = {
                "snippet": {
                    "title": metadata["title"],
                    "description": metadata.get("description", ""),
                    "tags": [tag.lstrip("#") for tag in metadata.get("hashtags", [])],
                    "categoryId": "20",
                },
                "status": status,
            }
            request = service.videos().insert(
                part="snippet,status",
                body=body,
                media_body=MediaFileUpload(str(video_path), chunksize=-1, resumable=True),
            )
            response = None
            while response is None:
                _, response = request.next_chunk()
            video_id = response["id"]
            return PublishResult(
                True,
                self.platform,
                video_id,
                f"https://www.youtube.com/shorts/{video_id}",
                "Short agendado no YouTube." if scheduled_at else "Short enviado ao YouTube.",
            )
        except HttpError as exc:
            return PublishResult(
                False, self.platform, None, None, f"Falha na YouTube Data API ({exc.status_code})."
            )
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            return PublishResult(
                False, self.platform, None, None, f"Falha ao usar credenciais do YouTube: {exc}"
            )

    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        if self.token_path.is_file():
            return True, "Token OAuth2 do YouTube encontrado em storage/credentials."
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
