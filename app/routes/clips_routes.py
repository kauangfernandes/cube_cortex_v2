"""Consulta, salvamento e entrega segura de arquivos de clipes."""

import base64
import json
import math
import sqlite3
import subprocess
import tempfile
import uuid
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_from_directory
from werkzeug.exceptions import NotFound
from werkzeug.utils import secure_filename

from app.database import DatabaseManager
from app.engines.video_engine import ClipNotFoundError, VideoEngine, VideoSourceError, normalize_crop
from app.services.auto_editor import AutoEditBusyError, AutoEditorService
from app.services.clip_analyzer import AnalysisBusyError, ClipAnalysisQueue
from app.services.clip_deletion import cleanup_clip_backups, restore_clip_files, stage_clip_files
from app.engines.gameplay_frame_composer import normalize_frame_areas
from app.services.gameplay_capture import compose_clip
from config import CLIPS_EDITED_DIR, CLIPS_RAW_DIR, STORAGE_DIR, THUMBS_DIR

clips_bp = Blueprint("clips", __name__)
_clip_analysis_queue = ClipAnalysisQueue()

_MEDIA_DIRECTORIES = {
    "clips_raw": CLIPS_RAW_DIR,
    "clips_edited": CLIPS_EDITED_DIR,
    "thumbnails": THUMBS_DIR,
}
_VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm"}
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _error(message: str, status_code: int, code: str) -> tuple[Response, int]:
    """Cria uma resposta JSON de erro no formato comum da API."""
    return jsonify({"status": "error", "error": {"code": code, "message": message}}), status_code


def _media_url(file_path: str | None) -> str | None:
    """Converte um caminho armazenado em uma URL somente se estiver autorizado."""
    if not file_path:
        return None
    resolved_path = Path(file_path).resolve()
    for directory_name, directory in _MEDIA_DIRECTORIES.items():
        root = directory.resolve()
        if resolved_path.is_relative_to(root):
            relative_path = resolved_path.relative_to(STORAGE_DIR.resolve()).as_posix()
            return f"/media/{relative_path}"
    return None


def _clip_rows(connection: sqlite3.Connection, where_clause: str = "",
               parameters: tuple | list = ()) -> list[sqlite3.Row]:
    return connection.execute(
        f"""SELECT c.*, ch.channel_name AS channel_display_name,
                   ch.channel_handle, ch.platform AS channel_platform,
                   ch.avatar_url AS channel_avatar
            FROM clips AS c LEFT JOIN channels AS ch ON ch.id = c.channel_id
            {where_clause}
            ORDER BY COALESCE(c.created_at, '') DESC, c.id DESC""",
        parameters,
    ).fetchall()


def _serialize_clip(row: sqlite3.Row) -> dict:
    channel_name = (
        "Sem canal / Avulso" if row["channel_id"] is None
        else row["channel_display_name"] or row["channel_handle"] or "Canal"
    )
    tags = json.loads(row["hashtags_json"]) if row["hashtags_json"] else []
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError(f"Hashtags inválidas no clipe {row['id']}.")
    breakdown = json.loads(row["score_breakdown_json"]) if row["score_breakdown_json"] else None
    if breakdown is not None and not isinstance(breakdown, dict):
        raise ValueError(f"Detalhes da pontuação inválidos no clipe {row['id']}.")
    gameplay = json.loads(row["gameplay_crop_json"]) if row["gameplay_crop_json"] else None
    facecam = json.loads(row["facecam_crop_json"]) if row["facecam_crop_json"] else None
    areas = json.loads(row["frame_areas_json"]) if row["frame_areas_json"] else None
    if areas:
        areas = normalize_frame_areas(areas)
        gameplay = gameplay or normalize_crop(areas["gameplay_rect"])
        facecam = facecam or normalize_crop(areas["cam_rect"])
    path = row["file_path"]
    legacy_edited = bool(path and Path(path).resolve().is_relative_to(CLIPS_EDITED_DIR.resolve()))
    original = None if legacy_edited else _media_url(path)
    edited = _media_url(row["edited_video_path"]) or (_media_url(path) if legacy_edited else None)
    cover = _media_url(row["thumbnail_path"])
    layout_url = _media_url(row["layout_video_path"])
    layout_clip = None
    if layout_url and row["layout_preset_json"]:
        layout_clip = {
            "path": row["layout_video_path"],
            "url": layout_url,
            "preset": normalize_frame_areas(json.loads(row["layout_preset_json"])),
            "width": 1080,
            "height": 1920,
        }
    return {
        "id": int(row["id"]),
        "channel": {"id": row["channel_id"], "name": channel_name,
                    "platform": row["channel_platform"], "avatar_url": row["channel_avatar"]},
        "title": row["title"] or "",
        "description": row["description"] or "",
        "hashtags": tags,
        "ai_summary": row["ai_summary"] or "",
        "score_breakdown": breakdown,
        "suggested_title": row["suggested_title"],
        "suggested_trim_start": row["suggested_trim_start"],
        "suggested_trim_end": row["suggested_trim_end"],
        "analysis_summary": row["analysis_summary"],
        "media": {"original_video": original, "edited_video": edited, "cover_image": cover,
                  "gameplay_crop": gameplay, "facecam_crop": facecam, "frame_areas": areas},
        "layout_clip": layout_clip,
        "gameplay_render_status": row["gameplay_render_status"],
        "gameplay_render_error": row["gameplay_render_error"],
        "channel_id": row["channel_id"], "channel_name": channel_name,
        "channel_handle": row["channel_handle"], "channel_platform": row["channel_platform"],
        "channel_avatar": row["channel_avatar"], "platform": row["channel_platform"],
        "source_type": row["source_type"], "source_url": row["source_url"],
        "file_url": edited or original, "thumbnail_url": cover,
        "duration_seconds": row["duration_seconds"], "status": row["status"],
        "hashtags_json": row["hashtags_json"], "created_at": row["created_at"],
        "viral_score": round(float(row["viral_score"]), 1),
    }


