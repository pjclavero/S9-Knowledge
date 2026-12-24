"""Dirigir una campaña o una partida: quién juega con quién, qué se le ha revelado a cada uno, y mirar como otro.

Campañas, partidas, sesiones, personajes y grupos son optativos: el menú solo enseña esto donde los hay."""
from __future__ import annotations

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.comun import ElementoRef, TipoElemento as T
from s9k_contrato.publicacion import Destinatario, TipoDestinatario

from ..consultas import paginar
from ..errores import OrdenNoAplicable, PeticionInvalida
from ..vistas import PerspectivaView, SesionView
from .nucleo import LIMITE, Boveda, Web, entero, falta_motivo, formulario, ir
from .rutas_boveda import BASE
from .rutas_ordenes import como_se_lee, elemento
from .sesion import Formulario

#: Cómo se llama cada clase de «ver como», en el orden en que se ofrecen.
CLASES = {"personaje": "Personajes", "grupo": "Grupos", "persona": "Personas"}
#: Lo que se revela desde su propia página. Una cita no: se ve con lo que respalda.
SE_REVELA = (T.afirmacion, T.entidad, T.evento, T.equivalencia_identidad, T.nombre, T.alias, T.documento)
A_LA_SESION = "sesion"


def registrar(app: FastAPI, web: Web) -> None:
    def quienes(b: Boveda) -> list[PerspectivaView]:
        """Los personajes, grupos y personas del ámbito elegido. Solo para quien lo dirige."""
        return web.s.lectura.perspectivas(b.id, b.exigir_dirigir(), b.activo)

    def sesiones(b: Boveda) -> list[SesionView]:
        return [s for s in b.q.sesiones() if s.ambito_id == b.activo]

    @app.get(BASE + "/ver-como", response_model=None)
    def ver_como(request: Request, vault_id: str) -> Response:
        """A quién y en qué sesión. Elegirlo es una lectura: abre el árbol con esa mirada."""
        b = Boveda(web, request, vault_id)
        vs = quienes(b)
        return web.pagina(request, "ver_como.html", boveda=b, hay=[(t, [v for v in vs if v.clase == c]) for c, t in CLASES.items()],
                          sesiones=sesiones(b))

    # ------------------------------------------------------------- la partida y sus personajes
    @app.get(BASE + "/partida", response_model=None)
    def partida(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        personajes: list = []
        if b.dirige():
            ms = b.accesos().miembros(b.exigir_ordenes(), b.id, b.activo)
            personajes = [(v, [x["nombre"] for x in ms if v.id in (x["personajes"] or ())]) for v in quienes(b) if v.clase == "personaje"]
        return web.pagina(request, "partida.html", boveda=b, sesiones=sesiones(b), personajes=personajes,
                          grupos=[g for g in b.q.grupos() if g.ambito_id == b.activo],
                          propuestas=len([x for x in b.q.propuestas() if x.ambito_id == b.activo]) if b.dirige() else 0)

    def el_personaje(request: Request, b: Boveda, entity_id: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        yo = b.exigir_dirigir()
        f = b.q.ficha(entity_id)
        registrado = any(v.id == entity_id for v in quienes(b) if v.clase == "personaje")
        ms = b.accesos().miembros(yo, b.id, b.activo) if registrado else []
        return web.pagina(request, "personaje.html", estado, boveda=b, f=f, registrado=registrado, errores=errores or [],
                          lo_juegan=[x for x in ms if entity_id in (x["personajes"] or ())],
                          otros=[x for x in ms if entity_id not in (x["personajes"] or ())], sesiones=sesiones(b))

    PERSONAJE = BASE + "/personajes/{entity_id}"

    @app.get(PERSONAJE, response_model=None)
    def personaje(request: Request, vault_id: str, entity_id: str) -> Response:
        return el_personaje(request, Boveda(web, request, vault_id), entity_id)

    @app.post(PERSONAJE, response_model=None)
    def cambiar_personaje(request: Request, vault_id: str, entity_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        yo, que, motivo, escrito = b.exigir_dirigir(), f.texto("que"), f.texto("motivo"), f.texto("tope").strip()
        b.q.ficha(entity_id)                                  # antes de contestar nada sobre lo escrito
        if que not in ("registrar", "vincular", "desvincular", "tope"):
            raise PeticionInvalida
        errores = falta_motivo(motivo)
        if que == "tope" and escrito and not (escrito.isascii() and escrito.isdigit() and len(escrito) <= 6):
            errores = [*errores, "La sesión es un número, o nada."]
        if errores:
            return el_personaje(request, b, entity_id, PeticionInvalida.estado, errores)
        a = b.accesos()
        try:
            if que == "registrar":
                a.registrar_personaje(yo, b.id, entity_id, b.activo, motivo)
            elif que == "tope":
                a.fijar_tope(yo, b.id, entity_id, b.activo, int(escrito) if escrito else None, motivo, personaje_de=b.activo)
            else:
                a.vincular(yo, b.id, f.texto("persona_id"), entity_id, b.activo, que == "vincular", motivo)
        except OrdenNoAplicable as e:
            return el_personaje(request, b, entity_id, e.estado, [e.mensaje_es])
        return ir(b.enlace(f"/personajes/{entity_id}", aviso="tope_cambiado" if que == "tope" else "personaje_cambiado"))

    # ------------------------------------------------------------- revelar
    def a_quien(b: Boveda, elegido: str, orden: str) -> tuple[Destinatario, str | None]:
        """Solo lo que se ofreció: cualquier otra cosa es una petición mal hecha."""
        sesion = next((s.session_id for s in sesiones(b) if s.session_id == orden), None)
        if orden and sesion is None:
            raise PeticionInvalida
        if elegido == A_LA_SESION:
            return Destinatario(tipo=TipoDestinatario.participantes_sesion), sesion
        v = next((v for v in quienes(b) if v.clase != "persona" and v.id == elegido), None)
        if v is None:
            raise PeticionInvalida
        return Destinatario(tipo=TipoDestinatario(v.clase), id=v.id), sesion

    def revelando(request: Request, b: Boveda, e: ElementoRef, estado: int = 200, errores: list[str] | None = None, f: Formulario | None = None) -> Response:
        b.exigir_dirigir()
        texto, _, volver = como_se_lee(request, b, e)
        vs = quienes(b)
        return web.pagina(request, "revelar.html", estado, boveda=b, e=e, texto=texto, volver=volver, errores=errores or [],
                          propios={"sub": e.subclave} if e.subclave else {}, a_la_sesion=A_LA_SESION,
                          personajes=[v for v in vs if v.clase == "personaje"], grupos=[g for g in b.q.grupos() if g.ambito_id == b.activo],
                          sesiones=sesiones(b), puesto={k: f.texto(k) if f else "" for k in ("destinatario", "sesion", "motivo")})

    @app.get(BASE + "/revelar/{tipo}/{elemento_id}", response_model=None)
    def revelar(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_dirigir()                                    # antes de mirar qué se pide
        return revelando(request, b, elemento(request, tipo, elemento_id, SE_REVELA))

    @app.post(BASE + "/revelar/{tipo}/{elemento_id}", response_model=None)
    def dar(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        b.exigir_dirigir()
        e = elemento(request, tipo, elemento_id, SE_REVELA)
        _, _, volver = como_se_lee(request, b, e)
        errores = falta_motivo(f.texto("motivo"))
        if not f.texto("destinatario"):
            errores = [*errores, "Elige a quién se lo revelas."]
        if f.texto("destinatario") == A_LA_SESION and not f.texto("sesion"):
            errores = [*errores, "Para revelárselo a quienes participan en una sesión hay que decir en cuál."]
        if errores:
            return revelando(request, b, e, PeticionInvalida.estado, errores, f)
        d, sesion = a_quien(b, f.texto("destinatario"), f.texto("sesion"))
        try:
            b.ordenar("revelar", [e], d, sesion, f.texto("motivo"))
        except OrdenNoAplicable as x:
            return revelando(request, b, e, x.estado, [x.mensaje_es], f)
        b.al_dia()
        return ir(b.enlace(volver, aviso="revelado"))

    # ------------------------------------------------------------- lo revelado y lo propuesto
    def reveladas(request: Request, b: Boveda, estado: int = 200, errores: list[str] | None = None) -> Response:
        return web.pagina(request, "revelaciones.html", estado, boveda=b, errores=errores or [], propuestas=b.q.propuestas(),
                          pagina=paginar(reversed(b.q.revelaciones()), entero(request, "desde"), LIMITE))

    @app.get(BASE + "/revelaciones", response_model=None)
    def revelaciones(request: Request, vault_id: str) -> Response:
        return reveladas(request, Boveda(web, request, vault_id))

    def decidir(request: Request, vault_id: str, orden: str, ident: str, aviso: str, *datos: bool) -> Response:
        b, motivo = Boveda(web, request, vault_id), formulario(request).texto("motivo")
        b.exigir_dirigir()
        if errores := falta_motivo(motivo):
            return reveladas(request, b, PeticionInvalida.estado, errores)
        try:
            b.ordenar(orden, ident, *datos, motivo)
        except OrdenNoAplicable as e:
            return reveladas(request, Boveda(web, request, vault_id), e.estado, [e.mensaje_es])
        b.al_dia()
        return ir(b.enlace("/revelaciones", aviso=aviso))

    @app.post(BASE + "/revelaciones/{revelacion_id}/anular", response_model=None)
    def anular(request: Request, vault_id: str, revelacion_id: str) -> Response:
        return decidir(request, vault_id, "revocar", revelacion_id, "revelacion_anulada")

    @app.post(BASE + "/propuestas/{propuesta_id}", response_model=None)
    def propuesta(request: Request, vault_id: str, propuesta_id: str) -> Response:
        aceptar = {"si": True, "no": False}.get(formulario(request).texto("aceptar"))
        if aceptar is None:
            raise PeticionInvalida
        return decidir(request, vault_id, "resolver_propuesta", propuesta_id, "propuesta_aceptada" if aceptar else "propuesta_descartada", aceptar)
