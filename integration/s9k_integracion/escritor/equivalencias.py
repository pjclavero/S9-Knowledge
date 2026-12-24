"""Lo que una persona dice de la identidad de dos entidades (`fusionar`), y las equivalencias que quedan.

Fundir dos entidades se lo enseña a todo el que vea cualquiera de las dos. Si lo que las une no lo ve toda esa gente, por defecto no
se funden: queda una equivalencia, que solo ve quien la sostiene. Fundirlas entonces pide decir aparte que se revela la identidad
(`revela_identidad`), y consta en la corrección. Si no hay nada publicado que las una, lo que se sabe lo sabe quien da la orden, y
cuenta como cosa de quien dirige. Todo se decide solo con lo que ve quien ordena.
"""
from __future__ import annotations

from itertools import count
from typing import Iterable

from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, TipoElemento, comparar_restriccion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import OrigenClasificacion
from s9k_contrato.validacion import fusion_revela_equivalencia

from . import modelo as M
from .contexto import Contexto
from .estado import Registro
from .identidad import clave_par
from .niveles import aporte, apoyos_de, asentar, partes, sumar
from .ocultacion import libre
from .quien import quien_ordena
from .resolucion import ANULADA
from .revelaciones import hay_concesiones

#: Lo que alguien sabe sin que conste en ninguna fuente.
SIN_DOCUMENTAR = N.director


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
        b.cambiar(M.EQUIVALENCIA, ya["id"], estado="vigente", motivo_estado=None, aportes=sumar(ya.get("aportes"), [suyo]))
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
        llevar_apoyos(cx, otra["id"], quedan)                                                          # type: ignore[index]
        con_lo_decidido(cx, otra["id"], r)                                                             # type: ignore[index,arg-type]


def apartada_que_manda(cx: Contexto, r: Registro, ingesta: list[str]) -> Registro | None:
    """La que se quedó aparte al dar una orden quien no la veía, si alguien la había cerrado o retirado: lo que otra fuente diga de esa
    pareja va con ella. Si fuera a la que hoy está a la vista, la orden habría abierto lo que alguien cerró, y nadie se lo ha dicho."""
    b, suyas = cx.b, []
    for q in b.buscar(M.EQUIVALENCIA, "entidades", sorted({*r["entidades"], *ingesta})):
        if q.get("absorbida_en") == r["id"] and q["estado"] != ANULADA and not q.get("nota_de"):
            retirada = bool(q.get("union_retirada"))
            de_ella = sorted(ingesta) == q["entidades_ingesta"] or (q.get("union_aparte") and (
                sorted(ingesta) == q["entidades"] or q["entidades"] == r["entidades"]))
            if de_ella and (retirada or (q.get("union_aparte") and not libre(q))):
                suyas.append((not retirada, q["id"], q))
    return min(suyas, key=lambda x: x[:2])[2] if suyas else None


def cerradas_mientras(cx: Contexto, cambios: Iterable[tuple[str, str, dict]], desde: int) -> list[tuple[str, Registro]]:
    """Al deshacer una fusión: las equivalencias que vuelven y aquella con la que fueron una, si alguien la cerró o la retiró entretanto.
    Lo decidió sobre las dos, así que vale para las dos."""
    b, res = cx.b, []
    retiradas = {i for c in b.listar(M.CORRECCION) if c["op"] == "retractar" and c["estado"] == "vigente" and c["revision"] > desde
                 for i in c["objetivos"]}
    for etiqueta, ident, props in cambios:
        una = b.nodo(M.EQUIVALENCIA, props["absorbida_en"][1]) if etiqueta == M.EQUIVALENCIA and "absorbida_en" in props else None
        if una is not None and (una["id"] in retiradas or any(
                c["registro_id"] == una["id"] and c["revision"] > desde and c["origen"] == OrigenClasificacion.humano.value
                for c in b.buscar(M.CLASIFICACION, "elemento_clave", [una["elemento_clave"]]))):
            res.append((ident, una))
    return res


