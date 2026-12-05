"""Endpoints locais de licenciamento."""

from flask import Blueprint, current_app, jsonify, request

from app.services import license_service

license_bp = Blueprint("license", __name__)


@license_bp.get("/api/license/status")
def status():
    try:
        result = license_service.get_license_status()
        if result["plan"] == "pro":
            license_service.revalidate_in_background()
        return jsonify(result)
    except license_service.LicenseError as exc:
        current_app.logger.warning("Licenciamento: %s", exc)
        return jsonify({"error": str(exc)}), 503


@license_bp.post("/api/license/checkout")
def checkout():
    body = request.get_json(silent=True) if request.get_data(cache=True) else {}
    if not isinstance(body, dict):
        return jsonify({"error": "O corpo da requisição deve ser um objeto JSON."}), 400
    payer_email = body.get("payer_email")
    if payer_email is not None and not isinstance(payer_email, str):
        return jsonify({"error": "Informe um e-mail válido para o Pix."}), 400
    try:
        return jsonify(license_service.start_pix_checkout(payer_email))
    except license_service.InvalidPayerEmail as exc:
        return jsonify({"error": str(exc)}), 400
    except license_service.LicenseError as exc:
        current_app.logger.warning("Checkout: %s", exc)
        return jsonify({"error": str(exc)}), 502


@license_bp.post("/api/license/verify")
def verify():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Informe um objeto JSON."}), 400
    key = body.get("license_key")
    payment_id = body.get("payment_id")
    if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (key, payment_id)):
        return jsonify({"error": "Chave ou identificador de pagamento inválido."}), 400
    try:
        return jsonify(license_service.verify_payment_or_key(key, payment_id))
    except license_service.LicenseError as exc:
        current_app.logger.warning("Verificação de licença: %s", exc)
        return jsonify({"error": str(exc)}), 502