@clips_bp.get("/api/clips")
def list_clips() -> tuple[Response, int]:
    """Lista clipes capturados/editados em ordem cronológica decrescente."""
    status = request.args.get("status")
    if status is not None and status not in {"captured", "edited", "published"}:
        return _error(
            "status deve ser 'captured', 'edited' ou 'published'.",
            400,
            "invalid_status",
        )

    platform = request.args.get("platform")
    if platform == "ig":
        platform = "instagram"
    if platform is not None and platform not in {
        "youtube",
        "tiktok",
        "twitch",
        "instagram",
        "kick",
    }:
        return _error("platform inválida.", 400, "invalid_platform")

    channel_id: int | None = None
    raw_channel_id = request.args.get("channel_id")
    if raw_channel_id is not None:
        try:
            channel_id = int(raw_channel_id)
        except ValueError:
            return _error("channel_id deve ser um inteiro positivo.", 400, "invalid_channel_id")
        if channel_id < 1:
            return _error("channel_id deve ser um inteiro positivo.", 400, "invalid_channel_id")

    filters: list[str] = []
    parameters: list[int | str] = []
    if status is not None:
        if status == "edited":
            filters.append("c.status IN ('edited', 'published')")
        else:
            filters.append("c.status = ?")
            parameters.append(status)
    if channel_id is not None:
        filters.append("c.channel_id = ?")
        parameters.append(channel_id)
    if platform is not None:
        filters.append("ch.platform = ?")
        parameters.append(platform)
    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

    try:
        with DatabaseManager() as connection:
            rows = _clip_rows(connection, where_clause, parameters)
        clips = [_serialize_clip(row) for row in rows]
        return jsonify({"status": "ok", "data": {"clips": clips}}), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível consultar os clipes: {exc}", 500, "database_error")
    except (ValueError, TypeError) as exc:
        return _error(f"Metadados de clipe inválidos: {exc}", 500, "metadata_error")


