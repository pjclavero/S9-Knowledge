"""Lo que una persona dice de la identidad de dos entidades (`fusionar`), y las equivalencias que quedan.

Fundir dos entidades se lo enseña a todo el que vea cualquiera de las dos. Si lo que las une no lo ve toda esa gente, por defecto no
se funden: queda una equivalencia, que solo ve quien la sostiene. Fundirlas entonces pide decir aparte que se revela la identidad
(`revela_identidad`), y consta en la corrección. Si no hay nada publicado que las una, lo que se sabe lo sabe quien da la orden, y
cuenta como cosa de quien dirige. Todo se decide solo con lo que ve quien ordena.
"""
from __future__ import annotations

import json
from itertools import count
from typing import Any, Iterable, Iterator

from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, TipoElemento, comparar_restriccion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import OrigenClasificacion
from s9k_contrato.validacion import fusion_revela_equivalencia

from . import modelo as M
from .contexto import CIERRE_COPIADO, Contexto, NoAplicable, volcar
from .estado import Borrador, Registro
from .identidad import clave_par
from .niveles import aporte, apoyos_de, asentar, partes, sumar_a
from .ocultacion import libre
from .quien import quien_ordena
from .resolucion import ANULADA
from .revelaciones import Efecto, hay_concesiones

#: Lo que alguien sabe sin que conste en ninguna fuente.
SIN_DOCUMENTAR = N.director
#: Lo que cambia en una pieza al copiarle lo que se decidió sobre otra.
_DE_COPIA = ("estado", "motivo_estado", "nivel", "niveles_origen", "nivel_humano", "en_bloque", "nivel_propio", "nivel_abierto", "hereda_de",
             "cautela_de")


def expone(cx: Contexto, apoyo: list[N], piezas: Iterable[Registro]) -> bool:
    """¿Ve alguna de esas piezas (una entidad y sus nombres) alguien que no ve nada de lo que la une a la otra?"""
    if any(all(comparar_restriccion(a, n) in ("menor", "igual") for n in N) for a in apoyo):
        return False                                         # lo que las une lo ve todo el mundo
    piezas = [r for r in piezas if r["nivel"] != N.usuario.value]           # lo que anotó una persona ya solo lo ve ella
    niveles = [N(r["nivel"]) for r in piezas]
    return bool(niveles) and (N.pendiente_clasificacion in niveles or N.denegado in niveles or fusion_revela_equivalencia(apoyo, niveles)
                              or hay_concesiones(cx, [r["elemento_clave"] for r in piezas], quien_ordena(cx)))


def _que_ve(cx: Contexto, una: str, otra: str) -> list[Registro]:
    """Las equivalencias publicadas entre las dos que ve quien ordena."""
    return [r for r in cx.b.buscar(M.EQUIVALENCIA, "entidades", [una]) if otra in r["entidades"] and r["estado"] == "vigente"
            and quien_ordena(cx).ve(M.EQUIVALENCIA, r["id"])]


def revela(cx: Contexto, una: str, otra: str) -> bool:
    b, quien = cx.b, quien_ordena(cx)
    apoyos = [(r["ambito_id"], a.nivel) for r in _que_ve(cx, una, otra) for a in apoyos_de(cx, r)
              if all(quien.ve(M.EVIDENCIA, i) for i in a.citas)]
    for i in (una, otra):
        piezas: dict[str, list[Registro]] = {}
        for r in [b.nodo(M.ENTIDAD, i), *(n for n in b.buscar(M.NOMBRE, "titular_id", [i]) if n["estado"] == "vigente" and quien.ve(M.NOMBRE, n["id"]))]:
            piezas.setdefault(r["ambito_id"], []).append(r)                                            # type: ignore[index,arg-type]
        for ambito, suyas in piezas.items():                 # lo que dice una partida no lo ve quien ve la pieza desde otra
            if expone(cx, [n for a, n in apoyos if a in cx.cadena(ambito)] or [SIN_DOCUMENTAR], suyas):
                return True
    return False


def _de_persona(entidades: Iterable[str]) -> str:
    return aporte((), SIN_DOCUMENTAR, entidades)


