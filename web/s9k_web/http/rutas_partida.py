"""Las sesiones y los grupos de una campaña o de una partida. Registrar una sesión, o meter a alguien en un grupo, puede abrir algo: primero se
enseña qué y a quién, y después se confirma."""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from ..errores import NoEncontrado, OrdenNoAplicable, PeticionInvalida, VistaCambiada
from ..vistas import GrupoView, RegistrarView, SesionView
from .nucleo import Boveda, Web, entero, falta_motivo, formulario, ir
from .rutas_boveda import BASE
from .rutas_direccion import sesiones

SESION, GRUPO = BASE + "/partida/sesion", BASE + "/partida/grupo"
#: En un formulario, que alguien sigue en el grupo.
SIGUE = "sigue"


def numero(texto: str) -> int | None:
    return int(texto) if re.fullmatch("[0-9]{1,6}", texto) else None


def dia(texto: str) -> date | None:
    try:
        return date.fromisoformat(texto)
    except ValueError:
        return None


def registrar(app: FastAPI, web: Web) -> None:
    def jugando(request: Request, vault_id: str) -> Boveda:
        """Para dar una orden: solo donde se juega."""
        b = Boveda(web, request, vault_id)
        b.exigir_dirigir()
        if not b.en_partida():
            raise PeticionInvalida
        return b

    def personajes(b: Boveda) -> dict[str, str]:
        """Los que se juegan en ese ámbito y ve quien lo dirige."""
        suyos = b.accesos().personajes(b.exigir_dirigir(), b.id, b.activo) if b.en_partida() else []
        return {x["personaje_id"]: b.nombrar(x["personaje_id"]) or "" for x in suyos}

    def primero_mirar(pedir: Callable[[str | None], RegistrarView], huella: str | None) -> tuple[RegistrarView | None, list[str], int]:
        """(lo que abriría, si falta confirmarlo; avisos; estado). Si cambió lo que abre, se vuelve a enseñar. Si lo que cambió es lo que se
        abrió para cambiarlo, hay aviso y nada que confirmar: hay que enseñar cómo está ahora."""
        try:
            v = pedir(huella)
            return (v if huella is None else None), [], 200
        except VistaCambiada as e:
            aviso, estado = [e.mensaje_es], e.estado
        try:
            return pedir(None), aviso, estado
        except VistaCambiada:
            return None, aviso, estado

    def de_nuevo(request: Request, b: Boveda) -> Boveda:
        """Con lo último publicado: la lectura admite unos segundos de retraso."""
        b.al_dia()
        return Boveda(web, request, b.id)

    # ------------------------------------------------------------- una sesión
    def la_sesion(request: Request, b: Boveda, ya: SesionView | None, puesto: dict[str, Any], estado: int = 200, errores: list[str] | None = None,
                  v: RegistrarView | None = None, ahora: SesionView | None = None) -> Response:
        """`puesto["version"]`: la de cuando se abrió el formulario. `ahora`: cómo ha quedado, si otra persona la cambió entretanto."""
        # Los que ya participaban, aunque aquí no se jueguen: registrarla la deja con los que se marquen.
        quienes = {**personajes(b), **dict(zip(ya.participantes_ids or (), ya.participantes or ()))} if ya else personajes(b)
        return web.pagina(request, "sesion.html", estado, boveda=b, ya=ya, puesto=puesto, v=v, ahora=ahora, errores=errores or [],
                          quienes=sorted(quienes.items(), key=lambda x: x[1].casefold()))

    @app.get(SESION, response_model=None)
    def ver_sesion(request: Request, vault_id: str) -> Response:
        """Con `numero`, la que hay; sin él, una nueva."""
        b = Boveda(web, request, vault_id)
        b.exigir_dirigir()
        hay = sesiones(b)
        if "numero" not in request.query_params:
            siguiente = max((s.orden for s in hay if s.orden is not None), default=0) + 1
            return la_sesion(request, b, None, {"numero": siguiente, "titulo": "", "fecha": "", "participantes": [], "compartida": False, "motivo": "",
                                                 "version": None})
        s = next((s for s in hay if s.orden == entero(request, "numero")), None)
        if s is None:
            raise NoEncontrado
        return la_sesion(request, b, s, {"numero": s.orden, "titulo": s.titulo, "fecha": s.fecha_juego.isoformat() if s.fecha_juego else "",
                                         "participantes": s.participantes_ids or [], "compartida": bool(s.compartida), "motivo": "",
                                         "version": s.version})

    @app.post(SESION, response_model=None)
    def registrar_sesion(request: Request, vault_id: str) -> Response:
        b, f = jugando(request, vault_id), formulario(request)
        cambia, orden, fecha = f.texto("cambia") == "si", numero(f.texto("numero").strip()), dia(f.texto("fecha"))
        ya = next((s for s in sesiones(b) if s.orden == orden), None) if orden is not None else None
        if cambia and ya is None:
            raise PeticionInvalida
        puesto = {"numero": f.texto("numero"), "titulo": f.texto("titulo"), "fecha": f.texto("fecha"), "participantes": f.lista("participante"),
                  "compartida": f.texto("compartida") == "si", "motivo": f.texto("motivo"), "version": f.texto("version") or None}
        if not {*puesto["participantes"]} <= {*personajes(b), *((ya.participantes_ids or ()) if ya else ())}:
            raise PeticionInvalida                            # solo lo que se ofreció
        errores = falta_motivo(puesto["motivo"])
        if orden is None:
            errores = [*errores, "Escribe su número, solo con cifras."]
        elif ya is not None and not cambia:
            errores = [*errores, f"Ya hay una sesión {orden}. Para cambiarla, elígela en la lista de la partida."]
        if not 0 < len(puesto["titulo"].strip()) <= 200:
            errores = [*errores, "Escribe su título, de hasta 200 caracteres."]
        if puesto["fecha"] and fecha is None:
            errores = [*errores, "Esa fecha no existe."]
        if orden is not None:
            puesto["numero"] = orden
        if errores:
            return la_sesion(request, b, ya if cambia else None, puesto, PeticionInvalida.estado, errores)
        try:
            v, avisos, estado = primero_mirar(lambda huella: b.ordenar(
                "registrar_sesion", orden, puesto["titulo"], puesto["motivo"], fecha_juego=fecha, participantes=[*dict.fromkeys(puesto["participantes"])],
                compartida=puesto["compartida"], version=puesto["version"], huella=huella), f.texto("huella") or None)
        except OrdenNoAplicable as e:
            return la_sesion(request, b, ya, puesto, e.estado, [e.mensaje_es])
        if v is not None:
            return la_sesion(request, b, ya, puesto, estado, avisos, v)
        if avisos:                                            # lo escrito se conserva; la versión, ya la de ahora
            b = de_nuevo(request, b)
            ahora = next((s for s in sesiones(b) if s.orden == orden), None)
            return la_sesion(request, b, ahora if cambia else None, {**puesto, "version": ahora.version if cambia and ahora else None}, estado, avisos, ahora=ahora)
        b.al_dia()
        return ir(b.enlace("/partida", aviso="sesion_registrada"))

    # ------------------------------------------------------------- un grupo
    def el_grupo(b: Boveda, grupo_id: str) -> GrupoView:
        g = next((g for g in b.q.grupos() if g.grupo_id == grupo_id and g.ambito_id == b.activo), None)
        if g is None:
            raise NoEncontrado
        return g

    def un_grupo(request: Request, b: Boveda, g: GrupoView | None, puesto: dict[str, Any] | None = None, estado: int = 200,
                 errores: list[str] | None = None, v: RegistrarView | None = None) -> Response:
        """`puesto`: lo escrito, con la `version` y los `vistos` de cuando se abrió el formulario; sin ellos, los de ahora."""
        puesto = {"nombre": "", "personaje": "", "desde": "", "hasta": "", "motivo": "", "version": None, "vistos": None, **(puesto or {})}
        es = (puesto["personaje"], puesto["desde"])
        # Si lo que no ha salido era cambiar a quien ya está, se repite en su formulario; si no, en el de añadir.
        abierto = next((x for x in g.miembros if (x.personaje_id, str(x.desde_sesion_orden)) == es), None) if g and errores and v is None else None
        hay = [s for s in sesiones(b) if s.orden is not None]
        ultima = max((s.orden for s in hay), default=None)
        desde = [*([] if any(s.orden == 0 for s in hay) else [("0", "Desde el principio")]), *((str(s.orden), f"Desde la {s.orden}: {s.titulo}") for s in hay)]
        hasta = [(str(s.orden), f"Hasta antes de la {s.orden}: {s.titulo}") for s in hay if s.orden]
        if ultima is not None:
            hasta.append((str(ultima + 1), f"Hasta la {ultima}, incluida"))
        return web.pagina(request, "grupo.html", estado, boveda=b, g=g, desde=desde, hasta=hasta, sigue=SIGUE, v=v, errores=errores or [],
                          quienes=sorted(personajes(b).items(), key=lambda x: x[1].casefold()),
                          puesto=puesto, abierto=abierto,
                          escrito={"personaje": "", "desde": "", "hasta": "", "motivo": ""} if abierto else puesto,
                          vistos=puesto["vistos"] or " ".join(f"{x.personaje_id} {x.desde_sesion_orden} {x.version}" for x in (g.miembros if g else ())))

    @app.get(GRUPO, response_model=None)
    def ver_grupo(request: Request, vault_id: str) -> Response:
        """Con `grupo`, el que hay; sin él, uno nuevo."""
        b = Boveda(web, request, vault_id)
        b.exigir_dirigir()
        cual = request.query_params.get("grupo")
        return un_grupo(request, b, el_grupo(b, cual) if cual else None)

    @app.post(GRUPO, response_model=None)
    def cambiar_grupo(request: Request, vault_id: str) -> Response:
        b, f = jugando(request, vault_id), formulario(request)
        que, motivo = f.texto("que"), f.texto("motivo")
        if que == "crear":
            nombre, antes = f.texto("nombre"), {g.grupo_id for g in b.q.grupos()}
            errores = falta_motivo(motivo)
            if not 0 < len(nombre.strip()) <= 200:
                errores = [*errores, "Escribe su nombre, de hasta 200 caracteres."]
            if errores:
                return un_grupo(request, b, None, {"nombre": nombre, "motivo": motivo}, PeticionInvalida.estado, errores)
            try:
                g = b.ordenar("registrar_grupo", nombre, motivo)
            except OrdenNoAplicable as e:
                return un_grupo(request, b, None, {"nombre": nombre, "motivo": motivo}, e.estado, [e.mensaje_es])
            b.al_dia()
            return ir(b.enlace("/partida/grupo", grupo=g.grupo_id, aviso="grupo_ya_estaba" if g.grupo_id in antes else "grupo_registrado"))
        if que != "miembro":
            raise PeticionInvalida
        g = el_grupo(b, f.texto("grupo"))
        puesto = {k: f.texto(k) for k in ("personaje", "desde", "hasta", "motivo")}
        if puesto["personaje"] not in {*personajes(b), *(x.personaje_id for x in g.miembros)}:
            raise PeticionInvalida
        desde, hasta = numero(puesto["desde"]), numero(puesto["hasta"])
        if desde is None or (hasta is None and puesto["hasta"] != SIGUE):
            raise PeticionInvalida
        # Desde su propio formulario va su versión; desde el de añadir, las de todos los que había al abrirlo.
        vistos = f.texto("vistos").split()
        de_antes = {(i, n): x for i, n, x in zip(vistos[::3], vistos[1::3], vistos[2::3])}
        puesto |= {"desde": str(desde), "vistos": f.texto("vistos"), "version": f.texto("version") or de_antes.get((puesto["personaje"], str(desde)))}
        errores = falta_motivo(motivo)
        if hasta is not None and hasta <= desde:
            errores = [*errores, "Tiene que estar al menos en una sesión: elige un final posterior a cuando entra."]
        if errores:
            return un_grupo(request, b, g, puesto, PeticionInvalida.estado, errores)
        try:
            v, avisos, estado = primero_mirar(lambda huella: b.ordenar(
                "registrar_membresia", g.grupo_id, puesto["personaje"], desde, hasta, motivo, version=puesto["version"], huella=huella), f.texto("huella") or None)
        except OrdenNoAplicable as e:
            return un_grupo(request, b, g, puesto, e.estado, [e.mensaje_es])
        if v is not None:
            return un_grupo(request, b, g, puesto, estado, avisos, v)
        if avisos:                                            # lo escrito se conserva; las versiones, ya las de ahora
            b = de_nuevo(request, b)
            return un_grupo(request, b, el_grupo(b, g.grupo_id), {**puesto, "version": None, "vistos": None}, estado, avisos)
        b.al_dia()
        return ir(b.enlace("/partida/grupo", grupo=g.grupo_id, aviso="miembro_registrado"))
