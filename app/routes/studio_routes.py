"""Endpoints JSON do estúdio para busca de mídia e cortes manuais."""

from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests
from flask import Blueprint, Response, current_app, jsonify, request, url_for

from app.database import DatabaseManager
from app.engines.live_engine import LiveEngine
from app.engines.gameplay_frame_composer import normalize_frame_areas
from app.engines.video_engine import VideoEngine
from app.providers import MediaContext, ProviderRegistry
from app.providers.instagram_provider import InstagramProvider
from app.providers.base_provider import is_placeholder_avatar
from app.providers.twitch_hls import TwitchHLSError, TwitchHLSOffline, TwitchHLSResolver, validate_twitch_hls_url
from app.services.ai_manager import AIManager
from app.services.clip_deletion import cleanup_clip_backups, restore_clip_files, stage_clip_files
from app.services.live_alerts import LiveAlerts
from app.services.gameplay_capture import channel_frame_areas, normalize_channel_layout
from app.services.live_watch_worker import resolve_stream
from app.routes.clips_routes import _clip_rows, _serialize_clip
from config import CLIPS_EDITED_DIR, CLIPS_RAW_DIR, THUMBS_DIR

studio_bp = Blueprint("studio", __name__)
_provider_registry = ProviderRegistry()
_live_engine = LiveEngine()
_video_engine = VideoEngine()
_ai_manager = AIManager()
_live_alerts = LiveAlerts()
_twitch_hls = TwitchHLSResolver()
_searched_contexts: dict[tuple[int, str], MediaContext] = {}
_searched_contexts_lock = threading.Lock()


@studio_bp.get("/api/studio/live-watch/status")
def live_watch_status() -> tuple[Response, int]:
    """Retorna cortes, transcrição e sinais do chat da sessão atual."""
    try:
        data = _live_engine.status()
        entries = [data, *data["active_streams"]]
        ids = {int(clip["id"]) for entry in entries for clip in entry["clips"]}
        clips = {}
        if ids:
            placeholders = ",".join("?" for _ in ids)
            with DatabaseManager() as connection:
                rows = _clip_rows(connection, f"WHERE c.id IN ({placeholders})", tuple(ids))
            clips = {int(row["id"]): _serialize_clip(row) for row in rows}
        for entry in entries:
            entry_ids = {int(clip["id"]) for clip in entry["clips"]}
            entry["clips"] = [clip for clip_id, clip in clips.items() if clip_id in entry_ids]
        return jsonify({"status": "ok", "data": data}), 200
    except (sqlite3.Error, ValueError, TypeError) as exc:
        return _error(f"Não foi possível consultar os clipes da vigilância: {exc}", 500, "clip_status_error")


@studio_bp.post("/api/studio/live-watch/streams/<path:channel_key>/focus")
def focus_live_stream(channel_key: str) -> tuple[Response, int]:
    try:
        _live_engine.focus_stream(channel_key)
        return live_watch_status()
    except ValueError as exc:
        return _error(str(exc), 404, "stream_not_found")


@studio_bp.delete("/api/studio/live-watch/streams/<path:channel_key>")
def remove_live_stream(channel_key: str) -> tuple[Response, int]:
    try:
        _live_engine.remove_stream(channel_key)
        return live_watch_status()
    except ValueError as exc:
        return _error(str(exc), 404, "stream_not_found")


