"""Directorio persistente: quién accede a qué. Implementa `acceso.Directorio` sobre `base.Base`.

Los permisos se leen de la base en cada consulta: retirar uno vale desde la siguiente. El `usuario_id` del
contrato es propio de cada bóveda y se deriva de la persona: dos bóvedas no comparten identificador."""
from __future__ import annotations

import re
import sqlite3
from typing import Iterable

from s9k_contrato.ids import VAULT_ID_PATTERN, derive_id
from s9k_contrato.web import AccesoBoveda, Permiso
from s9k_integracion.escritor import modelo as M

from .acceso import Cuenta, Perspectiva, RegistroVerComo, Seleccion, Sujetos
from .base import Base, motivo_valido
from .errores import NoEncontrado, PeticionInvalida, SinPermiso
from .proyeccion import avisos_vivos, sin_permiso_que_los_abra
from .textos import SIN_NADIE, SIN_NADIE_CONCESION, SIN_NADIE_DENEGADO
from .vistas import SinNadieView


def usuario_de(vault_id: str, persona_id: str) -> str:
    return derive_id("usr", vault_id, "persona", persona_id)


class DirectorioPersistente:
    def __init__(self, base: Base) -> None:
        self._b = base

    def es_publica(self, vault_id: str) -> bool:
        with self._b.leer() as c:
            return c.execute("SELECT 1 FROM bovedas_publicas WHERE vault_id=?", (vault_id,)).fetchone() is not None

    def cuenta(self, vault_id: str, usuario_id: str) -> Cuenta | None:
        with self._b.leer() as c:
            return cuenta_de(c, vault_id, usuario_id)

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
            persona = next((p["persona_id"] for p in c.execute("SELECT persona_id FROM accesos WHERE vault_id=?", (r.vault_id,))
                            if usuario_de(r.vault_id, p["persona_id"]) == r.usuario_id), None)
            if persona is None:
                raise SinPermiso
            self._b.anotar(c, persona, "ver_como", vault_id=r.vault_id, ambito_id=r.ambito_id, objeto=r.personaje_id,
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


class AdministracionAccesos:
    """Órdenes sobre el directorio. La autorización se comprueba en la misma transacción que el cambio.

    - `administrar` en un ámbito (o en uno que lo contenga), o administrar el sistema: accesos y permisos;
    - además, `dirigir`: pertenencias, personajes, vínculos y topes de su ámbito.
    Administrar no abre contenido. Concederse permisos a uno mismo está permitido (una instalación puede
    tener una sola persona) y queda señalado en el registro. Toda orden lleva motivo, y consta en él."""

    def __init__(self, base: Base, lectura) -> None:
        self._b, self._lectura = base, lectura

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

    def exigir(self, actor: str, vault_id: str, ambito_id: str, permisos: Iterable[Permiso]) -> None:
        """Para órdenes de gestión que no son del directorio."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, permisos)

    def _miembro(self, c: sqlite3.Connection, vault_id: str, persona_id: str) -> None:
        if cuenta_de(c, vault_id, persona_id) is None:
            raise NoEncontrado

    def _anotar(self, c, actor, accion, vault_id, ambito_id, objeto, **detalle) -> None:
        self._b.anotar(c, actor, accion, vault_id=vault_id, ambito_id=ambito_id, objeto=objeto, propio=actor == objeto, **detalle)

    # ------------------------------------------------------------- sistema
    def _sistema(self, c: sqlite3.Connection, actor: str) -> None:
        if not c.execute("SELECT 1 FROM personas WHERE persona_id=? AND activa=1 AND administra_sistema=1", (actor,)).fetchone():
            raise SinPermiso

    def publicar_boveda(self, actor: str, vault_id: str, publica: bool, motivo: str) -> None:
        """Una bóveda pública enseña lo general y la referencia a cualquiera, sin cuenta."""
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            self._sistema(c, actor)
            c.execute("INSERT OR IGNORE INTO bovedas_publicas VALUES (?)" if publica is True else
                      "DELETE FROM bovedas_publicas WHERE vault_id=?", (vault_id,))
            self._b.anotar(c, actor, "publicar_boveda", vault_id=vault_id, publica=publica is True, motivo=motivo)

    def fijar_acceso(self, actor: str, vault_id: str, persona_id: str, miembro: bool, motivo: str) -> None:
        """Retirarlo quita también todo lo que la persona tenía en la bóveda."""
        motivo = motivo_valido(motivo)
        if not isinstance(vault_id, str) or not re.fullmatch(VAULT_ID_PATTERN, vault_id):
            raise PeticionInvalida
        with self._b.cambiar() as c:
            self._sistema(c, actor)
            if not c.execute("SELECT 1 FROM personas WHERE persona_id=?", (persona_id,)).fetchone():
                raise NoEncontrado
            if miembro is True:
                c.execute("INSERT OR IGNORE INTO accesos VALUES (?,?)", (vault_id, persona_id))
            else:
                for tabla in ("accesos", "permisos", "pertenencias", "vinculos"):
                    c.execute(f"DELETE FROM {tabla} WHERE vault_id=? AND persona_id=?", (vault_id, persona_id))
                c.execute("DELETE FROM topes WHERE vault_id=? AND sujeto_id=?", (vault_id, persona_id))
            self._anotar(c, actor, "fijar_acceso", vault_id, None, persona_id, miembro=miembro is True, motivo=motivo)

    # ------------------------------------------------------------- ámbito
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
            c.execute("DELETE FROM permisos WHERE vault_id=? AND persona_id=? AND ambito_id=?", (vault_id, persona_id, ambito_id))
            c.executemany("INSERT INTO permisos VALUES (?,?,?,?)", [(vault_id, persona_id, ambito_id, p) for p in nuevos])
            self._anotar(c, actor, "fijar_permisos", vault_id, ambito_id, persona_id, permisos=nuevos, motivo=motivo)

    def fijar_pertenencia(self, actor: str, vault_id: str, persona_id: str, ambito_id: str, pertenece: bool, motivo: str) -> None:
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            self._miembro(c, vault_id, persona_id)
            c.execute("INSERT OR IGNORE INTO pertenencias VALUES (?,?,?)" if pertenece is True else
                      "DELETE FROM pertenencias WHERE vault_id=? AND persona_id=? AND ambito_id=?", (vault_id, persona_id, ambito_id))
            self._anotar(c, actor, "fijar_pertenencia", vault_id, ambito_id, persona_id, pertenece=pertenece is True, motivo=motivo)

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

    def vincular(self, actor: str, vault_id: str, persona_id: str, personaje_id: str, ambito_id: str, vinculado: bool,
                 motivo: str) -> None:
        """Quién encarna a un personaje de ese ámbito. Desvincular no borra lo que el personaje sabe."""
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            self._de_personaje(c, actor, vault_id, personaje_id, ambito_id)
            self._miembro(c, vault_id, persona_id)
            c.execute("INSERT OR IGNORE INTO vinculos VALUES (?,?,?)" if vinculado is True else
                      "DELETE FROM vinculos WHERE vault_id=? AND persona_id=? AND personaje_id=?", (vault_id, persona_id, personaje_id))
            self._anotar(c, actor, "vincular", vault_id, ambito_id, persona_id, personaje=personaje_id, vinculado=vinculado is True, motivo=motivo)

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
            c.execute("DELETE FROM topes WHERE vault_id=? AND sujeto_id=? AND ambito_id=?", (vault_id, sujeto_id, ambito_id))
            if orden is not None:
                c.execute("INSERT INTO topes VALUES (?,?,?,?)", (vault_id, sujeto_id, ambito_id, orden))
            self._anotar(c, actor, "fijar_tope", vault_id, ambito_id, sujeto_id, orden=orden, motivo=motivo)

    def miembros(self, actor: str, vault_id: str, ambito_id: str) -> list[dict]:
        """Personas de la bóveda y lo que tienen en ese ámbito. Los personajes, solo para quien lo dirige: que
        exista uno ya es contenido, y administrar no lo abre."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, GESTION)
            try:
                self._autorizar(c, actor, vault_id, ambito_id, {Permiso.dirigir}, sistema=False)
                dirige = True
            except (NoEncontrado, SinPermiso):
                dirige = False
            aqui = {r[0] for r in c.execute("SELECT personaje_id FROM personajes WHERE vault_id=? AND ambito_id=?", (vault_id, ambito_id))}
            res = []
            for p in c.execute("SELECT persona_id, nombre FROM personas JOIN accesos USING (persona_id) WHERE vault_id=? AND activa=1"
                               " ORDER BY nombre", (vault_id,)).fetchall():
                x = cuenta_de(c, vault_id, p["persona_id"])
                res.append({"persona_id": p["persona_id"], "nombre": p["nombre"], "pertenece": ambito_id in x.pertenencias,
                            "permisos": sorted(v.value for v in x.permisos.get(ambito_id, ())), "tope": x.topes.get(ambito_id),
                            "personajes": sorted(x.personajes & aqui) if dirige else None})
            return res

    def avisos_sin_nadie(self, actor: str, vault_id: str, ambito_id: str) -> list[SinNadieView]:
        """Los pendientes de ese ámbito, y de los que cuelgan de él, que no le salen a nadie: por ámbito, cuántos."""
        with self._b.leer() as c:
            self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})
            personas = [r[0] for r in c.execute("SELECT DISTINCT persona_id FROM permisos WHERE vault_id=? AND permiso=? ORDER BY persona_id",
                                                (vault_id, Permiso.clasificar.value))]
        b = self._lectura.publicado(vault_id)
        cadenas = {r["id"]: {*(r.get("cadena") or []), r["id"]} for r in b.todos(M.AMBITO)}
        le_sale = self._lectura.quien_ve(b)
        cuantos: dict[str, list[tuple[bool, bool]]] = {}
        for a in avisos_vivos(b):
            # Desde cualquier ámbito que alcance los dos: el de lo avisado y el de la fuente.
            desde = sorted((i for i, suya in cadenas.items() if {a["ambito_id"], a["ambito_fuente"]} <= suya), key=lambda i: (len(cadenas[i]), i))
            if ambito_id in cadenas.get(a["ambito_id"], ()) and not any(le_sale(p, i, a) for i in desde for p in personas):
                cuantos.setdefault(a["ambito_id"], []).append(sin_permiso_que_los_abra(b, a))
        res = []
        for i, xs in sorted(cuantos.items()):
            denegados, concedidos = (sum(x[n] for x in xs) for n in (0, 1))
            avisos = [SIN_NADIE, *([SIN_NADIE_DENEGADO] if denegados else []), *([SIN_NADIE_CONCESION] if concedidos else [])]
            res.append(SinNadieView(ambito_id=i, avisos=len(xs), denegados=denegados, aviso_es=" ".join(avisos)))
        return res

    # ------------------------------------------------------------- registro
    def registro(self, actor: str, vault_id: str | None = None, ambito_id: str | None = None, limite: int = 100) -> list[dict]:
        """Con bóveda y ámbito, para quien los administra: quién hizo qué y cuándo, pero no sobre qué (administrar
        no abre contenido, y el objeto puede ser algo que no ve); el objeto solo se muestra en lo que hizo uno
        mismo. Sin bóveda, lo del sistema."""
        if type(limite) is not int or not 1 <= limite <= 500:
            raise PeticionInvalida
        with self._b.leer() as c:
            if vault_id is None:
                self._sistema(c, actor)
                rs = c.execute("SELECT * FROM registro WHERE vault_id IS NULL ORDER BY n DESC LIMIT ?", (limite,)).fetchall()
            else:
                self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})
                rs = c.execute("SELECT * FROM registro WHERE vault_id=? AND ambito_id=? ORDER BY n DESC LIMIT ?",
                               (vault_id, ambito_id, limite)).fetchall()
            nombres = {r["persona_id"]: r["nombre"] for r in c.execute("SELECT persona_id, nombre FROM personas")}
        return [{"n": r["n"] if vault_id is None else None, "instante": r["instante"], "persona": nombres.get(r["persona_id"]),
                 "accion": r["accion"], "resultado": r["resultado"],
                 "objeto": r["objeto"] if vault_id is None or r["persona_id"] == actor else None} for r in rs]
