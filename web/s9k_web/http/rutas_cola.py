"""La cola: qué se está procesando, qué ha fallado y las órdenes sobre ello, de una bóveda y del sistema; y el registro.

Cada persona ve solo los trabajos de los documentos que podría leer enteros: lo decide el servicio, y las cuentas son de eso."""
from __future__ import annotations

import re
import shutil
import tempfile
from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.ejecucion import JobState
from s9k_integracion.lector_bovedas import EXTENSIONES
from s9k_integracion.origenes import MAX_SUBIDA

from ..errores import NoEncontrado, NoSePuedeSubir, OrdenNoAplicable, PeticionInvalida, SiguenRevelados, SinPermiso
from .nucleo import LIMITE, Boveda, Web, entero, falta_motivo, formulario, ir, periodo

BASE = "/bovedas/{vault_id}"
COLA, REGISTRO, SALUD = "/administracion/cola", "/administracion/registro", "/administracion/estado"
#: Lo que se puede hacer según cómo está. Lo vuelve a comprobar cada orden.
ACABADOS_A_MEDIAS = (JobState.parcial.value, JobState.fallido.value)
SIN_ACABAR = (JobState.pendiente.value, JobState.ejecutando.value)
SIN_EMPEZAR = ("sin_trabajo", JobState.cancelado.value)
DE_TRABAJO = {"reanudar": ("reanudar_trabajo", "trabajo_reanudado"), "descartar": ("descartar_trabajo", "trabajo_descartado"),
              "cancelar": ("cancelar_trabajo", "trabajo_cancelado")}
REGISTRO_CORTO, REGISTRO_LARGO = 100, 500
#: La única que recibe un fichero.
SUBIDAS = re.compile("/bovedas/([^/]+)/procesamiento/subir")
#: Lo que tiene que quedar en el disco después de recibirlo: en el mismo está la base de cuentas.
SITIO_LIBRE = 2**30


def exigir_subidas(web: Web, request: Request, vault_id: str) -> None:
    """Quien no podría subir nada no llega a enviarlo, y si no cabe aquí tampoco."""
    if not Boveda(web, request, vault_id).de_la_cola("admite_subidas", vault_id):
        raise NoSePuedeSubir("sin_conexion")
    if shutil.disk_usage(tempfile.gettempdir()).free < MAX_SUBIDA + SITIO_LIBRE:
        raise NoSePuedeSubir("sin_sitio")


