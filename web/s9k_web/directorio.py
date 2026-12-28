"""Directorio persistente: quién accede a qué. Implementa `acceso.Directorio` sobre `base.Base`.

Los permisos se leen de la base en cada consulta: retirar uno vale desde la siguiente. El `usuario_id` del
contrato es propio de cada bóveda y se deriva de la persona: dos bóvedas no comparten identificador."""
from __future__ import annotations

import contextlib
import re
import sqlite3
import uuid
from collections import Counter
from dataclasses import replace
from typing import Collection, Iterable

from s9k_contrato.ids import VAULT_ID_PATTERN, ambito_raiz, derive_id
from s9k_contrato.web import AccesoBoveda, Permiso
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.estado import Registro

from .acceso import Cuenta, Perspectiva, RegistroVerComo, Seleccion, Sujetos
from .autenticacion import Autenticacion
from .base import Base, motivo_valido
from .errores import ConcesionPropia, NoDisponible, NoEncontrado, OrdenNoAplicable, PeticionInvalida, SinPermiso
from .proyeccion import avisos_vivos, documentos_por_clasificar, sin_clasificar_que_ningun_permiso_abre, sin_permiso_que_los_abra, vista_ambito
from .textos import SIN_NADIE, SIN_NADIE_CERRADO, SIN_NADIE_CONCEDER, SIN_NADIE_DOCUMENTOS
from .vista import DesdeUnaVista, de_lo_excepcional, de_una_boveda, interna, todas_declaradas
from .vistas import AccesoAmbitoView, AccesoBovedaView, AccesoExcepcionalView, SinNadieView

#: Lo que puede durar, como mucho, un acceso excepcional.
EXCEPCIONAL_S = 4 * 3600
#: Lo ordena quien administra el sistema y afecta a una bóveda: consta en los dos registros.
DE_AMBOS = ("preparar_boveda", "publicar_boveda", "dejar_de_publicar_boveda", "proveedores_autorizar_boveda", "proveedores_retirar_boveda")
_VIGENTE = "revocada IS NULL AND caduca > ?"


def usuario_de(vault_id: str, persona_id: str) -> str:
    return derive_id("usr", vault_id, "persona", persona_id)


class DirectorioPersistente:
    def __init__(self, base: Base) -> None:
        self._b = base

    def es_publica(self, vault_id: str) -> bool:
        with self._b.leer() as c:
            return c.execute("SELECT 1 FROM bovedas_publicas WHERE vault_id=?", (vault_id,)).fetchone() is not None

    def bovedas_de(self, persona_id: str | None) -> list[str]:
        """Las públicas y aquellas a las que accede. Puede haber alguna que aún no tenga nada publicado."""
        with self._b.leer() as c:
            return [r[0] for r in c.execute(
                "SELECT vault_id FROM bovedas_publicas UNION SELECT vault_id FROM accesos JOIN personas USING (persona_id)"
                " WHERE persona_id=? AND activa=1 ORDER BY vault_id", (persona_id,))]

    def cuenta(self, vault_id: str, usuario_id: str) -> Cuenta | None:
        with self._b.leer() as c:
            x = cuenta_de(c, vault_id, usuario_id)
            e = frozenset(r[0] for r in c.execute(
                f"SELECT ambito_id FROM excepcionales JOIN personas USING (persona_id) WHERE vault_id=? AND persona_id=? AND activa=1 AND {_VIGENTE}",
                (vault_id, usuario_id, self._b.reloj())))
        return replace(x or Cuenta(usuario_de(vault_id, usuario_id), AccesoBoveda.ninguno), excepcionales=e) if e else x

    def perspectiva(self, vault_id: str, personaje_id: str) -> Perspectiva | None:
        with self._b.leer() as c:
            r = c.execute("SELECT ambito_id FROM personajes WHERE vault_id=? AND personaje_id=?", (vault_id, personaje_id)).fetchone()
            return Perspectiva(personaje_id, r["ambito_id"], _topes(c, vault_id, personaje_id)) if r else None

    def sujetos(self, vault_id: str, ambito_id: str) -> Sujetos:
        with self._b.leer() as c:
            return Sujetos(
                tuple(r[0] for r in c.execute("SELECT personaje_id FROM personajes WHERE vault_id=? AND ambito_id=?", (vault_id, ambito_id))),
                tuple((r[0], r[1]) for r in c.execute("SELECT persona_id, nombre FROM personas JOIN accesos USING (persona_id)"
                                                      " WHERE vault_id=? AND activa=1", (vault_id,))))

    def ver_como(self, r: RegistroVerComo) -> None:
        """`acceso.Auditar`. Si la base no admite la anotación, lanza y la perspectiva no se abre."""
        with self._b.cambiar() as c:
            persona = next((p["persona_id"] for p in c.execute("SELECT persona_id FROM personas WHERE activa=1")
                            if usuario_de(r.vault_id, p["persona_id"]) == r.usuario_id), None)
            if persona is None:
                raise SinPermiso
            accion = "leer_excepcional" if r.clase == "excepcional" else "ver_como"
            self._b.anotar(c, persona, accion, vault_id=r.vault_id, ambito_id=r.ambito_id, objeto=r.personaje_id,
                           clase=r.clase, sesiones=dict(r.sesiones))


