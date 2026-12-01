"""Publicador do TikTok (Content Posting API v2) com OAuth2 local e fallback assistido."""

import base64
import hashlib
import json
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app.publishers.base_publisher import BasePublisher, PublishResult
from config import CHUNKS_DIR, STORAGE_DIR

CREDENTIALS_DIR = STORAGE_DIR / "credentials"
REDIRECT_URI = "https://cubecortex.local:5000/api/publications/accounts/tiktok/callback"
TOKEN_ENDPOINT = "https://open.tiktokapis.com/v2/oauth/token/"
AUTHORIZE_ENDPOINT = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = "user.info.basic,video.upload,video.publish"
# Erros de init quando o app não é auditado ou a conta não aceita a privacidade pedida.
_PRIVACY_FALLBACK_HINTS = ("unaudited", "privacy_level", "private_account", "scope_not_authorized")
_CHUNK_SIZE = 10 * 1024 * 1024
_SINGLE_UPLOAD_LIMIT = 64 * 1024 * 1024
_MIN_VIDEO_SIZE = 10 * 1024


def _prepare_tiktok_mp4(video_path: str) -> str:
    """Transcodifica para MP4 compatível e devolve o caminho temporário."""
    CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="tiktok_", suffix=".mp4", dir=CHUNKS_DIR, delete=False) as temp:
        output = Path(temp.name)
    prepared = False
    try:
        try:
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error", "-xerror", "-i", video_path,
                    "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                    "-profile:v", "high", "-level", "4.1", "-c:a", "aac",
                    "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart", str(output),
                ],
                check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
        except subprocess.CalledProcessError as exc:
            raise OSError(f"FFmpeg não conseguiu preparar o vídeo: {exc.stderr or exc}") from exc
        if output.stat().st_size == 0:
            raise OSError("FFmpeg gerou um vídeo vazio.")
        prepared = True
        return str(output)
    finally:
        if not prepared:
            output.unlink(missing_ok=True)


class TikTokAuthError(Exception):
    """Falha controlada no fluxo OAuth2 do TikTok."""


