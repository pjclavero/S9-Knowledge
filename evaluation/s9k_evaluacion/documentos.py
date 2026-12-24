"""Texto de referencia de un documento: el MISMO que recibe el motor.

Las posiciones del gold (`inicio`, `fin` de citas y menciones) se expresan en
coordenadas del texto normalizado que produce el lector de fuentes del producto
(`integration/s9k_integracion/documentos.py`, `leer_fuente`): UTF-8 sin BOM,
saltos de línea normalizados y, en PDF con texto, líneas visuales unidas sin
cambiar la longitud y páginas separadas por una línea en blanco. Si el gold se
anotó sobre otra extracción (otra versión de pypdf, otra unión de páginas), sus
offsets no son comparables con los del motor: el verificador los reancla.

No se reimplementa el lector (dos soluciones para el mismo componente): se usa
el del producto. Sin él, se rechaza (no hay alternativa silenciosa).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TextoReferencia:
    sha256: str                              # del fichero original (hex)
    texto: str                               # texto normalizado de referencia
    paginas: tuple[tuple[int, int, int | None], ...]  # (inicio, fin, página) por tramo
    lector: str

    def pagina(self, pos: int) -> int | None:
        for a, b, p in self.paginas:
            if a <= pos < b:
                return p
        return None


def leer(ruta: str | Path) -> TextoReferencia:
    from s9k_integracion import documentos as lector  # lector de fuentes del producto (Equipo B)

    datos = Path(ruta).read_bytes()
    doc = lector.leer_fuente(datos, nombre=Path(ruta).name)
    return TextoReferencia(hashlib.sha256(datos).hexdigest(), doc.texto,
                           tuple((t.inicio, t.fin, t.pagina) for t in doc.tramos),
                           f"s9k_integracion.documentos.leer_fuente/{doc.source_kind.value}")


def desde_texto(texto: str, sha256: str | None = None) -> TextoReferencia:
    """Texto ya normalizado (pruebas sintéticas)."""
    sha = sha256 or hashlib.sha256(texto.encode("utf-8")).hexdigest()
    return TextoReferencia(sha, texto, ((0, len(texto), None),), "texto-directo")


def desde_paginas(paginas: list[tuple[int | None, str]], sha256: str, lector: str = "texto-por-paginas") -> TextoReferencia:
    """Texto por páginas (p. ej. el OCR del producto volcado a ficheros, o las
    variantes de calibración del reanclaje), unidas con una línea en blanco."""
    partes, tramos, pos = [], [], 0
    for i, (n, t) in enumerate(paginas):
        if i:
            partes.append("\n\n")
            pos += 2
        tramos.append((pos, pos + len(t), n))
        partes.append(t)
        pos += len(t)
    return TextoReferencia(sha256, "".join(partes), tuple(tramos), lector)
