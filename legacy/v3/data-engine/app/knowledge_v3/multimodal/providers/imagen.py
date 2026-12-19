# -*- coding: utf-8 -*-
"""Abrir UNA pagina de una imagen sin reventar la memoria del trabajo (F-1).

Lo usan el OCR (`tesseract.py`) y el recorte de la region (`knowledge_v3.recortes`).

EL ORDEN IMPORTA
----------------
1. Se mira el tamano en la CABECERA, sin descomprimir. Una PNG de pocos bytes
   que declara 30000 x 30000 (bomba de descompresion) no llega a abrirse.
2. Una JPEG grande se DECODIFICA YA REDUCIDA (`Image.draft`: 1/2, 1/4 o 1/8 en
   el propio decodificador). Una foto de movil de 90 MP no ocupa nunca sus
   90 MP en memoria.
3. Lo que se va a decodificar de verdad tiene que caber en `max_pixeles`
   (`S9K_OCR_MAX_MEGAPIXELES`, 40 MP por defecto): si no,
   `ImagenDemasiadoGrande`, que la ingesta dice con su codigo de documento
   (`IMAGEN_DEMASIADO_GRANDE`), no con un `INGEST_RECURSOS_AGOTADOS`.
4. Se reduce a `lado` ANTES de cualquier copia (`reduce` entero y, si hace
   falta, `thumbnail`), y SOLO DESPUES se orienta (EXIF), se recorta o se
   convierte. Las cajas se miden normalizadas, asi que reducir no las mueve.

El marco que se devuelve es el de la pagina ORIENTADA a tamano ORIGINAL: el
que la evidencia necesita para pintar la caja con su proporcion real.
"""
from __future__ import annotations

import io
import math
import warnings
from typing import Any, Optional

from PIL import Image, UnidentifiedImageError

#: Lado mayor con el que se trabaja (lo que lee Tesseract).
LADO_DE_TRABAJO = 5000
#: Una JPEG puede declarar hasta este multiplo del tope si se decodifica
#: reducida: lo que cuenta es lo que se DECODIFICA.
MULTIPLO_JPEG = 4

#: EXIF Orientation -> transposicion (la tabla de `ImageOps.exif_transpose`).
_TRANSPOSICIONES = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


class ImagenDemasiadoGrande(ValueError):
    """Pasa del tope de pixeles, o es una bomba de descompresion."""


class ImagenIlegible(ValueError):
    """No se puede abrir como imagen, o no tiene la pagina pedida."""


def _orientacion(imagen: Any) -> int:
    try:
        valor = int(imagen.getexif().get(0x0112, 1) or 1)
    except Exception:  # noqa: BLE001 - sin EXIF legible, sin girar
        return 1
    return valor if valor in _TRANSPOSICIONES else 1


def cargar_pagina(data: bytes, page: Optional[int], max_pixeles: int,
                  lado: int = LADO_DE_TRABAJO) -> tuple[Any, tuple[int, int]]:
    """`(imagen reducida y orientada, (ancho, alto) originales orientados)`.

    Levanta `ImagenDemasiadoGrande` o `ImagenIlegible`. `MemoryError` sube tal
    cual: es un fallo del servidor, no de la imagen.
    """
    anterior = Image.MAX_IMAGE_PIXELS
    # Lo que se acepta ABRIR (cabecera); lo que se decodifica se mira abajo.
    Image.MAX_IMAGE_PIXELS = max_pixeles * MULTIPLO_JPEG
    try:
        with warnings.catch_warnings():
            # Por encima de lo admitido, el AVISO de bomba de Pillow es un error.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            imagen = Image.open(io.BytesIO(data))
            fotogramas = int(getattr(imagen, "n_frames", 1) or 1)
            if (fotogramas > 1 and isinstance(page, int) and not isinstance(page, bool)):
                if not 1 <= page <= fotogramas:
                    raise ImagenIlegible(f"la imagen no tiene pagina {page}")
                imagen.seek(page - 1)
            ancho, alto = imagen.size
            orientacion = _orientacion(imagen)
            if imagen.format == "JPEG" and max(ancho, alto) > lado:
                # Decodificar ya reducida: el decodificador elige la mayor
                # reduccion (1/2..1/8) que deja AL MENOS la mitad de `lado`.
                escala = (lado / 2) / max(ancho, alto)
                imagen.draft("L", (max(1, math.ceil(ancho * escala)),
                                   max(1, math.ceil(alto * escala))))
            decodificado = imagen.size[0] * imagen.size[1]
            if decodificado > max_pixeles:
                raise ImagenDemasiadoGrande(f"{ancho}x{alto} pixeles")
            imagen.load()
            if imagen.mode not in ("L", "RGB", "RGBA", "LA"):
                # Paleta, 1 bit, 16 bits, CMYK...: a gris (1 byte por pixel),
                # que es lo que se lee y lo unico que `reduce` admite seguro.
                imagen = imagen.convert("L")
            factor = max(imagen.size) / lado
            if factor > 1:
                # Reduccion ENTERA antes de nada: la grande se suelta enseguida.
                if int(factor) >= 2:
                    imagen = imagen.reduce(int(factor))
                if max(imagen.size) > lado:
                    imagen.thumbnail((lado, lado))
            transposicion = _TRANSPOSICIONES.get(orientacion)
            if transposicion is not None:
                imagen = imagen.transpose(transposicion)
            marco = (alto, ancho) if orientacion in (5, 6, 7, 8) else (ancho, alto)
            return imagen, marco
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImagenDemasiadoGrande(str(exc)) from exc
    except (ImagenDemasiadoGrande, ImagenIlegible):
        raise
    except (UnidentifiedImageError, OSError, EOFError, ValueError, SyntaxError) as exc:
        raise ImagenIlegible("fuente visual ilegible") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = anterior


__all__ = ["ImagenDemasiadoGrande", "ImagenIlegible", "LADO_DE_TRABAJO", "cargar_pagina"]