class TikTokPublisher(BasePublisher):
    """Valida credenciais e limites e envia vídeos à Content Posting API v2."""

    platform = "tiktok"
    api_base_url = "https://open.tiktokapis.com"
    upload_endpoint = "https://open.tiktokapis.com/v2/post/publish/video/init/"
    inbox_endpoint = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
    status_endpoint = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"
    caption_limit = 100
    title_limit = 100
    hashtag_limit = 5
    token_path = CREDENTIALS_DIR / "tiktok_token.json"

    def app_credentials_file(self) -> Path:
        return self.token_path.parent / "tiktok_credentials.json"

    @staticmethod
    def _read_json(path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def app_credentials(self, credentials: dict | None = None) -> tuple[str, str]:
        """Client Key/Secret: valores recebidos têm prioridade sobre o arquivo local."""
        stored = self._read_json(self.app_credentials_file())
        given = credentials if isinstance(credentials, dict) else {}
        key = given.get("client_key") if _has_text(given.get("client_key")) else stored.get("client_key")
        secret = (
            given.get("client_secret") if _has_text(given.get("client_secret")) else stored.get("client_secret")
        )
        return str(key or "").strip(), str(secret or "").strip()

    def save_app_credentials(self, client_key: str, client_secret: str) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.app_credentials_file().write_text(
            json.dumps({"client_key": client_key, "client_secret": client_secret}), encoding="utf-8"
        )

    def build_authorize_url(self, client_key: str, state: str, code_challenge: str) -> str:
        return (
            f"{AUTHORIZE_ENDPOINT}?client_key={quote(client_key, safe='')}&scope={SCOPES}"
            f"&response_type=code&redirect_uri={quote(REDIRECT_URI, safe='')}&state={quote(state, safe='')}"
            f"&code_challenge={code_challenge}&code_challenge_method=S256"
        )

    def _token_request(self, form: dict) -> dict:
        try:
            response = requests.post(
                TOKEN_ENDPOINT,
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=(15, 30),
            )
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise TikTokAuthError("Falha de comunicação com o TikTok ao trocar o token.") from exc
        if not isinstance(data, dict) or not _has_text(data.get("access_token")):
            reason = data.get("error_description") or data.get("error") if isinstance(data, dict) else None
            raise TikTokAuthError(f"O TikTok recusou a troca do token: {reason or 'resposta inválida'}.")
        return data

    def _save_token(self, data: dict) -> dict:
        token = {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token"),
            "open_id": data.get("open_id"),
            "scope": data.get("scope"),
            "expires_at": time.time() + int(data.get("expires_in") or 0),
        }
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps(token), encoding="utf-8")
        return token

    @staticmethod
    def generate_pkce() -> tuple[str, str]:
        """Gera (code_verifier, code_challenge S256 em Base64 URL-safe sem padding)."""
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def exchange_code(self, code: str, code_verifier: str) -> dict:
        """Troca o `code` do callback por access_token/refresh_token e grava o token local."""
        key, secret = self.app_credentials()
        if not key or not secret:
            raise TikTokAuthError("Salve o Client Key e o Client Secret do TikTok antes de autorizar.")
        data = self._token_request(
            {
                "client_key": key,
                "client_secret": secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": REDIRECT_URI,
                "code_verifier": code_verifier,
            }
        )
        return self._save_token(data)

    def _refresh(self, token: dict) -> dict | None:
        key, secret = self.app_credentials()
        if not (key and secret and _has_text(token.get("refresh_token"))):
            return None
        try:
            data = self._token_request(
                {
                    "client_key": key,
                    "client_secret": secret,
                    "grant_type": "refresh_token",
                    "refresh_token": token["refresh_token"],
                }
            )
        except TikTokAuthError:
            return None
        return self._save_token(data)

    def access_token(self) -> str | None:
        """Lê exclusivamente o token OAuth2 salvo, renovando-o via refresh_token se expirado."""
        token = self._read_json(self.token_path)
        if not _has_text(token.get("access_token")):
            return None
        if float(token.get("expires_at") or 0) > time.time() + 60:
            return token["access_token"].strip()
        renewed = self._refresh(token)
        return renewed["access_token"] if renewed else None

    def has_usable_token(self) -> bool:
        token = self._read_json(self.token_path)
        if not _has_text(token.get("access_token")):
            return False
        return float(token.get("expires_at") or 0) > time.time() or _has_text(token.get("refresh_token"))

    def validate_credentials(self, credentials: dict) -> tuple[bool, str]:
        if not isinstance(credentials, dict):
            return False, "As credenciais do TikTok devem ser um objeto."
        if self.has_usable_token():
            return True, "Token OAuth2 do TikTok encontrado em storage/credentials."
        key, secret = self.app_credentials(credentials)
        if not key or not secret:
            return False, "Informe client_key e client_secret do TikTok."
        return True, "Credenciais do aplicativo válidas; autorize a conta no TikTok para publicar."

    def is_authenticated(self, credentials: dict) -> bool:
        return self.has_usable_token()

    def _init_upload(self, endpoint: str, body: dict, token: str) -> tuple[dict, dict | None]:
        http_response = requests.post(
            endpoint,
            json=body,
            headers={"Authorization": f"Bearer {token}"},
            timeout=(15, 60),
        )
        try:
            response = http_response.json()
        except ValueError:
            http_response.raise_for_status()
            raise
        error = response.get("error") or {}
        if error.get("code") not in (None, "ok"):
            return {}, error
        http_response.raise_for_status()
        return response.get("data") or {}, None

    def _wait_for_status(self, publish_id: str, token: str) -> tuple[str, str]:
        for attempt in range(10):
            response = requests.post(
                self.status_endpoint,
                json={"publish_id": publish_id},
                headers={"Authorization": f"Bearer {token}"},
                timeout=(15, 60),
            )
            response.raise_for_status()
            payload = response.json()
            error = payload.get("error") or {}
            if error.get("code") not in (None, "ok"):
                return "FAILED", json.dumps(error, ensure_ascii=False)
            data = payload.get("data") or {}
            status = data.get("status")
            if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                return status, ""
            if status == "FAILED":
                return status, str(data.get("fail_reason") or "motivo não informado")
            if status not in ("PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD"):
                return "UNKNOWN", f"status inesperado: {status!r}"
            if attempt < 9:
                time.sleep(2)
        return "UNKNOWN", "processamento ainda não concluído"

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
        try:
            if video_path.stat().st_size < _MIN_VIDEO_SIZE:
                return PublishResult(False, self.platform, None, None, "O vídeo deve ter pelo menos 10 KB.")
        except OSError as exc:
            return PublishResult(False, self.platform, None, None, f"Falha ao ler o vídeo: {exc}")
        token = self.access_token()
        if not token:
            return PublishResult(
                False,
                self.platform,
                None,
                None,
                "Modo assistido: TikTok sem access_token OAuth2. Autorize a conta no modal "
                "do TikTok ou copie a legenda e envie o vídeo manualmente.",
            )
        try:
            prepared_path = Path(_prepare_tiktok_mp4(str(video_path)))
        except OSError as exc:
            return PublishResult(False, self.platform, None, None, f"Falha ao preparar vídeo para o TikTok: {exc}")
        try:
            return self._publish_prepared_clip(prepared_path, metadata, token, privacy)
        finally:
            prepared_path.unlink(missing_ok=True)

    def _publish_prepared_clip(
        self, video_path: Path, metadata: dict, token: str, privacy: str
    ) -> PublishResult:
        try:
            size = video_path.stat().st_size
        except OSError as exc:
            return PublishResult(False, self.platform, None, None, f"Falha ao ler o vídeo preparado: {exc}")
        chunk_size = size if size <= _SINGLE_UPLOAD_LIMIT else _CHUNK_SIZE
        total_chunks = max(1, size // chunk_size)
        source = {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunks,
        }

        def direct_body(level: str) -> dict:
            return {
                "post_info": {"title": metadata["title"], "privacy_level": level},
                "source_info": source,
            }

        attempts: list[tuple[str, dict, str]] = []
        if privacy in ("public", "unlisted"):
            level = "PUBLIC_TO_EVERYONE" if privacy == "public" else "MUTUAL_FOLLOW_FRIENDS"
            attempts.append((self.upload_endpoint, direct_body(level), "Vídeo publicado no TikTok."))
            attempts.append((
                self.upload_endpoint, direct_body("SELF_ONLY"),
                "TikTok não auditado: vídeo publicado como privado (apenas você).",
            ))
        attempts.append((
            self.inbox_endpoint, {"source_info": source},
            "Vídeo enviado para os Rascunhos (Inbox) do TikTok.",
        ))
        publish_id = None
        errors: list[str] = []
        try:
            for index, (endpoint, body, success) in enumerate(attempts):
                data, error = self._init_upload(endpoint, body, token)
                if error is None:
                    upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
                    if not upload_url or not publish_id:
                        return PublishResult(
                            False, self.platform, None, None, "O TikTok não retornou a URL de upload."
                        )
                    publish_id = str(publish_id)
                    self._upload(video_path, upload_url, size, chunk_size, total_chunks)
                    status, reason = self._wait_for_status(publish_id, token)
                    if status == "PUBLISH_COMPLETE":
                        return PublishResult(True, self.platform, publish_id, None, success)
                    if status == "SEND_TO_USER_INBOX":
                        return PublishResult(
                            True, self.platform, publish_id, None,
                            "Vídeo entregue à Inbox do TikTok; finalize a publicação no aplicativo.",
                        )
                    return PublishResult(
                        False, self.platform, publish_id, None,
                        f"TikTok: {reason}. ID: {publish_id}. Verifique o status antes de reenviar.",
                    )
                code = str(error.get("code") or "").lower()
                errors.append(json.dumps(error, ensure_ascii=False))
                is_last = index == len(attempts) - 1
                if is_last or not any(hint in code for hint in _PRIVACY_FALLBACK_HINTS):
                    return PublishResult(
                        False,
                        self.platform,
                        None,
                        None,
                        f"TikTok recusou a solicitação: {'; '.join(errors)}",
                    )
        except requests.RequestException as exc:
            response = exc.response
            detail = response.text if response is not None else type(exc).__name__
            if publish_id:
                detail += f". ID: {publish_id}. Verifique o status antes de reenviar."
            return PublishResult(
                False, self.platform, publish_id, None, f"Falha de comunicação com a API do TikTok: {detail}"
            )
        except (ValueError, OSError) as exc:
            detail = str(exc)
            if publish_id:
                detail += f". ID: {publish_id}. Verifique o status antes de reenviar."
            return PublishResult(
                False, self.platform, publish_id, None, f"Falha no envio ao TikTok: {detail}"
            )
        return PublishResult(False, self.platform, None, None, "O TikTok recusou a publicação.")

    @staticmethod
    def _upload(
        video_path: Path, upload_url: str, size: int, chunk_size: int, total_chunks: int
    ) -> None:
        retry = Retry(
            total=3, backoff_factor=1, status_forcelist=(500, 502, 503, 504),
            allowed_methods={"PUT"}, raise_on_status=False,
        )
        with requests.Session() as session, video_path.open("rb") as media:
            session.mount("https://", HTTPAdapter(max_retries=retry))
            for index in range(total_chunks):
                start = index * chunk_size
                end = size - 1 if index == total_chunks - 1 else start + chunk_size - 1
                length = end - start + 1
                response = session.put(
                    upload_url,
                    data=media.read(length),
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": str(length),
                        "Content-Range": f"bytes {start}-{end}/{size}",
                    },
                    timeout=120,
                )
                response.raise_for_status()
                if response.status_code not in (201, 206):
                    raise OSError(f"Upload recusado ({response.status_code}): {response.text}")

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
