"""Rotas de publicação multi-plataforma (YouTube Shorts, TikTok e Instagram Reels)."""

import html
import json
import os
import secrets
import sqlite3
import threading
import time
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file

from app.database import DatabaseManager
from app.publishers import PublisherRegistry
from app.publishers.tiktok_publisher import TikTokAuthError
from app.publishers.youtube_publisher import YouTubeAuthError, validate_client_secret
from app.providers.instagram_provider import InstagramProvider
from app.services import publisher_accounts

publications_bp = Blueprint("publications", __name__)
PLATFORMS = ("youtube", "tiktok", "instagram")
PRIVACY_VALUES = ("public", "unlisted", "private")
_FILE_CREDENTIAL_KEYS = {"token_json": "youtube_token.json", "client_secret_json": "client_secret.json"}


def _error(message: str, status_code: int, code: str) -> tuple[Response, int]:
    return jsonify({"status": "error", "error": {"code": code, "message": message}}), status_code


def _ok(data: dict, status_code: int = 200) -> tuple[Response, int]:
    return jsonify({"status": "ok", "data": data}), status_code


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_credentials(raw: str | None) -> dict:
    try:
        value = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _serialize_publication(row: sqlite3.Row) -> dict:
    try:
        tags = json.loads(row["hashtags"]) if row["hashtags"] else []
    except json.JSONDecodeError:
        tags = []
    return {
        "id": int(row["id"]),
        "clip_id": int(row["clip_id"]),
        "clip_title": row["clip_title"] if "clip_title" in row.keys() else None,
        "platform": row["platform"],
        "account_id": row["account_id"],
        "title": row["title"] or "",
        "caption": row["caption"] or "",
        "hashtags": tags,
        "thumb_offset": row["thumb_offset"],
        "privacy": row["privacy"],
        "scheduled_at": row["scheduled_at"],
        "status": row["status"],
        "external_url": row["external_url"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "published_at": row["published_at"],
    }


def _publication_row(connection: sqlite3.Connection, publication_id: int) -> sqlite3.Row | None:
    return connection.execute(
        """SELECT p.*, c.title AS clip_title FROM publications AS p
           LEFT JOIN clips AS c ON c.id = p.clip_id WHERE p.id = ?""",
        (publication_id,),
    ).fetchone()


def _clip_video_path(row: sqlite3.Row) -> Path | None:
    for column in ("edited_video_path", "file_path"):
        value = row[column]
        if value and Path(value).is_file():
            return Path(value)
    return None


def _account_credentials(connection: sqlite3.Connection, platform: str) -> dict:
    row = connection.execute(
        "SELECT credentials_json FROM social_accounts WHERE platform = ?", (platform,)
    ).fetchone()
    return _load_credentials(row["credentials_json"]) if row is not None else {}


@publications_bp.get("/api/publications/accounts")
def list_accounts() -> tuple[Response, int]:
    """Lista as contas sociais sem expor credenciais."""
    with DatabaseManager() as connection:
        rows = {
            row["platform"]: row
            for row in connection.execute("SELECT * FROM social_accounts").fetchall()
        }
        accounts = []
        for platform in PLATFORMS:
            row = rows.get(platform)
            credentials = _load_credentials(row["credentials_json"]) if row else {}
            status = PublisherRegistry.get_publisher(platform).get_status(credentials)
            accounts.append(
                {
                    "platform": platform,
                    "account_name": row["account_name"] if row else None,
                    "handle": row["handle"] if row else None,
                    "status": row["status"] if row else "disconnected",
                    "connected": status["connected"],
                    "mode": status["mode"],
                    "message": status["message"],
                    "updated_at": row["updated_at"] if row else None,
                }
            )
    return _ok({"accounts": accounts})


@publications_bp.post("/api/publications/accounts/<platform>")
def save_account(platform: str) -> tuple[Response, int]:
    """Testa, conecta ou desconecta uma conta local (`action`: test, connect, disconnect)."""
    platform = platform.strip().lower()
    if platform not in PLATFORMS:
        return _error("Plataforma não suportada.", 404, "unsupported_platform")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("Envie um objeto JSON.", 400, "invalid_payload")
    action = payload.get("action", "connect")
    credentials = payload.get("credentials", {})
    if action not in ("test", "connect", "disconnect") or not isinstance(credentials, dict):
        return _error("Ação ou credenciais inválidas.", 400, "invalid_payload")

    publisher = PublisherRegistry.get_publisher(platform)
    if action == "disconnect":
        with DatabaseManager() as connection:
            pending = connection.execute(
                "SELECT 1 FROM publications WHERE platform = ? AND status IN ('scheduled', 'publishing') LIMIT 1",
                (platform,),
            ).fetchone()
            if pending:
                return _error("A plataforma possui publicações pendentes; desconecte contas individualmente.", 409, "account_in_use")
            has_accounts = connection.execute(
                "SELECT 1 FROM publisher_accounts WHERE platform = ? LIMIT 1", (platform,)
            ).fetchone()
            if has_accounts:
                return _error("Desconecte a conta selecionada no gerenciamento de contas.", 409, "account_in_use")
        if platform == "youtube":
            publisher.token_path.unlink(missing_ok=True)
        elif platform == "tiktok":
            publisher.token_path.unlink(missing_ok=True)
            publisher.app_credentials_file().unlink(missing_ok=True)
        elif platform == "instagram":
            publisher.token_path.unlink(missing_ok=True)
        with DatabaseManager() as connection:
            connection.execute(
                """INSERT INTO social_accounts (platform, status, updated_at)
                   VALUES (?, 'disconnected', ?)
                   ON CONFLICT(platform) DO UPDATE SET status = 'disconnected',
                   credentials_json = NULL, updated_at = excluded.updated_at""",
                (platform, _now()),
            )
        return _ok({"platform": platform, "status": "disconnected"})

    cookies = credentials.get("cookies_txt")
    if cookies is not None and (
        platform != "instagram" or not isinstance(cookies, str)
        or len(cookies) > 1024 * 1024 or "\x00" in cookies
        or not any("instagram.com" in line.split("\t")[0].lower()
                   and len(line.split("\t")) == 7
                   for line in cookies.splitlines() if not line.startswith("# Netscape"))
    ):
        return _error("Cookies inválidos: informe um arquivo Netscape do Instagram.", 400, "invalid_credentials")
    stored = {k: v for k, v in credentials.items() if k not in _FILE_CREDENTIAL_KEYS and k != "cookies_txt"}
    if not stored and not any(k in credentials for k in _FILE_CREDENTIAL_KEYS):
        with DatabaseManager() as connection:
            stored = _account_credentials(connection, platform)
    if platform == "youtube" and action == "connect":
        credentials_dir = Path(publisher.token_path).parent
        secret = credentials.get("client_secret_json")
        if isinstance(secret, dict):
            secret_ok, secret_message = validate_client_secret(secret)
            if not secret_ok:
                return _error(secret_message, 400, "invalid_credentials")
        try:
            for key, filename in _FILE_CREDENTIAL_KEYS.items():
                if isinstance(credentials.get(key), dict):
                    credentials_dir.mkdir(parents=True, exist_ok=True)
                    (credentials_dir / filename).write_text(
                        json.dumps(credentials[key]), encoding="utf-8"
                    )
        except OSError:
            return _error("Não foi possível salvar as credenciais.", 500, "storage_error")
    if platform == "tiktok" and action == "connect":
        key, secret = publisher.app_credentials(stored)
        if key and secret:
            try:
                publisher.save_app_credentials(key, secret)
            except OSError:
                return _error("Não foi possível salvar as credenciais.", 500, "storage_error")
            stored = {"client_key": key}
    try:
        valid, message = publisher.validate_credentials(stored)
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_credentials")
    if action == "test":
        return _ok(
            {"valid": valid or bool(cookies), "message": message, "authenticated": publisher.is_authenticated(stored)}
        )
    if not valid and not cookies:
        return _error(message, 400, "invalid_credentials")

    if platform == "instagram":
        try:
            if valid and stored:
                token, user_id = publisher._resolve_credentials(stored)
                publisher.token_path.parent.mkdir(parents=True, exist_ok=True)
                publisher.token_path.write_text(json.dumps({"access_token": token, "ig_user_id": user_id}), encoding="utf-8")
                stored = {}
            if cookies:
                InstagramProvider.cookies_path.parent.mkdir(parents=True, exist_ok=True)
                InstagramProvider.cookies_path.write_text(cookies, encoding="utf-8")
        except OSError:
            return _error("Não foi possível salvar as credenciais do Instagram.", 500, "storage_error")
    status = "connected" if valid and publisher.is_authenticated(stored) else "disconnected"
    with DatabaseManager() as connection:
        connection.execute(
            """INSERT INTO social_accounts
                   (platform, account_name, handle, status, credentials_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(platform) DO UPDATE SET account_name = excluded.account_name,
                   handle = excluded.handle, status = excluded.status,
                   credentials_json = excluded.credentials_json, updated_at = excluded.updated_at""",
            (
                platform,
                str(payload.get("account_name") or "")[:120] or None,
                str(payload.get("handle") or "")[:120] or None,
                status,
                json.dumps(stored),
                _now(),
            ),
        )
        if status == "connected" and publisher.token_path.is_file():
            try:
                publisher_accounts.register_existing_token(
                    connection, platform, publisher.token_path,
                    str(payload.get("account_name") or "")[:120] or None,
                    str(payload.get("handle") or "")[:120] or None,
                )
            except (OSError, ValueError, sqlite3.Error):
                current_app.logger.exception("Falha ao registrar conta conectada de %s", platform)
                raise
    return _ok({"platform": platform, "status": status, "message": message, **_authorization_hint(platform, publisher)})


_auth_lock = threading.Lock()
_tiktok_states: dict[str, tuple[float, str]] = {}
_auth_state: dict = {"status": "idle", "message": "", "account_name": None, "handle": None}


def _authorization_hint(platform: str, publisher: object) -> dict:
    """Indica ao front se a conta precisa de autorização OAuth2 (e a URL, no TikTok)."""
    if platform == "tiktok":
        key, secret = publisher.app_credentials()
        if not (key and secret) or publisher.has_usable_token():
            return {"authorization_required": False}
        state = secrets.token_urlsafe(16)
        verifier, challenge = publisher.generate_pkce()
        with _auth_lock:
            now = time.time()
            for old in [s for s, (created, _) in _tiktok_states.items() if now - created > 600]:
                del _tiktok_states[old]
            _tiktok_states[state] = (now, verifier)
        return {
            "authorization_required": True,
            "authorization_url": publisher.build_authorize_url(key, state, challenge),
        }
    if platform != "youtube":
        return {}
    pending = publisher.client_secret_file().is_file() and publisher.needs_authorization()
    return {"authorization_required": pending}


def _set_auth_state(**values: object) -> None:
    with _auth_lock:
        _auth_state.update(values)


def _run_youtube_authorization(publisher: object) -> None:
    """Thread: abre o consentimento do Google, grava o token e conecta a conta com o canal real."""
    try:
        name, handle = publisher.authorize()
        with DatabaseManager() as connection:
            connection.execute(
                """INSERT INTO social_accounts
                       (platform, account_name, handle, status, credentials_json, updated_at)
                   VALUES ('youtube', ?, ?, 'connected', '{}', ?)
                   ON CONFLICT(platform) DO UPDATE SET account_name = excluded.account_name,
                       handle = excluded.handle, status = 'connected',
                       updated_at = excluded.updated_at""",
                (name[:120], (handle or "")[:120] or None, _now()),
            )
            publisher_accounts.register_existing_token(connection, "youtube", publisher.token_path, name[:120], (handle or "")[:120] or None)
        _set_auth_state(status="done", message=f"Canal conectado: {name}", account_name=name, handle=handle)
    except YouTubeAuthError as exc:
        _set_auth_state(status="error", message=str(exc))
    except Exception as exc:  # noqa: BLE001 - a thread nunca deve falhar silenciosamente
        _set_auth_state(status="error", message=f"Falha inesperada na autorização: {exc}")


def _callback_page(message: str, status_code: int) -> Response:
    body = (
        "<!doctype html><meta charset='utf-8'><title>TikTok</title>"
        "<body style='font-family:sans-serif;background:#0d1119;color:#e6eaf2;padding:40px'>"
        f"<h2>{html.escape(message)}</h2><p>Você já pode fechar esta janela.</p></body>"
    )
    return Response(body, status=status_code, mimetype="text/html")


@publications_bp.get("/api/publications/accounts/tiktok/callback")
def tiktok_callback() -> Response:
    """Recebe o `code` do OAuth2 do TikTok, troca por tokens e conecta a conta."""
    state = request.args.get("state", "")
    with _auth_lock:
        entry = _tiktok_states.pop(state, None)
    if entry is None or time.time() - entry[0] > 600:
        return _callback_page("Estado OAuth inválido ou expirado. Inicie a conexão novamente.", 400)
    if request.args.get("error"):
        return _callback_page(
            f"Autorização recusada no TikTok: {request.args.get('error_description') or request.args['error']}", 400
        )
    code = request.args.get("code", "")
    if not code:
        return _callback_page("O TikTok não retornou o código de autorização.", 400)
    publisher = PublisherRegistry.get_publisher("tiktok")
    try:
        publisher.exchange_code(code, entry[1])
        key, _ = publisher.app_credentials()
        with DatabaseManager() as connection:
            connection.execute(
                """INSERT INTO social_accounts
                       (platform, account_name, handle, status, credentials_json, updated_at)
                   VALUES ('tiktok', NULL, NULL, 'connected', ?, ?)
                   ON CONFLICT(platform) DO UPDATE SET status = 'connected',
                       credentials_json = excluded.credentials_json, updated_at = excluded.updated_at""",
                (json.dumps({"client_key": key}), _now()),
            )
            publisher_accounts.register_existing_token(connection, "tiktok", publisher.token_path, None, None)
    except TikTokAuthError as exc:
        return _callback_page(str(exc), 502)
    return _callback_page("Conta do TikTok conectada com sucesso.", 200)


@publications_bp.post("/api/publications/accounts/youtube/authorize")
def authorize_youtube() -> tuple[Response, int]:
    """Inicia o OAuth2 local do YouTube em thread separada (abre o navegador)."""
    publisher = PublisherRegistry.get_publisher("youtube")
    if not publisher.client_secret_file().is_file():
        return _error("Salve o client_secret do YouTube antes de autorizar.", 400, "missing_client_secret")
    with _auth_lock:
        if _auth_state["status"] == "pending" and time.time() - _auth_state.get("started", 0) < 300:
            return _ok(dict(_auth_state), 202)
        _auth_state.update(
            status="pending", account_name=None, handle=None, started=time.time(),
            message="Aguardando a autorização na janela do Google.",
        )
    threading.Thread(target=_run_youtube_authorization, args=(publisher,), daemon=True).start()
    return _ok(dict(_auth_state), 202)


@publications_bp.get("/api/publications/accounts/youtube/authorize")
def youtube_authorization_status() -> tuple[Response, int]:
    """Consulta o andamento da autorização OAuth2 do YouTube."""
    with _auth_lock:
        return _ok(dict(_auth_state))


@publications_bp.get("/api/publications")
def list_publications() -> tuple[Response, int]:
    clauses, params = [], []
    for field in ("platform", "status"):
        value = request.args.get(field, "").strip()
        if value:
            clauses.append(f"p.{field} = ?")
            params.append(value)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with DatabaseManager() as connection:
        rows = connection.execute(
            f"""SELECT p.*, c.title AS clip_title FROM publications AS p
                LEFT JOIN clips AS c ON c.id = p.clip_id {where}
                ORDER BY p.id DESC""",
            params,
        ).fetchall()
    return _ok({"publications": [_serialize_publication(row) for row in rows]})


def _parse_schedule(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError("Data de agendamento inválida.")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError("Data de agendamento inválida.") from exc
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


@publications_bp.post("/api/publications")
def create_publications() -> tuple[Response, int]:
    """Cria uma publicação por plataforma a partir de um clipe."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("Envie um objeto JSON.", 400, "invalid_payload")
    clip_id = payload.get("clip_id")
    platforms = payload.get("platforms")
    if not isinstance(clip_id, int) or isinstance(clip_id, bool):
        return _error("clip_id inválido.", 400, "invalid_clip")
    if (
        not isinstance(platforms, list)
        or not platforms
        or any(p not in PLATFORMS for p in platforms)
    ):
        return _error("Selecione ao menos uma plataforma válida.", 400, "invalid_platforms")
    privacy = payload.get("privacy", "public")
    if privacy not in PRIVACY_VALUES:
        return _error("Privacidade inválida.", 400, "invalid_privacy")
    try:
        scheduled_at = _parse_schedule(payload.get("scheduled_at"))
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_schedule")
    overrides = payload.get("per_platform") if isinstance(payload.get("per_platform"), dict) else {}
    accounts = payload.get("account_ids", {})
    if not isinstance(accounts, dict) or any(
        platform not in PLATFORMS or not isinstance(account_id, str) or not account_id
        for platform, account_id in accounts.items()
    ):
        return _error("Seleção de contas inválida.", 400, "invalid_accounts")
    if scheduled_at and any(platform not in accounts for platform in platforms):
        return _error("Selecione uma conta para cada plataforma antes de agendar.", 400, "account_required")
    thumb_offset = payload.get("thumb_offset")
    if thumb_offset is not None and (isinstance(thumb_offset, bool) or not isinstance(thumb_offset, int) or thumb_offset < 0):
        return _error("thumb_offset deve ser um inteiro não negativo em milissegundos.", 400, "invalid_thumb_offset")

    with DatabaseManager() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for platform in platforms:
            if platform in accounts and publisher_accounts.lookup(connection, platform, accounts[platform]) is None:
                return _error("Conta selecionada não encontrada.", 400, "invalid_account")
        clip = connection.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if clip is None:
            return _error("Clipe não encontrado.", 404, "clip_not_found")
        if _clip_video_path(clip) is None:
            return _error("O clipe não possui arquivo de vídeo disponível.", 400, "missing_video")
        base_tags = json.loads(clip["hashtags_json"]) if clip["hashtags_json"] else []
        created_ids: list[int] = []
        for platform in dict.fromkeys(platforms):
            fields = overrides.get(platform) if isinstance(overrides.get(platform), dict) else {}
            title = str(fields.get("title", payload.get("title", clip["title"] or "")))
            description = str(
                fields.get("caption", payload.get("caption", clip["description"] or ""))
            )
            tags = fields.get("hashtags", payload.get("hashtags", base_tags))
            if not isinstance(tags, list):
                return _error("hashtags deve ser uma lista.", 400, "invalid_hashtags")
            metadata = PublisherRegistry.get_publisher(platform).format_metadata(
                title, description, [str(tag) for tag in tags], payload.get("cover_image")
            )
            stored_caption = {
                "youtube": metadata["description"],
                "instagram": metadata["caption"],
            }.get(platform, "")
            cursor = connection.execute(
                """INSERT INTO publications
                       (clip_id, platform, account_id, title, caption, hashtags, privacy, scheduled_at, status, thumb_offset)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    clip_id,
                    platform,
                    accounts.get(platform),
                    metadata["title"],
                    stored_caption,
                    json.dumps(metadata["hashtags"]),
                    privacy,
                    scheduled_at,
                    "scheduled" if scheduled_at else "draft",
                    thumb_offset if platform == "instagram" else None,
                ),
            )
            created_ids.append(int(cursor.lastrowid))
        rows = [_publication_row(connection, item) for item in created_ids]
    return _ok({"publications": [_serialize_publication(row) for row in rows]}, 201)


