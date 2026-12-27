"""Qué haría una corrección, sin escribirla: para que la web compruebe antes que quien la da ve todo lo afectado, y le enseñe
cómo quedaría. Vale para cualquier operación, también `deshacer`.

`planificar_correccion` es la ÚNICA que da los pasos: con ella se aplica una corrección y con ella se consulta, así que las dos
cosas no pueden discrepar. Aquí solo se lee el plan que deja. Al deshacer se suma lo que la corrección registró al aplicarse,
de modo que si no se puede también se sabe de qué trataba. Todo vale para la `revision` que se declara.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterable, Iterator

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, TipoElemento, comparar_restriccion
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.publicacion import Concesion, Correction, CorrectionOp, TipoBeneficiario
from s9k_contrato.web import ContextoLector, decidir_visibilidad

from . import fundidas, modelo as M, visto
from .apoyos import apoyado_en
from .citas import cerrado_por_alguien, encima_de, sin_abrir
from .contexto import ETIQUETA_DE, POR_DECIDIR, Contexto, NoAplicable, ref_de
from .correcciones import NO_APLICABLE, POR_PREFIJO, aplicar_correccion
from .estado import Borrador, Registro
from .lectura import (
    DE_SUS_CITAS,
    abierta_por,
    efectivas,
    esta_retirada,
    estado_de,
    la_abre,
    la_cerro_alguien,
    registros_del_elemento,
    solo_por_revelado,
    ver_afirmacion,
    visible,
)
from .niveles import Apoyo, abre, apoyos_de, con_el_nivel_de, con_las_suyas, de_lectura, partes, su_acontecimiento, sus_apoyos
from .ocultacion import expreso, libre
from .reclasificacion import reproyectar
from .quien import DE_CONTROL, DE_OTRAS, QuienOrdena, avisar_de_lo_que_no_ve, puede_nombrarse, quien_ordena
from .revelaciones import Efecto, que_constan, quien_lo_recibe

CLAVE_DUPLICADA = "CLAVE_DUPLICADA"
#: En `siguen_revelados`, en lugar del id de una persona: a alguna (no se dice si a más) se le reveló de forma directa, y no a un personaje.
DE_FORMA_DIRECTA = "de_forma_directa"
#: Y en lugar del de un personaje o un grupo, también una sola vez: se le reveló a alguno.
A_ALGUIEN = "a_alguien"
_DE_CONTROL = DE_CONTROL                                    # la web aún lo importa con este nombre: pasará a `quien.DE_CONTROL`
_DE_LEER = frozenset(ETIQUETA_DE.values())
Clave = tuple[str, str]                                      # (etiqueta, id)
_PUBLICADO = ("vigente", "reemplazada")
#: Historial y contabilidad del escritor: no se lee nada de ahí. De una revelación hablan sus concesiones.
_INTERNAS = frozenset({M.BOVEDA, M.CLASIFICACION, M.CORRECCION, M.MIGRACION, M.RECIBO, M.LOTE, M.TEXTO, M.REVELACION})
#: Además de a quién pertenece (`visto.DE_QUIEN`), qué otros elementos cambian con él para quien los lee.
_ADEMAS = {M.APOYO: (("evidencia_id", M.EVIDENCIA),), M.PARTICIPACION: (("afirmacion_id", M.AFIRMACION), ("entidad_id", M.ENTIDAD))}
#: Al cambiar estos, los elementos de los que hablan dicen otra cosa; los demás solo son contabilidad de esos elementos.
_SE_LEEN = frozenset({M.APOYO, M.PARTICIPACION, M.CONTRADICCION})
_ESPERAN = {M.FRAGMENTO: "elementos", M.EVIDENCIA: "evidencias"}


@dataclass(frozen=True)
class ElementoAfectado:
    etiqueta: str
    id: str
    ambitos: tuple[str, ...]
    #: Los que tiene hoy y los que tendría, sin orden: hay que verlos todos. Vacío: no se puede comprobar, luego no se ve.
    niveles: tuple[str, ...]
    #: `aparece`, `desaparece`, `abre`, `cierra` (cambia de nivel, o de concesiones), `cambia` (con el mismo nivel dice otra cosa
    #: o tiene otras citas) o `igual` (nada que se lea). None: la orden no se puede dar, y no hay un después.
    cambio: str | None = None
    #: Un fragmento o una cita que quedaría esperando decisión, y si es por esta orden. Si no se puede dar, como está hoy.
    por_decidir: bool = False
    pasa_a_esperar: bool = False
    #: El registro como está y como quedaría. None: no existe o, en `despues`, no se puede dar la orden.
    antes: Registro | None = field(default=None, compare=False, repr=False)
    despues: Registro | None = field(default=None, compare=False, repr=False)
    #: El nivel que se le puede enseñar a quien ordena (`QuienOrdena.nivel_visto`), que es el que llevan `niveles` y `cambio`. El de
    #: `antes` y `despues` puede venir de un apoyo que no ve: en lo que se sostiene en sus apoyos, no es para enseñarlo.
    nivel_visto_antes: str | None = None
    nivel_visto_despues: str | None = None

    @property
    def nivel_antes(self) -> str | None:
        return (self.antes or {}).get("nivel")

    @property
    def nivel_despues(self) -> str | None:
        return (self.despues or {}).get("nivel")

    @property
    def estado_antes(self) -> str | None:
        return (self.antes or {}).get("estado")

    @property
    def estado_despues(self) -> str | None:
        return (self.despues or {}).get("estado")


@dataclass(frozen=True)
class Alcance:
    #: La corrección consultada; con `alcance_de_deshacer`, la que se desharía.
    correction_id: str
    revision: int
    elementos: list[ElementoAfectado]
    #: Si hoy no se puede dar: el código y el motivo del rechazo, y las correcciones que habría que deshacer antes.
    codigo: str | None = None
    mensaje_es: str | None = None
    deshacer_antes: list[str] = field(default_factory=list)
    #: Lo que otra persona (o la misma) había decidido y la orden cambia, como en `ReciboCorreccion`. Con `lectores`, todo lo de
    #: aquí es solo lo que ve quien ordena; `antes`, `despues` y `registros` son los registros enteros, no para enseñarlos.
    decisiones_sustituidas: list[str] = field(default_factory=list)
    #: Como en `ReciboCorreccion`. Si hay `equivalencias`, no se fundiría: habría que confirmar aparte que se revela la identidad.
    equivalencias: list[str] = field(default_factory=list)
    identidad_revelada: bool = False
    #: De lo que ve quien ordena, lo que nadie vería hasta que alguien lo clasifique o deshaga la orden.
    sin_clasificar: list[str] = field(default_factory=list)
    #: Como en `ReciboCorreccion`: lo que se abre y, aun así, no se verá.
    abiertas_sin_cita: dict[str, list[str]] = field(default_factory=dict)
    #: Como en `ReciboCorreccion`: de lo que se abre y está denegado por otra cosa, las órdenes que habría que deshacer.
    denegado_por: dict[str, list[str]] = field(default_factory=dict)
    #: Como en `ReciboCorreccion`: de lo que se cierra o pierde una fuente («etiqueta id»), a quién se le reveló y lo sigue leyendo por eso.
    siguen_revelados: dict[str, list[str]] = field(default_factory=dict)
    #: Como en `ReciboCorreccion`: las citas que se revelan aunque alguien cerró su documento, y lo que por la orden deja de leer alguien a
    #: quien se le había revelado.
    revelada_aunque_cerrado: dict[str, list[str]] = field(default_factory=dict)
    dejan_de_leer: dict[str, list[str]] = field(default_factory=dict)
    con_todo_lo_suyo: list[str] = field(default_factory=list)
    #: Como en `ReciboCorreccion`: las citas que se abren o se revelan y no se leerán, porque lo que tienen encima está sin clasificar o denegado.
    siguen_sin_verse: dict[str, list[str]] = field(default_factory=dict)
    #: Como en `ReciboCorreccion`: las otras entidades que hoy son una con la que se nombra, o que se quedaron cerradas por ella, y qué les pasa.
    vale_tambien: dict[str, str] = field(default_factory=dict)
    #: Como en `ReciboCorreccion`: si la orden vale para las que hoy son una con la que se nombra cuando se separen.
    al_separarse: dict[str, str] = field(default_factory=dict)
    #: Como en `ReciboCorreccion`, al deshacer.
    copias_cerradas: list[str] = field(default_factory=list)
    ya_no_estan: list[str] = field(default_factory=list)
    #: Cómo quedaría cada registro que se escribe, sea o no un elemento (apoyos, participaciones, avisos…).
    registros: dict[Clave, Registro] = field(default_factory=dict, compare=False, repr=False)

    @property
    def ambitos(self) -> list[str]:
        return sorted({a for e in self.elementos for a in e.ambitos})

    @property
    def niveles(self) -> list[str]:
        return sorted({n for e in self.elementos for n in e.niveles})


def planificar_correccion(cx: Contexto, c: Correction) -> Efecto:
    """Todos los pasos de una corrección sobre el borrador, con sus comprobaciones. Repetir una ya aplicada no hace nada."""
    cx.comprobar_formato()
    deshace = c.op == CorrectionOp.deshacer and cx.b.nodo(M.CORRECCION, c.correction_id) is None
    try:
        efecto = aplicar_correccion(cx, c)
        if deshace:
            reproyectar(cx, c.undo_of, efecto.recuperadas)                       # type: ignore[arg-type]
            avisar_de_lo_que_no_ve(cx, c)
    except NoAplicable as e:
        if not puede_nombrarse(cx, c, e.objeto):
            e.objeto = None
        if deshace and c.vault_id == cx.vault and "vista" in c.payload:
            visto.comprobar_deshacer(cx, c, e)
        raise
    if deshace and "vista" in c.payload:
        visto.comprobar_deshacer(cx, c)
    return efecto


def sustituidas(cx: Contexto) -> list[str]:
    """Lo que alguien había decidido y la orden cambia, si quien la da lo ve: «etiqueta id». Un acontecimiento tiene el id de su entidad."""
    quien = quien_ordena(cx)
    return sorted(f"{e} {i}" for e, i in cx.sustituidas if quien.ve(e, i))


def _los_que_ve(cx: Contexto, quien: QuienOrdena, etiqueta: str, r: Registro) -> list[Apoyo]:
    """De los apoyos de la pieza como la deja la orden, y con el nivel que les deja, los que ve quien la da. De los que tenía, los que ya
    veía: que la orden abra otro no le dice que estaba. De los que gana, los que se apoyan en lo que ve."""
    antes = cx.b.publicado()
    tenia = antes.nodo(etiqueta, r["id"])
    ocultas = {a.citas for a in apoyos_de(de_lectura(antes), tenia)} - {a.citas for a in quien.apoyos(tenia)}      # type: ignore[arg-type]
    return [a for a in apoyos_de(de_lectura(cx.b), r) if (
        quien.ve(M.APOYO, a.registro) if a.registro else a.citas not in ocultas and all(quien.ve(M.EVIDENCIA, i) for i in a.citas))]


def quedan_sin_clasificar(cx: Contexto) -> list[str]:
    """Lo que ve quien ordena y, con la orden, deja de verse: dos restricciones que no se pueden comparar."""
    quien, sin, antes = quien_ordena(cx), N.pendiente_clasificacion.value, cx.b.publicado()

    def queda(etiqueta: str, r: Registro) -> str | None:
        """Con lo que sostienen las citas que ve: si además la sostiene algo que no ve, el nivel de la pieza puede ser otro."""
        if etiqueta not in M.CON_APOYOS or not quien.consta or not libre(r):
            return r["nivel"]
        return (con_el_nivel_de(r, _los_que_ve(cx, quien, etiqueta, r)) or {}).get("nivel")
    return sorted(i for e, filas in cx.b.plan().cambiar.items() if e in _DE_LEER for i, _ in filas
                  if (r := cx.b.nodo(e, i))["estado"] in _PUBLICADO and quien.ve(e, i)                  # type: ignore[index]
                  and queda(e, r) == sin and quien.nivel_visto(e, antes.nodo(e, i)) != sin)             # type: ignore[arg-type]


def abiertas_sin_cita(cx: Contexto) -> dict[str, list[str]]:
    """Las piezas que alguien clasifica nombrándolas y que no se enseñarán con ese nivel, porque ninguna de sus citas se ve con él; y las que
    habría que abrir también (si no, revelarla). Lo que hay que ver además de la cita, en `citas`. Solo por lo que ve
    quien ordena: vacío, si no ve ninguna cita, y no dice si las hay."""
    b, quien, res = cx.b, quien_ordena(cx), {}

    def se_ve(cita: str, nivel: str) -> bool:
        e = b.nodo(M.EVIDENCIA, cita)                        # de un fragmento o un documento que no ve quien ordena, no se le dice nada
        encima = [x for de, x in encima_de(b, e) if quien.ve(de, x["id"])]                             # type: ignore[arg-type]
        # Lo de un personaje o un grupo no se compara con lo de la dirección, pero quien dirige lo ve.
        dirige = nivel in (N.director.value, N.secreto.value, N.futuro.value)
        de_alguien = (N.grupo.value, N.personaje.value) if dirige else ()
        return all(abre(nivel, [x["nivel"]]) or x["nivel"] in de_alguien for x in (e, *encima))          # type: ignore[index]
    for etiqueta, i, props in ((e, i, props) for e in M.CON_APOYOS for i, props in cx.b.plan().cambiar.get(e, ())):
        r, antes = cx.b.nodo(etiqueta, i), quien.registro(etiqueta, i)
        if antes is None or r is None or r["estado"] not in _PUBLICADO or not quien.ve(etiqueta, i):
            continue
        if expreso(r) and {"nivel", "nivel_humano"} & set(props) and r["nivel"] not in (N.usuario.value, N.denegado.value):
            # Con el nivel que les deja esta orden, que puede abrir la cita a la vez, y sin contar el que se le pone a la pieza.
            suyos = [a for a in _los_que_ve(cx, quien, etiqueta, {**r, "nivel_propio": None}) if not a.aparte]
            abiertos = [a for a in suyos if abre(r.get("nivel_abierto"), a.que_abrir) or abre(r["nivel"], a.que_abrir)]
            cerradas = [[i for i in a.citas if not se_ve(i, r["nivel"])] for a in abiertos]             # ninguno: tampoco se verá
            if all(cerradas):
                res[i] = sorted({x for xs in cerradas for x in xs})
    return res


def denegado_por(cx: Contexto) -> dict[str, list[str]]:
    """De las piezas que alguien abre nombrándolas y no se verán porque todo lo que las sostiene está denegado (una cita, un hecho que ya es parte
    de él): las órdenes que lo denegaron, que habría que deshacer; de cada cosa, la última. Solo de lo que quien ordena veía antes de que se
    denegara, y si entonces conocía la pieza por alguna de sus fuentes: que vea la cita no basta, lo que dice con ella puede ser secreto;
    ni que conociera un hecho que, al pasar a ser parte de ella, ya estaba denegado: nunca la vio por él."""
    b, quien, res = cx.b, quien_ordena(cx), {}
    antes, denegado = b.publicado(), N.denegado.value
    for etiqueta, i, props in ((e, i, props) for e in M.CON_APOYOS for i, props in b.plan().cambiar.get(e, ())):
        r = b.nodo(etiqueta, i)
        if r is None or r["estado"] not in _PUBLICADO or not expreso(r) or r["nivel"] == denegado or not {"nivel", "nivel_humano"} & set(props):
            continue
        suyos = [a for a in apoyos_de(de_lectura(b), {**r, "nivel_propio": None}) if not a.aparte]
        if not suyos or any(a.nivel != N.denegado for a in suyos):
            continue
        unidas = [b.nodo(etiqueta, u) for u in fundidas.con_los_unidos(b, r)] if etiqueta == M.AFIRMACION else [
            q for q, _ in con_las_suyas(b, r)]
        dichas = [partes(x) for q in (sus_apoyos(b, r) if etiqueta == M.AFIRMACION else unidas) for x in q.get("aportes") or []]      # type: ignore
        de = {(etiqueta, q["id"]) for q in unidas if q["id"] != i} | {(M.EVIDENCIA, x) for citas, *_ in dichas for x in citas}      # type: ignore
        de |= {(M.ENTIDAD, e["id"]) for *_, entidades in dichas for e in cx.absorbidas(entidades)}
        ordenes: dict[Clave, str | None] = {}                # None: lo denegó una que no se le puede decir
        for c in sorted(antes.listar(M.CORRECCION), key=lambda c: c["revision"]):
            for e, x, cambia in json.loads(c["cambios"])["cambios"] if c["estado"] == "vigente" else ():
                hoy = antes.nodo(e, x) if (e, x) in de and cambia.get("nivel", [None, None])[1] == denegado else None
                # Como estaba, y sin contar el hecho del que hoy es parte: a ese también lo cierra lo que se denegó.
                if hoy is not None and hoy["nivel"] == denegado:
                    ordenes[e, x] = c["id"] if quien.veria(
                        e, {**hoy, **{k: era for k, (era, _) in cambia.items()}, "union_aparte": True}) else None

        def dentro(q: Registro | None) -> bool:              # ¿ha llegado a verse como parte de ella?
            while q is not None and q["id"] != i and q["nivel"] != denegado:
                q = b.nodo(etiqueta, q.get("unida_a") or q.get("absorbida_en"))                       # noqa: B023
            return q is not None and q["id"] == i                                                      # noqa: B023
        por_ella = {(None, tuple(partes(x)[0])) for q in unidas if dentro(q) for x in q.get("aportes") or []} | {      # type: ignore[union-attr]
            (a["id"], ()) for a in (sus_apoyos(b, r) if etiqueta == M.AFIRMACION else ()) if dentro(b.nodo(etiqueta, a["afirmacion_origen_id"]))}

        def conocia(a: Apoyo) -> bool:
            suyo = (a.registro, ()) if a.registro else (None, a.citas)
            return suyo in por_ella and all(quien.ve(M.EVIDENCIA, x) or ordenes.get((M.EVIDENCIA, x)) for x in a.citas) and quien.alcanzaria(
                r, [n for n in a.origenes if n != denegado])                                          # type: ignore[arg-type]
        if any(ordenes.values()) and any(map(conocia, suyos)):
            res[i] = sorted({c for c in ordenes.values() if c})
    return res


def siguen_revelados(cx: Contexto, editadas: Iterable[str] = ()) -> dict[str, list[str]]:
    """De lo que la orden cierra, corrige (`editadas`) o deja sin alguna de las fuentes que lo decían, lo que alguien sigue leyendo solo porque
    se le reveló, ella o un hecho que ya es parte de ese: «etiqueta id» -> a quiénes (un acontecimiento tiene el id de su entidad, y se revelan
    por separado). Si es un hecho, como se le contó. Para que deje de leerlo hay que revocárselo. Solo de lo que ve quien ordena: la pieza, la
    fuente, esa revelación. A quién se hizo, solo se le dice a quien ya lo tiene en su lista de revelaciones; a los demás, que no basta con
    cerrarlo (`DE_FORMA_DIRECTA`, `A_ALGUIEN`)."""
    b, plan, res = cx.b, cx.b.plan().cambiar, {}
    antes, quienes = b.publicado(), (quien_ordena(cx), QuienOrdena(b, cx.lectores))

    def deja_de_verse(etiqueta: str, ident: str) -> bool:
        r, hoy = antes.nodo(etiqueta, ident), b.nodo(etiqueta, ident)
        if r is None or r["estado"] not in _PUBLICADO or not quienes[0].ve(etiqueta, ident):
            return False
        tenia, tiene = quienes[0].nivel_visto(etiqueta, r), quienes[1].nivel_visto(etiqueta, hoy)
        # Pasarla de un nivel a otro con el que no se compara también es cerrarla, si fue una persona.
        return hoy["estado"] not in _PUBLICADO or (tenia is not None and (                             # type: ignore[index]
            tiene is None or _mas_reservado(tiene, tenia) or (
                cerrado_por_alguien(hoy) and comparar_restriccion(N(tiene), N(tenia)) == "incomparable")))      # type: ignore[arg-type]
    piezas = {(M.AFIRMACION, i) for i in editadas} | {(e, i) for e in (*M.SE_ABREN, M.ENTIDAD)
                                                      for i, _ in plan.get(e, ()) if deja_de_verse(e, i)}
    citas: dict[str, set[str]] = {}
    for i, _ in plan.get(M.EVIDENCIA, ()):
        if deja_de_verse(M.EVIDENCIA, i):
            citas.setdefault(b.nodo(M.EVIDENCIA, i)["document_id"], set()).add(i)                      # type: ignore[index]
    piezas |= {(e, r["id"]) for d, suyas in citas.items() for e, r, _ in apoyado_en(cx, d, suyas)}
    rs = [(e, i, r) for e, i in sorted(piezas) if (r := b.nodo(e, i)) is not None and r["estado"] in _PUBLICADO]
    b.buscar(M.AFIRMACION, "unida_a", {i for e, i, _ in rs if e == M.AFIRMACION})                      # de una vez, como las concesiones
    q = quienes[0]                                           # y los que se quedaron aparte, si los ve
    con = {(e, i): [r, *(b.nodo(e, u) for u in sorted(fundidas.con_los_unidos(b, r, q.ve) - {i}))] if e == M.AFIRMACION else [r] for e, i, r in rs}
    todas = {i for xs in con.values() for x in xs if x for i in _claves_de(b, x)}
    reveladas = {c["elemento_clave"] for c in b.buscar(M.CONCESION, "elemento_clave", todas)}

    def sigue(etiqueta: str, r: Registro, x: Registro, c: Concesion) -> bool:
        """`x`: `r`, o lo que es parte de él; eso no se lee aparte si se lee el entero."""
        ctx = quien_lo_recibe(cx, c)
        return solo_por_revelado(b, etiqueta, x, ctx) and (
            x is r or not ver_afirmacion(b, r["id"], ctx).visible or solo_por_revelado(b, etiqueta, r, ctx))

    for etiqueta, ident, r in rs:
        if not quienes[0].ve(etiqueta, ident):
            continue
        suyas = [(x, c) for x in con[etiqueta, ident] if x is not None and _claves_de(b, x) & reveladas
                 for c in efectivas(b, [c for c in que_constan(b, _claves_de(b, x), quienes[0]) if abierta_por(b, c, x)])]
        if quien := {_a_quien(q, c) for x, c in suyas if sigue(etiqueta, r, x, c)}:
            res[f"{etiqueta} {ident}"] = sorted(quien)
    return res


def _claves_de(b: Borrador, r: Registro) -> set[str]:
    """Las de aquello cuya revelación la abre: con un acontecimiento se revelan su lugar y su fecha."""
    return {x["elemento_clave"] for x in (r, su_acontecimiento(b, r)) if x is not None}


def _a_quien(quien: QuienOrdena, c: Concesion) -> str:
    """A quién se le reveló, si le toca decírselo a quien ordena."""
    if quien.administra(c.ambito_id, c.desde_sesion_orden):
        return c.beneficiario.id
    return DE_FORMA_DIRECTA if c.beneficiario.tipo == TipoBeneficiario.usuario else A_ALGUIEN


def _citas_que_revela(cx: Contexto) -> list[tuple[Concesion, Registro]]:
    b = cx.b
    otra_vez = [i for i, props in b.plan().cambiar.get(M.REVELACION, ()) if props.get("repetida_en")]
    suyas = [Concesion.model_validate_json(r["contenido"]) for r in [*b.plan().crear.get(M.CONCESION, ()),
                                                                     *b.buscar(M.CONCESION, "revelacion_id", otra_vez)]]
    return [(c, e) for c in suyas if c.elemento.tipo == TipoElemento.evidencia and (e := b.nodo(M.EVIDENCIA, c.elemento.id)) is not None]


def revelada_aunque_cerrado(cx: Contexto) -> dict[str, list[str]]:
    """Las citas que revela la orden y cuyo documento o fragmento cerró una persona (de los que ve quien ordena): cita -> cuáles. A quien se le
    revela las lee igual, y solo esa persona (`citas`)."""
    b, quien, res = cx.b, quien_ordena(cx), {}
    for c, e in _citas_que_revela(cx):
        if not quien.ve(M.EVIDENCIA, e["id"]) or any(sin_abrir(x) for _, x in encima_de(b, e)):      # esas no las lee (`siguen_sin_verse`)
            continue
        ctx = quien_lo_recibe(cx, c)
        if cierran := {x["id"] for de, x in encima_de(b, e) if cerrado_por_alguien(x) and quien.ve(de, x["id"])
                       and not decidir_visibilidad(estado_de(b, x), ctx).visible}:
            res[e["id"]] = sorted(cierran)
    return res


def dejan_de_leer(cx: Contexto) -> dict[str, list[str]]:
    """Lo que se le había revelado a alguien y la orden le vuelve a cerrar: una cita, al cerrar su documento o su fragmento; y cualquier pieza, al
    cerrarla a ella, si se la había concedido la regla automática o se deniega, o al cerrar las últimas citas legibles que la sostenían, si se la
    había concedido la regla (`lectura.concesiones_que_valen`). «etiqueta id» -> a quiénes (como en `siguen_revelados`). Solo de lo que ve quien
    ordena, también de las citas que cierra."""
    b, antes, quien, res = cx.b, cx.b.publicado(), quien_ordena(cx), {}
    decididas = {(e, c["registro_id"]) for c in b.plan().crear.get(M.CLASIFICACION, ()) if (e := ETIQUETA_DE.get(ref_de(c).tipo))}
    decididas |= set(cx.hermanas)                            # los que eran uno con el que nombra; y de todos, su lugar y su fecha
    decididas |= {(M.EVENTO, d["id"]) for e, i in decididas if e == M.EVENTO for d in _detalles(b, b.nodo(e, i))}      # type: ignore[arg-type]
    todas = {(e, i): r for e, i in sorted(decididas) if (r := b.nodo(e, i)) is not None and (
        cerrado_por_alguien(r) or (e == M.EVENTO and la_cerro_alguien(b, r)))}
    cerradas = {i: r for (e, i), r in todas.items() if e in M.DE_UNA_CITA}
    citas = {e["id"]: e for e in b.buscar(M.EVIDENCIA, "document_id", {r.get("document_id") or i for i, r in cerradas.items()})
             if {e["id"], e["document_id"], e["chunk_id"]} & cerradas.keys() and quien.ve(M.EVIDENCIA, e["id"])}
    por_clave: dict[str, list[Registro]] = {}
    for c in que_constan(b, {e["elemento_clave"] for e in citas.values()}, quien):
        por_clave.setdefault(c["elemento_clave"], []).append(c)
    for i, e in sorted(citas.items()):
        suyas = [(c, quien_lo_recibe(cx, c)) for c in efectivas(b, por_clave.get(e["elemento_clave"], ()))]
        if dejan := {_a_quien(quien, c) for c, ctx in suyas if visible(antes, M.EVIDENCIA, i, ctx) and not visible(b, M.EVIDENCIA, i, ctx)}:
            res[f"{M.EVIDENCIA} {i}"] = sorted(dejan)

    def lee(donde: Borrador, etiqueta: str, i: str, ctx: ContextoLector) -> bool:
        return ver_afirmacion(donde, i, ctx).visible if etiqueta == M.AFIRMACION else visible(donde, etiqueta, i, ctx)
    por_documento: dict[str, set[str]] = {}
    for i, e in citas.items():
        por_documento.setdefault(e["document_id"], set()).add(i)
    apoyadas = {(e, r["id"]): r for d, suyas in por_documento.items() for e, r, _ in apoyado_en(cx, d, suyas)
                if e in DE_SUS_CITAS and r["estado"] in _PUBLICADO}
    b.buscar(M.AFIRMACION, "unida_a", {i for e, i in apoyadas if e == M.AFIRMACION})                   # de una vez, como las concesiones
    b.buscar(M.CONCESION, "elemento_clave", {r["elemento_clave"] for r in apoyadas.values()})
    for (etiqueta, i), r in (apoyadas | todas).items():
        if etiqueta in M.DE_UNA_CITA or not quien.ve(etiqueta, i):
            continue
        # Un hecho, también para quien lo leía como otro que hoy es parte de él.
        suyas_ = [b.nodo(etiqueta, u) for u in sorted(fundidas.con_los_unidos(b, r, quien.ve))] if etiqueta == M.AFIRMACION else [r]
        dejan = {_a_quien(quien, c) for x in suyas_
                 for c in efectivas(b, [c for c in que_constan(b, _claves_de(b, x), quien) if abierta_por(b, c, x)])
                 for ctx in [quien_lo_recibe(cx, c)] if lee(antes, etiqueta, x["id"], ctx) and not lee(b, etiqueta, x["id"], ctx)}
        if dejan:
            res[f"{etiqueta} {i}"] = sorted(dejan)
    return res


def con_todo_lo_suyo(dejan: Iterable[str]) -> list[str]:
    """De lo que deja de leerse, las entidades: con cada una dejan de leerse también sus nombres y los hechos que hablan de ella."""
    return sorted(x for x in dejan if x.split()[0] == M.ENTIDAD)


def siguen_sin_verse(cx: Contexto) -> dict[str, list[str]]:
    """Las citas que la orden abre nombrándolas, o revela, y aun así no se leerán porque su fragmento o su documento está sin clasificar o
    denegado (`citas`): «etiqueta id» -> cuáles. Solo por lo que ve quien ordena: si no ve el que la cierra, no se le dice."""
    b, antes, quien, res = cx.b, cx.b.publicado(), quien_ordena(cx), {}
    abre_ella = {i for i, props in b.plan().cambiar.get(M.EVIDENCIA, ()) if {"nivel", "nivel_humano", "cerrada_en"} & set(props)
                 and expreso(r := b.nodo(M.EVIDENCIA, i)) and not sin_abrir(r)                         # type: ignore[arg-type]
                 and comparar_restriccion(N(r["nivel"]), N((antes.nodo(M.EVIDENCIA, i) or r)["nivel"])) != "mayor"}      # type: ignore[index]
    for i in sorted(abre_ella | {e["id"] for _, e in _citas_que_revela(cx)}):
        if quien.ve(M.EVIDENCIA, i) and (cierran := {f"{de} {x['id']}" for de, x in encima_de(b, b.nodo(M.EVIDENCIA, i))      # type: ignore[arg-type]
                                                     if sin_abrir(x) and quien.ve(de, x["id"])}):
            res[f"{M.EVIDENCIA} {i}"] = sorted(cierran)
    return res


def vale_tambien(cx: Contexto) -> dict[str, str]:
    """De las que ve quien ordena, «etiqueta id» -> «cierra» o «retira» (es una con la que nombra, y seguirá así si se separan), «deja_de_cerrar»
    (se había cerrado así, y al abrir la que nombra se quita de las dos) o «sigue_cerrada» (ya se separaron: abrir una no abre la otra)."""
    return {f"{e} {i}": que for (e, i), (que, _) in sorted(_las_demas(cx).items())}


def al_separarse(cx: Contexto) -> dict[str, str]:
    """De las que hoy son una con la que se nombra, si quien ordena ve las dos, «etiqueta id» -> si la orden vale para ella cuando se separen:
    «vale» (cierra o retira) o «no_vale» (abre, o devuelve al nivel de la fuente). Por lo que ve quien ordena (`QuienOrdena.la_cierra`)."""
    quien, res = quien_ordena(cx), {}
    for suya, nombrada, *_ in (x.split() for x in cx.decidido):
        clase, i = suya.split("|")
        etiqueta = {"entidad": M.ENTIDAD, "afirmacion": M.AFIRMACION, "evento": M.EVENTO}.get(clase)      # de un hecho puede ser su clave
        if etiqueta and i != nombrada and cx.b.nodo(etiqueta, i) is not None and quien.ve(etiqueta, i) and quien.ve(etiqueta, nombrada):
            res[f"{etiqueta} {i}"] = "vale" if cx.la_cierra.get((etiqueta, nombrada), True) else "no_vale"      # sin nivel: la retira
    return res


def _las_demas(cx: Contexto) -> dict[Clave, tuple[str, str | None]]:
    """Con el nivel con que la cierra. Que un hecho o un acontecimiento es parte de otro ya lo dice el alcance de ese: de ellos, solo los que ya se
    separaron."""
    antes, quien, res, abiertas = cx.b.publicado(), quien_ordena(cx), {}, set()
    for suya, nombrada, que, *rebaja in (x.split() for x in cx.decidido):
        clase, i = suya.split("|")
        etiqueta = {"entidad": M.ENTIDAD, "afirmacion": M.AFIRMACION}.get(clase, M.EVENTO)
        abiertas |= {(etiqueta, nombrada)} if que == fundidas.NO_CIERRA or rebaja else set()
        if i == nombrada:
            continue
        if etiqueta == M.ENTIDAD and quien.ve(etiqueta, i):
            if que == fundidas.RETIRADA:
                res[etiqueta, i] = "retira", None
            elif que != fundidas.NO_CIERRA:                  # confirmar el que ya tenía no es cerrarla
                if que != antes.nodo(etiqueta, nombrada)["nivel"]:                                    # type: ignore[index]
                    res[etiqueta, i] = "cierra", que
            elif fundidas.la_cerraba(antes, i, nombrada):
                res[etiqueta, i] = "deja_de_cerrar", None
    for etiqueta, nombrada in sorted(abiertas):
        for r in fundidas.con_copia_de(cx.b, cx.b.nodo(etiqueta, nombrada)):                          # type: ignore[arg-type]
            if r["id"] not in cx.vale_para and r["estado"] in (*_PUBLICADO, "retractada") and quien.ve(etiqueta, r["id"]):
                res[etiqueta, r["id"]] = "sigue_cerrada", None
    return res


def deshacer_de(cx: Contexto, correccion_id: str, copias: Iterable[str] = ()) -> Correction:
    """La orden de deshacer esa corrección, solo para consultarla."""
    return Correction(schema_version=CONTRACT_VERSION, correction_id=derive_id("cor", cx.vault, "alcance", correccion_id),
                      vault_id=cx.vault, op=CorrectionOp.deshacer, target_ids=_previa(cx.b, correccion_id)["objetivos"],
                      payload={"copias": list(copias)}, reason_es="consulta",
                      author="consulta", undo_of=correccion_id, created_at=cx.ahora)


def las_que_edita(c: Correction) -> list[str]:
    return [i for i in c.target_ids if c.op == CorrectionOp.editar and POR_PREFIJO.get(prefijo_de(i) or "") == M.AFIRMACION]


def _previa(b: Borrador, correccion_id: str | None) -> Registro:
    previa = b.nodo(M.CORRECCION, correccion_id)
    if previa is None:
        raise NoAplicable(NO_APLICABLE, "la corrección no consta", correccion_id)
    return previa


def alcance_de(cx: Contexto, hoy: Contexto, c: Correction) -> Alcance:
    """`cx` se gasta en planificarla; `hoy`, sobre otro borrador de la misma lectura, conserva lo publicado."""
    tocado: list[tuple[str, str, list[str]]] = []            # (etiqueta, id, otros niveles que ha tenido)
    if c.op == CorrectionOp.deshacer:                        # sus objetivos no dicen de qué trata: lo dice lo que registró
        tocado = _registrado(_previa(hoy.b, c.undo_of))
    motivo: NoAplicable | None = None
    efecto = Efecto()
    escritos: list[Clave] = []
    try:
        efecto = planificar_correccion(cx, c)
        if (repetida := cx.b.unicidad_violada()) is not None:
            raise NoAplicable(CLAVE_DUPLICADA, "el resultado duplicaría algo publicado después", repetida)
        plan = cx.b.plan()
        escritos = [(e, r["id"]) for e, rs in plan.crear.items() for r in rs] + [
            (e, i) for e, fs in plan.cambiar.items() for i, props in fs if set(props) - set(M.DE_REPASO)]
    except NoAplicable as e:
        motivo = e
        if c.op != CorrectionOp.deshacer:                    # de lo que nombraba
            tocado = [(POR_PREFIJO[p], i, []) for i in c.target_ids if (p := prefijo_de(i)) in POR_PREFIJO]   # type: ignore[index]
    quienes = [QuienOrdena(b, cx.lectores) for b in ([hoy.b] if motivo is not None else [hoy.b, cx.b])]
    tocado += [(e, i, []) for e, i in escritos if not _solo_lo_que_no_ve(e, hoy.b.nodo(e, i), cx.b.nodo(e, i), quienes)]
    for e, i in escritos:                                    # y lo que empieza o deja de esperar, aunque no cambie él mismo
        if e == M.AVISO:
            tocado += [(*x, []) for x in sorted(_piezas(hoy.b.nodo(e, i)) ^ _piezas(cx.b.nodo(e, i)))]
    if motivo is None:
        tocado += [(*x, []) for x in _con_otros_apoyos(cx, quienes, escritos)]
    # Uno que se quedó aparte sigue siendo parte del otro, pero se leía, y ya no; o al revés.
    leidos = {(M.AFIRMACION, i): [not esta_retirada(b, b.nodo(M.AFIRMACION, i)) for b in (hoy.b, cx.b)]      # type: ignore[arg-type]
              for i in (cx.apartes if motivo is None else ())}
    apartes = {x: "aparece" if se_leera else "desaparece" for x, (se_leia, se_leera) in leidos.items() if se_leia != se_leera}
    for x, (que, nivel) in (_las_demas(cx) if motivo is None else {}).items():      # las que son una con la que nombra
        if que == "retira" or (que == "cierra" and _mas_reservado(nivel, hoy.b.nodo(*x)["nivel"])):   # type: ignore[index,arg-type]
            apartes[x] = "desaparece" if que == "retira" else "cierra"
            tocado += [(*x, [nivel])] if nivel else []
    tocado += [(*x, []) for x in sorted(apartes)]

    def ve(etiqueta: str, ident: str) -> bool:
        return any(q.ve(etiqueta, ident) for q in quienes)
    tocado = [x for x in tocado if x[0] in (M.CONCESION, M.REVOCACION) or ve(x[0], x[1])]
    estados = [hoy.b] if motivo is not None else [hoy.b, cx.b]
    ambitos: dict[Clave, set[str]] = {}
    niveles: dict[Clave, set[str]] = {}
    de_paso: dict[Clave, set[str]] = {}
    for etiqueta, ident, suyos in tocado:
        if etiqueta in _INTERNAS:
            continue
        por = _de_paso(etiqueta, hoy.b.nodo(etiqueta, ident), cx.b.nodo(etiqueta, ident)) if motivo is None else None
        for b, quien in zip(estados, quienes):
            for clave, r, mas in _afectados(b, etiqueta, ident):
                if not ve(*clave):
                    continue
                ambitos.setdefault(clave, set()).update(x for x in (r.get("ambito_id"), r.get("ambito_fuente")) if x)
                niveles.setdefault(clave, set()).update(
                    x for x in (*mas, *suyos, quien.nivel_visto(clave[0], r), r.get("nivel_publicado"), r.get("nivel_fuente")) if x)
                de_paso.setdefault(clave, set()).update([por] if por else [])
    elementos = []
    for clave in sorted(ambitos):
        antes, despues = hoy.b.nodo(*clave), cx.b.nodo(*clave) if motivo is None else None
        esperaba = _espera(hoy, clave, antes)
        espera = _espera(cx, clave, despues) if motivo is None else esperaba
        elementos.append(ElementoAfectado(
            *clave, tuple(sorted(ambitos[clave])), tuple(sorted(niveles[clave])), None if motivo is not None else
            apartes.get(clave) or _cambio(clave[0], antes, despues, de_paso[clave], quienes), espera, espera and not esperaba,
            leido := quienes[0].como_se_le_ensena(clave[0], antes), _o_lo_que_leia(quienes[-1].como_se_le_ensena(clave[0], despues), leido),
            quienes[0].nivel_visto(clave[0], antes), quienes[-1].nivel_visto(clave[0], despues)))
    if motivo is not None:
        return Alcance(c.correction_id, hoy.revision, elementos, motivo.codigo, motivo.mensaje_es, list(motivo.deshacer_antes))
    return Alcance(c.correction_id, hoy.revision, elementos, decisiones_sustituidas=sustituidas(cx), equivalencias=efecto.equivalencias,
                   identidad_revelada=efecto.identidad_revelada, sin_clasificar=quedan_sin_clasificar(cx),
                   abiertas_sin_cita=abiertas_sin_cita(cx), denegado_por=denegado_por(cx),
                   siguen_revelados=siguen_revelados(cx, las_que_edita(c)),
                   revelada_aunque_cerrado=revelada_aunque_cerrado(cx), dejan_de_leer=(dejan := dejan_de_leer(cx)),
                   con_todo_lo_suyo=con_todo_lo_suyo(dejan), siguen_sin_verse=siguen_sin_verse(cx), vale_tambien=vale_tambien(cx),
                   al_separarse=al_separarse(cx),
                   copias_cerradas=efecto.copias_cerradas, ya_no_estan=efecto.ya_no_estan,
                   registros={x: r for x in escritos if x[0] not in _INTERNAS and ve(*x)
                              and (r := quienes[-1].como_se_le_ensena(x[0], cx.b.nodo(*x))) is not None})


def _o_lo_que_leia(despues: Registro | None, antes: Registro | None) -> Registro | None:
    """Si la orden le cierra las palabras que podía leer de un hecho, se le sigue diciendo con ellas de cuál se trata."""
    if despues is None or antes is None or despues.get("contenido") is not None or not antes.get("contenido"):
        return despues
    return {**despues, "contenido": antes["contenido"], "predicado_es": antes["predicado_es"]}


def _registrado(previa: Registro) -> list[tuple[str, str, list[str]]]:
    """De qué trataba esa orden, con los niveles que tuvo cada pieza antes y después. No el que le daban entonces sus apoyos, que quien
    ordena puede no ver: lo dice la propia corrección (si es de cuando no lo decía, ninguno), no cómo esté hoy la pieza. Si solo
    cambió ese, la orden no trataba de ella: que saliera, o no, diría si la sostiene algo más."""
    registrado, res = json.loads(previa["cambios"]), []
    listas = [previa.get(campo) for campo in ("niveles_calculados_antes", "niveles_calculados_despues")]
    for etiqueta, i, props in registrado["cambios"]:
        niveles = props.get("nivel") or []
        if etiqueta in M.CON_APOYOS:
            calculado = [lista is None or f"{etiqueta} {i}" in lista for lista in listas]
            if None not in listas and all(calculado) and set(props) <= {"nivel", "niveles_origen", "aportes"}:
                continue
            niveles = [n for n, suyo in zip(niveles, calculado) if not suyo]
        res.append((etiqueta, i, niveles))
    return res + [(e, i, []) for e, i in registrado["altas"]]


def _con_otros_apoyos(cx: Contexto, quienes: list[QuienOrdena], escritos: list[Clave]) -> list[Clave]:
    """Lo que para quien ordena cambia de nivel porque lo hacen sus citas, aunque el de la pieza siga igual: que faltara diría que la
    sostiene, además, algo que no ve. Y el lugar y la fecha de un acontecimiento sobre el que alguien decide."""
    citas = {i for e, i in escritos if e == M.EVIDENCIA}
    bases = [cx.b.nodo(e, i) for e, i in escritos if e == M.EVENTO]
    otras = [cx.b.nodo(*x) for x in sorted(cx.hermanas)]     # las que eran una con la que nombra la orden
    if cx.lectores is None or not (citas or bases or otras):
        return []
    antes, despues = quienes
    suyas = {i for a in cx.b.buscar(M.APOYO, "document_id", {cx.b.nodo(M.EVIDENCIA, i)["document_id"] for i in citas})      # type: ignore[index]
             if citas & set(a["evidencias_conjuntas"]) for i in (a["afirmacion_id"], a["afirmacion_origen_id"])}
    rs = [(e, r) for e in M.CON_APOYOS if e != M.AFIRMACION for r in cx.b.listar(e) if citas & set(r.get("evidencias") or [])]
    rs += [(M.EVENTO, d) for x in [*bases, *otras] for d in _detalles(cx.b, x)      # type: ignore[arg-type]
           if not citas & set(d.get("evidencias") or [])]
    rs += [(M.EVENTO, x) for x in otras]                                                               # type: ignore[misc]
    rs += [(M.AFIRMACION, r) for i in sorted(suyas) if (r := cx.b.nodo(M.AFIRMACION, i)) is not None]
    return [(e, r["id"]) for e, r in rs if r["estado"] in _PUBLICADO and (e, r["id"]) not in escritos
            and antes.nivel_visto(e, antes.registro(e, r["id"])) != despues.nivel_visto(e, r)]


def _detalles(b: Borrador, base: Registro) -> list[Registro]:
    """El lugar y la fecha de un acontecimiento."""
    return [d for d in b.buscar(M.EVENTO, "entidad_id", [base["entidad_id"]]) if d.get("detalle_de") == base["id"] and d["estado"] in _PUBLICADO]


def _piezas(aviso: Registro | None) -> set[Clave]:
    """Las que esperan decisión según ese aviso."""
    if aviso is None or aviso["clase"] != POR_DECIDIR or aviso["estado"] != "pendiente":
        return set()
    return {(e, i) for e, campo in _ESPERAN.items() for i in aviso.get(campo) or []}


def _espera(cx: Contexto, clave: Clave, r: Registro | None) -> bool:
    return r is not None and clave[0] in _ESPERAN and clave[1] in cx.en_espera_de(r["document_id"], clave[0])


def _de_paso(etiqueta: str, antes: Registro | None, despues: Registro | None) -> str | None:
    """Qué les pasa, por este registro que no es un elemento, a aquellos de los que habla."""
    if antes == despues:
        return None
    return {M.CONCESION: "abre", M.REVOCACION: "cierra"}.get(etiqueta) or ("cambia" if etiqueta in _SE_LEEN else None)


def _afectados(b: Borrador, etiqueta: str, ident: str) -> Iterator[tuple[Clave, Registro, list[str]]]:
    """El elemento; o, si el registro no es uno, aquellos de los que habla, con el nivel que él tenga."""
    r = b.nodo(etiqueta, ident)
    if r is None:                                            # aún no existe en este estado
        return
    if etiqueta in (M.CONCESION, M.REVOCACION):
        concesion = r if etiqueta == M.CONCESION else b.nodo(M.CONCESION, r["concesion_id"])
        tipo, suyo, sub = concesion["elemento_clave"].split("|")                                      # type: ignore[index]
        ref = ElementoRef(tipo=TipoElemento(tipo), id=suyo, subclave=sub or None)
        suyos = [x for x in registros_del_elemento(b, ref) if la_abre(concesion, x)]                  # type: ignore[arg-type]
        if ref.tipo == TipoElemento.evento:                  # con él se abren su lugar y su fecha
            suyos += [d for x in list(suyos) for d in _detalles(b, x) if abierta_por(b, concesion, d)]     # type: ignore[arg-type]
        yield from (((ETIQUETA_DE[ref.tipo], x["id"]), x, []) for x in suyos)
        return
    yield from visto.elementos_de(b, etiqueta, ident)
    for campo, otra in _ADEMAS.get(etiqueta, ()):
        if (x := b.nodo(otra, r.get(campo))) is not None:
            yield (otra, x["id"]), x, []


def _cambio(etiqueta: str, antes: Registro | None, despues: Registro | None, de_paso: set[str], quienes: list[QuienOrdena]) -> str:
    publicado = (*_PUBLICADO, "pendiente") if etiqueta == M.AVISO else _PUBLICADO
    estaba, estara = (r is not None and r.get("estado") in publicado for r in (antes, despues))
    if estaba != estara:
        return "aparece" if estara else "desaparece"
    if not estaba or antes is None or despues is None:
        return "igual"
    tenia, tendra = quienes[0].nivel_visto(etiqueta, antes), quienes[-1].nivel_visto(etiqueta, despues)
    if tenia != tendra:
        return "cierra" if tendra is None or (tenia is not None and _mas_reservado(tendra, tenia)) else "abre"
    if de_paso:
        return next(x for x in ("abre", "cierra", "cambia") if x in de_paso)
    return "cambia" if _lee(etiqueta, antes, quienes[0], quienes) != _lee(etiqueta, despues, quienes[-1], quienes) else "igual"


def _lee(etiqueta: str, r: Registro, quien: QuienOrdena, quienes: list[QuienOrdena]) -> Registro:
    """Lo que se le enseña de la pieza: ni la contabilidad, ni las citas que no ve, ni lo que cambia por otra que no ve."""
    if not quien.consta:
        return {k: v for k, v in r.items() if k not in DE_CONTROL}
    suyo = quien.como_se_le_ensena(etiqueta, r)
    return {**{k: v for k, v in suyo.items() if k not in DE_CONTROL | DE_OTRAS | {"nivel"}},           # type: ignore[union-attr]
            **_citas_que_ve(r, quienes)}


def _citas_que_ve(r: Registro, quienes: list[QuienOrdena]) -> dict[str, list[str]]:
    def ve(citas: Iterable[str]) -> bool:
        return all(any(q.ve(M.EVIDENCIA, i) for q in quienes) for i in citas)
    suyas = set().union(*(q.sus_citas(r) for q in quienes))
    return {"evidencias": [i for i in r.get("evidencias") or [] if i in suyas],
            "tipo_apoyos": [a for a in r.get("tipo_apoyos") or [] if ve(a.split())]}


def _solo_lo_que_no_ve(etiqueta: str, antes: Registro | None, despues: Registro | None, quienes: list[QuienOrdena]) -> bool:
    """¿Solo gana o pierde citas que no ve quien ordena, o cambia por ellas? Ni se nombra: que saliera, aunque sea «igual», diría que las hay."""
    if antes is None or despues is None or not quienes[0].consta:
        return False
    cambian = {k for k in {*antes, *despues} if antes.get(k) != despues.get(k)}
    suyas = {"nivel", "niveles_origen", "contenido", "predicado_es"} if etiqueta in M.CON_APOYOS else set()
    return bool(cambian) and cambian <= {"evidencias", "tipo_apoyos", "aportes", "dicho_por", *suyas} and (
        _lee(etiqueta, antes, quienes[0], quienes) == _lee(etiqueta, despues, quienes[-1], quienes)
        and quienes[0].nivel_visto(etiqueta, antes) == quienes[-1].nivel_visto(etiqueta, despues))


def _mas_reservado(nuevo: str, viejo: str) -> bool:
    """Si no se pueden comparar, no: alguien que no lo veía pasaría a verlo."""
    return N(nuevo) == N.pendiente_clasificacion or (
        N(viejo) != N.pendiente_clasificacion and comparar_restriccion(N(nuevo), N(viejo)) == "mayor")


__all__ = ["Alcance", "ElementoAfectado", "alcance_de", "deshacer_de", "planificar_correccion"]
