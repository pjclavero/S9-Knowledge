"""Cuentas y sesiones. No hay cuenta por defecto ni ajuste que desactive la autenticación.

Adaptado de `legacy/v3/viewer/app/auth/sessions.py` y `legacy/v3/viewer/app/routers/auth.py@v3-archivada`:
sesión en el servidor con caducidad absoluta y por inactividad, solo se guarda su huella, y cálculo de la
contraseña también para cuentas inexistentes. Cambia el límite de intentos: se anota ANTES de comprobar
(probar en paralelo no lo esquiva), vale igual para nombres que no existen y también cuenta por origen."""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import unicodedata
import uuid

from . import contrasenas
from .base import Base
from .errores import CredencialesInvalidas, DemasiadosIntentos, NoEncontrado, OrdenNoAplicable, PeticionInvalida, SesionNoValida, SinPermiso

DURACION_S, INACTIVIDAD_S = 12 * 3600, 3600
VENTANA_S, POR_NOMBRE, POR_ORIGEN = 15 * 60, 5, 30
_NADIE = contrasenas.cifrar(secrets.token_urlsafe(32))       # para gastar el mismo tiempo sin cuenta


def normalizar_nombre(nombre: str) -> str:
    n = unicodedata.normalize("NFKC", nombre).strip().casefold() if isinstance(nombre, str) else ""
    if not 0 < len(n) <= 64 or any(unicodedata.category(x).startswith("C") for x in n):
        raise PeticionInvalida
    return n


def _huella(valor: str) -> str:
    return hashlib.sha256(valor.encode("utf-8")).hexdigest()


def crear_persona(base_o_c: sqlite3.Connection, nombre: str, contrasena: str, ahora: float, *, sistema: bool) -> str:
    persona = uuid.uuid4().hex
    base_o_c.execute("INSERT INTO personas VALUES (?,?,?,?,1,?)",
                     (persona, nombre, contrasenas.cifrar(contrasena), int(sistema), ahora))
    return persona


