"""Dirigir una campaña o una partida: quién juega con quién, qué se le ha revelado a cada uno, y mirar como otro.

Campañas, partidas, sesiones, personajes y grupos son optativos: el menú solo enseña esto donde los hay."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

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

#: Cómo se llama cada clase de «ver como», en el orden en que se ofrecen.
CLASES = {"personaje": "Personajes", "grupo": "Grupos", "persona": "Personas"}
#: Lo que se revela desde su propia página. Una cita no: se ve con lo que respalda.
SE_REVELA = (T.afirmacion, T.entidad, T.evento, T.equivalencia_identidad, T.nombre, T.alias, T.documento)
A_LA_SESION = "sesion"
#: Que un personaje no alcance ninguna sesión se elige; dejarlo en blanco no lo hace.
SIN_SESION = "ninguna"


@dataclass(frozen=True)
class Reparto:
    """A quién llegaría una revelación, tal como se enseña antes de confirmarla."""

    destinatario: Destinatario
    a_es: str
    sesion: SesionView | None
    #: (personaje, quién lo juega).
    llegan: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def vista(self) -> str:
        """Cambia si cambia a quién llega. La comprobación que vale es la del escritor; esta evita confirmar lo que ya no es."""
        return hashlib.sha256(repr((self.destinatario.canonico(), self.sesion and self.sesion.session_id, self.llegan)).encode("utf-8")).hexdigest()


def sesiones(b: Boveda) -> list[SesionView]:
    """Las del ámbito elegido, en orden."""
    return [s for s in b.q.sesiones() if s.ambito_id == b.activo]


def registrar(app: FastAPI, web: Web) -> None:
    def quienes(b: Boveda) -> list[PerspectivaView]:
        """Los personajes, grupos y personas del ámbito elegido. Solo para quien lo dirige."""
        return web.s.lectura.perspectivas(b.id, b.exigir_dirigir(), b.activo)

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
        return web.pagina(request, "partida.html", boveda=b, registrados={v.id for v, _ in personajes}, sesiones=sesiones(b), personajes=personajes,
                          grupos=[g for g in b.q.grupos() if g.ambito_id == b.activo],
                          propuestas=len([x for x in b.q.propuestas() if x.ambito_id == b.activo]) if b.dirige() else 0)

    def el_personaje(request: Request, b: Boveda, entity_id: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        yo = b.exigir_dirigir()
        f = b.q.ficha(entity_id)
        registrado = any(v.id == entity_id for v in quienes(b) if v.clase == "personaje")
        ms = b.accesos().miembros(yo, b.id, b.activo) if registrado else []
        tope = next((x["tope"] for x in b.accesos().personajes(yo, b.id, b.activo) if x["personaje_id"] == entity_id), None) if registrado else None
        return web.pagina(request, "personaje.html", estado, boveda=b, f=f, registrado=registrado, errores=errores or [], tope=tope,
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
        if que == "tope" and escrito != SIN_SESION and not (escrito.isascii() and escrito.isdigit() and len(escrito) <= 6):
            errores = [*errores, "Elige hasta qué sesión alcanza, o que no alcance ninguna."]
        if errores:
            return el_personaje(request, b, entity_id, PeticionInvalida.estado, errores)
        a = b.accesos()
        try:
            if que == "registrar":
                a.registrar_personaje(yo, b.id, entity_id, b.activo, motivo)
            elif que == "tope":
                a.fijar_tope(yo, b.id, entity_id, b.activo, None if escrito == SIN_SESION else int(escrito), motivo, personaje_de=b.activo)
            else:
                a.vincular(yo, b.id, f.texto("persona_id"), entity_id, b.activo, que == "vincular", motivo)
        except OrdenNoAplicable as e:
            return el_personaje(request, b, entity_id, e.estado, [e.mensaje_es])
        return ir(b.enlace(f"/personajes/{entity_id}", aviso="tope_cambiado" if que == "tope" else "personaje_cambiado"))

    # ------------------------------------------------------------- revelar
    def reparto(b: Boveda, elegido: str, en: str) -> Reparto:
        """Solo lo que se ofreció: cualquier otra cosa es una petición mal hecha. De un grupo, quienes estaban en él en esa sesión."""
        s = next((s for s in sesiones(b) if s.session_id == en), None)
        if en and s is None:
            raise PeticionInvalida
        vs = quienes(b)
        ms = b.accesos().miembros(b.exigir_ordenes(), b.id, b.activo)

        def con_quien(nombre: str, ids: set[str]) -> tuple[str, tuple[str, ...]]:
            return nombre, tuple(sorted(x["nombre"] for x in ms if ids & set(x["personajes"] or ())))
        if elegido == A_LA_SESION:                            # de los participantes solo llega el nombre
            suyos = [(n, {v.id for v in vs if v.clase == "personaje" and v.nombre == n}) for n in (s.participantes or ()) if n] if s else []
            return Reparto(Destinatario(tipo=TipoDestinatario.participantes_sesion), "Quienes participan en la sesión", s, tuple(con_quien(*x) for x in suyos))
        v = next((v for v in vs if v.clase != "persona" and v.id == elegido), None)
        if v is None:
            raise PeticionInvalida
        d = Destinatario(tipo=TipoDestinatario(v.clase), id=v.id)
        if v.clase == "personaje":
            return Reparto(d, v.nombre, s, (con_quien(v.nombre, {v.id}),))
        g = next(g for g in b.q.grupos() if g.grupo_id == v.id)
        miembros = {x.personaje_id: x.nombre for x in g.miembros if s is not None and x.desde_sesion_orden <= s.orden
                    and (x.hasta_sesion_orden is None or s.orden < x.hasta_sesion_orden)}
        return Reparto(d, f"El grupo {v.nombre}", s, tuple(con_quien(n, {i}) for i, n in miembros.items()))

    def revelando(request: Request, b: Boveda, e: ElementoRef, elegido: str, en: str, estado: int = 200, errores: list[str] | None = None,
                  motivo: str = "") -> Response:
        """Primero a quién; después, a quién llega, y la confirmación."""
        texto, _, volver = como_se_lee(request, b, e)
        vs, r, avisos = quienes(b), None, errores or []
        grupos = [g for g in b.q.grupos() if g.ambito_id == b.activo]
        if elegido and not en and (elegido == A_LA_SESION or any(g.grupo_id == elegido for g in grupos)):
            estado, avisos = PeticionInvalida.estado, ["Para un grupo o para quienes participan en una sesión hay que decir en cuál: de ella depende a quién llega."]
        elif elegido:
            r = reparto(b, elegido, en)
        return web.pagina(request, "revelar.html", estado, boveda=b, e=e, texto=texto, volver=volver, errores=avisos, r=r,
                          ruta=f"/revelar/{e.tipo.value}/{e.id}", propios={"sub": e.subclave} if e.subclave else {}, a_la_sesion=A_LA_SESION,
                          personajes=[v for v in vs if v.clase == "personaje"], grupos=grupos, sesiones=sesiones(b), elegido=elegido, en=en, motivo=motivo)

    @app.get(BASE + "/revelar/{tipo}/{elemento_id}", response_model=None)
    def revelar(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_dirigir()                                    # antes de mirar qué se pide
        elegido, en = (request.query_params.get(k) or "" for k in ("destinatario", "en"))
        return revelando(request, b, elemento(request, tipo, elemento_id, SE_REVELA), elegido, en)

    @app.post(BASE + "/revelar/{tipo}/{elemento_id}", response_model=None)
    def dar(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        b.exigir_dirigir()
        b.al_dia()                                            # quién hay en el grupo, ahora
        b = Boveda(web, request, vault_id)
        e = elemento(request, tipo, elemento_id, SE_REVELA)
        _, _, volver = como_se_lee(request, b, e)
        elegido, en, motivo = (f.texto(k) for k in ("destinatario", "en", "motivo"))
        if not elegido:
            raise PeticionInvalida
        if errores := falta_motivo(motivo):
            return revelando(request, b, e, elegido, en, PeticionInvalida.estado, errores)
        r = reparto(b, elegido, en)
        if r.vista != f.texto("vista") or not r.llegan:
            return revelando(request, b, e, elegido, en, OrdenNoAplicable.estado,
                             ["No se ha revelado nada: a quién llega ha cambiado desde que lo miraste. Compruébalo y confírmalo otra vez."], motivo)
        try:
            b.ordenar("revelar", [e], r.destinatario, r.sesion.session_id if r.sesion else None, motivo)
        except OrdenNoAplicable as x:
            return revelando(request, b, e, elegido, en, x.estado, [x.mensaje_es], motivo)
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
