"""Endpoints JSON para recursos, IA, chat e hashtags."""

import ipaddress
import sqlite3
from typing import Any
from urllib.parse import urlsplit

from flask import Blueprint, Response, jsonify, request

from app.database import DatabaseManager
from app.services.ai_manager import AIManager
from app.services.chat_analyzer import ChatAnalyzer
from app.services.hashtag_analyzer import HashtagAnalyzer
from app.services.resource_monitor import ResourceMonitor
from app.services.update_service import UpdateError, UpdateService
from app.services import license_service

services_bp = Blueprint("services", __name__)
_resource_monitor = ResourceMonitor()
_ai_manager = AIManager()
_chat_analyzer = ChatAnalyzer()
_hashtag_analyzer = HashtagAnalyzer()
_update_service = UpdateService()


def _error(message: str, status_code: int, code: str) -> tuple[Response, int]:
    """Retorna erros das rotas no formato JSON compartilhado."""
    return jsonify({"status": "error", "error": {"code": code, "message": message}}), status_code


def _get_setting(key: str, default: str) -> str:
    """Lê uma configuração persistida com valor padrão explícito."""
    with DatabaseManager() as connection:
        row = connection.execute(
            "SELECT value FROM app_settings WHERE key = ?", (key,)
        ).fetchone()
    return str(row["value"]) if row is not None and row["value"] is not None else default


def _save_settings(settings: dict[str, str]) -> None:
    """Atualiza múltiplas configurações na mesma transação."""
    with DatabaseManager() as connection:
        connection.executemany(
            """
            INSERT INTO app_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            settings.items(),
        )


@services_bp.get("/api/system/resources")
def get_resources() -> tuple[Response, int]:
    """Retorna métricas do processo e perfis ativo e automático."""
    try:
        configured_profile = _get_setting("performance_profile", "auto")
        auto_profile = _resource_monitor.detect_best_profile()
        active_profile = (
            auto_profile if configured_profile == "auto" else configured_profile
        )
        return jsonify(
            {
                "status": "ok",
                "data": {
                    "metrics": _resource_monitor.get_metrics(),
                    "performance_profile": configured_profile,
                    "active_profile": active_profile,
                    "suggested_auto_profile": auto_profile,
                    "profile_config": _resource_monitor.get_profile_config(active_profile),
                    "ai_enabled": _get_setting("ai_enabled", "0") == "1",
                    "auto_edit_on_capture": _get_setting("auto_edit_on_capture", "0") == "1" and license_service.has_feature("editor"),
                    "chat_analysis_enabled": _chat_analyzer.is_enabled(),
                    "instance_id": _update_service.instance_id,
                },
            }
        ), 200
    except Exception as exc:
        return _error(f"Não foi possível consultar os recursos: {exc}", 500, "resource_error")


def _update_request_is_local() -> bool:
    try:
        local_address = ipaddress.ip_address(request.remote_addr or "").is_loopback
    except ValueError:
        local_address = False
    hostname = urlsplit(request.host_url).hostname
    return local_address and hostname in {"localhost", "127.0.0.1", "::1"}


@services_bp.get("/api/system/updates")
def get_updates() -> tuple[Response, int]:
    result = _update_service.check_for_updates(force=request.args.get("force") == "1")
    result.pop("_has_upstream", None)
    if result.get("can_auto_update") and not _update_request_is_local():
        result["can_auto_update"] = False
        result["reason"] = "A atualização automática está disponível apenas no computador local."
    return jsonify({"status": "ok", "data": result}), 200


@services_bp.post("/api/system/updates/apply")
def apply_updates() -> tuple[Response, int]:
    if (
        not _update_request_is_local()
        or request.headers.get("Origin") != request.host_url.rstrip("/")
        or request.headers.get("X-Cube-Update") != "1"
    ):
        return _error("A atualização só pode ser iniciada pela interface local.", 403, "update_forbidden")
    try:
        result = _update_service.apply_update()
        _update_service.schedule_restart()
        return jsonify({"status": "ok", "data": result}), 200
    except UpdateError as exc:
        return _error(str(exc), 409, "update_error")


@services_bp.post("/api/system/profile")
def update_profile() -> tuple[Response, int]:
    """Atualiza perfil de execução e/ou modelo Whisper."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")

    updates: dict[str, str] = {}
    profile = payload.get("performance_profile")
    if profile is not None:
        if not isinstance(profile, str) or profile not in {
            "auto",
            "lite",
            "balanced",
            "ultra_gpu",
        }:
            return _error("performance_profile inválido.", 400, "invalid_profile")
        updates["performance_profile"] = profile

    whisper_model = payload.get("whisper_model")
    if whisper_model is not None:
        if not isinstance(whisper_model, str) or whisper_model not in {
            "tiny",
            "base",
            "small",
            "medium",
            "large-v3",
        }:
            return _error("whisper_model inválido.", 400, "invalid_model")
        updates["whisper_model"] = whisper_model

    if not updates:
        return _error(
            "Informe performance_profile e/ou whisper_model.",
            400,
            "invalid_request",
        )
    try:
        _save_settings(updates)
        if "performance_profile" in updates:
            from app.routes.studio_routes import _live_engine

            _live_engine.refresh_watch_limit()
        configured_profile = _get_setting("performance_profile", "auto")
        active_profile = (
            _resource_monitor.detect_best_profile()
            if configured_profile == "auto"
            else configured_profile
        )
        return jsonify(
            {
                "status": "ok",
                "data": {
                    "performance_profile": configured_profile,
                    "active_profile": active_profile,
                    "whisper_model": _get_setting("whisper_model", "base"),
                    "profile_config": _resource_monitor.get_profile_config(active_profile),
                },
            }
        ), 200
    except Exception as exc:
        return _error(f"Não foi possível atualizar o perfil: {exc}", 500, "profile_error")


