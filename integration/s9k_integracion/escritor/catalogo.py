"""Catálogo de ámbitos, sesiones, grupos y membresías, e interruptor de la regla automática.

Es la ÚNICA fuente de la cadena de ámbitos: ni un lote ni un cliente la fijan. Editar una sesión,
un grupo o una membresía después de materializar no cambia ninguna concesión ya hecha.
"""
from __future__ import annotations

from typing import Any, Mapping

from pydantic import ValidationError

from s9k_contrato.comun import AMBITOS_PARTICULARES, AmbitoRef
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.publicacion import (
    PRECISION_MINIMA_REGLA_AUTOMATICA,
    Grupo,
    Membresia,
    Sesion,
    comprobar_membresias,
)
from s9k_contrato.web import ContextoLector

from . import modelo as M
from .contexto import Contexto, NoAplicable, ambito_ref, volcar
from .quien import quien_ordena
from .revelaciones import Efecto, membresias_de, reevaluar_sesion
from .visto import comprobar_registro

CATALOGO = "CATALOGO_INCOHERENTE"
YA_EXISTE = "AMBITO_YA_REGISTRADO"


def _boveda(cx: Contexto, vault_id: str, objeto: str) -> None:
    if vault_id != cx.vault:
        raise NoAplicable(C.AISLAMIENTO_BOVEDA, "el registro es de otra bóveda", objeto)


def _particular(cx: Contexto, ambito_id: str) -> list[str]:
    a = ambito_ref(cx.b, ambito_id)
    if a is None or a.nivel not in AMBITOS_PARTICULARES:
        raise NoAplicable(CATALOGO, "sesiones, grupos y membresías son de una campaña o partida registrada", ambito_id)
    return cx.cadena(ambito_id)


def registrar_ambito(cx: Contexto, a: AmbitoRef, nombre: str, por: str, *, renombrar: bool = True) -> None:
    """Sin `renombrar`, dar de alta uno que ya existe con el nombre escrito de otra forma lo dice en vez de cambiarlo."""
    _boveda(cx, a.vault_id, a.ambito_id)
    raiz = cx.asegurar_raiz()
    actual = ambito_ref(cx.b, a.ambito_id)
    if actual is not None:
        if a.ambito_id != raiz and actual != a:
            raise NoAplicable(CATALOGO, "el ámbito ya existe con otro nivel u otra cadena: moverlo es una migración",
                              a.ambito_id)
        if not renombrar and (ya := cx.b.nodo(M.AMBITO, a.ambito_id)["nombre"]) != nombre:
            raise NoAplicable(YA_EXISTE, f"ese ámbito ya está registrado como «{ya}»: no se cambia su nombre", a.ambito_id)
        cx.b.cambiar(M.AMBITO, a.ambito_id, nombre=nombre)
        return
    padre = ambito_ref(cx.b, a.cadena[-1]) if a.cadena else None
    if padre is None or [*padre.cadena, padre.ambito_id] != list(a.cadena):
        raise NoAplicable(CATALOGO, "la cadena del ámbito no es la de su padre en el catálogo", a.ambito_id)
    niveles = {i: ambito_ref(cx.b, i).nivel for i in a.cadena} | {a.ambito_id: a.nivel}
    try:                                                     # misma regla de cadena que la lectura
        ContextoLector(vault_id=cx.vault, ambito_activo_id=a.ambito_id, cadena_ambitos=a.cadena, niveles_ambito=niveles)
    except ValidationError as e:
        raise NoAplicable(CATALOGO, f"cadena de ámbitos no admitida: {e.errors()[0]['msg']}", a.ambito_id) from e
    cx.b.crear(M.AMBITO, a.ambito_id, nivel_ambito=a.nivel.value, cadena=list(a.cadena), padre_id=a.cadena[-1],
               nombre=nombre, regla_activada=False, registrado_por=por, registrado_en=cx.instante)


