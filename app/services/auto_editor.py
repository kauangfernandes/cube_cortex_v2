"""Autoedição de clipes com FFmpeg e recursos de IA carregados sob demanda."""

import json
import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from app.database import DatabaseManager
from app.engines.gameplay_frame_composer import display_dimensions, gameplay_filter
from app.engines.video_engine import (
    ClipNotFoundError, VideoSourceError, gameplay_split_filter, normalize_crop,
)
from config import CHUNKS_DIR, CLIPS_EDITED_DIR, CLIPS_RAW_DIR, THUMBS_DIR

logger = logging.getLogger(__name__)


class AutoEditBusyError(RuntimeError):
    """O clipe já está sendo autoeditado ou foi alterado durante a renderização."""


def _ass_time(seconds: float) -> str:
    centiseconds = max(0, round(seconds * 100))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


class AutoEditorService:
    _active: set[int] = set()
    _active_lock = threading.Lock()

    def auto_edit_clip(
        self, clip_id: int, options: dict | None = None, *, expected_gameplay_job_id: str | None = None
    ) -> dict:
        """Autoedita o vídeo original e retorna o dicionário completo atualizado."""
        if not isinstance(clip_id, int) or isinstance(clip_id, bool) or clip_id <= 0:
            raise ValueError("ID do clipe inválido.")
        if options is not None and (not isinstance(options, dict) or options):
            raise ValueError("Opções de autoedição inválidas.")
        with self._active_lock:
            if clip_id in self._active:
                raise AutoEditBusyError("Este clipe já está sendo autoeditado.")
            self._active.add(clip_id)
        try:
            return self._auto_edit(clip_id, expected_gameplay_job_id)
        finally:
            with self._active_lock:
                self._active.discard(clip_id)

    def _auto_edit(self, clip_id: int, expected_gameplay_job_id: str | None = None) -> dict:
        with DatabaseManager() as connection:
            row = connection.execute(
                """SELECT c.*, ch.channel_name, ch.platform AS channel_platform,
                          ch.gameplay_crop_json AS channel_gameplay_crop,
                          ch.facecam_crop_json AS channel_facecam_crop
                   FROM clips c LEFT JOIN channels ch ON ch.id = c.channel_id WHERE c.id = ?""",
                (clip_id,),
            ).fetchone()
            setting = connection.execute(
                "SELECT value FROM app_settings WHERE key = 'ai_enabled'"
            ).fetchone()
        if row is None:
            raise ClipNotFoundError("Clipe não encontrado.")
        if expected_gameplay_job_id is not None and row["gameplay_render_job_id"] != expected_gameplay_job_id:
            raise AutoEditBusyError("Uma nova composição substituiu esta solicitação.")
        if not row["file_path"]:
            raise VideoSourceError("O clipe não possui vídeo original.")
        source = Path(row["file_path"]).resolve()
        if not any(source.is_relative_to(root.resolve()) for root in (CLIPS_RAW_DIR, CLIPS_EDITED_DIR)):
            raise VideoSourceError("O vídeo original não está em uma pasta autorizada.")
        if not source.is_file():
            raise VideoSourceError("O vídeo original não foi encontrado.")
        ai_enabled = setting is not None and setting["value"] == "1"
        warnings: list[str] = []
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height:stream_tags=rotate:stream_side_data=rotation",
             "-of", "json", str(source)],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        try:
            metadata = json.loads(probe.stdout)
            duration = float(metadata["format"]["duration"])
            has_audio = any(stream["codec_type"] == "audio" for stream in metadata["streams"])
        except (ValueError, KeyError, TypeError) as exc:
            raise VideoSourceError("Não foi possível ler os metadados do vídeo.") from exc
        if not math.isfinite(duration) or duration <= 0:
            raise VideoSourceError("A duração do vídeo é inválida.")
        start, end = self._trim_silence(source, duration) if has_audio else (0.0, duration)

        raw_game = row["gameplay_crop_json"]
        raw_camera = row["facecam_crop_json"]
        if not raw_game and not raw_camera:
            raw_game, raw_camera = row["channel_gameplay_crop"], row["channel_facecam_crop"]
        if not row["frame_areas_json"] and bool(raw_game) != bool(raw_camera):
            raise ValueError("O layout gameplay precisa das áreas do jogo e da câmera.")
        if row["frame_areas_json"]:
            video_stream = next((stream for stream in metadata["streams"] if stream["codec_type"] == "video"), None)
            if not video_stream or "width" not in video_stream or "height" not in video_stream:
                raise VideoSourceError("Não foi possível determinar as dimensões do vídeo original.")
            filters = gameplay_filter(json.loads(row["frame_areas_json"]), *display_dimensions(video_stream))
        elif raw_game and raw_camera:
            game, camera = normalize_crop(json.loads(raw_game)), normalize_crop(json.loads(raw_camera))
            filters = gameplay_split_filter(game, camera)
        else:
            face_x = self._detect_face(source, start, end, warnings) if ai_enabled else None
            if face_x is not None:
                filters = (
                    "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
                    f"crop=1080:1920:x='min(max(iw*{face_x}-540,0),iw-1080)':y=(ih-1920)/2,"
                    "setsar=1[base]"
                )
            else:
                filters = (
                    "[0:v]split=2[background][foreground];"
                    "[background]scale=1080:1920:force_original_aspect_ratio=increase,"
                    "crop=1080:1920,boxblur=20:5,setsar=1[blurred];"
                    "[foreground]scale=1080:1920:force_original_aspect_ratio=decrease,setsar=1[front];"
                    "[blurred][front]overlay=(W-w)/2:(H-h)/2[base]"
                )

        CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
        CLIPS_EDITED_DIR.mkdir(parents=True, exist_ok=True)
        THUMBS_DIR.mkdir(parents=True, exist_ok=True)
        identifier = uuid.uuid4().hex
        output = (CLIPS_EDITED_DIR / f"auto_{clip_id}_{identifier}.mp4").resolve()
        cover = (THUMBS_DIR / f"auto_{clip_id}_{identifier}.jpg").resolve()
        needs_cover = not row["thumbnail_path"] or not row["thumbnail_is_edited"]
        cover_used = False
        try:
            with tempfile.TemporaryDirectory(prefix="auto_edit_", dir=CHUNKS_DIR) as workdir:
                directory = Path(workdir)
                subtitle = self._make_subtitles(source, start, end, directory, warnings) if ai_enabled and has_audio else False
                title = " ".join((row["title"] or "").split())[:100] or "Destaque da live"
                (directory / "hook.txt").write_text(title, encoding="utf-8")
                font_option = ""
                if os.name == "nt":
                    font = Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts" / "arialbd.ttf"
                    if font.is_file():
                        shutil.copyfile(font, directory / "font.ttf")
                        font_option = "fontfile=font.ttf:"
                filters += (
                    f";[base]drawtext={font_option}textfile=hook.txt:expansion=none:"
                    "fontsize=52:fontcolor=0x00e5ff:borderw=3:bordercolor=black:"
                    "box=1:boxcolor=black@0.75:boxborderw=18:"
                    "x=(w-text_w)/2:y=h*0.08:enable='lt(t,3)'[hook]"
                )
                filters += ";[hook]ass=subtitles.ass:fontsdir=.[out]" if subtitle else ";[hook]null[out]"
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", str(start), "-i", str(source),
                     "-t", str(end - start), "-filter_complex", filters, "-map", "[out]",
                     "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                     "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(output)],
                    cwd=workdir, check=True, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=max(120, (end - start) * 30),
                )
            if not output.is_file() or output.stat().st_size == 0:
                raise VideoSourceError("A autoedição não produziu um vídeo válido.")
            if needs_cover:
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", str(min(1.0, (end - start) / 2)),
                     "-i", str(output), "-vf", "thumbnail=20,scale=720:-2",
                     "-frames:v", "1", "-update", "1", str(cover)],
                    check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                )
                if not cover.is_file() or cover.stat().st_size == 0:
                    raise VideoSourceError("Não foi possível gerar a capa automática.")

            with DatabaseManager() as connection:
                connection.execute("BEGIN IMMEDIATE")
                current = connection.execute(
                    "SELECT edited_video_path, thumbnail_path, thumbnail_is_edited, frame_areas_json, "
                    "gameplay_render_job_id "
                    "FROM clips WHERE id = ?",
                    (clip_id,),
                ).fetchone()
                if current is None:
                    raise ClipNotFoundError("Clipe não encontrado.")
                if (current["edited_video_path"] != row["edited_video_path"]
                        or current["frame_areas_json"] != row["frame_areas_json"]
                        or current["gameplay_render_job_id"] != row["gameplay_render_job_id"]):
                    raise AutoEditBusyError("O vídeo foi alterado durante a autoedição.")
                cover_used = bool(needs_cover and not current["thumbnail_is_edited"]
                                  and current["thumbnail_path"] == row["thumbnail_path"])
                connection.execute(
                    "UPDATE clips SET edited_video_path = ?, edited_file_path = ?, thumbnail_path = ?, "
                    "status = CASE WHEN status = 'published' THEN status ELSE 'edited' END WHERE id = ?",
                    (str(output), str(output), str(cover) if cover_used else current["thumbnail_path"], clip_id),
                )
        except (OSError, sqlite3.Error, subprocess.SubprocessError, VideoSourceError, ClipNotFoundError, AutoEditBusyError):
            output.unlink(missing_ok=True)
            cover.unlink(missing_ok=True)
            raise

        if needs_cover and not cover_used:
            try:
                cover.unlink(missing_ok=True)
            except OSError:
                logger.exception("Não foi possível remover a capa temporária %s", cover)

        from app.routes.clips_routes import _clip_rows, _serialize_clip

        with DatabaseManager() as connection:
            rows = _clip_rows(connection, "WHERE c.id = ?", (clip_id,))
        if not rows:
            raise ClipNotFoundError("Clipe não encontrado.")
        clip = _serialize_clip(rows[0])
        clip["auto_edit_warnings"] = warnings
        return clip

    @staticmethod
    def _trim_silence(source: Path, duration: float) -> tuple[float, float]:
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(source), "-vn",
             "-af", "silencedetect=noise=-35dB:d=1.2", "-f", "null", "-"],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(60, duration * 4),
        )
        events = re.findall(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?)", result.stderr)
        intervals = []
        silence_start = None
        for kind, raw in events:
            value = max(0.0, min(duration, float(raw)))
            if kind == "start":
                silence_start = value
            elif silence_start is not None:
                intervals.append((silence_start, value))
                silence_start = None
        if silence_start is not None:
            intervals.append((silence_start, duration))
        start, end = 0.0, duration
        for left, right in intervals:
            if right - left < 1.2:
                continue
            if left <= 0.05:
                start = right
            if right >= duration - 0.05:
                end = left
        if end - start < 0.1:
            logger.info("Clipe inteiramente silencioso; intervalo original preservado.")
            return 0.0, duration
        return start, end

    @staticmethod
    def _detect_face(source: Path, start: float, end: float, warnings: list[str]) -> float | None:
        try:
            import cv2
            if not hasattr(cv2, "CascadeClassifier") or not hasattr(cv2, "data"):
                logger.warning("OpenCV incompleto para a detecção facial.")
                warnings.append("Detecção facial indisponível; usado fundo desfocado.")
                return None
            capture = cv2.VideoCapture(str(source))
            try:
                if not capture.isOpened():
                    raise OSError("Não foi possível abrir o vídeo com OpenCV.")
                classifier = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
                if classifier.empty():
                    raise OSError("Classificador facial do OpenCV indisponível.")
                largest = None
                for timestamp in (start, (start + end) / 2, max(start, end - 0.1)):
                    capture.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
                    ok, frame = capture.read()
                    if not ok:
                        continue
                    for x, _y, width, height in classifier.detectMultiScale(
                        cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), scaleFactor=1.1, minNeighbors=5,
                    ):
                        area = int(width) * int(height)
                        if largest is None or area > largest[0]:
                            largest = (area, (float(x) + float(width) / 2) / frame.shape[1])
                return largest[1] if largest else None
            finally:
                capture.release()
        except Exception as exc:
            logger.warning("Detecção facial indisponível: %s", exc)
            warnings.append("Detecção facial indisponível; usado fundo desfocado.")
            return None

    @staticmethod
    def _make_subtitles(source: Path, start: float, end: float, directory: Path, warnings: list[str]) -> bool:
        from app.services.ai_manager import AIManager, AIDisabledError

        try:
            model = AIManager().get_whisper_model("lite")
            words = []
            with AIManager._whisper_audio(source) as audio:
                segments, _ = model.transcribe(audio, word_timestamps=True)
                for segment in segments:
                    for word in segment.words or []:
                        left = max(start, float(word.start))
                        right = min(end, float(word.end))
                        text = str(word.word).strip().replace("\\", "").replace("{", "(").replace("}", ")")
                        if text and math.isfinite(left) and math.isfinite(right) and right > left:
                            words.append((left - start, right - start, text))
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError,
                subprocess.SubprocessError, AIDisabledError) as exc:
            logger.warning("Legendas automáticas indisponíveis: %s", exc)
            warnings.append("Transcrição indisponível; vídeo gerado sem legendas.")
            return False
        if not words:
            warnings.append("Nenhuma palavra transcrita para gerar legendas.")
            return False
        header = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
            "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Arial,62,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
            "-1,0,0,0,100,100,0,0,1,5,2,2,80,80,250,1\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )
        events = []
        for offset in range(0, len(words), 4):
            group = words[offset:offset + 4]
            text = " ".join(item[2] for item in group).replace("\n", " ").replace("\r", " ")
            events.append(f"Dialogue: 0,{_ass_time(group[0][0])},{_ass_time(group[-1][1])},Default,,0,0,0,,{text}\n")
        (directory / "subtitles.ass").write_text(header + "".join(events), encoding="utf-8")
        return True
