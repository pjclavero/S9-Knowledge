"""Al deshacer un cambio de visibilidad, lo publicado DESPUÉS de él se vuelve a leer, en la misma transacción.

Deshacer restaura exactamente lo que la orden cambió. Pero lo que llegó después nació con ella puesta: si abría, nació a la
vista lo que ahora vuelve a estar oculto; si ocultaba, nació restringido lo que ya no lo está. Se compara lo que cada pieza
heredaría antes y después de deshacer (`Seguimiento.releido`) y se aplica solo la diferencia:

- lo que ahora dice algo oculto, o tendría que haber esperado, se cierra y queda en `por_decidir`;
- lo que solo estaba restringido por lo que se deshace recupera el nivel de su fuente, si nada más pudo cerrarlo; si no se
  puede saber, sigue cerrado y queda en `por_decidir`.

Lo que una persona decidió expresamente después sobre una pieza se respeta; lo que abrió «de una vez», no: no la nombraba.
"""
from __future__ import annotations

from typing import Any, Iterable

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo, comparar_restriccion
from s9k_contrato.ids import prefijo_de
from s9k_contrato.publicacion import CorrectionOp

from . import modelo as M
from .apoyos import siguen_a_sus_citas
from .contexto import Contexto
from .estado import Registro
from .niveles import asentar
from .ocultacion import Herencia, Seguimiento, en_otras_versiones, expreso, heredado, restringe
from .resolucion import ANULADA

_FUENTE = (M.FRAGMENTO, M.EVIDENCIA)
Cambios = list[list[Any]]


def _mas(a: N | str, b: N | str) -> bool:
    """¿Es `a` más reservado que `b`, o no se pueden comparar?"""
    return comparar_restriccion(N(a), N(b)) not in ("menor", "igual")


def _de_su_fuente(r: Registro) -> list[str]:
    """Los niveles que le dio su fuente, y los que se le sumaron. Si nació sin clasificar por lo que heredó, el que declaraba."""
    return [r["nivel_declarado"]] if r.get("nivel_declarado") else r.get("niveles_origen") or [r["nivel"]]


def _marcas(r: Registro) -> set[str]:
    return {*(r.get("hereda_de") or []), *(r.get("cautela_de") or [])}


def _posteriores(cx: Contexto, desde: int) -> dict[int, str]:
    """Los cambios de visibilidad que se ordenaron después y siguen valiendo, por su revisión."""
    return {r["revision"]: r["id"] for r in cx.b.listar(M.CORRECCION)
            if r["op"] == CorrectionOp.cambiar_visibilidad.value and r["estado"] == "vigente" and r["revision"] > desde}


def tapados(cx: Contexto, cambios: Cambios, desde: int) -> dict[str, list[str]]:
    """Lo que se abriría aunque una orden posterior, que sigue valiendo, lo ocultó a él, a su fragmento o a su documento sin
    que cambiara nada (ya estaba cerrado); y las órdenes que lo impiden."""
    b, posteriores = cx.b, _posteriores(cx, desde)
    if not posteriores:
        return {}
    vuelve = {}
    for etiqueta, ident, props in cambios:
        if "nivel" in props and (r := b.nodo(etiqueta, ident)) is not None and r.get("elemento_clave"):
            encima = [b.nodo(M.DOCUMENTO, r.get("document_id")), b.nodo(M.FRAGMENTO, r.get("chunk_id"))]
            vuelve[ident] = props["nivel"][0], {x["id"]: x["elemento_clave"] for x in (r, *encima) if x is not None}
    ordenes: dict[str, list[tuple[str, int]]] = {}
    for c in b.buscar(M.CLASIFICACION, "elemento_clave", {k for _, claves in vuelve.values() for k in claves.values()}):
        if c["revision"] in posteriores:
            ordenes.setdefault(c["registro_id"], []).append((c["nivel"], c["revision"]))
    return {i: [posteriores[rev] for rev in sorted(revs)] for i, (nivel, claves) in sorted(vuelve.items())
            if (revs := {rev for k in claves for n, rev in ordenes.get(k, ()) if _mas(n, nivel)})}