def proponer(cx: Contexto, absorbida: str, superviviente: str, por: str) -> str:
    """Deja dicho que son la misma, sin fundirlas. Si ya lo dice una que ve quien ordena, no hace falta otra."""
    b, par = cx.b, sorted([absorbida, superviviente])
    if dichas := [r["id"] for r in _que_ve(cx, *par) if not r.get("nota_de")]:           # con el nivel que ya tiene: otra lo abriría
        return dichas[0]
    ambito = b.nodo(M.ENTIDAD, absorbida)["ambito_id"]                                                 # type: ignore[index]
    clave, suyo = clave_par(*par, ambito), _de_persona(par)
    # Sale de quien lo dice y de cuántas veces lo ha dicho, no de la orden: al consultarla y al darla tiene que ser la misma.
    ident = next(i for n in count() if b.nodo(M.EQUIVALENCIA, i := derive_id("idn", cx.vault, "persona", por, clave, str(n))) is None)
    ya = next(iter(b.buscar(M.EQUIVALENCIA, "clave_par", [clave])), None)
    if ya is not None and quien_ordena(cx).ve(M.EQUIVALENCIA, ya["id"]):         # la había retirado una persona, y ahora otra dice que sí
        cx.ya_no_es_copia(M.EQUIVALENCIA, ya)
        b.cambiar(M.EQUIVALENCIA, ya["id"], estado="vigente", motivo_estado=None)
        sumar_a(cx, M.EQUIVALENCIA, ya["id"], [suyo])
        asentar(cx, M.EQUIVALENCIA, ya["id"])
        return ya["id"]
    if ya is not None:                                       # no se le dice que está: la suya es otra, y quien veía aquella la sigue viendo
        b.cambiar(M.EQUIVALENCIA, ya["id"], estado="retractada", clave_par=None, motivo_estado="absorbida_por_una_orden", absorbida_en=ident,
                  union_revision=cx.revision + 1, union_aparte=True, union_retirada=ya["estado"] != "vigente" or None)
    cx.crear_elemento(M.EQUIVALENCIA, ident, ElementoRef(tipo=TipoElemento.equivalencia_identidad, id=ident), ambito, SIN_DOCUMENTAR,
                      [SIN_DOCUMENTAR], origen=OrigenClasificacion.humano, por=por, entidades=par, entidades_ingesta=par, clave_par=clave,
                      revision=cx.revision + 1, evidencias=[], aportes=[suyo], motivo_es="lo dice una persona")
    return ident


def quitar(cx: Contexto, ident: str) -> None:
    """Al deshacer: se va lo que dijo la persona. Lo que desde entonces dijo alguna fuente se queda; si vuelve la que se había apartado,
    con ella."""
    b, r = cx.b, cx.b.nodo(M.EQUIVALENCIA, ident)
    quedan = [a for a in r["aportes"] if a != _de_persona(r["entidades_ingesta"])]                     # type: ignore[index]
    otra = next((q for q in b.buscar(M.EQUIVALENCIA, "clave_par", [r["clave_par"]]) if q["id"] != ident), None)     # type: ignore[index]
    if quedan and otra is None:
        b.cambiar(M.EQUIVALENCIA, ident, aportes=quedan)
        asentar(cx, M.EQUIVALENCIA, ident, tambien_cerrar=True)
        return
    b.cambiar(M.EQUIVALENCIA, ident, estado=ANULADA, clave_par=None, motivo_estado="correccion_deshecha")
    if quedan:
        sumar_a(cx, M.EQUIVALENCIA, otra["id"], quedan)                                                          # type: ignore[index]
        con_lo_decidido(cx, otra["id"], r)                                                             # type: ignore[index,arg-type]


def _las_de_dentro(b: Borrador, r: Registro, aparte: bool = False,
                   retirada: Registro | None = None) -> Iterator[tuple[Registro, bool, Registro | None]]:
    """Todas las que acabaron siendo parte de ella, también a través de otras: si por el camino alguna se quedó aparte, y la primera de
    las que alguien había retirado."""
    for q in b.buscar(M.EQUIVALENCIA, "entidades", r["entidades"]):
        if q.get("absorbida_en") == r["id"] and q["estado"] != ANULADA:
            suya, de = aparte or bool(q.get("union_aparte")), retirada or (q if q.get("union_retirada") else None)
            yield q, suya, de
            yield from _las_de_dentro(b, q, suya, de)


