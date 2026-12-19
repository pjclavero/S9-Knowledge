"""Etapa 6 — de extracciones de la pasada R a borradores de `Claim`/`Event` (especificación §6.1 y §6.3).

Sin ontología cerrada: el predicado es el que propone el modelo en
castellano, con código estable derivado. Lo que el modelo omite no se completa
con los valores por defecto del contrato: una afirmación sin polaridad,
modalidad o atribución válidas se descarta con su motivo. Las fechas solo se
conservan si son literales de la cita; un calendario no se convierte.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from s9k_contrato.comun import Etiqueta, TemporalPrecision, TemporalValue, TypedValue, ValueKind
from s9k_contrato.conocimiento import (Attribution, AttributionKind, Modality, Polarity,
                                       es_predicado_generico)
from s9k_contrato.validacion import _etiqueta_no_castellano  # misma regla que aplica validar_lote

from .anchoring import EstadoAnclaje, anclar_dentro, apariciones
from .langextract_adapter import atributo, atributo_lista

#: Palabras de enlace que no aportan significado propio a una cita (varias lenguas).
_ENLACES = frozenset({"y", "e", "o", "u", "ni", "de", "del", "la", "el", "los", "las", "con", "a", "al",
                      "and", "or", "the", "of", "with", "et", "ou", "le", "les", "des", "du", "avec"})


def slug(texto: str) -> str | None:
    t = unicodedata.normalize("NFD", texto.casefold())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")[:64].rstrip("_")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", t or ""):
        return None
    return t


def etiqueta(texto: str | None) -> Etiqueta | None:
    """Etiqueta abierta con código estable; None si no es castellano visible."""
    if not texto:
        return None
    texto = texto.strip()[:120]
    code = slug(texto)
    if code is None or _etiqueta_no_castellano(texto):
        return None
    return Etiqueta(code=code, label_es=texto, is_new=True)


def solo_nombres(cita: str, extremos: list[str]) -> bool:
    """La cita no contiene más que los nombres de los extremos y palabras de enlace."""
    resto = cita
    for e in sorted(extremos, key=len, reverse=True):
        resto = resto.replace(e, " ")
    palabras = [p for p in re.findall(r"\w+", resto.casefold()) if p not in _ENLACES]
    return not palabras


def tiempo(ex, cita: str) -> tuple[TemporalValue | None, str | None]:
    """TemporalValue literal. Devuelve (valor, motivo de bloqueo o None)."""
    original = atributo(ex, "tiempo_texto")
    if not original:
        return None, None
    if original not in cita:
        return None, "tiempo_no_literal"
    cal = atributo(ex, "tiempo_calendario") or "desconocido"
    try:
        prec = TemporalPrecision(atributo(ex, "tiempo_precision") or "desconocida")
    except ValueError:
        prec = TemporalPrecision.desconocida
    ini, fin = atributo(ex, "tiempo_inicio"), atributo(ex, "tiempo_fin")
    motivo = None
    for v in (ini, fin):
        if v and any(n not in original for n in re.findall(r"\d+", v)):
            motivo = "fecha_no_sustentada"       # una cifra que no está en la cita = fecha inventada
    if motivo or prec in (TemporalPrecision.desconocida, TemporalPrecision.relativa):
        # relativa sin referencia localizada: se conserva el texto, sin fechas ni orden inventado
        return TemporalValue(precision=TemporalPrecision.desconocida, calendar=cal, original_text=original), motivo
    if prec == TemporalPrecision.intervalo and not (ini or fin):
        return TemporalValue(precision=TemporalPrecision.desconocida, calendar=cal, original_text=original), None
    return TemporalValue(precision=prec, calendar=cal, start=ini, end=fin, original_text=original), None


def valor(ex, cita: str) -> tuple[TypedValue | None, str | None]:
    original = atributo(ex, "valor")
    if not original:
        return None, "sin_objeto"
    if original not in cita:
        return None, "valor_no_literal"
    try:
        kind = ValueKind(atributo(ex, "tipo_valor") or "texto")
    except ValueError:
        kind = ValueKind.texto
    unidad = atributo(ex, "unidad")
    if kind in (ValueKind.numero, ValueKind.cantidad):
        m = re.search(r"-?\d+(?:[.,]\d+)?", original)
        if not m:
            return TypedValue(kind=ValueKind.texto, original_text=original), None
        num = float(m.group(0).replace(",", "."))
        if kind == ValueKind.cantidad and not unidad:
            kind = ValueKind.numero
        return TypedValue(kind=kind, original_text=original, number=num,
                          unit=unidad if kind == ValueKind.cantidad else None), None
    if kind == ValueKind.fecha:
        t, motivo = tiempo(ex, cita)
        if t is None:
            t = TemporalValue(precision=TemporalPrecision.desconocida, original_text=original)
        return TypedValue(kind=kind, original_text=original, temporal=t), motivo
    if kind == ValueKind.booleano:
        return TypedValue(kind=ValueKind.texto, original_text=original), None
    return TypedValue(kind=kind, original_text=original), None


@dataclass
class Extremo:
    literal: str
    claves: list[tuple[str, int, int]] = field(default_factory=list)   # menciones candidatas (todas la misma superficie)


@dataclass
class Borrador:
    """Afirmación, regla o evento pendiente de identidad y verificación."""

    clase: str
    chunk_id: str
    inicio: int
    fin: int
    cita: str
    ex: Any
    sujeto: Extremo | None = None
    objeto: Extremo | None = None
    hablante: Extremo | None = None
    participantes: list[tuple[str, Extremo]] = field(default_factory=list)
    lugar: Extremo | None = None
    motivo: str | None = None          # descarte (no se emite)
    bloqueo: str | None = None         # se emite, pero no puede publicarse


def localizar_extremo(texto: str, literal: str | None, ini: int, fin: int,
                      registrar) -> Extremo | None:
    """Extremo dentro de la cita; si no está (sujeto omitido), sus apariciones en
    el fragmento, sin fabricar una mención en la cita."""
    if not literal:
        return None
    e = Extremo(literal)
    a = anclar_dentro(texto, literal, ini, fin)
    if a.estado == EstadoAnclaje.exacto:
        e.claves.append(registrar(a.inicio, a.fin))
        return e
    if a.estado == EstadoAnclaje.ambiguo:
        return e
    for p in apariciones(texto, literal):
        e.claves.append(registrar(p, p + len(literal)))
    return e


def factualidad(ex) -> tuple[Polarity, Modality, AttributionKind, str | None, str | None] | str:
    """Polaridad, modalidad y atribución tal como las da el modelo, o el motivo de descarte."""
    try:
        pol = Polarity(atributo(ex, "polaridad") or "")
    except ValueError:
        return "polaridad_omitida_o_invalida"
    try:
        mod = Modality(atributo(ex, "modalidad") or "")
    except ValueError:
        return "modalidad_no_contractual"
    try:
        atr = AttributionKind(atributo(ex, "atribucion") or "")
    except ValueError:
        return "atribucion_omitida_o_invalida"
    hablante, verbo = atributo(ex, "hablante"), atributo(ex, "verbo_atribucion")
    if atr == AttributionKind.narrador and hablante:
        return "atribucion_incoherente"
    return pol, mod, atr, hablante, verbo


def preparar(ex, chunk_id: str, texto: str, ini: int, fin: int, registrar) -> Borrador:
    clase = ex.extraction_class
    b = Borrador(clase, chunk_id, ini, fin, texto[ini:fin], ex)
    if clase == "evento":
        for p in atributo_lista(ex, "participantes"):
            nombre, _, rol = p.partition("|")
            e = localizar_extremo(texto, nombre.strip(), ini, fin, registrar)
            if e and e.claves:
                b.participantes.append((rol.strip() or "participante", e))
        b.lugar = localizar_extremo(texto, atributo(ex, "lugar"), ini, fin, registrar)
        if isinstance(factualidad(ex), str):
            b.motivo = factualidad(ex)
        return b
    f = factualidad(ex)
    if isinstance(f, str):
        b.motivo = f
        return b
    b.sujeto = localizar_extremo(texto, atributo(ex, "sujeto"), ini, fin, registrar)
    if not b.sujeto or not b.sujeto.claves:
        b.motivo = "extremo_no_localizado"
        return b
    obj = atributo(ex, "objeto")
    if obj:
        b.objeto = localizar_extremo(texto, obj, ini, fin, registrar)
        if not b.objeto or not b.objeto.claves:
            b.motivo = "extremo_no_localizado"
            return b
    elif not atributo(ex, "valor"):
        b.motivo = "sin_objeto"
        return b
    if f[3]:
        b.hablante = localizar_extremo(texto, f[3], ini, fin, registrar)
    return b
