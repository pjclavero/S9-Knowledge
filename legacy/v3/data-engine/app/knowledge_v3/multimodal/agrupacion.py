# -*- coding: utf-8 -*-
"""Episodios de TAMANO UTIL para un extractor que paga una llamada por episodio.

Los adaptadores segmentan por lo que el documento dice: un parrafo, una ventana
de audio, una pagina de OCR. Para el extractor semantico esa unidad es mala por
los dos extremos: un dialogo son decenas de episodios de una linea (una llamada
al modelo por linea, y cada una sin contexto), y una pagina densa no cabe entera
en el prompt.

`agrupar_episodios` corrige el tamano DESPUES del adaptador y solo si se pide
(`IngestOptions.episode_target_chars`; sin el, nada cambia):

* JUNTA episodios contiguos de la misma pagina, seccion y calidad hasta el
  objetivo. Los parrafos no se parten.
* PARTE el que pasa del objetivo con holgura (`HOLGURA`), por frases.

Lo que se conserva, y es lo que importa: los fragmentos de evidencia son los
MISMOS que puso el adaptador (una frase, una linea de OCR con su caja, un
segmento con sus tiempos), con sus offsets recalculados sobre el texto del
episodio nuevo. `assemble` vuelve a comprobar cada uno contra el texto.

No se junta nunca: un turno con hablante (las referencias de primera persona
dependen de el), una tabla, una region de imagen con caja, ni un parrafo danado
con otro sano (su calidad taparia o castigaria a la del vecino).
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional, Sequence

from ..contracts import canonical_json
from .base import EpisodeDraft, FragmentDraft
from .quality import SHORT_TEXT, SHORT_TEXT_CHARS, quality
from .textutil import split_bounded

#: Objetivo de la ruta del producto, en caracteres. Lo fija la RESPUESTA, no el
#: prompt: el modelo tiene `DEFAULT_MAX_TOKENS` (3072) para contestar, y con su
#: cita literal una entidad cuesta ~70-100 tokens y una relacion ~180-220; caben
#: del orden de 12 entidades y 9 relaciones, que es lo que trae una pagina de
#: prosa. Con el doble de texto la respuesta de un pasaje denso se corta. Si aun
#: asi se corta, `extraction.semantic` reparte el episodio en dos.
CARACTERES_POR_EPISODIO = 3000

#: Un parrafo de hasta objetivo x holgura se queda entero (4500: por debajo de
#: los 6000 que admite el prompt, asi que nada agrupado llega recortado).
HOLGURA = 1.5

#: Un grupo menor que esta fraccion del objetivo no merece su propia llamada: se
#: suma al anterior si el conjunto sigue dentro de la holgura.
COLA_MINIMA = 0.25

_SEPARADOR = {"TEXT": "\n\n", "ASR_TEXT": " "}
_DIVISIBLES = frozenset({"TEXT", "OCR_TEXT", "HTR_TEXT", "ASR_TEXT", "SPEAKER_TURN"})
_FIN_DE_FRASE = (".", "!", "?", "…", ".»", ".”", '."', "!»", "?»")


def _calidad_comparable(draft: EpisodeDraft) -> dict:
    """La calidad sin `SHORT_TEXT`: ser corto es justo lo que se arregla."""
    if list(draft.quality.get("flags") or []) == [SHORT_TEXT]:
        return quality(1.0)
    return dict(draft.quality)


def _clave(draft: EpisodeDraft) -> Optional[str]:
    """Con quien se puede juntar; `None` = con nadie."""
    if (draft.modality not in _SEPARADOR or not draft.text or draft.table is not None
            or draft.speaker is not None or draft.turn is not None
            or draft.bbox is not None):
        return None
    return canonical_json({
        "modality": draft.modality, "page": draft.page, "metadata": draft.metadata,
        "produced_by": draft.produced_by, "quality": _calidad_comparable(draft),
    })


def _desplazado(f: FragmentDraft, cuanto: int) -> FragmentDraft:
    return replace(f, start=f.start + cuanto, end=f.end + cuanto)


def _juntar(grupo: Sequence[EpisodeDraft]) -> EpisodeDraft:
    if len(grupo) == 1:
        return grupo[0]
    separador = _SEPARADOR[grupo[0].modality]
    texto, fragmentos = "", []
    for draft in grupo:
        if texto:
            texto += separador
        fragmentos.extend(_desplazado(f, len(texto)) for f in draft.fragments)
        texto += draft.text or ""
    calidad = (_calidad_comparable(grupo[0]) if len(texto) >= SHORT_TEXT_CHARS
               else dict(grupo[0].quality))
    return replace(grupo[0], text=texto, fragments=fragmentos, quality=calidad,
                   time_end=grupo[-1].time_end)


def _troceados(fragmentos: Sequence[FragmentDraft], maximo: int) -> list[FragmentDraft]:
    """Los fragmentos, partiendo el que pase de `maximo` (una ristra sin puntos)."""
    salida: list[FragmentDraft] = []
    for f in fragmentos:
        if len(f.literal_text) <= maximo:
            salida.append(f)
            continue
        salida.extend(
            replace(f, literal_text=trozo, start=f.start + ini, end=f.start + fin)
            for ini, fin, trozo in split_bounded(f.literal_text, maximo))
    return salida


def _corte_en_frase(actual: Sequence[FragmentDraft], objetivo: int) -> int:
    """Cuantos fragmentos de `actual` cierran la pieza sin cortar una frase.

    Las lineas de un OCR no acaban en punto: se retrocede hasta la ultima que si,
    sin bajar del 60 % del objetivo. Sin ninguna, se corta donde toca.
    """
    for k in range(len(actual), 0, -1):
        if actual[k - 1].end - actual[0].start < 0.6 * objetivo:
            break
        if actual[k - 1].literal_text.rstrip().endswith(_FIN_DE_FRASE):
            return k
    return len(actual)


def _partir(draft: EpisodeDraft, objetivo: int) -> list[EpisodeDraft]:
    texto = draft.text or ""
    if draft.modality not in _DIVISIBLES or len(texto) <= objetivo * HOLGURA:
        return [draft]
    fragmentos = _troceados(draft.fragments, objetivo)
    if len(fragmentos) < 2 or any(
            a.end > b.start for a, b in zip(fragmentos, fragmentos[1:])):
        return [draft]
    piezas: list[list[FragmentDraft]] = []
    actual: list[FragmentDraft] = []
    for f in fragmentos:
        if actual and f.end - actual[0].start > objetivo:
            k = _corte_en_frase(actual, objetivo)
            piezas.append(actual[:k])
            actual = actual[k:]
        actual.append(f)
    if piezas and (actual[-1].end - actual[0].start < objetivo * COLA_MINIMA
                   and actual[-1].end - piezas[-1][0].start <= objetivo * HOLGURA):
        piezas[-1].extend(actual)
    else:
        piezas.append(actual)
    if len(piezas) < 2:
        return [draft]
    salida = []
    for i, pieza in enumerate(piezas):
        # De fragmento a fragmento, no solo lo citado: lo que el OCR leyo y no
        # anclo sigue siendo texto del episodio.
        inicio = 0 if i == 0 else pieza[0].start
        fin = len(texto) if i + 1 == len(piezas) else piezas[i + 1][0].start
        trozo = texto[inicio:fin]
        trozo = trozo[:max(len(trozo.rstrip()), pieza[-1].end - inicio)]
        tiempos: dict[str, Any] = {}
        if draft.time_start is not None and all(f.time_start is not None for f in pieza):
            tiempos = {"time_start": pieza[0].time_start, "time_end": pieza[-1].time_end}
        salida.append(replace(
            draft, text=trozo, fragments=[_desplazado(f, -inicio) for f in pieza],
            **tiempos))
    return salida


def agrupar_episodios(
    drafts: Sequence[EpisodeDraft], objetivo: int = CARACTERES_POR_EPISODIO
) -> list[EpisodeDraft]:
    """Los mismos episodios, en el mismo orden, con un tamano util. Determinista."""
    objetivo = int(objetivo)
    if objetivo < 1:
        raise ValueError(f"el objetivo tiene que ser >= 1, no {objetivo}")
    grupos: list[tuple[Optional[str], int, list[EpisodeDraft]]] = []
    for draft in (pieza for d in drafts for pieza in _partir(d, objetivo)):
        clave, largo = _clave(draft), len(draft.text or "")
        if grupos and clave is not None and grupos[-1][0] == clave:
            junto = grupos[-1][1] + len(_SEPARADOR[draft.modality]) + largo
            if junto <= objetivo:
                grupos[-1] = (clave, junto, [*grupos[-1][2], draft])
                continue
        grupos.append((clave, largo, [draft]))

    salida: list[tuple[Optional[str], int, list[EpisodeDraft]]] = []
    for clave, largo, grupo in grupos:
        if salida and clave is not None and salida[-1][0] == clave:
            junto = salida[-1][1] + len(_SEPARADOR[grupo[0].modality]) + largo
            if largo < objetivo * COLA_MINIMA and junto <= objetivo * HOLGURA:
                salida[-1] = (clave, junto, [*salida[-1][2], *grupo])
                continue
        salida.append((clave, largo, grupo))
    return [_juntar(grupo) for _, _, grupo in salida]


__all__ = ["CARACTERES_POR_EPISODIO", "COLA_MINIMA", "HOLGURA", "agrupar_episodios"]
