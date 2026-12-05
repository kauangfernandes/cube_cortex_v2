"""Validação de áreas relativas às dimensões originais de um vídeo."""

import math
from typing import TypedDict


class Crop(TypedDict):
    x: float
    y: float
    width: float
    height: float


def normalize_crop(crop: object) -> Crop:
    """Valida coordenadas relativas e aceita as duas grafias de largura e altura."""
    if not isinstance(crop, dict):
        raise ValueError("Cada área deve conter x, y, width e height.")
    if set(crop) == {"x", "y", "w", "h"}:
        crop = {"x": crop["x"], "y": crop["y"], "width": crop["w"], "height": crop["h"]}
    if set(crop) != {"x", "y", "width", "height"}:
        raise ValueError("Cada área deve conter x, y, width e height.")
    values = {}
    for key in ("x", "y", "width", "height"):
        value = crop[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or value < 0 or value > 1 or not math.isfinite(value)):
            raise ValueError("As coordenadas das áreas devem ser números entre 0 e 1.")
        values[key] = float(value)
    if (values["width"] <= 0 or values["height"] <= 0
            or values["x"] + values["width"] > 1 + 1e-9
            or values["y"] + values["height"] > 1 + 1e-9):
        raise ValueError("As áreas devem ter tamanho positivo e estar dentro do vídeo.")
    return Crop(x=values["x"], y=values["y"], width=values["width"], height=values["height"])
