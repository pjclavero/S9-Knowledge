"""El grafo, por vecindades, y la cronología, una dimensión cada vez."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from s9k_contrato.web import DimensionTemporal, TimelineItem

from .. import textos
from ..consultas import LIMITE_MAXIMO, Pagina, paginar
from ..errores import NoEncontrado, PeticionInvalida
from ..vistas import AristaView, GrafoView
from . import etiquetas
from .nucleo import LIMITE, Boveda, Web, entero
from .rutas_boveda import BASE

#: Entidades que se piden cada vez y las que caben en pantalla. Se dicen las dos; nunca se dibuja la bóveda entera.
POR_PASO, EN_PANTALLA = 40, 150
DE_SESION = (DimensionTemporal.sesion_origen, DimensionTemporal.revelacion)


def registrar(app: FastAPI, web: Web) -> None:
    def pedida(request: Request, b: Boveda, entity_id: str) -> tuple[GrafoView, int]:
        limite = entero(request, "limite", POR_PASO)
        if not 2 <= limite <= EN_PANTALLA:
            raise PeticionInvalida
        return b.q.vecindad(entity_id, 1, limite), limite

    def marcas(b: Boveda, a: AristaView) -> list[str]:
        return etiquetas.matices(a, b.nombrar(a.attribution.speaker_entity_id) if a.attribution else None)

    @app.get(BASE + "/grafo", response_model=None)
    def elegir(request: Request, vault_id: str) -> Response:
        """Por dónde empezar."""
        b, escrito = Boveda(web, request, vault_id), request.query_params.get("q", "")
        if len(escrito) > 100:
            raise PeticionInvalida
        hay = b.q.autocompletar(escrito, 30) if escrito.strip() else None
        return web.pagina(request, "grafo_inicio.html", boveda=b, escrito=escrito, hay=hay)

    @app.get(BASE + "/entidades/{entity_id}/grafo", response_model=None)
    def grafo(request: Request, vault_id: str, entity_id: str) -> Response:
        """La tabla vale sin JavaScript; con él, se añade el dibujo."""
        b = Boveda(web, request, vault_id)
        g, limite = pedida(request, b, entity_id)
        return web.pagina(request, "grafo.html", boveda=b, g=g, centro=next(n for n in g.nodes if n.entity_id == entity_id), limite=limite,
                          tope=EN_PANTALLA, nombres={n.entity_id: n.label for n in g.nodes}, marcas={a.claim_id: marcas(b, a) for a in g.edges})

    @app.get(BASE + "/entidades/{entity_id}/vecindad", response_model=None)
    def vecindad(request: Request, vault_id: str, entity_id: str) -> Response:
        """Lo mismo que la tabla, para el dibujo. Las direcciones salen de aquí: el navegador no compone ninguna."""
        b = Boveda(web, request, vault_id)
        g, limite = pedida(request, b, entity_id)
        nodos = [{"id": n.entity_id, "nombre": n.label, "tipo": n.entity_type.label_es, "ficha": b.enlace(f"/entidades/{n.entity_id}"),
                  "vecindad": b.enlace(f"/entidades/{n.entity_id}/vecindad"), "grafo": b.enlace(f"/entidades/{n.entity_id}/grafo")} for n in g.nodes]
        aristas = [{"id": a.claim_id, "de": a.source, "a": a.target, "relacion": a.predicate.label_es, "niega": etiquetas.niega(a),
                    "dirigida": a.directed, "matices": marcas(b, a), "afirmacion": b.enlace(f"/afirmaciones/{a.claim_id}")} for a in g.edges]
        return JSONResponse({"centro": entity_id, "limite": limite, "recortado": g.truncated, "nodos": nodos, "aristas": aristas})

    # ------------------------------------------------------------- cronología
    def por_sesiones(b: Boveda, d: DimensionTemporal, entity_id: str | None, desde: int, ven: set[str]) -> Pagina[TimelineItem]:
        """Lo de las sesiones que no ve quien lee va junto, al final y por su texto, una vez cada cosa: su sitio entre las demás, o repetirlo,
        diría cuántas hay y dónde caen."""
        todo: list[TimelineItem] = []
        while (p := b.q.linea_temporal(d, entity_id, len(todo), LIMITE_MAXIMO)).elementos:
            todo += p.elementos
            if len(todo) >= p.total:
                break
        suyo = [i for i in todo if i.time.session_id in ven]
        ya = {(i.claim_id, i.event_id, i.label_es) for i in suyo}
        resto = {k: i for i in todo if (k := (i.claim_id, i.event_id, i.label_es)) not in ya}
        return paginar([*suyo, *(resto[k] for k in sorted(resto, key=lambda k: (k[2].casefold(), k[2], k[0] or "", k[1] or "")))], desde, LIMITE)

    def cronologia(request: Request, vault_id: str, entity_id: str | None) -> Response:
        b = Boveda(web, request, vault_id)
        try:
            d = DimensionTemporal(request.query_params.get("dimension") or DimensionTemporal.mundo)
        except ValueError:
            raise PeticionInvalida from None
        sesiones, desde = {s.session_id: s for s in b.q.sesiones()}, entero(request, "desde")
        pagina = por_sesiones(b, d, entity_id, desde, {*sesiones}) if d in DE_SESION else b.q.linea_temporal(d, entity_id, desde, LIMITE)
        varias = len({s.ambito_id for s in sesiones.values()}) > 1

        def titulo(i: TimelineItem) -> str:
            """Cada calendario y cada sesión, aparte: entre calendarios no hay orden que valga."""
            if i.session_order is not None:
                s = sesiones.get(i.time.session_id or "")
                if s is None:                                 # lo mismo que en las revelaciones, sin decir que hay una sesión
                    return textos.revelado()
                # El número, solo si lo da el servicio: diría a los demás cuántas hay que no ven.
                return " · ".join(x for x in (b.nombre_ambito(s.ambito_id) if varias else None, f"Sesión {s.orden}" if s.orden is not None else None, s.titulo) if x)
            c = (i.time.calendar or "").strip()
            return f"Calendario {c}" if c and c != "desconocido" else "Sin calendario conocido"

        tramos: list[dict[str, Any]] = []
        for i in pagina.elementos:
            t = titulo(i)
            if not tramos or tramos[-1]["titulo"] != t:
                tramos.append({"titulo": t, "filas": []})
            try:
                c = b.q.afirmacion(i.claim_id) if i.claim_id else None      # con sus matices: un rumor no parece un hecho
            except NoEncontrado:
                c = None
            tramos[-1]["filas"].append((i, c))
        return web.pagina(request, "cronologia.html", boveda=b, d=d, dimensiones=list(DimensionTemporal), pagina=pagina, tramos=tramos,
                          f=b.q.ficha(entity_id) if entity_id else None, ruta=f"/entidades/{entity_id}/cronologia" if entity_id else "/cronologia")

    @app.get(BASE + "/cronologia", response_model=None)
    def de_la_boveda(request: Request, vault_id: str) -> Response:
        return cronologia(request, vault_id, None)

    @app.get(BASE + "/entidades/{entity_id}/cronologia", response_model=None)
    def de_una_entidad(request: Request, vault_id: str, entity_id: str) -> Response:
        return cronologia(request, vault_id, entity_id)
