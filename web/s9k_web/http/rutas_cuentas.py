"""Cuentas de la web, para quien administra el sistema. Lo comprueba el servicio en cada orden."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.ids import ambito_raiz

from ..errores import NoEncontrado, OrdenNoAplicable, PeticionInvalida
from ..vistas import CodigoView
from .nucleo import ListaNoDisponible, Web, falta_motivo, formulario, ir

BASE = "/administracion/cuentas"
#: Lo que se puede pedir en la ficha de una cuenta: qué hace y con qué argumento.
CAMBIOS = {"activar": {"activa": True}, "desactivar": {"activa": False}, "dar_administracion": {"sistema": True},
           "quitar_administracion": {"sistema": False}}


def registrar(app: FastAPI, web: Web) -> None:
    def lista(request: Request, estado: int = 200, errores: list[str] | None = None, escrito: str = "", motivo: str = "") -> Response:
        yo = web.exigir_persona(request)
        cuentas = web.s.cuentas.cuentas(yo)
        try:                                                  # es la portada de la administración: solo los enlaces, sin mirar en ninguna
            bovedas = sorted(web.todas())
        except ListaNoDisponible:
            bovedas = []
        return web.pagina(request, "cuentas.html", estado, cuentas=cuentas, bovedas=bovedas, raiz=ambito_raiz,
                          errores=errores or [], escrito=escrito, motivo=motivo)

    def ficha(request: Request, persona_id: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        yo = web.exigir_persona(request)
        cuenta = next((c for c in web.s.cuentas.cuentas(yo) if c["persona_id"] == persona_id), None)
        if cuenta is None:
            raise NoEncontrado
        return web.pagina(request, "cuenta_ajena.html", estado, cuenta=cuenta, errores=errores or [], propia=persona_id == yo)

    def codigo(request: Request, x: CodigoView, que: str) -> Response:
        """La única vez que se enseña: ni en la dirección ni en el registro, y la respuesta no se guarda (`no-store`)."""
        return web.pagina(request, "codigo_nuevo.html", x=x, que=que, para=web.s.cuentas.nombre_de(x.persona_id))

    @app.get(BASE, response_model=None)
    def ver_cuentas(request: Request) -> Response:
        return lista(request)

    @app.post(BASE, response_model=None)
    def crear(request: Request) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)                      # antes de contestar nada sobre lo escrito
        nombre, motivo = f.texto("nombre"), f.texto("motivo")
        errores, estado = falta_motivo(motivo), PeticionInvalida.estado
        if not errores:
            try:
                return codigo(request, web.s.cuentas.crear_cuenta(yo, nombre, motivo), "Cuenta creada")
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
        motivo = f.texto("motivo")
        if errores := falta_motivo(motivo):
            return ficha(request, persona_id, PeticionInvalida.estado, errores)
        try:
            return codigo(request, web.s.cuentas.restablecer_contrasena(yo, persona_id, motivo), "Contraseña restablecida")
        except OrdenNoAplicable as e:
            return ficha(request, persona_id, e.estado, ["Es tu cuenta: cambia la contraseña desde «Tu cuenta»."])

    @app.post(BASE + "/{persona_id}/estado", response_model=None)
    def cambiar_estado(request: Request, persona_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        cambio, motivo = CAMBIOS.get(f.texto("cambio")), f.texto("motivo")
        if cambio is None:
            raise PeticionInvalida
        if errores := falta_motivo(motivo):
            return ficha(request, persona_id, PeticionInvalida.estado, errores)
        try:
            web.s.cuentas.cambiar_cuenta(yo, persona_id, motivo, **cambio)
        except OrdenNoAplicable as e:
            return ficha(request, persona_id, e.estado, ["Tiene que quedar al menos una persona activa que administre el sistema. No se ha "
                                                         "cambiado nada."])
        return ir(f"{BASE}/{persona_id}", aviso="cuenta_cambiada")
