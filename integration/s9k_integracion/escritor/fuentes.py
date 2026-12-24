"""La fuente publicada como tal: retirarla, reponerla, cambiar su ruta y enumerarlas (puertos `RetiradaDeFuentes` de
`decisiones` y `LectorPublicado` de `lector_bovedas`).

Retirar no borra ni deshace nada: el documento, sus fragmentos y sus citas quedan `retirada`, dejan de verse y de
sostener afirmaciones. Un elemento que también citan otras fuentes se ve solo con una cita visible de ellas. Todo lo
decidido por personas sigue registrado, así que reponer la fuente lo deja como estaba.
"""
from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Any, Iterable

from s9k_contrato.comun import AmbitoRef, NivelAmbito, NivelVisibilidad as N, combinar_restrictivo
from s9k_contrato.ids import ambito_raiz

from . import modelo as M
from .contexto import Contexto, NoAplicable, ambito_ref, volcar
from .estado import Borrador, Registro
from .identidad import dicha_por, orden_apoyo, proyeccion_evento
from .lectura import sostenida
from .resolucion import RETIRADA

FUENTE_NO_PUBLICADA = "FUENTE_NO_PUBLICADA"
FUENTE_RETIRADA = "fuente_retirada"
CODIGO_RETIRADA = "FUENTE_RETIRADA"


def _trazar(cx: Contexto, clase: str, documento_id: str, autor: str, motivo: str) -> None:
    if not autor.strip() or not motivo.strip():
        raise NoAplicable(FUENTE_NO_PUBLICADA, "retirar o reponer una fuente se firma: faltan autor o motivo", documento_id)
    cx.b.crear(M.MIGRACION, M.huella(clase, documento_id, str(cx.revision + 1)), clase=clase, documento_id=documento_id, autor=autor,
               motivo_es=motivo, revision=cx.revision + 1, registrado_en=cx.instante)


def _partes(cx: Contexto, documento_id: str) -> list[tuple[str, str]]:
    return [(M.DOCUMENTO, documento_id), *((e, r["id"]) for e in (M.FRAGMENTO, M.EVIDENCIA)
                                           for r in cx.b.buscar(e, "document_id", [documento_id]))]


def _afirmaciones(cx: Contexto, documento_id: str) -> list[str]:
    return sorted({a["afirmacion_id"] for a in cx.b.buscar(M.APOYO, "document_id", [documento_id])})


def retirar(cx: Contexto, documento_id: str, autor: str, motivo: str) -> None:
    """Repetirla, o retirar lo que nunca se publicó, no hace nada."""
    b = cx.b
    d = b.nodo(M.DOCUMENTO, documento_id)
    if d is None or d["estado"] == RETIRADA:
        return
    _trazar(cx, "retirada_fuente", documento_id, autor, motivo)
    for etiqueta, i in _partes(cx, documento_id):
        b.cambiar(etiqueta, i, estado=RETIRADA)
    for i in _afirmaciones(cx, documento_id):
        r = b.nodo(M.AFIRMACION, i)
        apoyos = sorted(b.buscar(M.APOYO, "afirmacion_id", [i]), key=orden_apoyo)
        quedan = [a for a in apoyos if b.nodo(M.EVIDENCIA, a["evidencia_id"])["estado"] != RETIRADA]
        if r["estado"] == "vigente" and not sostenida(b, apoyos):
            b.cambiar(M.AFIRMACION, i, estado="reemplazada", motivo_estado=FUENTE_RETIRADA)
        if quedan and r.get("clave_logica") and not r.get("corregida"):
            dicha_por(cx, r, quedan)                         # deja de decirse con las palabras de la retirada
    lotes = {x["lote_id"] for x in b.buscar(M.LOTE, "documentos", [documento_id])}
    for r in b.listar(M.EVENTO):
        if r.get("lote_id") in lotes and not r.get("detalle_de") and (r.get("tiempo") or r.get("lugar_id")):
            b.cambiar(M.EVENTO, r["id"], ingesta_retirada=r["ingesta"], lugar_id=None, tiempo=None, referidos=[r["entidad_id"]],
                      ingesta=volcar({**json.loads(r["ingesta"]), "lugar": None, "tiempo": None}))
    for r in b.listar(M.PROPUESTA):
        if r["estado"] == "pendiente" and any(b.nodo(M.EVIDENCIA, i)["estado"] == RETIRADA for i in r["evidencias"]):
            b.cambiar(M.PROPUESTA, r["id"], estado="descartada")


