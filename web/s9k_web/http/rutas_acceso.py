"""Entrar, salir y la contraseña propia."""
from __future__ import annotations

import re

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from .. import contrasenas
from ..errores import CredencialesInvalidas, DemasiadosALaVez, DemasiadosIntentos, ErrorLectura, PeticionInvalida
from .nucleo import AVISOS, Web, formulario, ir
from .sesion import CODIGO, COOKIE, COOKIE_PREVIA, ENTRAR, origen_de, poner, previa, quitar, token

#: Un camino de esta misma web: una sola barra al principio y nada que un navegador pueda leer como otro sitio.
_LOCAL = re.compile(r"/(?:[A-Za-z0-9_:%.~-][A-Za-z0-9_:%./~?=&+-]*)?")
#: Fallos de quien escribe la contraseña: se vuelve al formulario con su mensaje.
_DE_ENTRADA = (CredencialesInvalidas, DemasiadosIntentos, DemasiadosALaVez)


def siguiente_valido(ruta: str) -> str:
    return ruta if len(ruta) <= 2000 and _LOCAL.fullmatch(ruta) and not ruta.startswith(ENTRAR) else "/"


def fallos_de_contrasena(nueva: str, repetida: str, nombre: str) -> list[str]:
    """Lo que se puede explicar antes de pedirlo. La regla la impone el servicio."""
    return contrasenas.problemas(nueva, nombre) + ([] if nueva == repetida else ["Las dos contraseñas nuevas no coinciden."])


def registrar(app: FastAPI, web: Web) -> None:
    def entrada(request: Request, estado: int = 200, error: str | None = None, siguiente: str = "/") -> HTMLResponse:
        valor, nueva = previa(request)
        r = web.html("entrar.html", estado, csrf=token(valor), error=error, siguiente=siguiente,
                     aviso=AVISOS.get(request.query_params.get("aviso", "")) if error is None else None)
        if nueva:
            poner(r, COOKIE_PREVIA, valor)
        return r

    @app.get(ENTRAR, response_model=None)
    def ver_entrada(request: Request) -> Response:
        siguiente = siguiente_valido(request.query_params.get("siguiente", "/"))
        return ir(siguiente) if web.persona(request) is not None else entrada(request, siguiente=siguiente)

    @app.post(ENTRAR, response_model=None)
    def entrar(request: Request) -> Response:
        f = formulario(request)
        siguiente = siguiente_valido(f.texto("siguiente") or "/")
        try:
            valor = web.s.cuentas.iniciar(f.texto("nombre"), f.texto("clave"), origen_de(request, web.ajustes.proxies))
        except (*_DE_ENTRADA, PeticionInvalida) as e:
            # Un nombre imposible se contesta como uno que no existe.
            e = CredencialesInvalidas() if isinstance(e, PeticionInvalida) else e
            return entrada(request, e.estado, e.mensaje_es, siguiente)
        anterior = request.cookies.get(COOKIE)
        if anterior:                                          # la que hubiera en este navegador deja de valer
            web.s.cuentas.cerrar(anterior)
        r = ir(siguiente)
        poner(r, COOKIE, valor)
        quitar(r, COOKIE_PREVIA)
        return r

    def canje(request: Request, estado: int = 200, errores: list[str] | None = None) -> HTMLResponse:
        valor, nueva = previa(request)
        r = web.html("codigo.html", estado, csrf=token(valor), errores=errores or [])
        if nueva:
            poner(r, COOKIE_PREVIA, valor)
        return r

    @app.get(CODIGO, response_model=None)
    def ver_canje(request: Request) -> Response:
        return canje(request)

    @app.post(CODIGO, response_model=None)
    def canjear(request: Request) -> Response:
        """Pone la contraseña con el código recibido. No inicia sesión."""
        f = formulario(request)
        nombre, nueva = f.texto("nombre"), f.texto("nueva")
        if errores := fallos_de_contrasena(nueva, f.texto("repetida"), nombre):
            return canje(request, PeticionInvalida.estado, errores)
        try:
            web.s.cuentas.canjear_codigo(nombre, f.texto("codigo").strip(), nueva, origen_de(request, web.ajustes.proxies))
        except (CredencialesInvalidas, PeticionInvalida):     # también un nombre imposible: no se dice cuál de las cosas falla
            return canje(request, CredencialesInvalidas.estado, ["El nombre o el código no son correctos, o el código ya se usó o ha caducado."])
        except (DemasiadosIntentos, DemasiadosALaVez) as e:
            return canje(request, e.estado, [e.mensaje_es])
        return ir(ENTRAR, aviso="contrasena_puesta")

    @app.post("/salir", response_model=None)
    def salir(request: Request) -> Response:
        web.s.cuentas.cerrar(request.cookies[COOKIE])
        r = ir(ENTRAR, aviso="sesion_cerrada")
        quitar(r, COOKIE)
        return r

    @app.get("/cuenta", response_model=None)
    def ver_cuenta(request: Request) -> Response:
        web.exigir_persona(request)
        return web.pagina(request, "cuenta.html", errores=[])

    @app.post("/cuenta/contrasena", response_model=None)
    def cambiar(request: Request) -> Response:
        f, persona = formulario(request), web.exigir_persona(request)
        nueva = f.texto("nueva")
        errores = fallos_de_contrasena(nueva, f.texto("repetida"), web.s.cuentas.nombre_de(persona))
        estado = PeticionInvalida.estado
        if not errores:
            try:
                web.s.cuentas.cambiar_contrasena(persona, f.texto("actual"), nueva, origen_de(request, web.ajustes.proxies))
            except _DE_ENTRADA as e:
                estado, errores = _explicar(e)
        if errores:
            return web.pagina(request, "cuenta.html", estado, errores=errores)
        r = ir(ENTRAR, aviso="contrasena_cambiada")
        quitar(r, COOKIE)
        return r


def _explicar(e: ErrorLectura) -> tuple[int, list[str]]:
    if isinstance(e, CredencialesInvalidas):
        return PeticionInvalida.estado, ["La contraseña actual no es correcta."]
    return e.estado, [e.mensaje_es]