def registrar(app: FastAPI, web: Web) -> None:
    def pantalla(request: Request, b: Boveda, estado: int = 200, errores: list[str] | None = None,
                 mirar: tuple[str, SiguenRevelados, str] | None = None) -> Response:
        """`mirar`: el documento cuya baja hay que confirmar otra vez, lo que se seguiría leyendo y el motivo ya escrito."""
        try:
            v, trabajos, idos, vueltos, omitidos = (b.ordenar(x) for x in ("progreso_boveda", "trabajos", "desaparecidos", "regresos", "omitidos"))
        except OrdenNoAplicable:                              # este servidor no tiene cola
            b.exigir_ordenes()
            return web.pagina(request, "procesamiento.html", boveda=b, disponible=False, errores=[])
        try:
            pausas = b.de_la_cola("pausas", b.id)
        except (SinPermiso, NoEncontrado):                    # solo quien puede ponerlas
            pausas = None
        try:
            sube = b.de_la_cola("admite_subidas", b.id)
        except (SinPermiso, NoEncontrado):                    # solo quien dirige la bóveda entera
            sube = False
        cual, desde = request.query_params.get("estado", ""), entero(request, "desde")
        docs = sorted((d for d in v.por_documento if cual in ("", d.estado)), key=lambda d: (not d.requiere_decision, d.estado not in SIN_ACABAR, d.ruta))
        suyos = {d.job_id for d in v.por_documento}
        otros = [t for t in trabajos if t.progreso.job_id not in suyos and (t.requiere_decision or t.progreso.state in SIN_ACABAR)]
        # Lo que espera a que se quite una pausa no se mueve solo.
        vivos = {JobState.ejecutando.value} if v.en_pausa else {*SIN_ACABAR}
        en_marcha = any(x in vivos for x in (*(d.estado for d in v.por_documento), *(t.progreso.state for t in otros)))
        return web.pagina(request, "procesamiento.html", estado, boveda=b, disponible=True, en_marcha=en_marcha, v=v, docs=docs[desde:desde + LIMITE], total=len(docs), desde=desde,
                          limite=LIMITE, cual=cual, otros=otros, desaparecidos=idos, regresos=vueltos, omitidos=omitidos,
                          formatos=sorted(EXTENSIONES), pausas=pausas, sube=sube, maximo_mb=MAX_SUBIDA // 2**20, errores=errores or [],
                          a_medias=ACABADOS_A_MEDIAS, sin_acabar=SIN_ACABAR, sin_empezar=SIN_EMPEZAR, mirar=mirar)

    @app.get(BASE + "/procesamiento", response_model=None)
    def procesamiento(request: Request, vault_id: str) -> Response:
        return pantalla(request, Boveda(web, request, vault_id))

    @app.get(BASE + "/procesamiento/al-dia", response_model=None)
    def al_dia(request: Request, vault_id: str) -> Response:
        """La misma página, para la que ya está abierta: está en `PASIVAS`, así que no cuenta como uso de la sesión."""
        return pantalla(request, Boveda(web, request, vault_id))

    def ordenar(request: Request, b: Boveda, hacer: Any, de: str = "") -> Response:
        """`hacer(motivo)` da la clave del aviso, o la página que hay que leer. `de`: el documento, si es de uno. Lo que no se pueda hacer se dice en la misma página."""
        motivo = formulario(request).texto("motivo")
        if errores := falta_motivo(motivo):
            return pantalla(request, b, PeticionInvalida.estado, errores)
        try:
            aviso = hacer(motivo)
        except SiguenRevelados as e:                          # se vuelve a enseñar con lo que hay que mirar antes de confirmarlo
            return pantalla(request, b, e.estado, [e.mensaje_es], (de, e, motivo))
        except OrdenNoAplicable as e:
            return pantalla(request, b, e.estado, [e.mensaje_es])
        if isinstance(aviso, Response):
            return aviso
        return ir(b.enlace("/procesamiento", aviso=aviso))

    @app.post(BASE + "/procesamiento/subir", response_model=None)
    def subir(request: Request, vault_id: str) -> Response:
        """El fichero ya está aquí, en un temporal, y el permiso, mirado (`exigir_subidas`); la orden lo vuelve a comprobar."""
        b, x = Boveda(web, request, vault_id), formulario(request).fichero

        def hacer(motivo: str) -> str:
            if x is None or not x.filename:
                raise NoSePuedeSubir("vacio")
            b.de_la_cola("subir_documento", b.id, x.filename, x.file, x.size or 0, motivo)
            return "documento_subido"
        try:
            return ordenar(request, b, hacer)
        finally:
            formulario(request).cerrar()

    @app.post(BASE + "/procesamiento", response_model=None)
    def de_la_boveda(request: Request, vault_id: str) -> Response:
        b, que = Boveda(web, request, vault_id), formulario(request).texto("que")

        def hacer(motivo: str) -> str:
            if que == "procesar":
                b.de_la_cola("procesar_boveda", b.id, motivo)
                return "boveda_encolada"
            if que == "pausar":
                return "pausada" if b.de_la_cola("pausar", motivo, b.id) else "ya_pausada"
            if que == "quitar_pausa":
                return "sin_pausa" if b.de_la_cola("quitar_pausa", motivo, b.id) else "no_pausada"
            raise PeticionInvalida
        return ordenar(request, b, hacer)

    @app.post(BASE + "/procesamiento/trabajos/{job_id}", response_model=None)
    def de_un_trabajo(request: Request, vault_id: str, job_id: str) -> Response:
        b, que = Boveda(web, request, vault_id), formulario(request).texto("que")
        if que not in DE_TRABAJO:
            raise PeticionInvalida
        orden, aviso = DE_TRABAJO[que]

        def hacer(motivo: str) -> str:
            b.ordenar(orden, job_id, motivo)
            return aviso
        return ordenar(request, b, hacer)

    @app.post(BASE + "/procesamiento/documentos/{document_id}", response_model=None)
    def de_un_documento(request: Request, vault_id: str, document_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        que = f.texto("que")

        def hacer(motivo: str) -> str | Response:
            if que == "procesar":
                r = b.ordenar("procesar_documento", document_id, motivo)
                return "cola_" + r.resultado + ("_en_pausa" if r.en_pausa and r.resultado == "encolado" else "")
            if que in ("conservar", "baja"):
                r = b.ordenar("resolver_desaparecido", document_id, que == "conservar", motivo, huella=f.texto("huella") or None)
                if r is not None and r.siguen_revelados:      # hace falta leerlo: no se resume en un aviso
                    b.al_dia()
                    return web.pagina(request, "hecho.html", boveda=b, que="Documento dado de baja.", r=r, volver="/procesamiento")
                return "documento_conservado" if que == "conservar" else "documento_de_baja"
            if que in ("readmitir", "mantener"):              # se decide donde dice el aviso, y sobre el contenido que se enseñó
                b.ordenar("resolver_regreso", document_id, f.texto("huella"), que == "readmitir", motivo, ambito=f.texto("donde"))
                return "documento_readmitido" if que == "readmitir" else "baja_mantenida"
            raise PeticionInvalida
        return ordenar(request, b, hacer, document_id)

    @app.get(BASE + "/incidencias", response_model=None)
    def incidencias(request: Request, vault_id: str) -> Response:
        b, codigo = Boveda(web, request, vault_id), request.query_params.get("codigo") or None
        dias, desde = periodo(request)
        try:
            xs = b.ordenar("incidencias", codigo=codigo, desde=desde)
        except OrdenNoAplicable:
            xs = None
        return web.pagina(request, "incidencias.html", boveda=b, xs=xs, codigo=codigo, dias=dias)

    # ------------------------------------------------------------- el registro
    def cuantas(request: Request) -> int:
        return REGISTRO_LARGO if request.query_params.get("todo") == "si" else REGISTRO_CORTO

    @app.get(BASE + "/registro", response_model=None)
    def registro_de_ambito(request: Request, vault_id: str) -> Response:
        b, n = Boveda(web, request, vault_id), cuantas(request)
        return web.pagina(request, "registro.html", boveda=b, xs=b.accesos().registro(b.exigir_ordenes(), b.id, b.activo, limite=n), n=n,
                          mas=REGISTRO_LARGO, nombres={},
                          ruta=b.enlace("/registro", todo="si"))

    @app.get(REGISTRO, response_model=None)
    def registro(request: Request) -> Response:
        yo, n = web.exigir_persona(request), cuantas(request)
        return web.pagina(request, "registro.html", xs=web.accesos().registro(yo, limite=n), n=n, mas=REGISTRO_LARGO,
                          nombres={c["persona_id"]: c["nombre"] for c in web.s.cuentas.cuentas(yo)}, ruta=REGISTRO + "?todo=si")

    # ------------------------------------------------------------- la cola entera
    def de_todas(request: Request, yo: str, estado: int = 200, errores: list[str] | None = None) -> Response:
        dias, desde = periodo(request)
        o = web.ordenes_del_panel()
        try:
            datos = {"disponible": True, "metricas": o.metricas(yo, desde=desde), "paradas": o.paradas(yo), "pausas": o.pausas(yo)}
            datos["bovedas"] = sorted(web.todas())
            datos["nombres"] = web.nombres_de_bovedas(yo, {*datos["bovedas"], *(p.vault_id for p in datos["pausas"] if p.vault_id)})
            datos["sin_preparar"] = [v for v, n in web.accesos().nombres_de_bovedas(yo, datos["bovedas"]).items() if n is None]
        except OrdenNoAplicable:
            datos = {"disponible": False}
        return web.pagina(request, "cola.html", estado, dias=dias, errores=errores or [], **datos)

    def quien(request: Request) -> str:
        yo = web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        return yo

    @app.get(SALUD, response_model=None)
    def salud(request: Request) -> Response:
        yo, o = quien(request), web.ordenes_del_panel()
        try:
            paradas, pausas = o.paradas(yo), [p for p in o.pausas(yo) if p.vault_id is None]
        except OrdenNoAplicable:                              # este servidor no tiene cola
            paradas, pausas = None, []
        return web.pagina(request, "salud.html", s=o.salud(yo), paradas=paradas, pausas=pausas)

    @app.get(COLA, response_model=None)
    def cola(request: Request) -> Response:
        return de_todas(request, quien(request))

    @app.post(COLA, response_model=None)
    def ordenar_cola(request: Request) -> Response:
        yo, f, o = quien(request), formulario(request), web.ordenes_del_panel()
        que, vault_id, motivo = f.texto("que"), f.texto("boveda") or None, f.texto("motivo")
        errores = falta_motivo(motivo) + (["Elige qué bóveda se procesa."] if que == "procesar" and vault_id is None else [])
        if errores:
            return de_todas(request, yo, PeticionInvalida.estado, errores)
        try:
            if que == "procesar":
                o.procesar_boveda(yo, vault_id, motivo)
                aviso = "boveda_encolada"
            elif que == "pausar":
                aviso = "pausada" if o.pausar(yo, motivo, vault_id) else "ya_pausada"
            elif que == "quitar_pausa":
                aviso = "sin_pausa" if o.quitar_pausa(yo, motivo, vault_id) else "no_pausada"
            elif que == "levantar" and all(x.isdecimal() and len(x) < 16 for x in f.lista("parada")):
                o.levantar_parada(yo, [int(x) for x in f.lista("parada")], motivo)
                aviso = "parada_levantada"
            else:
                raise PeticionInvalida
        except OrdenNoAplicable as e:
            return de_todas(request, yo, e.estado, [e.mensaje_es])
        except NoEncontrado:
            return de_todas(request, yo, NoEncontrado.estado, ["Esa bóveda no existe o no tiene ningún documento."])
        return ir(COLA, aviso=aviso)