def _camino(b: Borrador, i: str) -> list[str]:
    """La entidad y aquellas en las que se fue fundiendo, por orden."""
    res = [i]
    while (e := b.nodo(M.ENTIDAD, res[-1])) is not None and e["estado"] == "fusionada":
        res.append(e["fusionada_en"])
    return res


def _pasan_por(b: Borrador, ingesta: list[str], par: list[str]) -> bool:
    """¿Es esa pareja, o entidades que se fundieron en ella?"""
    una, otra = (_camino(b, i) for i in ingesta)
    return (par[0] in una and par[1] in otra) or (par[1] in una and par[0] in otra)


def apartada_que_manda(cx: Contexto, r: Registro, ingesta: list[str]) -> Registro | None:
    """La que se quedó aparte al dar una orden quien no la veía, si alguien la había cerrado o retirado: lo que otra fuente diga de esa
    pareja va con ella. Si fuera a la que hoy está a la vista, la orden habría abierto lo que alguien cerró, y nadie se lo ha dicho."""
    suyas = []
    for q, aparte, retirada in _las_de_dentro(cx.b, r):
        if q.get("nota_de") or not (sorted(ingesta) == q["entidades_ingesta"] or (aparte and _pasan_por(cx.b, ingesta, q["entidades"]))):
            continue
        if retirada is not None or (aparte and not libre(q)):
            manda = retirada or q
            suyas.append((retirada is None, manda["id"], manda))
    return min(suyas, key=lambda x: x[:2])[2] if suyas else None


def _con_quien_se_fundieron(b: Borrador, ids: Iterable[str]) -> set[str]:
    """Ellas y todas con las que alguna vez fueron una, aunque se deshiciera: deshacer una fusión deja siempre su bloqueo."""
    vistas: set[str] = set()
    faltan = set(ids)
    while faltan:
        vistas |= faltan
        faltan = {x for i in faltan for x in _camino(b, i)} | {
            x for r in b.buscar(M.BLOQUEO_FUSION, "entidades", sorted(faltan)) for x in r["entidades"]}
        faltan -= vistas
    return vistas


def las_que_pudieron_decirlo(b: Borrador, ids: Iterable[str]) -> list[Registro]:
    """Las equivalencias a las que pudo ir a parar lo que se dijera de esas entidades. Se piden de una vez para todo un lote."""
    ids = sorted(_con_quien_se_fundieron(b, ids))
    return list({q["id"]: q for campo in ("entidades_ingesta", "entidades") for q in b.buscar(M.EQUIVALENCIA, campo, ids)}.values())


def _aparte_de_todas(cx: Contexto, ambito_id: str, nota: list[str] | None, ingesta: Iterable[str], nivel: N,
                     ya: Registro | None) -> list[Registro]:
    """Las que ya hablaban de esa pareja, y alguien retiró o dejó más cerradas que `nivel`, pero hoy no se encuentran por su clave ni
    dentro de `ya`: las dos se fundieron en otra sin que lo supiera quien lo ordenó, y no todo se ha deshecho. Hablan de esa pareja si
    nacieron de ella o si tienen algún apoyo que la dice, que llegó cuando era otra. Lo cerrado al mismo nivel también manda: que hoy lo
    que se dice no lo vea nadie más no quita que mañana se abra su cita."""
    b, par = cx.b, sorted(ingesta)
    dentro = {ya["id"], *(q["id"] for q, *_ in _las_de_dentro(b, ya))} if ya is not None else set()
    suyas = [q for q in las_que_pudieron_decirlo(b, par)
             if (q["entidades_ingesta"] == par or any(partes(a)[2] == par for a in q.get("aportes") or []))
             and (q["ambito_id"], q.get("nota_de")) == (ambito_id, nota) and q["id"] not in dentro
             and q["estado"] != ANULADA and not q.get("dicha_siendo_una")
             and (retirada(q) or (not libre(q) and comparar_restriccion(N(q["nivel"]), nivel) != "menor"))]
    return sorted(suyas, key=lambda q: (not retirada(q), q["id"]))


