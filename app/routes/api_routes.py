"""Rotas compatíveis de publicação direta para a integração Instagram."""

from flask import Blueprint, Response, jsonify, request

from app.publishers import PublisherRegistry
from app.routes.publish_routes import publish_clip_payload

api_bp = Blueprint("publishing_api", __name__)


@api_bp.get("/api/publicar/status")
def instagram_publish_status() -> tuple[Response, int]:
    """Informa se as credenciais do Instagram estão configuradas no .env."""
    valid, message = PublisherRegistry.get_publisher(
        "instagram"
    ).validate_credentials({})
    return jsonify(
        {
            "status": "ok",
            "data": {
                "instagram": {
                    "platform": "instagram",
                    "configured": valid,
                    "message": message,
                }
            },
        }
    ), 200


@api_bp.post("/api/publicar/<int:corte_id>")
def publish_instagram_clip(corte_id: int) -> tuple[Response, int]:
    """Publica um clipe como Reel usando o token configurado no .env."""
    return publish_clip_payload(
        corte_id,
        request.get_json(silent=True),
        default_platform="instagram",
    )