def _run_publication(publication_id: int) -> dict | None:
    """Publica uma linha do banco e grava o resultado. Retorna None se não existir."""
    with DatabaseManager() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM publications WHERE id = ?", (publication_id,)
        ).fetchone()
        if row is None:
            return None
        claimed = connection.execute(
            "UPDATE publications SET status = 'publishing', error_message = NULL "
            "WHERE id = ? AND status != 'publishing'",
            (publication_id,),
        ).rowcount
        if not claimed:
            raise RuntimeError("busy")
        clip = connection.execute("SELECT * FROM clips WHERE id = ?", (row["clip_id"],)).fetchone()
        account = (publisher_accounts.lookup(connection, row["platform"], row["account_id"])
                   if row["account_id"] else None)

    video_path = _clip_video_path(clip) if clip is not None else None
    try:
        if account is None:
            success, url, message = False, None, "Selecione uma conta válida para publicar."
        elif video_path is None:
            success, url, message = False, None, "O vídeo do clipe não está mais disponível."
        else:
            with DatabaseManager() as connection:
                publisher, credentials = publisher_accounts.account_publisher(connection, account)
            tags = json.loads(row["hashtags"]) if row["hashtags"] else []
            metadata = {
                "title": row["title"],
                "description": row["caption"] or "",
                "caption": row["caption"] if row["platform"] == "instagram" else row["title"],
                "hashtags": tags,
                "thumb_offset": row["thumb_offset"],
            }
            result = publisher.publish_clip(
                video_path, metadata, credentials, row["privacy"], None
            )
            success, url, message = result.success, result.published_url, result.message
    except Exception as exc:  # falha de rede/SDK não pode deixar o registro em "publishing"
        success, url, message = False, None, f"Erro inesperado: {exc}"

    with DatabaseManager() as connection:
        if success:
            connection.execute(
                "UPDATE publications SET status = 'published', external_url = ?, "
                "published_at = ?, error_message = NULL WHERE id = ?",
                (url, _now(), publication_id),
            )
            connection.execute(
                "UPDATE clips SET status = 'published' WHERE id = ?", (row["clip_id"],)
            )
        else:
            connection.execute(
                "UPDATE publications SET status = 'failed', error_message = ? WHERE id = ?",
                (message, publication_id),
            )
        return _serialize_publication(_publication_row(connection, publication_id))


