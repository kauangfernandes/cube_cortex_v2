"""Ponto de entrada para executar o servidor local em HTTP na porta 5000."""

import logging
import os
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser


def _open_browser_when_ready() -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", 5000), timeout=0.5):
                if not webbrowser.open("http://127.0.0.1:5000"):
                    logging.warning("Não foi possível abrir o navegador padrão.")
                return
        except OSError:
            time.sleep(0.1)
    logging.warning("O servidor não ficou disponível para abrir o navegador.")


if __name__ == "__main__" and getattr(sys, "frozen", False):
    if sys.argv[1:2] == ["--cube-yt-dlp"]:
        from yt_dlp import main

        main(sys.argv[2:])
        sys.exit(0)
    if sys.argv[1:2] == ["--cube-youtube-chat"]:
        from app.services.youtube_chat_stream import main

        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(line_buffering=True)
        sys.exit(main(sys.argv[2]))

    from dotenv import load_dotenv

    executable_env = Path(sys.executable).resolve().parent / ".env"
    bundled_env = Path(getattr(sys, "_MEIPASS")) / ".env"
    load_dotenv(executable_env if executable_env.is_file() else bundled_env)

from app import create_app

app = create_app()


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        from werkzeug.serving import make_server

        app.debug = False
        server = make_server("0.0.0.0", 5000, app, threaded=True)
        if os.getenv("CUBE_CORTEX_NO_BROWSER", "").strip().lower() not in {"1", "true", "yes", "on"}:
            threading.Thread(target=_open_browser_when_ready, daemon=True).start()
        server.serve_forever()
    else:
        app.run(host="0.0.0.0", port=5000, debug=True, threaded=True, use_reloader=False)
