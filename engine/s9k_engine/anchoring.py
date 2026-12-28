"""Anclaje literal verificado por código (especificación §4.5; SELECCION_MOTOR §A.4.4).

El alineador de LangExtract no es fiable como estado: puede asignar a una
mención repetida la posición de otra aparición (incidencia #664) o devolver un
tramo aproximado que no es la cita. Aquí se decide el anclaje sin confiar en
él: la cita debe aparecer literalmente en el texto del fragmento; si aparece
varias veces, se asigna la aparición por orden de extracción y solo se acepta
la pista del alineador cuando apunta a una aparición exacta todavía libre.
Nunca se reescribe el texto ni la cita para que coincidan.

Anclaje tolerante (B02.4): si la cita no aparece literalmente, se admiten solo
diferencias de FORMA: espacios y saltos, tildes, comillas y guiones (en los hechos,
también mayúsculas). Las palabras deben ser las mismas y en el mismo orden, y los
demás signos (comas, puntos, paréntesis…) deben coincidir, como en la ronda 6 («falta
la coma: no es solo un espacio»): una elipsis, una cita que une dos frases, una
paráfrasis o una cita inexistente siguen sin anclarse. El tramo es siempre el del texto ORIGINAL; la cita del modelo
se conserva aparte (diagnóstico). Si la forma normalizada aparece en más de un
sitio, no se adivina.

Tramo literal de una paráfrasis (B02.4, orden del propietario del 23-12): si un HECHO no se
ancla ni literal ni tolerantemente, se busca por código el tramo del texto que dice lo mismo
con las mismas palabras salvo la flexión («confiado a un caballero» / «confió a un caballero»)
y signos que no cierran frase («partes seguía por ser nieto» / «partes seguia, por ser
nieto»). La evidencia es ese tramo LITERAL; la paráfrasis solo queda en el diagnóstico. Un
número, un nombre propio, una palabra corta (negaciones, artículos, preposiciones) o el
número de palabras no pueden cambiar; si hay más de un tramo posible no se ancla. El hecho
así anclado se verifica contra el texto literal y nunca se acepta automáticamente.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum

from s9k_contrato.fuente import BBox, RegionOrigin, SourceChunk, VisualRegion


class EstadoAnclaje(StrEnum):
    exacto = "exacto"                 # única aparición literal
    por_pista = "por_pista"           # aparición repetida; la pista del alineador apunta a una libre y exacta
    por_orden = "por_orden"           # aparición repetida; queda una sola libre
    ambiguo = "ambiguo"               # varias apariciones libres: no se elige
    ausente = "ausente"               # no aparece literalmente (paráfrasis, invención, grafía distinta)
    #: Ronda 6: el disparador del hecho no es literal («nacido» en «Roger de Flor (Brindisi…; c. 1267-…)»),
    #: pero todos sus argumentos literales están en una única frase de Stanza, que es la cita.
    por_argumentos = "por_argumentos"
    #: B02.4: la cita difiere del texto solo en la forma (ver `apariciones_tolerantes`).
    tolerante = "tolerante"
    #: B02.4: paráfrasis por flexión; la evidencia es el tramo literal (ver `tramos_por_flexion`).
    por_tramo_literal = "por_tramo_literal"


@dataclass(frozen=True)
class Anclaje:
    estado: EstadoAnclaje
    inicio: int | None = None         # posición local en chunk.text
    fin: int | None = None

    @property
    def verificado(self) -> bool:
        return self.inicio is not None


def apariciones(texto: str, cita: str) -> list[int]:
    """Posiciones de todas las apariciones literales (incluidas las solapadas)."""
    if not cita:
        return []
    out, i = [], texto.find(cita)
    while i != -1:
        out.append(i)
        i = texto.find(cita, i + 1)
    return out


#: Comillas y guiones: forma tipográfica, no cuentan. Cualquier otro signo es una ficha que debe coincidir.
_FORMA = frozenset("\"'«»“”„‘’‚‹›´`-‐‑‒–—―−")
_FICHA = re.compile(r"\w+|[^\w\s]")


def _sin_tildes(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


def _fichas(s: str, distinguir_mayusculas: bool) -> list[tuple[str, int, int]]:
    """Palabras (sin tildes; sin mayúsculas si no se distinguen) y signos, con su tramo. Los
    espacios, las comillas y los guiones no cuentan; «...» y «…» son el mismo signo."""
    out = []
    for m in _FICHA.finditer(s):
        t = m.group()
        if t in _FORMA:
            continue
        if t == "…":
            out += [(".", m.start(), m.end())] * 3
            continue
        k = _sin_tildes(t)
        out.append((k if distinguir_mayusculas else k.casefold(), m.start(), m.end()))
    return out


def apariciones_tolerantes(texto: str, cita: str, *, distinguir_mayusculas: bool = True) -> list[tuple[int, int]]:
    """Tramos del texto ORIGINAL cuyas palabras y signos coinciden con los de la cita salvo en la
    forma (espacios, tildes, comillas, guiones y, si no se distinguen, mayúsculas). Una cita sin
    palabras no se ancla."""
    c = [k for k, _, _ in _fichas(cita, distinguir_mayusculas)]
    if not any(k[0].isalnum() or k[0] == "_" for k in c):
        return []
    t = _fichas(texto, distinguir_mayusculas)
    claves, n = [k for k, _, _ in t], len(c)
    return [(t[i][1], t[i + n - 1][2]) for i in range(len(t) - n + 1) if claves[i:i + n] == c]


_PALABRA = re.compile(r"\w+")
_CIERRE = re.compile(r"[.!?…]|\n\s*\n")
#: Paráfrasis por flexión: raíz común mínima, terminación distinta máxima, número mínimo de palabras
#: de la cita y proporción máxima de palabras flexionadas.
RAIZ_MINIMA, TERMINACION_MAXIMA, PALABRAS_MINIMAS = 4, 3, 3


def _misma_palabra(c: str, t: str) -> int | None:
    """0 si es la misma palabra (sin tildes ni mayúsculas), 1 si solo cambia la flexión, None si no.
    Números, nombres propios (cualquier mayúscula) y palabras cortas deben ser la misma palabra."""
    kc, kt = _sin_tildes(c).casefold(), _sin_tildes(t).casefold()
    if kc == kt:
        return 0
    if any(x.isdigit() or x.isupper() for x in c + t) or not (kc.isalpha() and kt.isalpha()):
        return None
    n = 0
    while n < min(len(kc), len(kt)) and kc[n] == kt[n]:
        n += 1
    if n >= RAIZ_MINIMA and len(kc) - n <= TERMINACION_MAXIMA and len(kt) - n <= TERMINACION_MAXIMA:
        return 1
    return None


def tramos_por_flexion(texto: str, cita: str) -> list[tuple[int, int]]:
    """Tramos del texto ORIGINAL con las mismas palabras que la cita, en el mismo orden y en el
    mismo número, que difieren solo en la flexión de alguna (como mucho un tercio) y en signos
    que no cierran frase. Sin cruzar un punto o un salto de párrafo. Vacío si la cita es corta."""
    c = _PALABRA.findall(cita)
    n = len(c)
    if n < PALABRAS_MINIMAS:
        return []
    t = list(_PALABRA.finditer(texto))
    out = []
    for i in range(len(t) - n + 1):
        flex = 0
        for j in range(n):
            d = _misma_palabra(c[j], t[i + j].group())
            if d is None or (j and _CIERRE.search(texto, t[i + j - 1].end(), t[i + j].start())):
                break
            flex += d
        else:
            if 3 * flex <= n:
                out.append((t[i].start(), t[i + n - 1].end()))
    return out


@dataclass
class AsignadorApariciones:
    """Asigna apariciones repetidas dentro de un fragmento y una pasada.

    Cada aparición física se usa una sola vez por pasada: dos extracciones del
    mismo texto no pueden compartir posición (defecto #664).
    """

    texto: str
    _usadas: dict[str, set[int]] = field(default_factory=dict)

    def anclar(self, cita: str, pista_inicio: int | None = None) -> Anclaje:
        todas = apariciones(self.texto, cita)
        if not todas:
            return self._anclar_tolerante(cita, pista_inicio)
        usadas = self._usadas.setdefault(cita, set())
        libres = [p for p in todas if p not in usadas]
        if len(todas) == 1:
            if libres:
                return self._tomar(cita, libres[0], EstadoAnclaje.exacto)
            # La única aparición ya se asignó: es la misma aparición física.
            return Anclaje(EstadoAnclaje.exacto, todas[0], todas[0] + len(cita))
        if pista_inicio is not None and pista_inicio in libres:
            return self._tomar(cita, pista_inicio, EstadoAnclaje.por_pista)
        if len(libres) == 1:
            return self._tomar(cita, libres[0], EstadoAnclaje.por_orden)
        return Anclaje(EstadoAnclaje.ambiguo)

    def _anclar_tolerante(self, cita: str, pista_inicio: int | None) -> Anclaje:
        """Solo diferencias de forma; con mayúsculas distintas no (un nombre propio no es un nombre
        común). Una sola aparición, o la que señala la pista; si no, ambiguo: no se adivina."""
        tramos = apariciones_tolerantes(self.texto, cita)
        if not tramos:
            return Anclaje(EstadoAnclaje.ausente)
        if len(tramos) == 1:
            return Anclaje(EstadoAnclaje.tolerante, *tramos[0])
        elegido = [t for t in tramos if t[0] == pista_inicio]
        if elegido:
            return Anclaje(EstadoAnclaje.tolerante, *elegido[0])
        return Anclaje(EstadoAnclaje.ambiguo)

    def _tomar(self, cita: str, pos: int, estado: EstadoAnclaje) -> Anclaje:
        self._usadas[cita].add(pos)
        return Anclaje(estado, pos, pos + len(cita))


def anclar_dentro(texto: str, cita: str, ini: int, fin: int) -> Anclaje:
    """Localiza `cita` dentro del tramo [ini, fin) del texto (p. ej. un extremo
    dentro de la evidencia de una afirmación). Ambiguo si aparece varias veces."""
    tramo = texto[ini:fin]
    pos = apariciones(tramo, cita)
    if not pos:
        return Anclaje(EstadoAnclaje.ausente)
    if len(pos) > 1:
        return Anclaje(EstadoAnclaje.ambiguo)
    return Anclaje(EstadoAnclaje.exacto, ini + pos[0], ini + pos[0] + len(cita))


def cita_verificada(chunk: SourceChunk, inicio_doc: int, fin_doc: int, cita: str) -> bool:
    """La comprobación que fija `anchor_verified`: texto[ini:fin] == cita, en
    coordenadas del documento convertidas con `chunk.char_start`."""
    ini, fin = inicio_doc - chunk.char_start, fin_doc - chunk.char_start
    return 0 <= ini < fin <= len(chunk.text) and chunk.text[ini:fin] == cita


def a_documento(chunk: SourceChunk, inicio_local: int, fin_local: int) -> tuple[int, int]:
    return chunk.char_start + inicio_local, chunk.char_start + fin_local


def pagina_de(chunk: SourceChunk, inicio_local: int) -> int | None:
    for span in chunk.offset_map:
        if span.chunk_start <= inicio_local < span.chunk_end:
            return span.page
    return None


def regiones_de(chunk: SourceChunk, inicio_local: int, fin_local: int) -> list[VisualRegion]:
    """Regiones OCR cuyo texto contiene alguna parte de [inicio_local, fin_local), en orden de texto.

    El enlace es el del propio fragmento: el `offset_map` asocia cada tramo de
    `text` con su `region_id` y `visual_regions` da la región (página y caja).
    Los tramos sin región (separadores, texto nativo) no aportan ninguna; una
    región de descripción por visión no es texto de la fuente y no se usa.
    """
    por_id = {r.region_id: r for r in chunk.visual_regions if r.origin == RegionOrigin.ocr}
    out: list[VisualRegion] = []
    for span in chunk.offset_map:
        if span.chunk_start < fin_local and inicio_local < span.chunk_end and span.region_id:
            r = por_id.get(span.region_id)
            if r is not None and r not in out:
                out.append(r)
    return out


def caja_que_engloba(cajas: list[BBox]) -> BBox | None:
    if not cajas:
        return None
    x0, y0 = min(c.x for c in cajas), min(c.y for c in cajas)
    x1, y1 = min(1.0, max(c.x + c.w for c in cajas)), min(1.0, max(c.y + c.h for c in cajas))
    return BBox(x=x0, y=y0, w=x1 - x0, h=y1 - y0)


def ubicacion_visual(chunk: SourceChunk, inicio_local: int, fin_local: int) -> tuple[str | None, BBox | None]:
    """`region_id` y `bbox` de una cita o mención de un fragmento OCR.

    - `region_id`: la región (línea) donde empieza la cita; el contrato admite una sola.
    - `bbox`: la caja que engloba todas las líneas de la cita en la página donde
      empieza (una caja que cruzara páginas no localizaría nada); `None` si
      ninguna de esas regiones tiene caja.
    Sin regiones OCR (texto nativo), ambos son `None`: no se inventa ubicación.
    """
    regs = regiones_de(chunk, inicio_local, fin_local)
    if not regs:
        return None, None
    primera = regs[0]
    cajas = [r.bbox for r in regs if r.page == primera.page and r.bbox is not None]
    return primera.region_id, caja_que_engloba(cajas)