def _delete_clips(ids: list[int]) -> tuple[Response, int]:
    backups: list[tuple[Path, Path]] = []
    try:
        with _clip_analysis_queue.reserve(), DatabaseManager() as connection:
            connection.execute("BEGIN IMMEDIATE")
            clips = []
            for clip_id in ids:
                clip = connection.execute(
                    "SELECT id, file_path, edited_video_path, layout_video_path, thumbnail_path FROM clips WHERE id = ?",
                    (clip_id,),
                ).fetchone()
                if clip is None:
                    return _error(f"Clipe #{clip_id} não encontrado.", 404, "clip_not_found")
                if connection.execute(
                    "SELECT 1 FROM publications WHERE clip_id = ? AND status = 'publishing' LIMIT 1",
                    (clip_id,),
                ).fetchone():
                    return _error(f"Clipe #{clip_id} está sendo publicado.", 409, "publication_in_progress")
                clips.append(clip)
            stage_clip_files(connection, clips, (CLIPS_RAW_DIR, CLIPS_EDITED_DIR, THUMBS_DIR), backups)
            connection.executemany("DELETE FROM clips WHERE id = ?", ((clip_id,) for clip_id in ids))
    except AnalysisBusyError as exc:
        return _error(str(exc), 409, "analysis_busy")
    except (sqlite3.Error, OSError, ValueError) as exc:
        failed = restore_clip_files(backups)
        current_app.logger.exception("Falha ao remover clipes")
        recovery = f" Cópias para recuperação: {', '.join(failed)}." if failed else ""
        return _error(f"Não foi possível remover os clipes: {exc}.{recovery}", 500, "clip_delete_error")
    failed = cleanup_clip_backups(backups)
    data = {"deleted_clip_ids": ids}
    if failed:
        data["cleanup_warning"] = "Clipes removidos, mas não foi possível apagar as cópias: " + ", ".join(failed)
    return jsonify({"status": "ok", "data": data}), 200


@clips_bp.delete("/api/clips/<int:clip_id>")
def delete_clip(clip_id: int) -> tuple[Response, int]:
    return _delete_clips([clip_id])


@clips_bp.post("/api/clips/bulk-delete")
def bulk_delete_clips() -> tuple[Response, int]:
    payload = request.get_json(silent=True)
    ids = payload.get("clip_ids") if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids or any(
        isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in ids
    ):
        return _error("clip_ids deve conter identificadores inteiros positivos.", 400, "invalid_request")
    return _delete_clips(list(dict.fromkeys(ids)))


@clips_bp.post("/api/clips/<int:clip_id>/analyze")
def analyze_clip(clip_id: int) -> tuple[Response, int]:
    try:
        clip = _clip_analysis_queue.analyze_one(clip_id)
        return jsonify({"status": "ok", "data": {"clip": clip, "warnings": clip["analysis_warnings"]}}), 200
    except AnalysisBusyError as exc:
        return _error(str(exc), 409, "analysis_busy")
    except (ClipNotFoundError, VideoSourceError) as exc:
        return _error(str(exc), 404, "clip_unavailable")
    except FileNotFoundError:
        return _error("FFmpeg ou ffprobe não está disponível.", 503, "ffmpeg_unavailable")
    except subprocess.TimeoutExpired:
        return _error("A análise de áudio excedeu o tempo limite.", 504, "analysis_timeout")
    except subprocess.CalledProcessError as exc:
        current_app.logger.error("Falha na análise de áudio do clipe %s: %s", clip_id, exc.stderr)
        return _error("Não foi possível analisar o áudio do clipe.", 422, "analysis_error")
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        current_app.logger.exception("Falha ao analisar o clipe %s", clip_id)
        return _error(f"Não foi possível analisar o clipe: {exc}", 500, "analysis_error")


@clips_bp.post("/api/clips/analyze-batch")
def analyze_batch() -> tuple[Response, int]:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    ids = payload.get("clip_ids")
    pending = payload.get("only_unscored")
    if ids is not None and pending is None:
        if (not isinstance(ids, list) or not ids or any(
                isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in ids)):
            return _error("clip_ids deve conter identificadores inteiros positivos.", 400, "invalid_request")
        clip_ids = list(dict.fromkeys(ids))
    elif ids is None and pending is True:
        try:
            with DatabaseManager() as connection:
                clip_ids = [int(row["id"]) for row in _clip_rows(
                    connection, "WHERE c.ai_summary IS NULL OR trim(c.ai_summary) = '' "
                    "OR c.viral_score IS NULL OR c.viral_score <= 0"
                )]
        except sqlite3.Error as exc:
            return _error(f"Não foi possível consultar os clipes: {exc}", 500, "database_error")
    else:
        return _error("Informe clip_ids ou only_unscored: true.", 400, "invalid_request")
    try:
        status = _clip_analysis_queue.start(clip_ids)
        return jsonify({"status": "ok", "data": status}), 202 if clip_ids else 200
    except AnalysisBusyError as exc:
        return _error(str(exc), 409, "analysis_busy")
    except RuntimeError as exc:
        current_app.logger.exception("Não foi possível iniciar a fila de análise")
        return _error(f"Não foi possível iniciar a fila: {exc}", 503, "analysis_error")


