"""Revelaciones, concesiones, revocaciones y regla automática (PROPUESTA §5.6.2-§5.6.3).

Historial: una revelación, una concesión o una revocación se añade; nunca se borra. De una
revelación solo cambia su `estado` (vigente -> corregida o revocada).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import AMBITOS_PARTICULARES, ElementoRef, NivelVisibilidad, TipoElemento
from s9k_contrato.conocimiento import Decision
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.publicacion import (
    CONCEDIDA_POR_REGLA,
    CausaRevocacion,
    Concesion,
    CondicionesRegla,
    Destinatario,
    EstadoRevelacion,
    FuenteRevelacion,
    Membresia,
    MotivoNoAplicada,
    ProcedenciaRevelacion,
    Revelacion,
    RevocacionConcesion,
    Sesion,
    TipoBeneficiario,
    TipoDestinatario,
    concesion_id,
    evaluar_regla_sesion_compartida,
    materializar_concesiones,
    revelacion_id,
    revocar,
    revocar_en_cascada,
)
from s9k_contrato.web import AccesoBoveda, ContextoLector, TopeSesion

from . import modelo as M
from .citas import DE_LA_REGLA, vuelta_a_cerrar
from .contexto import ETIQUETA_DE, Contexto, NoAplicable, ambito_ref, clave_elemento, volcar
from .estado import Borrador, Registro
from .lectura import (
    cierre_visible,
    concedida_en,
    contexto_lector,
    efectivas,
    la_cerro_alguien,
    registros_del_elemento,
    registros_propuestos,
    revelacion_de,
)
from .niveles import cerrado_siendo_una, los_que_abre, palabras
from .quien import QuienOrdena, quien_ordena

INDEBIDA = C.REVELACION_INDEBIDA
_NO_SE_REVELA = (NivelVisibilidad.pendiente_clasificacion.value, NivelVisibilidad.denegado.value)


@dataclass
class Efecto:
    aplicadas: int = 0
    concesiones: int = 0
    revocadas: int = 0
    guardada: str | None = None                              # id con el que consta la revelación: el que pide revocarla
    equivalencias: list[str] = field(default_factory=list)   # las que quedan en lugar de una fusión que revelaría la identidad
    copias_cerradas: list[str] = field(default_factory=list)      # al deshacer un cierre o una retirada (`equivalencias.tras_deshacer`)
    ya_no_estan: list[str] = field(default_factory=list)
    recuperadas: list[str] = field(default_factory=list)
    identidad_revelada: bool = False                         # la fusión la revela, y quien la ordena lo ha confirmado


# ----------------------------------------------------------------- piezas
def base_de(r: Revelacion) -> str:
    return _id_generacion(r, 0)


def _id_generacion(r: Revelacion, generacion: int) -> str:
    return revelacion_id(r.vault_id, r.ambito_id, r.elementos, r.destinatario, r.session_id, r.corrige_a, r.revoca_a,
                         generacion)


def membresias_de(cx: Contexto, ambito_id: str) -> list[Membresia]:
    """Membresías del ámbito cuyo grupo sigue vigente."""
    return [Membresia.model_validate_json(r["contenido"]) for r in cx.b.buscar(M.MEMBRESIA, "ambito_id", [ambito_id])
            if (g := cx.b.nodo(M.GRUPO, r["grupo_id"])) is not None and g["estado"] == "vigente"]


def sesion_de(cx: Contexto, session_id: str | None) -> Sesion | None:
    r = cx.b.nodo(M.SESION, session_id)
    return Sesion.model_validate_json(r["contenido"]) if r is not None else None


def _guardar_revelacion(cx: Contexto, r: Revelacion, ident: str | None = None, serie: str | None = None) -> None:
    """`ident` y `serie`: los de una revelación aparte (`_identidad`)."""
    cx.b.crear(M.REVELACION, ident or r.revelacion_id, base_id=serie or base_de(r), aparte=True if serie else None,
               ambito_id=r.ambito_id, estado=r.estado.value, procedencia=r.procedencia.value, revoca_a=r.revoca_a,
               corrige_a=r.corrige_a, session_id=r.session_id, generacion=r.generacion, contenido=volcar(r),
               registrado_en=r.registrada_en.isoformat())


def guardar_concesion(cx: Contexto, c: Concesion, registros: list[str] | None = None, *, niveles: list[str],
                      dichas: str | None = None, revision: int | None = None) -> None:
    """`registros`: los que abre, si puede haber varios con esa clave (`lectura.la_abre`). `niveles`: «id nivel» de cada uno, el que le daban
    entonces las fuentes que veía quien lo revela: lo más cerrado que abre de él. `dichas`: de un hecho, con qué palabras se reveló. Se
    conservan aunque la fuente se cierre, se mueva o se retire: lo que se contó, contado está, y nunca se dirá con las de otra.
    `revision`: si ya estaba revelado, desde cuándo (`citas`)."""
    cx.b.crear(M.CONCESION, c.concesion_id, elemento_clave=clave_elemento(c.elemento), registros=registros, niveles=niveles or None,
               palabras=dichas,
               revelacion_id=c.revelacion_id,
               beneficiario_id=c.beneficiario.id, ambito_id=c.ambito_id, desde_sesion_orden=c.desde_sesion_orden,
               revision=revision or cx.revision + 1, contenido=volcar(c), registrado_en=c.registrada_en.isoformat())


def al_revelar(b: Borrador, quien: QuienOrdena, r: Registro, hasta: str | None) -> str | None:
    """Con qué palabras se revela un hecho: las de los apoyos que ve quien lo revela y que se abren; si no se abre ninguno, las que se le
    enseñan a esa persona. None: no lee ninguna."""
    suyos = {(a.registro, a.citas) for a in quien.apoyos(r)}
    return palabras(b, r, [a for a in los_que_abre(b, r, hasta) if (a.registro, a.citas) in suyos]) or quien.sus_palabras(r)


def _guardar_revocacion(cx: Contexto, r: RevocacionConcesion) -> None:
    # id interno por concesión: hay como mucho una revocación por concesión
    cx.b.crear(M.REVOCACION, M.huella("revocacion", r.concesion_id), revocacion_id=r.revocacion_id,
               concesion_id=r.concesion_id, causa=r.causa.value, contenido=volcar(r),
               registrado_en=r.revocada_en.isoformat())


def concesiones_de(b: Borrador, revelacion: str) -> list[Concesion]:
    return [Concesion.model_validate_json(r["contenido"]) for r in b.buscar(M.CONCESION, "revelacion_id", [revelacion])]


def _revocaciones_de(b: Borrador, concesiones: Iterable[Concesion]) -> list[RevocacionConcesion]:
    rs = (b.nodo(M.REVOCACION, M.huella("revocacion", c.concesion_id)) for c in concesiones)
    return [RevocacionConcesion.model_validate_json(r["contenido"]) for r in rs if r is not None]


def _anular(cx: Contexto, anterior: Revelacion, causa: CausaRevocacion, por: str, motivo: str) -> int:
    concesiones = concesiones_de(cx.b, anterior.revelacion_id)
    nuevas = revocar_en_cascada(anterior, concesiones, _revocaciones_de(cx.b, concesiones), causa, por, cx.ahora, motivo)
    for r in nuevas:
        _guardar_revocacion(cx, r)
    estado = EstadoRevelacion.corregida if causa == CausaRevocacion.revelacion_corregida else EstadoRevelacion.revocada
    cx.b.cambiar(M.REVELACION, anterior.revelacion_id, estado=estado.value)
    return len(nuevas)


def revocar_concesion(cx: Contexto, concesion_id: str, por: str, motivo: str) -> int:
    """Anula UNA concesión incorrecta; las demás de su revelación siguen."""
    r = cx.b.nodo(M.CONCESION, concesion_id)
    if r is None or not _consta(cx.b, cx.b.nodo(M.REVELACION, r["revelacion_id"]), quien_ordena(cx)):
        raise NoAplicable(INDEBIDA, "la concesión no existe", concesion_id)
    c = Concesion.model_validate_json(r["contenido"])
    if _revocaciones_de(cx.b, [c]):
        return 0
    _guardar_revocacion(cx, revocar(c, CausaRevocacion.concesion_incorrecta, por, cx.ahora, motivo))
    return 1


# ----------------------------------------------------------------- la misma revelación, dicha por quien ve otros registros
def las_suyas(b: Borrador, elementos: Iterable[ElementoRef], revelacion: str, quien: QuienOrdena) -> list[Registro]:
    """Las registradas con ese id de contrato que constan para esa persona. Dos registros pueden decir el mismo nombre: una revelación
    que solo abrió los que no ve es otra, y no se le dice que está."""
    ids = {revelacion, *(c["revelacion_id"] for c in b.buscar(M.CONCESION, "elemento_clave", [clave_elemento(e) for e in elementos]))}
    return [n for i in sorted(ids) if (n := b.nodo(M.REVELACION, i)) is not None
            and json.loads(n["contenido"])["revelacion_id"] == revelacion and _consta(b, n, quien)]


def _consta(b: Borrador, revelacion: Registro, quien: QuienOrdena) -> bool:
    """¿Ve algún registro de cada nombre, y todo lo demás, de lo que abrió?"""
    for c in b.buscar(M.CONCESION, "revelacion_id", [revelacion["id"]]):
        tipo, ident, _ = c["elemento_clave"].split("|")
        etiqueta = ETIQUETA_DE[TipoElemento(tipo)]
        abiertos = c.get("registros") or ([] if etiqueta in (M.NOMBRE, M.DESCRIPCION) else [ident])
        if abiertos and not any(quien.ve(etiqueta, i) for i in abiertos):
            return False
    return True


def _identidad(cx: Contexto, r: Revelacion, registros: Mapping[str, list[str]], previa: Registro | None) -> tuple[str, str | None]:
    """El id con que se guarda y, si no es el del contrato, el de su serie de generaciones. Si revela algún nombre o descripción entran
    siempre en él los registros que abre, que pueden ser varios con la misma clave: hacerlo solo cuando otra persona ya ha revelado
    otro delataría que lo hay."""
    if not registros:
        return r.revelacion_id, None
    ident = derive_id("rev", cx.vault, r.revelacion_id, *sorted(i for suyos in registros.values() for i in suyos))
    return ident, previa["base_id"] if previa is not None else ident


def _repetirla_es_otra_orden(b: Borrador, revelacion: str, quien: QuienOrdena) -> bool:
    """¿Concede alguna cita que alguien cerró después con su fragmento o su documento, o solo la dio la regla? Esto último, esté cerrado algo o
    no: que lo ordene una persona tiene que constar, para que cuente como suya si después se cierra. Si algo está denegado o sin clasificar, y
    quien ordena lo ve, no: no se revela."""
    vivas = efectivas(b, b.buscar(M.CONCESION, "revelacion_id", [revelacion]))
    if any(concedida_en(b, c) == DE_LA_REGLA for c in vivas):
        return not any(x["nivel"] in _NO_SE_REVELA for c in vivas for x in registros_del_elemento(b, c.elemento)
                       if quien.ve(ETIQUETA_DE[c.elemento.tipo], x["id"]))
    return any(vuelta_a_cerrar(b, e, concedida_en(b, c)) for c in vivas
               if c.elemento.tipo == TipoElemento.evidencia and (e := b.nodo(M.EVIDENCIA, c.elemento.id)) is not None)


def generacion_libre(b: Borrador, ambito_id: str, elementos: Sequence[ElementoRef], destinatario: Destinatario, session_id: str | None,
                     lectores: Sequence[ContextoLector] | None = None) -> tuple[int | None, str | None]:
    """La generación con la que esa persona puede revelar esto y la revocación que debe citar; (None, None) si ya hay una suya
    vigente que concede algo. Si concede una cita que alguien ha vuelto a cerrar desde entonces, o solo la dio la regla, la misma generación:
    repetirla es otra orden. Lo que otra persona reveló y ella no ve, ni cuenta ni se le dice."""
    quien, n, cita = QuienOrdena(b, lectores), 0, None
    while hay := las_suyas(b, elementos, revelacion_id(b.vault_id, ambito_id, elementos, destinatario, session_id, generacion=n), quien):
        for x in hay:
            concesiones = concesiones_de(b, x["id"])
            revocadas = _revocaciones_de(b, concesiones)
            if x["estado"] == "vigente" and len(revocadas) < len(concesiones):
                return (n, revelacion_de(x).tras_revocacion) if _repetirla_es_otra_orden(b, x["id"], quien) else (None, None)
            registros = b.buscar(M.REVELACION, "revoca_a", [x["id"]])
            cita = registros[0]["id"] if registros else revocadas[0].revocacion_id if revocadas else cita
        n += 1
    return n, cita


# ----------------------------------------------------------------- comprobaciones
def _comprobar_elementos(cx: Contexto, r: Revelacion, cadena: list[str], quien: QuienOrdena) -> dict[str, list[str]]:
    """Solo cuenta, y solo se revela, lo que ve quien ordena: lo demás es para esa persona como si no estuviera publicado. Devuelve, de
    cada nombre o descripción, los registros que se revelan."""
    suyos = {}
    for e in r.elementos:
        if e.tipo in (TipoElemento.atributo, TipoElemento.relacion):
            raise NoAplicable(INDEBIDA, "una afirmación publicada se revela con el tipo «afirmacion»: una concesión de "
                              "otro tipo no la abriría", e.id)
        etiqueta, todos = ETIQUETA_DE.get(e.tipo), registros_del_elemento(cx.b, e)
        registros = [x for x in todos if quien.ve(etiqueta, x["id"])]                                 # type: ignore[arg-type]
        if not registros:
            raise NoAplicable(INDEBIDA, "el elemento no está publicado", e.id)
        propios = [x for x in registros if x["ambito_id"] in cadena]
        if not propios:
            raise NoAplicable(C.AISLAMIENTO_AMBITO, "el elemento pertenece a otro ámbito", e.id)
        if etiqueta == M.DESCRIPCION:                        # la que propone su fuente o, si no, la que se le enseña a quien ordena
            de_la_propuesta = {x["id"] for x in registros_propuestos(cx.b, cx.b.nodo(M.PROPUESTA, r.propuesta_id) or {}, e)}
            propios = [x for x in propios if x["id"] in de_la_propuesta] if r.propuesta_id else [
                quien.descripcion(propios, cadena)]                                                   # type: ignore[list-item]
            if not propios:
                raise NoAplicable(INDEBIDA, "el elemento no está publicado", e.id)
        if any(x["nivel"] in _NO_SE_REVELA for x in propios):
            raise NoAplicable(INDEBIDA, "un elemento sin clasificar o denegado no se revela: antes hay que clasificarlo", e.id)
        cx.sin_unir |= {(etiqueta, x["id"]) for x in todos if x not in registros and x["ambito_id"] in cadena}      # type: ignore[misc]
        if etiqueta in (M.NOMBRE, M.DESCRIPCION):
            suyos[clave_elemento(e)] = sorted(x["id"] for x in propios)
        cx.nombradas |= {(etiqueta, x["id"]) for x in propios}                                        # type: ignore[misc]
    return suyos


def _ya_revelada(cx: Contexto, r: Revelacion, vigentes: list[Registro], quien: QuienOrdena) -> None:
    """La misma revelación no concede más si quien la dio no veía todo lo que ve quien la repite: decir que sí sería falso."""
    concedidos: dict[str, set[str]] = {}
    for c in cx.b.buscar(M.CONCESION, "revelacion_id", [n["id"] for n in vigentes]):
        if c.get("registros"):
            concedidos.setdefault(c["elemento_clave"], set()).update(c["registros"])
    cadena = cx.cadena(r.ambito_id)

    def pide(e: ElementoRef) -> list[Registro]:
        etiqueta = ETIQUETA_DE[e.tipo]
        rs = [x for x in registros_del_elemento(cx.b, e) if x["ambito_id"] in cadena and quien.ve(etiqueta, x["id"])]
        return [x for x in [quien.descripcion(rs, cadena)] if x is not None] if etiqueta == M.DESCRIPCION and not r.propuesta_id else rs
    if any(x["id"] not in concedidos[clave_elemento(e)] for e in r.elementos if clave_elemento(e) in concedidos for x in pide(e)):
        raise NoAplicable(INDEBIDA, "ya se reveló, pero no todo lo que ves con ese mismo nombre: revócala y vuelve a revelarlo", r.revelacion_id)


def _comprobar_sesion(cx: Contexto, r: Revelacion) -> None:
    if r.session_id is None:
        if cx.b.buscar(M.SESION, "ambito_id", [r.ambito_id]):
            raise NoAplicable(INDEBIDA, "el ámbito tiene sesiones: la revelación debe declarar la suya", r.revelacion_id)
    elif cx.b.nodo(M.SESION, r.session_id) is None:
        raise NoAplicable(INDEBIDA, "la sesión no está registrada", r.session_id)


def _comprobar_destinatario(cx: Contexto, r: Revelacion, cadena: list[str]) -> None:
    d = r.destinatario
    if d.tipo == TipoDestinatario.personaje:
        motivo = cx.disponible(d.id, cadena)
        if motivo:
            raise NoAplicable(*motivo, d.id)
    elif d.tipo == TipoDestinatario.grupo:
        g = cx.b.nodo(M.GRUPO, d.id)
        if g is None or g["estado"] != "vigente":
            raise NoAplicable(INDEBIDA, "el grupo no está registrado o no está vigente", d.id)
        if g["ambito_id"] != r.ambito_id:
            raise NoAplicable(C.AISLAMIENTO_AMBITO, "el grupo es de otro ámbito", d.id)


def _comprobar_generacion(cx: Contexto, r: Revelacion, quien: QuienOrdena) -> Registro | None:
    """`tras_revocacion` debe existir y revocar la generación INMEDIATAMENTE anterior de esta misma
    revelación (obligación de B06, §9.3). Devuelve esa generación."""
    if r.generacion == 0:
        return None
    registro = cx.b.nodo(M.REVELACION, r.tras_revocacion) if prefijo_de(r.tras_revocacion) != "rvc" else None
    for n in las_suyas(cx.b, r.elementos, _id_generacion(r, r.generacion - 1), quien):
        if registro is not None and registro.get("revoca_a") == n["id"] or any(
                x.revocacion_id == r.tras_revocacion for x in _revocaciones_de(cx.b, concesiones_de(cx.b, n["id"]))):
            return n
    raise NoAplicable(INDEBIDA, "la revocación citada no existe o no corresponde a la generación anterior de esta "
                      "revelación", r.tras_revocacion)


def _anterior(cx: Contexto, r: Revelacion, ident: str) -> Revelacion:
    n = cx.b.nodo(M.REVELACION, ident)
    if n is None or n["ambito_id"] != r.ambito_id or not _consta(cx.b, n, quien_ordena(cx)):
        raise NoAplicable(INDEBIDA, "la revelación anterior no existe en este ámbito", ident)
    if n["estado"] != "vigente" or n.get("revoca_a"):
        raise NoAplicable(INDEBIDA, "la revelación anterior ya no está vigente", ident)
    return revelacion_de(n)


# ----------------------------------------------------------------- aplicación
def aplicar(cx: Contexto, r: Revelacion, *, interna: bool = False) -> Efecto:
    """Registra una revelación y materializa (o revoca) sus concesiones. Repetirla no cambia nada, salvo que alguien haya cerrado después el
    fragmento o el documento de una cita que concede: entonces se la vuelve a abrir (`citas`); o que hasta ahora solo la hubiera dado la regla:
    desde entonces es de una persona. `interna`: la aplica la regla, no quien registra la sesión: cuenta todo lo publicado, lo vea esa persona
    o no."""
    if r.vault_id != cx.vault:
        raise NoAplicable(C.AISLAMIENTO_BOVEDA, "la revelación es de otra bóveda", r.revelacion_id)
    quien = QuienOrdena(cx.b, None) if interna else quien_ordena(cx)
    suyas = las_suyas(cx.b, r.elementos, r.revelacion_id, quien)
    if suyas:
        vigentes = [n for n in suyas if n["estado"] == "vigente"]
        if not vigentes:
            raise NoAplicable(INDEBIDA, "esta revelación fue corregida o revocada: revelar de nuevo exige otra "
                              "generación que cite la revocación", r.revelacion_id)
        _ya_revelada(cx, r, vigentes, quien)
        de_la_regla = r.procedencia == ProcedenciaRevelacion.regla_sesion_compartida      # aplicada por ella, o dicho en su nombre
        otra_vez = [] if de_la_regla else [n["id"] for n in vigentes if _repetirla_es_otra_orden(cx.b, n["id"], quien)]
        for i in otra_vez:                                   # ordenarla ahora cuenta desde ahora, y como de una persona
            cx.b.cambiar(M.REVELACION, i, repetida_en=cx.revision + 1)
        return Efecto(aplicadas=int(bool(otra_vez)), guardada=vigentes[0]["id"])
    if r.estado != EstadoRevelacion.vigente:
        raise NoAplicable(INDEBIDA, "una revelación nueva se registra vigente", r.revelacion_id)
    if (r.procedencia == ProcedenciaRevelacion.regla_sesion_compartida) and not interna:
        raise NoAplicable(INDEBIDA, "solo el escritor aplica la regla de sesión compartida", r.revelacion_id)
    ambito = ambito_ref(cx.b, r.ambito_id)
    if ambito is None or ambito.nivel not in AMBITOS_PARTICULARES:
        raise NoAplicable(C.AISLAMIENTO_AMBITO, "una revelación pertenece a una campaña o partida registrada", r.ambito_id)
    cadena = cx.cadena(r.ambito_id)
    r = r.model_copy(update={"miembros_materializados": []})      # los fija el escritor, nunca quien la pide

    if r.revoca_a is not None:
        previa = _anterior(cx, r, r.revoca_a)
        if ({clave_elemento(e) for e in previa.elementos}, previa.destinatario, previa.session_id) != \
                ({clave_elemento(e) for e in r.elementos}, r.destinatario, r.session_id):
            raise NoAplicable(INDEBIDA, "el registro de revocación no describe la revelación que revoca", r.revoca_a)
        n = _anular(cx, previa, CausaRevocacion.revelacion_revocada, r.concedida_por, r.motivo_es or "revelación revocada")
        _guardar_revelacion(cx, r)
        return Efecto(aplicadas=1, revocadas=n)

    registros = _comprobar_elementos(cx, r, cadena, quien)
    _comprobar_sesion(cx, r)
    _comprobar_destinatario(cx, r, cadena)
    ident, serie = _identidad(cx, r, registros, _comprobar_generacion(cx, r, quien))
    propuesta = cx.b.nodo(M.PROPUESTA, r.propuesta_id) if r.propuesta_id else None
    if r.propuesta_id and (propuesta is None or propuesta["estado"] != "pendiente" or propuesta["ambito_id"] != r.ambito_id):
        raise NoAplicable(INDEBIDA, "la propuesta no existe, ya está resuelta o es de otro ámbito", r.propuesta_id)
    revocadas = 0
    if r.corrige_a is not None:
        revocadas = _anular(cx, _anterior(cx, r, r.corrige_a), CausaRevocacion.revelacion_corregida, r.concedida_por,
                            r.motivo_es or "revelación corregida")
    res = materializar_concesiones(r, sesion_de(cx, r.session_id), membresias_de(cx, r.ambito_id), cx.ahora)
    if res.pendiente:
        raise NoAplicable(INDEBIDA, f"no hay a quién revelar ({res.pendiente})", r.revelacion_id)
    _guardar_revelacion(cx, r.model_copy(update={"miembros_materializados": res.beneficiarios}), ident, serie)
    abre: dict[str, list[str]] = {}
    dichas: dict[str, str | None] = {}
    for e in r.elementos:
        suyos = [x for i in registros.get(clave_elemento(e)) or [e.id] if (x := cx.b.nodo(ETIQUETA_DE[e.tipo], i)) is not None]
        abre[clave_elemento(e)] = [f"{x['id']} {n}" for x in suyos if (n := quien.nivel_al_abrir(cx.b, ETIQUETA_DE[e.tipo], x))]
        if ETIQUETA_DE[e.tipo] == M.AFIRMACION:
            dichas |= {clave_elemento(e): al_revelar(cx.b, quien, x, quien.nivel_al_abrir(cx.b, M.AFIRMACION, x)) for x in suyos}
    for c in res.concesiones:
        if serie is not None:
            c = Concesion.model_validate({**c.model_dump(), "revelacion_id": ident,
                                          "concesion_id": concesion_id(ident, c.elemento, c.beneficiario)})
        guardar_concesion(cx, c, registros.get(clave_elemento(c.elemento)), niveles=abre[clave_elemento(c.elemento)],
                          dichas=dichas.get(clave_elemento(c.elemento)))
    if propuesta is not None:
        cx.b.cambiar(M.PROPUESTA, propuesta["id"], estado="aplicada", motivo_no_aplicada=None, revelacion_id=ident)
    return Efecto(aplicadas=1, concesiones=len(res.concesiones), revocadas=revocadas, guardada=ident)


def registro_de_revocacion(cx: Contexto, ident: str, por: str, motivo: str) -> Revelacion:
    n = cx.b.nodo(M.REVELACION, ident)
    if n is None or not _consta(cx.b, n, quien_ordena(cx)):  # la de otra persona, de algo que quien ordena no ve
        raise NoAplicable(INDEBIDA, "la revelación no existe", ident)
    r = revelacion_de(n)
    datos = dict(vault_id=r.vault_id, ambito_id=r.ambito_id, elementos=r.elementos, destinatario=r.destinatario,
                 session_id=r.session_id, revoca_a=ident)
    return Revelacion(schema_version=CONTRACT_VERSION, revelacion_id=revelacion_id(**datos), session_order=r.session_order,
                      concedida_por=por, fuente=FuenteRevelacion(nota_es=motivo), procedencia=ProcedenciaRevelacion.manual,
                      registrada_en=cx.ahora, motivo_es=motivo, **datos)


# ----------------------------------------------------------------- propuestas y regla automática
def destinatario_de(p: Registro) -> Destinatario | None:
    """Destinatario resuelto de una propuesta guardada, o None."""
    if not p["destinatario_resuelto"]:
        return None
    return Destinatario(tipo=TipoDestinatario(p["destinatario_tipo"]), id=p.get("destinatario_id"))


def _destinatarios(d: Destinatario, sesion: Sesion, membresias: list[Membresia]) -> list[str]:
    if d.tipo == TipoDestinatario.personaje:
        return [d.id]
    if d.tipo == TipoDestinatario.grupo:
        return sorted({m.personaje_id for m in membresias if m.grupo_id == d.id and m.cubre(sesion.orden)})
    return sorted(sesion.participantes_autorizados)


def quien_lo_recibe(cx: Contexto, c: Concesion) -> ContextoLector:
    """La perspectiva de a quien se le reveló, cuando ya puede leerlo."""
    tope = TopeSesion(estado="no_aplica") if c.desde_sesion_orden is None else TopeSesion(estado="valor", valor=c.desde_sesion_orden)
    es_personaje = c.beneficiario.tipo == TipoBeneficiario.personaje
    return _miembro(cx, c.ambito_id, None if es_personaje else c.beneficiario.id, c.beneficiario.id if es_personaje else None, tope)


def _miembro(cx: Contexto, ambito_id: str, usuario: str | None, personaje: str | None, tope: TopeSesion) -> ContextoLector:
    return contexto_lector(cx.b, ambito_id, usuario_id=usuario or derive_id("usr", cx.vault, "regla", personaje or ""),
                           acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=personaje, topes={ambito_id: tope},
                           pertenencias=[i for i in cx.cadena(ambito_id) if ambito_ref(cx.b, i).nivel in AMBITOS_PARTICULARES])


def _ven_el_cierre(cx: Contexto, elementos: list[ElementoRef], personajes: list[str], sesion: Sesion) -> bool:
    """Decide con la función única de visibilidad, desde la perspectiva de cada destinatario en esa sesión."""
    tope = TopeSesion(estado="valor", valor=sesion.orden)
    return all(cierre_visible(cx.b, elementos, _miembro(cx, sesion.ambito_id, None, personaje, tope)) for personaje in personajes)


def evaluar_propuesta(cx: Contexto, propuesta_id: str) -> Efecto:
    """Aplica la regla de sesión compartida a una propuesta pendiente; si no procede, guarda el motivo."""
    p = cx.b.nodo(M.PROPUESTA, propuesta_id)
    if p is None or p["estado"] != "pendiente":
        return Efecto()
    ambito = cx.b.nodo(M.AMBITO, p["ambito_id"])
    boveda = cx.b.nodo(M.BOVEDA, cx.vault) or {}
    sesion = sesion_de(cx, p.get("session_id"))
    if sesion is not None and sesion.ambito_id != p["ambito_id"]:
        sesion = None
    membresias = membresias_de(cx, p["ambito_id"])
    elementos = [ElementoRef.model_validate_json(e) for e in p["elementos"]]
    registros = [[r for r in registros_propuestos(cx.b, p, e) if r["ambito_id"] in cx.cadena(p["ambito_id"])]
                 for e in elementos]
    publicados = p["elementos_publicados"] and all(registros)
    destinatario = destinatario_de(p)
    # Ni lo que alguien cerró por su nombre, sea al nivel que sea: eso solo lo revela una persona.
    libres = not any(la_cerro_alguien(cx.b, r) for rs in registros for r in rs)
    cierre = bool(publicados and libres and sesion is not None and destinatario is not None and
                  _ven_el_cierre(cx, elementos, _destinatarios(destinatario, sesion, membresias), sesion))
    resultado = evaluar_regla_sesion_compartida(CondicionesRegla(
        interruptor_activado=bool(ambito and ambito.get("regla_activada")),
        precision_medida=boveda.get("precision_regla"),
        # El DTO exige un destinatario aunque no esté resuelto; la función no lo mira en ese caso.
        destinatario=destinatario or Destinatario(tipo=TipoDestinatario.participantes_sesion),
        destinatario_resuelto=destinatario is not None, comunicacion=p["comunicacion"],
        decision=Decision.model_validate_json(p["decision"]), evidencia_anclada_en_sesion=p["evidencia_anclada_en_sesion"],
        niveles_elementos=[n for rs in registros for r in rs for n in (
            NivelVisibilidad(r["nivel"]), *(x for _, x in cerrado_siendo_una(cx.b, r)))] or [None],
        elementos_publicados=bool(publicados), cierre_visible_para_todos=cierre), sesion, membresias)
    if not resultado.aplicar:
        motivo = resultado.motivo_no_aplicada
        if not publicados and motivo == MotivoNoAplicada.nivel_no_admisible:
            motivo = MotivoNoAplicada.elemento_no_publicado          # sin publicar no tiene nivel
        cx.b.cambiar(M.PROPUESTA, propuesta_id, motivo_no_aplicada=motivo.value)
        return Efecto()
    r = revelacion_de_propuesta(cx, p, ProcedenciaRevelacion.regla_sesion_compartida, CONCEDIDA_POR_REGLA)
    if ya := las_suyas(cx.b, elementos, r.revelacion_id, QuienOrdena(cx.b, None)):
        # Ya se reveló (o se reveló y una persona lo revocó): la regla nunca lo repite.
        cx.b.cambiar(M.PROPUESTA, propuesta_id, estado="aplicada", motivo_no_aplicada=None, revelacion_id=ya[0]["id"])
        return Efecto()
    try:
        return aplicar(cx, r, interna=True)
    except NoAplicable:                                              # p. ej. el personaje fue retirado
        cx.b.cambiar(M.PROPUESTA, propuesta_id,
                     motivo_no_aplicada=MotivoNoAplicada.destinatarios_no_autorizados.value)
        return Efecto()


def revelacion_de_propuesta(cx: Contexto, p: Registro, procedencia: ProcedenciaRevelacion, por: str) -> Revelacion:
    destinatario = destinatario_de(p)
    if destinatario is None:
        raise NoAplicable(INDEBIDA, "la propuesta no tiene destinatario resuelto: revélalo manualmente", p["id"])
    if not p["elementos_publicados"]:
        raise NoAplicable(INDEBIDA, "algún elemento de la propuesta no está publicado", p["id"])
    elementos = [ElementoRef.model_validate_json(e) for e in p["elementos"]]
    sid = p.get("session_id")
    return Revelacion(
        schema_version=CONTRACT_VERSION, vault_id=cx.vault, ambito_id=p["ambito_id"], elementos=elementos,
        revelacion_id=revelacion_id(cx.vault, p["ambito_id"], elementos, destinatario, sid), destinatario=destinatario,
        session_id=sid, session_order=p.get("session_order"), concedida_por=por,
        fuente=FuenteRevelacion(evidence_ids=p["evidencias"]), procedencia=procedencia, propuesta_id=p["id"],
        registrada_en=cx.ahora)


def reevaluar_sesion(cx: Contexto, session_id: str) -> Efecto:
    """Todas sus propuestas; lo que devuelve, y va al recibo, solo cuenta las que ve quien la registra."""
    total, quien = Efecto(), quien_ordena(cx)
    for p in cx.b.buscar(M.PROPUESTA, "session_id", [session_id]):
        e = evaluar_propuesta(cx, p["id"])
        if not quien.ve_propuesta(p):
            continue
        total = Efecto(total.aplicadas + e.aplicadas, total.concesiones + e.concesiones, total.revocadas + e.revocadas)
    return total


def hay_concesiones(cx: Contexto, claves: Iterable[str], quien: QuienOrdena | None = None) -> bool:
    """`quien`: solo las que constan para esa persona; de otra, lo que se le responda la delataría."""
    return bool(efectivas(cx.b, que_constan(cx.b, claves, quien)))


def que_constan(b: Borrador, claves: Iterable[str], quien: QuienOrdena | None = None) -> list[Registro]:
    """Las concesiones de esos elementos, valgan o no."""
    def consta(c: Registro) -> bool:
        a_quien, r = b.nodo(M.ENTIDAD, c["beneficiario_id"]), b.nodo(M.REVELACION, c["revelacion_id"])
        return quien is None or ((a_quien is None or quien.ve(M.ENTIDAD, a_quien["id"])) and (r is None or _consta(b, r, quien)))
    return [c for c in b.buscar(M.CONCESION, "elemento_clave", claves) if consta(c)]
