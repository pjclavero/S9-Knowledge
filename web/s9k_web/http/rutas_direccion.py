"""Dirigir una campaña o una partida: mirar como otro."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from .nucleo import Boveda, Web
from .rutas_boveda import BASE

#: Cómo se llama cada clase de «ver como», en el orden en que se ofrecen.
CLASES = {"personaje": "Personajes", "grupo": "Grupos", "persona": "Personas"}


def registrar(app: FastAPI, web: Web) -> None:
    @app.get(BASE + "/ver-como", response_model=None)
    def ver_como(request: Request, vault_id: str) -> Response:
        """A quién y en qué sesión. Elegirlo es una lectura: abre el árbol con esa mirada."""
        b = Boveda(web, request, vault_id)
        vs = web.s.lectura.perspectivas(vault_id, b.exigir_ordenes(), b.activo)
        return web.pagina(request, "ver_como.html", boveda=b, hay=[(t, [v for v in vs if v.clase == c]) for c, t in CLASES.items()],
                          sesiones=[s for s in b.q.sesiones() if s.ambito_id == b.activo])
