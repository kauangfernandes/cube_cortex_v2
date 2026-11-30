"""Rotas principais e endpoint de estado da aplicação."""

from flask import Response, jsonify, render_template

from app.database import DatabaseManager
from app.routes import main_bp


@main_bp.get("/")
def index() -> str:
    """Renderiza a página temporária de inicialização."""
    return render_template("index.html")


@main_bp.get("/api/health")
def health() -> tuple[Response, int]:
    """Retorna o estado do serviço e as configurações persistidas."""
    with DatabaseManager() as connection:
        settings = connection.execute(
            "SELECT key, value FROM app_settings ORDER BY key"
        ).fetchall()

    return jsonify(
        {
            "status": "ok",
            "settings": {row["key"]: row["value"] for row in settings},
        }
    ), 200
