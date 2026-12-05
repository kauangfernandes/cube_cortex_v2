"""Configurações e caminhos locais do Cube Cortex v2."""

from pathlib import Path
import sys

BASE_DIR: Path = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
STORAGE_DIR: Path = BASE_DIR / "storage"
DB_PATH: Path = STORAGE_DIR / "cube_cortex_v2.db"
CLIPS_RAW_DIR: Path = STORAGE_DIR / "clips_raw"
CLIPS_EDITED_DIR: Path = STORAGE_DIR / "clips_edited"
THUMBS_DIR: Path = STORAGE_DIR / "thumbnails"
CHUNKS_DIR: Path = STORAGE_DIR / "temp_chunks"

for directory in (
    STORAGE_DIR,
    CLIPS_RAW_DIR,
    CLIPS_EDITED_DIR,
    THUMBS_DIR,
    CHUNKS_DIR,
):
    directory.mkdir(parents=True, exist_ok=True)

MAX_VOD_DURATION_BEFORE_SPLIT: int = 3600
VOD_CHUNK_SECONDS: int = 1200
LIVE_HIGHLIGHT_SCORE_THRESHOLD: float = 0.72
