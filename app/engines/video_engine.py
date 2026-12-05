"""Cortes manuais e fatiamento de vídeos/VODs com FFmpeg."""

import json
import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import TypedDict

from app.database import DatabaseManager
from app.engines.frame_geometry import Crop, normalize_crop
from app.engines.gameplay_frame_composer import display_dimensions, gameplay_filter, normalize_frame_areas
from app.providers.instagram_provider import InstagramProvider
from app.services.ai_manager import AIManager
from config import (
    CHUNKS_DIR, CLIPS_EDITED_DIR, CLIPS_RAW_DIR, MAX_VOD_DURATION_BEFORE_SPLIT,
    VOD_CHUNK_SECONDS,
)

logger = logging.getLogger(__name__)


class ClipNotFoundError(LookupError):
    """O clipe solicitado não existe mais."""


class VideoSourceError(ValueError):
    """O vídeo do clipe não está disponível ou autorizado."""


def gameplay_split_filter(game: Crop, camera: Crop) -> str:
    def crop_filter(area: Crop, height: int) -> str:
        return (
            f"crop=iw*{area['width']}:ih*{area['height']}:"
            f"iw*{area['x']}:ih*{area['y']},setsar=1,"
            f"scale=1080:{height}:force_original_aspect_ratio=increase,"
            f"crop=1080:{height},setsar=1"
        )

    return (
        "[0:v]split=2[cam_source][game_source];"
        f"[cam_source]{crop_filter(camera, 640)}[camera];"
        f"[game_source]{crop_filter(game, 1280)}[game];"
        "[camera][game]vstack=inputs=2[base]"
    )


class VodChunk(TypedDict):
    """Intervalo de tempo planejado para uma parte do VOD."""

    part: int
    start: float
    end: float
    duration: float


