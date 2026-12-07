"""Persistência e composição dos layouts associados a capturas."""

import json
import sqlite3
import uuid
from pathlib import Path

from app.database import DatabaseManager
from app.engines.gameplay_frame_composer import compose_gameplay_video, normalize_frame_areas
from config import CLIPS_EDITED_DIR, CLIPS_RAW_DIR


def normalize_channel_layout(value: object) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("enabled"), bool):
        raise ValueError("O layout deve informar enabled como booleano.")
    areas = normalize_frame_areas(value)
    areas.pop("capture_style")
    return {"enabled": value["enabled"], **areas}


def channel_frame_areas(connection: sqlite3.Connection, channel_id: int) -> dict | None:
    row = connection.execute(
        "SELECT gameplay_layout_json FROM channels WHERE id = ?", (channel_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Canal não encontrado.")
    if not row["gameplay_layout_json"]:
        return None
    layout = normalize_channel_layout(json.loads(row["gameplay_layout_json"]))
    return normalize_frame_areas(layout) if layout["enabled"] else None


def compose_clip(clip_id: int, expected_areas: str | None = None, job_id: str | None = None) -> Path:
    """Renderiza do original e vincula a saída somente se o clipe não mudou."""
    with DatabaseManager() as connection:
        row = connection.execute(
            "SELECT file_path, edited_video_path, layout_video_path, frame_areas_json, gameplay_render_job_id "
            "FROM clips WHERE id = ?",
            (clip_id,),
        ).fetchone()
    if row is None:
        raise LookupError("Clipe não encontrado.")
    if not row["file_path"] or not row["frame_areas_json"]:
        raise ValueError("O clipe precisa de vídeo original e áreas de gameplay.")
    if expected_areas is not None and row["frame_areas_json"] != expected_areas:
        raise RuntimeError("As áreas do clipe foram alteradas antes da composição.")
    if job_id is not None and row["gameplay_render_job_id"] != job_id:
        raise RuntimeError("Uma nova composição substituiu esta solicitação.")
    source = Path(row["file_path"]).resolve()
    if not source.is_relative_to(CLIPS_RAW_DIR.resolve()) or not source.is_file():
        raise ValueError("O vídeo original não está disponível na pasta de capturas.")
    areas = normalize_frame_areas(json.loads(row["frame_areas_json"]))
    output = CLIPS_EDITED_DIR / f"gameplay_{clip_id}_{uuid.uuid4().hex}.mp4"
    compose_gameplay_video(source, output, areas)
    try:
        with DatabaseManager() as connection:
            result = connection.execute(
                """UPDATE clips SET layout_video_path = ?, layout_preset_json = ?,
                   edited_video_path = CASE WHEN edited_video_path IS NULL OR edited_video_path IS layout_video_path
                                            THEN ? ELSE edited_video_path END,
                   edited_file_path = CASE WHEN edited_video_path IS NULL OR edited_video_path IS layout_video_path
                                           THEN ? ELSE edited_file_path END,
                   status = CASE WHEN status = 'published' THEN status ELSE 'edited' END
                   WHERE id = ? AND file_path = ? AND edited_video_path IS ? AND layout_video_path IS ?
                     AND frame_areas_json = ?
                     AND gameplay_render_job_id IS ?""",
                (str(output.resolve()), row["frame_areas_json"], str(output.resolve()), str(output.resolve()),
                 clip_id, row["file_path"], row["edited_video_path"], row["layout_video_path"],
                 row["frame_areas_json"], row["gameplay_render_job_id"]),
            )
            if result.rowcount != 1:
                raise RuntimeError("O clipe mudou durante a composição; tente novamente.")
    except (sqlite3.Error, OSError, RuntimeError):
        output.unlink(missing_ok=True)
        raise
    return output
