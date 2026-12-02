"""Pontuação heurística de clipes com sinais opcionais e pesos redistribuídos."""

from __future__ import annotations

import array
import json
import logging
import math
import re
import statistics
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

WEIGHTS = {"audio_score": 0.30, "semantic_score": 0.35, "visual_score": 0.20, "chat_score": 0.15}
TERMS = {
    "Humor/Fail": ("kkkk", "risada", "engraçado", "engracado", "fail", "errou", "zoeira", "piada", "trollou", "vacilou"),
    "Jogada/Clutch": ("clutch", "gg", "vitória", "vitoria", "ganhei", "venceu", "gol", "jogada", "insano", "amassou"),
    "Reação/Susto": ("susto", "assustou", "nossa", "caramba", "mds", "meu deus", "surpresa", "inacreditável", "eita"),
    "Opinião/Papo": ("acho", "opinião", "opiniao", "acredito", "concordo", "discordo", "porque", "sinceramente"),
}


def weighted_score(scores: dict[str, float | None]) -> float:
    available = {key: value for key, value in scores.items()
                 if key in WEIGHTS and value is not None and math.isfinite(value)}
    if not available:
        raise ValueError("Nenhum sinal disponível para pontuar o clipe.")
    total = sum(WEIGHTS[key] for key in available)
    return round(sum(max(0.0, min(10.0, value)) * WEIGHTS[key]
                     for key, value in available.items()) / total, 1)


def audio_envelope(path: Path) -> list[float]:
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
         "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
        check=True, capture_output=True, timeout=120,
    )
    samples = array.array("h")
    samples.frombytes(result.stdout)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        raise ValueError("O FFmpeg não retornou amostras de áudio.")
    window = 2000
    return [math.sqrt(sum(sample * sample for sample in samples[offset:offset + window])
                      / len(samples[offset:offset + window])) / 32768
            for offset in range(0, len(samples), window)]


def score_audio(envelope: list[float], duration: float) -> tuple[float, float | None, float | None, float]:
    if not envelope:
        raise ValueError("A análise de áudio exige amostras.")
    peak = max(envelope)
    threshold = max(0.008, peak * 0.08)
    active = [index for index, value in enumerate(envelope) if value >= threshold]
    if not active:
        return 0.0, None, None, min(duration, 3.0)
    first, last = active[0] * 0.25, min(duration, (active[-1] + 1) * 0.25)
    active_fraction = len(active) / len(envelope)
    median = statistics.median(envelope)
    sudden = sum(value > max(0.04, median * 2.5) for value in envelope) / len(envelope)
    dynamics = min(1.0, statistics.pstdev(envelope) / 0.08)
    score = 2.5 * active_fraction + 2.5 * min(peak / 0.15, 1) + 2 * dynamics + 2 * min(sudden * 8, 1)
    score += 1 if first < 1 else max(0.0, 1 - first / 3)
    trim_start = round(max(0.0, first - 0.25), 2) if first >= 1.0 else 0.0
    trim_end = round(min(duration, last + 0.25), 2) if duration - last >= 1.0 else duration
    if trim_end - trim_start < 1.0:
        trim_start, trim_end = 0.0, duration
    return round(min(10.0, score), 1), trim_start, trim_end, min(first, 3.0)


