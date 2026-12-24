"""Cuentas de la web, para quien administra el sistema. Lo comprueba el servicio en cada orden."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from ..errores import NoEncontrado, OrdenNoAplicable, PeticionInvalida
from .nucleo import Web, formulario, ir
from .rutas_acceso import fallos_de_contrasena

BASE = "/administracion/cuentas"
#: Lo que se puede pedir en la ficha de una cuenta: qué hace y con qué argumento.
CAMBIOS = {"activar": {"activa": True}, "desactivar": {"activa": False}, "dar_administracion": {"sistema": True},
           "quitar_administracion": {"sistema": False}}
_SIN_MOTIVO = "Escribe el motivo: queda en el registro."


def _motivo(texto: str) -> list[str]:
    return [] if 0 < len(texto.strip()) <= 500 else [_SIN_MOTIVO]


def registrar(app: FastAPI, web: Web) -> None:
    def lista(request: Request, estado: int = 200, errores: list[str] | None = None, escrito: str = "", motivo: str = "") -> Response:
        cuentas = web.s.cuentas.cuentas(web.exigir_persona(request))
        return web.pagina(request, "cuentas.html", estado, cuentas=cuentas, errores=errores or [], escrito=escrito, motivo=motivo)

    def ficha(request: Request, persona_id: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        yo = web.exigir_persona(request)
        cuenta = next((c for c in web.s.cuentas.cuentas(yo) if c["persona_id"] == persona_id), None)
        if cuenta is None:
            raise NoEncontrado
        return web.pagina(request, "cuenta_ajena.html", estado, cuenta=cuenta, errores=errores or [], propia=persona_id == yo)

    @app.get(BASE, response_model=None)
    def ver_cuentas(request: Request) -> Response:
        return lista(request)

    @app.post(BASE, response_model=None)
    def crear(request: Request) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)                      # antes de contestar nada sobre lo escrito
        nombre, nueva, motivo = f.texto("nombre"), f.texto("nueva"), f.texto("motivo")
        errores, estado = fallos_de_contrasena(nueva, f.texto("repetida"), nombre) + _motivo(motivo), PeticionInvalida.estado
        if not errores:
            try:
                web.s.cuentas.crear_cuenta(yo, nombre, nueva, motivo)
                return ir(BASE, aviso="cuenta_creada")
            except PeticionInvalida:
                errores = ["El nombre no es válido: entre 1 y 64 caracteres, sin caracteres de control."]
            except OrdenNoAplicable as e:
                estado, errores = e.estado, ["Ya hay una cuenta con ese nombre."]
        return lista(request, estado, errores, nombre, motivo)

    @app.get(BASE + "/{persona_id}", response_model=None)
    def ver_cuenta_ajena(request: Request, persona_id: str) -> Response:
        return ficha(request, persona_id)

    @app.post(BASE + "/{persona_id}/contrasena", response_model=None)
    def restablecer(request: Request, persona_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        nueva, motivo = f.texto("nueva"), f.texto("motivo")
        errores = fallos_de_contrasena(nueva, f.texto("repetida"), web.s.cuentas.nombre_de(persona_id)) + _motivo(motivo)
        if errores:
            return ficha(request, persona_id, PeticionInvalida.estado, errores)
        web.s.cuentas.restablecer_contrasena(yo, persona_id, nueva, motivo)
        return ir(f"{BASE}/{persona_id}", aviso="contrasena_restablecida")

    @app.post(BASE + "/{persona_id}/estado", response_model=None)
    def cambiar_estado(request: Request, persona_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        cambio, motivo = CAMBIOS.get(f.texto("cambio")), f.texto("motivo")
        if cambio is None:
            raise PeticionInvalida
        if errores := _motivo(motivo):
            return ficha(request, persona_id, PeticionInvalida.estado, errores)
        try:
            web.s.cuentas.cambiar_cuenta(yo, persona_id, motivo, **cambio)
        except OrdenNoAplicable as e:
            return ficha(request, persona_id, e.estado, ["Tiene que quedar al menos una persona activa que administre el sistema. No se ha "
                                                         "cambiado nada."])
        return ir(f"{BASE}/{persona_id}", aviso="cuenta_cambiada")