class Autenticacion:
    def __init__(self, base: Base) -> None:
        self._b = base

    # ------------------------------------------------------------- sesiones
    def _contar_intento(self, nombre: str, origen: str) -> str:
        """Anota el intento y devuelve su id. Los nombres se guardan como huella: a veces se teclea ahí la clave."""
        ahora, intento = self._b.reloj(), secrets.token_hex(8)
        claves = (("n:" + _huella(nombre), POR_NOMBRE), ("o:" + _huella(origen), POR_ORIGEN))
        with self._b.cambiar() as c:
            c.execute("DELETE FROM intentos WHERE instante <= ?", (ahora - VENTANA_S,))
            for clave, limite in claves:
                if c.execute("SELECT count(*) FROM intentos WHERE clave=?", (clave,)).fetchone()[0] >= limite:
                    raise DemasiadosIntentos
            c.executemany("INSERT INTO intentos VALUES (?,?,?)", [(k, ahora, intento) for k, _ in claves])
        return intento

    def _verificar(self, nombre: str, contrasena: str, origen: str) -> sqlite3.Row:
        if not isinstance(contrasena, str):
            raise PeticionInvalida
        intento = self._contar_intento(nombre, origen)
        with self._b.leer() as c:
            p = c.execute("SELECT * FROM personas WHERE nombre=?", (nombre,)).fetchone()
        bien = contrasenas.comprobar(contrasena, p["contrasena"] if p else _NADIE)
        with self._b.cambiar() as c:
            if not bien or p is None or not p["activa"]:
                self._b.anotar(c, p["persona_id"] if p else None, "inicio_de_sesion", resultado="denegada")
            else:
                c.execute("DELETE FROM intentos WHERE intento=? OR clave=?", (intento, "n:" + _huella(nombre)))
        if not bien or p is None or not p["activa"]:
            raise CredencialesInvalidas
        return p

    def iniciar(self, nombre: str, contrasena: str, origen: str) -> str:
        """Valor de sesión, que solo se entrega aquí. `origen`: dirección de la que llega, según el servidor."""
        p = self._verificar(normalizar_nombre(nombre), contrasena, origen)
        nueva = contrasenas.cifrar(contrasena) if contrasenas.desfasada(p["contrasena"]) else p["contrasena"]
        valor, ahora = secrets.token_urlsafe(32), self._b.reloj()
        with self._b.cambiar() as c:
            # Si entretanto cambió la contraseña o se desactivó la cuenta, no hay sesión.
            if not c.execute("UPDATE personas SET contrasena=? WHERE persona_id=? AND contrasena=? AND activa=1",
                             (nueva, p["persona_id"], p["contrasena"])).rowcount:
                raise CredencialesInvalidas
            c.execute("DELETE FROM sesiones WHERE caduca <= ?", (ahora,))
            c.execute("INSERT INTO sesiones VALUES (?,?,?,?,?,NULL)",
                      (_huella(valor), p["persona_id"], ahora, ahora, ahora + DURACION_S))
            self._b.anotar(c, p["persona_id"], "inicio_de_sesion")
        return valor

    def persona_de(self, valor: str | None) -> str:
        """La persona de una sesión vigente, o `SesionNoValida`."""
        if not isinstance(valor, str):
            raise SesionNoValida
        ahora = self._b.reloj()
        with self._b.cambiar() as c:
            r = c.execute("UPDATE sesiones SET vista=? WHERE huella=? AND revocada IS NULL AND caduca > ? AND vista > ? AND"
                          " persona_id IN (SELECT persona_id FROM personas WHERE activa=1) RETURNING persona_id",
                          (ahora, _huella(valor), ahora, ahora - INACTIVIDAD_S)).fetchall()
        if not r:
            raise SesionNoValida
        return r[0]["persona_id"]

    def cerrar(self, valor: str) -> None:
        with self._b.cambiar() as c:
            c.execute("UPDATE sesiones SET revocada=? WHERE huella=? AND revocada IS NULL", (self._b.reloj(), _huella(valor)))

    def _revocar(self, c: sqlite3.Connection, persona_id: str) -> None:
        c.execute("UPDATE sesiones SET revocada=? WHERE persona_id=? AND revocada IS NULL", (self._b.reloj(), persona_id))

    def cambiar_contrasena(self, persona_id: str, actual: str, nueva: str, origen: str) -> None:
        """La propia, con la actual. Cierra todas sus sesiones."""
        with self._b.leer() as c:
            p = c.execute("SELECT nombre FROM personas WHERE persona_id=?", (persona_id,)).fetchone()
        if p is None:
            raise SesionNoValida
        self._verificar(p["nombre"], actual, origen)
        self._poner(persona_id, persona_id, p["nombre"], nueva, "cambiar_contrasena")

    def _poner(self, actor: str, persona_id: str, nombre: str, nueva: str, accion: str) -> None:
        if not isinstance(nueva, str) or contrasenas.problemas(nueva, nombre):
            raise PeticionInvalida
        cifrada = contrasenas.cifrar(nueva)
        with self._b.cambiar() as c:
            if actor != persona_id:
                self._exigir_sistema(c, actor)
            c.execute("UPDATE personas SET contrasena=? WHERE persona_id=?", (cifrada, persona_id))
            self._revocar(c, persona_id)
            self._b.anotar(c, actor, accion, objeto=persona_id)

    # ------------------------------------------------------------- cuentas (administración del sistema)
    @staticmethod
    def _exigir_sistema(c: sqlite3.Connection, actor: str) -> None:
        if not c.execute("SELECT 1 FROM personas WHERE persona_id=? AND activa=1 AND administra_sistema=1", (actor,)).fetchone():
            raise SinPermiso

    def exigir_sistema(self, actor: str) -> None:
        with self._b.leer() as c:
            self._exigir_sistema(c, actor)

    def nombre_de(self, persona_id: str) -> str:
        with self._b.leer() as c:
            r = c.execute("SELECT nombre FROM personas WHERE persona_id=?", (persona_id,)).fetchone()
        if r is None:
            raise NoEncontrado
        return r["nombre"]

    def cuentas(self, actor: str) -> list[dict]:
        with self._b.leer() as c:
            self._exigir_sistema(c, actor)
            return [dict(r) for r in c.execute(
                "SELECT persona_id, nombre, administra_sistema, activa FROM personas ORDER BY nombre")]

    def crear_cuenta(self, actor: str, nombre: str, contrasena: str) -> str:
        """Nace sin acceso a ninguna bóveda y sin administrar nada."""
        self.exigir_sistema(actor)                           # antes de gastar cálculo o decir nada
        n = normalizar_nombre(nombre)
        if not isinstance(contrasena, str) or contrasenas.problemas(contrasena, n):
            raise PeticionInvalida
        try:
            with self._b.cambiar() as c:
                self._exigir_sistema(c, actor)
                persona = crear_persona(c, n, contrasena, self._b.reloj(), sistema=False)
                self._b.anotar(c, actor, "crear_cuenta", objeto=persona)
        except sqlite3.IntegrityError:
            raise OrdenNoAplicable from None
        return persona

    def restablecer_contrasena(self, actor: str, persona_id: str, nueva: str) -> None:
        self.exigir_sistema(actor)
        self._poner(actor, persona_id, self.nombre_de(persona_id), nueva, "restablecer_contrasena")

    def cambiar_cuenta(self, actor: str, persona_id: str, *, activa: bool | None = None, sistema: bool | None = None) -> None:
        """Siempre queda al menos una persona activa que administra el sistema."""
        with self._b.cambiar() as c:
            self._exigir_sistema(c, actor)
            if c.execute("SELECT 1 FROM personas WHERE persona_id=?", (persona_id,)).fetchone() is None:
                raise NoEncontrado
            for campo, v in (("activa", activa), ("administra_sistema", sistema)):
                if v is not None:
                    c.execute(f"UPDATE personas SET {campo}=? WHERE persona_id=?", (int(v is True), persona_id))
            if not c.execute("SELECT 1 FROM personas WHERE activa=1 AND administra_sistema=1").fetchone():
                raise OrdenNoAplicable
            self._revocar(c, persona_id)
            self._b.anotar(c, actor, "cambiar_cuenta", objeto=persona_id, activa=activa, sistema=sistema)
