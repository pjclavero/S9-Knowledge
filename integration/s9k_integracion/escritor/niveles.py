"""El nivel de lo que se sostiene en varias fuentes, calculado de sus apoyos y no del orden en que llegaron.

Cada fuente que dice algo deja un APOYO en la pieza (`aportes`): las citas en que lo dice, que valen juntas; lo que el motor propuso
restringirlo; y las entidades de las que hablaba. Un apoyo tiene el nivel más cerrado de todo eso (y de las entidades absorbidas por
las que haya que pasar), y la pieza se le enseña a quien ve ALGUNO de sus apoyos, con sus citas. El `nivel` de la pieza es el del
menos cerrado. Así, lo que una fuente pública sustenta se ve igual llegara antes o después que la secreta, y quien solo conoce una de
dos fuentes que no se pueden comparar (la de la dirección y el diario de un personaje) la ve por la suya.

Lo que alguien decidió nombrando la pieza, o hereda de algo que alguien ocultó, manda sobre los apoyos mientras siga vigente (`libre`).
Una cita que alguien abrió no abre lo que se dice con ella: para eso hay que abrir la pieza.

Llevan `aportes` las equivalencias y las descripciones (`modelo.CON_APOYOS`).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable, Iterator, Mapping, Sequence

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo, comparar_restriccion
from s9k_contrato.publicacion import OrigenClasificacion

from . import modelo as M
from .contexto import ESCRITOR, Contexto
from .estado import Borrador, Registro
from .ocultacion import expreso, libre
from .resolucion import ANULADA, RETIRADA

#: De menos a más cerrado, también entre los que el contrato no compara: para elegir siempre el mismo.
_ORDEN = (N.general, N.campana, N.partida, N.referencia, N.grupo, N.personaje, N.director, N.secreto, N.futuro, N.usuario,
          N.pendiente_clasificacion, N.denegado)
_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)


# ----------------------------------------------------------------- lo que se guarda
def aporte(citas: Iterable[str], propio: N | None, entidades: Iterable[str]) -> str:
    return "|".join((" ".join(sorted(set(citas))), propio.value if propio else "", " ".join(sorted(set(entidades)))))


def partes(a: str) -> tuple[list[str], N | None, list[str]]:
    """(citas, lo que lo restringe a él, entidades)."""
    citas, propio, entidades = a.split("|")
    return citas.split(), N(propio) if propio else None, entidades.split()


def sumar(aportes: Iterable[str] | None, nuevos: Iterable[str]) -> list[str]:
    """Las mismas citas dicen lo mismo una sola vez, con todo lo que se haya propuesto restringirlas: en cualquier orden, igual."""
    res: dict[tuple[str, str], list[N]] = {}
    for a in (*(aportes or ()), *nuevos):
        citas, propio, entidades = partes(a)
        res.setdefault((" ".join(citas), " ".join(entidades)), []).extend([propio] if propio else [])
    return sorted(aporte(citas.split(), combinar_restrictivo(*ns) if ns else None, entidades.split()) for (citas, entidades), ns in res.items())


# ----------------------------------------------------------------- lo que se calcula
@dataclass(frozen=True)
class Apoyo:
    citas: tuple[str, ...]
    nivel: N
    origenes: tuple[str, ...]
    #: Quien dio la orden que lo trajo aquí no lo veía: no cuenta para el nivel de la pieza, que delataría que está.
    aparte: bool


def de_lectura(b: Borrador) -> Contexto:
    """Para calcular sin escribir."""
    return Contexto(b, _EPOCA)


def con_las_suyas(b: Borrador, r: Registro, aparte: bool = False) -> Iterator[tuple[Registro, bool]]:
    """La equivalencia y las que una fusión unió a ella, que conservan sus apoyos."""
    yield r, aparte
    if not r.get("entidades"):
        return
    for q in b.buscar(M.EQUIVALENCIA, "entidades", r["entidades"]):
        if q.get("absorbida_en") == r["id"] and q["estado"] != ANULADA and not q.get("union_retirada"):
            yield from con_las_suyas(b, q, aparte or bool(q.get("union_aparte")))


def _nivel_cita(e: Registro) -> N:
    return combinar_restrictivo(N(e["nivel"]), *map(N, e.get("niveles_origen") or [])) if expreso(e) else N(e["nivel"])


def apoyos_de(cx: Contexto, r: Registro, citas: Mapping[str, N] | None = None) -> list[Apoyo]:
    """Los que siguen en pie: con todas sus citas. `citas`: el nivel de algunas, si no es el de hoy."""
    b, res = cx.b, []
    encima = [*([N(r["nivel_propio"])] if r.get("nivel_propio") else []), *(cx.unidas(M.EQUIVALENCIA, r) if r.get("entidades") else [])]
    for q, aparte in con_las_suyas(b, r):
        suyos = encima
        if q is not r:
            suyos = [N(n) for n in (q.get("nivel_propio"), None if libre(q) else q["nivel"]) if n] + ([] if aparte else encima)
        dichas = [partes(a) for a in q.get("aportes") or []]
        sabidas = {e["id"] for e in cx.absorbidas(i for *_, entidades in dichas for i in entidades)}
        otras = [e for e in cx.fundidas(q) if e["id"] not in sabidas]      # de las que habla porque alguien lo decidió, no su fuente
        for ids, propio, entidades in dichas:
            es = [b.nodo(M.EVIDENCIA, i) for i in ids]
            if any(e is None or e["estado"] in (RETIRADA, ANULADA) for e in es):
                continue
            ns = [*((citas or {}).get(e["id"]) or _nivel_cita(e) for e in es if e), *([propio] if propio else [])] or [N.pendiente_clasificacion]
            ns += cx.que_cierran(combinar_restrictivo(*ns), [*cx.absorbidas(entidades), *otras]) + suyos
            res.append(Apoyo(tuple(ids), combinar_restrictivo(*ns), tuple(sorted({n.value for n in ns})), aparte))
    return res


def apoyos_en_texto(cx: Contexto, etiqueta: str, r: Registro) -> list[str]:
    """Uno por apoyo: «etiqueta id nivel origen1,origen2», para guardarlos. Llevan niveles que quizá no vea quien ordena."""
    return [f"{etiqueta} {r['id']} {a.nivel.value} {','.join(a.origenes)}" for a in apoyos_de(cx, r)]


def el_menos_cerrado(cx: Contexto, r: Registro, citas: Mapping[str, N] | None = None) -> Apoyo | None:
    return min((a for a in apoyos_de(cx, r, citas) if not a.aparte), key=lambda a: _ORDEN.index(a.nivel), default=None)


def asentar(cx: Contexto, etiqueta: str, ident: str, *, tambien_cerrar: bool = False) -> None:
    """Le pone el nivel que le dan sus apoyos. `tambien_cerrar`: al deshacer, o al cerrar aquello en lo que se apoya; que llegue una
    fuente más reservada no cierra nada."""
    r = cx.b.nodo(etiqueta, ident)
    if r is None or r["estado"] != "vigente" or not r.get("aportes") or not libre(r):
        return
    a = el_menos_cerrado(cx, r)
    if a is None or (not tambien_cerrar and comparar_restriccion(a.nivel, N(r["nivel"])) == "mayor"):
        return
    cambia = a.nivel.value != r["nivel"]
    r = cx.b.cambiar(etiqueta, ident, nivel=a.nivel.value, niveles_origen=list(a.origenes))
    if cambia:
        cx.registrar_nivel(r, OrigenClasificacion.fuente, ESCRITOR)


def sumar_a(cx: Contexto, etiqueta: str, ident: str, nuevos: Iterable[str]) -> None:
    """Le añade esos apoyos y le pone el nivel que le dan. Uno nuevo solo puede abrirla; pero si las mismas citas llegan ahora con algo que
    las restringe, el que ya estaba se cierra, y ella con él: igual que si hubiera llegado así la primera vez."""
    r = cx.b.nodo(etiqueta, ident)
    tenia, nuevos = r.get("aportes") or [], list(nuevos)                                               # type: ignore[union-attr]
    aportes = sumar(tenia, nuevos)
    citas = {*(r.get("evidencias") or []), *(i for a in nuevos for i in partes(a)[0])}                 # type: ignore[union-attr]
    if aportes != tenia:
        cx.b.cambiar(etiqueta, ident, aportes=aportes, evidencias=sorted(citas))
        asentar(cx, etiqueta, ident, tambien_cerrar=not set(tenia) <= set(aportes))


def la_que_se_ensena(rs: Iterable[Registro], cadena: Sequence[str], la_ve: Callable[[Registro], Registro | None]) -> Registro | None:
    """De las que ve alguien (`rs`), la que se le enseña. `la_ve`: con el nivel que tiene para él (`como_la_ve`), porque el otro lo puede
    poner una fuente que no ve. La que solo ve porque se la revelaron, como lo que solo se abre así."""
    rs = {r["id"]: r for r in rs}
    elegida = elegir_descripcion([la_ve(r) or {**r, "nivel": N.usuario.value} for r in rs.values()], cadena)
    return rs[elegida["id"]] if elegida is not None else None


def elegir_descripcion(registros: Iterable[Registro], cadena: Sequence[str] = (), *, la_mas_general: bool = False) -> Registro | None:
    """De las descripciones de una entidad, la que se enseña donde solo cabe una. `registros`: SOLO las que ve quien lee; así, que se
    elija una no dice que haya otras. Primero una sobre la que decidió una persona; después, la del ámbito más cercano y la más
    concreta (o `la_mas_general`: la ficha que se da al motor); y si aún son varias, por su texto: nunca por cuál llegó antes."""
    def orden(r: Registro) -> tuple:
        rango = _ORDEN.index(N(r["nivel"]))
        cerca = cadena.index(r["ambito_id"]) if r["ambito_id"] in cadena else -1
        return not expreso(r), -cerca, rango if la_mas_general else -rango, r["texto"], r["id"]
    return min(registros, key=orden, default=None)


def apoyos_vistos(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool]) -> list[Apoyo]:
    """Los que ve quien mira, con todas sus citas. `alcanza`: si ve una pieza de ese nivel. Si el nivel lo decidió alguien, hace falta
    además verla con ese."""
    decidida = not libre(r)
    if decidida and not alcanza(r):
        return []
    return [a for a in apoyos_de(de_lectura(b), r) if all(map(ve_cita, a.citas)) and (decidida or
            alcanza({**r, "nivel": a.nivel.value, "niveles_origen": list(a.origenes)}))]


def como_la_ve(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool]) -> Registro | None:
    """La pieza con el nivel que tiene para quien mira: el del menos cerrado de los apoyos que ve. El suyo puede venir de uno que no ve.
    None: no ve ninguno (se la revelaron)."""
    if not libre(r):
        return r
    a = min(apoyos_vistos(b, r, alcanza, ve_cita), key=lambda a: (_ORDEN.index(a.nivel), a.origenes), default=None)
    return {**r, "nivel": a.nivel.value, "niveles_origen": list(a.origenes)} if a is not None else None


def sostenida_para(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool]) -> bool:
    """¿Ve alguno?"""
    if not r.get("aportes"):
        citas = r.get("evidencias") or []
        return alcanza(r) and (not citas or any(map(ve_cita, citas)))
    return bool(apoyos_vistos(b, r, alcanza, ve_cita))