def con_lo_decidido(cx: Contexto, ident: str, de: Registro) -> None:
    """Lo que alguien cerró o retiró no se abre porque sus apoyos pasen a otra: la otra se queda igual de cerrada, y por lo mismo."""
    b, r = cx.b, cx.b.nodo(M.EQUIVALENCIA, ident)
    if de["estado"] == "retractada" and de.get("motivo_estado") == "correccion_humana" and r["estado"] == "vigente":       # type: ignore[index]
        b.cambiar(M.EQUIVALENCIA, ident, estado="retractada", motivo_estado="correccion_humana")
    if libre(de) or comparar_restriccion(N(de["nivel"]), N(r["nivel"])) == "menor":                    # type: ignore[index]
        return                                               # nadie lo decidió, o lo que decidió fue abrir aquella
    cx.restringir(M.EQUIVALENCIA, ident, [N(de["nivel"])], aunque_humano=True)
    cx.recordar_propio(M.EQUIVALENCIA, ident, de.get("nivel_propio"))
    b.cambiar(M.EQUIVALENCIA, ident, nivel_humano=True, en_bloque=None, **{
        k: sorted({*(r.get(k) or []), *(de.get(k) or [])}) or None for k in ("hereda_de", "cautela_de")})    # type: ignore[union-attr]


def llevar_apoyos(cx: Contexto, ident: str, aportes: list[str]) -> None:
    r = cx.b.nodo(M.EQUIVALENCIA, ident) or {}
    citas = {*(r.get("evidencias") or []), *(i for a in aportes for i in partes(a)[0])}
    cx.b.cambiar(M.EQUIVALENCIA, ident, aportes=sumar(r.get("aportes"), aportes), evidencias=sorted(citas))
    asentar(cx, M.EQUIVALENCIA, ident)


def recolocar(cx: Contexto, entidades: Iterable[str]) -> None:
    """Tras deshacer una fusión, cada apoyo va con la pareja de la que hablaba su fuente: el que llegó mientras eran una lo apuntó en la
    pareja de la que quedaba."""
    b = cx.b
    for r in b.buscar(M.EQUIVALENCIA, "entidades", sorted(set(entidades))):
        if not r.get("clave_par") or not r.get("aportes"):
            continue
        sitio: dict[tuple[str, ...], list[str]] = {}
        for a in r["aportes"]:
            par = tuple(sorted({cx.resolver(i) for i in partes(a)[2]}))
            sitio.setdefault(par if len(par) == 2 else tuple(r["entidades"]), []).append(a)
        fuera = {par: suyos for par, suyos in sitio.items() if list(par) != r["entidades"]}
        if not fuera:
            continue
        quedan = sitio.get(tuple(r["entidades"]), [])
        if not quedan and len(fuera) == 1:                   # toda ella es de la otra pareja
            par, = fuera
            if not b.buscar(M.EQUIVALENCIA, "clave_par", [clave := clave_par(*par, r["ambito_id"], r.get("nota_de"))]):
                b.cambiar(M.EQUIVALENCIA, r["id"], entidades=list(par), clave_par=clave, nivel_sin_fusion=None)
                asentar(cx, M.EQUIVALENCIA, r["id"], tambien_cerrar=True)
                continue
        b.cambiar(M.EQUIVALENCIA, r["id"], aportes=quedan, evidencias=sorted({i for a in quedan for i in partes(a)[0]}),
                  **({} if quedan else {"estado": ANULADA, "clave_par": None, "motivo_estado": "correccion_deshecha"}))
        asentar(cx, M.EQUIVALENCIA, r["id"], tambien_cerrar=True)
        for par, suyos in sorted(fuera.items()):
            clave = clave_par(*par, r["ambito_id"], r.get("nota_de"))
            ya = next(iter(b.buscar(M.EQUIVALENCIA, "clave_par", [clave])), None)
            if ya is not None:
                llevar_apoyos(cx, ya["id"], suyos)
                con_lo_decidido(cx, ya["id"], r)
                continue
            ident = derive_id("idn", cx.vault, clave, str(cx.revision + 1))
            cx.crear_elemento(M.EQUIVALENCIA, ident, ElementoRef(tipo=TipoElemento.equivalencia_identidad, id=ident), r["ambito_id"],
                              N(r["nivel"]), [N(r["nivel"])], entidades=list(par), entidades_ingesta=partes(suyos[0])[2], clave_par=clave,
                              nota_de=r.get("nota_de"), revision=cx.revision + 1, evidencias=sorted({i for a in suyos for i in partes(a)[0]}),
                              aportes=suyos, estado=r["estado"], motivo_estado=r.get("motivo_estado"), motivo_es=r.get("motivo_es"),
                              lote_id=r.get("lote_id"))
            asentar(cx, M.EQUIVALENCIA, ident, tambien_cerrar=True)
            con_lo_decidido(cx, ident, r)