def score_semantics(segments: list[dict[str, Any]], duration: float, silent_start: float) -> tuple[float | None, str]:
    text = " ".join(str(segment.get("text", "")).strip() for segment in segments).strip()
    lowered = text.casefold()
    counts = {category: sum(len(re.findall(r"(?<!\w)" + re.escape(term) + r"(?!\w)", lowered))
                            for term in terms) for category, terms in TERMS.items()}
    counts["Humor/Fail"] += len(re.findall(r"\bk{3,}\b", lowered)) - len(re.findall(r"\bkkkk\b", lowered))
    category = max(counts, key=counts.get) if max(counts.values(), default=0) else "Destaque Geral"
    if not text:
        return None, category
    hook_words = sum(len(re.findall(r"\w+", str(segment.get("text", ""))))
                     for segment in segments
                     if isinstance(segment.get("start"), (int, float)) and segment["start"] < 3)
    density = min(len(re.findall(r"\w+", text)) / max(duration, 1) / 2.5, 1)
    hook = min(hook_words / 8, 1) * max(0.0, 1 - silent_start / 3)
    impact = min(sum(counts.values()) / 3, 1)
    punctuation = min((text.count("!") + text.count("?")) / 2, 1)
    second_half = lowered[len(lowered) // 2:]
    climax = any(term in second_half for terms in TERMS.values() for term in terms)
    arc = 1.0 if len(segments) >= 2 and climax else 0.4 if len(segments) >= 2 else 0.0
    return round(min(10.0, 3 * hook + 2 * density + 2 * impact + punctuation + 2 * arc), 1), category


def score_visual(path: Path, profile: str) -> float | None:
    if profile == "lite":
        return None
    try:
        import cv2
    except ImportError as exc:
        logger.warning("OpenCV indisponível para pontuação visual: %s", exc)
        return None
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise ValueError("Não foi possível abrir o vídeo para análise visual.")
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if not math.isfinite(fps) or fps <= 0 or count <= 0:
            raise ValueError("FPS ou duração indisponíveis para análise visual.")
        sample_fps = 2 if profile == "balanced" else 5
        step = max(1, round(fps / sample_fps), math.ceil(count / 180))
        differences = []
        previous = None
        for frame_index in range(0, count, step):
            capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
            ok, frame = capture.read()
            if not ok:
                continue
            gray = cv2.cvtColor(cv2.resize(frame, (96, 54)), cv2.COLOR_BGR2GRAY)
            if previous is not None:
                differences.append(float(cv2.mean(cv2.absdiff(previous, gray))[0]))
            previous = gray
        if not differences:
            raise ValueError("Quadros insuficientes para análise visual.")
        return round(min(10.0, statistics.mean(differences) / 3 + max(differences) / 25), 1)
    except (ValueError, RuntimeError, cv2.error) as exc:
        logger.warning("Análise visual indisponível: %s", exc)
        return None
    finally:
        capture.release()


def score_chat(signals: dict[str, Any] | None) -> float | None:
    if signals is None:
        return None
    duration = float(signals["duration_seconds"])
    count = int(signals["message_count"])
    reactions = int(signals["reaction_count"])
    peak = int(signals["peak_per_second"])
    if duration <= 0 or min(count, reactions, peak) < 0:
        raise ValueError("Sinais de chat inválidos.")
    return round(min(10.0, 4 * min(count / duration / 2, 1)
                     + 3 * min(peak / 5, 1) + 3 * min(reactions / max(count, 1), 1)), 1)


def suggest_title(title: str, channel: str, speech: str) -> str:
    excerpt = re.split(r"(?<=[.!?])\s+", " ".join(speech.split()), maxsplit=1)[0].strip()
    candidate = excerpt or " ".join(title.split()) or f"Momento de {channel or 'Canal'}"
    return candidate[:100].rstrip()


def local_metadata(segments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Usa apenas um modelo Ollama já carregado; nunca inicia um modelo pesado."""
    speech = " ".join(str(segment.get("text", "")) for segment in segments)
    if not speech.strip():
        return None
    hook = " ".join(str(segment.get("text", "")) for segment in segments
                    if isinstance(segment.get("start"), (int, float)) and segment["start"] < 3)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:11434/api/ps", timeout=0.5) as response:
            models = json.load(response).get("models", [])
        if not models:
            return None
        model = models[0].get("name")
        if not isinstance(model, str) or not model:
            raise ValueError("Modelo Ollama ativo inválido.")
        payload = json.dumps({
            "model": model, "stream": False, "format": "json",
            "prompt": ("Analise o trecho em português e responda apenas JSON com title (título curto), "
                       "semantic_score (número de 0 a 10 para gancho, ritmo e desfecho), "
                       "category (uma de Humor/Fail, Jogada/Clutch, Reação/Susto, Opinião/Papo, Destaque Geral). "
                       f"Fala nos primeiros 3 segundos: {hook[:400] or '(sem fala identificada)'}. "
                       f"Transcrição: {speech[:1500]}"),
            "options": {"num_predict": 160},
        }).encode("utf-8")
        request = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=payload,
                                         headers={"Content-Type": "application/json"})
        with opener.open(request, timeout=8) as response:
            value = json.loads(json.load(response)["response"])
        if not isinstance(value, dict):
            raise ValueError("Resposta Ollama inválida.")
        title, score, category = value.get("title"), value.get("semantic_score"), value.get("category")
        if (not isinstance(title, str) or not title.strip()
                or isinstance(score, bool) or not isinstance(score, (int, float))
                or not math.isfinite(score) or not 0 <= score <= 10
                or category not in (*TERMS.keys(), "Destaque Geral")):
            raise ValueError("Metadados Ollama inválidos.")
        return {"title": " ".join(title.split())[:100], "semantic_score": float(score), "category": category}
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError) as exc:
        logger.info("Ollama local indisponível; usando análise heurística: %s", exc)
        return None


class ClipScoringEngine:
    def analyze(self, path: Path, duration: float, segments: list[dict[str, Any]],
                title: str, channel: str, profile: str, has_audio: bool,
                chat_signals: dict[str, Any] | None = None, use_llm: bool = False) -> dict[str, Any]:
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Duração do clipe inválida para análise.")
        audio_score = None if has_audio else 0.0
        trim_start = trim_end = None
        silent_start = 0.0 if has_audio else min(duration, 3.0)
        if has_audio:
            try:
                audio_score, trim_start, trim_end, silent_start = score_audio(audio_envelope(path), duration)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                logger.warning("Análise de energia indisponível: %s", exc)
        semantic_score, category = score_semantics(segments, duration, silent_start)
        llm = local_metadata(segments) if use_llm and profile != "lite" else None
        if llm is not None and semantic_score is not None:
            semantic_score = round(max(0.0, (semantic_score + llm["semantic_score"]) / 2
                                       - silent_start / 3), 1)
            category = llm["category"]
        visual_score = score_visual(path, profile) if profile != "lite" else None
        chat_score = score_chat(chat_signals)
        scores = {"audio_score": audio_score, "semantic_score": semantic_score,
                  "visual_score": visual_score, "chat_score": chat_score}
        score = weighted_score(scores)
        speech = " ".join(str(segment.get("text", "")) for segment in segments)
        suggested = llm["title"] if llm else suggest_title(title, channel, speech)
        labels = {"audio_score": "áudio", "semantic_score": "gancho e ritmo",
                  "visual_score": "visual", "chat_score": "chat"}
        available = [(key, value) for key, value in scores.items() if value is not None]
        strongest = max(available, key=lambda item: item[1])
        weakest = min(available, key=lambda item: item[1])
        summary = (f"Nota {score:.1f}/10: maior nota em {labels[strongest[0]]} "
                   f"({strongest[1]:.1f}/10); menor em {labels[weakest[0]]} ({weakest[1]:.1f}/10).")
        if not has_audio:
            summary += " O clipe não possui faixa de áudio."
        elif silent_start >= 1:
            summary += f" O início contém cerca de {silent_start:.1f}s de silêncio."
        return {"viral_score": score, "score_breakdown": {**scores, "category": category},
                "suggested_title": suggested, "suggested_trim_start": trim_start,
                "suggested_trim_end": trim_end, "analysis_summary": summary}