class VideoEngine:
    """Processa vídeos sem dependência de módulos de inteligência artificial."""

    def compose_gameplay_split_video(
        self, clip_id: int, gameplay_crop: dict, facecam_crop: dict,
        trim_start: float = 0, trim_end: float | None = None, overlay_text: str = "",
    ) -> Path:
        """Renderiza câmera e gameplay empilhados no formato vertical."""
        return self.render_edited_video(
            clip_id, gameplay_crop=gameplay_crop, facecam_crop=facecam_crop,
            trim_start=trim_start, trim_end=trim_end, overlay_text=overlay_text,
        )

    def render_edited_video(
        self, clip_id: int, *, gameplay_crop: object = None,
        facecam_crop: object = None, trim_start: float = 0,
        trim_end: float | None = None, overlay_text: str = "",
        vertical: bool = True, volume: float = 1, use_edited_source: bool = False,
        temporary_output: Path | None = None, split_ratio: float | None = None,
    ) -> Path:
        """Renderiza o vídeo e atualiza o clipe, exceto para uma saída temporária."""
        if (gameplay_crop is None) != (facecam_crop is None):
            raise ValueError("Informe as áreas de gameplay e câmera juntas.")
        game = normalize_crop(gameplay_crop) if gameplay_crop is not None else None
        camera = normalize_crop(facecam_crop) if facecam_crop is not None else None
        if game and not vertical:
            raise ValueError("O layout gameplay requer formato vertical.")
        if split_ratio is not None and not game:
            raise ValueError("A proporção requer as áreas de gameplay e câmera.")
        frame_areas = (normalize_frame_areas({
            "cam_rect": camera, "gameplay_rect": game, "split_ratio": split_ratio,
        }) if split_ratio is not None else None)
        for value in (trim_start, volume):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or value < 0 or value > 1e9 or not math.isfinite(value)):
                raise ValueError("Intervalo ou volume inválido.")
        if trim_end is not None and (isinstance(trim_end, bool) or not isinstance(trim_end, (int, float))
                                     or trim_end < 0 or trim_end > 1e9 or not math.isfinite(trim_end)):
            raise ValueError("Intervalo ou volume inválido.")
        if trim_start < 0 or (trim_end is not None and trim_end <= trim_start):
            raise ValueError("O intervalo do corte é inválido.")
        if not 0 <= volume <= 1:
            raise ValueError("O volume deve estar entre 0 e 1.")
        if not isinstance(overlay_text, str) or len(overlay_text) > 120 or "\x00" in overlay_text:
            raise ValueError("O texto deve conter até 120 caracteres.")
        if not isinstance(vertical, bool) or not isinstance(use_edited_source, bool):
            raise ValueError("Formato ou origem de vídeo inválidos.")

        with DatabaseManager() as connection:
            clip = connection.execute(
                "SELECT file_path, edited_video_path FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
        if clip is None:
            raise ClipNotFoundError("Clipe não encontrado.")
        source = clip["edited_video_path"] if use_edited_source else clip["file_path"]
        if not source:
            raise VideoSourceError("O vídeo de origem solicitado não está disponível.")
        source_path = Path(source).resolve()
        if not any(source_path.is_relative_to(root.resolve()) for root in (CLIPS_RAW_DIR, CLIPS_EDITED_DIR)):
            raise VideoSourceError("O vídeo de origem não está em uma pasta autorizada.")
        if not source_path.is_file():
            raise VideoSourceError("O vídeo de origem não foi encontrado.")

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height:stream_tags=rotate:stream_side_data=rotation",
             "-of", "json", str(source_path)],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        try:
            metadata = json.loads(probe.stdout)
            duration = float(metadata["format"]["duration"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise VideoSourceError("Não foi possível determinar a duração do vídeo.") from exc
        if not math.isfinite(duration) or duration <= 0 or trim_start >= duration:
            raise ValueError("O intervalo do corte ultrapassa a duração do vídeo.")
        if trim_end is not None and trim_end > duration + 0.05:
            raise ValueError("O intervalo do corte ultrapassa a duração do vídeo.")
        end = min(trim_end, duration) if trim_end is not None else duration

        if frame_areas:
            video_stream = next((stream for stream in metadata.get("streams", [])
                                 if stream.get("codec_type") == "video"), None)
            if not video_stream or "width" not in video_stream or "height" not in video_stream:
                raise VideoSourceError("Não foi possível determinar as dimensões do vídeo.")
            filters = gameplay_filter(frame_areas, *display_dimensions(video_stream))
        elif game and camera:
            filters = gameplay_split_filter(game, camera)
        elif vertical:
            filters = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[base]"
        else:
            filters = "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1[base]"
        if temporary_output is None:
            CLIPS_EDITED_DIR.mkdir(parents=True, exist_ok=True)
            output = (CLIPS_EDITED_DIR / f"clip_{clip_id}_{uuid.uuid4().hex}.mp4").resolve()
        else:
            output = temporary_output
        try:
            with tempfile.TemporaryDirectory(prefix="cube-render-") as workdir:
                if overlay_text:
                    (Path(workdir) / "caption.txt").write_text(overlay_text, encoding="utf-8")
                    font_option = ""
                    if os.name == "nt":
                        font = Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts" / "arialbd.ttf"
                        if font.is_file():
                            shutil.copyfile(font, Path(workdir) / "font.ttf")
                            font_option = "fontfile=font.ttf:"
                    filters += (f";[base]drawtext={font_option}textfile=caption.txt:expansion=none:"
                                "fontsize=49:fontcolor=white:borderw=5:bordercolor=black:"
                                "x=(w-text_w)/2:y=h*0.92-text_h[out]")
                else:
                    filters += ";[base]null[out]"
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", str(trim_start),
                     "-i", str(source_path), "-t", str(end - trim_start), "-filter_complex", filters,
                     "-map", "[out]", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac",
                     "-af", f"volume={volume}", "-movflags", "+faststart", str(output)],
                    cwd=workdir, check=True, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=max(120, (end - trim_start) * 30),
                )
            if not output.is_file() or output.stat().st_size == 0:
                raise VideoSourceError("O FFmpeg não gerou um vídeo válido.")
            if temporary_output is not None:
                return output
            with DatabaseManager() as connection:
                if game and camera:
                    if frame_areas:
                        result = connection.execute(
                            "UPDATE clips SET edited_video_path = ?, edited_file_path = ?, status = 'edited', "
                            "gameplay_crop_json = ?, facecam_crop_json = ?, frame_areas_json = ? WHERE id = ?",
                            (str(output), str(output), json.dumps(game), json.dumps(camera),
                             json.dumps(frame_areas), clip_id),
                        )
                    else:
                        result = connection.execute(
                            "UPDATE clips SET edited_video_path = ?, edited_file_path = ?, status = 'edited', "
                            "gameplay_crop_json = ?, facecam_crop_json = ? WHERE id = ?",
                            (str(output), str(output), json.dumps(game), json.dumps(camera), clip_id),
                        )
                else:
                    result = connection.execute(
                        "UPDATE clips SET edited_video_path = ?, edited_file_path = ?, status = 'edited' WHERE id = ?",
                        (str(output), str(output), clip_id),
                    )
                if result.rowcount == 0:
                    raise ClipNotFoundError("Clipe não encontrado.")
        except (OSError, sqlite3.Error, subprocess.SubprocessError, VideoSourceError, ClipNotFoundError):
            output.unlink(missing_ok=True)
            raise
        return output

    def plan_vod_chunks(self, duration_seconds: int) -> list[VodChunk]:
        """Planeja partes iguais quando um VOD excede o limite configurado."""
        if duration_seconds < 0:
            raise ValueError("A duração do VOD não pode ser negativa.")
        if duration_seconds <= MAX_VOD_DURATION_BEFORE_SPLIT:
            return []

        num_parts = math.ceil(duration_seconds / VOD_CHUNK_SECONDS)
        part_duration = duration_seconds / num_parts
        return [
            {
                "part": part,
                "start": (part - 1) * part_duration,
                "end": part * part_duration,
                "duration": part_duration,
            }
            for part in range(1, num_parts + 1)
        ]

    def split_video_file(self, input_path: Path, duration_seconds: int) -> list[Path]:
        """Divide um VOD longo em arquivos sem recodificar o vídeo."""
        chunks = self.plan_vod_chunks(duration_seconds)
        if not chunks:
            return [input_path]
        if not input_path.is_file():
            raise FileNotFoundError(f"Arquivo de vídeo não encontrado: {input_path}")

        CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
        output_paths: list[Path] = []
        suffix = input_path.suffix or ".mp4"
        for chunk in chunks:
            output_path = CHUNKS_DIR / f"{input_path.stem}_part_{chunk['part']:03d}{suffix}"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    str(chunk["start"]),
                    "-i",
                    str(input_path),
                    "-t",
                    str(chunk["duration"]),
                    "-c",
                    "copy",
                    str(output_path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            output_paths.append(output_path)
        return output_paths

    def create_manual_clip(
        self,
        source_url: str,
        source_type: str,
        title: str,
        start_sec: int,
        end_sec: int,
        channel_id: int | None = None,
    ) -> dict[str, int | str | float]:
        """Gera um corte via FFmpeg e registra-o como capturado no SQLite."""
        if source_type not in {"live", "vod"}:
            raise ValueError("source_type deve ser 'live' ou 'vod'.")
        if not source_url.strip():
            raise ValueError("source_url não pode estar vazio.")
        if start_sec < 0 or end_sec <= start_sec:
            raise ValueError("O intervalo do corte é inválido.")

        CLIPS_RAW_DIR.mkdir(parents=True, exist_ok=True)
        safe_title = re.sub(r"[^a-zA-Z0-9_-]+", "_", title.strip()).strip("_") or "clip"
        output_path = CLIPS_RAW_DIR / f"{safe_title[:60]}_{uuid.uuid4().hex[:8]}.mp4"
        duration = end_sec - start_sec
        instagram = False
        if channel_id is not None:
            with DatabaseManager() as connection:
                channel = connection.execute("SELECT platform FROM channels WHERE id = ?", (channel_id,)).fetchone()
                instagram = channel is not None and channel["platform"] == "instagram"
        codecs = (["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart"]
                  if instagram else ["-c", "copy"])
        provider = InstagramProvider()
        if instagram and provider.can_handle(source_url):
            provider.baixar_midia(source_url, output_path, start_sec, duration)
        else:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-ss", str(start_sec), "-i", source_url,
                    "-t", str(duration), *codecs, str(output_path),
                ],
                check=True, capture_output=True, text=True,
            )

        try:
            viral_score = AIManager().score_clip(output_path, duration)
        except (OSError, RuntimeError, ValueError, AttributeError, sqlite3.Error,
                subprocess.SubprocessError) as exc:
            logger.warning("Não foi possível pontuar o corte manual: %s", exc)
            viral_score = 0.0
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with DatabaseManager() as connection:
            cursor = connection.execute(
                """
                INSERT INTO clips (
                    channel_id, source_type, source_url, title, file_path,
                    duration_seconds, status, viral_score, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'captured', ?, ?)
                """,
                (
                    channel_id,
                    source_type,
                    source_url,
                    title,
                    str(output_path),
                    duration,
                    viral_score,
                    created_at,
                ),
            )
            clip_id = int(cursor.lastrowid)

        return {
            "id": clip_id,
            "source_type": source_type,
            "title": title,
            "file_path": str(output_path),
            "duration_seconds": duration,
            "status": "captured",
            "viral_score": viral_score,
            "created_at": created_at,
        }