def _topes(c: sqlite3.Connection, vault_id: str, sujeto: str) -> dict[str, int]:
    return {r["ambito_id"]: r["orden"] for r in c.execute(
        "SELECT ambito_id, orden FROM topes WHERE vault_id=? AND sujeto_id=?", (vault_id, sujeto))}


def cuenta_de(c: sqlite3.Connection, vault_id: str, persona_id: str) -> Cuenta | None:
    if not c.execute("SELECT 1 FROM accesos JOIN personas USING (persona_id) WHERE vault_id=? AND persona_id=? AND activa=1",
                     (vault_id, persona_id)).fetchone():
        return None
    q = (vault_id, persona_id)
    permisos: dict[str, set[Permiso]] = {}
    for r in c.execute("SELECT ambito_id, permiso FROM permisos WHERE vault_id=? AND persona_id=?", q):
        permisos.setdefault(r["ambito_id"], set()).add(Permiso(r["permiso"]))
    return Cuenta(
        usuario_de(vault_id, persona_id), AccesoBoveda.miembro,
        frozenset(r[0] for r in c.execute("SELECT ambito_id FROM pertenencias WHERE vault_id=? AND persona_id=?", q)),
        {k: frozenset(v) for k, v in permisos.items()}, _topes(c, vault_id, persona_id),
        frozenset(r[0] for r in c.execute("SELECT personaje_id FROM vinculos WHERE vault_id=? AND persona_id=?", q)))


GESTION = frozenset({Permiso.dirigir, Permiso.administrar})


