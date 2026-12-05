"""Inicialização da aplicação Flask."""

from pathlib import Path
import sys

from flask import Flask, Response, jsonify, request

from app.database import init_db
from app.routes.clips_routes import clips_bp
from app.routes import main_bp
from app.routes.api_routes import api_bp
from app.routes.publications import publications_bp, start_scheduler
from app.routes.publish_routes import publish_bp
from app.routes.services_routes import services_bp
from app.routes.studio_routes import studio_bp
from app.routes.license_routes import license_bp
from app.services import license_service


_PRO_ENDPOINTS = {
    "clips.editor_frames": "editor",
    "clips.save_gameplay_layout": "editor",
    "clips.compose_gameplay": "editor",
    "clips.gameplay_preview": "editor",
    "clips.render_composition": "editor",
    "clips.auto_edit_clip": "editor",
    "clips.save_edited_clip": "editor",
    "services.toggle_auto_editor": "editor",
    "services.toggle_chat_analyzer": "chat_analysis",
    "studio.live_watch_chat_stream": "chat_analysis",
}


def create_app() -> Flask:
    """Cria e configura a aplicação Flask."""
    if getattr(sys, "frozen", False):
        app = Flask(__name__, root_path=str(Path(getattr(sys, "_MEIPASS")) / "app"))
    else:
        app = Flask(__name__)
    app.register_blueprint(main_bp)
    app.register_blueprint(studio_bp)
    app.register_blueprint(services_bp)
    app.register_blueprint(clips_bp)
    app.register_blueprint(publish_bp)
    app.register_blueprint(publications_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(license_bp)

    @app.before_request
    def require_pro():
        feature = _PRO_ENDPOINTS.get(request.endpoint)
        if request.blueprint in {"publish", "publications", "publishing_api"}:
            feature = "publisher"
        if request.path.startswith("/static/vendor/openreel/"):
            feature = "editor"
        if feature:
            try:
                if not license_service.has_feature(feature):
                    return jsonify({"error": "pro_required", "feature": feature}), 402
            except license_service.LicenseError as exc:
                app.logger.warning("Licenciamento indisponível: %s", exc)
                return jsonify({"error": "license_unavailable"}), 503
        return None

    @app.after_request
    def openreel_headers(response: Response) -> Response:
        if request.path.startswith("/static/vendor/openreel/"):
            response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
            response.headers["Cross-Origin-Embedder-Policy"] = "credentialless"
        return response

    init_db()
    start_scheduler()
    return app
