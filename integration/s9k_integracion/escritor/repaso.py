"""Qué hay que volver a mirar de un documento con cada lote, para no recorrerlo entero.

Al completarse una versión, lo que solo sostenía otra anterior queda `reemplazada`. Mirarlo exige recorrer todo lo que dice el
documento, y basta con hacerlo UNA vez, cuando la versión se completa. El invariante que permite no repetirlo: si el documento está
`repasado`, toda afirmación suya que no esté en `por_repasar` ni en `en_revision` está como la dejaría otro repaso. Eso solo
depende de sus apoyos, de su estado, de la versión de sus documentos y de la de los fragmentos que cita; así que:

- un lote solo puede cambiarlo en las afirmaciones que toca, y esas las mira (`Repaso`);
- si cambia la versión del documento, o un fragmento deja de ser de ella, se vuelve a contar y se repasa entero al completarse;
- una versión nueva de un documento puede dejar sin sostén, sin tocarlas, afirmaciones que también apoyan otros: se miran como si las
  tocara (`_compartidas`);
- toda orden termina en `anotar`, que mira lo que ella ha tocado y deja en `por_repasar` lo que el próximo lote del documento
  cambiaría: así el resultado, y el momento en que ocurre, son los de recorrerlo entero.

`confirmados` cuenta los fragmentos confirmados de la versión publicada. Nunca es menos de los que hay: mientras no llegue al total,
la versión no está completa, y cuando llega se comprueba de verdad (`version_completa`).

`con_oculto`: False mientras nada del documento haya tenido un nivel puesto por una persona. Entonces no hay nada que seguir de una
versión a otra (`ocultacion.SinOcultos`). No vuelve a False, y si no consta cuenta como que sí: solo hace mirar más.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from . import modelo as M
from .contexto import Contexto
from .estado import Borrador, Registro
from .identidad import en_revision, pide_repaso, reemplazar, repasar
from .lectura import de_version, version_completa
from .resolucion import RETIRADA

_VERSION = ("source_hash", "revision", "ultimo_hash", "ultima_revision", "fragmentos_total", "estado")
_DE_FRAGMENTO = ("confirmado", "revision_documento", "source_hash")


def _de(r: Registro | None, campos: Iterable[str]) -> tuple:
    return tuple((r or {}).get(k) for k in campos)


def _cuenta(f: Registro | None, d: Registro | None) -> bool:
    return bool(f and d and f.get("confirmado")) and de_version(f, d["source_hash"], d["revision"])      # type: ignore[arg-type,index]


def _confirmados(b: Borrador, d: Registro) -> int:
    return sum(_cuenta(f, d) for f in b.buscar(M.FRAGMENTO, "document_id", [d["id"]]))


def _tocadas(b: Borrador, desde: int) -> dict[str, set[str]]:
    """documento -> afirmaciones suyas que han cambiado, o cuyos apoyos han cambiado, desde ese punto del diario."""
    afirmaciones, apoyos = set(), set()
    for etiqueta, i, previo in b.diario[desde:]:
        if etiqueta == M.AFIRMACION:
            afirmaciones.add(i)
        elif etiqueta == M.APOYO:
            apoyos.add(i)
            afirmaciones |= {previo["afirmacion_id"]} if previo else set()     # la que lo ha perdido
    res: dict[str, set[str]] = defaultdict(set)
    for a in [*b.buscar(M.APOYO, "afirmacion_id", afirmaciones), *(b.nodo(M.APOYO, i) for i in sorted(apoyos))]:
        res[a["document_id"]].add(a["afirmacion_id"])        # type: ignore[index]
    return res


def _vale(f: Registro | None, d: Registro | None) -> bool:
    """¿Sostiene algo lo que cita ese fragmento? Como en `lectura.sostenida`."""
    return bool(f and d) and (de_version(f, d["source_hash"], d["revision"]) or (                 # type: ignore[arg-type,index]
        bool(d.get("ultimo_hash")) and de_version(f, d["ultimo_hash"], d["ultima_revision"])))    # type: ignore[arg-type,index,union-attr]


def _dejan_de_sostener(b: Borrador, primero: dict[tuple[str, str], Registro | None]) -> set[str]:
    """Los documentos que han podido dejar de sostener lo que decían: ha cambiado su versión, o un fragmento suyo ya no es de ella.
    Publicar uno, o añadirle fragmentos, no le quita sostén a nada."""
    res = {i for (e, i), previo in primero.items()
           if e == M.DOCUMENTO and previo is not None and _de(previo, _VERSION) != _de(b.nodo(e, i), _VERSION)}
    for (etiqueta, i), previo in primero.items():
        if etiqueta == M.FRAGMENTO and previo is not None and previo["document_id"] not in res:
            d = b.nodo(M.DOCUMENTO, previo["document_id"])
            if _vale(previo, d) and not _vale(b.nodo(etiqueta, i), d):
                res.add(previo["document_id"])
    return res


def _compartidas(b: Borrador, documentos: Iterable[str]) -> dict[str, set[str]]:
    """documento -> afirmaciones suyas que también apoya alguno de los dados."""
    res: dict[str, set[str]] = defaultdict(set)
    if documentos := set(documentos):
        suyas = {a["afirmacion_id"] for a in b.buscar(M.APOYO, "document_id", documentos)}
        for a in b.buscar(M.APOYO, "afirmacion_id", suyas):
            res[a["document_id"]].add(a["afirmacion_id"])
    return res


class Repaso:
    """El de un lote. Se crea antes de que el lote cambie nada de sus documentos."""

    def __init__(self, cx: Contexto, documentos: Iterable[str], fragmentos: Iterable[tuple[str, str]]) -> None:
        """`fragmentos`: (fragmento, documento) de los que el lote puede cambiar."""
        self.cx, self.b, self.desde = cx, cx.b, len(cx.b.diario)
        documentos = sorted(set(documentos))
        self.b.precargar(M.DOCUMENTO, documentos)
        self._antes = {i: _de(self.b.nodo(M.DOCUMENTO, i), _VERSION) for i in documentos}
        self._contaban = {(f, i): _cuenta(self.b.nodo(M.FRAGMENTO, f), self.b.nodo(M.DOCUMENTO, i)) for f, i in set(fragmentos)}

    def cerrar(self, documento_id: str, decididas: Iterable[str]) -> int:
        """`decididas`: las que dejan de esperar revisión. Devuelve cuántas afirmaciones quedan reemplazadas."""
        b, d = self.b, self.b.nodo(M.DOCUMENTO, documento_id)
        if d is None:
            return 0
        self.cx.repasados.add(documento_id)
        pendientes: set[str] = set()
        if d.get("confirmados") is None or _de(d, _VERSION) != self._antes[documento_id]:
            n, repasado = _confirmados(b, d), False
        else:
            suyos = {f: antes for (f, i), antes in self._contaban.items() if i == documento_id}
            ahora = {f: _cuenta(b.nodo(M.FRAGMENTO, f), d) for f in suyos}
            n = d["confirmados"] + sum(ahora.values()) - sum(suyos.values())
            repasado = bool(d.get("repasado")) and not any(antes and not ahora[f] for f, antes in suyos.items())
            pendientes = set(d.get("por_repasar") or [])
        res = 0
        if d.get("fragmentos_total") and n >= d["fragmentos_total"]:
            if repasado:
                otros = {i for i, antes in self._antes.items() if i != documento_id and any(antes) and antes != _de(b.nodo(M.DOCUMENTO, i), _VERSION)}
                res = repasar(self.cx, documento_id, _tocadas(b, self.desde)[documento_id] | pendientes | set(decididas)
                              | _compartidas(b, otros)[documento_id])
            elif version_completa(b, d):
                res, repasado = reemplazar(self.cx, documento_id), True
        b.cambiar(M.DOCUMENTO, documento_id, confirmados=n, repasado=repasado or None, por_repasar=None)
        return res


def anotar(cx: Contexto, *, lote: bool = False) -> None:
    """Al final de toda orden, ya planificada. Los documentos de un lote los ha repasado él."""
    b, propios = cx.b, cx.repasados if lote else set()
    marcar_ocultos(b)
    enteros, primero = set(), {}
    for etiqueta, i, previo in b.diario:
        if etiqueta in (M.DOCUMENTO, M.FRAGMENTO):
            primero.setdefault((etiqueta, i), previo)
    for (etiqueta, i), previo in primero.items():
        r = b.nodo(etiqueta, i)
        if etiqueta == M.DOCUMENTO and _de(previo, (*_VERSION, "en_revision")) != _de(r, (*_VERSION, "en_revision")):
            enteros.add(i)
        elif etiqueta == M.FRAGMENTO and _de(previo, _DE_FRAGMENTO) != _de(r, _DE_FRAGMENTO) and (previo or r["confirmado"]):   # type: ignore[index]
            enteros.add(r["document_id"])                    # type: ignore[index]
    tocadas = _tocadas(b, 0)
    for i, suyas in _compartidas(b, _dejan_de_sostener(b, primero)).items():
        tocadas.setdefault(i, set()).update(suyas)
    b.precargar(M.DOCUMENTO, {*enteros, *tocadas})
    for i in sorted(enteros - propios):
        d = b.nodo(M.DOCUMENTO, i)
        if d["estado"] == RETIRADA:                          # type: ignore[index]
            b.cambiar(M.DOCUMENTO, i, confirmados=None, repasado=None, por_repasar=None)      # al volver, se cuenta otra vez
            continue
        completa = version_completa(b, d)                    # type: ignore[arg-type]
        suyas = {a["afirmacion_id"] for a in b.buscar(M.APOYO, "document_id", [i])} if completa else set()
        b.cambiar(M.DOCUMENTO, i, confirmados=_confirmados(b, d), repasado=completa or None,       # type: ignore[arg-type]
                  por_repasar=_por_repasar(cx, i, suyas) or None)
    for i, suyas in sorted(tocadas.items()):
        d = b.nodo(M.DOCUMENTO, i)
        if i not in propios and i not in enteros and d is not None and d.get("repasado"):
            quedan = set(d.get("por_repasar") or []) - suyas
            b.cambiar(M.DOCUMENTO, i, por_repasar=sorted({*quedan, *_por_repasar(cx, i, suyas)}) or None)


def _por_repasar(cx: Contexto, documento_id: str, afirmaciones: set[str]) -> list[str]:
    return sorted(pide_repaso(cx, documento_id, afirmaciones - en_revision(cx.b, cx.b.nodo(M.DOCUMENTO, documento_id))))   # type: ignore[arg-type]


def marcar_ocultos(b: Borrador) -> None:
    """Los documentos de lo que tiene, desde la última vez, un nivel puesto por una persona o heredado de él."""
    nuevos, b.ocultos_hasta = b.diario[b.ocultos_hasta:], len(b.diario)
    por: dict[str, set[str]] = defaultdict(set)
    for etiqueta, i, _ in nuevos:
        por[etiqueta].add(i)
    apoyos = [b.nodo(M.APOYO, i) for i in sorted(por[M.APOYO])]
    b.precargar(M.AFIRMACION, {a[k] for a in apoyos for k in ("afirmacion_id", "afirmacion_origen_id")})   # type: ignore[index]

    def humanos(etiqueta: str, ids: Iterable[str]) -> list[Registro]:
        return [r for i in sorted(ids) if (r := b.nodo(etiqueta, i)) is not None and r.get("nivel_humano")]
    docs = {r["document_id"] for e in (M.FRAGMENTO, M.EVIDENCIA) for r in humanos(e, por[e])}
    docs |= {a["document_id"] for a in apoyos if humanos(M.AFIRMACION, {a["afirmacion_id"], a["afirmacion_origen_id"]})}   # type: ignore[index]
    suyas = [r["id"] for r in humanos(M.AFIRMACION, por[M.AFIRMACION])]
    docs |= {a["document_id"] for campo in ("afirmacion_id", "afirmacion_origen_id") for a in b.buscar(M.APOYO, campo, suyas)}
    citas = {i for n in humanos(M.NOMBRE, por[M.NOMBRE]) for i in n.get("evidencias") or []}
    b.precargar(M.EVIDENCIA, citas)
    docs |= {b.nodo(M.EVIDENCIA, i)["document_id"] for i in citas}      # type: ignore[index]
    for i in sorted(docs):
        if (d := b.nodo(M.DOCUMENTO, i)) is not None and d.get("con_oculto") is False:
            b.cambiar(M.DOCUMENTO, i, con_oculto=True)


def precargar_documentos(b: Borrador, documentos: Iterable[str]) -> None:
    """Lo que va a hacer falta para cerrar o reabrir documentos enteros, de cada clase de una vez. Sin esto, el resultado es el mismo
    con una consulta por elemento; y por cada entidad, recorriendo todas las afirmaciones de la bóveda."""
    if not (documentos := sorted(set(documentos))):
        return
    b.buscar(M.FRAGMENTO, "document_id", documentos)
    citas = b.buscar(M.EVIDENCIA, "document_id", documentos)
    b.buscar(M.NOMBRE, "evidencias", [e["id"] for e in citas])
    ids = {a[k] for a in b.buscar(M.APOYO, "document_id", documentos) for k in ("afirmacion_id", "afirmacion_origen_id")}
    b.precargar(M.AFIRMACION, ids)
    entidades = {i for x in ids if (r := b.nodo(M.AFIRMACION, x)) is not None for i in r["referidos"]}
    b.precargar(M.ENTIDAD, entidades)
    b.buscar(M.NOMBRE, "titular_id", entidades)
    ids |= {r["id"] for r in b.buscar(M.AFIRMACION, "referidos", entidades)}
    b.buscar(M.EVENTO, "referidos", entidades)
    b.buscar(M.EQUIVALENCIA, "entidades", entidades)
    b.buscar(M.AFIRMACION, "unida_a", ids)
    for campo in ("afirmacion_id", "afirmacion_origen_id"):
        b.precargar(M.EVIDENCIA, {a["evidencia_id"] for a in b.buscar(M.APOYO, campo, ids)})


__all__ = ["Repaso", "anotar", "marcar_ocultos", "precargar_documentos"]