def reponer_por_ingesta(cx: Contexto, revisiones: Iterable[tuple[str, int]]) -> None:
    """Solo una versión POSTERIOR del documento despierta lo que una persona retiró. La misma o una anterior no, venga en
    la misma ejecución o en otra (la continuación de un trabajo): se rechaza el lote entero. Si el documento vuelve sin
    cambios, lo repone una persona (`reponer`)."""
    for i, revision in sorted(set(revisiones)):
        d = cx.b.nodo(M.DOCUMENTO, i)
        if d is None or d["estado"] != RETIRADA:
            continue
        if revision <= (d.get("ultima_revision") or d["revision"]):
            raise NoAplicable(CODIGO_RETIRADA, "una persona retiró esta fuente: reponla antes de seguir ingiriéndola", i)
        reponer(cx, i, "ingesta", "ha llegado una versión nueva del documento")


def reponer(cx: Contexto, documento_id: str, autor: str, motivo: str) -> None:
    b = cx.b
    d = b.nodo(M.DOCUMENTO, documento_id)
    if d is None or d["estado"] != RETIRADA:
        return
    _trazar(cx, "reposicion_fuente", documento_id, autor, motivo)
    for etiqueta, i in _partes(cx, documento_id):
        if b.nodo(etiqueta, i)["estado"] == RETIRADA:
            b.cambiar(etiqueta, i, estado="vigente")
    for i in _afirmaciones(cx, documento_id):
        r = b.nodo(M.AFIRMACION, i)
        if r["estado"] == "reemplazada" and sostenida(b, b.buscar(M.APOYO, "afirmacion_id", [i])):
            b.cambiar(M.AFIRMACION, i, estado="vigente", motivo_estado=None)
    lotes = {x["lote_id"] for x in b.buscar(M.LOTE, "documentos", [documento_id])}
    for r in b.listar(M.EVENTO):
        if r.get("ingesta_retirada") and r.get("lote_id") in lotes:
            b.cambiar(M.EVENTO, r["id"], ingesta=r["ingesta_retirada"], ingesta_retirada=None,
                      **proyeccion_evento(cx, json.loads(r["ingesta_retirada"])))


def cambiar_ruta(cx: Contexto, documento_id: str, ruta: str) -> None:
    """El documento se renombró o se movió dentro de su bóveda: la ruta es un dato, el id no cambia."""
    p = PurePosixPath(ruta.replace("\\", "/"))
    if not ruta.strip() or p.is_absolute() or ".." in p.parts or not p.parts:
        raise NoAplicable(FUENTE_NO_PUBLICADA, "la ruta de un documento es relativa a su bóveda y sin '..'", documento_id)
    d = cx.b.nodo(M.DOCUMENTO, documento_id)
    if d is None:
        raise NoAplicable(FUENTE_NO_PUBLICADA, "el documento no está publicado", documento_id)
    if d.get("ultima_version"):                              # su nombre nuevo es de la versión que espera nivel: no se adelanta
        cx.b.cambiar(M.DOCUMENTO, documento_id, ultima_version=volcar({**json.loads(d["ultima_version"]), "ruta": p.as_posix()}))
    else:
        cx.b.cambiar(M.DOCUMENTO, documento_id, ruta=p.as_posix())


def ambito_y_nivel(b: Borrador, documento_id: str) -> tuple[AmbitoRef, N]:
    d = b.nodo(M.DOCUMENTO, documento_id)
    if d is None:
        raiz = ambito_raiz(b.vault_id)
        return ambito_ref(b, raiz) or AmbitoRef(ambito_id=raiz, nivel=NivelAmbito.boveda, cadena=[]), N.pendiente_clasificacion
    return ambito_ref(b, d["ambito_id"]), _nivel_vigente(d)  # type: ignore[return-value]


def _nivel_vigente(d: Registro) -> N:
    """Con una versión más reservada aparte, a la espera de que alguien la clasifique, el de esa versión."""
    return combinar_restrictivo(N(d["nivel"]), *([N(d["ultimo_nivel"])] if d.get("ultimo_nivel") else []))


def publicados(b: Borrador) -> list[dict[str, Any]]:
    """Todos los documentos, también los de fuente retirada (`retirado`): id, ruta, hash y revisión de la última versión
    ingerida, y su ámbito y nivel vigentes."""
    ultimas = [(d, json.loads(d["ultima_version"]) if d.get("ultima_version") else d)
               for d in b.listar(M.DOCUMENTO) if d["estado"] in ("vigente", RETIRADA)]
    return [{"document_id": d["id"], "vault_path": u["ruta"], "source_hash": u["source_hash"],
             "revision": u["revision"], "ambito_id": d["ambito_id"],
             "nivel": _nivel_vigente(d).value, "retirado": d["estado"] == RETIRADA} for d, u in ultimas if u.get("ruta")]
