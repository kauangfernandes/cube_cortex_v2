"""Cabeçalhos do build local do OpenReel."""

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from app import create_app


class EditorHeaderTests(unittest.TestCase):
    def test_local_feature_routes_reach_their_handlers(self):
        with patch("app.init_db"), patch("app.start_scheduler"):
            app = create_app()
            routes = (
                ("GET", "/api/editor/frames/1", "clips.editor_frames"),
                ("POST", "/api/clips/1/auto-edit", "clips.auto_edit_clip"),
                ("POST", "/api/auto-editor/toggle", "services.toggle_auto_editor"),
                ("POST", "/api/chat-analyzer/toggle", "services.toggle_chat_analyzer"),
                ("GET", "/api/studio/live-watch/chat/stream", "studio.live_watch_chat_stream"),
                ("GET", "/api/connections", "publish.list_connections"),
                ("POST", "/api/publications", "publications.create_publications"),
            )
            for _, _, endpoint in routes:
                self.assertIn(endpoint, app.view_functions)
                app.view_functions[endpoint] = lambda **_kwargs: ("", 204)

            client = app.test_client()
            for method, path, _ in routes:
                with self.subTest(path=path):
                    response = client.open(path, method=method)
                    self.assertEqual(response.status_code, 204)
                    response.close()

    def test_isolation_headers_are_limited_to_openreel(self):
        with tempfile.TemporaryDirectory() as root, patch("app.init_db"), patch("app.start_scheduler"):
            app = create_app()
            app.static_folder = root
            directory = Path(root) / "vendor" / "openreel"
            directory.mkdir(parents=True)
            (directory / "index.html").write_text("<html></html>", encoding="utf-8")
            client = app.test_client()
            response = client.get("/static/vendor/openreel/index.html")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers.get("Cross-Origin-Opener-Policy"), "same-origin")
            self.assertEqual(response.headers.get("Cross-Origin-Embedder-Policy"), "credentialless")
            response.close()
            path = "/static/vendor/openreel/missing.js"
            response = client.get(path)
            self.assertEqual(response.headers.get("Cross-Origin-Opener-Policy"), "same-origin")
            self.assertEqual(response.headers.get("Cross-Origin-Embedder-Policy"), "credentialless")
            response.close()
            response = client.get("/static/vendor/konva/konva.min.js")
            self.assertNotIn("Cross-Origin-Opener-Policy", response.headers)
            self.assertNotIn("Cross-Origin-Embedder-Policy", response.headers)
            response.close()
