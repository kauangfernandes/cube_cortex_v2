"""Conexões locais de plataforma e publicação de clipes editados."""

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

from app.database import DatabaseManager
from app.publishers import PublisherRegistry
from config import CLIPS_EDITED_DIR

publish_bp = Blueprint("publish", __name__)
_CONNECTION_PLATFORMS = ("youtube", "tiktok", "twitch", "instagram")
_PUBLISH_PLATFORMS = ("youtube", "tiktok", "instagram")


def _canonical_platform(platform: str) -> str:
    normalized_platform = platform.strip().lower()
    return "instagram" if normalized_platform == "ig" else normalized_platform


def _error(message: str, status_code: int, code: str) -> tuple[Response, int]:
    return jsonify({"status": "error", "error": {"code": code, "message": message}}), status_code


@publish_bp.get("/api/connections")
def list_connections() -> tuple[Response, int]:
    """Lista estados das plataformas sem expor credenciais."""
    try:
        with DatabaseManager() as connection:
            rows = connection.execute(
                """
                SELECT platform, is_connected, account_name, updated_at
                FROM platform_connections
                """
            ).fetchall()
        saved = {str(row["platform"]): row for row in rows}
        instagram_ready, _ = PublisherRegistry.get_publisher(
            "instagram"
        ).validate_credentials({})
        connections = []
        for platform in _CONNECTION_PLATFORMS:
            row = saved.get(platform)
            if platform == "instagram":
                is_connected = instagram_ready and (
                    row is None or bool(row["is_connected"])
                )
                account_name = (
                    row["account_name"] if row is not None else "Instagram"
                ) if is_connected else None
            else:
                is_connected = bool(row["is_connected"]) if row is not None else False
                account_name = row["account_name"] if row is not None else None
            connections.append(
                {
                    "platform": platform,
                    "is_connected": is_connected,
                    "account_name": account_name,
                    "updated_at": row["updated_at"] if row is not None else None,
                }
            )
        return jsonify({"status": "ok", "data": {"connections": connections}}), 200
    except sqlite3.Error:
        return _error("Não foi possível consultar as conexões.", 500, "database_error")