def la_que_manda(cx: Contexto, ambito_id: str, nota: list[str] | None, ingesta: Iterable[str], nivel: N,
                 ya: Registro | None) -> Registro | None:
    """ÚNICO punto que dice qué decidió alguien, y sigue valiendo, sobre lo que una fuente diga de esa pareja en ese ámbito. `ingesta`:
    las entidades de las que habla la fuente; `nivel`: el que tendría lo que dice; `ya`: la que hoy ocupa su lugar, si la hay, y cuya
    propia decisión mira quien llama. Lo que se diga va con la que se devuelve: cerrada, suma ahí su apoyo; `retirada`, espera."""
    ingesta = list(ingesta)
    if ya is not None and nota is None and (dentro := apartada_que_manda(cx, ya, ingesta)) is not None:
        return dentro
    return next(iter(_aparte_de_todas(cx, ambito_id, nota, ingesta, nivel, ya)), None)


def _retiradas(cx: Contexto, desde: int = -1) -> set[str]:
    """Lo que nombran las órdenes de retirar que siguen valiendo, dadas después de esa revisión."""
    return {i for c in cx.b.listar(M.CORRECCION) if c["op"] == "retractar" and c["estado"] == "vigente" and c["revision"] > desde
            for i in c["objetivos"]}


def cerradas_mientras(cx: Contexto, cambios: Iterable[tuple[str, str, dict]], desde: int) -> list[tuple[str, Registro]]:
    """Al deshacer una fusión: las equivalencias que vuelven y aquella con la que fueron una, si alguien la cerró o la retiró entretanto.
    Lo decidió sobre las dos, así que vale para las dos."""
    b, res = cx.b, []
    retiradas = _retiradas(cx, desde)
    for etiqueta, ident, props in cambios:
        una = b.nodo(M.EQUIVALENCIA, props["absorbida_en"][1]) if etiqueta == M.EQUIVALENCIA and "absorbida_en" in props else None
        if una is not None and (una["id"] in retiradas or (una.get("copia_revision") or 0) > desde or any(
                c["registro_id"] == una["id"] and c["revision"] > desde and c["origen"] == OrigenClasificacion.humano.value
                for c in b.buscar(M.CLASIFICACION, "elemento_clave", [una["elemento_clave"]]))):
            res.append((ident, una))
    return res


def con_lo_decidido(cx: Contexto, ident: str, de: Registro) -> None:
    """Lo que alguien cerró o retiró no se abre porque sus apoyos pasen a otra: la otra se queda igual de cerrada, y por lo mismo."""
    b, r = cx.b, cx.b.nodo(M.EQUIVALENCIA, ident)
    retira = _retirada_por_alguien(de) and r["estado"] == "vigente"                                    # type: ignore[index]
    # Si no, nadie decidió su nivel, o lo que decidió fue abrir aquella.
    cierra = not libre(de) and comparar_restriccion(N(de["nivel"]), N(r["nivel"])) != "menor"          # type: ignore[index]
    if not retira and not cierra:
        return
    _anotar_copia(cx, r, de)                                                                           # type: ignore[arg-type]
    if retira:
        b.cambiar(M.EQUIVALENCIA, ident, estado="retractada", motivo_estado="correccion_humana")
    if not cierra:
        return
    cx.restringir(M.EQUIVALENCIA, ident, [N(de["nivel"])], aunque_humano=True)
    cx.recordar_propio(M.EQUIVALENCIA, ident, de.get("nivel_propio"))
    b.cambiar(M.EQUIVALENCIA, ident, nivel_humano=True, en_bloque=None, nivel_abierto=None, **{      # es un cierre: no abre nada
        k: sorted({*(r.get(k) or []), *(de.get(k) or [])}) or None for k in ("hereda_de", "cautela_de")})    # type: ignore[union-attr]


def _retirada_por_alguien(r: Registro) -> bool:
    return r["estado"] == "retractada" and r.get("motivo_estado") == "correccion_humana"


def retirada(r: Registro) -> bool:
    """¿La retiró alguien? También si después acabó dentro de una fusión, que cambia el motivo que consta."""
    return bool(r.get("union_retirada")) or _retirada_por_alguien(r)