@todas_declaradas
class AdministracionAccesos(DesdeUnaVista):
    """Órdenes sobre el directorio. La autorización se comprueba en la misma transacción que el cambio.

    - `administrar` en un ámbito (o en uno que lo contenga), o administrar el sistema: accesos y permisos;
    - además, `dirigir`: pertenencias, personajes, vínculos y topes de su ámbito.
    Administrar no abre contenido, y nadie se lo concede a sí mismo (`ConcesionPropia`) salvo donde ya dirige. Para
    leer, quien administra abre un acceso excepcional: no hace falta otra persona, pero caduca y consta.
    Toda orden lleva motivo, y consta en el registro. Se dan con `en(seleccion)`: al ver como otro, ninguna; con un acceso excepcional, solo
    ver y revocar los propios."""

    def __init__(self, base: Base, lectura) -> None:
        self._b, self._lectura, self._cuentas = base, lectura, Autenticacion(base)

    # ------------------------------------------------------------- autorización
    def _autorizar(self, c: sqlite3.Connection, actor: str, vault_id: str, ambito_id: str, permisos: Iterable[Permiso], *,
                   sistema: bool = True) -> None:
        """Ámbito ajeno, inexistente o de otra bóveda: `NoEncontrado`, y solo a quien gestiona algo en ella."""
        sistema = sistema and c.execute("SELECT 1 FROM personas WHERE persona_id=? AND activa=1 AND administra_sistema=1", (actor,)).fetchone()
        cuenta, permisos = cuenta_de(c, vault_id, actor), frozenset(permisos)
        if not sistema and (cuenta is None or not any(permisos & p for p in cuenta.permisos.values())):
            raise SinPermiso
        b = self._lectura.publicado(vault_id)
        r = b.nodo(M.AMBITO, ambito_id) if b is not None and isinstance(ambito_id, str) else None
        if r is None or not (sistema or any(permisos & cuenta.permisos.get(a, frozenset())
                                            for a in [*(r.get("cadena") or []), ambito_id])):
            raise NoEncontrado

    @interna
    def exigir(self, actor: str, vault_id: str, ambito_id: str, permisos: Iterable[Permiso]) -> None:
        """Para órdenes de gestión que no son del directorio."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, permisos)

    def _dirige(self, c: sqlite3.Connection, actor: str, vault_id: str, ambito_id: str) -> bool:
        try:
            self._autorizar(c, actor, vault_id, ambito_id, {Permiso.dirigir}, sistema=False)
        except (NoEncontrado, SinPermiso):
            return False
        return True

    def _no_a_si_mismo(self, c: sqlite3.Connection, actor: str, vault_id: str, ambito_id: str) -> None:
        """Quien ya dirige el ámbito no gana nada; quien solo administra ganaría contenido."""
        if not self._dirige(c, actor, vault_id, ambito_id):
            raise ConcesionPropia

    def _sin_excepcionales(self, c: sqlite3.Connection, vault_id: str, persona_id: str) -> None:
        c.execute("UPDATE excepcionales SET revocada=? WHERE vault_id=? AND persona_id=? AND revocada IS NULL",
                  (self._b.reloj(), vault_id, persona_id))

    def _miembro(self, c: sqlite3.Connection, vault_id: str, persona_id: str) -> None:
        if cuenta_de(c, vault_id, persona_id) is None:
            raise NoEncontrado

    def _anotar(self, c, actor, accion, vault_id, ambito_id, objeto, **detalle) -> None:
        self._b.anotar(c, actor, accion, vault_id=vault_id, ambito_id=ambito_id, objeto=objeto, propio=actor == objeto, **detalle)

    # ------------------------------------------------------------- sistema
    def _sistema(self, c: sqlite3.Connection, actor: str) -> None:
        if not c.execute("SELECT 1 FROM personas WHERE persona_id=? AND activa=1 AND administra_sistema=1", (actor,)).fetchone():
            raise SinPermiso

    @de_una_boveda
    def publicar_boveda(self, actor: str, vault_id: str, publica: bool, motivo: str, contrasena: str | None = None,
                        origen: str = "") -> None:
        """Una bóveda pública enseña lo general y la referencia a cualquiera, sin cuenta: también a quien la administra, que así lee sin un
        acceso excepcional. Por eso pide de nuevo la contraseña (dejar de publicarla, no), consta en el registro de la bóveda y en el del
        sistema, y se avisa a quien dirige algo en ella (`Autenticacion.avisos_de_cuenta`)."""
        motivo = motivo_valido(motivo)
        if not isinstance(vault_id, str) or not re.fullmatch(VAULT_ID_PATTERN, vault_id):
            raise PeticionInvalida
        self._cuentas.exigir_sistema(actor)
        p = self._cuentas.reautenticar(actor, contrasena, origen) if publica is True else None
        with self._b.cambiar() as c:
            self._sistema(c, actor)
            if p is not None:
                self._cuentas.sigue_valiendo(c, p)
            c.execute("INSERT OR IGNORE INTO bovedas_publicas VALUES (?)" if publica is True else
                      "DELETE FROM bovedas_publicas WHERE vault_id=?", (vault_id,))
            self._b.anotar(c, actor, "publicar_boveda" if publica is True else "dejar_de_publicar_boveda", vault_id=vault_id,
                           ambito_id=ambito_raiz(vault_id), motivo=motivo)

    @de_una_boveda
    def fijar_acceso(self, actor: str, vault_id: str, persona_id: str, miembro: bool, motivo: str) -> None:
        """Retirarlo quita también todo lo que la persona tenía en la bóveda."""
        motivo = motivo_valido(motivo)
        if not isinstance(vault_id, str) or not re.fullmatch(VAULT_ID_PATTERN, vault_id):
            raise PeticionInvalida
        with self._b.cambiar() as c:
            self._sistema(c, actor)
            if not c.execute("SELECT 1 FROM personas WHERE persona_id=?", (persona_id,)).fetchone():
                raise NoEncontrado
            if miembro is True and actor == persona_id and cuenta_de(c, vault_id, actor) is None:
                raise ConcesionPropia
            if miembro is True:
                c.execute("INSERT OR IGNORE INTO accesos VALUES (?,?)", (vault_id, persona_id))
            else:
                for tabla in ("accesos", "permisos", "pertenencias", "vinculos"):
                    c.execute(f"DELETE FROM {tabla} WHERE vault_id=? AND persona_id=?", (vault_id, persona_id))
                c.execute("DELETE FROM topes WHERE vault_id=? AND sujeto_id=?", (vault_id, persona_id))
                self._sin_excepcionales(c, vault_id, persona_id)
            self._anotar(c, actor, "fijar_acceso", vault_id, None, persona_id, miembro=miembro is True, motivo=motivo)

    # ------------------------------------------------------------- ámbito
    @de_una_boveda
    def fijar_permisos(self, actor: str, vault_id: str, persona_id: str, ambito_id: str, permisos: Iterable[str],
                       motivo: str) -> None:
        """Sustituye los permisos de la persona en ese ámbito."""
        motivo = motivo_valido(motivo)
        try:
            nuevos = sorted({Permiso(p).value for p in permisos})
        except ValueError:
            raise PeticionInvalida from None
        with self._b.cambiar() as c:
            self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})
            self._miembro(c, vault_id, persona_id)
            tenia = {p.value for p in cuenta_de(c, vault_id, persona_id).permisos.get(ambito_id, ())}
            if actor == persona_id and {*nuevos} - tenia - {Permiso.administrar.value}:
                self._no_a_si_mismo(c, actor, vault_id, ambito_id)
            if Permiso.administrar.value in tenia - {*nuevos}:
                self._sin_excepcionales(c, vault_id, persona_id)
            c.execute("DELETE FROM permisos WHERE vault_id=? AND persona_id=? AND ambito_id=?", (vault_id, persona_id, ambito_id))
            c.executemany("INSERT INTO permisos VALUES (?,?,?,?)", [(vault_id, persona_id, ambito_id, p) for p in nuevos])
            self._anotar(c, actor, "fijar_permisos", vault_id, ambito_id, persona_id, permisos=nuevos, motivo=motivo)

    @de_una_boveda
    def fijar_pertenencia(self, actor: str, vault_id: str, persona_id: str, ambito_id: str, pertenece: bool, motivo: str) -> None:
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            self._miembro(c, vault_id, persona_id)
            if pertenece is True and actor == persona_id:
                self._no_a_si_mismo(c, actor, vault_id, ambito_id)
            c.execute("INSERT OR IGNORE INTO pertenencias VALUES (?,?,?)" if pertenece is True else
                      "DELETE FROM pertenencias WHERE vault_id=? AND persona_id=? AND ambito_id=?", (vault_id, persona_id, ambito_id))
            self._anotar(c, actor, "fijar_pertenencia", vault_id, ambito_id, persona_id, pertenece=pertenece is True, motivo=motivo)

    @de_una_boveda
    def registrar_personaje(self, actor: str, vault_id: str, personaje_id: str, ambito_id: str, motivo: str) -> None:
        """El ámbito en que se juega. El personaje tiene que verlo quien lo registra."""
        motivo = motivo_valido(motivo)
        try:
            _, _, p, _ = self._lectura.perspectiva(vault_id, actor, Seleccion(ambito_id=ambito_id))
        except NoEncontrado:
            p = None
        with self._b.cambiar() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            if p is None or not isinstance(personaje_id, str) or personaje_id not in p.entidades:
                raise NoEncontrado
            ya = c.execute("SELECT ambito_id FROM personajes WHERE vault_id=? AND personaje_id=?", (vault_id, personaje_id)).fetchone()
            if ya and ya["ambito_id"] != ambito_id:
                raise NoEncontrado                           # nadie se lleva uno de otra partida, ni averigua que está en ella
            c.execute("INSERT OR IGNORE INTO personajes VALUES (?,?,?)", (vault_id, personaje_id, ambito_id))
            self._anotar(c, actor, "registrar_personaje", vault_id, ambito_id, personaje_id, motivo=motivo)

    def _de_personaje(self, c: sqlite3.Connection, actor: str, vault_id: str, personaje_id: str, ambito_id: str) -> None:
        self._autorizar(c, actor, vault_id, ambito_id, GESTION)
        if not c.execute("SELECT 1 FROM personajes WHERE vault_id=? AND personaje_id=? AND ambito_id=?",
                         (vault_id, personaje_id, ambito_id)).fetchone():
            raise NoEncontrado

    @de_una_boveda
    def vincular(self, actor: str, vault_id: str, persona_id: str, personaje_id: str, ambito_id: str, vinculado: bool,
                 motivo: str) -> None:
        """Quién encarna a un personaje de ese ámbito. Desvincular no borra lo que el personaje sabe."""
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            self._de_personaje(c, actor, vault_id, personaje_id, ambito_id)
            self._miembro(c, vault_id, persona_id)
            if vinculado is True and actor == persona_id:
                self._no_a_si_mismo(c, actor, vault_id, ambito_id)
            c.execute("INSERT OR IGNORE INTO vinculos VALUES (?,?,?)" if vinculado is True else
                      "DELETE FROM vinculos WHERE vault_id=? AND persona_id=? AND personaje_id=?", (vault_id, persona_id, personaje_id))
            self._anotar(c, actor, "vincular", vault_id, ambito_id, persona_id, personaje=personaje_id, vinculado=vinculado is True, motivo=motivo)

    @de_una_boveda
    def fijar_tope(self, actor: str, vault_id: str, sujeto_id: str, ambito_id: str, orden: int | None, motivo: str, *,
                   personaje_de: str | None = None) -> None:
        """Última sesión de `ambito_id` que ve una persona o, con `personaje_de` (su ámbito), un personaje.
        `None` lo quita: sin tope no se ve nada de ese eje."""
        motivo = motivo_valido(motivo)
        if orden is not None and (type(orden) is not int or orden < 0):
            raise PeticionInvalida
        with self._b.cambiar() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            if personaje_de is not None:
                self._de_personaje(c, actor, vault_id, sujeto_id, personaje_de)
            else:
                self._miembro(c, vault_id, sujeto_id)
            suyo = sujeto_id == actor or c.execute("SELECT 1 FROM vinculos WHERE vault_id=? AND persona_id=? AND personaje_id=?",
                                                   (vault_id, actor, sujeto_id)).fetchone()
            if suyo and orden is not None and orden > _topes(c, vault_id, sujeto_id).get(ambito_id, -1):
                self._no_a_si_mismo(c, actor, vault_id, ambito_id)
            c.execute("DELETE FROM topes WHERE vault_id=? AND sujeto_id=? AND ambito_id=?", (vault_id, sujeto_id, ambito_id))
            if orden is not None:
                c.execute("INSERT INTO topes VALUES (?,?,?,?)", (vault_id, sujeto_id, ambito_id, orden))
            self._anotar(c, actor, "fijar_tope", vault_id, ambito_id, sujeto_id, orden=orden, motivo=motivo)

    @de_una_boveda
    def miembros(self, actor: str, vault_id: str, ambito_id: str) -> list[dict]:
        """Personas de la bóveda y lo que tienen en ese ámbito. Los personajes, solo para quien lo dirige: que
        exista uno ya es contenido, y administrar no lo abre."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            dirige = self._dirige(c, actor, vault_id, ambito_id)
            aqui = {r[0] for r in c.execute("SELECT personaje_id FROM personajes WHERE vault_id=? AND ambito_id=?", (vault_id, ambito_id))}
            res = []
            for p in c.execute("SELECT persona_id, nombre FROM personas JOIN accesos USING (persona_id) WHERE vault_id=? AND activa=1"
                               " ORDER BY nombre", (vault_id,)).fetchall():
                x = cuenta_de(c, vault_id, p["persona_id"])
                res.append({"persona_id": p["persona_id"], "nombre": p["nombre"], "pertenece": ambito_id in x.pertenencias,
                            "permisos": sorted(v.value for v in x.permisos.get(ambito_id, ())), "tope": x.topes.get(ambito_id),
                            "personajes": sorted(x.personajes & aqui) if dirige else None})
            return res

    @interna
    def personajes_de(self, vault_id: str, ambitos: Collection[str]) -> frozenset[str]:
        """Los que se juegan en alguno de esos ámbitos."""
        with self._b.leer() as c:
            return frozenset(r["personaje_id"] for r in c.execute("SELECT personaje_id, ambito_id FROM personajes WHERE vault_id=?", (vault_id,))
                             if r["ambito_id"] in ambitos)

    @interna
    def quien_juega(self, vault_id: str) -> dict[str, list[tuple[str, str]]]:
        """De cada personaje, (id, nombre) de quienes lo encarnan y siguen teniendo acceso."""
        res: dict[str, list[tuple[str, str]]] = {}
        with self._b.leer() as c:
            for r in c.execute("SELECT personaje_id, persona_id, nombre FROM vinculos JOIN accesos USING (vault_id, persona_id)"
                               " JOIN personas USING (persona_id) WHERE vault_id=? AND activa=1 ORDER BY nombre, persona_id", (vault_id,)):
                res.setdefault(r["personaje_id"], []).append((r["persona_id"], r["nombre"]))
        return res

    @de_una_boveda
    def personajes(self, actor: str, vault_id: str, ambito_id: str) -> list[dict]:
        """Los que se juegan en ese ámbito y ve quien pregunta, la última sesión que alcanza cada uno en él y quién lo encarna. Solo para quien
        lo dirige: que exista uno ya es contenido."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, {Permiso.dirigir}, sistema=False)
        _, _, p, _ = self._lectura.perspectiva(vault_id, actor, Seleccion(ambito_id=ambito_id))
        quienes = self.quien_juega(vault_id)
        with self._b.leer() as c:
            suyos = [r[0] for r in c.execute("SELECT personaje_id FROM personajes WHERE vault_id=? AND ambito_id=? ORDER BY personaje_id",
                                             (vault_id, ambito_id)).fetchall() if r[0] in p.entidades]
            return [{"personaje_id": i, "tope": _topes(c, vault_id, i).get(ambito_id), "personas": [x for x, _ in quienes.get(i, [])]} for i in suyos]

    @de_una_boveda
    def accesos_de(self, actor: str, persona_id: str) -> list[AccesoBovedaView]:
        """Qué tiene una persona en lo que administra quien pregunta; quien administra el sistema, en todas las bóvedas a las que ella
        accede. Trae todos esos ámbitos, para poder concederle algo en ellos."""
        with self._b.leer() as c:
            sistema = c.execute("SELECT 1 FROM personas WHERE persona_id=? AND activa=1 AND administra_sistema=1", (actor,)).fetchone()
            administra: dict[str, set[str]] = {}
            for r in c.execute("SELECT vault_id, ambito_id FROM permisos JOIN personas USING (persona_id) WHERE persona_id=? AND permiso=? AND activa=1",
                               (actor, Permiso.administrar.value)):
                administra.setdefault(r["vault_id"], set()).add(r["ambito_id"])
            if not sistema and not administra:
                raise SinPermiso
            suyas = [r[0] for r in c.execute("SELECT vault_id FROM accesos WHERE persona_id=? ORDER BY vault_id", (persona_id,))]
            cuentas = {v: x for v in suyas if (sistema or v in administra) and (x := cuenta_de(c, v, persona_id)) is not None}
            existe = sistema and c.execute("SELECT 1 FROM personas WHERE persona_id=?", (persona_id,)).fetchone()
        if not cuentas and not existe:                       # sin acceso a lo suyo o inexistente: lo mismo
            raise NoEncontrado
        res = []
        for v, x in cuentas.items():
            b = self._lectura.publicado(v)
            cadenas = {r["id"]: [*(r.get("cadena") or []), r["id"]] for r in b.todos(M.AMBITO)} if b is not None else {}
            ambitos = sorted((vista_ambito(b, i) for i, suya in cadenas.items() if sistema or administra[v] & {*suya}),
                             key=lambda a: (len(cadenas[a.ambito_id]), a.nombre, a.ambito_id))
            res.append(AccesoBovedaView(vault_id=v, ambitos=[AccesoAmbitoView(
                ambito=a, permisos=sorted(p.value for p in x.permisos.get(a.ambito_id, ())), pertenece=a.ambito_id in x.pertenencias,
                tope=x.topes.get(a.ambito_id)) for a in ambitos]))
        return res

    @de_una_boveda
    def nombres_de_bovedas(self, actor: str, cuales: Iterable[str]) -> dict[str, str | None]:
        """Cómo se llama cada una, para quien administra el sistema; `None`, si aún no se ha preparado ni publicado nada en ella. De la que no se
        pueda leer ahora no dice nada."""
        self._cuentas.exigir_sistema(actor)
        res: dict[str, str | None] = {}
        for v in cuales:
            with contextlib.suppress(NoDisponible):
                b = self._lectura.publicado(v, respaldo=True)
                res[v] = None if b is None or b.nodo(M.AMBITO, ambito_raiz(v)) is None else vista_ambito(b, ambito_raiz(v)).nombre
        return res

    @de_una_boveda
    def avisos_sin_nadie(self, actor: str, vault_id: str, ambito_id: str) -> list[SinNadieView]:
        """Los pendientes de ese ámbito, y de los que cuelgan de él, que no le salen a nadie, y los documentos sin clasificar que no ve nadie:
        por ámbito, cuántos."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})
            personas = [r[0] for r in c.execute("SELECT DISTINCT persona_id FROM permisos WHERE vault_id=? AND permiso=? ORDER BY persona_id",
                                                (vault_id, Permiso.clasificar.value))]
        b = self._lectura.publicado(vault_id)
        cadenas = {r["id"]: {*(r.get("cadena") or []), r["id"]} for r in b.todos(M.AMBITO)}
        le_sale = self._lectura.quien_ve(b)

        def nadie(x: Registro, *ambitos: str) -> bool:
            """Desde cualquier ámbito que alcance esos."""
            desde = sorted((i for i, suya in cadenas.items() if {*ambitos} <= suya), key=lambda i: (len(cadenas[i]), i))
            return ambito_id in cadenas.get(x["ambito_id"], ()) and not any(le_sale(p, i, x) for i in desde for p in personas)
        cuantos: dict[str, list[tuple[bool, bool]]] = {}
        for a in avisos_vivos(b):
            if nadie(a, a["ambito_id"], a["ambito_fuente"]):  # el de lo avisado y el de la fuente
                cuantos.setdefault(a["ambito_id"], []).append(sin_permiso_que_los_abra(b, a))
        sin_leer = [d for d in documentos_por_clasificar(b) if nadie(d, d["ambito_id"])]
        mudos = Counter(d["ambito_id"] for d in sin_leer)
        abribles = Counter(d["ambito_id"] for d in sin_leer if not sin_clasificar_que_ningun_permiso_abre(d))
        res = []
        for i in sorted({*cuantos, *mudos}):
            xs = cuantos.get(i, [])
            con_permisos = sum(not any(x) for x in xs) + abribles[i]
            avisos = [t for t, hay in ((SIN_NADIE, xs), (SIN_NADIE_DOCUMENTOS, mudos[i]), (SIN_NADIE_CONCEDER, con_permisos), (SIN_NADIE_CERRADO, True)) if hay]
            res.append(SinNadieView(ambito_id=i, avisos=len(xs), documentos=mudos[i], denegados=sum(x[0] for x in xs), con_permisos=con_permisos,
                                    aviso_es=" ".join(avisos)))
        return res

    # ------------------------------------------------------------- acceso excepcional
    @de_una_boveda
    def abrir_excepcional(self, actor: str, vault_id: str, ambito_id: str, motivo: str, duracion_s: int, contrasena: str,
                          origen: str) -> AccesoExcepcionalView:
        """Quien administra ese ámbito lee, y solo lee, lo que vería quien lo dirige, con `Seleccion(ambito_id=…, excepcional=True)`.
        Pide de nuevo la contraseña. Sustituye al que tuviera en ese ámbito."""
        motivo = motivo_valido(motivo)
        if type(duracion_s) is not int or not 0 < duracion_s <= EXCEPCIONAL_S:
            raise PeticionInvalida
        self.exigir(actor, vault_id, ambito_id, {Permiso.administrar})
        p = self._cuentas.reautenticar(actor, contrasena, origen)
        ident, desde = uuid.uuid4().hex, self._b.reloj()
        with self._b.cambiar() as c:
            self._cuentas.sigue_valiendo(c, p)
            self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})
            c.execute("UPDATE excepcionales SET revocada=? WHERE persona_id=? AND vault_id=? AND ambito_id=? AND revocada IS NULL",
                      (desde, actor, vault_id, ambito_id))
            c.execute("INSERT INTO excepcionales VALUES (?,?,?,?,?,?,?,NULL)",
                      (ident, actor, vault_id, ambito_id, motivo, desde, desde + duracion_s))
            self._anotar(c, actor, "abrir_excepcional", vault_id, ambito_id, ident, caduca=desde + duracion_s, motivo=motivo)
        return AccesoExcepcionalView(excepcional_id=ident, ambito_id=ambito_id, persona_id=actor, persona=p["nombre"], desde=desde,
                                     caduca=desde + duracion_s, motivo=motivo)

    @de_lo_excepcional
    def excepcionales(self, actor: str, vault_id: str, ambito_id: str) -> list[AccesoExcepcionalView]:
        """Los vigentes en ese ámbito, para quien lo administra o lo dirige. Desde dentro de uno, solo los de quien mira."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            dirige = self._dirige(c, actor, vault_id, ambito_id)
            return [AccesoExcepcionalView(excepcional_id=r["excepcional_id"], ambito_id=ambito_id, persona_id=r["persona_id"],
                                          persona=r["nombre"], desde=r["desde"],
                                          caduca=r["caduca"], motivo=r["motivo"] if dirige or r["persona_id"] == actor else None)
                    for r in c.execute(f"SELECT * FROM excepcionales JOIN personas USING (persona_id) WHERE vault_id=? AND ambito_id=? AND {_VIGENTE}"
                                       " ORDER BY desde", (vault_id, ambito_id, self._b.reloj()))
                    if not self._vista.excepcional or r["persona_id"] == actor]

    @de_lo_excepcional
    def revocar_excepcional(self, actor: str, excepcional_id: str, motivo: str) -> None:
        """Quien lo abrió, o quien administra o dirige ese ámbito. Es lo único que se ordena desde dentro de uno, y ahí solo sobre los propios."""
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            r = c.execute("SELECT * FROM excepcionales WHERE excepcional_id=?", (excepcional_id,)).fetchone()
            if r is None or (self._vista.excepcional and r["persona_id"] != actor):
                raise NoEncontrado
            if r["persona_id"] != actor:
                try:
                    self._autorizar(c, actor, r["vault_id"], r["ambito_id"], GESTION)
                except SinPermiso:                           # lo mismo que si no existiera
                    raise NoEncontrado from None
            if not c.execute(f"UPDATE excepcionales SET revocada=? WHERE excepcional_id=? AND {_VIGENTE}",
                             (self._b.reloj(), excepcional_id, self._b.reloj())).rowcount:
                raise OrdenNoAplicable
            self._anotar(c, actor, "revocar_excepcional", r["vault_id"], r["ambito_id"], excepcional_id, motivo=motivo)

    # ------------------------------------------------------------- registro
    @de_una_boveda
    def registro(self, actor: str, vault_id: str | None = None, ambito_id: str | None = None, limite: int = 100) -> list[dict]:
        """Con bóveda y ámbito, para quien los administra: quién hizo qué y cuándo, pero no sobre qué (administrar
        no abre contenido, y el objeto puede ser algo que no ve); el objeto solo se muestra en lo que hizo uno
        mismo. Sin bóveda, lo del sistema y lo que es de una bóveda entera (quién accede a ella, si es pública, si sale a un externo)."""
        if type(limite) is not int or not 1 <= limite <= 500:
            raise PeticionInvalida
        with self._b.leer() as c:
            if vault_id is None:
                self._sistema(c, actor)
                rs = c.execute(f"SELECT * FROM registro WHERE ambito_id IS NULL OR accion IN ({','.join('?' * len(DE_AMBOS))}) ORDER BY n DESC LIMIT ?",
                               (*DE_AMBOS, limite)).fetchall()
            else:
                self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})
                rs = c.execute("SELECT * FROM registro WHERE vault_id=? AND ambito_id=? ORDER BY n DESC LIMIT ?",
                               (vault_id, ambito_id, limite)).fetchall()
            nombres = {r["persona_id"]: r["nombre"] for r in c.execute("SELECT persona_id, nombre FROM personas")}
        return [{"n": r["n"] if vault_id is None else None, "instante": r["instante"], "persona": nombres.get(r["persona_id"]),
                 "accion": r["accion"], "resultado": r["resultado"],
                 "vault_id": r["vault_id"], "objeto": r["objeto"] if r["persona_id"] == actor or (
                     vault_id is None and (r["vault_id"] is None or r["accion"] == "fijar_acceso")) else None} for r in rs]
