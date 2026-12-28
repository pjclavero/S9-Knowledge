"""Las conexiones con Nextcloud: alta, credencial, prueba qué bóvedas hay allí y si se pueden añadir documentos."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_integracion.errores import ConfiguracionInvalida, ErrorIntegracion

from ..errores import NoEncontrado, OrdenNoAplicable, PeticionInvalida
from .nucleo import Web, falta_motivo, formulario, ir
from .rutas_proveedores import dicho

CONEXIONES = "/administracion/conexiones"
UNA = CONEXIONES + "/{conexion}"
CAMPOS = ("nombre", "url_webdav", "usuario", "raiz")


def registrar(app: FastAPI, web: Web) -> None:
    def pedir(yo: str, orden: str, *datos: Any, **mas: Any) -> Any:
        return web.ordenes_del_panel().origenes(yo, orden, *datos, **mas)

    def quien(request: Request) -> str:
        yo = web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        return yo

    def lista(request: Request, yo: str, estado: int = 200, errores: list[str] | None = None, puesto: dict[str, str] | None = None) -> Response:
        try:
            xs = pedir(yo, "listar")
        except OrdenNoAplicable:
            xs = None
        return web.pagina(request, "conexiones.html", estado, xs=xs, errores=errores or [], puesto=puesto or {})

    @app.get(CONEXIONES, response_model=None)
    def conexiones(request: Request) -> Response:
        return lista(request, quien(request))

    @app.post(CONEXIONES, response_model=None)
    def alta(request: Request) -> Response:
        yo, f = quien(request), formulario(request)
        puesto, motivo = {k: f.texto(k).strip() for k in CAMPOS}, f.texto("motivo")
        if errores := falta_motivo(motivo):
            return lista(request, yo, PeticionInvalida.estado, errores, puesto)
        try:
            pedir(yo, "alta", **puesto, confirmar_publica=f.texto("confirmar_publica").strip() or None, motivo=motivo)
        except ErrorIntegracion as e:
            return lista(request, yo, PeticionInvalida.estado, [dicho(e)], puesto)
        return ir(f"{CONEXIONES}/{puesto['nombre']}", aviso="conexion_cambiada")

    def una(request: Request, yo: str, nombre: str, estado: int = 200, errores: list[str] | None = None, **mas: Any) -> Response:
        v = next((x for x in pedir(yo, "listar") if x["nombre"] == nombre), None)
        if v is None:
            raise NoEncontrado
        return web.pagina(request, "conexion.html", estado, **{"v": v, "errores": errores or [], "prueba": None, "hay": None, **mas})

    @app.get(UNA, response_model=None)
    def ver(request: Request, conexion: str) -> Response:
        try:
            return una(request, quien(request), conexion)
        except OrdenNoAplicable:
            raise NoEncontrado from None

    @app.post(UNA, response_model=None)
    def cambiar(request: Request, conexion: str) -> Response:
        """Probar y mirar qué bóvedas hay se conectan al servidor: por eso tampoco son un GET."""
        yo, f = quien(request), formulario(request)
        que, motivo = f.texto("que"), f.texto("motivo")
        if not any(x["nombre"] == conexion for x in pedir(yo, "listar")):
            raise NoEncontrado
        if que != "bovedas" and (errores := falta_motivo(motivo)):
            return una(request, yo, conexion, PeticionInvalida.estado, errores)
        try:
            if que == "bovedas":
                return una(request, yo, conexion, hay=pedir(yo, "listar_bovedas", conexion))
            if que == "probar":
                return una(request, yo, conexion, prueba=pedir(yo, "probar", conexion, motivo=motivo))
            if que == "credencial":
                pedir(yo, "guardar_credencial", conexion, f.texto("credencial"), motivo=motivo)
            elif que == "borrar_credencial":
                pedir(yo, "borrar_credencial", conexion, motivo=motivo)
            elif que in ("admitir_subidas", "no_admitir_subidas"):
                pedir(yo, "admitir_subidas", conexion, que == "admitir_subidas", motivo=motivo)
            elif que == "baja":
                if f.texto("confirmacion").strip() != conexion:
                    raise ConfiguracionInvalida("para quitarla, escribe su nombre")
                pedir(yo, "baja", conexion, motivo=motivo)
                return ir(CONEXIONES, aviso="conexion_quitada")
            else:
                raise PeticionInvalida
        except ErrorIntegracion as e:
            return una(request, yo, conexion, PeticionInvalida.estado, [dicho(e)])
        return ir(f"{CONEXIONES}/{conexion}", aviso="conexion_cambiada")