def _anotar_copia(cx: Contexto, r: Registro, de: Registro) -> None:
    """Ninguna orden nombró esta pieza: queda dicho de cuál le viene y cómo estaba, para poder recuperarla, y un aviso para quien la ve."""
    b = cx.b
    b.cambiar(M.EQUIVALENCIA, r["id"], copia_de=sorted({*(r.get("copia_de") or []), *(de.get("copia_de") or [de["id"]])}),
              copia_revision=cx.revision + 1, antes_de_copiar=r.get("antes_de_copiar") or volcar({k: r.get(k) for k in _DE_COPIA}))
    aviso = M.huella("aviso", CIERRE_COPIADO, r["id"], str(cx.revision + 1))
    if b.nodo(M.AVISO, aviso) is None:
        b.crear(M.AVISO, aviso, clase=CIERRE_COPIADO, estado="pendiente", elemento_clave=r["elemento_clave"], registro_id=r["id"],
                ambito_id=r["ambito_id"], ambito_fuente=r["ambito_id"], nivel_publicado=de["nivel"], nivel_fuente=de["nivel"],
                evidencias=[], afectados=[f"{M.EQUIVALENCIA} {r['id']}"], registrado_en=cx.instante)


def sin_lo_de_las_vacias(cx: Contexto, cambios: Iterable[Any]) -> list[Any]:
    """Una equivalencia cuyos apoyos se fueron a otras no vuelve porque se deshaga la orden que la retiró: no diría nada."""
    res = []
    for etiqueta, ident, props in cambios:
        if etiqueta == M.EQUIVALENCIA and _vacia(cx.b.nodo(etiqueta, ident)):                          # type: ignore[arg-type]
            props = {k: v for k, v in props.items() if k not in ("estado", "motivo_estado")}
        if props:
            res.append([etiqueta, ident, props])
    return res


def _vacia(r: Registro) -> bool:
    return r["estado"] == ANULADA and r.get("motivo_estado") == "correccion_deshecha"


def tras_deshacer(cx: Contexto, previa: Registro, pedidas: list[str], por: str) -> Efecto:
    """Lo que una orden cerró o retiró pudo copiarse a otras al deshacer una fusión. Deshacerla no las abre: dice cuáles siguen así, de
    las que ve quien la da, y recupera las que pida (`copias`), si ya no las cierra nada. También dice de cuáles de las que nombró se
    han ido los apoyos: están en esas copias."""
    b, quien = cx.b, quien_ordena(cx)
    cambios = json.loads(previa["cambios"])["cambios"] if previa["op"] in ("cambiar_visibilidad", "retractar") else []
    suyas = {i for e, i, props in cambios if e == M.EQUIVALENCIA and {"estado", "nivel", "nivel_humano"} & set(props)}
    copias = {q["id"]: q for q in (b.listar(M.EQUIVALENCIA) if suyas else ())
              if suyas & set(q.get("copia_de") or []) and q["estado"] != ANULADA and quien.ve(M.EQUIVALENCIA, q["id"])}
    recuperadas = []
    for i in dict.fromkeys(pedidas):
        if i not in copias:
            raise NoAplicable("CORRECCION_NO_APLICABLE", "no es una de las que siguen cerradas o retiradas por esa orden", i)
        if not copias[i].get("clave_par"):
            raise NoAplicable("CORRECCION_NO_APLICABLE", "hoy es parte de otra por una fusión: deshazla antes", i)
        if any(_decidida(cx, o) for x in copias[i]["copia_de"]
               if (o := b.nodo(M.EQUIVALENCIA, x)) is not None):
            continue                                         # la cierra, además, otra decisión
        r = b.cambiar(M.EQUIVALENCIA, i, **json.loads(copias[i]["antes_de_copiar"]))
        if libre(r):
            asentar(cx, M.EQUIVALENCIA, i, tambien_cerrar=True)
        else:
            b.cambiar(M.EQUIVALENCIA, i, nivel=cx.reabrir(M.EQUIVALENCIA, r, N(r["nivel"])).value)
        cx.anotar_restauracion(M.EQUIVALENCIA, i, por)
        cx.ya_no_es_copia(M.EQUIVALENCIA, r)
        recuperadas.append(i)
    return Efecto(copias_cerradas=sorted(set(copias) - set(recuperadas)), recuperadas=recuperadas,
                  ya_no_estan=sorted(i for i in suyas if _vacia(b.nodo(M.EQUIVALENCIA, i)) and quien.ve(M.EQUIVALENCIA, i)))      # type: ignore[arg-type]


