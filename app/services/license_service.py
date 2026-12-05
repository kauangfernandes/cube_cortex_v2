"""Licenças locais verificadas contra os tokens do serviço de licenciamento."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from config import BASE_DIR, STORAGE_DIR

load_dotenv(BASE_DIR / ".env")
logger = logging.getLogger(__name__)
LICENSE_PATH = STORAGE_DIR / "license.json"
FEATURES = frozenset({"publisher", "editor", "chat_analysis"})
_revalidation_lock = threading.Lock()
_storage_lock = threading.RLock()
_last_revalidation = 0.0
_revalidation_running = False
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r"\.[A-Za-z]{2,63}"
)


class LicenseError(Exception):
    """Falha de configuração, comunicação ou validação de licença."""


class InvalidPayerEmail(LicenseError):
    """E-mail informado para o checkout é inválido."""


def hardware_id() -> str:
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                machine_id = winreg.QueryValueEx(key, "MachineGuid")[0]
        except OSError as exc:
            raise LicenseError("Não foi possível identificar esta máquina no Registro do Windows.") from exc
    else:
        try:
            machine_id = Path("/etc/machine-id").read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise LicenseError("Não foi possível identificar esta máquina.") from exc
    if not isinstance(machine_id, str) or not machine_id.strip():
        raise LicenseError("O identificador da máquina está vazio.")
    return hashlib.sha256(machine_id.strip().lower().encode("utf-8")).hexdigest()


def _decode(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def _validated_payload(token: str, current_hardware_id: str) -> dict:
    secret = os.getenv("LICENSE_SIGNING_SECRET", "").strip()
    if not secret:
        raise LicenseError("Configure LICENSE_SIGNING_SECRET no arquivo .env local.")
    if secret.startswith("-----BEGIN"):
        raise LicenseError("O cliente exige um segredo HMAC, não uma chave PEM.")
    if not isinstance(token, str):
        raise LicenseError("Token de licença inválido.")
    try:
        payload_part, signature_part = token.split(".")
        expected = hmac.new(secret.encode("utf-8"), payload_part.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _decode(signature_part)):
            raise LicenseError("Assinatura da licença inválida.")
        payload = json.loads(_decode(payload_part).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, AttributeError) as exc:
        raise LicenseError("Token de licença inválido.") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("hardware_id") != current_hardware_id
        or payload.get("tier") != "pro"
        or not isinstance(payload.get("license_key"), str)
        or not payload["license_key"]
        or not isinstance(payload.get("features"), list)
        or not all(isinstance(item, str) for item in payload["features"])
    ):
        raise LicenseError("Dados da licença inválidos ou vinculados a outra máquina.")
    return payload


def _read_license(current_hardware_id: str) -> dict | None:
    try:
        record = json.loads(LICENSE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("Não foi possível ler a licença local: %s", exc)
        return None
    try:
        if not isinstance(record, dict) or record.get("status") != "active":
            raise LicenseError("Licença local inativa.")
        payload = _validated_payload(record.get("token"), current_hardware_id)
        return payload
    except LicenseError as exc:
        logger.warning("Licença local recusada: %s", exc)
        return None


def _post(path: str, body: dict) -> dict:
    url = os.getenv("LICENSE_API_URL", "https://cube-cortex-license.vercel.app").rstrip("/")
    try:
        response = requests.post(url + path, json=body, timeout=8)
    except requests.RequestException as exc:
        raise LicenseError("Serviço de licença indisponível. Verifique sua conexão e tente novamente.") from exc
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        try:
            error_result = response.json()
        except ValueError:
            error_result = None
        if isinstance(error_result, dict) and isinstance(error_result.get("error"), str) and error_result["error"].strip():
            raise LicenseError(error_result["error"]) from exc
        raise LicenseError(f"Serviço de licença retornou erro HTTP {response.status_code}.") from exc
    try:
        result = response.json()
    except ValueError as exc:
        raise LicenseError("Resposta inválida do serviço de licença.") from exc
    if not isinstance(result, dict):
        raise LicenseError("Resposta inválida do serviço de licença.")
    return result


def _save_response(result: dict, current_hardware_id: str, requested_key: str | None = None) -> None:
    payload = _validated_payload(result.get("signed_token"), current_hardware_id)
    if result.get("hardware_id") != current_hardware_id or result.get("license_key") != payload["license_key"]:
        raise LicenseError("Resposta de licença inconsistente.")
    if requested_key and not hmac.compare_digest(requested_key.upper().encode("utf-8"), payload["license_key"].upper().encode("utf-8")):
        raise LicenseError("A chave informada não corresponde à licença desta máquina.")
    record = {
        "license_key": payload["license_key"],
        "hardware_id": current_hardware_id,
        "status": "active",
        "features": payload["features"],
        "token": result["signed_token"],
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        LICENSE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = LICENSE_PATH.with_suffix(".tmp")
        with _storage_lock:
            temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            temporary.replace(LICENSE_PATH)
    except OSError as exc:
        raise LicenseError("Não foi possível salvar a licença local.") from exc


def get_license_status() -> dict:
    current_hardware_id = hardware_id()
    payload = _read_license(current_hardware_id)
    if not payload:
        return {"plan": "free", "hardware_id": current_hardware_id, "features": [], "license_key": None}
    key = payload["license_key"]
    return {
        "plan": "pro",
        "hardware_id": current_hardware_id,
        "features": sorted(FEATURES.intersection(payload["features"])),
        "license_key": "****-" + key[-4:],
    }


def has_feature(feature_name: str) -> bool:
    return feature_name in get_license_status()["features"]


def _valid_payer_email(value: str) -> bool:
    local, separator, domain = value.partition("@")
    return bool(
        separator and len(value) <= 254 and len(local) <= 64
        and not local.startswith(".") and not local.endswith(".") and ".." not in local
        and _EMAIL_RE.fullmatch(value)
        and domain.rsplit(".", 1)[-1].lower() not in {"local", "localhost", "invalid"}
    )


def start_pix_checkout(payer_email: str | None = None) -> dict:
    secret = os.getenv("LICENSE_SIGNING_SECRET", "").strip()
    if not secret or secret.startswith("-----BEGIN"):
        raise LicenseError("Configure o segredo HMAC LICENSE_SIGNING_SECRET no arquivo .env antes de gerar o Pix.")
    supplied_email = payer_email.strip() if payer_email else ""
    email = supplied_email or os.getenv("LICENSE_PAYER_EMAIL", "").strip() or "pagador@cubecortex.app"
    if not _valid_payer_email(email):
        if supplied_email:
            raise InvalidPayerEmail("Informe um e-mail válido para o Pix.")
        raise LicenseError("Configure um e-mail válido em LICENSE_PAYER_EMAIL no arquivo .env.")
    current_hardware_id = hardware_id()
    result = _post("/api/checkout/pix", {
        "hardware_id": current_hardware_id,
        "payer_email": email,
        # Older license API deployments read "email" instead.
        "email": email,
    })
    if result.get("licensed") is True:
        _save_response(result, current_hardware_id)
        return {"status": "active", **get_license_status()}
    if (result.get("status") != "pending"
            or not all(isinstance(result.get(field), str) and result[field] for field in ("payment_id", "qr_code", "qr_code_base64"))
            or not isinstance(result.get("amount"), (int, float))):
        raise LicenseError("Resposta Pix incompleta do serviço de licença.")
    return {field: result[field] for field in ("payment_id", "qr_code", "qr_code_base64", "amount", "status")}


def verify_payment_or_key(license_key: str | None = None, payment_id: str | None = None) -> dict:
    current_hardware_id = hardware_id()
    body = {"hardware_id": current_hardware_id}
    if license_key:
        body["license_key"] = license_key.strip()
    if payment_id:
        body["payment_id"] = payment_id
    result = _post("/api/license/verify", body)
    if result.get("licensed") is True:
        _save_response(result, current_hardware_id, license_key.strip() if license_key else None)
        return {"status": "active", **get_license_status()}
    if result.get("licensed") is not False:
        raise LicenseError("Resposta de verificação inválida.")
    if license_key:
        raise LicenseError("Chave não encontrada para esta máquina.")
    return {"status": "pending", **get_license_status()}


def revalidate_in_background() -> None:
    global _last_revalidation, _revalidation_running
    with _revalidation_lock:
        if _revalidation_running or (_last_revalidation and time.monotonic() - _last_revalidation < 21600):
            return
        _revalidation_running = True
        _last_revalidation = time.monotonic()

    def run() -> None:
        global _revalidation_running
        try:
            current_hardware_id = hardware_id()
            with _storage_lock:
                payload = _read_license(current_hardware_id)
                previous_record = LICENSE_PATH.read_bytes() if payload else None
            if not payload:
                return
            result = _post("/api/license/verify", {"hardware_id": current_hardware_id})
            if result.get("licensed") is True:
                _save_response(result, current_hardware_id, payload["license_key"])
            elif result.get("licensed") is False:
                # Do not revoke a newly activated license from a concurrent request.
                with _storage_lock:
                    if LICENSE_PATH.exists() and LICENSE_PATH.read_bytes() == previous_record:
                        LICENSE_PATH.unlink(missing_ok=True)
                        logger.warning("Licença local revogada pelo serviço.")
            else:
                raise LicenseError("Resposta de verificação inválida.")
        except (LicenseError, OSError) as exc:
            logger.warning("Revalidação de licença indisponível: %s", exc)
        finally:
            with _revalidation_lock:
                _revalidation_running = False

    threading.Thread(target=run, name="license-revalidation", daemon=True).start()
