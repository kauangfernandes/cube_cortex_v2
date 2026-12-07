"""Publicador de Reels pela Instagram Graph API."""

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from app.publishers.base_publisher import (
    BasePublisher,
    PublishResult,
    normalize_hashtags,
    truncate,
)
from config import BASE_DIR

load_dotenv(BASE_DIR / ".env", override=False)


class InstagramPublisher(BasePublisher):
    """Cria um contêiner Reel, envia o arquivo e publica o contêiner."""

    platform = "instagram"
    graph_api_base_url = "https://graph.facebook.com"
    upload_base_url = "https://rupload.facebook.com/ig-api-upload"
    caption_limit = 2200
    status_check_attempts = 30
    status_check_interval = 2
    token_path = BASE_DIR / "storage" / "credentials" / "instagram_token.json"

    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        if not isinstance(credentials, dict):
            return False, "As credenciais do Instagram devem ser um objeto."
        access_token, user_id = self._resolve_credentials(credentials)
        if not access_token or not user_id:
            return (
                False,
                "Instagram ainda não configurado. Informe IG User ID e Access Token "
                "(ou defina IG_ACCESS_TOKEN e IG_USER_ID no .env).",
            )
        return True, "Credenciais do Instagram configuradas."

    title_limit = caption_limit
    description_limit = caption_limit

    def is_authenticated(self, credentials: dict) -> bool:
        return all(self._resolve_credentials(credentials))

    def format_metadata(
        self,
        title: str,
        description: str = "",
        hashtags: list[str] | None = None,
        cover_image: str | None = None,
    ) -> dict:
        requested = normalize_hashtags(hashtags)
        tags = []
        for tag in requested:
            if len(" ".join([*tags, tag])) > self.caption_limit:
                break
            tags.append(tag)
        body = "\n\n".join(part.strip() for part in (title, description) if part.strip())
        tags_text = " ".join(tags)
        room = self.caption_limit - len(tags_text) - 2 if tags_text else self.caption_limit
        caption = truncate(body, room) if room > 0 else ""
        caption = "\n\n".join(part for part in (caption, tags_text) if part)
        return {
            "title": truncate(title, self.caption_limit),
            "description": caption,
            "hashtags": tags,
            "caption": caption,
            "cover_image": cover_image,
            "warnings": ["Algumas hashtags foram removidas para caber no limite."] if len(tags) < len(requested) else [],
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
        if not self.is_authenticated(credentials):
            return PublishResult(
                False, self.platform, None, None, f"Modo assistido: {message_missing_env()}"
            )
        return self._publish(
            video_path, metadata["caption"], "", [], credentials,
            metadata.get("thumb_offset"),
        )

    def publish(
        self,
        video_path: Path,
        title: str,
        description: str,
        hashtags: list[str],
        credentials: dict,
    ) -> PublishResult:
        return self._publish(video_path, title, description, hashtags, credentials, None)

    def _publish(
        self, video_path: Path, title: str, description: str, hashtags: list[str],
        credentials: dict, thumb_offset: int | None,
    ) -> PublishResult:
        valid, message = self.validate_credentials(credentials)
        if not valid:
            return PublishResult(False, self.platform, None, None, message)
        if not video_path.is_file():
            return PublishResult(
                False, self.platform, None, None, "O arquivo local do Reel não existe."
            )
        if video_path.stat().st_size == 0:
            return PublishResult(
                False, self.platform, None, None, "O arquivo local do Reel está vazio."
            )

        caption = self._caption(title, description, hashtags)
        if len(caption) > self.caption_limit:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                f"A legenda do Instagram excede {self.caption_limit} caracteres.",
            )
        if thumb_offset is not None and (
            isinstance(thumb_offset, bool) or not isinstance(thumb_offset, int) or thumb_offset < 0
        ):
            return PublishResult(False, self.platform, None, None, "O frame de capa deve ser um inteiro não negativo em milissegundos.")

        access_token, user_id = self._resolve_credentials(credentials)
        api_version = os.getenv("IG_GRAPH_API_VERSION", "v27.0")
        if not re.fullmatch(r"v\d+\.\d+", api_version):
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "IG_GRAPH_API_VERSION deve usar o formato vNN.N.",
            )

        try:
            container = self._request_json(
                "POST",
                f"{self.graph_api_base_url}/{api_version}/{user_id}/media",
                access_token,
                data={
                    "media_type": "REELS",
                    "upload_type": "resumable",
                    "caption": caption,
                    **({"thumb_offset": str(thumb_offset)} if thumb_offset is not None else {}),
                },
            )
            container_id = container.get("id")
            if not isinstance(container_id, str) or not container_id:
                raise _InstagramAPIError("A API não retornou o ID do contêiner Reel.")

            upload_url = f"{self.upload_base_url}/{api_version}/{container_id}"
            with video_path.open("rb") as media_file:
                upload = self._request_json(
                    "POST",
                    upload_url,
                    access_token,
                    headers={
                        "Authorization": f"OAuth {access_token}",
                        "offset": "0",
                        "file_size": str(video_path.stat().st_size),
                        "Content-Type": "application/octet-stream",
                    },
                    data=media_file,
                    use_bearer=False,
                )
            if upload.get("success") is not True:
                raise _InstagramAPIError("O Instagram não confirmou o upload do Reel.")

            self._wait_for_container(api_version, container_id, access_token)
            published = self._request_json(
                "POST",
                f"{self.graph_api_base_url}/{api_version}/{user_id}/media_publish",
                access_token,
                data={"creation_id": container_id},
            )
            external_id = published.get("id")
            if not isinstance(external_id, str) or not external_id:
                raise _InstagramAPIError("A API não retornou o ID da publicação.")
            return PublishResult(
                True,
                self.platform,
                external_id,
                published.get("permalink"),
                "Reel publicado no Instagram.",
            )
        except requests.RequestException:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "Não foi possível concluir a comunicação com a Instagram Graph API.",
            )
        except OSError:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "Não foi possível ler o arquivo local do Reel.",
            )
        except _InstagramAPIError as exc:
            return PublishResult(False, self.platform, None, None, str(exc))

    @classmethod
    def _resolve_credentials(cls, credentials: dict) -> tuple[str, str]:
        """Prefere credenciais salvas na conta; usa o .env como fallback."""
        saved = credentials if isinstance(credentials, dict) else {}
        if saved.get("access_token") and saved.get("ig_user_id"):
            return str(saved["access_token"]).strip(), str(saved["ig_user_id"]).strip()
        env_token, env_user = cls._environment_credentials()
        file_credentials = {}
        if cls.token_path.is_file():
            try:
                file_credentials = json.loads(cls.token_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError("Não foi possível ler instagram_token.json.") from exc
            if not isinstance(file_credentials, dict):
                raise ValueError("instagram_token.json deve conter um objeto JSON.")
        token = str(saved.get("access_token") or file_credentials.get("access_token") or "").strip() or env_token
        user_id = str(saved.get("ig_user_id") or file_credentials.get("ig_user_id") or "").strip() or env_user
        return token, user_id

    @staticmethod
    def _environment_credentials() -> tuple[str, str]:
        return (
            os.getenv("IG_ACCESS_TOKEN", "").strip(),
            os.getenv("IG_USER_ID", "").strip(),
        )

    @staticmethod
    def _caption(title: str, description: str, hashtags: list[str]) -> str:
        normalized_hashtags = [
            tag.strip() if tag.strip().startswith("#") else f"#{tag.strip()}"
            for tag in hashtags
            if tag.strip()
        ]
        return " ".join(
            part.strip()
            for part in (title, description, *normalized_hashtags)
            if part.strip()
        )

    def _wait_for_container(
        self, api_version: str, container_id: str, access_token: str
    ) -> None:
        for attempt in range(self.status_check_attempts):
            status_data = self._request_json(
                "GET",
                f"{self.graph_api_base_url}/{api_version}/{container_id}",
                access_token,
                params={"fields": "status_code"},
            )
            status = status_data.get("status_code")
            if status == "FINISHED":
                return
            if status in {"ERROR", "EXPIRED"}:
                raise _InstagramAPIError(
                    f"O processamento do Reel terminou com status {status}."
                )
            if attempt + 1 < self.status_check_attempts:
                time.sleep(self.status_check_interval)
        raise _InstagramAPIError(
            "O Instagram ainda está processando o Reel. Tente publicar novamente mais tarde."
        )

    @staticmethod
    def _request_json(
        method: str,
        url: str,
        access_token: str,
        *,
        data: Any = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        use_bearer: bool = True,
    ) -> dict:
        request_headers = dict(headers or {})
        if use_bearer:
            request_headers["Authorization"] = f"Bearer {access_token}"
        response = requests.request(
            method,
            url,
            headers=request_headers,
            data=data,
            params=params,
            timeout=(15, 300),
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise _InstagramAPIError(
                "A Instagram Graph API retornou uma resposta inválida."
            ) from exc
        if not isinstance(payload, dict):
            raise _InstagramAPIError(
                "A Instagram Graph API retornou uma resposta inválida."
            )
        if not response.ok or payload.get("error"):
            error = payload.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            safe_message = str(
                message or "A Instagram Graph API recusou a solicitação."
            ).replace(access_token, "[redacted]") if access_token else str(
                message or "A Instagram Graph API recusou a solicitação."
            )
            raise _InstagramAPIError(
                safe_message
            )
        return payload


def message_missing_env() -> str:
    return "Instagram sem IG_ACCESS_TOKEN e IG_USER_ID no .env. Publique manualmente."


class _InstagramAPIError(Exception):
    """Erro remoto resumido sem incluir credenciais da requisição."""