def _decidida(cx: Contexto, r: Registro) -> bool:
    """¿Sigue alguien cerrándola o retirándola? Si se quedó vacía, en su estado ya no se nota."""
    return _retirada_por_alguien(r) or not libre(r) or (_vacia(r) and r["id"] in _retiradas(cx))


# ----------------------------------------------------------------- lo que se dice de dos que ya son una
def guardar_siendo_una(cx: Contexto, op_id: str, ambito_id: str, suyo: str, nota: list[str] | None, nivel: N, origenes: Iterable[N],
                       **props: Any) -> None:
    """Una fuente dice que son la misma cuando ya están fundidas. No hay nada que enseñar, pero se guarda: si se deshace la fusión tiene
    que quedar como si lo hubiera dicho antes (`vuelven`)."""
    b, (citas, _, de) = cx.b, partes(suyo)
    una, otra = (_camino(b, i) for i in de)
    for r in b.buscar(M.EQUIVALENCIA, "entidades", sorted({*una, *otra})):
        if (r["ambito_id"], r.get("nota_de")) == (ambito_id, nota) and r["estado"] != ANULADA and (
                r.get("dicha_siendo_una") and r["entidades_ingesta"] == de or any(partes(a)[::2] == (citas, de) for a in r.get("aportes") or [])):
            sumar_a(cx, M.EQUIVALENCIA, r["id"], [suyo])
            return
    junta = next(i for i in una if i in otra)                # las dos que se fundieron: al deshacerlo se busca por ellas
    par = sorted(c[max(c.index(junta) - 1, 0)] for c in (una, otra))
    ident = op_id if b.nodo(M.EQUIVALENCIA, op_id) is None else derive_id("idn", cx.vault, clave_par(*par, ambito_id, nota), *de)
    cx.crear_elemento(M.EQUIVALENCIA, ident, ElementoRef(tipo=TipoElemento.equivalencia_identidad, id=ident), ambito_id, nivel, origenes,
                      estado="retractada", motivo_estado="dicha_siendo_una", dicha_siendo_una=True, entidades=par, entidades_ingesta=de,
                      aportes=[suyo], evidencias=citas, nota_de=nota, revision=cx.revision + 1, **props)


def vuelven(cx: Contexto, entidades: Iterable[str]) -> None:
    """Al deshacer una fusión: lo que se dijo mientras eran una pasa a decirse de las dos, donde habría ido si hubiera llegado antes."""
    b = cx.b
    for m in b.buscar(M.EQUIVALENCIA, "entidades", sorted(set(entidades))):
        par = sorted({cx.resolver(i) for i in m["entidades_ingesta"]})
        if not m.get("dicha_siendo_una") or m["estado"] == ANULADA or len(par) < 2:
            continue
        clave = clave_par(*par, m["ambito_id"], m.get("nota_de"))
        ya = next(iter(b.buscar(M.EQUIVALENCIA, "clave_par", [clave])), None)
        manda = la_que_manda(cx, m["ambito_id"], m.get("nota_de"), m["entidades_ingesta"], N(m["nivel"]), ya)
        if ya is None and manda is None:
            b.cambiar(M.EQUIVALENCIA, m["id"], estado="vigente", motivo_estado=None, dicha_siendo_una=None, entidades=par, clave_par=clave)
            asentar(cx, M.EQUIVALENCIA, m["id"], tambien_cerrar=True)
            continue
        b.cambiar(M.EQUIVALENCIA, m["id"], estado=ANULADA, motivo_estado="correccion_deshecha", dicha_siendo_una=None)
        ya = manda or ya
        if not retirada(ya):                                                                           # type: ignore[arg-type]
            sumar_a(cx, M.EQUIVALENCIA, ya["id"], m["aportes"])
        else:                                                # alguien la retiró: espera a que se deshaga, como lo que llega después
            docs = {e["document_id"] for i in m["evidencias"] if (e := b.nodo(M.EVIDENCIA, i)) is not None}
            b.cambiar(M.EQUIVALENCIA, ya["id"], en_espera=sorted({*(ya.get("en_espera") or []), *docs}))


def _manda_en_otra(cx: Contexto, r: Registro, a: str, ya: Registro | None) -> Registro | None:
    """De un apoyo que sale de `r`: la que manda sobre lo que dice, si no es ella misma."""
    de = r["ambito_id"], r.get("nota_de"), partes(a)[2], N(r["nivel"]), ya
    return next((q for q in (la_que_manda(cx, *de), *_aparte_de_todas(cx, *de)) if q is not None and q["id"] != r["id"]), None)