@publications_bp.post("/api/publications/<int:publication_id>/publish-now")
def publish_now(publication_id: int) -> tuple[Response, int]:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("account_id"), str):
        return _error("Selecione uma conta neste navegador.", 400, "account_required")
    with DatabaseManager() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT account_id, platform, status FROM publications WHERE id = ?", (publication_id,)
        ).fetchone()
        if row is None:
            return _error("Publicação não encontrada.", 404, "publication_not_found")
        if row["account_id"] is None and row["status"] in ("draft", "failed"):
            if publisher_accounts.lookup(connection, row["platform"], payload["account_id"]) is None:
                return _error("Conta selecionada não encontrada.", 404, "account_not_found")
            connection.execute("UPDATE publications SET account_id = ? WHERE id = ?",
                               (payload["account_id"], publication_id))
        elif row["account_id"] != payload["account_id"]:
            return _error("A publicação pertence a outra conta.", 409, "account_mismatch")
    try:
        publication = _run_publication(publication_id)
    except RuntimeError:
        return _error("Esta publicação já está em andamento.", 409, "already_publishing")
    if publication is None:
        return _error("Publicação não encontrada.", 404, "publication_not_found")
    return _ok({"publication": publication})


@publications_bp.get("/api/publications/<int:publication_id>/manual-package")
def manual_package(publication_id: int) -> Response | tuple[Response, int]:
    with DatabaseManager() as connection:
        row = connection.execute(
            """SELECT p.platform, p.caption, c.edited_video_path, c.file_path
               FROM publications p JOIN clips c ON c.id = p.clip_id WHERE p.id = ?""",
            (publication_id,),
        ).fetchone()
    if row is None:
        return _error("Publicação não encontrada.", 404, "publication_not_found")
    if row["platform"] != "instagram":
        return _error("Pacote disponível apenas para Instagram.", 400, "invalid_platform")
    video_path = _clip_video_path(row)
    if video_path is None:
        return _error("O vídeo do clipe não está disponível.", 404, "missing_video")
    package = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024, mode="w+b")
    try:
        with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(video_path, "reel" + video_path.suffix.lower())
            archive.writestr("legenda.txt", row["caption"] or "")
        package.seek(0)
        response = send_file(package, mimetype="application/zip", as_attachment=True,
                             download_name=f"instagram_reel_{publication_id}.zip")
        response.call_on_close(package.close)
        return response
    except (OSError, zipfile.BadZipFile):
        package.close()
        return _error("Não foi possível preparar o pacote manual.", 500, "storage_error")


