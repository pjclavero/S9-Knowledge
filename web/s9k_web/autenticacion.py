"""Cuentas y sesiones. No hay cuenta por defecto ni ajuste que desactive la autenticación.

Adaptado de `legacy/v3/viewer/app/auth/sessions.py` y `legacy/v3/viewer/app/routers/auth.py@v3-archivada`:
sesión en el servidor con caducidad absoluta y por inactividad, solo se guarda su huella, y cálculo de la
contraseña también para cuentas inexistentes. Cambia el freno: el intento se anota ANTES de comprobar (probar en
paralelo no lo esquiva), vale igual para nombres que no existen y nunca va solo por nombre: quien falla con el
nombre de otra persona se frena a sí mismo, no a ella."""
from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import secrets
import sqlite3
import unicodedata
import uuid

from s9k_contrato.web import Permiso

from . import contrasenas, textos
from .base import Base, motivo_valido
from .errores import (CredencialesInvalidas, DemasiadosALaVez, DemasiadosIntentos, NoEncontrado, OrdenNoAplicable, PeticionInvalida, SesionNoValida,
                      SinPermiso)
from .vista import de_la_cuenta, del_sistema, interna, todas_declaradas
from .vistas import AvisoCuentaView, CodigoView

DURACION_S, INACTIVIDAD_S = 12 * 3600, 3600
CODIGO_S, AVISOS_S = 24 * 3600, 90 * 24 * 3600                # lo que vale un código y lo que se avisa de haberlo usado
REFRESCO_S = 60                                               # cada cuánto se anota que una sesión sigue en uso
#: Fallos libres de un nombre desde un origen, y de un origen con cualquier nombre. Después, cada fallo dobla la espera.
POR_NOMBRE, POR_ORIGEN = 5, 30
ESPERA_S, ESPERA_MAXIMA_S = 30, 15 * 60
VENTANA_S, MEMORIA_S = 15 * 60, 24 * 3600
#: Con tantos fallos entre todos en la ventana, un origen que haya fallado espera entre intentos. Uno sin fallos, nunca.
TOPE_GLOBAL, ESPERA_GLOBAL_S = 300, 60
_NADIE = contrasenas.cifrar(secrets.token_urlsafe(32))       # para gastar el mismo tiempo sin cuenta


def normalizar_nombre(nombre: str) -> str:
    n = unicodedata.normalize("NFKC", nombre).strip().casefold() if isinstance(nombre, str) else ""
    if not 0 < len(n) <= 64 or any(unicodedata.category(x).startswith("C") for x in n):
        raise PeticionInvalida
    return n


def _huella(valor: str) -> str:
    return hashlib.sha256(valor.encode("utf-8")).hexdigest()


def _espera(fallos: int, libres: int) -> float:
    return 0 if fallos < libres else min(ESPERA_S * 2 ** min(fallos - libres, 10), ESPERA_MAXIMA_S)


def _red(origen: str) -> str:
    """La red que controla una sola persona: en IPv6, su /64 entero."""
    try:
        ip = ipaddress.ip_address(origen)
    except ValueError:
        return origen
    if ip.version == 4:
        return str(ip)
    return str(ip.ipv4_mapped) if ip.ipv4_mapped else str(ipaddress.ip_network((ip, 64), strict=False))


def crear_persona(base_o_c: sqlite3.Connection, nombre: str, cifrada: str, ahora: float, *, sistema: bool) -> str:
    """`cifrada`: ya calculada. Se tarda en hacerlo y aquí la base está bloqueada."""
    persona = uuid.uuid4().hex
    base_o_c.execute("INSERT INTO personas VALUES (?,?,?,?,1,?)",
                     (persona, nombre, cifrada, int(sistema), ahora))
    return persona


