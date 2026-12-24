"""Las bóvedas, para quien administra el sistema: cuáles hay y cuáles son públicas."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.ids import ambito_raiz

from .. import textos
from ..errores import CredencialesInvalidas, DemasiadosALaVez, DemasiadosIntentos, NoEncontrado, OrdenNoAplicable, PeticionInvalida
from .nucleo import Web, falta_motivo, formulario, ir
from .sesion import origen_de

BOVEDAS = "/administracion/bovedas"
PUBLICA = BOVEDAS + "/{vault_id}/publica"


def registrar(app: FastAPI, web: Web) -> None:
    def quien(request: Request) -> str:
        yo = web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        return yo

    def publicas() -> set[str]:
        return set(web.s.bovedas_de(None))                    # las que se abren sin haber entrado

    @app.get(BOVEDAS, response_model=None)
    def bovedas(request: Request) -> Response:
        quien(request)
        p = publicas()
        return web.pagina(request, "bovedas_sistema.html", todas=sorted(web.todas() | p), publicas=p, raiz=ambito_raiz)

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
