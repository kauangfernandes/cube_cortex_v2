"""Cabeçalhos do build local do OpenReel."""

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from app import create_app


class EditorHeaderTests(unittest.TestCase):
    def test_isolation_headers_are_limited_to_openreel(self):
        with tempfile.TemporaryDirectory() as root, patch("app.init_db"), patch("app.start_scheduler"), \
                patch("app.services.license_service.has_feature", return_value=True):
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