def registrar_sesion(cx: Contexto, s: Sesion, *, vista: Mapping[str, Any] | None = None) -> Efecto:
    """Alta o edición. Después se reevalúan las propuestas pendientes de esa sesión (§5.6.3)."""
    _boveda(cx, s.vault_id, s.session_id)
    comprobar_registro(cx, vista, s.session_id, lambda: [
        cx.b.nodo(M.SESION, s.session_id),
        *(p for p in cx.b.buscar(M.PROPUESTA, "session_id", [s.session_id])
          if quien_ordena(cx, vista["revision"]).ve_propuesta(p))])                                   # type: ignore[index]
    cadena = _particular(cx, s.ambito_id)
    for p in s.participantes_autorizados:
        motivo = cx.disponible(p, cadena)
        if motivo:
            raise NoAplicable(*motivo, p)
    props = dict(ambito_id=s.ambito_id, orden=s.orden, titulo=s.titulo, compartida=s.compartida, contenido=volcar(s))
    if cx.b.nodo(M.SESION, s.session_id) is None:
        cx.b.crear(M.SESION, s.session_id, **props)
    else:
        cx.b.cambiar(M.SESION, s.session_id, **props)
    return reevaluar_sesion(cx, s.session_id)


def registrar_grupo(cx: Contexto, g: Grupo) -> None:
    _boveda(cx, g.vault_id, g.grupo_id)
    _particular(cx, g.ambito_id)
    props = dict(ambito_id=g.ambito_id, nombre=g.nombre, estado=g.estado.value, contenido=volcar(g))
    if cx.b.nodo(M.GRUPO, g.grupo_id) is None:
        cx.b.crear(M.GRUPO, g.grupo_id, **props)
    else:
        cx.b.cambiar(M.GRUPO, g.grupo_id, **props)


def registrar_membresia(cx: Contexto, m: Membresia, *, vista: Mapping[str, Any] | None = None) -> None:
    _boveda(cx, m.vault_id, m.membresia_id)
    comprobar_registro(cx, vista, m.membresia_id, lambda: [cx.b.nodo(M.MEMBRESIA, m.membresia_id), cx.b.nodo(M.GRUPO, m.grupo_id)])
    cadena = _particular(cx, m.ambito_id)
    g = cx.b.nodo(M.GRUPO, m.grupo_id)
    if g is None or g["ambito_id"] != m.ambito_id:
        raise NoAplicable(C.AISLAMIENTO_AMBITO, "el grupo no está registrado en el ámbito de la membresía", m.grupo_id)
    motivo = cx.disponible(m.personaje_id, cadena)
    if motivo:
        raise NoAplicable(*motivo, m.personaje_id)
    otras = [x for x in membresias_de(cx, m.ambito_id) if x.membresia_id != m.membresia_id]
    try:
        comprobar_membresias([*otras, m])
    except ValueError as e:
        raise NoAplicable(CATALOGO, str(e), m.membresia_id) from e
    props = dict(ambito_id=m.ambito_id, grupo_id=m.grupo_id, personaje_id=m.personaje_id, estado=m.estado,
                 contenido=volcar(m))
    if cx.b.nodo(M.MEMBRESIA, m.membresia_id) is None:
        cx.b.crear(M.MEMBRESIA, m.membresia_id, **props)
    else:
        cx.b.cambiar(M.MEMBRESIA, m.membresia_id, **props)


def registrar_precision(cx: Contexto, precision: float, evaluador: str) -> None:
    """Precisión medida de `comunicacion = inequivoca`; la registra el evaluador independiente."""
    if not 0 <= precision <= 1:
        raise NoAplicable(CATALOGO, "la precisión va de 0 a 1")
    cx.asegurar_raiz()
    asegurar_boveda(cx)
    cx.b.cambiar(M.BOVEDA, cx.vault, precision_regla=float(precision), precision_por=evaluador, precision_en=cx.instante)


def activar_regla(cx: Contexto, ambito_id: str, activa: bool, por: str) -> None:
    _particular(cx, ambito_id)
    medida = (cx.b.nodo(M.BOVEDA, cx.vault) or {}).get("precision_regla")
    if activa and (medida is None or medida < PRECISION_MINIMA_REGLA_AUTOMATICA):
        raise NoAplicable("REGLA_SIN_PRECISION", "la regla automática exige una precisión medida de al menos el 98 %", ambito_id)
    cx.b.cambiar(M.AMBITO, ambito_id, regla_activada=activa, regla_por=por, regla_en=cx.instante)


def asegurar_boveda(cx: Contexto) -> None:
    if cx.b.nodo(M.BOVEDA, cx.vault) is None:
        cx.b.crear(M.BOVEDA, cx.vault, revision=0)
