"""Ponto de entrada para executar o servidor local em HTTP na porta 5000."""

from app import create_app

app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True, threaded=True, use_reloader=False)
