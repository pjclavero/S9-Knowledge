"""¿Sigue todo como lo vio quien da la orden? `payload["vista"]` de `cambiar_visibilidad` (opcional):

    {"revision": R, "tras": [correction_id, …]}

`R` es la revisión de la bóveda que se le enseñó (`S9KBoveda.revision`); `tras`, las correcciones ya aplicadas de su misma
acción cuando se da en varios pasos. Lo que se publicó o cambió después de `R`, y no por ellas, no lo vio. Si algo de eso es
de lo que trata la orden, no se aplica nada. Se compara dentro de la transacción: no queda hueco entre mirar y escribir.

Trata de lo que la orden cambia (al resolver «por_decidir», también lo que nació de ahí); al abrir un documento o un
fragmento, de todo lo que contiene y se apoya en él; al ocultar un nombre, de las citas, afirmaciones y descripciones más
abiertas en las que se sigue leyendo.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable, Iterator

from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, TipoElemento as T, comparar_restriccion
from s9k_contrato.ids import prefijo_de
from s9k_contrato.publicacion import Correction

from . import modelo as M
from .contexto import ETIQUETA_DE, Contexto, NoAplicable, clave_elemento
from .estado import Registro
from .ocultacion import nombra
from .resolucion import ANULADA

VISTA_CAMBIADA = "VISTA_CAMBIADA"
#: De qué trata la orden: etiqueta, registro y, si lo dice otra cita, esa cita.
Pieza = tuple[str, Registro, Registro | None]


def comprobar(cx: Contexto, c: Correction, apoyado_en: Callable[..., list[tuple[str, Registro, Any]]]) -> None:
    """Con la orden ya planificada y sin escribir. No dice qué ha cambiado: puede ser algo que quien ordena no ve."""
    ajenas = _ajenas(cx, c)
    if not ajenas:
        return
    b, piezas = cx.b, list(_de_que_trata(cx, c, apoyado_en))
    ids, documentos, todo = _tocado(cx, ajenas)
    claves = {(x["elemento_clave"], x["ambito_id"]) for _, r, cita in piezas for x in (r, cita) if x is not None}
    nuevas = any(x["revision"] in ajenas and (x["elemento_clave"], x["ambito_id"]) in claves
                 for x in b.buscar(M.CLASIFICACION, "elemento_clave", {k for k, _ in claves}))
    if nuevas or (piezas and todo) or any(r["id"] in ids or documentos & _documentos(cx, e, r) for e, r, _ in piezas):
        raise NoAplicable(VISTA_CAMBIADA, "lo publicado ha cambiado desde que se miró: no se ha aplicado nada; vuelve a mirarlo",
                          c.target_ids[0])


def _ajenas(cx: Contexto, c: Correction) -> set[int]:
    """Las revisiones posteriores a lo que vio, sin contar las de su propia acción."""
    vista = c.payload["vista"]
    vio, suyas = vista["revision"], vista.get("tras") or []
    if type(vio) is not int or not 0 <= vio <= cx.revision or not isinstance(suyas, list):
        raise TypeError("vista")
    propias = set()
    for i in suyas:
        r = cx.b.nodo(M.CORRECCION, i)
        if r is None or r["autor"] != c.author:
            raise TypeError("vista.tras")
        propias.add(r["revision"])
    return set(range(vio + 1, cx.revision + 1)) - propias


def _tocado(cx: Contexto, ajenas: set[int]) -> tuple[set[str], set[str], bool]:
    """Lo que cambiaron en esas revisiones las correcciones (ids) y las órdenes sobre documentos enteros; y si alguna fue
    sobre toda la bóveda. Lo que nació o cambió de nivel consta además en el historial de clasificación."""
    ids: set[str] = set()
    documentos: set[str] = set()
    todo = False
    for r in cx.b.listar(M.CORRECCION):
        if r.get("revision") in ajenas:
            cambios = json.loads(r["cambios"])
            ids |= {x[1] for x in [*cambios["altas"], *cambios["cambios"]]}
    for r in cx.b.listar(M.MIGRACION):
        if r.get("revision") in ajenas and r.get("clase") != "aviso_resuelto":
            documentos |= {r["documento_id"]} if r.get("documento_id") else set()
            todo = todo or not r.get("documento_id")
    return ids, documentos, todo


def _documentos(cx: Contexto, etiqueta: str, r: Registro) -> set[str]:
    if etiqueta == M.DOCUMENTO:
        return {r["id"]}
    if etiqueta == M.AFIRMACION:
        return {a["document_id"] for a in cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"]])}
    return {r["document_id"]} if r.get("document_id") else {
        e["document_id"] for i in r.get("evidencias") or [] if (e := cx.b.nodo(M.EVIDENCIA, i)) is not None}


def _abre(antes: N, nivel: N) -> bool:
    return antes == N.pendiente_clasificacion or comparar_restriccion(nivel, antes) not in ("igual", "mayor")


def _de_que_trata(cx: Contexto, c: Correction, apoyado_en: Callable[..., list[tuple[str, Registro, Any]]]) -> Iterator[Pieza]:
    b, plan, nivel = cx.b, cx.b.plan(), N(c.payload["nivel"])
    for etiqueta in sorted(set(ETIQUETA_DE.values())):
        for i, _ in plan.cambiar.get(etiqueta, ()):
            yield etiqueta, b.nodo(etiqueta, i), None        # type: ignore[misc]
    if c.payload.get("por_decidir"):
        return
    for x in c.payload.get("elementos") or []:
        ref = ElementoRef.model_validate(x)
        if ref.tipo in (T.nombre, T.alias):
            textos = {n["texto"] for n in b.buscar(M.NOMBRE, "elemento_clave", [clave_elemento(ref)])
                      if n["ambito_id"] == c.payload["ambito_id"]}
            for t in sorted(textos):
                yield from _donde_se_lee(cx, t, c.payload["ambito_id"], nivel)
    for i in c.target_ids if not c.payload.get("elementos") else ():
        etiqueta = {"doc": M.DOCUMENTO, "chk": M.FRAGMENTO}.get(prefijo_de(i) or "")
        if etiqueta is None or not _abre(N((plan.antes.get(etiqueta, {}).get(i) or {}).get("nivel") or nivel), nivel):
            continue
        doc = i if etiqueta == M.DOCUMENTO else b.nodo(etiqueta, i)["document_id"]                # type: ignore[index]
        citas = [e for e in b.buscar(M.EVIDENCIA, "document_id", [doc]) if i in (doc, e["chunk_id"]) and e["estado"] != ANULADA]
        yield from ((M.EVIDENCIA, e, None) for e in citas)
        yield from ((M.FRAGMENTO, f, None) for f in b.buscar(M.FRAGMENTO, "document_id", [doc]) if i in (doc, f["id"]))
        yield from ((e, r, None) for e, r, _ in apoyado_en(cx, doc, {x["id"] for x in citas}))


def _donde_se_lee(cx: Contexto, nombre: str, ambito: str, nivel: N) -> Iterator[Pieza]:
    """En el ámbito del nombre y en los que cuelgan de él; lo que ya es igual de reservado o más no lo delata."""
    b = cx.b

    def abierta(r: Registro) -> bool:
        return (r["estado"] in ("vigente", "reemplazada") and r["nivel"] != N.pendiente_clasificacion.value
                and _abre(nivel, N(r["nivel"])) and ambito in cx.cadena(r["ambito_id"]))
    for etiqueta, campo in ((M.EVIDENCIA, "cita"), (M.DESCRIPCION, "texto")):
        yield from ((etiqueta, r, None) for r in b.listar(etiqueta) if nombra(r[campo], nombre) and abierta(r))
    for r in b.listar(M.AFIRMACION):
        if _dice(r["contenido"], nombre) and abierta(r):
            yield M.AFIRMACION, r, None
    for a in b.listar(M.APOYO):                              # la misma afirmación, con las palabras de otra fuente
        if _dice(a["contenido"], nombre) and abierta(r := b.nodo(M.AFIRMACION, a["afirmacion_id"])):       # type: ignore[arg-type]
            yield M.AFIRMACION, r, b.nodo(M.EVIDENCIA, a["evidencia_id"])                         # type: ignore[misc]


def _dice(contenido: str, nombre: str) -> bool:
    def textos(v: Any) -> Iterable[str]:
        if isinstance(v, (dict, list)):
            for x in v.values() if isinstance(v, dict) else v:
                yield from textos(x)
        elif isinstance(v, str):
            yield v
    return any(nombra(t, nombre) for t in textos(json.loads(contenido)))


__all__ = ["VISTA_CAMBIADA", "comprobar"]
