"""Contas de publicação e migração de tokens locais."""

import json
import logging
import sqlite3
import uuid
from pathlib import Path

from app.publishers import PublisherRegistry

PLATFORMS = ("youtube", "tiktok", "instagram")


def credentials_directory(connection: sqlite3.Connection) -> Path:
    filename = connection.execute("PRAGMA database_list").fetchone()[2]
    if not filename:
        raise ValueError("O armazenamento de contas requer um banco em arquivo.")
    return Path(filename).resolve().parent / "credentials"


def token_path(connection: sqlite3.Connection, row: sqlite3.Row) -> Path:
    filename = row["token_file"]
    if not isinstance(filename, str) or Path(filename).name != filename:
        raise ValueError("Caminho de token inválido.")
    return credentials_directory(connection) / filename


def lookup(connection: sqlite3.Connection, platform: str, account_id: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM publisher_accounts WHERE platform = ? AND account_id = ?",
        (platform, account_id),
    ).fetchone()


def create_account(connection: sqlite3.Connection, platform: str, token: dict,
                   display_name: str | None, handle: str | None, *, legacy: bool = False) -> str:
    if platform not in PLATFORMS or not isinstance(token, dict) or (not legacy and not token):
        raise ValueError("Plataforma ou token inválido.")
    if not legacy and platform == "instagram" and not all(
        isinstance(token.get(key), str) and token[key].strip() for key in ("access_token", "ig_user_id")
    ):
        raise ValueError("Informe o token e o IG User ID da conta.")
    if not legacy and platform == "youtube" and (
        not isinstance(token.get("refresh_token"), str) or not token["refresh_token"].strip()
    ):
        raise ValueError("Informe um token OAuth do YouTube com refresh_token.")
    if not legacy and platform == "tiktok" and (
        not isinstance(token.get("access_token"), str) or not token["access_token"].strip()
    ):
        raise ValueError("Informe um token OAuth do TikTok com access_token.")
    account_id = uuid.uuid4().hex
    directory = credentials_directory(connection)
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{platform}_{account_id}.json"
    path = directory / filename
    created = False
    try:
        with path.open("x", encoding="utf-8") as file:
            created = True
            json.dump(token, file)
        connection.execute(
            """INSERT INTO publisher_accounts (account_id, platform, display_name, handle, token_file)
               VALUES (?, ?, ?, ?, ?)""",
            (account_id, platform, display_name, handle, filename),
        )
    except (OSError, sqlite3.Error, TypeError, ValueError):
        if created:
            path.unlink(missing_ok=True)
        raise
    return account_id


def migrate_legacy(connection: sqlite3.Connection) -> None:
    directory = credentials_directory(connection)
    for platform in PLATFORMS:
        marker_key = f"publisher_accounts_migrated_{platform}"
        if connection.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker_key,)).fetchone():
            continue
        source = directory / f"{platform}_token.json"
        if not source.is_file():
            continue
        try:
            token = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logging.getLogger(__name__).exception("Não foi possível migrar o token legado de %s.", platform)
            continue
        if not isinstance(token, dict):
            logging.getLogger(__name__).warning("O token legado de %s não é um objeto JSON.", platform)
            continue
        row = connection.execute(
            "SELECT account_name, handle FROM social_accounts WHERE platform = ?", (platform,)
        ).fetchone()
        account_id = create_account(connection, platform, token,
                                    row["account_name"] if row else None, row["handle"] if row else None,
                                    legacy=True)
        connection.execute(
            "UPDATE publications SET account_id = ? WHERE platform = ? AND status = 'scheduled' AND account_id IS NULL",
            (account_id, platform),
        )
        connection.execute("INSERT INTO app_settings (key, value) VALUES (?, '1')", (marker_key,))


def account_publisher(connection: sqlite3.Connection, row: sqlite3.Row):
    publisher = PublisherRegistry.get_publisher(row["platform"])
    path = token_path(connection, row)
    if not path.is_file():
        raise ValueError("O token da conta selecionada não está disponível.")
    if row["platform"] == "instagram":
        credentials = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(credentials, dict) or not all(
            isinstance(credentials.get(key), str) and credentials[key].strip()
            for key in ("access_token", "ig_user_id")
        ):
            raise ValueError("As credenciais da conta do Instagram estão incompletas.")
    else:
        publisher.token_path = path
        credentials = {}
    return publisher, credentials


def register_existing_token(connection: sqlite3.Connection, platform: str, path: Path,
                            display_name: str | None, handle: str | None) -> str:
    token = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(token, dict):
        raise ValueError("O token da conta não é um objeto JSON.")
    for row in connection.execute("SELECT * FROM publisher_accounts WHERE platform = ?", (platform,)):
        existing = token_path(connection, row)
        if existing.is_file() and json.loads(existing.read_text(encoding="utf-8")) == token:
            return row["account_id"]
    return create_account(connection, platform, token, display_name, handle)
