"""Quién accede a qué: bóvedas, permisos, pertenencia y última sesión de cada ámbito, y acceso excepcional.

Cada orden la comprueba `AdministracionAccesos`, que también impide concederse algo a uno mismo."""
from __future__ import annotations

import contextlib

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.comun import NivelAmbito
from s9k_contrato.ids import ambito_raiz
from s9k_contrato.web import Permiso

from .. import textos
from ..directorio import EXCEPCIONAL_S, GESTION
from ..errores import (CredencialesInvalidas, DemasiadosALaVez, DemasiadosIntentos, ErrorLectura, NoDisponible, NoEncontrado, OrdenNoAplicable,
                       PeticionInvalida, SinPermiso)
from ..vistas import AmbitoCreadoView
from .nucleo import Boveda, Web, falta_motivo, formulario, ir
from .rutas_boveda import BASE
from .sesion import Formulario, origen_de

ACCESOS = "/administracion/accesos/{persona_id}"
AMBITO = ACCESOS + "/{vault_id}/{ambito_id}"
EXCEPCIONAL = "/administracion/excepcional/{vault_id}/{ambito_id}"
AMBITOS = "/administracion/ambitos/{vault_id}/{ambito_id}"
SIN_NADIE = "/administracion/sin-nadie/{vault_id}/{ambito_id}"
#: Lo que nombra el aviso del servicio: con esto se decide lo pendiente.
PARA_DECIDIR = (Permiso.clasificar, Permiso.dirigir, Permiso.ver_secreto, Permiso.ver_futuro)
DURACIONES = {1800: "Media hora", 3600: "1 hora", 7200: "2 horas", EXCEPCIONAL_S: "4 horas"}


