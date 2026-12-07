"""Gerenciamento de contas de publicação sem seleção global."""

import sqlite3

from flask import Blueprint, current_app, jsonify, request

from app.database import DatabaseManager
from app.services import publisher_accounts

publisher_accounts_bp = Blueprint("publisher_accounts", __name__)


@publisher_accounts_bp.get("/api/publishers/accounts")
def list_accounts():
    platform = request.args.get("platform")
    if platform and platform not in publisher_accounts.PLATFORMS:
        return jsonify({"status": "error", "error": {"code": "invalid_platform", "message": "Plataforma inválida."}}), 400
    with DatabaseManager() as connection:
        rows = connection.execute(
            "SELECT account_id, platform, display_name, handle FROM publisher_accounts "
            "WHERE (? IS NULL OR platform = ?) ORDER BY created_at, account_id",
            (platform, platform),
        ).fetchall()
    return jsonify({"status": "ok", "data": {"accounts": [dict(row) for row in rows]}}), 200


@publisher_accounts_bp.post("/api/publishers/accounts")
def add_account():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "error": {"code": "invalid_payload", "message": "Envie um objeto JSON."}}), 400
    platform, token = payload.get("platform"), payload.get("token")
    name, handle = payload.get("display_name"), payload.get("handle")
    if any(value is not None and (not isinstance(value, str) or len(value) > 120) for value in (name, handle)):
        return jsonify({"status": "error", "error": {"code": "invalid_payload", "message": "Nome ou handle inválido."}}), 400
    try:
        with DatabaseManager() as connection:
            account_id = publisher_accounts.create_account(connection, platform, token, name, handle)
        return jsonify({"status": "ok", "data": {"account_id": account_id, "platform": platform}}), 201
    except ValueError as exc:
        return jsonify({"status": "error", "error": {"code": "invalid_credentials", "message": str(exc)}}), 400
    except (OSError, sqlite3.Error):
        current_app.logger.exception("Falha ao salvar conta de publicação")
        return jsonify({"status": "error", "error": {"code": "storage_error", "message": "Não foi possível salvar a conta."}}), 500


@publisher_accounts_bp.delete("/api/publishers/accounts/<platform>/<account_id>")
def delete_account(platform: str, account_id: str):
    try:
        with DatabaseManager() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = publisher_accounts.lookup(connection, platform, account_id)
            if row is None:
                return jsonify({"status": "error", "error": {"code": "not_found", "message": "Conta não encontrada."}}), 404
            pending = connection.execute(
                "SELECT 1 FROM publications WHERE account_id = ? AND platform = ? "
                "AND status IN ('scheduled', 'publishing') LIMIT 1",
                (account_id, platform),
            ).fetchone()
            if pending:
                return jsonify({"status": "error", "error": {"code": "account_in_use", "message": "A conta possui publicações pendentes."}}), 409
            path = publisher_accounts.token_path(connection, row)
            connection.execute("DELETE FROM publisher_accounts WHERE account_id = ?", (account_id,))
        path.unlink(missing_ok=True)
        return jsonify({"status": "ok", "data": {"account_id": account_id}}), 200
    except (OSError, sqlite3.Error, ValueError):
        current_app.logger.exception("Falha ao desconectar conta de publicação")
        return jsonify({"status": "error", "error": {"code": "storage_error", "message": "Não foi possível desconectar a conta."}}), 500
