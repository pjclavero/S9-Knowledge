"""Quién lee y desde dónde. TODO se calcula en el servidor (PROPUESTA §5.7, §9.3).

Del cliente llega una `Seleccion` (ámbito, personaje, sesión, «ver como»): se valida contra lo que la
cuenta tiene concedido y nunca amplía nada. La cadena de ámbitos y sus niveles salen del catálogo
publicado; permisos, pertenencias, vínculos y topes, del `Directorio` (lo implementará la
administración, con la autenticación).

La perspectiva de un personaje o de una persona se construye SOLO con sus datos, tanto si lee ella como si la adopta con «ver como»
quien dirige. Lo que puede quien mira no se le suma nunca, y lo que no alcanza se quita (`_recortar`): si no hay nada que quitar, las dos
proyecciones son la misma.

Quien dirige un ámbito consulta todo lo narrativo de él y de lo que cuelga de él: `dirigir` lleva consigo los demás permisos de
contenido, la pertenencia y todas sus sesiones. No abre otros ámbitos, lo denegado ni lo de nivel «usuario». `administrar` no abre nada:
quien administra solo lee con un acceso excepcional vigente, y pidiéndolo en cada consulta. Las órdenes nunca lo piden.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable, Mapping, Protocol

from pydantic import ValidationError

from s9k_contrato.comun import AMBITOS_PARTICULARES, NivelAmbito
from s9k_contrato.ids import ambito_raiz, prefijo_de, vault_de
from s9k_contrato.publicacion import Membresia
from s9k_contrato.web import PERMISOS_DE_CONTENIDO, AccesoBoveda, ContextoLector, Permiso, TopeSesion
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.lectura import cadena_del_catalogo, contexto_lector, visible

from .errores import NoEncontrado, PeticionInvalida, SinPermiso
from .instantanea import Instantanea
from .perspectivas import clave_lector, de_grupo, sin_lo_ajeno, sin_notas

#: El tope de quien dirige, en su ámbito: también las sesiones que aún no se han jugado.
SIN_TOPE = (1 << 31) - 1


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
    excepcionales: frozenset[str] = frozenset()       # ámbitos con un acceso excepcional vigente


@dataclass(frozen=True)
class Perspectiva:
    """Lo que el servidor sabe de un personaje: el ámbito en que se juega y sus topes de sesión."""

    personaje_id: str
    ambito_id: str
    topes: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Sujetos:
    personajes: tuple[str, ...] = ()                  # los que se juegan en el ámbito
    personas: tuple[tuple[str, str], ...] = ()        # (id, nombre) de quienes acceden a la bóveda


class Directorio(Protocol):
    def es_publica(self, vault_id: str) -> bool: ...

    def cuenta(self, vault_id: str, usuario_id: str) -> Cuenta | None: ...

    def perspectiva(self, vault_id: str, personaje_id: str) -> Perspectiva | None: ...

    def sujetos(self, vault_id: str, ambito_id: str) -> Sujetos: ...


@dataclass(frozen=True)
class RegistroVerComo:
    usuario_id: str
    vault_id: str
    personaje_id: str                                 # o el grupo o la persona, según `clase`
    ambito_id: str
    instante: datetime
    clase: str = "personaje"                          # personaje | grupo | persona | excepcional (y entonces, el ámbito)
    sesiones: Mapping[str, int] = field(default_factory=dict)


#: Guarda el registro o lanza: sin auditoría no hay «ver como».
Auditar = Callable[[RegistroVerComo], None]


@dataclass(frozen=True)
class Seleccion:
    """Lo único que decide el cliente. `sesiones`: sesión que quiere ver por eje; solo puede bajar el tope."""

    ambito_id: str | None = None
    personaje_id: str | None = None                   # uno de los suyos
    ver_como: str | None = None                       # un personaje (ent:), un grupo (grp:) o una persona de un ámbito que dirige
    sesiones: Mapping[str, int] = field(default_factory=dict)
    excepcional: bool = False                         # leer `ambito_id` con el acceso excepcional que se abrió en él

    def comprobar_forma(self) -> None:
        if self.personaje_id is not None and self.ver_como is not None:
            raise PeticionInvalida
        if self.excepcional is not False and (
                self.excepcional is not True or self.ambito_id is None or self.personaje_id is not None or self.ver_como is not None):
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
    #: Lo que se lee, si al ver como otro no es lo publicado tal cual, y qué cambia (para la caché).
    leida: Instantanea | None = None
    variante: str = ""


def acceso_de(directorio: Directorio, vault_id: str, usuario_id: str | None, sel: Seleccion = Seleccion()) -> tuple[Cuenta | None, AccesoBoveda]:
    """Sin tocar la bóveda: quien no tiene acceso recibe `NoEncontrado` antes de cargar nada, exista o no."""
    cuenta = directorio.cuenta(vault_id, usuario_id) if usuario_id is not None else None
    if sel.excepcional:
        if cuenta is None or sel.ambito_id not in cuenta.excepcionales:
            raise NoEncontrado
        return cuenta, AccesoBoveda.miembro
    acceso = cuenta.acceso if cuenta is not None else AccesoBoveda.ninguno
    if acceso != AccesoBoveda.miembro:
        acceso = AccesoBoveda.publico if directorio.es_publica(vault_id) else AccesoBoveda.ninguno
    if acceso == AccesoBoveda.ninguno:
        raise NoEncontrado
    return cuenta, acceso


def resolver(b: Instantanea, directorio: Directorio, usuario_id: str | None, sel: Seleccion, ahora: datetime, *,
             recortar: bool = True) -> Lector:
    """El lector, o `NoEncontrado` sin decir qué parte de la selección falla. Sin `recortar`, solo sirve para saber si se puede: nunca se lee
    con él."""
    sel.comprobar_forma()
    cuenta, acceso = acceso_de(directorio, b.vault_id, usuario_id, sel)
    try:
        if sel.excepcional:
            return _excepcional(b, cuenta, sel, ahora)
        if sel.ver_como is not None:
            l = _ver_como(b, directorio, cuenta if acceso == AccesoBoveda.miembro else None, sel, ahora)
            return _recortar(b, cuenta, l) if recortar else l
        if sel.personaje_id is not None:
            if acceso != AccesoBoveda.miembro or sel.personaje_id not in cuenta.personajes:
                raise NoEncontrado
            return _de_personaje(b, directorio, cuenta.usuario_id, sel.personaje_id, sel)
        return _de_persona(b, cuenta, acceso, sel)
    except (NoAplicable, ValidationError):            # catálogo sin ese ámbito, o ids de otra bóveda
        raise NoEncontrado from None


def _excepcional(b: Instantanea, cuenta: Cuenta, sel: Seleccion, ahora: datetime) -> Lector:
    """Lo que vería quien solo dirigiera ese ámbito, sin sumar nada de lo suyo, ni poder pasar a otro, ni lo de la campaña que lo contiene.
    De la bóveda y del mundo sale solo lo general: sin ello, lo de la partida no tendría ni nombres."""
    solo = Cuenta(cuenta.usuario_id, permisos={sel.ambito_id: frozenset({Permiso.dirigir})})
    ctx = _de_persona(b, solo, AccesoBoveda.miembro, sel).ctx
    ctx = ctx.model_copy(update={"pertenencias": [a for a in ctx.pertenencias if a == sel.ambito_id]})
    return Lector(ctx, frozenset({sel.ambito_id}), RegistroVerComo(
        cuenta.usuario_id, b.vault_id, sel.ambito_id, sel.ambito_id, ahora, "excepcional", dict(sel.sesiones)))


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


def _cadena(b: Instantanea, ambito_id: str) -> list[str]:
    return [*cadena_del_catalogo(b, ambito_id)[0], ambito_id]


def _dirige(cuenta: Cuenta, cadena: list[str]) -> bool:
    return any(Permiso.dirigir in cuenta.permisos.get(a, ()) for a in cadena)


def _bajo(b: Instantanea, dirigidos: set[str]) -> set[str]:
    """Esos ámbitos y los que cuelgan de ellos."""
    return {r["id"] for r in b.todos(M.AMBITO) if dirigidos & {*(r.get("cadena") or []), r["id"]}}


def _ver_como(b: Instantanea, directorio: Directorio, cuenta: Cuenta | None, sel: Seleccion, ahora: datetime) -> Lector:
    # El rol se comprueba antes que la existencia: quien no dirige nada recibe siempre lo mismo. Administrar no basta.
    if cuenta is None or not any(Permiso.dirigir in p for p in cuenta.permisos.values()):
        raise SinPermiso
    clase = {"ent": "personaje", "grp": "grupo"}.get(prefijo_de(sel.ver_como) or "", "persona")

    def registro(ambito_id: str) -> RegistroVerComo:
        return RegistroVerComo(cuenta.usuario_id, b.vault_id, sel.ver_como, ambito_id, ahora, clase, dict(sel.sesiones))
    if clase == "persona":
        return _como_persona(b, directorio, cuenta, sel, registro)
    if clase == "grupo":
        return _como_grupo(b, directorio, cuenta, sel, registro)
    p = directorio.perspectiva(b.vault_id, sel.ver_como)
    if p is None or not _dirige(cuenta, _cadena(b, p.ambito_id)):
        raise NoEncontrado
    return _de_personaje(b, directorio, cuenta.usuario_id, sel.ver_como, sel, registro(p.ambito_id))


def _recortar(b: Instantanea, cuenta: Cuenta, l: Lector) -> Lector:
    """Lo que ve el otro Y ve quien mira: permisos, pertenencias, topes y, uno a uno, los elementos. No se dice si falta algo."""
    mira, cadena = _de_persona(b, cuenta, AccesoBoveda.miembro, Seleccion(ambito_id=l.ctx.ambito_activo_id)).ctx, l.ctx.cadena()

    def permisos(ctx: ContextoLector) -> list[set[Permiso]]:
        """Los que valen en cada ámbito de la cadena, contando los de los que lo contienen."""
        return [{p for a in cadena[:n + 1] for p in ctx.permisos_por_ambito.get(a, ()) if p != Permiso.administrar} for n in range(len(cadena))]

    def menor(uno: TopeSesion, otro: TopeSesion) -> TopeSesion:
        return uno if uno.estado != "valor" else otro if otro.estado != "valor" else min(uno, otro, key=lambda t: t.valor)
    suyos, mios, cambios = permisos(l.ctx), permisos(mira), {}
    if any(s - m for s, m in zip(suyos, mios)):
        cambios["permisos_por_ambito"] = {a: s & m for a, s, m in zip(cadena, suyos, mios) if s & m}
    elif fuera := {a for a in l.ctx.permisos_por_ambito if a not in cadena}:         # dicen de dónde puede saber lo que vino de allí
        cambios["permisos_por_ambito"] = {a: ps if a not in fuera else ps & {
            p for x in _cadena(b, a) for p in mira.permisos_por_ambito.get(x, ())} for a, ps in l.ctx.permisos_por_ambito.items()}
    ctx = l.ctx.model_copy(update={
        **cambios, "pertenencias": [a for a in l.ctx.pertenencias if a not in cadena or a in mira.pertenencias],
        "topes": {a: menor(t, mira.topes.get(a, TopeSesion(estado="ausente"))) for a, t in l.ctx.topes.items()}})
    suya, quien_mira = l.leida or b, clave_lector(mira)

    def recorte() -> Instantanea | None:
        leida = sin_lo_ajeno(b, suya, mira, ctx, [a for a, m in zip(cadena, mios) if Permiso.dirigir in m])
        return leida if leida is not suya else None
    # Recorre la bóveda: se guarda por revisión y por los dos lectores enteros. Cambiar un permiso, un tope, una revelación o lo publicado
    # da otra clave u otra instantánea.
    leida = b.recordar(("recorte", l.variante, quien_mira, clave_lector(ctx)), recorte)
    return replace(l, ctx=ctx) if leida is None else replace(l, ctx=ctx, leida=leida, variante=f"{l.variante} para {quien_mira}")


def _como_grupo(b: Instantanea, directorio: Directorio, cuenta: Cuenta, sel: Seleccion,
                registro: Callable[[str], RegistroVerComo]) -> Lector:
    """Lo que saben todos los miembros que tenía en la sesión pedida (o en la última), con el menor de sus topes. Un miembro que quien
    dirige no ve no cuenta: que faltara algo lo delataría."""
    g = b.nodo(M.GRUPO, sel.ver_como)
    if g is None or g["estado"] != "vigente" or not _dirige(cuenta, _cadena(b, g["ambito_id"])):
        raise NoEncontrado
    suyo, (cadena, niveles) = g["ambito_id"], cadena_del_catalogo(b, g["ambito_id"])
    completa = [*cadena, suyo]
    activo = sel.ambito_id or suyo
    if activo not in completa:
        raise NoEncontrado
    quien_mira = _de_persona(b, cuenta, AccesoBoveda.miembro, Seleccion(ambito_id=suyo)).ctx
    orden = sel.sesiones.get(suyo, max((r["orden"] for r in b.buscar(M.SESION, "ambito_id", [suyo])), default=None))
    miembros = sorted({m.personaje_id for r in b.buscar(M.MEMBRESIA, "grupo_id", [g["id"]])
                       if (m := Membresia.model_validate_json(r["contenido"])).estado == "vigente"
                       and (m.hasta_sesion_orden is None if orden is None else m.cubre(orden))
                       and visible(b, M.ENTIDAD, m.personaje_id, quien_mira)})
    ps = [p for i in miembros if (p := directorio.perspectiva(b.vault_id, i)) is not None and p.ambito_id == suyo]
    topes = {a: min(p.topes[a] for p in ps) for a in completa if ps and all(a in p.topes for p in ps)}
    leida, sujeto = b.recordar(("grupo", g["id"], *miembros), lambda: de_grupo(b, g["id"], miembros))
    ctx = contexto_lector(
        b, activo, usuario_id=cuenta.usuario_id, acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=sujeto,
        pertenencias=[a for a in completa if niveles[a] in AMBITOS_PARTICULARES], topes=_topes(b, completa, topes),
        sesion_pedida=_pedidas(sel, completa))
    return Lector(ctx, frozenset(completa), registro(suyo), leida, "grupo:" + ",".join(miembros))


def _como_persona(b: Instantanea, directorio: Directorio, cuenta: Cuenta, sel: Seleccion,
                  registro: Callable[[str], RegistroVerComo]) -> Lector:
    """Lo que ve otra persona sin elegir personaje, menos sus notas personales, los ámbitos ajenos a quien dirige y lo que este no ve."""
    otra = directorio.cuenta(b.vault_id, sel.ver_como)
    if otra is None or otra.acceso != AccesoBoveda.miembro:
        raise NoEncontrado
    suyo = _de_persona(b, otra, AccesoBoveda.miembro, Seleccion(ambito_id=sel.ambito_id, sesiones=sel.sesiones))
    comunes = _bajo(b, {a for a, p in cuenta.permisos.items() if Permiso.dirigir in p}) & {ambito_raiz(b.vault_id), *otra.pertenencias}
    alcanza = {x for a in comunes for x in _cadena(b, a)}
    activo = suyo.ctx.ambito_activo_id
    if not comunes or (suyo.ctx.nivel_de(activo) in AMBITOS_PARTICULARES and activo not in alcanza):
        raise NoEncontrado

    def notas() -> Instantanea | None:
        leida = sin_notas(b, otra.usuario_id)
        return leida if leida is not b else None
    leida = b.recordar(("notas", otra.usuario_id), notas)
    ambito = activo if activo in comunes else sorted(comunes)[0]
    return Lector(suyo.ctx, suyo.propios & alcanza, registro(ambito), *((leida, "sin notas") if leida is not None else ()))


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
    dirigidos = {i for i, p in permisos.items() if Permiso.dirigir in p}
    for i in dirigidos:
        permisos[i] |= PERMISOS_DE_CONTENIDO
    dirige = _bajo(b, dirigidos)
    con_ellos = {x for i in dirige for x in _cadena(b, i)}         # y lo compartido de su campaña, que sus personajes conocen
    pertenencias |= {a for a in completa if a in con_ellos and niveles[a] in AMBITOS_PARTICULARES}
    topes = {**(cuenta.topes if cuenta else {}), **{a: SIN_TOPE for a in completa if a in dirige}}
    propios = {raiz} | con_ellos | {x for i in {*pertenencias, *permisos} for x in _cadena(b, i)}
    if any(niveles[a] in AMBITOS_PARTICULARES and a not in propios for a in completa):
        raise NoEncontrado
    ctx = contexto_lector(
        b, activo, usuario_id=cuenta.usuario_id if cuenta else None, acceso_boveda=acceso,
        pertenencias=sorted(pertenencias), permisos_por_ambito=permisos,
        topes=_topes(b, completa, topes), sesion_pedida=_pedidas(sel, completa))
    return Lector(ctx, frozenset(propios))


def compartidos(b: Instantanea) -> list[str]:
    """Ámbitos no particulares (mundo, sistema, obra…) distintos de la raíz."""
    return [r["id"] for r in b.todos(M.AMBITO)
            if NivelAmbito(r["nivel_ambito"]) not in AMBITOS_PARTICULARES and r["id"] != ambito_raiz(b.vault_id)]
