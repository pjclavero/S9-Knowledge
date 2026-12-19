"""Anclaje literal verificado por código (especificación §4.5; SELECCION_MOTOR §A.4.4).

El alineador de LangExtract no es fiable como estado: puede asignar a una
mención repetida la posición de otra aparición (incidencia #664) o devolver un
tramo aproximado que no es la cita. Aquí se decide el anclaje sin confiar en
él: la cita debe aparecer literalmente en el texto del fragmento; si aparece
varias veces, se asigna la aparición por orden de extracción y solo se acepta
la pista del alineador cuando apunta a una aparición exacta todavía libre.
Nunca se reescribe el texto ni la cita para que coincidan.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from s9k_contrato.fuente import SourceChunk


class EstadoAnclaje(StrEnum):
    exacto = "exacto"                 # única aparición literal
    por_pista = "por_pista"           # aparición repetida; la pista del alineador apunta a una libre y exacta
    por_orden = "por_orden"           # aparición repetida; queda una sola libre
    ambiguo = "ambiguo"               # varias apariciones libres: no se elige
    ausente = "ausente"               # no aparece literalmente (paráfrasis, invención, grafía distinta)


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
            return Anclaje(EstadoAnclaje.ausente)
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