@studio_bp.get("/api/studio/live-watch/chat/stream")
def live_watch_chat_stream() -> Response | tuple[Response, int]:
    """Envia alterações do chat imediatamente e mantém a conexão ativa."""
    channel_key = request.args.get("channel_key")
    worker = _live_engine.get_stream_worker(channel_key) if channel_key else _live_engine.watch_worker
    if worker is None:
        return _error("Transmissão não encontrada.", 404, "stream_not_found")

    def events():
        revision = -1
        while not channel_key or _live_engine.get_stream_worker(channel_key) is worker:
            revision = worker.wait_for_chat_update(revision)
            if channel_key and _live_engine.get_stream_worker(channel_key) is not worker:
                break
            yield f"data: {json.dumps(worker.chat_status(), ensure_ascii=False)}\n\n"

    return Response(
        events(), mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _error(message: str, status_code: int, code: str) -> tuple[Response, int]:
    """Monta o formato comum de erro das rotas do estúdio."""
    return jsonify({"status": "error", "error": {"code": code, "message": message}}), status_code


@studio_bp.get("/api/studio/twitch-hls")
def twitch_hls() -> tuple[Response, int]:
    try:
        data = _twitch_hls.resolve(request.args.get("channel", ""))
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_channel")
    except TwitchHLSOffline as exc:
        return _error(str(exc), 404, "twitch_offline")
    except TwitchHLSError as exc:
        return _error(str(exc), 502, "twitch_hls_error")
    response = jsonify({
        "status": "ok",
        "data": {
            "url": data["url"],
            "headers": data["headers"],
            "playback_url": url_for("studio.twitch_hls_resource", token=data["token"]),
        },
    })
    response.headers["Cache-Control"] = "no-store"
    return response, 200


@studio_bp.get("/api/studio/twitch-hls/resource/<token>")
def twitch_hls_resource(token: str) -> Response | tuple[Response, int]:
    try:
        url, headers = _twitch_hls.resource(token)
    except KeyError:
        return _error("Recurso HLS expirado; carregue a transmissão novamente.", 404, "twitch_hls_expired")
    byte_range = request.headers.get("Range")
    if byte_range and not re.fullmatch(r"bytes=\d*-\d*", byte_range):
        return _error("Intervalo HLS inválido.", 400, "invalid_range")
    headers["Accept-Encoding"] = "identity"
    if byte_range:
        headers["Range"] = byte_range
    try:
        for _ in range(4):
            validate_twitch_hls_url(url)
            upstream = requests.get(url, headers=headers, timeout=(10, 20), stream=True, allow_redirects=False)
            if upstream.is_redirect:
                location = upstream.headers.get("Location")
                upstream.close()
                if not location:
                    raise TwitchHLSError("Redirecionamento HLS inválido.")
                url = urljoin(url, location)
                continue
            break
        else:
            raise TwitchHLSError("Redirecionamentos HLS excessivos.")
        if upstream.status_code not in (200, 206):
            upstream.close()
            raise TwitchHLSError(f"A Twitch recusou o recurso HLS ({upstream.status_code}).")

        content_type = upstream.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type in ("application/vnd.apple.mpegurl", "application/x-mpegurl") \
                or urlparse(url).path.lower().endswith(".m3u8"):
            try:
                chunks = []
                size = 0
                for chunk in upstream.iter_content(64 * 1024):
                    size += len(chunk)
                    if size > 2 * 1024 * 1024:
                        raise TwitchHLSError("Playlist HLS excede o tamanho permitido.")
                    chunks.append(chunk)
                playlist = b"".join(chunks).decode("utf-8-sig")
            finally:
                upstream.close()
            if not playlist.lstrip().startswith("#EXTM3U"):
                raise TwitchHLSError("A Twitch retornou uma playlist HLS inválida.")

            def local_url(value: str) -> str:
                resource_url = urljoin(url, value)
                resource_headers = {key: value for key, value in headers.items()
                                    if key.lower() not in ("range", "accept-encoding")}
                return url_for("studio.twitch_hls_resource", token=_twitch_hls.register(resource_url, resource_headers))

            lines = []
            for line in playlist.splitlines():
                if line.startswith("#"):
                    line = re.sub(r'(?<![A-Z0-9-])URI="([^"]+)"',
                                  lambda match: f'URI="{local_url(match.group(1))}"', line)
                elif line.strip():
                    line = local_url(line.strip())
                lines.append(line)
            return Response("\n".join(lines) + "\n", mimetype="application/vnd.apple.mpegurl",
                            headers={"Cache-Control": "no-store"})

        def stream():
            try:
                yield from upstream.iter_content(64 * 1024)
            finally:
                upstream.close()

        response_headers = {"Cache-Control": "no-store"}
        for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            if name in upstream.headers:
                response_headers[name] = upstream.headers[name]
        response = Response(stream(), status=upstream.status_code, headers=response_headers)
        response.call_on_close(upstream.close)
        return response
    except (requests.RequestException, UnicodeDecodeError, TwitchHLSError):
        return _error("Não foi possível carregar o recurso HLS da Twitch.", 502, "twitch_hls_error")


@studio_bp.post("/api/studio/search")
def search_media() -> tuple[Response, int]:
    """Resolve uma mídia, atualiza o canal local e planeja VODs longos."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("query"), str):
        return _error("Informe query como texto no JSON.", 400, "invalid_request")
    query = payload["query"].strip()
    if not query:
        return _error("A consulta não pode estar vazia.", 400, "invalid_request")

    try:
        platform = payload.get("platform")
        if platform not in (None, "", "instagram"):
            return _error("Filtro de plataforma inválido.", 400, "invalid_request")
        context = _provider_registry.resolve(query, platform="instagram") if platform == "instagram" else _provider_registry.resolve(query)
        with DatabaseManager() as connection:
            channel_id = _save_channel(connection, context)
            channels = _list_channels(connection)
        _live_engine.add_or_focus_stream(context, channel_id)
        with _searched_contexts_lock:
            _searched_contexts[(channel_id, "live" if context.is_live else context.content_type)] = context
        chunks = (
            _video_engine.plan_vod_chunks(context.duration_seconds)
            if context.content_type == "vod"
            else []
        )
        return jsonify(
            {
                "status": "ok",
                "data": {
                    "context": asdict(context),
                    "channel_id": channel_id,
                    "channels": channels,
                    "chunks": chunks,
                },
            }
        ), 200
    except ValueError as exc:
        return _error(str(exc), 400, "unsupported_query")
    except Exception as exc:
        return _error(f"Não foi possível resolver a mídia: {exc}", 502, "provider_error")


@studio_bp.get("/api/studio/instagram/videos")
def instagram_videos() -> tuple[Response, int]:
    query = request.args.get("query", "").strip()
    if not query:
        return _error("Informe o perfil do Instagram.", 400, "invalid_request")
    try:
        videos = []
        for entry in InstagramProvider().listar_videos_ou_clipes(query):
            candidate = str(entry.get("webpage_url") or entry.get("url") or "")
            parsed = urlparse(candidate)
            if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in InstagramProvider._DOMAINS:
                media_id = str(entry.get("id") or "")
                if not re.fullmatch(r"[A-Za-z0-9_-]+", media_id):
                    continue
                candidate = f"https://www.instagram.com/reel/{media_id}/"
            videos.append({"url": candidate, "title": str(entry.get("title") or "Reel")[:200]})
        return jsonify({"status": "ok", "data": {"videos": videos}}), 200
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_request")
    except Exception:
        current_app.logger.exception("Falha ao listar vídeos do Instagram")
        return _error("Não foi possível listar vídeos do Instagram.", 502, "provider_error")


@studio_bp.get("/api/studio/channels")
def list_channels() -> tuple[Response, int]:
    """Lista os canais pesquisados salvos."""
    try:
        with DatabaseManager() as connection:
            channels = _list_channels(connection)
        return jsonify({"status": "ok", "data": {"channels": channels}}), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível consultar os canais: {exc}", 500, "database_error")


@studio_bp.route("/api/studio/channels/<int:channel_id>/gameplay-layout", methods=["GET", "POST"])
def channel_gameplay_layout(channel_id: int) -> tuple[Response, int]:
    try:
        layout = None
        if request.method == "POST":
            layout = normalize_channel_layout(request.get_json(silent=True))
        with DatabaseManager() as connection:
            row = connection.execute(
                "SELECT gameplay_layout_json FROM channels WHERE id = ?", (channel_id,)
            ).fetchone()
            if row is None:
                return _error("Canal não encontrado.", 404, "channel_not_found")
            if request.method == "POST":
                connection.execute(
                    "UPDATE channels SET gameplay_layout_json = ? WHERE id = ?",
                    (json.dumps(layout), channel_id),
                )
            elif row["gameplay_layout_json"]:
                layout = normalize_channel_layout(json.loads(row["gameplay_layout_json"]))
        return jsonify({"status": "ok", "data": {"layout": layout}}), 200
    except (ValueError, TypeError) as exc:
        return _error(str(exc), 400, "invalid_layout")
    except sqlite3.Error as exc:
        return _error(f"Não foi possível acessar o layout: {exc}", 500, "database_error")


@studio_bp.get("/api/studio/channels/<int:channel_id>/gameplay-frame")
def channel_gameplay_frame(channel_id: int) -> Response | tuple[Response, int]:
    kind = request.args.get("kind")
    if kind not in {"live", "vod"}:
        return _error("Informe o tipo de conteúdo atual.", 400, "invalid_request")
    with _searched_contexts_lock:
        context = _searched_contexts.get((channel_id, kind))
    if context is None:
        return _error("Busque o conteúdo novamente antes de selecionar as áreas.", 404, "content_not_found")
    if not context.is_live and context.content_type != "vod":
        return _error("Selecione uma live ou vídeo disponível.", 400, "media_unavailable")
    try:
        streams = resolve_stream(context, threading.Event())
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-rw_timeout", "15000000", "-i", streams[0],
             "-frames:v", "1", "-vf", "scale=iw*sar:ih,setsar=1,scale=1280:720:force_original_aspect_ratio=decrease",
             "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
            check=True, capture_output=True, timeout=45,
        )
        if not result.stdout:
            return _error("Não foi possível obter um frame.", 422, "frame_error")
        return Response(result.stdout, mimetype="image/png", headers={"Cache-Control": "no-store"})
    except FileNotFoundError:
        return _error("FFmpeg ou yt-dlp não está disponível.", 503, "frame_unavailable")
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        current_app.logger.warning("Falha ao extrair frame do canal %s: %s", channel_id, exc)
        return _error("Não foi possível extrair um frame da fonte.", 502, "frame_error")


@studio_bp.get("/api/studio/channels/live-alerts")
def channel_live_alerts() -> tuple[Response, int]:
    """Retorna o último estado conhecido e agenda consultas em segundo plano."""
    try:
        with DatabaseManager() as connection:
            channels = _list_channels(connection)
        return jsonify({"status": "ok", "data": {"channels": _live_alerts.get(channels)}}), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível consultar os canais: {exc}", 500, "database_error")


@studio_bp.delete("/api/studio/channels/<int:channel_id>")
def delete_channel(channel_id: int) -> tuple[Response, int]:
    """Remove o canal apenas após confirmação da exclusão dos clipes."""
    backups: list[tuple[Path, Path]] = []
    deleted_ids: list[int] = []
    try:
        stream_active = _live_engine.has_channel(channel_id)
        with DatabaseManager() as connection:
            connection.execute("BEGIN IMMEDIATE")
            channel = connection.execute(
                "SELECT id, platform, channel_name, channel_handle, channel_url, avatar_url "
                "FROM channels WHERE id = ?", (channel_id,),
            ).fetchone()
            if channel is None:
                return _error("Canal não encontrado.", 404, "channel_not_found")
            clips = connection.execute(
                "SELECT id, file_path, edited_video_path, layout_video_path, thumbnail_path FROM clips WHERE channel_id = ?",
                (channel_id,),
            ).fetchall()
            if clips and request.args.get("delete_clips") != "true":
                return jsonify({"status": "blocked", "reason": "has_clips",
                                "clips_count": len(clips), "channel": dict(channel)}), 409
            if stream_active:
                return _error("Feche a live antes de remover o canal pesquisado.", 409, "stream_active")

            stage_clip_files(connection, clips, (CLIPS_RAW_DIR, CLIPS_EDITED_DIR, THUMBS_DIR), backups)
            deleted_ids = [int(clip["id"]) for clip in clips]
            connection.execute("DELETE FROM clips WHERE channel_id = ?", (channel_id,))
            connection.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
    except (sqlite3.Error, OSError, ValueError) as exc:
        failed_backups = restore_clip_files(backups)
        current_app.logger.exception("Falha ao remover canal %s", channel_id)
        recovery = f" Cópias para recuperação: {', '.join(failed_backups)}." if failed_backups else ""
        return _error(f"Não foi possível remover o canal: {exc}.{recovery}", 500, "channel_delete_error")

    with _searched_contexts_lock:
        for kind in ("live", "vod", "channel"):
            _searched_contexts.pop((channel_id, kind), None)
    cleanup_failures = cleanup_clip_backups(backups)
    result: dict[str, Any] = {"ok": True}
    if deleted_ids:
        result["deleted_clip_ids"] = deleted_ids
    if cleanup_failures:
        result["cleanup_warning"] = "Canal removido, mas não foi possível apagar as cópias: " + ", ".join(cleanup_failures)
    return jsonify(result), 200


@studio_bp.post("/api/studio/clip/manual")
def create_manual_clip() -> tuple[Response, int]:
    """Gera e registra um trecho manual sem utilizar IA."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")

    required_text = ("source_url", "source_type", "title")
    if any(not isinstance(payload.get(key), str) for key in required_text):
        return _error("source_url, source_type e title devem ser textos.", 400, "invalid_request")
    try:
        start_sec = _integer(payload.get("start_sec"), "start_sec")
        end_sec = _integer(payload.get("end_sec"), "end_sec")
        channel_id_value = payload.get("channel_id")
        channel_id = (
            None if channel_id_value is None else _integer(channel_id_value, "channel_id")
        )
        style = payload.get("capture_style")
        if style not in (None, "fullscreen", "gameplay"):
            raise ValueError("Estilo de captura inválido.")
        if style == "gameplay":
            areas = normalize_frame_areas(payload.get("frame_areas"))
        elif style == "fullscreen" or channel_id is None:
            areas = None
        else:
            with DatabaseManager() as connection:
                areas = channel_frame_areas(connection, channel_id)
        if payload["source_type"] == "live":
            context = _live_engine.active_context
            if context is None or payload["source_url"] != context.stream_or_video_url:
                return _error("A transmissão selecionada não está ativa.", 409, "live_not_active")
            if start_sec < 0 or end_sec <= start_sec:
                raise ValueError("O intervalo do corte é inválido.")
            clip = _live_engine.capture_live_instant_clip(end_sec - start_sec, payload["title"])
        else:
            clip = _video_engine.create_manual_clip(
                source_url=payload["source_url"],
                source_type=payload["source_type"],
                title=payload["title"],
                start_sec=start_sec,
                end_sec=end_sec,
                channel_id=channel_id,
            )
        if areas:
            with DatabaseManager() as connection:
                connection.execute(
                    "UPDATE clips SET frame_areas_json = ? WHERE id = ?",
                    (json.dumps(areas), clip["id"]),
                )
        if areas or style is not None:
            if not _live_engine.watch_worker._schedule_auto_edit(int(clip["id"]), threading.Event()):
                raise RuntimeError("O corte foi salvo, mas não foi possível agendar a edição.")
        with DatabaseManager() as connection:
            rows = _clip_rows(connection, "WHERE c.id = ?", (clip["id"],))
        if not rows:
            raise RuntimeError("O corte criado não foi encontrado no banco.")
        return jsonify({"status": "ok", "data": _serialize_clip(rows[0])}), 201
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_request")
    except FileNotFoundError as exc:
        return _error(str(exc), 503, "ffmpeg_unavailable")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return _error("Falha ao capturar ou processar a mídia.", 502, "capture_error")
    except Exception as exc:
        return _error(f"Não foi possível gerar o corte: {exc}", 500, "clip_error")


