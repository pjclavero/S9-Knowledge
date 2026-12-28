"""Lectura de una bóveda: selector, árbol, ficha, afirmaciones, eventos, buscador y documentos."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.comun import ElementoRef, TipoElemento as T

from ..consultas import paginar
from ..errores import NoDisponible, NoEncontrado, PeticionInvalida
from .etiquetas import letra as inicial, natural
from .nucleo import LIMITE, Boveda, Web, entero

BASE = "/bovedas/{vault_id}"
#: Entidades que se enseñan de cada tipo en el árbol, y afirmaciones de cada clase en la ficha, antes de «ver todas».
EN_EL_ARBOL, EN_SU_TIPO, EN_LA_FICHA = 30, 100, 25


def registrar(app: FastAPI, web: Web) -> None:
    @app.get("/", response_model=None)
    def bovedas(request: Request) -> Response:
        """Las que el servicio abre a quien pide. Sin haber entrado, solo las públicas."""
        persona, vistas, ocupadas = web.persona(request), [], 0
        for v in web.s.bovedas_de(persona):
            try:
                vistas.append(web.s.lectura.abrir(v, persona).resumen())
            except NoEncontrado:
                continue
            except NoDisponible:
                ocupadas += 1                                 # es suya: el acceso se comprueba antes de cargarla
        return web.pagina(request, "bovedas.html", vistas=sorted(vistas, key=lambda x: (x.name.casefold(), x.vault_id)), ocupadas=ocupadas)

    @app.get(BASE, response_model=None)
    def arbol(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        nodos, tipo, desde = b.q.arbol(), request.query_params.get("tipo"), entero(request, "desde")
        if tipo:
            nodo = next((n for n in nodos if n.key == tipo), None)
            if nodo is None:
                raise NoEncontrado
            hijos, letra = sorted(nodo.children, key=lambda e: natural(e.label_es)), request.query_params.get("letra") or None
            letras = sorted({inicial(e.label_es) for e in hijos}) if len(hijos) > EN_SU_TIPO else []
            return web.pagina(request, "tipo.html", boveda=b, nodo=nodo, letras=letras, letra=letra,
                              pagina=paginar([e for e in hijos if letra in (None, inicial(e.label_es))], desde, EN_SU_TIPO))
        nodos = [n.model_copy(update={"children": sorted(n.children, key=lambda e: natural(e.label_es))}) for n in nodos]
        return web.pagina(request, "arbol.html", boveda=b, nodos=nodos, limite=EN_EL_ARBOL)

    @app.get(BASE + "/entidades/{entity_id}", response_model=None)
    def ficha(request: Request, vault_id: str, entity_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        f = b.q.ficha(entity_id)
        try:
            propio = b.q.evento(entity_id) if f.is_event else None
        except NoEncontrado:
            propio = None
        por_nombre = lambda cs: sorted(cs, key=lambda c: (natural(c.predicate.label_es), natural(c.object_label or ""), natural(c.subject_label)))  # noqa: E731
        f = f.model_copy(update={k: por_nombre(getattr(f, k)) for k in ("attributes", "outgoing", "incoming")})
        return web.pagina(request, "ficha.html", boveda=b, f=f, evento=propio, eventos=[b.q.evento(i) for i in f.events],
                          nombres=[v for v in b.q.nombres_y_descripciones(entity_id) if b.puede_clasificar(v.ambito_id)] if b.persona else [],
                          iguales=b.q.equivalencias(entity_id), limite=EN_LA_FICHA,
                          historial=b.q.historial(ElementoRef(tipo=T.entidad, id=entity_id)))

    @app.get(BASE + "/entidades/{entity_id}/afirmaciones", response_model=None)
    def de_entidad(request: Request, vault_id: str, entity_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        return web.pagina(request, "afirmaciones.html", boveda=b, f=b.q.ficha(entity_id),
                          pagina=b.q.afirmaciones(entity_id, entero(request, "desde"), LIMITE))

    @app.get(BASE + "/afirmaciones/{claim_id}", response_model=None)
    def afirmacion(request: Request, vault_id: str, claim_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        c = b.q.afirmacion(claim_id)
        opuestas = [(x, [b.q.afirmacion(i) for i in x.claim_ids if i != c.claim_id]) for x in b.q.contradicciones() if c.claim_id in x.claim_ids]
        return web.pagina(request, "afirmacion.html", boveda=b, c=c, opuestas=opuestas,
                          historial=b.q.historial(ElementoRef(tipo=T.afirmacion, id=c.claim_id)))

    @app.get(BASE + "/eventos/{event_id}", response_model=None)
    def evento(request: Request, vault_id: str, event_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        return web.pagina(request, "evento.html", boveda=b, evento=b.q.evento(event_id),
                          historial=b.q.historial(ElementoRef(tipo=T.evento, id=event_id)))

    @app.get(BASE + "/cita/{evidence_id}", response_model=None)
    def cita(request: Request, vault_id: str, evidence_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        x, paginas = b.q.cita(evidence_id), web.s.paginas
        return web.pagina(request, "cita.html", boveda=b, x=x, hay_imagen=paginas is not None and paginas.hay(b.q.pagina_de_la_cita(evidence_id)))

    @app.get(BASE + "/cita/{evidence_id}/pagina", response_model=None)
    def pagina_de_la_cita(request: Request, vault_id: str, evidence_id: str) -> Response:
        """La imagen de su página del original. Quien no puede verla entera recibe lo mismo que si no existiera."""
        x = Boveda(web, request, vault_id).q.pagina_de_la_cita(evidence_id)
        if x is None or web.s.paginas is None:
            raise NoEncontrado
        return Response(web.s.paginas.imagen(x), media_type="image/jpeg")

    @app.get(BASE + "/buscar", response_model=None)
    def buscar(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        escrito, error, pagina, estado = request.query_params.get("q", ""), None, None, 200
        if escrito.strip():
            desde = entero(request, "desde")
            try:
                pagina = b.q.buscar(escrito, desde, LIMITE)
            except PeticionInvalida as e:
                estado, error = e.estado, "Escribe una búsqueda de hasta 500 caracteres."
        return web.pagina(request, "buscar.html", estado, boveda=b, escrito=escrito[:500], pagina=pagina, error=error)

    @app.get(BASE + "/documentos", response_model=None)
    def documentos(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        return web.pagina(request, "documentos.html", boveda=b, pagina=b.q.documentos(entero(request, "desde"), LIMITE))
