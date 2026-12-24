"""Revelaciones, concesiones, revocaciones y regla automática (PROPUESTA §5.6.2-§5.6.3).

Historial: una revelación, una concesión o una revocación se añade; nunca se borra. De una
revelación solo cambia su `estado` (vigente -> corregida o revocada).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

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
    TipoDestinatario,
    evaluar_regla_sesion_compartida,
    materializar_concesiones,
    revelacion_id,
    revocar,
    revocar_en_cascada,
)
from s9k_contrato.web import AccesoBoveda, TopeSesion

from . import modelo as M
from .contexto import ETIQUETA_DE, Contexto, NoAplicable, ambito_ref, clave_elemento, volcar
from .estado import Registro
from .lectura import cierre_visible, contexto_lector, efectivas, registros_del_elemento, revelacion_de
from .quien import quien_ordena

INDEBIDA = C.REVELACION_INDEBIDA


@dataclass
class Efecto:
    aplicadas: int = 0
    concesiones: int = 0
    revocadas: int = 0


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


def _guardar_revelacion(cx: Contexto, r: Revelacion) -> None:
    cx.b.crear(M.REVELACION, r.revelacion_id, base_id=base_de(r), ambito_id=r.ambito_id, estado=r.estado.value,
               procedencia=r.procedencia.value, revoca_a=r.revoca_a, corrige_a=r.corrige_a, session_id=r.session_id,
               generacion=r.generacion, contenido=volcar(r), registrado_en=r.registrada_en.isoformat())


def guardar_concesion(cx: Contexto, c: Concesion, registros: list[str] | None = None) -> None:
    """`registros`: los que abre, si puede haber varios con esa clave (`lectura.la_abre`)."""
    cx.b.crear(M.CONCESION, c.concesion_id, elemento_clave=clave_elemento(c.elemento), registros=registros, revelacion_id=c.revelacion_id,
               beneficiario_id=c.beneficiario.id, ambito_id=c.ambito_id, desde_sesion_orden=c.desde_sesion_orden,
               contenido=volcar(c), registrado_en=c.registrada_en.isoformat())


def _guardar_revocacion(cx: Contexto, r: RevocacionConcesion) -> None:
    # id interno por concesión: hay como mucho una revocación por concesión
    cx.b.crear(M.REVOCACION, M.huella("revocacion", r.concesion_id), revocacion_id=r.revocacion_id,
               concesion_id=r.concesion_id, causa=r.causa.value, contenido=volcar(r),
               registrado_en=r.revocada_en.isoformat())


def concesiones_de(cx: Contexto, revelacion: str) -> list[Concesion]:
    return [Concesion.model_validate_json(r["contenido"]) for r in cx.b.buscar(M.CONCESION, "revelacion_id", [revelacion])]


def _revocaciones_de(cx: Contexto, concesiones: Iterable[Concesion]) -> list[RevocacionConcesion]:
    rs = (cx.b.nodo(M.REVOCACION, M.huella("revocacion", c.concesion_id)) for c in concesiones)
    return [RevocacionConcesion.model_validate_json(r["contenido"]) for r in rs if r is not None]


def _anular(cx: Contexto, anterior: Revelacion, causa: CausaRevocacion, por: str, motivo: str) -> int:
    concesiones = concesiones_de(cx, anterior.revelacion_id)
    nuevas = revocar_en_cascada(anterior, concesiones, _revocaciones_de(cx, concesiones), causa, por, cx.ahora, motivo)
    for r in nuevas:
        _guardar_revocacion(cx, r)
    estado = EstadoRevelacion.corregida if causa == CausaRevocacion.revelacion_corregida else EstadoRevelacion.revocada
    cx.b.cambiar(M.REVELACION, anterior.revelacion_id, estado=estado.value)
    return len(nuevas)


def revocar_concesion(cx: Contexto, concesion_id: str, por: str, motivo: str) -> int:
    """Anula UNA concesión incorrecta; las demás de su revelación siguen."""
    r = cx.b.nodo(M.CONCESION, concesion_id)
    if r is None:
        raise NoAplicable(INDEBIDA, "la concesión no existe", concesion_id)
    c = Concesion.model_validate_json(r["contenido"])
    if _revocaciones_de(cx, [c]):
        return 0
    _guardar_revocacion(cx, revocar(c, CausaRevocacion.concesion_incorrecta, por, cx.ahora, motivo))
    return 1


# ----------------------------------------------------------------- comprobaciones
def _comprobar_elementos(cx: Contexto, r: Revelacion, cadena: list[str]) -> dict[str, list[str]]:
    """Solo cuenta, y solo se revela, lo que ve quien ordena: lo demás es para esa persona como si no estuviera publicado. Devuelve, de
    cada nombre o descripción, los registros que se revelan."""
    quien, suyos = quien_ordena(cx), {}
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
        if any(x["nivel"] in (NivelVisibilidad.pendiente_clasificacion.value, NivelVisibilidad.denegado.value)
               for x in propios):
            raise NoAplicable(INDEBIDA, "un elemento sin clasificar o denegado no se revela: antes hay que clasificarlo", e.id)
        cx.sin_unir |= {(etiqueta, x["id"]) for x in todos if x not in registros}                     # type: ignore[misc]
        if etiqueta in (M.NOMBRE, M.DESCRIPCION):
            suyos[clave_elemento(e)] = sorted(x["id"] for x in propios)
    return suyos


def _ya_revelada(cx: Contexto, r: Revelacion) -> None:
    """La misma revelación no concede más si quien la dio no veía todo lo que ve quien la repite: decir que sí sería falso."""
    concedidos = {c["elemento_clave"]: set(c["registros"])
                  for c in cx.b.buscar(M.CONCESION, "revelacion_id", [r.revelacion_id]) if c.get("registros")}
    elementos = [e for e in r.elementos if clave_elemento(e) in concedidos]
    cadena, quien = cx.cadena(r.ambito_id), quien_ordena(cx)
    if any(x["id"] not in concedidos[clave_elemento(e)] and x["ambito_id"] in cadena and quien.ve(ETIQUETA_DE[e.tipo], x["id"])
           for e in elementos for x in registros_del_elemento(cx.b, e)):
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


def _comprobar_generacion(cx: Contexto, r: Revelacion) -> None:
    """`tras_revocacion` debe existir y revocar la generación INMEDIATAMENTE anterior de esta misma
    revelación (obligación de B06, §9.3)."""
    if r.generacion == 0:
        return
    anterior = _id_generacion(r, r.generacion - 1)
    if prefijo_de(r.tras_revocacion) == "rvc":
        revocada = next((c.revelacion_id for c in concesiones_de(cx, anterior)
                         for x in _revocaciones_de(cx, [c]) if x.revocacion_id == r.tras_revocacion), None)
    else:
        registro = cx.b.nodo(M.REVELACION, r.tras_revocacion)
        revocada = registro.get("revoca_a") if registro is not None else None
    if revocada != anterior or cx.b.nodo(M.REVELACION, anterior) is None:
        raise NoAplicable(INDEBIDA, "la revocación citada no existe o no corresponde a la generación anterior de esta "
                          "revelación", r.tras_revocacion)


def _anterior(cx: Contexto, r: Revelacion, ident: str) -> Revelacion:
    n = cx.b.nodo(M.REVELACION, ident)
    if n is None or n["ambito_id"] != r.ambito_id:
        raise NoAplicable(INDEBIDA, "la revelación anterior no existe en este ámbito", ident)
    if n["estado"] != "vigente" or n.get("revoca_a"):
        raise NoAplicable(INDEBIDA, "la revelación anterior ya no está vigente", ident)
    return revelacion_de(n)


# ----------------------------------------------------------------- aplicación
def aplicar(cx: Contexto, r: Revelacion, *, interna: bool = False) -> Efecto:
    """Registra una revelación y materializa (o revoca) sus concesiones. Repetirla no cambia nada."""
    if r.vault_id != cx.vault:
        raise NoAplicable(C.AISLAMIENTO_BOVEDA, "la revelación es de otra bóveda", r.revelacion_id)
    existente = cx.b.nodo(M.REVELACION, r.revelacion_id)
    if existente is not None:
        if existente["estado"] != "vigente":
            raise NoAplicable(INDEBIDA, "esta revelación fue corregida o revocada: revelar de nuevo exige otra "
                              "generación que cite la revocación", r.revelacion_id)
        _ya_revelada(cx, r)
        return Efecto()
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

    registros = _comprobar_elementos(cx, r, cadena)
    _comprobar_sesion(cx, r)
    _comprobar_destinatario(cx, r, cadena)
    _comprobar_generacion(cx, r)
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
    _guardar_revelacion(cx, r.model_copy(update={"miembros_materializados": res.beneficiarios}))
    for c in res.concesiones:
        guardar_concesion(cx, c, registros.get(clave_elemento(c.elemento)))
    if propuesta is not None:
        cx.b.cambiar(M.PROPUESTA, propuesta["id"], estado="aplicada", motivo_no_aplicada=None, revelacion_id=r.revelacion_id)
    return Efecto(aplicadas=1, concesiones=len(res.concesiones), revocadas=revocadas)


def registro_de_revocacion(cx: Contexto, ident: str, por: str, motivo: str) -> Revelacion:
    n = cx.b.nodo(M.REVELACION, ident)
    if n is None:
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


def _ven_el_cierre(cx: Contexto, elementos: list[ElementoRef], personajes: list[str], sesion: Sesion) -> bool:
    """Decide con la función única de visibilidad, desde la perspectiva de cada destinatario en esa sesión."""
    cadena = cx.cadena(sesion.ambito_id)
    pertenencias = [i for i in cadena if ambito_ref(cx.b, i).nivel in AMBITOS_PARTICULARES]
    for personaje in personajes:
        ctx = contexto_lector(cx.b, sesion.ambito_id, usuario_id=derive_id("usr", cx.vault, "regla", personaje),
                              acceso_boveda=AccesoBoveda.miembro, pertenencias=pertenencias, personaje_activo_id=personaje,
                              topes={sesion.ambito_id: TopeSesion(estado="valor", valor=sesion.orden)})
        if not cierre_visible(cx.b, elementos, ctx):
            return False
    return True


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
    registros = [[r for r in registros_del_elemento(cx.b, e) if r["ambito_id"] in cx.cadena(p["ambito_id"])]
                 for e in elementos]
    publicados = p["elementos_publicados"] and all(registros)
    destinatario = destinatario_de(p)
    cierre = bool(publicados and sesion is not None and destinatario is not None and
                  _ven_el_cierre(cx, elementos, _destinatarios(destinatario, sesion, membresias), sesion))
    resultado = evaluar_regla_sesion_compartida(CondicionesRegla(
        interruptor_activado=bool(ambito and ambito.get("regla_activada")),
        precision_medida=boveda.get("precision_regla"),
        # El DTO exige un destinatario aunque no esté resuelto; la función no lo mira en ese caso.
        destinatario=destinatario or Destinatario(tipo=TipoDestinatario.participantes_sesion),
        destinatario_resuelto=destinatario is not None, comunicacion=p["comunicacion"],
        decision=Decision.model_validate_json(p["decision"]), evidencia_anclada_en_sesion=p["evidencia_anclada_en_sesion"],
        niveles_elementos=[NivelVisibilidad(r["nivel"]) for rs in registros for r in rs] or [None],
        elementos_publicados=bool(publicados), cierre_visible_para_todos=cierre), sesion, membresias)
    if not resultado.aplicar:
        motivo = resultado.motivo_no_aplicada
        if not publicados and motivo == MotivoNoAplicada.nivel_no_admisible:
            motivo = MotivoNoAplicada.elemento_no_publicado          # sin publicar no tiene nivel
        cx.b.cambiar(M.PROPUESTA, propuesta_id, motivo_no_aplicada=motivo.value)
        return Efecto()
    r = revelacion_de_propuesta(cx, p, ProcedenciaRevelacion.regla_sesion_compartida, CONCEDIDA_POR_REGLA)
    if cx.b.nodo(M.REVELACION, r.revelacion_id) is not None:
        # Ya se reveló (o se reveló y una persona lo revocó): la regla nunca lo repite.
        cx.b.cambiar(M.PROPUESTA, propuesta_id, estado="aplicada", motivo_no_aplicada=None, revelacion_id=r.revelacion_id)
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
    total = Efecto()
    for p in cx.b.buscar(M.PROPUESTA, "session_id", [session_id]):
        e = evaluar_propuesta(cx, p["id"])
        total = Efecto(total.aplicadas + e.aplicadas, total.concesiones + e.concesiones, total.revocadas + e.revocadas)
    return total


def hay_concesiones(cx: Contexto, claves: Iterable[str]) -> bool:
    return bool(efectivas(cx.b, cx.b.buscar(M.CONCESION, "elemento_clave", claves)))
