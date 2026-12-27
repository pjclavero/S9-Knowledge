"""El nivel de lo que se sostiene en varias fuentes, calculado de sus apoyos y no del orden en que llegaron.

Cada fuente que dice algo deja un APOYO en la pieza (`aportes`): las citas en que lo dice, que valen juntas; lo que el motor propuso
restringirlo; y las entidades de las que hablaba. Un apoyo tiene el nivel más cerrado de todo eso (y de las entidades absorbidas por
las que haya que pasar), y la pieza se le enseña a quien ve ALGUNO de sus apoyos, con sus citas. El `nivel` de la pieza es el del
menos cerrado. Así, lo que una fuente pública sustenta se ve igual llegara antes o después que la secreta, y quien solo conoce una de
dos fuentes que no se pueden comparar (la de la dirección y el diario de un personaje) la ve por la suya.

Lo que alguien decidió nombrando la pieza, o hereda de algo que alguien ocultó, manda sobre los apoyos mientras siga vigente (`libre`).
Una cita que alguien abrió no abre lo que se dice con ella: para eso hay que abrir la pieza.

Llevan `aportes` las equivalencias, las descripciones, los acontecimientos y cada `APOYO` de una afirmación (`modelo.CON_APOYOS`):
así, si pasa a otra al fundir o al deshacer, van con él.

Una afirmación tiene además las palabras de cada fuente (`APOYO.contenido`; dicen lo mismo, pero no igual). A cada lector se le dan las de
un apoyo que ve (`lectura.texto_para`); si se la revelaron y no ve ninguno con sus citas, las que se guardaron al revelarla
(`CONCESION.palabras`). Nunca las de la pieza, que son las del menos cerrado: pueden ser de una fuente que nadie le abrió. Si alguien la
editó, lo que cambió va en cada apoyo: las palabras que puso, solo en los que veía (`editado`), que se enseñan antes que los demás
(`correcciones._editar_afirmacion`).

Abrir una pieza a propósito, decidiendo su nivel o revelándola, abre lo que sostenía entonces su nivel, y nada más cerrado que eso: ni lo que
ya decía de ella una fuente más reservada, ni lo que queda si la otra se retira. Por eso se guarda el nivel que le daban sus fuentes en ese
momento: en la pieza (`nivel_abierto`) y en la concesión (`niveles`). Solo el del menos cerrado de los que constan. Si eran dos que no
se comparan (`grupo` y `director`), los dos: decir que abre hasta «sin clasificar» lo abriría todo. De una fuente sin clasificar no hay nivel que
guardar: si no consta el de ninguna, se guardan sus citas, por su id, y abre esas; lo que llegue después sin clasificar, no.

Qué apoyos ve cada lector, y con ellos qué citas, qué palabras y qué documentos, lo dice SOLO `apoyos_vistos`: lo usan las lecturas, la
regla, quien da órdenes, el alcance y los avisos. De lo que aún no lleva `aportes` (eventos) cuenta cada cita por sí sola; en cuanto los
lleve, vale para ello lo mismo sin tocar nada más. Los nombres los llevan, para saber qué citas suyas ve cada uno, pero su nivel no sale aún
de ellos. Un papel en un acontecimiento y una contradicción los dice una fuente AL afirmar algo: los conoce quien ve lo que ella dice de esas
afirmaciones (`lo_dicho`), y que vea sus citas no basta.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
from typing import Any, Callable, Container, Iterable, Iterator, Mapping, Sequence

from pydantic import ValidationError

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo, comparar_restriccion
from s9k_contrato.conocimiento import Claim
from s9k_contrato.publicacion import OrigenClasificacion

from . import modelo as M
from .contexto import ESCRITOR, Contexto, claves_de, dicho_por_su_fuente, los_que_cierran, mas_permisivo, sin_los_de_dentro, volcar
from .estado import Borrador, Registro
from .fundidas import cierres
from .ocultacion import expreso, libre
from .resolucion import ANULADA, RETIRADA

#: De menos a más cerrado, también entre los que el contrato no compara: para elegir siempre el mismo.
_ORDEN = (N.general, N.campana, N.partida, N.referencia, N.grupo, N.personaje, N.director, N.secreto, N.futuro, N.usuario,
          N.pendiente_clasificacion, N.denegado)
_DE_NIVEL = frozenset(n.value for n in N)
#: En la copia de un registro con que se pregunta si alguien alcanza uno de sus apoyos: los niveles de los que sale el de ese apoyo, para que
#: una concesión solo lo abra si no es más cerrado que lo que abrió (`abre`). Vacío: ninguna lo abre.
DE_UN_APOYO = "nivel_del_apoyo"
_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)


#: De una afirmación, lo que puede cambiar una persona.
EDITABLES = frozenset({"subject_id", "predicate", "predicate_original", "object_entity_id", "object_value", "symmetric",
                       "polarity", "modality", "attribution", "valid_time", "vigencia", "qualifiers"})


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
    #: De una afirmación, el `APOYO` que lo lleva.
    registro: str | None = None
    #: De las que hablaba su fuente. Con las citas, dice cuál es.
    entidades: tuple[str, ...] = ()
    #: Lo que tiene que haber abierto quien lo abra (`abre`): sus niveles y, si es la fuente la que está sin clasificar, sus citas.
    que_abrir: tuple[str, ...] = ()


def de_lectura(b: Borrador) -> Contexto:
    """Para calcular sin escribir."""
    return Contexto(b, _EPOCA)


def con_las_suyas(b: Borrador, r: Registro, camino: tuple[Registro, ...] = ()) -> Iterator[tuple[Registro, tuple[Registro, ...]]]:
    """La equivalencia y las que una fusión unió a ella, que conservan sus apoyos; de cada una, por cuáles llegó (la última, ella)."""
    yield r, camino
    if not r.get("entidades"):
        return
    for q in b.buscar(M.EQUIVALENCIA, "entidades", r["entidades"]):
        if q.get("absorbida_en") == r["id"] and q["estado"] != ANULADA and not q.get("union_retirada"):
            yield from con_las_suyas(b, q, (*camino, q))


def _aparte(camino: Iterable[Registro]) -> bool:
    return any(q.get("union_aparte") for q in camino)


def _por_el_camino(cx: Contexto, camino: tuple[Registro, ...]) -> list[N]:
    """Lo que cierra un apoyo por las equivalencias por las que pasó: lo que alguien decidió sobre una vale para todo lo que ya tenía dentro,
    aunque después acabe en otra. Lo demás que la restringe, para lo que se le unió sin quedar aparte."""
    res = [n for q in camino if not libre(q) for n in los_que_cierran(q)]
    for n, q in enumerate(camino):
        if not _aparte(camino[n + 1:]):
            res += [*([N(q["nivel_propio"])] if q.get("nivel_propio") else []), *cx.unidas(M.EQUIVALENCIA, q)]
    return res


def _nivel_cita(e: Registro) -> N:
    return combinar_restrictivo(N(e["nivel"]), *map(N, e.get("niveles_origen") or [])) if expreso(e) else N(e["nivel"])


def _de_la_cita(e: Registro) -> list[N]:
    """Los niveles que la cierran: uno o, si son varios que no se comparan, esos."""
    n = _nivel_cita(e)
    return [n] if n != N.pendiente_clasificacion else los_que_cierran(
        {"nivel": n.value, "niveles_origen": [*(e.get("niveles_origen") or []), *([e["nivel"]] if expreso(e) else [])]})


def _que_abre_la_cita(e: Registro, de: list[N]) -> list[N]:
    """De los niveles que la cierran, los que tiene que haber abierto quien abra lo que se dice con ella. De una nota personal que alguien deja
    ver, la nota: el nivel que le pusieron no se compara con el suyo, pero no la cierra más, y a quien no lo alcance ya no se le da la cita."""
    return [N.usuario] if expreso(e) and N.usuario in de else de


def nivel_por(b: Borrador, r: Registro, e: Registro, citas: Mapping[str, N] | None = None) -> N:
    """El que le da esa cita a una pieza que lleva sus apoyos: el de lo que dice de ella, que puede ser más cerrado que la cita (lo propuso el
    motor, o lo dice junto con otra). `citas`: el de algunas, si no es el de hoy. Si no consta para qué se citó, el suyo."""
    def suyo(i: str) -> N:
        return (citas or {}).get(i) or N(b.nodo(M.EVIDENCIA, i)["nivel"])                             # type: ignore[index]
    dicen = [combinar_restrictivo(*map(suyo, ids), *([propio] if propio else []))
             for ids, propio, _ in map(partes, r.get("aportes") or []) if e["id"] in ids]
    return mas_permisivo(dicen) if dicen else (citas or {}).get(e["id"]) or N(e["nivel"])


def es_afirmacion(r: Registro) -> bool:
    return "sujeto_id" in r


def sus_apoyos(b: Borrador, r: Registro) -> list[Registro]:
    """Los `APOYO` de una afirmación o, si está unida a otra, los que trajo ella."""
    return b.buscar(M.APOYO, "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id", [r["id"]])


def se_apoya(b: Borrador, r: Registro) -> bool:
    return bool(sus_apoyos(b, r) if es_afirmacion(r) else r.get("aportes"))


def lo_que_la_dice(b: Borrador, r: Registro) -> list[tuple[tuple[str, ...], N | None]]:
    """Con qué citas la dice cada fuente, y qué la restringe a ella además de sus citas; siga en pie o no. Sin lo que se quedó aparte. De lo que
    no lleva apoyos, cada una de sus citas."""
    if es_afirmacion(r):
        def aparte(i: str) -> bool:
            while (q := b.nodo(M.AFIRMACION, i)) is not None and q["id"] != r["id"] and q["estado"] == "unida":
                if q.get("union_aparte"):
                    return True
                i = q["unida_a"]
            return False
        aportes = [x for a in sus_apoyos(b, r) if not aparte(a["afirmacion_origen_id"])
                   for x in a.get("aportes") or [aporte(a["evidencias_conjuntas"], None, ())]]
    elif r.get("aportes") or r.get("entidades"):
        aportes = [x for q, camino in con_las_suyas(b, r) if not _aparte(camino) for x in q.get("aportes") or []]
    else:
        return [((i,), None) for i in r.get("evidencias") or []]
    return [(tuple(ids), propio) for ids, propio, _ in map(partes, aportes)]


def _como_llego(e: Registro | None) -> N | None:
    """El nivel que dio su fuente a esa cita, y el de su región. None: no se sabe cuál es."""
    if e is None:
        return None
    suyo = dicho_por_su_fuente(e)
    return combinar_restrictivo(suyo, N(e["nivel_propio"])) if suyo and e.get("nivel_propio") and not e["nivel_humano"] else suyo


def nivel_de_origen(b: Borrador, r: Registro, dichas: Iterable[tuple[tuple[str, ...], N | None]] | None = None) -> N | None:
    """El que le dio la fuente que menos la cierra: el de sus citas al llegar y lo que propuso el motor, sin nada de lo que decidió una persona
    de ella, de sus citas ni de su documento. None: no consta (la puso una persona, o falta algún dato). `dichas`: si solo cuentan esas fuentes
    (`lo_que_la_dice`)."""
    motor = r.get("propio_de_su_fuente")
    if motor is None and not r["nivel_humano"] and not se_apoya(b, r):
        motor = r.get("nivel_propio")
    niveles = []
    for ids, propio in lo_que_la_dice(b, r) if dichas is None else dichas:
        de = [_como_llego(b.nodo(M.EVIDENCIA, i)) for i in ids]
        if None in de:
            return None
        if de:                                               # sin citas: lo puso una persona
            niveles.append(combinar_restrictivo(*de, *([propio] if propio else []), *([N(motor)] if motor else [])))      # type: ignore[arg-type]
    return min(niveles, key=_ORDEN.index, default=None)


def cierra_lo_de_su_fuente(b: Borrador, r: Registro, nivel: N, dichas: list[tuple[tuple[str, ...], N | None]] | None = None) -> bool:
    """¿Es cerrarla ponerle ese nivel, nombrándola? No, si es menos de lo que dijo la fuente que menos la cierra, ni si se le devuelve justo
    ese. Si no consta cuál era, solo se sabe que no lo es si es menos que todos los que constan. `dichas`: si solo cuentan esas fuentes."""
    dichas = lo_que_la_dice(b, r) if dichas is None else dichas
    if (fuente := nivel_de_origen(b, r, dichas)) is not None:
        como = comparar_restriccion(nivel, fuente)
        return como != "menor" and not (como == "igual" and nivel.value != r["nivel"])
    citas = [e for ids, _ in dichas for i in ids if (e := b.nodo(M.EVIDENCIA, i)) is not None]
    constan = {n for x in citas or [r] for n in x.get("niveles_origen") or [x["nivel"]]}
    return not all(comparar_restriccion(nivel, N(n)) == "menor" for n in constan)


def sin_lo_que_cerraron(fuente: N | None, hoy: N) -> N:
    """El nivel de su fuente, si consta y el de hoy es más cerrado (o no se comparan): lo que se guarda como suyo no puede ser lo que cerró
    una persona, que puede dejar de valer."""
    return fuente if fuente is not None and comparar_restriccion(fuente, hoy) != "mayor" else hoy


def _niveles_de(cx: Contexto, dicha: str, encima: list[N], otras: list[Registro], citas: Mapping[str, N] | None,
                caidos: bool) -> tuple[list[N], tuple[str, ...]] | None:
    """Todo lo que cierra ese apoyo, y lo que hay que abrir para abrirlo (`Apoyo.que_abrir`). None: le falta alguna cita."""
    ids, propio, entidades = partes(dicha)
    es = [cx.b.nodo(M.EVIDENCIA, i) for i in ids]
    if any(e is None or (e["estado"] in (RETIRADA, ANULADA) and not caidos) for e in es):
        return None
    sin = N.pendiente_clasificacion
    suyos = {e["id"]: [(citas or {})[e["id"]]] if e["id"] in (citas or {}) else _de_la_cita(e) for e in es if e}
    ns = [*(n for de in suyos.values() for n in de), *([propio] if propio else [])] or [sin]
    demas = cx.que_cierran(combinar_restrictivo(*ns), [*cx.absorbidas(entidades), *otras]) + encima
    # Sin clasificar una cita, o lo que se dice con ellas («!»): se abren esas, por su id. Si es por otra cosa, no lo abre nada.
    por_su_id = {i for i, de in suyos.items() if sin in de} | {f"{i}!" for i in suyos if propio == sin}
    abrir = [*(n for e in es if e for n in _que_abre_la_cita(e, suyos[e["id"]])), *([propio] if propio else []), *demas]
    que_abrir = {n.value for n in abrir if n != sin} | por_su_id | ({sin.value} if sin in demas or (sin in ns and not por_su_id) else set())
    return ns + demas, tuple(sorted(que_abrir))


def cierran_las_unidas(unidas: Iterable[Registro]) -> list[N]:
    """Lo que cierra a un hecho por los que pasaron a ser parte de él."""
    return [n for q in unidas for n in (*([N(q["nivel_propio"])] if q.get("nivel_propio") else []), *(() if libre(q) else los_que_cierran(q)))]


def _de_afirmacion(cx: Contexto, r: Registro, citas: Mapping[str, N] | None, caidos: bool) -> list[Apoyo]:
    """Los suyos y los de las que se le unieron. Lo que alguien decidió sobre una de esas, o lo que la restringía a ella, la cierra a ella
    entera, como siempre; lo que solo restringe a una fuente se queda en su apoyo."""
    b, grupos, res = cx.b, {}, []
    for a in sus_apoyos(b, r):
        grupos.setdefault(r["id"] if r["estado"] == "unida" else a["afirmacion_origen_id"], []).append(a)
    caminos: dict[str, list[Registro]] = {}                  # de dónde vino -> las uniones por las que pasó
    for origen in grupos:
        q, caminos[origen] = b.nodo(M.AFIRMACION, origen), []
        while q is not None and q["id"] != r["id"] and q["estado"] == "unida":
            caminos[origen].append(q)
            q = b.nodo(M.AFIRMACION, q["unida_a"])

    def aparte(camino: list[Registro]) -> bool:
        return any(q.get("union_aparte") for q in camino)

    unidas = {q["id"]: q for camino in caminos.values() for q in camino}

    def juntas(i: str) -> set[str]:
        """Ella y aquellas de las que ha pasado a ser parte sin quedar aparte."""
        res = {i}
        while (q := unidas.get(i)) is not None and not q.get("union_aparte"):
            i = q["unida_a"]
            res.add(i)
        return res
    for origen, suyos in sorted(grupos.items()):
        camino = caminos[origen]
        # Lo que cierra a las de su camino y a las que se le unieron por él; de la que queda, si no está aparte, lo suyo.
        con = juntas(origen)
        de_su_camino = cierran_las_unidas([*camino, *(q for i, q in unidas.items() if q not in camino and con & juntas(i))])
        de_su_camino += [N(r["nivel_propio"])] if r.get("nivel_propio") and not aparte(camino) else []
        # Lo que publicó otra versión no dice qué restringe a cada cita: lo que consta de la pieza.
        dichas = [(x, a["id"]) for a in suyos for x in a.get("aportes") or [aporte(a["evidencias_conjuntas"], N(r["nivel"]), ())]]
        sabidas = {e["id"] for e in cx.absorbidas(i for x, _ in dichas for i in partes(x)[2])}
        otras, desde = [], -1
        for q in [*camino, r]:                               # de lo que se fundió con cada una; de la que queda, solo desde que se unieron
            otras += [e for e in cx.fundidas(q, desde) if e["id"] not in sabidas]
            desde = q.get("union_revision") or desde
        for dicha, registro in dichas:
            if (cierran := _niveles_de(cx, dicha, de_su_camino, otras, citas, caidos)) is not None:
                ns, que_abrir = cierran
                res.append(Apoyo(tuple(partes(dicha)[0]), combinar_restrictivo(*ns), tuple(sorted({n.value for n in ns})), aparte(camino), registro,
                                 tuple(partes(dicha)[2]), que_abrir))
    return res


def apoyos_de(cx: Contexto, r: Registro, citas: Mapping[str, N] | None = None, *, caidos: bool = False) -> list[Apoyo]:
    """Los que siguen en pie: con todas sus citas. `citas`: el nivel de algunas, si no es el de hoy. `caidos`: también los que han perdido
    alguna. Para saber cuáles ve alguien, `apoyos_vistos`."""
    if es_afirmacion(r):
        return _de_afirmacion(cx, r, citas, caidos)
    b, res = cx.b, []
    encima = [*([N(r["nivel_propio"])] if r.get("nivel_propio") else []), *(cx.unidas(M.EQUIVALENCIA, r) if r.get("entidades") else [])]
    for q, camino in con_las_suyas(b, r):
        aparte = _aparte(camino)
        suyos = _por_el_camino(cx, camino) + ([] if aparte else encima)
        dichas = [partes(a) for a in q.get("aportes") or []]
        sabidas = {e["id"] for e in cx.absorbidas(i for *_, entidades in dichas for i in entidades)}
        otras = [e for e in cx.fundidas(q) if e["id"] not in sabidas]      # de las que habla porque alguien lo decidió, no su fuente
        for a in q.get("aportes") or []:
            if (cierran := _niveles_de(cx, a, suyos, otras, citas, caidos)) is not None:
                ns, que_abrir = cierran
                res.append(Apoyo(tuple(partes(a)[0]), combinar_restrictivo(*ns), tuple(sorted({n.value for n in ns})), aparte,
                                 entidades=tuple(partes(a)[2]), que_abrir=que_abrir))
    return res


def se_dice_con(cx: Contexto, r: Registro) -> list[tuple[tuple[str, ...], N | None]]:
    """Con qué citas se dice hoy, y con qué nivel cada vez: puede ser más cerrado que la cita. None: el de la cita."""
    if se_apoya(cx.b, r):
        return [(a.citas, a.nivel) for a in apoyos_de(cx, r) if not a.aparte]
    return [((i,), None) for i in r.get("evidencias") or []]


def como_lo_dijeron(cx: Contexto, r: Registro) -> dict[str, N]:
    """Cita -> lo menos cerrado que se dice con ella, sin lo que una persona cerró después, de la pieza o de la cita: eso puede dejar de valer."""
    citas = {i: e for ids, _ in se_dice_con(cx, r) for i in ids if (e := cx.b.nodo(M.EVIDENCIA, i)) is not None}
    llego = {i: sin_lo_que_cerraron(_como_llego(e), N(e["nivel"])) for i, e in citas.items()}
    if not se_apoya(cx.b, r):
        return llego
    dichas = [(a.citas, a.nivel) for a in apoyos_de(cx, _sin_lo_decidido(r), llego) if not a.aparte]
    return {i: mas_permisivo(n for ids, n in dichas if i in ids) for i in llego if any(i in ids for ids, _ in dichas)}


def apoyos_en_texto(cx: Contexto, etiqueta: str, r: Registro) -> list[str]:
    """Uno por apoyo: «etiqueta id nivel origen1,origen2», para guardarlos. Llevan niveles que quizá no vea quien ordena."""
    return [f"{etiqueta} {r['id']} {a.nivel.value} {','.join(a.origenes)}" for a in apoyos_de(cx, r)]


def el_menos_cerrado(cx: Contexto, r: Registro, citas: Mapping[str, N] | None = None, de: Iterable[Apoyo] | None = None) -> Apoyo | None:
    """De los suyos o, con `de`, de esos."""
    suyos = [a for a in (apoyos_de(cx, r, citas) if de is None else de) if not a.aparte]
    # De los que cierran varios niveles que no se comparan, uno que no abra más que otro: ni «grupo y secreto» si está «grupo y director».
    return min((a for a in suyos if a.nivel != N.pendiente_clasificacion or not any(
        abre(a.que_abrir, o.que_abrir) and not abre(o.que_abrir, a.que_abrir) for o in suyos)), key=_de_menos_a_mas, default=None)


def _de_menos_a_mas(a: Apoyo) -> tuple:
    return _ORDEN.index(a.nivel), a.origenes


# ----------------------------------------------------------------- lo que se abre a propósito
def _cuales(niveles: str | Iterable[str] | None) -> tuple[list[N], set[str]]:
    """ÚNICO sitio que lee varios niveles, y las citas sin clasificar que se abren por su id. Se guardan y se pasan como un texto, separados por
    comas («director,grupo»; uno solo, tal cual)."""
    todos = [x for x in (niveles.split(",") if isinstance(niveles, str) else niveles or ()) if x]
    return [N(x) for x in todos if x in _DE_NIVEL], {x for x in todos if x not in _DE_NIVEL}


def abre(hasta: str | None, origenes: str | Iterable[str]) -> bool:
    """¿Abre lo que cierran todos esos niveles quien abrió la pieza cuando sus fuentes le daban los de `hasta`? Cada uno tiene que ser igual o
    menos cerrado que alguno; y las citas sin clasificar, de las que se abrieron. Si no consta, no; y «sin clasificar» o denegado no dicen hasta
    dónde: por encima no hay nada."""
    (topes, abiertas), (suyos, citas) = _cuales(hasta), _cuales(origenes)
    if not (suyos or citas) or {N.pendiente_clasificacion, N.denegado} & set(topes):
        return False
    return citas <= abiertas and all(any(comparar_restriccion(n, tope) in ("menor", "igual") for tope in topes) for n in suyos)


def la_abrieron(r: Registro) -> bool:
    """¿Le puso alguien un nivel menos cerrado que el que le daban sus fuentes? También si no constaba, y lo que abrió fueron sus citas."""
    hasta, nivel = r.get("nivel_abierto"), r["nivel"]
    if _cuales(hasta)[1]:
        return nivel not in (N.pendiente_clasificacion.value, N.denegado.value)
    return nivel != hasta and abre(hasta, [nivel])


def _sin_lo_decidido(r: Registro) -> Registro:
    """Si alguien decidió su nivel, ella sin esa decisión: los niveles de sus apoyos son los que les dan sus fuentes."""
    return r if libre(r) else {**r, "nivel_propio": None}


def nivel_de_sus_fuentes(b: Borrador, r: Registro) -> N | None:
    """El que le dan, decida lo que decida alguien: el del menos cerrado de sus apoyos. None: no queda ninguno en pie."""
    if not se_apoya(b, r):
        return N(r["nivel"])
    menos = el_menos_cerrado(de_lectura(b), _sin_lo_decidido(r))
    return menos.nivel if menos is not None else None


def hasta_donde_abre(b: Borrador, r: Registro, vistas: Container[tuple[str | None, tuple[str, ...]]] | None = None) -> str | None:
    """El `hasta` de quien abre hoy la pieza (`abre`): los niveles que cierran al menos cerrado de los apoyos en que constan. Solo si no constan
    en ninguno, las citas de los que están sin clasificar.
    `vistas`: solo cuentan esos (registro y citas), los que ve quien da la orden. None: no ve ninguno, o no queda ninguno en pie, y no se abre
    nada."""
    if not se_apoya(b, r):
        return r["nivel"]
    cx = de_lectura(b)
    suyos = [a for a in apoyos_de(cx, _sin_lo_decidido(r)) if not a.aparte and (vistas is None or (a.registro, a.citas) in vistas)]
    constan = [a for a in suyos if not (de := _cuales(a.que_abrir))[1] and not {N.pendiente_clasificacion, N.denegado} & set(de[0])]
    menos = el_menos_cerrado(cx, r, de=constan or suyos)
    if menos is None:
        return None
    topes, citas = _cuales(menos.que_abrir)
    if not constan:
        citas = citas.union(*(_cuales(a.que_abrir)[1] for a in suyos))
    return ",".join([*sin_los_de_dentro(topes), *sorted(citas)])


def los_que_abre(b: Borrador, r: Registro, hasta: str | None) -> list[Apoyo]:
    return [a for a in apoyos_de(de_lectura(b), _sin_lo_decidido(r)) if not a.aparte and abre(hasta, a.que_abrir)]


def con_su_id(contenido: str, ident: str) -> str:
    return volcar({**json.loads(contenido), "claim_id": ident})


def a_su_manera(suyo: str, hecho: Mapping[str, Any], ambito_id: str, nota: list[str] | None) -> str:
    """Lo que dice `hecho` (los campos de una afirmación, o los que cambian), con las palabras de una fuente (`suyo`): solo toma de él lo que
    hace que sea ese hecho y no otro. Que la expresión original pasara a ser la de otra fuente, o la de quien la edita sin haber visto esta,
    sería atribuirle lo que no dijo."""
    propio = json.loads(suyo)

    def clave(campos: Mapping[str, Any]) -> str:
        return claves_de(Claim.model_validate({**propio, **campos}), ambito_id, nota)[0]
    cambia = {k: v for k, v in hecho.items() if k in EDITABLES and v != propio.get(k)}
    es = clave(cambia)
    for k in sorted(cambia):
        sin = {x: v for x, v in cambia.items() if x != k}
        try:
            cambia = sin if clave(sin) == es else cambia
        except ValidationError:                          # sin ese campo no diría nada: el objeto y el valor cambian a la vez
            continue
    return volcar(Claim.model_validate({**propio, **cambia}))


def palabras(b: Borrador, r: Registro, apoyos: Iterable[Apoyo], *, de_la_pieza: bool = False) -> str | None:
    """El contenido de la afirmación con las palabras del menos cerrado de esos apoyos: nunca por cuál llegó antes. Si alguien editó las de
    alguno, primero esas; en las que se guardan en la pieza (`de_la_pieza`), solo entre los de su nivel, que las puede leer cualquiera que
    la vea. None, si no hay ninguno: las de la pieza pueden ser de otra fuente, y quien llama decide qué hace."""
    suyas = []
    for a in apoyos:
        if a.registro:
            s, nivel = b.nodo(M.APOYO, a.registro), _ORDEN.index(a.nivel)
            sin_editar = not s.get("editado")                                                          # type: ignore[union-attr]
            suyas.append(((nivel, sin_editar) if de_la_pieza else (sin_editar, nivel), con_su_id(s["contenido"], r["id"])))   # type: ignore[index]
    return min(suyas)[1] if suyas else None


def poner_palabras(cx: Contexto, ident: str, suyos: Iterable[Apoyo] | None = None) -> Registro:
    """Las que se guardan en la afirmación. Si no le queda ningún apoyo, las que tenía."""
    r = cx.b.nodo(M.AFIRMACION, ident)
    suyos = [a for a in apoyos_de(cx, r) if not a.aparte] if suyos is None else suyos                  # type: ignore[arg-type]
    contenido = palabras(cx.b, r, suyos, de_la_pieza=True)                                             # type: ignore[arg-type]
    if contenido is None:
        return r                                                                                       # type: ignore[return-value]
    return cx.b.cambiar(M.AFIRMACION, ident, contenido=contenido, predicado_es=json.loads(contenido)["predicate"]["label_es"])


def asentar(cx: Contexto, etiqueta: str, ident: str, *, tambien_cerrar: bool = False) -> None:
    """Le pone el nivel que le dan sus apoyos. `tambien_cerrar`: al deshacer, o al cerrar aquello en lo que se apoya; que llegue una
    fuente más reservada no cierra nada."""
    r = cx.b.nodo(etiqueta, ident)
    if r is None or r["estado"] not in (("vigente", "reemplazada", "unida") if etiqueta == M.AFIRMACION else ("vigente",)):
        return
    suyos = [a for a in apoyos_de(cx, r) if not a.aparte]
    if etiqueta == M.AFIRMACION and r["estado"] != "unida":  # con qué palabras se dice, también si su nivel lo decidió alguien
        r = poner_palabras(cx, ident, suyos)
    a = el_menos_cerrado(cx, r, de=suyos)
    if not libre(r) or a is None or (not tambien_cerrar and comparar_restriccion(a.nivel, N(r["nivel"])) == "mayor"):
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


def su_acontecimiento(b: Borrador, r: Registro) -> Registro | None:
    """De un lugar o una fecha (`detalle_de`), el acontecimiento, si es del mismo ámbito: lo que alguien decida sobre él, o le revele a
    alguien, vale también para ellos (`apoyos_vistos`, `lectura.abierta_por`). Lo que decide otra partida sobre el suyo, no."""
    base = b.nodo(M.EVENTO, r["detalle_de"]) if r.get("detalle_de") else None
    return base if base is not None and base["ambito_id"] == r["ambito_id"] else None


def cerrado_siendo_una(b: Borrador, r: Registro) -> list[tuple[Registro, N]]:
    """De un acontecimiento, su lugar o su fecha: lo que alguien cerró nombrando a otro con el que era uno (`fundidas`), con la pieza a la que
    cierra: ella o, de un lugar o una fecha, su acontecimiento."""
    if "ingesta" not in r:
        return []
    return [(x, c.nivel) for x in (r, su_acontecimiento(b, r)) if x is not None for c in cierres(b, x) if c.nivel is not None]


def con_lo_cerrado(b: Borrador, r: Registro | None) -> Registro | None:
    """La pieza con el nivel que le queda al contar eso. Si no se puede comparar con el suyo, el que puso quien la cerró."""
    niveles = [n for _, n in cerrado_siendo_una(b, r)] if r is not None else []
    if not niveles:
        return r
    juntos = combinar_restrictivo(N(r["nivel"]), *niveles)                                             # type: ignore[index]
    n = juntos if juntos != N.pendiente_clasificacion else combinar_restrictivo(*niveles)
    return r if n.value == r["nivel"] else {**r, "nivel": n.value, "niveles_origen": [n.value]}         # type: ignore[index,dict-item]


def _con_lo_decidido(base: Registro, a: Apoyo, abierto: bool) -> Apoyo:
    """Ese apoyo de un lugar o de una fecha con el nivel que alguien le puso a su acontecimiento: el que abrió, o si no el más cerrado."""
    n = N(base["nivel"]) if abierto else combinar_restrictivo(N(base["nivel"]), a.nivel)
    return a if n in (a.nivel, N.pendiente_clasificacion) else replace(a, nivel=n, origenes=(n.value,))


def como_el_que_lo_absorbio(b: Borrador, r: Registro) -> list[Registro]:
    """De una afirmación unida, ella con cada nivel que alguien le puso a aquella de la que hoy es parte: dicen lo mismo, y lo que cierra a una
    cierra a la otra. Si se quedó aparte, no: quien lo decidió no sabía que estaba."""
    res, q = [], r
    while q["estado"] == "unida" and not q.get("union_aparte"):
        q = b.nodo(M.AFIRMACION, q["unida_a"])                                                        # type: ignore[assignment]
        res += [{**r, "nivel": q["nivel_propio"], "niveles_origen": [q["nivel_propio"]]}] if q.get("nivel_propio") else []
        res += [{**r, "nivel": q["nivel"], "niveles_origen": q.get("niveles_origen")}] if not libre(q) else []
    return res


def apoyos_vistos(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool],
                  citas: Mapping[str, N] | None = None, *, caidos: bool = False) -> list[Apoyo]:
    """ÚNICO punto que dice por qué apoyos conoce una pieza quien mira: los que alcanza él, con todas sus citas, y los que alguien abrió a
    propósito con ella. `alcanza`: si ve una pieza de ese nivel. Si el nivel lo decidió alguien hace falta verla con ese, pero que lo
    decidiera no enseña lo que dice de ella una fuente más cerrada que lo que abrió. `citas` y `caidos`, como en `apoyos_de`."""
    if not se_apoya(b, r):                                   # no consta qué restringe a cada cita: cada una, por sí sola
        return [Apoyo((i,), N.pendiente_clasificacion, (), False) for i in r.get("evidencias") or [] if ve_cita(i)]
    if (not libre(r) and not alcanza(r)) or not all(map(alcanza, como_el_que_lo_absorbio(b, r))):
        return []
    if not all(alcanza({**x, "nivel": n.value, "niveles_origen": [n.value]}) for x, n in cerrado_siendo_una(b, r)):
        return []
    base = su_acontecimiento(b, r)
    if base is not None and libre(base):                     # no se ha decidido nada: el lugar o la fecha, por sus fuentes
        base = None
    if base is not None and not alcanza(base):
        return []

    def lo_abre(a: Apoyo) -> bool:
        return base is not None and libre(r) and expreso(base) and not a.aparte and abre(base.get("nivel_abierto"), a.que_abrir)

    def llega(a: Apoyo) -> bool:
        return lo_abre(a) or (expreso(r) and not a.aparte and abre(r.get("nivel_abierto"), a.que_abrir)) or alcanza({
            **r, "nivel": a.nivel.value, "niveles_origen": list(a.origenes), DE_UN_APOYO: "" if a.aparte else ",".join(a.que_abrir)})
    todos = apoyos_de(de_lectura(b), _sin_lo_decidido(r), citas, caidos=caidos)
    es = [e for i in sorted({i for a in todos for i in a.citas}) if (e := b.nodo(M.EVIDENCIA, i)) is not None]
    b.precargar(M.FRAGMENTO, {e["chunk_id"] for e in es})    # de una vez: hacen falta para ver cada cita (`citas`)
    b.precargar(M.DOCUMENTO, {e["document_id"] for e in es})
    vistos = [a for a in todos if all(map(ve_cita, a.citas)) and llega(a)]
    return vistos if base is None or not libre(r) else [_con_lo_decidido(base, a, lo_abre(a)) for a in vistos]


def los_que_lee(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool]) -> list[Apoyo]:
    """Aquellos con cuyas palabras se le dice: los que ve con sus citas, aunque alguna se haya retirado. Lo que alcanza sin ver la cita no
    cuenta (se le reveló): se le dice con lo que se le contó (`lectura.palabras_reveladas`), porque si no notaría que alguien cambia unas
    palabras de una fuente que no ve."""
    return apoyos_vistos(b, r, alcanza, ve_cita) or apoyos_vistos(b, r, alcanza, ve_cita, caidos=True)


def rango(nivel: str) -> int:
    """De menos a más cerrado, también entre los que el contrato no compara. De varios, el del más cerrado."""
    niveles, citas = _cuales(nivel)
    return max(map(_ORDEN.index, [*niveles, *([N.pendiente_clasificacion] if citas else [])]))


def es_dicho(r: Registro) -> bool:
    """¿Es algo que dice una fuente al afirmar otra cosa? Un papel en un acontecimiento o una contradicción."""
    return "rol_codigo" in r or "afirmaciones" in r


def dicho(aportes: Iterable[str], palabras: str | None) -> str:
    """Una fuente en `dicho_por`: lo que sostiene cada afirmación suya, en el orden de las del registro, y con qué palabras lo dice."""
    return ";".join(aportes) + "\n" + (palabras or "")


def citas_de_lo_dicho(x: str) -> set[str]:
    return {i for a in x.split("\n", 1)[0].split(";") for i in partes(a)[0]}


def lo_dicho(r: Registro, vistos: Sequence[Iterable[Apoyo]]) -> tuple[list[str], str | None]:
    """De un papel o una contradicción, las citas y las palabras de las fuentes por las que lo conoce quien mira. `vistos`: de cada afirmación
    de las que habla, los apoyos que ve. Hacen falta los de ESA fuente en todas: que alcance la cita no basta, porque lo que dice con ella puede
    ser secreto. Sin ninguna, no lo conoce."""
    suyos = [{(a.citas, a.entidades) for a in de} for de in vistos]
    citas, palabras_ = set(), []
    for x in r.get("dicho_por") or []:
        aportes, texto = x.split("\n", 1)
        de = [partes(a) for a in aportes.split(";")]
        if len(de) == len(suyos) and all((tuple(c), tuple(entidades)) in ve for (c, _, entidades), ve in zip(de, suyos)):
            citas |= citas_de_lo_dicho(x)
            palabras_.append(texto)
    return sorted(citas), min(palabras_, default="") or None


def como_la_ve(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool]) -> Registro | None:
    """La pieza con el nivel que tiene para quien mira: el del menos cerrado de los apoyos que ve. El suyo puede venir de uno que no ve.
    None: no ve ninguno (se la revelaron)."""
    return con_lo_cerrado(b, con_el_nivel_de(r, apoyos_vistos(b, r, alcanza, ve_cita)))


def con_el_nivel_de(r: Registro, vistos: Iterable[Apoyo]) -> Registro | None:
    if not libre(r):
        return r
    a = min(vistos, key=_de_menos_a_mas, default=None)
    return {**r, "nivel": a.nivel.value, "niveles_origen": list(a.origenes)} if a is not None else None


def sostenida_para(b: Borrador, r: Registro, alcanza: Callable[[Registro], bool], ve_cita: Callable[[str], bool]) -> bool:
    """¿Ve alguno? Que alguien la abriera no basta: sin ninguna cita a la vista solo se le enseña a quien se la revelaron, sea la pieza que sea
    (la regla del contrato para los hechos, `mostrar_afirmacion`). Quien la abre lo sabe antes (`alcance.abiertas_sin_cita`)."""
    if not se_apoya(b, r):
        citas = r.get("evidencias") or []
        return alcanza(r) and (not citas or any(map(ve_cita, citas)))
    return bool(apoyos_vistos(b, r, alcanza, ve_cita))
