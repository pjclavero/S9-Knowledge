"""La aplicación: protección común, errores y rutas."""
from __future__ import annotations

import logging
import traceback
from urllib.parse import quote

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from s9k_integracion.origenes import MAX_SUBIDA
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..errores import ErrorLectura, NoEncontrado, PeticionInvalida, SesionNoValida, SubidaEnMarcha
from . import (rutas_acceso, rutas_accesos, rutas_boveda, rutas_bovedas, rutas_cola, rutas_conexiones, rutas_correccion, rutas_cuentas, rutas_direccion,
               rutas_grafo, rutas_ordenes, rutas_partida, rutas_proveedores)
from .nucleo import AQUI, Ajustes, Servicios, Web, ir
from .rutas_cola import SUBIDAS, exigir_subidas
from .sesion import ENTRAR, leer_formulario

_log = logging.getLogger("s9k_web.http")
ESTATICOS = "/estaticos"
LECTURA = ("GET", "HEAD")
#: Lo que hay que soltar cuando la petición termina, acabe como acabe.
AL_ACABAR = "s9k_al_acabar"
#: Nada en línea y nada de fuera. `same-origin` y no `no-referrer`: con este, el navegador manda «Origin: null» en los formularios.
CABECERAS = {
    "content-security-policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), geolocation=(), microphone=()",
}
_MENSAJES = {404: NoEncontrado.mensaje_es, 405: "Esa dirección no admite esta operación.", 400: PeticionInvalida.mensaje_es}


class Proteccion:
    """Cabeceras en TODA respuesta, también las de error, y ningún fallo con su detalle: ni al cliente ni al registro, donde el
    texto de una excepción puede llevar contenido de un documento."""

    def __init__(self, app: ASGIApp, web: Web) -> None:
        self.app, self.web = app, web

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        empezada = False
        scope[AL_ACABAR] = al_acabar = []

        async def enviar(m: Message) -> None:
            nonlocal empezada
            if m["type"] == "http.response.start":
                empezada = True
                publica = scope["path"].startswith(f"{ESTATICOS}/") and m["status"] in (200, 206, 304)
                propias = {**CABECERAS, "cache-control": "public, max-age=3600" if publica else "no-store"}
                m = {**m, "headers": [*((k, v) for k, v in m.get("headers", ()) if k.decode("latin-1").lower() not in propias),
                                      *((k.encode("ascii"), v.encode("ascii")) for k, v in propias.items())]}
            await send(m)
        try:
            await self.app(scope, receive, enviar)
        except Exception as e:                                # la última red
            donde = " < ".join(f"{f.name}:{f.lineno}" for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
            _log.error("fallo no previsto: %s en %s", type(e).__name__, donde)
            if empezada:
                raise ConnectionAbortedError("respuesta a medias") from None
            await self.web.html("error.html", 500, mensaje=ErrorLectura.mensaje_es)(scope, receive, enviar)
        finally:
            for f in al_acabar:
                f()


def _direccion(request: Request) -> str:
    """La que se pidió, para volver a ella después de entrar."""
    ruta = request.scope.get("raw_path") or quote(request.scope["path"]).encode("ascii")
    consulta = request.scope.get("query_string") or b""
    return ruta.decode("latin-1") + (f"?{consulta.decode('latin-1')}" if consulta else "")


def crear_aplicacion(servicios: Servicios, ajustes: Ajustes) -> FastAPI:
    web = Web(servicios, ajustes)

    async def proteger(request: Request) -> None:
        """Toda ruta pasa por aquí: lo que no sea de lectura trae un formulario nuestro, o no llega a la ruta."""
        if request.method not in LECTURA:
            sube = SUBIDAS.fullmatch(request.url.path)
            if sube and request.headers.get("content-type", "").lower().startswith("multipart/"):
                # Antes de recibir el fichero: puede ser grande, y no es para cualquiera.
                await run_in_threadpool(exigir_subidas, web, request, sube[1])
                if not web.subida.acquire(blocking=False):
                    raise SubidaEnMarcha
                request.scope[AL_ACABAR].append(web.subida.release)
            request.state.formulario = await leer_formulario(request, ajustes.origenes, MAX_SUBIDA if sube else 0)

    app = FastAPI(
        title="S9-Knowledge", dependencies=[Depends(proteger)], openapi_url=None, docs_url=None, redoc_url=None,
        redirect_slashes=False,                               # esa redirección se compone con la cabecera Host, que la pone el cliente
        # FastAPI la trae activada, con los mensajes de las excepciones, y un exportador que se enciende por el entorno.
        telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False, "auto_configure": False})
    app.add_middleware(Proteccion, web=web)

    def error_nuestro(request: Request, e: ErrorLectura) -> Response:
        lee = request.method in LECTURA
        # Sin haber entrado, lo que no existe y lo que no se ve llevan los dos a la entrada; ya dentro, los dos a la misma página.
        if isinstance(e, SesionNoValida) or (type(e) is NoEncontrado and lee and web.persona(request) is None):
            return ir(ENTRAR, siguiente=_direccion(request)) if lee else ir(ENTRAR, aviso="sesion_caducada")
        return web.error(request, e.estado, e.mensaje_es)

    def error_http(request: Request, e: HTTPException) -> Response:
        r = web.error(request, e.status_code, _MENSAJES.get(e.status_code, ErrorLectura.mensaje_es))
        if e.status_code == 405 and e.headers and "Allow" in e.headers:
            r.headers["allow"] = e.headers["Allow"]
        return r

    def mal_formada(request: Request, e: Exception) -> Response:
        return web.error(request, PeticionInvalida.estado, PeticionInvalida.mensaje_es)

    app.add_exception_handler(ErrorLectura, error_nuestro)    # type: ignore[arg-type]
    app.add_exception_handler(HTTPException, error_http)      # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, mal_formada)
    for rutas in (rutas_acceso, rutas_cuentas, rutas_accesos, rutas_bovedas, rutas_boveda, rutas_grafo, rutas_ordenes, rutas_direccion,
                  rutas_partida, rutas_correccion, rutas_cola, rutas_proveedores, rutas_conexiones):
        rutas.registrar(app, web)
    app.mount(ESTATICOS, StaticFiles(directory=AQUI / "estaticos"), name="estaticos")
    return app
