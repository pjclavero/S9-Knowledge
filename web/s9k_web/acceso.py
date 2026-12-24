"""Quién lee y desde dónde. TODO se calcula en el servidor (PROPUESTA §5.7, §9.3).

Del cliente llega una `Seleccion` (ámbito, personaje, sesión, «ver como»): se valida contra lo que la
cuenta tiene concedido y nunca amplía nada. La cadena de ámbitos y sus niveles salen del catálogo
publicado; permisos, pertenencias, vínculos y topes, del `Directorio` (lo implementará la
administración, con la autenticación).

La perspectiva de un personaje se construye SOLO con datos del personaje, tanto si lee quien lo encarna
como si se adopta con «ver como»: por eso las dos proyecciones son la misma.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Mapping, Protocol

from pydantic import ValidationError

from s9k_contrato.comun import AMBITOS_PARTICULARES, NivelAmbito
from s9k_contrato.ids import ambito_raiz, prefijo_de, vault_de
from s9k_contrato.web import AccesoBoveda, ContextoLector, Permiso, TopeSesion
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.lectura import cadena_del_catalogo, contexto_lector

from .errores import NoEncontrado, PeticionInvalida, SinPermiso
from .instantanea import Instantanea

#: Permisos que permiten adoptar la perspectiva de un personaje de ese ámbito.
PERMISOS_VER_COMO = frozenset({Permiso.dirigir, Permiso.administrar})


@dataclass(frozen=True)
class Cuenta:
    """Lo que una persona tiene concedido en una bóveda. `topes`: última sesión que puede ver en cada eje,
    fijada por la dirección; un eje sin tope queda cerrado (nunca se supone un número)."""

    usuario_id: str
    acceso: AccesoBoveda = AccesoBoveda.miembro
    pertenencias: frozenset[str] = frozenset()
    permisos: Mapping[str, frozenset[Permiso]] = field(default_factory=dict)
    topes: Mapping[str, int] = field(default_factory=dict)
    personajes: frozenset[str] = frozenset()          # vínculos usuario-personaje vigentes


@dataclass(frozen=True)
class Perspectiva:
    """Lo que el servidor sabe de un personaje: el ámbito en que se juega y sus topes de sesión."""

    personaje_id: str
    ambito_id: str
    topes: Mapping[str, int] = field(default_factory=dict)


class Directorio(Protocol):
    def es_publica(self, vault_id: str) -> bool: ...

    def cuenta(self, vault_id: str, usuario_id: str) -> Cuenta | None: ...

    def perspectiva(self, vault_id: str, personaje_id: str) -> Perspectiva | None: ...


@dataclass(frozen=True)
class RegistroVerComo:
    usuario_id: str
    vault_id: str
    personaje_id: str
    ambito_id: str
    instante: datetime


#: Guarda el registro o lanza: sin auditoría no hay «ver como».
Auditar = Callable[[RegistroVerComo], None]


@dataclass(frozen=True)
class Seleccion:
    """Lo único que decide el cliente. `sesiones`: sesión que quiere ver por eje; solo puede bajar el tope."""

    ambito_id: str | None = None
    personaje_id: str | None = None                   # uno de los suyos
    ver_como: str | None = None                       # cualquiera de un ámbito que dirige o administra
    sesiones: Mapping[str, int] = field(default_factory=dict)

    def comprobar_forma(self) -> None:
        if self.personaje_id is not None and self.ver_como is not None:
            raise PeticionInvalida
        if not all(isinstance(x, str) for x in (self.ambito_id, self.personaje_id, self.ver_como) if x is not None):
            raise PeticionInvalida
        if not isinstance(self.sesiones, Mapping) or not all(
                isinstance(k, str) and type(v) is int and v >= 0 for k, v in self.sesiones.items()):
            raise PeticionInvalida


@dataclass(frozen=True)
class Lector:
    ctx: ContextoLector
    #: Ámbitos que puede elegir por sí mismo; los demás solo si contienen algo que vea (`servicio`).
    propios: frozenset[str]
    ver_como: RegistroVerComo | None = None


def acceso_de(directorio: Directorio, vault_id: str, usuario_id: str | None) -> tuple[Cuenta | None, AccesoBoveda]:
    """Sin tocar la bóveda: quien no tiene acceso recibe `NoEncontrado` antes de cargar nada, exista o no."""
    cuenta = directorio.cuenta(vault_id, usuario_id) if usuario_id is not None else None
    acceso = cuenta.acceso if cuenta is not None else AccesoBoveda.ninguno
    if acceso != AccesoBoveda.miembro:
        acceso = AccesoBoveda.publico if directorio.es_publica(vault_id) else AccesoBoveda.ninguno
    if acceso == AccesoBoveda.ninguno:
        raise NoEncontrado
    return cuenta, acceso


def resolver(b: Instantanea, directorio: Directorio, usuario_id: str | None, sel: Seleccion, ahora: datetime) -> Lector:
    """El lector, o `NoEncontrado` sin decir qué parte de la selección falla."""
    sel.comprobar_forma()
    cuenta, acceso = acceso_de(directorio, b.vault_id, usuario_id)
    try:
        if sel.ver_como is not None:
            return _ver_como(b, directorio, cuenta if acceso == AccesoBoveda.miembro else None, sel, ahora)
        if sel.personaje_id is not None:
            if acceso != AccesoBoveda.miembro or sel.personaje_id not in cuenta.personajes:
                raise NoEncontrado
            return _de_personaje(b, directorio, cuenta.usuario_id, sel.personaje_id, sel)
        return _de_persona(b, cuenta, acceso, sel)
    except (NoAplicable, ValidationError):            # catálogo sin ese ámbito, o ids de otra bóveda
        raise NoEncontrado from None


def _topes(b: Instantanea, cadena: list[str], fijados: Mapping[str, int]) -> dict[str, TopeSesion]:
    """Tres estados: sin sesiones no aplica; con ellas, el tope fijado; si no lo hay, ausente (cierra)."""
    return {a: TopeSesion(estado="no_aplica") if not b.buscar(M.SESION, "ambito_id", [a])
            else TopeSesion(estado="valor", valor=fijados[a]) if a in fijados
            else TopeSesion(estado="ausente") for a in cadena}


def _pedidas(sel: Seleccion, cadena: list[str]) -> dict[str, int]:
    if set(sel.sesiones) - set(cadena):
        raise NoEncontrado
    return dict(sel.sesiones)


def _de_personaje(b: Instantanea, directorio: Directorio, usuario_id: str, personaje_id: str, sel: Seleccion,
                  registro: RegistroVerComo | None = None) -> Lector:
    p = directorio.perspectiva(b.vault_id, personaje_id)
    if p is None or b.nodo(M.ENTIDAD, personaje_id) is None:
        raise NoEncontrado
    cadena, niveles = cadena_del_catalogo(b, p.ambito_id)
    completa = [*cadena, p.ambito_id]
    activo = sel.ambito_id or p.ambito_id
    if activo not in completa:
        raise NoEncontrado
    ctx = contexto_lector(
        b, activo, usuario_id=usuario_id, acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=personaje_id,
        pertenencias=[a for a in completa if niveles[a] in AMBITOS_PARTICULARES],
        topes=_topes(b, completa, p.topes), sesion_pedida=_pedidas(sel, completa))
    return Lector(ctx, frozenset(completa), registro)


def _ver_como(b: Instantanea, directorio: Directorio, cuenta: Cuenta | None, sel: Seleccion, ahora: datetime) -> Lector:
    # El rol se comprueba antes que la existencia: quien no dirige ni administra nada recibe siempre lo mismo.
    if cuenta is None or not any(PERMISOS_VER_COMO & p for p in cuenta.permisos.values()):
        raise SinPermiso
    p = directorio.perspectiva(b.vault_id, sel.ver_como)
    if p is None:
        raise NoEncontrado
    cadena, _ = cadena_del_catalogo(b, p.ambito_id)
    if not any(PERMISOS_VER_COMO & cuenta.permisos.get(a, frozenset()) for a in [*cadena, p.ambito_id]):
        raise NoEncontrado
    registro = RegistroVerComo(cuenta.usuario_id, b.vault_id, sel.ver_como, p.ambito_id, ahora)
    return _de_personaje(b, directorio, cuenta.usuario_id, sel.ver_como, sel, registro)


def _de_persona(b: Instantanea, cuenta: Cuenta | None, acceso: AccesoBoveda, sel: Seleccion) -> Lector:
    raiz = ambito_raiz(b.vault_id)
    miembro = acceso == AccesoBoveda.miembro
    if not miembro:                                   # anónimo o bóveda pública: solo lo general y la referencia
        cuenta = None
    activo = sel.ambito_id or raiz
    cadena, niveles = cadena_del_catalogo(b, activo)
    completa = [*cadena, activo]

    def en_catalogo(i: str) -> bool:
        return prefijo_de(i) == "amb" and vault_de(i) == b.vault_id and b.nodo(M.AMBITO, i) is not None

    pertenencias = {i for i in cuenta.pertenencias if en_catalogo(i)} if cuenta else set()
    permisos = {i: set(p) for i, p in cuenta.permisos.items() if en_catalogo(i) and p} if cuenta else {}
    propios = {raiz} | {x for i in {*pertenencias, *permisos} for x in [*cadena_del_catalogo(b, i)[0], i]}
    if any(niveles[a] in AMBITOS_PARTICULARES and a not in propios for a in completa):
        raise NoEncontrado
    ctx = contexto_lector(
        b, activo, usuario_id=cuenta.usuario_id if cuenta else None, acceso_boveda=acceso,
        pertenencias=sorted(pertenencias), permisos_por_ambito=permisos,
        topes=_topes(b, completa, cuenta.topes if cuenta else {}), sesion_pedida=_pedidas(sel, completa))
    return Lector(ctx, frozenset(propios))


def compartidos(b: Instantanea) -> list[str]:
    """Ámbitos no particulares (mundo, sistema, obra…) distintos de la raíz."""
    return [r["id"] for r in b.todos(M.AMBITO)
            if NivelAmbito(r["nivel_ambito"]) not in AMBITOS_PARTICULARES and r["id"] != ambito_raiz(b.vault_id)]
