# -*- coding: utf-8 -*-
"""F-2. La REGION de una evidencia, lista para pintarla.

El OCR (F-1/F-3) deja en cada fragmento una caja normalizada [0,1] con origen
en la esquina superior izquierda (`_common-v3#/$defs/bbox`): de que trozo de la
imagen, o de la pagina escaneada, sale la cita. Esta funcion la convierte en
porcentajes para las tres superficies que la ensenan (las dos consolas de
revision y la ficha de resultado).

Solo una caja VALIDA es una region: cuatro numeros en [0,1], anchura y altura
mayores que cero, sin salirse de la imagen. Cualquier otra cosa es AUSENCIA
(`None`), nunca una caja inventada. No se sirve la imagen ni un recorte: el
contrato de evidencia no lo preve.
"""
from __future__ import annotations

from typing import Any, Optional

CAMPOS = ("x", "y", "width", "height")


def region_en_porcentaje(bbox: Any) -> Optional[dict[str, float]]:
    """`{x, y, width, height}` en porcentaje (0-100, un decimal) o `None`."""
    if not isinstance(bbox, dict):
        return None
    medidas: dict[str, float] = {}
    for campo in CAMPOS:
        valor = bbox.get(campo)
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            return None
        valor = float(valor)
        if not 0.0 <= valor <= 1.0:
            return None
        medidas[campo] = valor
    if medidas["width"] <= 0.0 or medidas["height"] <= 0.0:
        return None
    if medidas["x"] + medidas["width"] > 1.0 + 1e-9:
        return None
    if medidas["y"] + medidas["height"] > 1.0 + 1e-9:
        return None
    return {campo: round(valor * 100.0, 1) for campo, valor in medidas.items()}


__all__ = ["CAMPOS", "region_en_porcentaje"]
