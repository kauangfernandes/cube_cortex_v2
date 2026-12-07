"""Inicialização da aplicação Flask."""

from flask import Flask, Response, request

from app.database import init_db
from app.routes.clips_routes import clips_bp
from app.routes import main_bp
from app.routes.api_routes import api_bp
from app.routes.publications import publications_bp, start_scheduler
from app.routes.publisher_accounts import publisher_accounts_bp
from app.routes.publish_routes import publish_bp
from app.routes.services_routes import services_bp
from app.routes.studio_routes import studio_bp


def create_app() -> Flask:
    """Cria e configura a aplicação Flask."""
    app = Flask(__name__)
    app.register_blueprint(main_bp)
    app.register_blueprint(studio_bp)
    app.register_blueprint(services_bp)
    app.register_blueprint(clips_bp)
    app.register_blueprint(publish_bp)
    app.register_blueprint(publications_bp)
    app.register_blueprint(publisher_accounts_bp)
    app.register_blueprint(api_bp)

    @app.after_request
    def openreel_headers(response: Response) -> Response:
        if request.path.startswith("/static/vendor/openreel/"):
            response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
            response.headers["Cross-Origin-Embedder-Policy"] = "credentialless"
        return response

    init_db()
    start_scheduler()
    return app
