"""Clasificación de páginas de PDF (texto, escaneada, mixta) y no duplicación con el OCR.

Copiado y adaptado de
`legacy/v3/data-engine/app/knowledge_v3/multimodal/adapters/pdf.py@v3-archivada`:
`cobertura_de_imagen`/`_area_de_imagen`/`_area_de_forma` (recorrido del flujo de
contenido con la CTM y Form XObjects anidados), `texto_solo_en_los_bordes`,
`altura_visible`, los umbrales `MIN_NATIVE_CHARS`, `TEXTO_RESIDUAL_MAX`,
`COBERTURA_DE_ESCANEO`, `TEXTO_DE_SELLO_MAX`, `COBERTURA_MINIMA_DE_IMAGEN`,
`FRANJA_DE_BORDE`, y `linea_repetida` (línea entera, con tolerancia a erratas).

Diferencias con la V3:

* además del ÁREA total se guardan las CAJAS de cada imagen (normalizadas 0-1,
  origen arriba-izquierda, con el `/Rotate` de la página aplicado) para leer con
  OCR solo esas regiones en una página MIXTA;
* la V3 no leía las láminas ilustradas (`IMAGE_ILLUSTRATED`); aquí una página con
  texto nativo y una imagen de tamaño apreciable es MIXTA: el texto nativo se
  conserva y el OCR de la región se añade sin duplicar (`ocr_nuevo`);
* la no duplicación es doble: geométrica (la línea OCR cae sobre palabras
  nativas, `pdftotext -bbox`) o textual (`linea_repetida`).

Todo lo que hay aquí es lógica pura sobre medidas: se prueba sin Tesseract.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable

SERVER_FAILURES = (MemoryError, RecursionError)

# ----------------------------------------------------------- umbrales (V3)
#: Caracteres no blancos mínimos de texto nativo aprovechable.
MIN_CARACTERES_NATIVOS = 16
#: Texto nativo residual (pie, número de página): como mucho estos caracteres.
TEXTO_RESIDUAL_MAX = 200
#: Casi toda la página es imagen...
COBERTURA_DE_ESCANEO = 0.9
#: ...con un texto de sello: escaneo aunque el texto esté en el centro.
TEXTO_DE_SELLO_MAX = 30
#: Imagen que tapa al menos la mitad y texto solo en pie/cabecera: escaneo.
COBERTURA_MINIMA_DE_IMAGEN = 0.5
FRANJA_DE_BORDE = 0.12
MAX_OPERACIONES_DE_CONTENIDO = 20000
PROFUNDIDAD_MAXIMA_DE_FORMS = 8
SIMILITUD_DE_LINEA_REPETIDA = 0.85

# ------------------------------------------------------- umbrales propios (B)
#: Una imagen de menos de esta fracción de la página (viñeta, adorno, icono) no
#: se lee con OCR en una página con texto.
AREA_MINIMA_REGION = 0.04
#: Una imagen que tapa al menos esta fracción de una página con texto nativo
#: abundante es un FONDO (textura, pergamino): el texto está encima y es nativo.
COBERTURA_DE_FONDO = 0.85
#: Regiones OCR como mucho por página mixta (las mayores).
MAX_REGIONES_POR_PAGINA = 8
#: Una línea OCR se considera la misma que el texto nativo si al menos esta
#: fracción de su caja está tapada por cajas de palabras nativas.
SOLAPE_NATIVO = 0.5


class TipoPagina(StrEnum):
    texto = "texto"            # texto nativo; sin OCR
    escaneada = "escaneada"    # OCR de la página entera
    mixta = "mixta"            # texto nativo + OCR de las regiones de imagen


@dataclass(frozen=True)
class Caja:
    """Caja normalizada 0-1, origen arriba-izquierda (como la imagen rasterizada)."""

    x: float
    y: float
    w: float
    h: float

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    def recortada(self) -> "Caja | None":
        x0, y0 = max(0.0, self.x), max(0.0, self.y)
        x1, y1 = min(1.0, self.x + self.w), min(1.0, self.y + self.h)
        if x1 <= x0 or y1 <= y0:
            return None
        return Caja(x0, y0, x1 - x0, y1 - y0)

    def interseccion(self, otra: "Caja") -> float:
        ix = max(0.0, min(self.x + self.w, otra.x + otra.w) - max(self.x, otra.x))
        iy = max(0.0, min(self.y + self.h, otra.y + otra.h) - max(self.y, otra.y))
        return ix * iy


PAGINA_ENTERA = Caja(0.0, 0.0, 1.0, 1.0)


@dataclass(frozen=True)
class MedidaPagina:
    pagina: int
    caracteres_nativos: int               # no blancos
    cobertura_imagen: float               # fracción [0,1] (suma de áreas, acotada)
    cajas_imagen: tuple[Caja, ...] = ()
    texto_solo_en_bordes: bool = True


@dataclass(frozen=True)
class Clasificacion:
    tipo: TipoPagina
    regiones: tuple[Caja, ...] = ()       # qué leer con OCR (vacío en `texto`)
    motivo: str = ""
    fondos_ignorados: int = 0
    regiones_pequenas: int = 0
    #: Regiones de imagen que superan `MAX_REGIONES_POR_PAGINA` y NO se leen (se avisa, no se calla).
    regiones_sin_leer: int = 0


def clasificar_pagina(m: MedidaPagina) -> Clasificacion:
    """Criterio medible por página: caracteres nativos y cobertura/cajas de imagen."""
    if m.caracteres_nativos < MIN_CARACTERES_NATIVOS:
        return Clasificacion(TipoPagina.escaneada, (PAGINA_ENTERA,), "sin_texto_nativo")
    if m.caracteres_nativos <= TEXTO_RESIDUAL_MAX:
        if m.cobertura_imagen >= COBERTURA_DE_ESCANEO and m.caracteres_nativos <= TEXTO_DE_SELLO_MAX:
            return Clasificacion(TipoPagina.escaneada, (PAGINA_ENTERA,), "imagen_con_sello")
        if m.cobertura_imagen >= COBERTURA_MINIMA_DE_IMAGEN and m.texto_solo_en_bordes:
            return Clasificacion(TipoPagina.escaneada, (PAGINA_ENTERA,), "imagen_con_pie")
    fondos = pequenas = 0
    regiones: list[Caja] = []
    for caja in m.cajas_imagen:
        c = caja.recortada()
        if c is None:
            continue
        if c.area < AREA_MINIMA_REGION:
            pequenas += 1
        elif c.area >= COBERTURA_DE_FONDO and m.caracteres_nativos > TEXTO_RESIDUAL_MAX:
            fondos += 1
        else:
            regiones.append(c)
    regiones = _sin_contenidas(sorted(regiones, key=lambda c: -c.area))
    sin_leer = max(0, len(regiones) - MAX_REGIONES_POR_PAGINA)
    regiones = regiones[:MAX_REGIONES_POR_PAGINA]
    if regiones:
        return Clasificacion(TipoPagina.mixta, tuple(regiones), "texto_e_imagen", fondos, pequenas, sin_leer)
    return Clasificacion(TipoPagina.texto, (), "texto_nativo", fondos, pequenas)


def _sin_contenidas(cajas: list[Caja]) -> list[Caja]:
    """Quita las cajas casi enteramente dentro de otra mayor (se leerían dos veces)."""
    out: list[Caja] = []
    for c in cajas:
        if any(c.interseccion(o) >= 0.9 * c.area for o in out):
            continue
        out.append(c)
    return out


# ------------------------------------------------- medida con pypdf (V3, adaptada)
def _producto(m: list[float], ctm: list[float]) -> list[float]:
    a1, b1, c1, d1, e1, f1 = m
    a2, b2, c2, d2, e2, f2 = ctm
    return [a1 * a2 + b1 * c2, a1 * b2 + b1 * d2,
            c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
            e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2]


def a_pantalla(u: float, v: float, giro: int) -> tuple[float, float]:
    """(u, v) normalizado en espacio de usuario (v hacia arriba) -> (x, y) en pantalla (y hacia abajo).

    `/Rotate` gira la página en sentido horario al mostrarla (como `altura_visible` de la V3).
    """
    if giro == 90:
        return v, u
    if giro == 180:
        return 1.0 - u, v
    if giro == 270:
        return 1.0 - v, 1.0 - u
    return u, 1.0 - v


def caja_de_ctm(ctm: list[float], caja_pagina: tuple[float, float, float, float], giro: int) -> Caja:
    """Caja en pantalla del cuadrado unidad transformado por la CTM (una imagen `Do`)."""
    izq, abajo, ancho, alto = caja_pagina
    a, b, c, d, e, f = ctm
    esquinas = [(e, f), (a + e, b + f), (c + e, d + f), (a + c + e, b + d + f)]
    xs, ys = [], []
    for px, py in esquinas:
        x, y = a_pantalla((px - izq) / ancho, (py - abajo) / alto, giro)
        xs.append(x)
        ys.append(y)
    return Caja(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def _xobjetos_de(recursos: Any) -> Any:
    recursos = recursos.get_object() if recursos is not None else {}
    xobjetos = recursos.get("/XObject") if hasattr(recursos, "get") else None
    return xobjetos.get_object() if xobjetos is not None else {}


def _cajas_de_imagen(operations: Any, xobjetos: Any, ctm: list[float], profundidad: int, pdf: Any,
                     operaciones: list[int], salida: list[list[float]]) -> None:
    pila: list[list[float]] = []
    for operandos, operador in operations:
        operaciones[0] += 1
        if operaciones[0] > MAX_OPERACIONES_DE_CONTENIDO:
            break
        if operador == b"q":
            pila.append(list(ctm))
        elif operador == b"Q":
            ctm = pila.pop() if pila else [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        elif operador == b"cm" and len(operandos) == 6:
            ctm = _producto([float(x) for x in operandos], ctm)
        elif operador == b"INLINE IMAGE":
            salida.append(list(ctm))
        elif operador == b"Do":
            nombre = operandos[0] if operandos else None
            objeto = xobjetos.get(nombre) if nombre is not None else None
            objeto = objeto.get_object() if objeto is not None else None
            if objeto is None:
                continue
            subtipo = objeto.get("/Subtype")
            if subtipo == "/Image":
                salida.append(list(ctm))
            elif subtipo == "/Form" and profundidad < PROFUNDIDAD_MAXIMA_DE_FORMS:
                from pypdf.generic import ContentStream

                matriz = objeto.get("/Matrix")
                matriz = ([float(x) for x in matriz] if matriz is not None and len(matriz) == 6
                          else [1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
                recursos = objeto.get("/Resources")
                xo = _xobjetos_de(recursos) if recursos is not None else xobjetos
                _cajas_de_imagen(ContentStream(objeto, pdf).operations, xo, _producto(matriz, ctm),
                                 profundidad + 1, pdf, operaciones, salida)


def _caja_de_pagina(page: Any) -> tuple[float, float, float, float]:
    caja = page.cropbox
    return float(caja.left), float(caja.bottom), float(caja.width), float(caja.height)


def giro_de(page: Any) -> int:
    return int(getattr(page, "rotation", 0) or 0) % 360


def medir_imagenes(page: Any) -> tuple[float, tuple[Caja, ...]]:
    """(cobertura, cajas) de las imágenes de la página. Cualquier fallo: (0, ()) — no se afirma nada."""
    try:
        cp = _caja_de_pagina(page)
        if cp[2] <= 0 or cp[3] <= 0:
            return 0.0, ()
        contenido = page.get_contents()
        if contenido is None:
            return 0.0, ()
        ctms: list[list[float]] = []
        _cajas_de_imagen(contenido.operations, _xobjetos_de(page.get("/Resources")),
                         [1.0, 0.0, 0.0, 1.0, 0.0, 0.0], 0, getattr(page, "pdf", None), [0], ctms)
        area_pagina = cp[2] * cp[3]
        cobertura = sum(abs(m[0] * m[3] - m[1] * m[2]) for m in ctms) / area_pagina
        giro = giro_de(page)
        cajas = tuple(c for c in (caja_de_ctm(m, cp, giro).recortada() for m in ctms) if c is not None)
        return max(0.0, min(1.0, cobertura)), cajas
    except SERVER_FAILURES:
        raise
    except Exception:  # noqa: BLE001 - sin poder medirla no se afirma nada
        return 0.0, ()


def texto_solo_en_los_bordes(page: Any, franja: float = FRANJA_DE_BORDE) -> bool:
    """¿Todo el texto nativo visible cae en una franja de pie o de cabecera? (V3)"""
    try:
        izq, abajo, ancho, alto = _caja_de_pagina(page)
        if alto <= 0 or ancho <= 0:
            return True
        giro = giro_de(page)
        alturas: list[float] = []

        def visitante(texto: Any, cm: Any, tm: Any, *_: Any) -> None:
            if isinstance(texto, str) and texto.strip():
                m = _producto([float(v) for v in tm[:6]], [float(v) for v in cm[:6]])
                _, y = a_pantalla((m[4] - izq) / ancho, (m[5] - abajo) / alto, giro)
                alturas.append(1.0 - y)

        page.extract_text(visitor_text=visitante)
        if not alturas:
            return True
        return all(h <= franja or h >= 1.0 - franja for h in alturas)
    except SERVER_FAILURES:
        raise
    except Exception:  # noqa: BLE001
        return True


def medir_pagina(page: Any, numero: int, texto_nativo: str) -> MedidaPagina:
    caracteres = len("".join(texto_nativo.split()))
    cobertura, cajas = medir_imagenes(page)
    bordes = texto_solo_en_los_bordes(page) if caracteres <= TEXTO_RESIDUAL_MAX and cobertura >= COBERTURA_MINIMA_DE_IMAGEN else False
    return MedidaPagina(numero, caracteres, cobertura, cajas, bordes)


# ------------------------------------------------------------ no duplicación
def _normalizado(texto: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in texto).split())


def linea_repetida(linea: str, nativas: frozenset[str]) -> bool:
    """¿Esta línea del OCR es, ENTERA, una línea del texto nativo? (V3: nunca subcadena)."""
    propia = _normalizado(linea)
    if not propia:
        return True
    if propia in nativas:
        return True
    for nativa in nativas:
        mas_larga = max(len(propia), len(nativa))
        if abs(len(propia) - len(nativa)) > mas_larga * (1.0 - SIMILITUD_DE_LINEA_REPETIDA):
            continue
        if difflib.SequenceMatcher(None, propia, nativa).ratio() >= SIMILITUD_DE_LINEA_REPETIDA:
            return True
    return False


def lineas_nativas(texto: str) -> frozenset[str]:
    return frozenset(n for n in (_normalizado(x) for x in texto.splitlines()) if n)


def solapada_con_nativo(caja: Caja, cajas_nativas: Iterable[Caja], umbral: float = SOLAPE_NATIVO) -> bool:
    if caja.area <= 0:
        return True
    tapado = sum(caja.interseccion(n) for n in cajas_nativas)
    return tapado >= umbral * caja.area


@dataclass
class Filtrado:
    conservadas: list[Any] = field(default_factory=list)
    repetidas: int = 0


def ocr_nuevo(lineas: Iterable[Any], texto_nativo: str, cajas_nativas: Iterable[Caja]) -> Filtrado:
    """Las líneas OCR (con `.texto` y `.caja`) que NO están ya en el texto nativo."""
    nativas = lineas_nativas(texto_nativo)
    cajas = list(cajas_nativas)
    out = Filtrado()
    for linea in lineas:
        if (cajas and solapada_con_nativo(linea.caja, cajas)) or (nativas and linea_repetida(linea.texto, nativas)):
            out.repetidas += 1
        else:
            out.conservadas.append(linea)
    return out


_PALABRA_BBOX = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">')
_PAGINA_BBOX = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">')


def cajas_de_pdftotext_bbox(html: str) -> list[Caja]:
    """Cajas de palabras nativas de `pdftotext -bbox` (una página), normalizadas."""
    m = _PAGINA_BBOX.search(html)
    if not m:
        return []
    ancho, alto = float(m.group(1)), float(m.group(2))
    if ancho <= 0 or alto <= 0:
        return []
    out = []
    for p in _PALABRA_BBOX.finditer(html):
        x0, y0, x1, y1 = (float(v) for v in p.groups())
        c = Caja(x0 / ancho, y0 / alto, (x1 - x0) / ancho, (y1 - y0) / alto).recortada()
        if c is not None:
            out.append(c)
    return out