@clips_bp.get("/api/clips/analyze-batch/status")
def analyze_batch_status() -> tuple[Response, int]:
    return jsonify({"status": "ok", "data": _clip_analysis_queue.status()}), 200


@clips_bp.get("/api/editor/frames/<int:clip_id>")
def editor_frames(clip_id: int) -> tuple[Response, int]:
    """Extrai amostras JPEG de um clipe local para o editor de imagem."""
    try:
        with DatabaseManager() as connection:
            clip = connection.execute(
                "SELECT COALESCE(edited_video_path, file_path) AS file_path, duration_seconds FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
        if clip is None:
            return _error("Clipe não encontrado.", 404, "clip_not_found")
        if not clip["file_path"]:
            return _error("O clipe não possui vídeo disponível.", 404, "media_not_found")
        path = Path(clip["file_path"]).resolve()
        roots = (CLIPS_RAW_DIR.resolve(), CLIPS_EDITED_DIR.resolve())
        if not any(path.is_relative_to(root) for root in roots) or not path.is_file():
            return _error("Vídeo do clipe não encontrado.", 404, "media_not_found")

        duration = clip["duration_seconds"]
        times = [0.0]
        if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 1:
            times.extend([duration * 0.45, duration * 0.85])
        frames = []
        for timestamp in times:
            result = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(timestamp), "-i", str(path),
                 "-frames:v", "1", "-vf", "scale=640:640:force_original_aspect_ratio=decrease",
                 "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
                check=True, capture_output=True, timeout=20,
            )
            if not result.stdout:
                return _error("Não foi possível extrair um frame do clipe.", 422, "frame_error")
            frames.append({
                "time": round(timestamp, 2),
                "data_url": "data:image/jpeg;base64," + base64.b64encode(result.stdout).decode("ascii"),
            })
        return jsonify({"status": "ok", "data": {"frames": frames}}), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível consultar o clipe: {exc}", 500, "database_error")
    except FileNotFoundError:
        return _error("FFmpeg não está disponível para extrair frames.", 503, "ffmpeg_unavailable")
    except subprocess.TimeoutExpired:
        return _error("A extração de frames excedeu o tempo limite.", 504, "frame_timeout")
    except subprocess.CalledProcessError:
        return _error("Não foi possível extrair frames do vídeo.", 422, "frame_error")
    except OSError as exc:
        return _error(f"Não foi possível acessar o vídeo: {exc}", 500, "file_error")


