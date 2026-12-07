"""Remoção transacional dos arquivos de clipes, preservando referências compartilhadas."""

import os
import sqlite3
import uuid
from pathlib import Path

from flask import current_app


def stage_clip_files(connection: sqlite3.Connection, clips: list[sqlite3.Row],
                     roots: tuple[Path, ...], backups: list[tuple[Path, Path]]) -> None:
    columns = ("file_path", "edited_video_path", "layout_video_path", "thumbnail_path")
    roots = tuple(root.resolve() for root in roots)
    paths: set[Path] = set()
    ids = {int(clip["id"]) for clip in clips}
    for clip in clips:
        for column in columns:
            if not clip[column]:
                continue
            source = Path(clip[column])
            resolved = source.resolve()
            if source.is_symlink() or not any(resolved != root and resolved.is_relative_to(root) for root in roots):
                raise ValueError(f"Caminho de clipe não autorizado: {source}")
            if resolved.exists() and not resolved.is_file():
                raise ValueError(f"Caminho de clipe não é um arquivo: {source}")
            if resolved.exists():
                paths.add(resolved)
    for other in connection.execute("SELECT id, file_path, edited_video_path, layout_video_path, thumbnail_path FROM clips"):
        if int(other["id"]) in ids:
            continue
        for column in columns:
            if other[column]:
                paths.discard(Path(other[column]).resolve())
    for path in sorted(paths):
        backup = path.with_name(f".{path.name}.{uuid.uuid4().hex}.delete-backup")
        os.link(path, backup)
        backups.append((path, backup))
    for path, _backup in backups:
        path.unlink()


def restore_clip_files(backups: list[tuple[Path, Path]]) -> list[str]:
    failed = []
    for path, backup in reversed(backups):
        try:
            if path.exists():
                backup.unlink(missing_ok=True)
            else:
                os.replace(backup, path)
        except OSError:
            current_app.logger.exception("Falha ao restaurar arquivo de clipe: %s", backup)
            failed.append(str(backup))
    return failed


def cleanup_clip_backups(backups: list[tuple[Path, Path]]) -> list[str]:
    failed = []
    for _path, backup in backups:
        try:
            backup.unlink()
        except OSError:
            current_app.logger.exception("Falha ao apagar cópia temporária de clipe: %s", backup)
            failed.append(str(backup))
    return failed