@services_bp.post("/api/ai/toggle")
def toggle_ai() -> tuple[Response, int]:
    """Habilita/desabilita IA e libera o modelo ao desligar."""
    payload = request.get_json(silent=True)
    enabled = _boolean_field(payload, "enabled")
    if enabled is None:
        return _error("enabled deve ser true ou false.", 400, "invalid_request")
    try:
        from app.routes.studio_routes import _live_engine

        if not enabled:
            _live_engine.sync_ai_watching(False)
        result = _ai_manager.set_enabled(enabled)
        if enabled:
            _live_engine.sync_ai_watching(True)
        return jsonify({"status": "ok", "data": result}), 200
    except Exception as exc:
        return _error(f"Não foi possível alternar a IA: {exc}", 500, "ai_toggle_error")


@services_bp.post("/api/chat-analyzer/toggle")
def toggle_chat_analyzer() -> tuple[Response, int]:
    """Alterna a análise de chat, sem alterar o motor de cortes."""
    payload = request.get_json(silent=True)
    enabled = _boolean_field(payload, "enabled")
    if enabled is None:
        return _error("enabled deve ser true ou false.", 400, "invalid_request")
    try:
        from app.routes.studio_routes import _live_engine

        result = _chat_analyzer.set_enabled(enabled)
        _live_engine.sync_chat_watching(enabled)
        return jsonify({"status": "ok", "data": result}), 200
    except Exception as exc:
        return _error(
            f"Não foi possível alternar a análise de chat: {exc}",
            500,
            "chat_toggle_error",
        )


@services_bp.post("/api/auto-editor/toggle")
def toggle_auto_editor() -> tuple[Response, int]:
    payload = request.get_json(silent=True)
    enabled = _boolean_field(payload, "enabled")
    if enabled is None:
        return _error("enabled deve ser true ou false.", 400, "invalid_request")
    try:
        _save_settings({"auto_edit_on_capture": "1" if enabled else "0"})
        return jsonify({"status": "ok", "data": {"enabled": enabled}}), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível alternar a autoedição: {exc}", 500, "auto_edit_toggle_error")


@services_bp.post("/api/ferramentas/hashtags")
@services_bp.post("/api/hashtags/analyze")
def analyze_hashtags() -> tuple[Response, int]:
    """Gera tags contextuais a partir do título e palavras-chave."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    context_key = "ferramenta" if request.path == "/api/ferramentas/hashtags" else "tool_context"
    if any(not isinstance(payload.get(key), str) for key in (context_key, "platform", "title")):
        return _error(
            f"{context_key}, platform e title devem ser textos.",
            400,
            "invalid_request",
        )
    keywords = payload.get("keywords", "")
    if not isinstance(keywords, str):
        return _error("keywords deve ser um texto.", 400, "invalid_request")

    try:
        result = _hashtag_analyzer.analyze(
            tool_context=payload[context_key],
            platform=payload["platform"],
            title=payload["title"],
            transcript_or_tags=keywords,
        )
        return jsonify({"status": "ok", "data": result}), 200
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_parameters")
    except Exception as exc:
        return _error(f"Não foi possível analisar as hashtags: {exc}", 500, "hashtag_error")


def _boolean_field(payload: Any, key: str) -> bool | None:
    """Extrai booleanos JSON sem aceitar números ou strings como equivalentes."""
    if not isinstance(payload, dict):
        return None
    value = payload.get(key)
    return value if isinstance(value, bool) else None