@todas_declaradas
class Autenticacion:
    def __init__(self, base: Base) -> None:
        self._b = base

    # ------------------------------------------------------------- sesiones
    def _contar_intento(self, nombre: str, origen: str) -> tuple[str, str]:
        """Anota el intento y devuelve su id y su clave. Los nombres se guardan como huella: a veces se teclea ahí la clave."""
        ahora, intento, origen = self._b.reloj(), secrets.token_hex(8), _red(origen)
        par, red, todos = "p:" + _huella(f"{nombre}\0{origen}"), "o:" + _huella(origen), "t"
        with self._b.cambiar() as c:
            c.execute("DELETE FROM intentos WHERE instante <= ?", (ahora - MEMORIA_S,))

            def fallos(clave: str, desde: float) -> tuple[int, float]:
                n, ultimo = c.execute("SELECT count(*), max(instante) FROM intentos WHERE clave=? AND instante > ?", (clave, desde)).fetchone()
                return n, ultimo or 0
            n_par, u_par = fallos(par, ahora - MEMORIA_S)
            n_red, u_red = fallos(red, ahora - VENTANA_S)
            faltan = [_espera(n_par, POR_NOMBRE) - (ahora - u_par), _espera(n_red, POR_ORIGEN) - (ahora - u_red)]
            if n_red and fallos(todos, ahora - VENTANA_S)[0] >= TOPE_GLOBAL:
                faltan.append(ESPERA_GLOBAL_S - (ahora - u_red))
            frenado = max(faltan) > 0
            if not frenado:
                c.executemany("INSERT INTO intentos VALUES (?,?,?)", [(k, ahora, intento) for k in (par, red, todos)])
            elif not fallos("f:" + par, ahora - REFRESCO_S)[0]:                 # uno por minuto: no se deja llenar el registro
                c.execute("INSERT INTO intentos VALUES (?,?,?)", ("f:" + par, ahora, intento))
                p = c.execute("SELECT persona_id FROM personas WHERE nombre=?", (nombre,)).fetchone()
                self._b.anotar(c, p["persona_id"] if p else None, "inicio_de_sesion", resultado="frenada")
        if frenado:
            raise DemasiadosIntentos
        return intento, par

    def _verificar(self, nombre: str, contrasena: str, origen: str) -> sqlite3.Row:
        if not isinstance(contrasena, str) or not isinstance(origen, str):
            raise PeticionInvalida
        intento, par = self._contar_intento(nombre, origen)
        with self._b.leer() as c:
            p = c.execute("SELECT * FROM personas WHERE nombre=?", (nombre,)).fetchone()
        try:
            bien = contrasenas.comprobar(contrasena, p["contrasena"] if p and p["contrasena"] else _NADIE)
        except DemasiadosALaVez:                              # no se ha probado nada: no cuenta como fallo
            with self._b.cambiar() as c:
                c.execute("DELETE FROM intentos WHERE intento=?", (intento,))
            raise
        with self._b.cambiar() as c:
            if not bien or p is None or not p["activa"]:
                self._b.anotar(c, p["persona_id"] if p else None, "inicio_de_sesion", resultado="denegada")
            else:
                c.execute("DELETE FROM intentos WHERE intento=? OR clave=?", (intento, par))
        if not bien or p is None or not p["activa"]:
            raise CredencialesInvalidas
        return p

    @de_la_cuenta
    def iniciar(self, nombre: str, contrasena: str, origen: str) -> str:
        """Valor de sesión, que solo se entrega aquí. `origen`: la dirección real del cliente, según el servidor.
        Detrás de un proxy no es la de la conexión, que sería la misma para todos (véase el README)."""
        p = self._verificar(normalizar_nombre(nombre), contrasena, origen)
        nueva = p["contrasena"]
        if contrasenas.desfasada(nueva):
            with contextlib.suppress(DemasiadosALaVez):       # ya se renovará la próxima vez
                nueva = contrasenas.cifrar(contrasena)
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

    @de_la_cuenta
    def persona_de(self, valor: str | None, *, pasiva: bool = False) -> str:
        """La persona de una sesión vigente, o `SesionNoValida`. `pasiva`: la página se pone al día sola; se comprueba lo mismo, pero no cuenta
        como uso, así que no alarga la sesión. Solo para lecturas, y lo decide la ruta: nunca un dato de la petición."""
        if not isinstance(valor, str):
            raise SesionNoValida
        ahora, huella = self._b.reloj(), _huella(valor)
        with self._b.leer() as c:
            r = c.execute("SELECT persona_id, vista FROM sesiones WHERE huella=? AND revocada IS NULL AND caduca > ? AND vista > ? AND"
                          " persona_id IN (SELECT persona_id FROM personas WHERE activa=1)", (huella, ahora, ahora - INACTIVIDAD_S)).fetchone()
        if r is None:
            raise SesionNoValida
        if pasiva is not True and ahora - r["vista"] >= REFRESCO_S:                  # no en cada petición: escribir bloquea la base
            with self._b.cambiar() as c:
                c.execute("UPDATE sesiones SET vista=? WHERE huella=? AND revocada IS NULL AND vista < ?", (ahora, huella, ahora))
        return r["persona_id"]

    @de_la_cuenta
    def cerrar(self, valor: str) -> None:
        with self._b.cambiar() as c:
            c.execute("UPDATE sesiones SET revocada=? WHERE huella=? AND revocada IS NULL", (self._b.reloj(), _huella(valor)))

    def _revocar(self, c: sqlite3.Connection, persona_id: str) -> None:
        """Sus sesiones y sus accesos excepcionales."""
        c.execute("UPDATE excepcionales SET revocada=? WHERE persona_id=? AND revocada IS NULL", (self._b.reloj(), persona_id))
        c.execute("UPDATE sesiones SET revocada=? WHERE persona_id=? AND revocada IS NULL", (self._b.reloj(), persona_id))

    @interna
    def reautenticar(self, persona_id: str, contrasena: str, origen: str) -> sqlite3.Row:
        """Quien ya tiene sesión vuelve a dar su contraseña, con el mismo freno que al entrar. Comprobarla tarda: la orden que la pidió llama
        a `sigue_valiendo` con lo que devuelve, en la misma transacción que la aplica."""
        with self._b.leer() as c:
            p = c.execute("SELECT nombre FROM personas WHERE persona_id=?", (persona_id,)).fetchone()
        if p is None:
            raise SesionNoValida
        return self._verificar(p["nombre"], contrasena, origen)

    @staticmethod
    @interna
    def sigue_valiendo(c: sqlite3.Connection, p: sqlite3.Row) -> None:
        """Si entretanto cambió la contraseña, se restableció o se desactivó la cuenta, la orden no se hace."""
        if not c.execute("SELECT 1 FROM personas WHERE persona_id=? AND contrasena=? AND activa=1", (p["persona_id"], p["contrasena"])).fetchone():
            raise CredencialesInvalidas

    @de_la_cuenta
    def cambiar_contrasena(self, persona_id: str, actual: str, nueva: str, origen: str) -> None:
        """La propia, con la actual. Cierra todas sus sesiones."""
        p = self.reautenticar(persona_id, actual, origen)
        if not isinstance(nueva, str) or contrasenas.problemas(nueva, p["nombre"]):
            raise PeticionInvalida
        cifrada = contrasenas.cifrar(nueva)
        with self._b.cambiar() as c:
            # Si entretanto se restableció, gana el restablecimiento.
            if not c.execute("UPDATE personas SET contrasena=? WHERE persona_id=? AND contrasena=? AND activa=1",
                             (cifrada, persona_id, p["contrasena"])).rowcount:
                raise CredencialesInvalidas
            self._revocar(c, persona_id)
            self._b.anotar(c, persona_id, "cambiar_contrasena", objeto=persona_id)

    # ------------------------------------------------------------- códigos de un solo uso
    def _emitir_codigo(self, c: sqlite3.Connection, persona_id: str) -> CodigoView:
        """Uno por persona: el nuevo anula el anterior."""
        codigo, caduca = secrets.token_urlsafe(16), self._b.reloj() + CODIGO_S
        c.execute("INSERT OR REPLACE INTO codigos VALUES (?,?,?)", (persona_id, _huella(codigo), caduca))
        return CodigoView(persona_id=persona_id, codigo=codigo, caduca=caduca)

    @de_la_cuenta
    def canjear_codigo(self, nombre: str, codigo: str, nueva: str, origen: str) -> None:
        """Pone la contraseña. No inicia sesión. La misma respuesta para una cuenta que no existe y un código equivocado, usado o caducado."""
        n = normalizar_nombre(nombre)
        if not all(isinstance(x, str) for x in (codigo, nueva, origen)) or contrasenas.problemas(nueva, n):
            raise PeticionInvalida
        intento, par = self._contar_intento(n, origen)

        def de_quien(c: sqlite3.Connection) -> str | None:
            r = c.execute("SELECT persona_id FROM codigos JOIN personas USING (persona_id) WHERE nombre=? AND huella=? AND caduca > ? AND activa=1",
                          (n, _huella(codigo), self._b.reloj())).fetchone()
            return r["persona_id"] if r else None
        with self._b.leer() as c:
            vale = de_quien(c) is not None
        if not vale:
            with self._b.cambiar() as c:
                p = c.execute("SELECT persona_id FROM personas WHERE nombre=?", (n,)).fetchone()
                self._b.anotar(c, p["persona_id"] if p else None, "canjear_codigo", resultado="denegada")
            raise CredencialesInvalidas
        try:
            cifrada = contrasenas.cifrar(nueva)
        finally:                                              # el código era bueno: no cuenta como fallo
            with self._b.cambiar() as c:
                c.execute("DELETE FROM intentos WHERE intento=? OR clave=?", (intento, par))
        with self._b.cambiar() as c:
            persona = de_quien(c)
            if persona is None:                               # otra petición lo ha usado entretanto
                raise CredencialesInvalidas
            c.execute("DELETE FROM codigos WHERE persona_id=?", (persona,))
            c.execute("UPDATE personas SET contrasena=? WHERE persona_id=?", (cifrada, persona))
            self._revocar(c, persona)
            self._b.anotar(c, persona, "canjear_codigo", objeto=persona)

    @de_la_cuenta
    def avisos_de_cuenta(self, persona_id: str) -> list[AvisoCuentaView]:
        """Lo que se ha hecho con el acceso a su cuenta, y si se ha hecho pública o ha dejado de serlo una bóveda en la que dirige algo. Sale
        del registro: nadie puede quitarlo ni darlo por visto."""
        acciones, de_boveda, desde = list(textos.AVISOS_DE_CUENTA), list(textos.AVISOS_DE_BOVEDA), self._b.reloj() - AVISOS_S
        with self._b.leer() as c:
            rs = c.execute(
                "SELECT r.instante, r.accion, r.persona_id, r.vault_id, p.nombre FROM registro r LEFT JOIN personas p ON p.persona_id = r.persona_id"
                f" WHERE r.resultado='hecha' AND r.instante > ? AND (r.objeto=? AND r.accion IN ({','.join('?' * len(acciones))})"
                f" OR r.accion IN ({','.join('?' * len(de_boveda))}) AND r.vault_id IN (SELECT vault_id FROM permisos JOIN accesos"
                " USING (vault_id, persona_id) WHERE persona_id=? AND permiso=?)) ORDER BY r.n DESC",
                (desde, persona_id, *acciones, *de_boveda, persona_id, Permiso.dirigir.value)).fetchall()
        return [AvisoCuentaView(instante=r["instante"], accion=r["accion"], vault_id=r["vault_id"],
                                texto_es={**textos.AVISOS_DE_CUENTA, **textos.AVISOS_DE_BOVEDA}[r["accion"]],
                                por=r["nombre"] if r["persona_id"] != persona_id else None) for r in rs]

    # ------------------------------------------------------------- cuentas (administración del sistema)
    @staticmethod
    def _exigir_sistema(c: sqlite3.Connection, actor: str) -> None:
        if not c.execute("SELECT 1 FROM personas WHERE persona_id=? AND activa=1 AND administra_sistema=1", (actor,)).fetchone():
            raise SinPermiso

    @interna
    def exigir_sistema(self, actor: str) -> None:
        with self._b.leer() as c:
            self._exigir_sistema(c, actor)

    @interna
    def nombre_de(self, persona_id: str) -> str:
        with self._b.leer() as c:
            r = c.execute("SELECT nombre FROM personas WHERE persona_id=?", (persona_id,)).fetchone()
        if r is None:
            raise NoEncontrado
        return r["nombre"]

    @del_sistema
    def cuentas(self, actor: str) -> list[dict]:
        with self._b.leer() as c:
            self._exigir_sistema(c, actor)
            return [dict(r) for r in c.execute(
                "SELECT persona_id, nombre, administra_sistema, activa FROM personas ORDER BY nombre")]

    @del_sistema
    def crear_cuenta(self, actor: str, nombre: str, motivo: str) -> CodigoView:
        """Nace sin acceso a ninguna bóveda, sin administrar nada y sin contraseña: la pone la persona con el código."""
        motivo = motivo_valido(motivo)
        self.exigir_sistema(actor)                           # antes de decir nada
        n = normalizar_nombre(nombre)
        try:
            with self._b.cambiar() as c:
                self._exigir_sistema(c, actor)
                persona = crear_persona(c, n, "", self._b.reloj(), sistema=False)
                codigo = self._emitir_codigo(c, persona)
                self._b.anotar(c, actor, "crear_cuenta", objeto=persona, motivo=motivo)
        except sqlite3.IntegrityError:
            raise OrdenNoAplicable from None
        return codigo

    @del_sistema
    def restablecer_contrasena(self, actor: str, persona_id: str, motivo: str) -> CodigoView:
        """La de otra persona: la anterior deja de valer ya, se cierran sus sesiones y pone una nueva con el código. La propia se cambia
        con `cambiar_contrasena`."""
        motivo = motivo_valido(motivo)
        with self._b.cambiar() as c:
            self._exigir_sistema(c, actor)
            if actor == persona_id:
                raise OrdenNoAplicable
            if not c.execute("UPDATE personas SET contrasena='' WHERE persona_id=?", (persona_id,)).rowcount:
                raise NoEncontrado
            self._revocar(c, persona_id)
            codigo = self._emitir_codigo(c, persona_id)
            self._b.anotar(c, actor, "restablecer_contrasena", objeto=persona_id, motivo=motivo)
        return codigo

    @del_sistema
    def cambiar_cuenta(self, actor: str, persona_id: str, motivo: str, *, activa: bool | None = None, sistema: bool | None = None) -> None:
        """Siempre queda al menos una persona activa que administra el sistema."""
        motivo = motivo_valido(motivo)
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
            self._b.anotar(c, actor, "cambiar_cuenta", objeto=persona_id, activa=activa, sistema=sistema, motivo=motivo)
