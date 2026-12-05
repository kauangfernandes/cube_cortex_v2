"""Testes da inicialização do servidor local."""

import builtins
import runpy
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class ServerStartupTests(unittest.TestCase):
    def test_runs_http_without_importing_cryptography(self):
        app_module = types.ModuleType("app")
        app_module.create_app = Mock()
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name == "cryptography" or name.startswith("cryptography."):
                raise AssertionError("A inicialização não deve importar cryptography.")
            return original_import(name, *args, **kwargs)

        run_path = Path(__file__).resolve().parent.parent / "run.py"
        with patch.dict("sys.modules", {"app": app_module}), patch("builtins.__import__", guarded_import):
            runpy.run_path(str(run_path), run_name="__main__")

        app_module.create_app.return_value.run.assert_called_once_with(
            host="0.0.0.0", port=5000, debug=True, threaded=True, use_reloader=False
        )
