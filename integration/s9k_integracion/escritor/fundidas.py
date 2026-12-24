"""Lo que una persona decide mientras dos entidades, o dos acontecimientos, son uno.

Nombra a una, pero lo decide sobre las dos: si la CIERRA, vale también para la otra y para lo que se diga después de cualquiera de ellas,
y sigue valiendo si se deshace la fusión. Si la abre, no se extiende: a la otra le toca lo que digan sus fuentes y lo suyo.

Consta en la propia corrección, con aquellas para las que vale (`vale_para`, `decidido_de`), y no en las piezas: así da igual cuándo
llegue cada fuente, y deja de valer en cuanto se deshace. De cada pieza nombrada manda la última decisión que valía para las dos; y
sobre lo que alguien decida después nombrando a la otra, ninguna.

Un acontecimiento lo mira al leerse (`niveles.cerrado_siendo_una`). Una entidad fundida no se lee, y solo hace falta al volver: se le
copia entonces (`poner`), y se le quita si se deshace la orden. A quien la ve se le avisa (`CIERRE_COPIADO`), para que decida si sigue así.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo, comparar_restriccion
from s9k_contrato.publicacion import OrigenClasificacion

from . import modelo as M
from .contexto import CIERRE_COPIADO, Contexto, ambito_ref, mas_permisivo, volcar
from .estado import Borrador, Registro
from .resolucion import ANULADA

#: Lo que se apunta en lugar del nivel cuando la decisión no cierra, o cuando la entidad se retira.
NO_CIERRA, RETIRADA = "-", "retirada"
#: Lo que cambia en una pieza al copiarle lo que se decidió sobre otra.
_DE_COPIA = ("estado", "motivo_estado", "nivel", "niveles_origen", "nivel_humano", "en_bloque", "nivel_propio", "nivel_abierto", "hereda_de",
             "cautela_de")


@dataclass(frozen=True)
class Cierre:
    nombrada: str                                            # la pieza que nombraba la orden
    nivel: N | None                                          # None: la retiró
    orden: str


def _entidad(r: Registro) -> str:
    """Aquella de la que es, también si hoy es parte de otra: el acontecimiento tiene el id de la suya."""
    return r.get("detalle_de") or r["id"]


def _clave(r: Registro, de: str | None = None) -> str:
    """Qué es, sea de la entidad que sea: con `de`, la que sería lo mismo en esa. Un lugar o una fecha, por lo que dijo su fuente."""
    de = de or _entidad(r)
    if "ingesta" not in r:
        return f"entidad|{de}"
    if not r.get("detalle_de"):
        return f"evento|{de}"
    dicho = json.loads(r["ingesta"])
    return f"dato|{M.huella(de, dicho['lugar'], volcar(dicho['tiempo']))}"


def anotar(cx: Contexto, r: Registro, que: str) -> None:
    """Alguien decide sobre esa pieza nombrándola: vale para ella y para la misma de todas las que hoy son una con la suya."""
    for i in sorted(cx.con_las_fundidas(_entidad(r))):
        cx.decidido.append(f"{_clave(r, i)} {r['id']} {que}")
        cx.vale_para.add(i)


def _de_otra(b: Borrador, r: Registro, nombrada: str) -> bool:
    return "ingesta" not in r or _entidad(b.nodo(M.EVENTO, nombrada)) != _entidad(r)                  # type: ignore[arg-type]


def cierres(b: Borrador, r: Registro) -> list[Cierre]:
    """ÚNICO punto que dice qué cerró alguien nombrando a otra cuando eran una, y sigue valiendo para esta. Lo que decide una partida sobre
    lo suyo no cierra lo de la campaña."""
    suyas = [c for c in b.buscar(M.CORRECCION, "vale_para", [_entidad(r)]) if c["estado"] == "vigente"]
    if not suyas:
        return []
    clave, propia, ultimas = _clave(r), -1, {}
    for c in sorted(suyas, key=lambda c: c["revision"]):
        for suya, nombrada, que in (x.split() for x in c["decidido_de"]):
            if suya == clave and nombrada == r["id"]:
                propia = c["revision"]
            elif suya == clave and _de_otra(b, r, nombrada):
                ultimas[nombrada, que == RETIRADA] = c, que
    ambito, etiqueta = ambito_ref(b, r["ambito_id"]), M.EVENTO if "ingesta" in r else M.ENTIDAD
    cadena = [*ambito.cadena, ambito.ambito_id]                                                       # type: ignore[union-attr]
    return [Cierre(nombrada, None if que == RETIRADA else N(que), c["id"]) for (nombrada, _), (c, que) in sorted(ultimas.items(), key=lambda x: x[0])
            if que != NO_CIERRA and c["revision"] > propia and b.nodo(etiqueta, nombrada)["ambito_id"] in cadena]      # type: ignore[index]


def hermanas(cx: Contexto, decidido: Iterable[str], vale_para: Iterable[str]) -> dict[tuple[str, str], list[N]]:
    """Los acontecimientos publicados, y sus lugares y fechas, para los que vale esa decisión sin nombrarlos, y con qué niveles los cierra."""
    de: dict[str, dict[str, str]] = {}
    for clave, nombrada, que in (x.split() for x in decidido):
        de.setdefault(clave, {})[nombrada] = que
    res = {}
    for r in cx.b.buscar(M.EVENTO, "entidad_id", {cx.resolver(i) for i in vale_para}):
        otras = [que for i, que in de.get(_clave(r), {}).items() if i != r["id"] and _de_otra(cx.b, r, i)]
        if otras and r["estado"] != ANULADA:
            res[(M.EVENTO, r["id"])] = [N(que) for que in otras if que != NO_CIERRA]
    return res


def _cierra_mas(nivel: N, que: str) -> bool:
    return comparar_restriccion(nivel, N(que)) not in ("menor", "igual")


# ----------------------------------------------------------------- lo que se copia, y su aviso
def _aviso(cx: Contexto, etiqueta: str, r: Registro, ident: str, nivel: str, **mas: Any) -> None:
    ya = cx.b.nodo(M.AVISO, ident)
    if ya is None:
        cx.b.crear(M.AVISO, ident, clase=CIERRE_COPIADO, estado="pendiente", elemento_clave=r["elemento_clave"], registro_id=r["id"],
                   ambito_id=r["ambito_id"], ambito_fuente=r["ambito_id"], nivel_publicado=nivel, nivel_fuente=nivel,
                   evidencias=[], afectados=[f"{etiqueta} {r['id']}"], registrado_en=cx.instante, **mas)
    elif ya["estado"] == ANULADA:
        cx.b.cambiar(M.AVISO, ident, estado="pendiente")


def anotar_copia(cx: Contexto, etiqueta: str, r: Registro, de: Iterable[str], nivel: str) -> None:
    """Ninguna orden nombró esta pieza: queda dicho de cuál le viene y cómo estaba, para poder recuperarla, y un aviso para quien la ve."""
    cx.b.cambiar(etiqueta, r["id"], copia_de=sorted({*(r.get("copia_de") or []), *de}), copia_revision=cx.revision + 1,
                 antes_de_copiar=r.get("antes_de_copiar") or volcar({k: r.get(k) for k in _DE_COPIA}))
    _aviso(cx, etiqueta, r, M.huella("aviso", CIERRE_COPIADO, r["id"], str(cx.revision + 1)), nivel)


def cerrar_igual(cx: Contexto, etiqueta: str, ident: str, nivel: N, propio: N | str | None) -> None:
    """Como si alguien la hubiera cerrado a ella; no abre nada."""
    cx.restringir(etiqueta, ident, [nivel], aunque_humano=True)
    cx.recordar_propio(etiqueta, ident, propio)
    cx.b.cambiar(etiqueta, ident, nivel_humano=True, en_bloque=None, nivel_abierto=None)


def poner(cx: Contexto, ident: str, por: str) -> None:
    """Deja a una entidad que no está fundida como le toca: como estaba, con lo que se cerró o se retiró siendo una y sigue valiendo."""
    b, r = cx.b, cx.b.nodo(M.ENTIDAD, ident)
    if r is None or not (r["estado"] == "vigente" or (r["estado"] == "retractada" and r.get("copia_de"))):
        return
    antes, tocan = r["nivel"], cierres(b, r)
    if r.get("copia_de"):
        era = json.loads(r["antes_de_copiar"])
        if (r["copia_de"], r["nivel"], r["estado"] == "retractada") == (
                sorted({c.nombrada for c in tocan}), combinar_restrictivo(N(era["nivel"]), *(c.nivel for c in tocan if c.nivel)).value,
                any(c.nivel is None for c in tocan)):
            return                                           # sigue igual: no se vuelve a avisar
        r = b.cambiar(M.ENTIDAD, ident, **era)
        b.cambiar(M.ENTIDAD, ident, nivel=_con_sus_documentos(cx, r).value)
        cx.ya_no_es_copia(M.ENTIDAD, r)
    for c in tocan:
        r = b.nodo(M.ENTIDAD, ident)                                                                 # type: ignore[assignment]
        if c.nivel is None:
            anotar_copia(cx, M.ENTIDAD, r, [c.nombrada], r["nivel"])                                 # type: ignore[index,arg-type]
            b.cambiar(M.ENTIDAD, ident, estado="retractada", motivo_estado="correccion_humana")
        elif _cierra_mas(c.nivel, r["nivel"]):                                                       # type: ignore[index]
            anotar_copia(cx, M.ENTIDAD, r, [c.nombrada], c.nivel.value)                              # type: ignore[arg-type]
            cerrar_igual(cx, M.ENTIDAD, ident, c.nivel, c.nivel)
    if b.nodo(M.ENTIDAD, ident)["nivel"] != antes:                                                   # type: ignore[index]
        cx.anotar_restauracion(M.ENTIDAD, ident, por)


def _con_sus_documentos(cx: Contexto, r: Registro) -> N:
    """El nivel que recupera. Si entretanto alguien cerró sus documentos y no le queda ninguno tan a la vista, el del menos cerrado."""
    b, nivel = cx.b, cx.reabrir(M.ENTIDAD, r, N(r["nivel"]))
    docs = [b.nodo(M.DOCUMENTO, d) for d in sorted({b.nodo(M.EVIDENCIA, i)["document_id"] for i in r.get("evidencias") or []})]   # type: ignore[index]
    despues = any(c["revision"] > r["copia_revision"] and c["origen"] == OrigenClasificacion.humano.value
                  for c in b.buscar(M.CLASIFICACION, "elemento_clave", [d["elemento_clave"] for d in docs]))      # type: ignore[index]
    if despues and all(_cierra_mas(N(d["nivel"]), nivel.value) for d in docs):                       # type: ignore[index]
        return combinar_restrictivo(nivel, mas_permisivo(N(d["nivel"]) for d in docs))                # type: ignore[index]
    return nivel


def avisar(cx: Contexto, eventos: Iterable[Registro]) -> None:
    """De los que siguen cerrados por lo que se decidió sobre otro que hoy ya no es el mismo."""
    for r in eventos:
        for c in cierres(cx.b, r) if r["estado"] == "vigente" else ():
            if sigue_aparte(cx.b, r, c) and _cierra_mas(c.nivel, r["nivel"]):                        # type: ignore[arg-type]
                _aviso(cx, M.EVENTO, r, M.huella("aviso", CIERRE_COPIADO, r["id"], c.orden), c.nivel.value, correccion_id=c.orden)      # type: ignore[union-attr]


def sigue_aparte(b: Borrador, r: Registro, c: Cierre) -> bool:
    return b.nodo(M.EVENTO, c.nombrada)["entidad_id"] != r["entidad_id"]                              # type: ignore[index]


def tras_deshacer(cx: Contexto, previa: Registro, absorbidas: dict[str, str], conocidas: Iterable[str], por: str) -> None:
    """Con la orden ya deshecha. Si era una fusión, lo cerrado mientras valía se queda en las dos, con aviso. Si fue ella la que cerró, se
    quita de todas."""
    b, decidido = cx.b, previa.get("decidido_de") or []
    suyas = {x.split()[0].split("|")[1] for x in decidido if x.startswith("entidad|")}
    suyas |= {i for i in conocidas if (b.nodo(M.ENTIDAD, i) or {}).get("copia_de")}
    for i in sorted(suyas | set(absorbidas)):
        poner(cx, i, por)
    cx.hermanas = {x: [] for x in hermanas(cx, decidido, previa.get("vale_para") or [])}
    for a in b.buscar(M.AVISO, "elemento_clave", [b.nodo(*x)["elemento_clave"] for x in cx.hermanas]):      # type: ignore[index]
        if (a["clase"], a["estado"], a.get("correccion_id")) == (CIERRE_COPIADO, "pendiente", previa["id"]):
            b.cambiar(M.AVISO, a["id"], estado=ANULADA)
    avisar(cx, b.buscar(M.EVENTO, "entidad_id", {cx.resolver(i) for par in absorbidas.items() for i in par}))


__all__ = ["Cierre", "NO_CIERRA", "RETIRADA", "anotar", "anotar_copia", "avisar", "cerrar_igual", "cierres", "hermanas", "poner", "sigue_aparte",
           "tras_deshacer"]