@studio_bp.post("/api/studio/highlights/analyze")
def analyze_clip_highlights() -> tuple[Response, int]:
    """Analisa destaques de um clipe local já registrado."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    try:
        clip_id = _integer(payload.get("clip_id"), "clip_id")
        if clip_id < 1:
            raise ValueError("clip_id deve ser um inteiro positivo.")
        profile = payload.get("profile", "auto")
        if not isinstance(profile, str):
            raise ValueError("profile deve ser texto.")
        if not _ai_manager.is_enabled():
            return _error("Ative a IA para analisar destaques.", 409, "ai_disabled")

        with DatabaseManager() as connection:
            clip = connection.execute(
                "SELECT COALESCE(edited_video_path, file_path) AS file_path FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
        if clip is None:
            return _error("Clipe não encontrado.", 404, "clip_not_found")
        file_path = Path(clip["file_path"]) if clip["file_path"] else None
        if file_path is None or not file_path.is_file():
            return _error("O clipe não possui um arquivo local válido.", 422, "media_unavailable")

        suggestions = _ai_manager.analyze_highlights(file_path, profile=profile)
        return jsonify(
            {
                "status": "ok",
                "data": {"clip_id": clip_id, "suggestions": suggestions},
            }
        ), 200
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_request")
    except Exception as exc:
        return _error(f"Não foi possível analisar os destaques: {exc}", 500, "analysis_error")


@studio_bp.post("/api/studio/clips/<int:clip_id>/cuts")
def create_clip_from_highlight(clip_id: int) -> tuple[Response, int]:
    """Cria um corte sugerido a partir do arquivo local de um clipe existente."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    try:
        start_sec = _integer(payload.get("start_sec"), "start_sec")
        end_sec = _integer(payload.get("end_sec"), "end_sec")
        with DatabaseManager() as connection:
            clip = connection.execute(
                """
                SELECT source_type, title, COALESCE(edited_video_path, file_path) AS file_path, channel_id
                FROM clips WHERE id = ?
                """,
                (clip_id,),
            ).fetchone()
        if clip is None:
            return _error("Clipe não encontrado.", 404, "clip_not_found")
        if not clip["file_path"]:
            return _error("O clipe não possui um arquivo local.", 422, "media_unavailable")

        source_path = Path(clip["file_path"]).resolve()
        allowed_roots = (
            CLIPS_RAW_DIR.resolve(),
            CLIPS_EDITED_DIR.resolve(),
            THUMBS_DIR.resolve(),
        )
        if not any(source_path.is_relative_to(root) for root in allowed_roots):
            return _error("O caminho do clipe não é permitido.", 403, "invalid_media_path")
        if not source_path.is_file():
            return _error("O arquivo local do clipe não existe.", 422, "media_unavailable")

        result = _video_engine.create_manual_clip(
            source_url=str(source_path),
            source_type=str(clip["source_type"]),
            title=str(payload.get("title") or clip["title"] or "Corte automático"),
            start_sec=start_sec,
            end_sec=end_sec,
            channel_id=clip["channel_id"],
        )
        with DatabaseManager() as connection:
            rows = _clip_rows(connection, "WHERE c.id = ?", (result["id"],))
        if not rows:
            raise RuntimeError("O corte criado não foi encontrado no banco.")
        return jsonify({"status": "ok", "data": _serialize_clip(rows[0])}), 201
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_request")
    except Exception as exc:
        return _error(f"Não foi possível criar o corte: {exc}", 500, "clip_error")