@clips_bp.post("/api/clips/<int:clip_id>/gameplay-layout")
def save_gameplay_layout(clip_id: int) -> tuple[Response, int]:
    """Salva retângulos normalizados em relação ao vídeo original."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("Envie um objeto JSON com as duas áreas.", 400, "invalid_layout")

    try:
        crops = {name: normalize_crop(data.get(name)) for name in ("gameplay_crop", "facecam_crop")}
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_layout")

    try:
        with DatabaseManager() as connection:
            row = connection.execute(
                "SELECT frame_areas_json FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
            if row is None:
                return _error("Clipe não encontrado.", 404, "clip_not_found")
            areas = None
            if row["frame_areas_json"]:
                previous = normalize_frame_areas(json.loads(row["frame_areas_json"]))
                areas = normalize_frame_areas({
                    "cam_rect": crops["facecam_crop"], "gameplay_rect": crops["gameplay_crop"],
                    "split_ratio": previous["split_ratio"],
                })
            result = connection.execute(
                "UPDATE clips SET gameplay_crop_json = ?, facecam_crop_json = ?, frame_areas_json = ?, "
                "gameplay_render_status = NULL, gameplay_render_error = NULL, gameplay_render_job_id = NULL "
                "WHERE id = ?",
                (json.dumps(crops["gameplay_crop"]), json.dumps(crops["facecam_crop"]),
                 json.dumps(areas) if areas else None, clip_id),
            )
            if result.rowcount == 0:
                return _error("Clipe não encontrado.", 404, "clip_not_found")
        return jsonify({"status": "ok", "data": crops}), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível salvar o layout: {exc}", 500, "database_error")
    except (ValueError, TypeError) as exc:
        return _error(f"Layout salvo inválido: {exc}", 500, "metadata_error")


@clips_bp.post("/api/clips/<int:clip_id>/compose-gameplay")
def compose_gameplay(clip_id: int) -> tuple[Response, int]:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("Envie as áreas em JSON.", 400, "invalid_layout")
    try:
        areas = normalize_frame_areas(data)
        job_id = uuid.uuid4().hex
        with DatabaseManager() as connection:
            result = connection.execute(
                "UPDATE clips SET frame_areas_json = ?, gameplay_crop_json = ?, facecam_crop_json = ?, "
                "gameplay_render_status = 'rendering', gameplay_render_error = NULL, gameplay_render_job_id = ? "
                "WHERE id = ?",
                (json.dumps(areas), json.dumps(normalize_crop(areas["gameplay_rect"])),
                 json.dumps(normalize_crop(areas["cam_rect"])), job_id, clip_id),
            )
            if not result.rowcount:
                return _error("Clipe não encontrado.", 404, "clip_not_found")
        try:
            compose_clip(clip_id, json.dumps(areas), job_id)
        except (OSError, sqlite3.Error, ValueError, LookupError, RuntimeError, subprocess.SubprocessError) as exc:
            with DatabaseManager() as connection:
                connection.execute(
                    "UPDATE clips SET gameplay_render_status = 'failed', gameplay_render_error = ? "
                    "WHERE id = ? AND gameplay_render_job_id = ?", (str(exc), clip_id, job_id)
                )
            raise
        with DatabaseManager() as connection:
            connection.execute(
                "UPDATE clips SET gameplay_render_status = 'done' WHERE id = ? AND gameplay_render_job_id = ?",
                (clip_id, job_id),
            )
            rows = _clip_rows(connection, "WHERE c.id = ?", (clip_id,))
        if not rows:
            raise LookupError("Clipe não encontrado.")
        return jsonify({"status": "ok", "data": {"clip": _serialize_clip(rows[0])}}), 200
    except LookupError as exc:
        return _error(str(exc), 404, "clip_not_found")
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_layout")
    except (OSError, sqlite3.Error, RuntimeError, subprocess.SubprocessError) as exc:
        current_app.logger.exception("Falha ao compor gameplay do clipe %s", clip_id)
        return _error(f"Não foi possível compor o clipe: {exc}", 500, "composition_error")


@clips_bp.get("/api/clips/<int:clip_id>/gameplay-status")
def gameplay_status(clip_id: int) -> tuple[Response, int]:
    try:
        with DatabaseManager() as connection:
            rows = _clip_rows(connection, "WHERE c.id = ?", (clip_id,))
        if not rows:
            return _error("Clipe não encontrado.", 404, "clip_not_found")
        return jsonify({"status": "ok", "data": {"clip": _serialize_clip(rows[0])}}), 200
    except (sqlite3.Error, ValueError, TypeError) as exc:
        return _error(f"Não foi possível consultar a composição: {exc}", 500, "composition_error")


@clips_bp.post("/api/clips/<int:clip_id>/render-composition")
def render_composition(clip_id: int) -> tuple[Response, int]:
    """Renderiza uma edição MP4 e retorna o dicionário atualizado do clipe."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("Envie as opções de renderização em JSON.", 400, "invalid_render")
    source = data.get("source", "original")
    if source not in ("original", "edited"):
        return _error("A origem deve ser 'original' ou 'edited'.", 400, "invalid_render")
    try:
        VideoEngine().render_edited_video(
            clip_id,
            gameplay_crop=data.get("gameplay_crop"),
            facecam_crop=data.get("facecam_crop"),
            trim_start=data.get("trim_start", 0),
            trim_end=data.get("trim_end"),
            overlay_text=data.get("overlay_text", ""),
            vertical=data.get("vertical", True),
            volume=data.get("volume", 1),
            use_edited_source=source == "edited",
            split_ratio=data.get("split_ratio"),
        )
        with DatabaseManager() as connection:
            rows = _clip_rows(connection, "WHERE c.id = ?", (clip_id,))
        if not rows:
            raise ClipNotFoundError("Clipe não encontrado.")
        return jsonify({"status": "ok", "data": {"clip": _serialize_clip(rows[0])}}), 200
    except ClipNotFoundError as exc:
        return _error(str(exc), 404, "clip_not_found")
    except VideoSourceError as exc:
        return _error(str(exc), 404, "media_not_found")
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_render")
    except FileNotFoundError:
        return _error("FFmpeg ou ffprobe não está disponível.", 503, "ffmpeg_unavailable")
    except subprocess.TimeoutExpired:
        return _error("A renderização excedeu o tempo limite.", 504, "render_timeout")
    except subprocess.CalledProcessError as exc:
        current_app.logger.error("Falha ao renderizar o clipe %s: %s", clip_id, exc.stderr)
        return _error("Não foi possível renderizar o vídeo com FFmpeg.", 422, "render_error")
    except sqlite3.Error as exc:
        return _error(f"Não foi possível atualizar o clipe: {exc}", 500, "database_error")
    except OSError as exc:
        return _error(f"Não foi possível acessar os arquivos: {exc}", 500, "file_error")