def impedimento(cx: Contexto, cambios: Cambios, desde: int) -> tuple[str, list[str]] | None:
    """Lo primero que está tapado, y todas las órdenes que tapan algo, la última primero."""
    impiden = tapados(cx, cambios, desde)
    if not impiden:
        return None
    revision = {i: rev for rev, i in _posteriores(cx, desde).items()}
    return next(iter(impiden)), sorted({i for ids in impiden.values() for i in ids}, key=revision.__getitem__, reverse=True)


class Recalculo:
    """Se crea ANTES de restaurar y se aplica después."""

    def __init__(self, cx: Contexto, cambios: Cambios, desde: int, por: str) -> None:
        self.cx, self.b, self.desde, self.por = cx, cx.b, desde, por
        self.restaurados = {(e, i) for e, i, props in cambios if {"nivel", "hereda_de", "cautela_de"} & set(props)}
        self.abiertos = {(e, i) for e, i, props in cambios if "nivel" in props and _mas(props["nivel"][1], props["nivel"][0])}
        self.documentos = {i: tuple(map(N, props["nivel"])) for e, i, props in cambios if e == M.DOCUMENTO and "nivel" in props}
        self.docs = sorted({*self.documentos, *(d for e, i in self.restaurados for d in self._documentos(e, i))})
        self.citas_antes = {d: {e["id"]: N(e["nivel"]) for e in self.b.buscar(M.EVIDENCIA, "document_id", [d])} for d in self.docs}
        self._primera_cita: dict[tuple[str, str], str] = {}   # (documento, afirmación) -> la cita con que se publicó
        self.nacidas = {d: self._nacidas(d) for d in self.docs}
        self.antes = {d: {rev: self._releer(d, rev, ps) for rev, ps in self.nacidas[d].items()} for d in self.docs}

    def _documentos(self, etiqueta: str, ident: str) -> set[str]:
        b, r = self.b, self.b.nodo(etiqueta, ident)
        if etiqueta == M.AFIRMACION:
            return {a["document_id"] for a in b.buscar(M.APOYO, "afirmacion_id", [ident])}
        if etiqueta == M.NOMBRE:
            return {e["document_id"] for i in r.get("evidencias") or [] if (e := b.nodo(M.EVIDENCIA, i)) is not None}  # type: ignore[union-attr]
        return {r["document_id"]} if etiqueta in _FUENTE else set()                                   # type: ignore[index]

    # ------------------------------------------------------------- qué hay que volver a leer
    def _despues(self, rs: Iterable[Registro]) -> set[str]:
        """Los que se publicaron por primera vez después de la orden."""
        rs = list(rs)
        primera: dict[str, int] = {}
        for c in self.b.buscar(M.CLASIFICACION, "elemento_clave", [r["elemento_clave"] for r in rs]):
            primera[c["elemento_clave"]] = min(c["revision"], primera.get(c["elemento_clave"], c["revision"]))
        return {r["id"] for r in rs if primera.get(r["elemento_clave"], 0) > self.desde and r["estado"] != ANULADA}

    def _revision_de(self, r: Registro) -> int:
        return self.b.nodo(M.FRAGMENTO, r.get("chunk_id") or r["id"]).get("revision_documento") or 0  # type: ignore[union-attr]

    def _nacidas(self, documento: str) -> dict[int, list[tuple[str, str]]]:
        """Por versión, lo publicado después y lo que esta orden tenía cerrado: primero los fragmentos."""
        b, res = self.b, {}
        for etiqueta in _FUENTE:
            rs = b.buscar(etiqueta, "document_id", [documento])
            ids = self._despues(rs) | {i for e, i in self.abiertos if e == etiqueta}
            for r in rs:
                if r["id"] in ids:
                    res.setdefault(self._revision_de(r), []).append((etiqueta, r["id"]))
        suyas = self._afirmaciones(documento)
        for a in sorted(b.buscar(M.APOYO, "document_id", [documento]), key=lambda a: (a["revision"], a["id"])):
            self._primera_cita.setdefault((documento, a["afirmacion_id"]), a["evidencia_id"])
        for i in sorted(self._despues(suyas) | {r["id"] for r in suyas if (M.AFIRMACION, r["id"]) in self.abiertos}):
            cita = b.nodo(M.EVIDENCIA, self._primera_cita[(documento, i)])
            res.setdefault(self._revision_de(cita), []).append((M.AFIRMACION, i))                     # type: ignore[arg-type]
        return res

    def _afirmaciones(self, documento: str) -> list[Registro]:
        ids = sorted({a["afirmacion_id"] for a in self.b.buscar(M.APOYO, "document_id", [documento])})
        self.b.precargar(M.AFIRMACION, ids)
        return [self.b.nodo(M.AFIRMACION, i) for i in ids]                                            # type: ignore[misc]

    def _declarado(self, etiqueta: str, r: Registro) -> N:
        """Lo que decía su fuente: lo menos reservado que consta, por si después se cerró con su documento."""
        if (etiqueta, r["id"]) in self.abiertos:
            return N(r["nivel"])
        if etiqueta in _FUENTE and (cambio := self.documentos.get(r["document_id"])) and self._por_su_documento(r):
            return cambio[0]
        niveles = [N(n) for n in _de_su_fuente(r)]
        return next((n for n in niveles if not any(_mas(n, x) for x in niveles)), niveles[0])

    def _por_su_documento(self, r: Registro) -> bool:
        """¿Llegó con el nivel que esa orden había puesto a su documento? Lo que diría su fuente sin ella no consta."""
        antes, puesto = self.documentos.get(r["document_id"], (None, None))
        return antes is not None and _mas(puesto, antes) and puesto.value in _de_su_fuente(r)                     # type: ignore[arg-type,union-attr]

    def _releer(self, documento: str, revision: int, piezas: list[tuple[str, str]]) -> dict[tuple[str, str], Herencia]:
        s, res = Seguimiento(self.b, documento, revision, None), {}
        for etiqueta, i in piezas:
            r = self.b.nodo(etiqueta, i)
            if etiqueta == M.AFIRMACION:
                cita = self.b.nodo(M.EVIDENCIA, self._primera_cita[(documento, i)])
                res[(etiqueta, i)] = Herencia(hereda_de=s.releida_afirmacion(i, cita["cita"], N(r["nivel"])))  # type: ignore[index]
            else:
                res[(etiqueta, i)] = s.releido(etiqueta, r, self._declarado(etiqueta, r))             # type: ignore[arg-type]
        return res

    # ------------------------------------------------------------- lo que alguien ocultó y sigue oculto
    def _raiz(self, ident: str) -> tuple[str, Registro] | None:
        """El registro que alguien ocultó: `hereda_de` y `cautela_de` llevan su id, o «afirmación@cita»."""
        ident = ident.split("@")[0]
        etiqueta = {"chk": M.FRAGMENTO, "evd": M.EVIDENCIA, "clm": M.AFIRMACION}.get(prefijo_de(ident) or "", M.NOMBRE)
        r = self.b.nodo(etiqueta, ident)
        return (etiqueta, r) if r is not None else None

    def _oculto(self, ident: str) -> N | None:
        raiz = self._raiz(ident)
        if raiz is None:
            return None
        r = raiz[1]
        propio = r["nivel_humano"] and not heredado(r) and r["estado"] != ANULADA
        return N(r["nivel"]) if propio and any(restringe(N(r["nivel"]), N(n)) for n in _de_su_fuente(r)) else None

    def _marcar(self, etiqueta: str, ident: str, hereda: Iterable[str], cautela: Iterable[str], niveles: Iterable[N]) -> None:
        """Lo cierra por lo que dicen esas piezas ocultas. No toca `niveles_origen`: su fuente no ha cambiado."""
        r = self.b.nodo(etiqueta, ident)
        nivel = combinar_restrictivo(N(r["nivel"]), *niveles)                                          # type: ignore[index]
        self._poner(etiqueta, ident, nivel, nivel_humano=True, en_bloque=None, ya_visible=None,
                    hereda_de=sorted({*(r.get("hereda_de") or []), *hereda}) or None,                  # type: ignore[union-attr]
                    cautela_de=sorted({*(r.get("cautela_de") or []), *cautela}) or None,               # type: ignore[union-attr]
                    **({} if heredado(r) and r.get("cerrada_en") else self.cx.cierre(etiqueta)))       # type: ignore[arg-type,union-attr]
        if etiqueta in _FUENTE:
            self._espera(etiqueta, ident)

    def _espera(self, etiqueta: str, ident: str) -> None:
        r = self.b.nodo(etiqueta, ident)
        if etiqueta == M.FRAGMENTO or r["chunk_id"] not in self.cx.en_espera_de(r["document_id"]):    # type: ignore[index]
            self.cx.por_decidir(ident, etiqueta)

    def _poner(self, etiqueta: str, ident: str, nivel: N, **props: Any) -> None:
        r = self.b.nodo(etiqueta, ident)
        nivel = self.cx.reabrir(etiqueta, r, nivel)                                                    # type: ignore[arg-type]
        cambia = r["nivel"] != nivel.value                                                             # type: ignore[index]
        self.b.cambiar(etiqueta, ident, nivel=nivel.value, **props)
        if cambia:
            self.cx.anotar_restauracion(etiqueta, ident, self.por)
        if etiqueta == M.AFIRMACION:                          # si no lo decidió nadie, el que le dan sus apoyos
            asentar(self.cx, etiqueta, ident, tambien_cerrar=True)

    # ------------------------------------------------------------- aplicar
    def aplicar(self) -> None:
        for d in self.docs:
            self._sostener(d)
            self._con_su_documento(d)
            for rev in sorted(self.nacidas[d]):               # en orden: cada versión hereda de las anteriores, ya corregidas
                self._cerrar(d, rev)
            self._ocultado_despues(d)
            self._abrir(d)
            for etiqueta, r, nivel in siguen_a_sus_citas(self.cx, d, self.citas_antes[d]):
                if (etiqueta, r["id"]) not in self.restaurados and (not _mas(nivel, r["nivel"]) or r["id"] in self._despues([r])):
                    self._poner(etiqueta, r["id"], nivel)

    def _sostener(self, documento: str) -> None:
        """Lo restaurado no queda más abierto que lo que dice, que pudo ocultarse o cerrarse después."""
        for etiqueta, i in sorted(self.restaurados):
            r = self.b.nodo(etiqueta, i)
            if etiqueta not in _FUENTE or r["document_id"] != documento:                              # type: ignore[index]
                continue
            if heredado(r):                                                                           # type: ignore[arg-type]
                niveles = [n for x in _marcas(r) if (n := self._oculto(x))]              # type: ignore[arg-type]
                self._poner(etiqueta, i, combinar_restrictivo(N(r["nivel"]), *niveles))               # type: ignore[index]
            else:
                self.cx.ya_no_espera(etiqueta, r)                                                     # type: ignore[arg-type]

    def _con_su_documento(self, documento: str) -> None:
        antes, puesto = self.documentos.get(documento, (None, None))
        if antes is None:
            return
        for etiqueta, i in [(e, r["id"]) for e in _FUENTE for r in self.b.buscar(e, "document_id", [documento]) if r["estado"] != ANULADA]:
            r = self.b.nodo(etiqueta, i)
            if expreso(r):                                                                           # type: ignore[arg-type]
                continue
            if _mas(antes, puesto):                           # vuelve a ser más reservado: también lo que se abrió o llegó entretanto
                self.cx.cerrar(etiqueta, i, antes, self.por)
            elif etiqueta == M.FRAGMENTO and (etiqueta, i) not in self.restaurados and self._por_su_documento(r):  # type: ignore[arg-type]
                self.cx.por_decidir(i)                        # lo que habría dicho su fuente no consta: que alguien lo mire

    def _cerrar(self, documento: str, revision: int) -> None:
        piezas, antes = self.nacidas[documento][revision], self.antes[documento][revision]
        ahora, recientes = self._releer(documento, revision, piezas), self._recientes(documento)
        for etiqueta, i in piezas:
            r, h, previa = self.b.nodo(etiqueta, i), ahora[(etiqueta, i)], antes[(etiqueta, i)]
            if expreso(r):                                                                           # type: ignore[arg-type]
                continue
            suyas = _marcas(r) | {x for d in ("decidido_de", "decidido_cautela") for x in r.get(d) or []}  # type: ignore[arg-type,union-attr]
            hereda, cautela = h.hereda_de - suyas, h.cautela_de - suyas
            if (etiqueta, i) in self.abiertos:                # ya estaba publicada: solo lo que se ha vuelto a ocultar desde entonces
                hereda, cautela = hereda & recientes, set()
            elif etiqueta == M.AFIRMACION or not self._por_su_documento(r):                           # type: ignore[arg-type]
                hereda, cautela = hereda - previa.hereda_de, cautela - previa.hereda_de - previa.cautela_de
            if r.get("en_bloque") and not hereda:             # alguien miró ya si podía ser lo ocultado          # type: ignore[union-attr]
                cautela = set()
            if hereda or cautela:
                niveles = [n for x in hereda | cautela if (n := self._oculto(x))] or h.niveles or [N.secreto]
                self._marcar(etiqueta, i, hereda, cautela, niveles)
            if etiqueta == M.EVIDENCIA:
                if h.ya_visible and not hereda | cautela:     # sin nada oculto, al publicarla solo se miró si era idéntica letra a letra
                    self.b.cambiar(etiqueta, i, ya_visible=True)
                self._con_su_fragmento(i, h.ya_visible or bool((etiqueta, i) in self.abiertos and r.get("ya_visible")))   # type: ignore[union-attr]

    def _recientes(self, documento: str) -> set[str]:
        """Lo oculto en lo que algo ha cambiado desde la orden: ello mismo o lo que lo heredaba."""
        b, claves = self.b, {}
        for r in (x for e in _FUENTE for x in b.buscar(e, "document_id", [documento])):
            claves.setdefault(r["elemento_clave"], set()).update({r["id"], *_marcas(r)})
        for i in {i for r in (x for e in _FUENTE for x in b.buscar(e, "document_id", [documento])) for i in _marcas(r)}:
            if (raiz := self._raiz(i)) is not None:
                claves.setdefault(raiz[1]["elemento_clave"], set()).add(i)
        return {i for c in b.buscar(M.CLASIFICACION, "elemento_clave", claves) if c["revision"] > self.desde for i in claves[c["elemento_clave"]]}

    def _con_su_fragmento(self, ident: str, ya_visible: bool) -> None:
        """Una cita no queda más a la vista que su fragmento, salvo que fuera idéntica y ya lo estuviera."""
        r = self.b.nodo(M.EVIDENCIA, ident)
        f = self.b.nodo(M.FRAGMENTO, r["chunk_id"])                                                   # type: ignore[index]
        if _mas(f["nivel"], r["nivel"]) and not (ya_visible and heredado(f)):                         # type: ignore[index,arg-type]
            self._poner(M.EVIDENCIA, ident, combinar_restrictivo(N(r["nivel"]), N(f["nivel"])), ya_visible=None,   # type: ignore[index]
                        **({} if heredado(r) else {"nivel_humano": False, "en_bloque": None}))        # type: ignore[arg-type]

    def _ocultado_despues(self, documento: str) -> None:
        """Lo que esta orden tenía cerrado cuando alguien ocultó lo mismo en otra versión: entonces no hizo falta cerrarlo."""
        abiertos, posteriores = {p for p in self.abiertos if p[0] in _FUENTE}, _posteriores(self.cx, self.desde)
        if not abiertos or not posteriores:
            return
        for c in self.b.listar(M.CORRECCION):
            for i in c["objetivos"] if c["revision"] in posteriores else ():
                etiqueta, r = self._raiz(i) or (None, None)
                nivel = self._oculto(i) if etiqueta in _FUENTE and r["document_id"] == documento else None   # type: ignore[index]
                for otra, j, _ in en_otras_versiones(self.b, etiqueta, r) if nivel else ():          # type: ignore[arg-type]
                    if (otra, j) in abiertos and restringe(nivel, N(self.b.nodo(otra, j)["nivel"])):   # type: ignore[arg-type,index]
                        self._marcar(otra, j, {i}, (), [nivel])                                       # type: ignore[list-item]

    # ------------------------------------------------------------- lo que ya no hay por qué ocultar
    def _abrir(self, documento: str) -> None:
        """Lo que heredó, en cualquier versión, de algo que ha dejado de estar oculto. En orden, como se cierra."""
        b, cambiadas, por_version = self.b, {i for _, i in self.restaurados}, {}
        for etiqueta in _FUENTE:
            for r in b.buscar(etiqueta, "document_id", [documento]):
                por_version.setdefault(self._revision_de(r), []).append((etiqueta, r))
        reabiertos: set[str] = set()
        for rev in sorted(por_version):
            seguimiento = None
            for etiqueta, r in por_version[rev]:
                if (etiqueta, r["id"]) in self.restaurados or r["estado"] == ANULADA:
                    continue
                if any(x.split("@")[0] in cambiadas for x in _marcas(r)):
                    seguimiento = seguimiento or Seguimiento(b, documento, rev, None)
                    h = seguimiento.releido(etiqueta, r, self._declarado(etiqueta, r))
                    if self._sin_lo_deshecho(etiqueta, r, cambiadas, h) and etiqueta == M.FRAGMENTO:
                        reabiertos.add(r["id"])
                elif etiqueta == M.EVIDENCIA and r["chunk_id"] in reabiertos and not r["nivel_humano"]:
                    self._poner(etiqueta, r["id"], self._sin_marcas(etiqueta, r, []))
        for r in self._afirmaciones(documento):
            if (M.AFIRMACION, r["id"]) not in self.restaurados and any(x.split("@")[0] in cambiadas for x in _marcas(r)):
                self._sin_lo_deshecho(M.AFIRMACION, r, cambiadas, Herencia())

    def _sin_marcas(self, etiqueta: str, r: Registro, niveles: list[N]) -> N:
        """El nivel que le queda: el de su fuente, el de lo que aún hereda y el de aquello de lo que forma parte."""
        b = self.b
        niveles = [*niveles, *(N(n) for n in _de_su_fuente(r))]
        if etiqueta == M.EVIDENCIA:
            f = b.nodo(M.FRAGMENTO, r["chunk_id"])
            niveles += [] if r.get("ya_visible") and heredado(f) else [N(f["nivel"])]                 # type: ignore[arg-type,index]
        elif etiqueta == M.AFIRMACION:
            primero = self.cx.el_primero(r["id"], b.buscar(M.APOYO, "afirmacion_id", [r["id"]]))
            niveles += [N(b.nodo(M.EVIDENCIA, i)["nivel"]) for i in primero["evidencias_conjuntas"]]   # type: ignore[index]
        return self.cx.reabrir(etiqueta, r, combinar_restrictivo(*niveles))

    def _sin_lo_deshecho(self, etiqueta: str, r: Registro, cambiadas: set[str], h: Herencia) -> bool:
        """Le quita lo que ya no está oculto; todo, si es idéntica a algo que vuelve a estar a la vista. `h`: lo que heredaría
        hoy. ¿Queda libre? Si no se sabe si además lo cerró otra orden, sigue como estaba."""
        marcas = {c: set(r.get(c) or []) for c in ("hereda_de", "cautela_de")}
        for c, ids in marcas.items():
            for x in [x for x in ids if x.split("@")[0] in cambiadas and self._oculto(x) is None]:
                ids.remove(x)
                raiz = self._raiz(x)
                if raiz is not None and heredado(raiz[1]):    # vuelve a heredar de otra: esta, también
                    marcas["hereda_de"] |= set(raiz[1].get("hereda_de") or []) if c == "hereda_de" else set()
                    marcas["cautela_de"] |= {*(raiz[1].get("cautela_de") or []), *((raiz[1].get("hereda_de") or []) if c == "cautela_de" else [])}
        marcas["hereda_de"] |= {x for x in h.hereda_de if self._oculto(x)}
        quedan = set() if h.ya_visible else marcas["hereda_de"] | marcas["cautela_de"]
        if h.ya_visible and etiqueta == M.EVIDENCIA:
            r = self.b.cambiar(etiqueta, r["id"], ya_visible=True)
        niveles = [n for x in quedan if (n := self._oculto(x))]
        nivel = self._sin_marcas(etiqueta, r, niveles)
        seguro = not _mas(r["nivel"], nivel) or not self._cerrado_con_otra(etiqueta, r)
        if quedan:
            self._poner(etiqueta, r["id"], nivel if seguro else N(r["nivel"]), **{c: sorted(ids) or None for c, ids in marcas.items()})
            if etiqueta in _FUENTE:
                self._espera(etiqueta, r["id"])
            return False
        # Sin marcas, le toca el nivel de su fuente o el de su fragmento. Si aun así queda más cerrada, no se sabe por qué.
        justo = self.cx.reabrir(etiqueta, r, self._declarado(etiqueta, r))
        if etiqueta == M.EVIDENCIA and not (r.get("ya_visible") and heredado(self.b.nodo(M.FRAGMENTO, r["chunk_id"]))):   # type: ignore[arg-type]
            justo = combinar_restrictivo(justo, N(self.b.nodo(M.FRAGMENTO, r["chunk_id"])["nivel"]))   # type: ignore[index]
        if not seguro or (etiqueta in _FUENTE and restringe(nivel, justo)):
            if etiqueta in _FUENTE:
                self._espera(etiqueta, r["id"])
            return False
        self._poner(etiqueta, r["id"], nivel, hereda_de=None, cautela_de=None, nivel_humano=False, **self._origenes(etiqueta, r, nivel))
        if etiqueta in _FUENTE:
            self.cx.ya_no_espera(etiqueta, self.b.nodo(etiqueta, r["id"]))                            # type: ignore[arg-type]
        return True

    @staticmethod
    def _origenes(etiqueta: str, r: Registro, nivel: N) -> dict[str, Any]:
        """Con qué orígenes queda lo que ya no hereda nada: los de su fuente. Pero si por sí mismo sigue sin clasificar (su región y su
        documento tienen niveles que no se comparan), en ellos consta que lo está: si no, lo leería quien solo ve uno de los dos."""
        sin = N.pendiente_clasificacion
        if nivel != sin:
            return {"niveles_origen": [r["nivel_declarado"]], "nivel_declarado": None} if r.get("nivel_declarado") else {}
        suyos = r.get("niveles_origen") or [r["nivel"]]
        return {} if etiqueta not in _FUENTE or sin.value in suyos else {
            "niveles_origen": sorted({*suyos, sin.value}), "nivel_declarado": suyos[0] if len(suyos) == 1 else None}

    def _cerrado_con_otra(self, etiqueta: str, r: Registro) -> bool:
        """¿Dio alguien, después de publicarse, otra orden sobre su documento o su fragmento? Pudo cerrarlo sin dejar rastro."""
        encima = [self.b.nodo(M.DOCUMENTO, r.get("document_id")), self.b.nodo(M.FRAGMENTO, r.get("chunk_id"))]
        suyas = [c for c in self.b.buscar(M.CLASIFICACION, "elemento_clave", [r["elemento_clave"]]) if c["registro_id"] == r["id"]]
        nacio = min((c["revision"] for c in suyas), default=0)
        return any(nacio < c["revision"] <= self.cx.revision and c["origen"] == "humano" for c in self.b.buscar(
            M.CLASIFICACION, "elemento_clave", [x["elemento_clave"] for x in encima if x is not None]))
