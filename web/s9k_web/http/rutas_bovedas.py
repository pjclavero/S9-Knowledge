"""Las bóvedas, para quien administra el sistema: cuáles hay, cómo se llaman, y cuáles son públicas."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.ids import ambito_raiz

from .. import textos
from ..errores import (CredencialesInvalidas, DemasiadosALaVez, DemasiadosIntentos, NoDisponible, NoEncontrado, OrdenNoAplicable, PeticionInvalida,
                       SinConfirmar)
from .nucleo import Web, falta_motivo, formulario, ir
from .sesion import origen_de

BOVEDAS = "/administracion/bovedas"
PUBLICA = BOVEDAS + "/{vault_id}/publica"
NOMBRE = BOVEDAS + "/{vault_id}/nombre"


def registrar(app: FastAPI, web: Web) -> None:
    def quien(request: Request) -> str:
        yo = web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        return yo

    def publicas() -> set[str]:
        return set(web.s.bovedas_de(None))                    # las que se abren sin haber entrado

    @app.get(BOVEDAS, response_model=None)
    def bovedas(request: Request) -> Response:
        yo, p = quien(request), publicas()
        todas = sorted(web.todas() | p)
        try:
            omitidas = web.ordenes_del_panel().carpetas_omitidas(yo)
        except (OrdenNoAplicable, OSError):                  # sin acceso a las carpetas: la página vale igual
            omitidas = []
        return web.pagina(request, "bovedas_sistema.html", todas=todas, publicas=p, raiz=ambito_raiz, omitidas=omitidas,
                          nombres=web.accesos().nombres_de_bovedas(yo, todas))

    # ------------------------------------------------------------- prepararla, o cambiarle el nombre
    def nombre_actual(yo: str, vault_id: str) -> str | None:
        """`None` es «sin preparar». Si no se ha podido leer no se dice eso: se ofrecería prepararla y perdería el nombre que tuviera."""
        nombres = web.accesos().nombres_de_bovedas(yo, [vault_id])
        if vault_id not in nombres:
            raise NoDisponible
        return nombres[vault_id]

    def con_nombre(request: Request, yo: str, vault_id: str, estado: int = 200, errores: list[str] | None = None,
                   escrito: str | None = None, motivo: str = "") -> Response:
        if vault_id not in web.todas():
            raise NoEncontrado
        actual = nombre_actual(yo, vault_id)
        return web.pagina(request, "preparar.html", estado, vault_id=vault_id, actual=actual, errores=errores or [], motivo=motivo,
                          escrito=(actual or "") if escrito is None else escrito)

    @app.get(NOMBRE, response_model=None)
    def ver_nombre(request: Request, vault_id: str) -> Response:
        return con_nombre(request, quien(request), vault_id)

    @app.post(NOMBRE, response_model=None)
    def poner_nombre(request: Request, vault_id: str) -> Response:
        f, yo = formulario(request), quien(request)
        nombre, motivo = f.texto("nombre"), f.texto("motivo")
        errores = falta_motivo(motivo)
        if not 0 < len(nombre.strip()) <= 200:
            errores = [*errores, "Escribe su nombre, de hasta 200 caracteres."]
        if errores:
            return con_nombre(request, yo, vault_id, PeticionInvalida.estado, errores, nombre, motivo)
        if vault_id not in web.todas():
            raise NoEncontrado
        nueva = nombre_actual(yo, vault_id) is None
        try:
            web.ordenes_del_panel().preparar_boveda(yo, vault_id, nombre, motivo)
        except (OrdenNoAplicable, SinConfirmar) as e:
            return con_nombre(request, yo, vault_id, e.estado, [e.mensaje_es], nombre, motivo)
        return ir(BOVEDAS, aviso="boveda_preparada" if nueva else "boveda_con_otro_nombre")

    # ------------------------------------------------------------- hacerla pública

    def pantalla(request: Request, vault_id: str, estado: int = 200, errores: list[str] | None = None, motivo: str = "") -> Response:
        p = publicas()
        if vault_id not in p and vault_id not in web.todas():
            raise NoEncontrado
        return web.pagina(request, "publicar.html", estado, vault_id=vault_id, publica=vault_id in p, que_significa=textos.PUBLICAR_BOVEDA,
                          errores=errores or [], motivo=motivo)

    @app.get(PUBLICA, response_model=None)
    def ver(request: Request, vault_id: str) -> Response:
        quien(request)
        return pantalla(request, vault_id)

    @app.post(PUBLICA, response_model=None)
    def cambiar(request: Request, vault_id: str) -> Response:
        f, yo = formulario(request), quien(request)
        publica, motivo = {"si": True, "no": False}.get(f.texto("publica")), f.texto("motivo")
        if publica is None:
            raise PeticionInvalida
        errores, estado = falta_motivo(motivo), PeticionInvalida.estado
        if errores:
            return pantalla(request, vault_id, estado, errores)
        if publica and vault_id not in web.todas():
            raise NoEncontrado
        try:
            web.accesos().publicar_boveda(yo, vault_id, publica, motivo, f.texto("clave") if publica else None,
                                          origen_de(request, web.ajustes.proxies))
        except CredencialesInvalidas:
            return pantalla(request, vault_id, estado, ["Tu contraseña no es correcta."], motivo)
        except (DemasiadosIntentos, DemasiadosALaVez, OrdenNoAplicable) as e:
            return pantalla(request, vault_id, e.estado, [e.mensaje_es], motivo)
        return ir(BOVEDAS, aviso="boveda_publicada" if publica else "boveda_no_publicada")