@clips_bp.post("/api/clips/<int:clip_id>/gameplay-preview")
def gameplay_preview(clip_id: int) -> Response | tuple[Response, int]:
    """Renderiza uma composição temporária sem alterar o vídeo salvo no clipe."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error("Envie as áreas de gameplay e câmera em JSON.", 400, "invalid_layout")
    try:
        game = normalize_crop(data.get("gameplay_crop"))
        camera = normalize_crop(data.get("facecam_crop"))
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_layout")

    temporary = tempfile.TemporaryDirectory(prefix="cube-gameplay-preview-")
    try:
        output = VideoEngine().render_edited_video(
            clip_id, gameplay_crop=game, facecam_crop=camera,
            temporary_output=Path(temporary.name) / "preview.mp4",
            split_ratio=data.get("split_ratio"),
        )
    except (ClipNotFoundError, VideoSourceError, ValueError, FileNotFoundError,
            subprocess.TimeoutExpired, subprocess.CalledProcessError, sqlite3.Error, OSError) as exc:
        temporary.cleanup()
        if isinstance(exc, ClipNotFoundError):
            return _error(str(exc), 404, "clip_not_found")
        if isinstance(exc, VideoSourceError):
            return _error(str(exc), 404, "media_not_found")
        if isinstance(exc, ValueError):
            return _error(str(exc), 400, "invalid_layout")
        if isinstance(exc, FileNotFoundError):
            return _error("FFmpeg ou ffprobe não está disponível.", 503, "ffmpeg_unavailable")
        if isinstance(exc, subprocess.TimeoutExpired):
            return _error("A renderização excedeu o tempo limite.", 504, "render_timeout")
        if isinstance(exc, subprocess.CalledProcessError):
            current_app.logger.error("Falha ao renderizar prévia do clipe %s: %s", clip_id, exc.stderr)
            return _error("Não foi possível renderizar o gameplay.", 422, "render_error")
        current_app.logger.exception("Falha ao preparar prévia do clipe %s", clip_id)
        return _error(f"Não foi possível preparar o vídeo: {exc}", 500, "preview_error")

    def chunks():
        try:
            with output.open("rb") as file:
                while chunk := file.read(1024 * 1024):
                    yield chunk
        finally:
            temporary.cleanup()

    response = Response(chunks(), mimetype="video/mp4")
    response.call_on_close(temporary.cleanup)
    response.headers["Cache-Control"] = "no-store"
    return response


@clips_bp.post("/api/clips/<int:clip_id>/auto-edit")
def auto_edit_clip(clip_id: int) -> tuple[Response, int]:
    """Autoedita um clipe sem exigir que a IA esteja habilitada."""
    data = request.get_json(silent=True) if request.data else {}
    if not isinstance(data, dict):
        return _error("O corpo da requisição deve ser um objeto JSON.", 400, "invalid_request")
    try:
        clip = AutoEditorService().auto_edit_clip(clip_id, data)
        return jsonify({"status": "ok", "data": {"clip": clip}}), 200
    except ClipNotFoundError as exc:
        return _error(str(exc), 404, "clip_not_found")
    except VideoSourceError as exc:
        return _error(str(exc), 404, "media_not_found")
    except AutoEditBusyError as exc:
        return _error(str(exc), 409, "auto_edit_conflict")
    except ValueError as exc:
        return _error(str(exc), 400, "invalid_request")
    except FileNotFoundError:
        return _error("FFmpeg ou ffprobe não está disponível.", 503, "ffmpeg_unavailable")
    except subprocess.TimeoutExpired:
        return _error("A autoedição excedeu o tempo limite.", 504, "auto_edit_timeout")
    except subprocess.CalledProcessError as exc:
        current_app.logger.error("Falha na autoedição do clipe %s: %s", clip_id, exc.stderr)
        return _error("Não foi possível autoeditar o vídeo com FFmpeg.", 422, "auto_edit_error")
    except sqlite3.Error as exc:
        return _error(f"Não foi possível atualizar o clipe: {exc}", 500, "database_error")
    except OSError as exc:
        return _error(f"Não foi possível acessar os arquivos: {exc}", 500, "file_error")


@clips_bp.post("/api/editor/thumbnail/<int:clip_id>")
@clips_bp.post("/api/clips/<int:clip_id>/save-edited")
def save_edited_clip(clip_id: int) -> tuple[Response, int]:
    """Salva o vídeo ou thumbnail final e atualiza o registro do clipe."""
    upload_fields = [field for field in ("video", "thumbnail") if field in request.files]
    if len(upload_fields) != 1:
        return _error(
            "Envie exatamente um arquivo no campo 'video' ou 'thumbnail'.",
            400,
            "invalid_upload",
        )

    field = upload_fields[0]
    if request.path.startswith("/api/editor/thumbnail/") and field != "thumbnail":
        return _error("Envie uma imagem no campo 'thumbnail'.", 400, "invalid_upload")
    uploaded_file = request.files[field]
    if not uploaded_file.filename:
        return _error("O arquivo enviado não possui nome.", 400, "invalid_upload")
    extension = Path(secure_filename(uploaded_file.filename)).suffix.lower()
    allowed_extensions = _VIDEO_EXTENSIONS if field == "video" else _IMAGE_EXTENSIONS
    if extension not in allowed_extensions:
        return _error("A extensão do arquivo não é permitida.", 400, "invalid_extension")

    try:
        with DatabaseManager() as connection:
            clip = connection.execute(
                "SELECT id, title FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
        if clip is None:
            return _error("Clipe não encontrado.", 404, "clip_not_found")

        destination_dir = CLIPS_EDITED_DIR if field == "video" else THUMBS_DIR
        destination_dir.mkdir(parents=True, exist_ok=True)
        file_name = f"clip_{clip_id}_{uuid.uuid4().hex}{extension}"
        destination = destination_dir / file_name
        uploaded_file.save(destination)

        try:
            with DatabaseManager() as connection:
                if field == "thumbnail":
                    connection.execute(
                        "UPDATE clips SET thumbnail_path = ?, thumbnail_is_edited = 1, status = 'edited' WHERE id = ?",
                        (str(destination.resolve()), clip_id),
                    )
                else:
                    connection.execute(
                        "UPDATE clips SET edited_video_path = ?, edited_file_path = ?, status = 'edited' WHERE id = ?",
                        (str(destination.resolve()), str(destination.resolve()), clip_id),
                    )
        except sqlite3.Error:
            destination.unlink(missing_ok=True)
            raise

        return jsonify(
            {
                "status": "ok",
                "data": {
                    "clip_id": clip_id,
                    "status": "edited",
                    "kind": field,
                    "path": str(destination.resolve()),
                    "media_url": _media_url(str(destination.resolve())),
                },
            }
        ), 200
    except sqlite3.Error as exc:
        return _error(f"Não foi possível atualizar o clipe: {exc}", 500, "database_error")
    except OSError as exc:
        return _error(f"Não foi possível salvar o arquivo: {exc}", 500, "file_error")


@clips_bp.get("/media/<path:filename>")
def serve_media(filename: str) -> Response | tuple[Response, int]:
    """Entrega somente arquivos contidos nas pastas de mídia permitidas."""
    normalized_name = filename.replace("\\", "/")
    parts = normalized_name.split("/", 1)
    if len(parts) != 2 or parts[0] not in _MEDIA_DIRECTORIES:
        return _error("Arquivo de mídia não encontrado.", 404, "media_not_found")

    directory = _MEDIA_DIRECTORIES[parts[0]].resolve()
    requested_path = (directory / parts[1]).resolve()
    if not requested_path.is_relative_to(directory):
        return _error("Arquivo de mídia não encontrado.", 404, "media_not_found")

    relative_path = requested_path.relative_to(directory).as_posix()
    try:
        return send_from_directory(directory, relative_path, conditional=True)
    except NotFound:
        return _error("Arquivo de mídia não encontrado.", 404, "media_not_found")
