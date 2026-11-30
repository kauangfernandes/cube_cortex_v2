"""Recomendações locais e determinísticas de hashtags por contexto."""

import re
import unicodedata
from typing import TypedDict


class HashtagResult(TypedDict):
    niche_tags: list[str]
    viral_tags: list[str]
    platform_specific_tags: list[str]
    reach_score: int


class HashtagAnalyzer:
    """Classifica palavras do conteúdo e sugere tags por plataforma."""

    _CONTEXTS = {"corte_live", "video_vod", "edicao_video", "thumbnail_imagem"}
    _PLATFORMS = {
        "yt": "YT",
        "ttk": "TTK",
        "ig": "IG",
        "instagram": "IG",
        "twitch": "Twitch",
        "kick": "Kick",
    }
    _STOP_WORDS = {
        "a", "ao", "aos", "as", "com", "da", "das", "de", "do", "dos",
        "e", "em", "essa", "esse", "esta", "este", "eu", "mais", "meu",
        "minha", "na", "nas", "no", "nos", "o", "os", "para", "por",
        "que", "se", "sem", "um", "uma", "the", "and", "for", "of", "to",
    }

    def analyze(
        self,
        tool_context: str,
        platform: str,
        title: str,
        transcript_or_tags: str = "",
    ) -> HashtagResult:
        """Gera tags ranqueadas sem depender de serviços externos ou IA."""
        if tool_context not in self._CONTEXTS:
            raise ValueError(f"Contexto de ferramenta inválido: {tool_context}")
        normalized_platform = self._PLATFORMS.get(platform.strip().lower())
        if normalized_platform is None:
            raise ValueError(f"Plataforma inválida: {platform}")

        ranked_terms = self._rank_terms(f"{title} {transcript_or_tags}")
        quotas = {
            "YT": (3, 1, 1),
            "TTK": (2, 1, 2),
            "IG": (3, 2, 2),
            "Twitch": (6, 2, 2),
            "Kick": (6, 2, 2),
        }
        niche_limit, viral_limit, platform_limit = quotas[normalized_platform]
        niche_tags = [f"#{term}" for term in ranked_terms[:niche_limit]]
        viral_tags = self._viral_tags(normalized_platform)[:viral_limit]
        used_tags = set(niche_tags)
        viral_tags = [tag for tag in viral_tags if tag not in used_tags]
        used_tags.update(viral_tags)
        platform_tags = self._platform_tags(
            normalized_platform, tool_context, ranked_terms
        )[:platform_limit]
        platform_tags = [tag for tag in platform_tags if tag not in used_tags]

        reach_score = min(
            100,
            35
            + min(len(ranked_terms), 5) * 7
            + min(len(niche_tags), 3) * 3
            + (8 if tool_context == "corte_live" else 4)
            + (5 if normalized_platform in {"TTK", "IG"} else 0),
        )
        return {
            "niche_tags": niche_tags,
            "viral_tags": viral_tags,
            "platform_specific_tags": platform_tags,
            "reach_score": reach_score,
        }

    @classmethod
    def _rank_terms(cls, text: str) -> list[str]:
        normalized = unicodedata.normalize("NFKD", text)
        ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
        tokens = re.findall(r"[a-z0-9]{3,}", ascii_text)
        frequency: dict[str, int] = {}
        for token in tokens:
            if token not in cls._STOP_WORDS and not token.isdigit():
                frequency[token] = frequency.get(token, 0) + 1
        return sorted(frequency, key=lambda term: (-frequency[term], term))

    @staticmethod
    def _viral_tags(platform: str) -> list[str]:
        if platform == "TTK":
            return ["#viral", "#trending", "#paravoce"]
        if platform == "IG":
            return ["#reels", "#instagramreels", "#explorepage"]
        if platform in {"Twitch", "Kick"}:
            return ["#gaming", "#livestream", "#community"]
        return ["#viral", "#trending", "#shorts"]

    @staticmethod
    def _platform_tags(
        platform: str, tool_context: str, ranked_terms: list[str]
    ) -> list[str]:
        if platform == "YT":
            tags = ["#shorts"] if tool_context != "thumbnail_imagem" else ["#youtube"]
            if ranked_terms:
                tags.append(f"#{ranked_terms[0]}")
            return tags
        if platform == "TTK":
            tags = ["#fyp", "#tiktok"]
            if ranked_terms:
                tags.append(f"#{ranked_terms[0]}")
            return tags
        if platform == "IG":
            tags = ["#instagram", "#reelsofinstagram"]
            if ranked_terms:
                tags.append(f"#{ranked_terms[0]}")
            return tags

        context_tag = {
            "corte_live": "#liveclip",
            "video_vod": "#vod",
            "edicao_video": "#videoediting",
            "thumbnail_imagem": "#thumbnail",
        }[tool_context]
        tags = ["#kick" if platform == "Kick" else "#twitch", context_tag]
        if ranked_terms:
            tags.append(f"#{ranked_terms[0]}")
        return tags