@publish_bp.post("/api/connections/<platform>/connect")
def connect_platform(platform: str) -> tuple[Response, int]:
    """Valida e guarda localmente a configuração de uma plataforma."""
    normalized_platform = _canonical_platform(platform)
    if normalized_platform not in _PUBLISH_PLATFORMS:
        return _error("Plataforma não suportada para conexão.", 400, "unsupported_platform")

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    account_name = payload.get("account_name")
    credentials = payload.get("credentials")
    if not isinstance(account_name, str) or not account_name.strip():
        return _error("Informe account_name como texto não vazio.", 400, "invalid_request")
    if not isinstance(credentials, dict):
        return _error("credentials deve ser um objeto JSON.", 400, "invalid_request")

    try:
        with DatabaseManager() as connection:
            existing = connection.execute(
                """
                SELECT is_connected, credentials_json
                FROM platform_connections WHERE platform = ?
                """,
                (normalized_platform,),
            ).fetchone()
            saved_credentials: dict = {}
            if normalized_platform == "instagram":
                if any(value for value in credentials.values()):
                    return _error(
                        "Configure IG_ACCESS_TOKEN e IG_USER_ID somente no arquivo .env.",
                        400,
                        "credentials_in_env",
                    )
            elif existing is not None and existing["is_connected"]:
                try:
                    stored = json.loads(existing["credentials_json"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    return _error(
                        "As credenciais locais estão inválidas; desconecte e configure novamente.",
                        409,
                        "invalid_credentials",
                    )
                if not isinstance(stored, dict):
                    return _error(
                        "As credenciais locais estão inválidas; desconecte e configure novamente.",
                        409,
                        "invalid_credentials",
                    )
                saved_credentials.update(stored)
            if any(not isinstance(value, str) for value in credentials.values()):
                return _error("Todos os campos de credentials devem ser textos.", 400, "invalid_credentials")
            if normalized_platform != "instagram":
                saved_credentials.update(
                    {
                        key: value.strip()
                        for key, value in credentials.items()
                        if value.strip()
                    }
                )
            publisher = PublisherRegistry.get_publisher(normalized_platform)
            valid, validation_message = publisher.validate_credentials(saved_credentials)
            if not valid:
                return _error(validation_message, 400, "invalid_credentials")
            connection.execute(
                """
                INSERT INTO platform_connections (
                    platform, is_connected, account_name, credentials_json, updated_at
                ) VALUES (?, 1, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(platform) DO UPDATE SET
                    is_connected = 1,
                    account_name = excluded.account_name,
                    credentials_json = excluded.credentials_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    normalized_platform,
                    account_name.strip(),
                    json.dumps(saved_credentials),
                ),
            )
        return jsonify(
            {
                "status": "ok",
                "data": {
                    "platform": normalized_platform,
                    "is_connected": True,
                    "account_name": account_name.strip(),
                    "message": validation_message,
                },
            }
        ), 200
    except (sqlite3.Error, TypeError, ValueError):
        return _error("Não foi possível salvar a conexão local.", 500, "database_error")


@publish_bp.post("/api/connections/<platform>/disconnect")
def disconnect_platform(platform: str) -> tuple[Response, int]:
    """Remove credenciais locais e desativa a conexão."""
    normalized_platform = _canonical_platform(platform)
    if normalized_platform not in _CONNECTION_PLATFORMS:
        return _error("Plataforma não reconhecida.", 400, "unsupported_platform")
    try:
        with DatabaseManager() as connection:
            connection.execute(
                """
                INSERT INTO platform_connections (
                    platform, is_connected, account_name, credentials_json, updated_at
                ) VALUES (?, 0, NULL, NULL, CURRENT_TIMESTAMP)
                ON CONFLICT(platform) DO UPDATE SET
                    is_connected = 0,
                    account_name = NULL,
                    credentials_json = NULL,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (normalized_platform,),
            )
        return jsonify(
            {
                "status": "ok",
                "data": {"platform": normalized_platform, "is_connected": False},
            }
        ), 200
    except sqlite3.Error:
        return _error("Não foi possível desconectar a plataforma.", 500, "database_error")


@publish_bp.post("/api/clips/<int:clip_id>/publish")
def publish_clip(clip_id: int) -> tuple[Response, int]:
    """Executa o fluxo local de publicação para um clipe editado."""
    return publish_clip_payload(clip_id, request.get_json(silent=True))


def publish_clip_payload(
    clip_id: int,
    payload: object,
    default_platform: str | None = None,
) -> tuple[Response, int]:
    """Publica um clipe usando o contrato comum das rotas de publicação."""
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    payload = dict(payload)
    if default_platform is not None:
        payload["platform"] = default_platform
    platform = payload.get("platform")
    title = payload.get("title")
    description = payload.get("description")
    hashtags = payload.get("hashtags")
    if not isinstance(platform, str) or _canonical_platform(platform) not in _PUBLISH_PLATFORMS:
        return _error(
            "platform deve ser 'youtube', 'tiktok' ou 'instagram'.",
            400,
            "invalid_platform",
        )
    if not isinstance(title, str) or not isinstance(description, str):
        return _error("title e description devem ser textos.", 400, "invalid_request")
    if not title.strip():
        return _error("title não pode ficar vazio.", 400, "invalid_request")
    if not isinstance(hashtags, list) or any(not isinstance(tag, str) for tag in hashtags):
        return _error("hashtags deve ser uma lista de textos.", 400, "invalid_request")

    normalized_platform = _canonical_platform(platform)
    try:
        with DatabaseManager() as connection:
            clip = connection.execute(
                "SELECT COALESCE(edited_video_path, file_path) AS file_path, status FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
            connection_row = connection.execute(
                """
                SELECT is_connected, credentials_json
                FROM platform_connections WHERE platform = ?
                """,
                (normalized_platform,),
            ).fetchone()
        if clip is None:
            return _error("Clipe não encontrado.", 404, "clip_not_found")
        if clip["status"] != "edited":
            return _error("Somente clipes editados podem ser publicados.", 409, "clip_not_edited")
        if normalized_platform == "instagram":
            if connection_row is not None and not connection_row["is_connected"]:
                return _error(
                    "Conecte a plataforma antes de publicar.",
                    409,
                    "platform_not_connected",
                )
        elif connection_row is None or not connection_row["is_connected"]:
            return _error("Conecte a plataforma antes de publicar.", 409, "platform_not_connected")
        if not clip["file_path"]:
            return _error("O clipe não possui um arquivo de vídeo.", 422, "media_unavailable")

        video_path = Path(str(clip["file_path"])).resolve()
        if not video_path.is_relative_to(CLIPS_EDITED_DIR.resolve()):
            return _error("O caminho do vídeo não está na pasta de clipes editados.", 403, "invalid_media_path")
        if not video_path.is_file():
            return _error("O arquivo local do vídeo não existe.", 422, "media_unavailable")
        if normalized_platform == "instagram":
            credentials = {}
        else:
            try:
                credentials = json.loads(connection_row["credentials_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                return _error(
                    "As credenciais locais estão inválidas; configure novamente.",
                    409,
                    "invalid_credentials",
                )
            if not isinstance(credentials, dict):
                return _error(
                    "As credenciais locais estão inválidas; configure novamente.",
                    409,
                    "invalid_credentials",
                )

        publisher = PublisherRegistry.get_publisher(normalized_platform)
        valid, validation_message = publisher.validate_credentials(credentials)
        if not valid:
            return _error(validation_message, 409, "invalid_credentials")
        result = publisher.publish(
            video_path=video_path,
            title=title.strip(),
            description=description.strip(),
            hashtags=hashtags,
            credentials=credentials,
        )
        if result.success:
            with DatabaseManager() as connection:
                connection.execute(
                    "UPDATE clips SET status = 'published' WHERE id = ?", (clip_id,)
                )
        return jsonify({"status": "ok", "data": asdict(result)}), 200
    except sqlite3.Error:
        return _error("Não foi possível concluir a publicação local.", 500, "database_error")
    except OSError:
        return _error("Não foi possível acessar o arquivo local do vídeo.", 500, "file_error")