def registrar(app: FastAPI, web: Web) -> None:
    a = web.accesos()

    def administra(yo: str, vault_id: str, ambito_id: str) -> bool:
        """Quien solo dirige un ámbito gestiona menos cosas en él."""
        try:
            a.exigir(yo, vault_id, ambito_id, {Permiso.administrar})
        except (SinPermiso, NoEncontrado):
            return False
        return True

    def nombre_de_ambito(yo: str, persona_id: str, vault_id: str, ambito_id: str) -> str:
        """Lo da la administración o, a quien solo dirige, la propia bóveda."""
        try:
            for v in a.accesos_de(yo, persona_id):
                for x in v.ambitos:
                    if (v.vault_id, x.ambito.ambito_id) == (vault_id, ambito_id):
                        return x.ambito.nombre
        except (SinPermiso, NoEncontrado):
            pass
        try:
            return next((x.nombre for x in web.s.lectura.abrir(vault_id, yo).ambitos() if x.ambito_id == ambito_id), "este ámbito")
        except (NoEncontrado, NoDisponible):
            return "este ámbito"

    # ------------------------------------------------------------- una persona, en todas sus bóvedas
    def de_persona(request: Request, persona_id: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        yo = web.exigir_persona(request)
        suyas, sistema = a.accesos_de(yo, persona_id), web.administra(yo)
        faltan = sorted(web.todas() - {v.vault_id for v in suyas}) if sistema else []
        return web.pagina(request, "accesos.html", estado, persona_id=persona_id, para=web.s.cuentas.nombre_de(persona_id), suyas=suyas,
                          sistema=sistema, faltan=faltan, propia=persona_id == yo, errores=errores or [])

    @app.get(ACCESOS, response_model=None)
    def ver_accesos(request: Request, persona_id: str) -> Response:
        return de_persona(request, persona_id)

    @app.post(ACCESOS, response_model=None)
    def cambiar_acceso(request: Request, persona_id: str) -> Response:
        """A una bóveda entera."""
        f, yo = formulario(request), web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        dar = {"dar": True, "quitar": False}.get(f.texto("cambio"))
        if dar is None:
            raise PeticionInvalida
        vault_id, motivo = f.texto("vault_id"), f.texto("motivo")
        if errores := falta_motivo(motivo):
            return de_persona(request, persona_id, PeticionInvalida.estado, errores)
        if dar and vault_id not in web.todas():
            raise NoEncontrado
        try:
            a.fijar_acceso(yo, vault_id, persona_id, dar, motivo)
        except OrdenNoAplicable as e:
            return de_persona(request, persona_id, e.estado, [e.mensaje_es])
        return ir(f"/administracion/accesos/{persona_id}", aviso="acceso_dado" if dar else "acceso_quitado")

    # ------------------------------------------------------------- las personas de un ámbito
    @app.get(BASE + "/personas", response_model=None)
    def personas(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        yo = b.exigir_ordenes()
        gestiona = administra(yo, vault_id, b.activo)         # a quien solo dirige no se le dice nada de esto
        return web.pagina(request, "personas.html", boveda=b, yo=yo, miembros=b.accesos().miembros(yo, vault_id, b.activo),
                          mira_sin_nadie=gestiona, sin_nadie=bool(gestiona and b.accesos().avisos_sin_nadie(yo, vault_id, b.activo)),
                          excepcionales=b.accesos().excepcionales(yo, vault_id, b.activo))

    # ------------------------------------------------------------- lo que no ve nadie
    @app.get(SIN_NADIE, response_model=None)
    def sin_nadie(request: Request, vault_id: str, ambito_id: str) -> Response:
        """Cuánto hay pendiente que no ve nadie en ese ámbito y en los que cuelgan de él, y a quién darle el permiso. De qué es, no se dice."""
        yo = web.exigir_persona(request)
        try:
            a.exigir(yo, vault_id, ambito_id, GESTION)        # a quien dirige otra partida, lo mismo que si no existiera
            xs, personas = a.avisos_sin_nadie(yo, vault_id, ambito_id), a.miembros(yo, vault_id, ambito_id)
        except NoEncontrado:                                  # aún no se ha publicado nada en ella: a quien administra el sistema, que no hay nada
            if not (ambito_id == ambito_raiz(vault_id) and web.administra(yo) and vault_id in web.todas()):
                raise
            xs, personas = [], []
        # Los nombres de los ámbitos los da la administración de accesos, por cualquiera que entre en la bóveda.
        nombres: dict[str, str] = {}
        for p in personas:
            with contextlib.suppress(NoDisponible):           # mira en todas las bóvedas de esa persona: si otra no contesta, la página vale igual
                nombres = {x.ambito.ambito_id: x.ambito.nombre for v in a.accesos_de(yo, p["persona_id"]) if v.vault_id == vault_id for x in v.ambitos}
            if nombres:
                break
        try:                                                  # quien administra puede no entrar en ese ámbito: sin enlace a él
            entra = ambito_id in {x.ambito_id for x in web.s.lectura.abrir(vault_id, yo).ambitos()}
        except (NoEncontrado, NoDisponible):
            entra = False
        return web.pagina(request, "sin_nadie.html", vault_id=vault_id, ambito_id=ambito_id, nombres=nombres, hacen_falta=PARA_DECIDIR, yo=yo,
                          suyos=[(x, a.miembros(yo, vault_id, x.ambito_id)) for x in xs], entra=entra)

    # ------------------------------------------------------------- una persona en un ámbito
    def en_ambito(request: Request, persona_id: str, vault_id: str, ambito_id: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        yo = web.exigir_persona(request)
        x = next((m for m in a.miembros(yo, vault_id, ambito_id) if m["persona_id"] == persona_id), None)
        if x is None:
            raise NoEncontrado
        return web.pagina(request, "acceso_ambito.html", estado, x=x, vault_id=vault_id, ambito_id=ambito_id,
                          administra_ambito=administra(yo, vault_id, ambito_id), donde=nombre_de_ambito(yo, persona_id, vault_id, ambito_id),
                          errores=errores or [])

    @app.get(AMBITO, response_model=None)
    def ver_en_ambito(request: Request, persona_id: str, vault_id: str, ambito_id: str) -> Response:
        return en_ambito(request, persona_id, vault_id, ambito_id)

    @app.post(AMBITO, response_model=None)
    def cambiar_en_ambito(request: Request, persona_id: str, vault_id: str, ambito_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        a.miembros(yo, vault_id, ambito_id)                   # antes de contestar nada sobre lo escrito
        que, motivo, escrito = f.texto("que"), f.texto("motivo"), f.texto("tope").strip()
        pertenece = {"si": True, "no": False}.get(f.texto("pertenece"))
        if que not in ("permisos", "pertenencia", "tope") or (que == "pertenencia" and pertenece is None):
            raise PeticionInvalida
        errores = falta_motivo(motivo)
        if que == "tope" and escrito and not (escrito.isascii() and escrito.isdigit() and len(escrito) <= 6):
            errores = [*errores, "La sesión es un número, o nada."]
        if errores:
            return en_ambito(request, persona_id, vault_id, ambito_id, PeticionInvalida.estado, errores)
        try:
            if que == "permisos":
                aviso = "permisos_cambiados"
                a.fijar_permisos(yo, vault_id, persona_id, ambito_id, f.lista("permiso"), motivo)
            elif que == "pertenencia":
                aviso = "pertenencia_cambiada"
                a.fijar_pertenencia(yo, vault_id, persona_id, ambito_id, pertenece is True, motivo)
            else:
                aviso = "tope_cambiado"
                a.fijar_tope(yo, vault_id, persona_id, ambito_id, int(escrito) if escrito else None, motivo)
        except OrdenNoAplicable as e:
            return en_ambito(request, persona_id, vault_id, ambito_id, e.estado, [e.mensaje_es])
        return ir(f"/administracion/accesos/{persona_id}/{vault_id}/{ambito_id}", aviso=aviso)

    # ------------------------------------------------------------- campañas, partidas y otros ámbitos
    def nuevo_ambito(request: Request, vault_id: str, padre_id: str, estado: int = 200, errores: list[str] | None = None,
                     f: Formulario | None = None, creado: AmbitoCreadoView | None = None) -> Response:
        yo, sin_publicar = web.exigir_persona(request), False
        try:
            a.exigir(yo, vault_id, padre_id, GESTION)
        except NoEncontrado:                                  # aún no se ha publicado nada en ella: se le explica a quien administra el sistema
            sin_publicar = padre_id == ambito_raiz(vault_id) and web.administra(yo) and vault_id in web.todas()
            if not sin_publicar:
                raise
        if not sin_publicar:
            a.exigir(yo, vault_id, padre_id, {Permiso.administrar})
        return web.pagina(request, "ambito_nuevo.html", estado, vault_id=vault_id, padre_id=padre_id, sin_publicar=sin_publicar, creado=creado,
                          donde="la bóveda" if padre_id == ambito_raiz(vault_id) else nombre_de_ambito(yo, yo, vault_id, padre_id),
                          personas=a.miembros(yo, vault_id, padre_id) if creado else [],
                          niveles=[n for n in NivelAmbito if n != NivelAmbito.boveda],
                          puesto={k: f.texto(k) if f else "" for k in ("nivel", "nombre", "motivo")}, errores=errores or [])

    @app.get(AMBITOS, response_model=None)
    def ver_nuevo_ambito(request: Request, vault_id: str, ambito_id: str) -> Response:
        return nuevo_ambito(request, vault_id, ambito_id)

    @app.post(AMBITOS, response_model=None)
    def crear_ambito(request: Request, vault_id: str, ambito_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        a.exigir(yo, vault_id, ambito_id, GESTION)
        errores = falta_motivo(f.texto("motivo"))
        if not 0 < len(f.texto("nombre").strip()) <= 200:
            errores = [*errores, "Escribe su nombre, de hasta 200 caracteres."]
        if errores:
            return nuevo_ambito(request, vault_id, ambito_id, PeticionInvalida.estado, errores, f)
        try:
            creado = web.ordenes_del_panel().crear_ambito(yo, vault_id, ambito_id, f.texto("nivel"), f.texto("nombre"), f.texto("motivo"))
        except OrdenNoAplicable as e:
            return nuevo_ambito(request, vault_id, ambito_id, e.estado, [e.mensaje_es], f)
        return nuevo_ambito(request, vault_id, ambito_id, creado=creado)

    # ------------------------------------------------------------- acceso excepcional
    def excepcional(request: Request, vault_id: str, ambito_id: str, estado: int = 200, errores: list[str] | None = None, motivo: str = "") -> Response:
        yo = web.exigir_persona(request)
        abiertos = a.excepcionales(yo, vault_id, ambito_id)   # quien solo dirige los ve y los puede cerrar
        return web.pagina(request, "excepcional.html", estado, vault_id=vault_id, ambito_id=ambito_id, abiertos=abiertos,
                          puede=administra(yo, vault_id, ambito_id), que_significa=textos.ABRIR_EXCEPCIONAL, yo=yo,
                          donde=nombre_de_ambito(yo, yo, vault_id, ambito_id), duraciones=DURACIONES,
                          errores=errores or [], motivo=motivo)

    @app.get(EXCEPCIONAL, response_model=None)
    def ver_excepcional(request: Request, vault_id: str, ambito_id: str) -> Response:
        return excepcional(request, vault_id, ambito_id)

    @app.post(EXCEPCIONAL, response_model=None)
    def abrir(request: Request, vault_id: str, ambito_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        a.exigir(yo, vault_id, ambito_id, {Permiso.administrar})
        motivo, dura = f.texto("motivo"), next((s for s in DURACIONES if str(s) == f.texto("duracion")), None)
        if dura is None:
            raise PeticionInvalida
        errores, estado = falta_motivo(motivo), PeticionInvalida.estado
        if not errores:
            try:
                a.abrir_excepcional(yo, vault_id, ambito_id, motivo, dura, f.texto("clave"), origen_de(request, web.ajustes.proxies))
                return ir(f"/bovedas/{vault_id}", ambito=ambito_id, excepcional="si")
            except (CredencialesInvalidas, DemasiadosIntentos, DemasiadosALaVez, OrdenNoAplicable) as e:
                estado, errores = _explicar(e)
        return excepcional(request, vault_id, ambito_id, estado, errores, motivo)

    @app.post(EXCEPCIONAL + "/cerrar", response_model=None)
    def cerrar(request: Request, vault_id: str, ambito_id: str) -> Response:
        f, yo = formulario(request), web.exigir_persona(request)
        suyos = {x.excepcional_id for x in a.excepcionales(yo, vault_id, ambito_id)}
        cual, motivo = f.texto("excepcional_id"), f.texto("motivo")
        if errores := falta_motivo(motivo):
            return excepcional(request, vault_id, ambito_id, PeticionInvalida.estado, errores)
        if cual in suyos:                                     # si no está, ya se había cerrado o ha caducado
            try:
                a.revocar_excepcional(yo, cual, motivo)
            except OrdenNoAplicable:
                pass
        return ir(f"/administracion/excepcional/{vault_id}/{ambito_id}", aviso="excepcional_cerrado")


def _explicar(e: ErrorLectura) -> tuple[int, list[str]]:
    if isinstance(e, CredencialesInvalidas):
        return PeticionInvalida.estado, ["Tu contraseña no es correcta."]
    return e.estado, [e.mensaje_es]
