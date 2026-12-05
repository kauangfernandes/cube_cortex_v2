"""Composição vertical de áreas normalizadas de câmera e gameplay."""

import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

from app.engines.frame_geometry import normalize_crop


def normalize_frame_areas(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Informe as áreas de câmera e gameplay.")
    camera = normalize_crop(value.get("cam_rect"))
    gameplay = normalize_crop(value.get("gameplay_rect"))
    ratio = value.get("split_ratio", 0.35)
    if (isinstance(ratio, bool) or not isinstance(ratio, (int, float))
            or not math.isfinite(ratio) or not 0 < ratio < 1):
        raise ValueError("A proporção da câmera deve estar entre 0 e 1.")

    def compact(crop: dict) -> dict:
        return {"x": crop["x"], "y": crop["y"], "w": crop["width"], "h": crop["height"]}

    return {
        "capture_style": "gameplay",
        "cam_rect": compact(camera),
        "gameplay_rect": compact(gameplay),
        "split_ratio": float(ratio),
    }


def crop_pixels(rect: object, width: int, height: int) -> tuple[int, int, int, int]:
    """Converte a área relativa para largura, altura, x e y de crop."""
    crop = normalize_crop(rect)
    if (isinstance(width, bool) or not isinstance(width, int) or width <= 0
            or isinstance(height, bool) or not isinstance(height, int) or height <= 0):
        raise ValueError("Dimensões de vídeo inválidas.")
    x = min(width - 1, int(crop["x"] * width))
    y = min(height - 1, int(crop["y"] * height))
    w = min(width - x, max(1, int(crop["width"] * width)))
    h = min(height - y, max(1, int(crop["height"] * height)))
    return w, h, x, y


def display_dimensions(stream: dict) -> tuple[int, int]:
    width, height = stream["width"], stream["height"]
    rotation = next(
        (item["rotation"] for item in stream.get("side_data_list", []) if "rotation" in item),
        stream.get("tags", {}).get("rotate", 0),
    )
    angle = float(rotation)
    if not math.isfinite(angle):
        raise ValueError("Rotação de vídeo inválida.")
    if round(angle) % 90:
        raise ValueError("Rotação do vídeo não suportada para selecionar as áreas.")
    if round(angle) % 180 == 90:
        width, height = height, width
    return width, height


def gameplay_filter(frame_areas: object, width: int, height: int) -> str:
    areas = normalize_frame_areas(frame_areas)
    camera_height = max(2, min(1918, round(1920 * areas["split_ratio"] / 2) * 2))

    def area_filter(rect: dict, output_height: int) -> str:
        w, h, x, y = crop_pixels(rect, width, height)
        if w < 2 or h < 2:
            raise ValueError("As áreas selecionadas são pequenas demais para o vídeo.")
        return (
            f"crop={w}:{h}:{x}:{y}:exact=1,"
            f"scale=iw*sar:ih,setsar=1,scale=1080:{output_height}:force_original_aspect_ratio=increase,"
            f"crop=1080:{output_height},setsar=1"
        )

    return (
        "[0:v]split=2[cam_source][game_source];"
        f"[cam_source]{area_filter(areas['cam_rect'], camera_height)}[camera];"
        f"[game_source]{area_filter(areas['gameplay_rect'], 1920 - camera_height)}[game];"
        "[camera][game]vstack=inputs=2[base]"
    )


def compose_gameplay_video(source: Path, output: Path, frame_areas: object) -> Path:
    """Renderiza uma nova saída sem modificar o original ou sobrescrever arquivos."""
    source = source.resolve()
    output = output.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Vídeo original não encontrado: {source}")
    if output.exists():
        raise FileExistsError(f"Arquivo de saída já existe: {output}")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:stream_tags=rotate:stream_side_data=rotation", "-of", "json", str(source)],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    try:
        stream = json.loads(probe.stdout)["streams"][0]
        filters = gameplay_filter(frame_areas, *display_dimensions(stream))
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError("Não foi possível determinar as dimensões do vídeo ou validar as áreas.") from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gameplay-", dir=output.parent) as directory:
        temporary = Path(directory) / "output.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(source),
             "-filter_complex", filters, "-map", "[base]", "-map", "0:a:0?",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-movflags", "+faststart", str(temporary)],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
        )
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError("FFmpeg não gerou o vídeo vertical.")
        os.link(temporary, output)
    return output
