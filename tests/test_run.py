"""Testes da inicialização do servidor local."""

import builtins
import os
import runpy
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


RUN_PATH = Path(__file__).resolve().parent.parent / "run.py"


class ServerStartupTests(unittest.TestCase):
    def test_runs_http_without_importing_cryptography(self):
        app_module = types.ModuleType("app")
        app_module.create_app = Mock()
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name == "cryptography" or name.startswith("cryptography."):
                raise AssertionError("A inicialização não deve importar cryptography.")
            return original_import(name, *args, **kwargs)

        with patch.dict("sys.modules", {"app": app_module}), patch("builtins.__import__", guarded_import):
            runpy.run_path(str(RUN_PATH), run_name="__main__")

        app_module.create_app.return_value.run.assert_called_once_with(
            host="0.0.0.0", port=5000, debug=True, threaded=True, use_reloader=False
        )

    def test_frozen_uses_external_env_and_starts_without_debug_or_reloader(self):
        app_module = types.ModuleType("app")
        app_module.create_app = Mock()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable_dir = root / "installed"
            executable_dir.mkdir()
            (executable_dir / ".env").write_text("TEST=1", encoding="utf-8")
            resource_dir = root / "resources"
            resource_dir.mkdir()
            with patch.dict("sys.modules", {"app": app_module}), \
                    patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(resource_dir), create=True), \
                    patch.object(sys, "executable", str(executable_dir / "CubeCortexV2.exe")), \
                    patch.object(sys, "argv", ["CubeCortexV2.exe"]), \
                    patch.dict(os.environ, {"CUBE_CORTEX_NO_BROWSER": "1"}), \
                    patch("dotenv.load_dotenv") as load_env, \
                    patch("werkzeug.serving.make_server") as make_server, \
                    patch("threading.Thread") as thread:
                runpy.run_path(str(RUN_PATH), run_name="__main__")

            load_env.assert_called_once_with(executable_dir / ".env")
            make_server.assert_called_once_with("0.0.0.0", 5000, app_module.create_app.return_value, threaded=True)
            make_server.return_value.serve_forever.assert_called_once()
            self.assertFalse(app_module.create_app.return_value.debug)
            thread.assert_not_called()

    def test_frozen_falls_back_to_bundled_env_and_opens_browser(self):
        app_module = types.ModuleType("app")
        app_module.create_app = Mock()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict("sys.modules", {"app": app_module}), \
                    patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(root / "resources"), create=True), \
                    patch.object(sys, "executable", str(root / "CubeCortexV2.exe")), \
                    patch.object(sys, "argv", ["CubeCortexV2.exe"]), \
                    patch.dict(os.environ, {"CUBE_CORTEX_NO_BROWSER": ""}), \
                    patch("dotenv.load_dotenv") as load_env, \
                    patch("werkzeug.serving.make_server"), \
                    patch("threading.Thread") as thread:
                namespace = runpy.run_path(str(RUN_PATH), run_name="__main__")
            load_env.assert_called_once_with(root / "resources" / ".env")
            thread.assert_called_once_with(target=namespace["_open_browser_when_ready"], daemon=True)
            thread.return_value.start.assert_called_once()

        browser_module = namespace["_open_browser_when_ready"].__globals__["webbrowser"]
        with patch("socket.create_connection") as connect, patch.object(browser_module, "open", return_value=True) as browser:
            namespace["_open_browser_when_ready"]()
        connect.assert_called_once_with(("127.0.0.1", 5000), timeout=0.5)
        browser.assert_called_once_with("http://127.0.0.1:5000")

    def test_frozen_config_keeps_storage_next_to_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable_dir = root / "installed"
            resource_dir = root / "resources"
            executable_dir.mkdir()
            resource_dir.mkdir()
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(resource_dir), create=True), \
                    patch.object(sys, "executable", str(executable_dir / "CubeCortexV2.exe")):
                config = runpy.run_path(str(RUN_PATH.parent / "config.py"))
            self.assertEqual(config["STORAGE_DIR"], executable_dir / "storage")
            self.assertTrue((executable_dir / "storage" / "clips_raw").is_dir())
            self.assertFalse((resource_dir / "storage").exists())

    def test_frozen_app_serves_templates_and_static_from_resource_root(self):
        import app

        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "_MEIPASS", str(RUN_PATH.parent), create=True), \
                patch.object(app, "init_db"), patch.object(app, "start_scheduler"):
            client = app.create_app().test_client()
            self.assertEqual(client.get("/").status_code, 200)
            self.assertIn("Apoio ao desenvolvimento", client.get("/terms").get_data(as_text=True))
            self.assertEqual(client.get("/static/js/license_ui.js").status_code, 200)

    def test_frozen_yt_dlp_dispatches_without_starting_server(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "argv", ["CubeCortexV2.exe", "--cube-yt-dlp", "--version"]), \
                patch("yt_dlp.main") as main, \
                self.assertRaises(SystemExit) as exit_error:
            runpy.run_path(str(RUN_PATH), run_name="__main__")
        main.assert_called_once_with(["--version"])
        self.assertEqual(exit_error.exception.code, 0)

    def test_frozen_chat_dispatches_without_starting_server(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "argv", ["CubeCortexV2.exe", "--cube-youtube-chat", "abcdefghijk"]), \
                patch.object(sys, "stdout") as stdout, \
                patch("app.services.youtube_chat_stream.main", return_value=2) as main, \
                self.assertRaises(SystemExit) as exit_error:
            runpy.run_path(str(RUN_PATH), run_name="__main__")
        main.assert_called_once_with("abcdefghijk")
        stdout.reconfigure.assert_called_once_with(line_buffering=True)
        self.assertEqual(exit_error.exception.code, 2)