@publications_bp.post("/api/publications/<int:publication_id>/open-folder")
def open_folder(publication_id: int) -> tuple[Response, int]:
    with DatabaseManager() as connection:
        row = connection.execute(
            """SELECT c.edited_video_path, c.file_path FROM publications AS p
               JOIN clips AS c ON c.id = p.clip_id WHERE p.id = ?""",
            (publication_id,),
        ).fetchone()
    if row is None:
        return _error("Publicação não encontrada.", 404, "publication_not_found")
    video_path = _clip_video_path(row)
    if video_path is None:
        return _error("O arquivo de vídeo não existe.", 404, "missing_video")
    if not hasattr(os, "startfile"):
        return _error("Abrir pasta só é suportado no Windows.", 501, "unsupported_os")
    try:
        os.startfile(str(video_path.parent))
    except OSError:
        return _error("Não foi possível abrir a pasta.", 500, "open_failed")
    return _ok({"folder": str(video_path.parent), "video": video_path.name})


@publications_bp.post("/api/publications/adapt")
def adapt_copy() -> tuple[Response, int]:
    """Gera título, legenda e hashtags por plataforma a partir dos metadados do clipe."""
    payload = request.get_json(silent=True)
    clip_id = payload.get("clip_id") if isinstance(payload, dict) else None
    platform = payload.get("platform") if isinstance(payload, dict) else None
    if not isinstance(clip_id, int) or platform not in PLATFORMS:
        return _error("clip_id ou plataforma inválidos.", 400, "invalid_payload")
    with DatabaseManager() as connection:
        clip = connection.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    if clip is None:
        return _error("Clipe não encontrado.", 404, "clip_not_found")
    tags = json.loads(clip["hashtags_json"]) if clip["hashtags_json"] else []
    summary = (clip["ai_summary"] or clip["description"] or "").strip()
    title = (clip["title"] or "Clipe").strip()
    if platform == "instagram":
        description = f"{summary}\n\nSalve e compartilhe com quem joga com você." if summary else ""
    elif platform == "youtube":
        description = summary
    else:
        description = ""
    tags = tags or ["gaming", "gameplay"]
    metadata = PublisherRegistry.get_publisher(platform).format_metadata(title, description, tags)
    return _ok({"platform": platform, **metadata})


def dispatch_due_publications() -> int:
    """Publica itens agendados cujo horário já passou; retorna quantos foram enviados."""
    with DatabaseManager() as connection:
        due = [
            int(row["id"])
            for row in connection.execute(
                "SELECT id FROM publications WHERE status = 'scheduled' AND scheduled_at <= ?",
                (datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),),
            ).fetchall()
        ]
    sent = 0
    for publication_id in due:
        try:
            if _run_publication(publication_id) is not None:
                sent += 1
        except RuntimeError:
            continue
    return sent


def start_scheduler(interval_seconds: int = 30) -> threading.Thread:
    """Inicia a thread local que dispara agendamentos vencidos."""

    def loop() -> None:
        while True:
            try:
                dispatch_due_publications()
            except sqlite3.Error:
                pass
            time.sleep(interval_seconds)

    thread = threading.Thread(target=loop, name="publication-scheduler", daemon=True)
    thread.start()
    return thread