def recolocar(cx: Contexto, entidades: Iterable[str]) -> None:
    """Tras deshacer una fusión, cada apoyo va con la pareja de la que hablaba su fuente: el que llegó mientras eran una lo apuntó en la
    pareja de la que quedaba."""
    b = cx.b
    for r in b.buscar(M.EQUIVALENCIA, "entidades", sorted(set(entidades))):
        if not r.get("clave_par") or not r.get("aportes"):
            continue
        # Si no se deshizo en orden, puede haber recuperado la pareja y no la clave, o al revés.
        propia = clave_par(*r["entidades"], r["ambito_id"], r.get("nota_de"))
        if r["clave_par"] != propia and not b.buscar(M.EQUIVALENCIA, "clave_par", [propia]):
            r = b.cambiar(M.EQUIVALENCIA, r["id"], clave_par=propia)
        mia = tuple(r["entidades"]) if r["clave_par"] == propia else None
        sitio: dict[tuple[str, ...], list[str]] = {}
        for a in r["aportes"]:
            par = tuple(sorted({cx.resolver(i) for i in partes(a)[2]}))
            sitio.setdefault(par if len(par) == 2 else tuple(r["entidades"]), []).append(a)
        fuera = {par: suyos for par, suyos in sitio.items() if par != mia}
        if not fuera:
            continue
        quedan = sitio.get(mia, []) if mia is not None else []
        if not quedan and len(fuera) == 1:                   # toda ella es de la otra pareja
            par, = fuera
            if not b.buscar(M.EQUIVALENCIA, "clave_par", [clave := clave_par(*par, r["ambito_id"], r.get("nota_de"))]) and not any(
                    _manda_en_otra(cx, r, a, None) for a in r["aportes"]):
                b.cambiar(M.EQUIVALENCIA, r["id"], entidades=list(par), clave_par=clave, nivel_sin_fusion=None)
                asentar(cx, M.EQUIVALENCIA, r["id"], tambien_cerrar=True)
                continue
        b.cambiar(M.EQUIVALENCIA, r["id"], aportes=quedan, evidencias=sorted({i for a in quedan for i in partes(a)[0]}),
                  **({} if quedan else {"estado": ANULADA, "clave_par": None, "motivo_estado": "correccion_deshecha"}))
        asentar(cx, M.EQUIVALENCIA, r["id"], tambien_cerrar=True)
        for par, suyos in sorted(fuera.items()):
            clave = clave_par(*par, r["ambito_id"], r.get("nota_de"))
            ya = next(iter(b.buscar(M.EQUIVALENCIA, "clave_par", [clave])), None)
            for a, manda in [(a, q) for a in suyos if (q := _manda_en_otra(cx, r, a, ya)) is not None]:
                sumar_a(cx, M.EQUIVALENCIA, manda["id"], [a])
                con_lo_decidido(cx, manda["id"], r)
                suyos = [x for x in suyos if x != a]
            if not suyos:
                continue
            if ya is not None:
                sumar_a(cx, M.EQUIVALENCIA, ya["id"], suyos)
                con_lo_decidido(cx, ya["id"], r)
                continue
            ident = derive_id("idn", cx.vault, clave, str(cx.revision + 1))
            cx.crear_elemento(M.EQUIVALENCIA, ident, ElementoRef(tipo=TipoElemento.equivalencia_identidad, id=ident), r["ambito_id"],
                              N(r["nivel"]), [N(r["nivel"])], entidades=list(par), entidades_ingesta=partes(suyos[0])[2], clave_par=clave,
                              nota_de=r.get("nota_de"), revision=cx.revision + 1, evidencias=sorted({i for a in suyos for i in partes(a)[0]}),
                              aportes=suyos, estado="vigente" if _retirada_por_alguien(r) else r["estado"],
                              motivo_estado=None if _retirada_por_alguien(r) else r.get("motivo_estado"), motivo_es=r.get("motivo_es"),
                              lote_id=r.get("lote_id"))
            asentar(cx, M.EQUIVALENCIA, ident, tambien_cerrar=True)
            con_lo_decidido(cx, ident, r)