def _integer(value: Any, field: str) -> int:
    """Valida um campo inteiro do JSON, sem aceitar booleanos."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} deve ser um número inteiro.")
    return value


def _list_channels(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT ch.id, ch.platform, ch.channel_name, ch.channel_handle, ch.channel_url, ch.avatar_url,
               (SELECT COUNT(*) FROM clips AS c WHERE c.channel_id = ch.id) AS clips_count
        FROM channels AS ch
        ORDER BY ch.last_checked_at DESC, ch.id DESC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def _channel_url(context: MediaContext) -> str:
    for key in ("channel_url", "uploader_url"):
        value = context.raw_metadata.get(key)
        if isinstance(value, str):
            try:
                parsed = urlparse(value)
            except ValueError:
                continue
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                return value

    handle = context.channel_handle.lstrip("@")
    if handle:
        handle = quote(handle, safe="")
        if context.platform == "youtube":
            path = f"channel/{handle}" if handle.startswith("UC") else f"@{handle}"
            return f"https://www.youtube.com/{path}"
        if context.platform == "tiktok":
            return f"https://www.tiktok.com/@{handle}"
        domains = {
            "twitch": "www.twitch.tv",
            "instagram": "www.instagram.com",
            "kick": "kick.com",
        }
        if context.platform in domains:
            return f"https://{domains[context.platform]}/{handle}"
    return str(context.raw_metadata.get("webpage_url") or context.stream_or_video_url)


def _save_channel(connection: sqlite3.Connection, context: MediaContext) -> int:
    """Insere ou atualiza o canal e devolve seu identificador."""
    channel_url = _channel_url(context)
    existing = connection.execute(
        """
        SELECT id, avatar_url FROM channels
        WHERE platform = ?
          AND ((channel_handle <> '' AND channel_handle = ?)
               OR channel_url = ? OR channel_url = ?)
        ORDER BY id LIMIT 1
        """,
        (context.platform, context.channel_handle, channel_url, context.stream_or_video_url),
    ).fetchone()
    avatar_url = context.avatar_url
    if existing is not None and is_placeholder_avatar(avatar_url) and not is_placeholder_avatar(existing["avatar_url"]):
        avatar_url = existing["avatar_url"]
        context.avatar_url = avatar_url
    values = (
        channel_url,
        context.channel_handle,
        context.channel_name,
        avatar_url,
        int(context.is_live),
        context.stream_or_video_url if context.is_live else None,
    )
    if existing is None:
        cursor = connection.execute(
            """
            INSERT INTO channels (
                platform, channel_url, channel_handle, channel_name, avatar_url,
                is_live, current_stream_url, last_checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (context.platform, *values),
        )
        return int(cursor.lastrowid)

    channel_id = int(existing["id"])
    connection.execute(
        """
        UPDATE channels
        SET channel_url = ?, channel_handle = ?, channel_name = ?, avatar_url = ?,
            is_live = ?, current_stream_url = ?, last_checked_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (*values, channel_id),
    )
    return channel_id
