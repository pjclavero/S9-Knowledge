# -*- coding: utf-8 -*-
"""F-2. La REGION de una evidencia, lista para pintarla.

El OCR (F-1/F-3) deja en cada fragmento una caja normalizada [0,1] con origen
en la esquina superior izquierda (`_common-v3#/$defs/bbox`): de que trozo de la
imagen, o de la pagina escaneada, sale la cita. Esta funcion la convierte en
porcentajes para las tres superficies que la ensenan (las dos consolas de
revision y la ficha de resultado).

Solo una caja VALIDA es una region: cuatro numeros en [0,1], anchura y altura
mayores que cero, sin salirse de la imagen. Cualquier otra cosa es AUSENCIA
(`None`), nunca una caja inventada.

EL MARCO, Y POR QUE NO HAY RECORTE
----------------------------------
Con la region viaja el MARCO (`frame`: ancho y alto en pixeles de la imagen o
la pagina leida, medidos por el proveedor OCR). La caja se pinta sobre un
rectangulo con ESA proporcion (`aspect-ratio`), no sobre un cuadrado fijo: una
caja en la mitad de un A4 apaisado cae donde cae en el original.

No se sirve un recorte de la imagen porque el visor no puede hacerlo bien
hoy: (1) no tiene Pillow ni pypdf (`viewer/requirements.txt`, con hashes), y
pdftoppm no esta declarado para su unidad; (2) el paquete de revision no
lleva una ruta de la fuente que el visor pueda resolver bajo autorizacion
(`source_path` va vacio a proposito); y (3) servir bytes de la fuente exige
comprobar, por usuario, la visibilidad de la fuente entera, no la de la
afirmacion (politica de procedencia: ver una afirmacion da acceso solo al
fragmento soportante). Hacerlo a medias seria un agujero; se deja declarado.
"""
from __future__ import annotations

from typing import Any, Optional

CAMPOS = ("x", "y", "width", "height")


def marco_en_pixeles(frame: Any) -> Optional[dict[str, int]]:
    """`{ancho, alto}` si `frame` trae `width` y `height` enteros positivos; si no, `None`."""
    if not isinstance(frame, dict):
        return None
    ancho, alto = frame.get("width"), frame.get("height")
    for valor in (ancho, alto):
        if isinstance(valor, bool) or not isinstance(valor, int) or valor <= 0:
            return None
    return {"ancho": ancho, "alto": alto}


def region_en_porcentaje(bbox: Any, frame: Any = None) -> Optional[dict[str, Any]]:
    """`{x, y, width, height}` en porcentaje (0-100, un decimal) o `None`.

    Con un `frame` valido anade `marco = {ancho, alto}` (pixeles), para pintar
    la caja con la proporcion real de la imagen o la pagina.
    """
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
    region: dict[str, Any] = {campo: round(valor * 100.0, 1) for campo, valor in medidas.items()}
    marco = marco_en_pixeles(frame)
    if marco is not None:
        region["marco"] = marco
    return region


__all__ = ["CAMPOS", "marco_en_pixeles", "region_en_porcentaje"]
