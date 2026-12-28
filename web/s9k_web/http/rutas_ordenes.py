"""Clasificar, decidir avisos y esperas, y deshacer. Primero se enseña lo que cambia; después se confirma, con su motivo.

Lo enseñado vuelve con la orden como huella: si ya no es lo mismo, no se aplica y se vuelve a enseñar."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, Iterable

from fastapi import FastAPI
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.comun import ElementoRef, NivelVisibilidad, TipoElemento as T, subclave_texto
from s9k_contrato.publicacion import CorrectionOp

from .. import textos
from ..consultas import paginar
from ..errores import (AbiertasSinCita, AplicadaEnParte, DeshacerAntesOtra, DeshacerSinVer, HayMasPorDecidir, NoEncontrado, NoSePuedeDeshacer,
                       OrdenNoAplicable, PeticionInvalida, VistaCambiada)
from ..vistas import AlcanceView, AvisoView, CierreDescripcionView, ElementoPublicadoView, FragmentoView, NombreLegibleView
from . import etiquetas
from .nucleo import LIMITE, Boveda, Web, entero, falta_motivo, formulario, ir
from .rutas_boveda import BASE
from .sesion import Formulario

#: Con más piezas que estas se elige un nivel para todas: un formulario tiene un máximo de campos.
UNA_A_UNA = 120
FRAGMENTOS = 20
#: Avisos que no piden un nivel: se cierran sin cambiar nada.
SE_DA_POR_VISTO = ("contradiccion", "sin_verlo", "cierre_copiado")
NOMBRES = (T.nombre, T.alias)
#: Lo que se clasifica solo: `que_abre` dice si, abierto, no se vería, y si, cerrado, alguien lo seguiría leyendo.
SOLAS = (T.entidad, T.afirmacion, T.evento, T.equivalencia_identidad, T.evidencia)
#: Lo que se clasifica desde su propia página. Un fragmento, con sus citas.
AQUI_SE_CLASIFICA = (*NOMBRES, T.descripcion, T.entidad, T.afirmacion, T.evento, T.equivalencia_identidad, T.documento, T.evidencia)


class NombreEnOtroAmbito(OrdenNoAplicable):
    mensaje_es = "Ese nombre no consta así en este ámbito. Vuelve a la ficha, elige el ámbito en el que se publicó y repítelo desde allí."


def huella(partes: Iterable[str]) -> str:
    return hashlib.sha256(json.dumps(list(partes), ensure_ascii=False).encode("utf-8")).hexdigest()


def nivel_valido(valor: str) -> NivelVisibilidad:
    n = next((x for x in etiquetas.NIVELES if x.value == valor), None)
    if n is None:
        raise PeticionInvalida
    return n


@dataclass(frozen=True)
class Propuesta:
    """Lo que cambiaría, para enseñarlo antes de confirmar. `vista` vuelve con la orden."""

    nivel: NivelVisibilidad
    cierre: AlcanceView | None = None
    lectura: NombreLegibleView | None = None
    descripcion: CierreDescripcionView | None = None          # la que cambia y las que se cierran con ella
    abre: AlcanceView | None = None                           # si se abre y no se verá y, de una identidad, los enlaces que dicen lo mismo
    vista: str = ""
    elegido: dict[str, str] = field(default_factory=dict)     # al volver a enseñarla: lo que se había elegido
    avisa: AbiertasSinCita | None = None                      # lo que no se verá con lo elegido
    tipo: T | None = None                                     # de lo que se puede unir a otro: hay que decir que valdría para los dos

    @property
    def decidibles(self) -> list:
        return [x for x in self.lectura.piezas if x.decidible] if self.lectura else []

    @property
    def ajenas(self) -> list:
        return [x for x in self.lectura.piezas if not x.decidible] if self.lectura else []

    @property
    def una_a_una(self) -> bool:
        return len(self.decidibles) <= UNA_A_UNA


def elemento(request: Request, tipo: str, elemento_id: str, admite: tuple[T, ...] = AQUI_SE_CLASIFICA) -> ElementoRef:
    try:
        e = ElementoRef(tipo=T(tipo), id=elemento_id, subclave=request.query_params.get("sub") or None)
    except (ValueError, ValidationError):
        raise NoEncontrado from None
    if e.tipo not in admite:
        raise NoEncontrado
    return e


def como_se_lee(request: Request, b: Boveda, e: ElementoRef) -> tuple[str, NivelVisibilidad | None, str]:
    """(texto, nivel si se conoce, página a la que volver). `NoEncontrado` si no lo ve."""
    q = b.q

    def suyo() -> ElementoPublicadoView | None:
        try:
            return next((v for v in q.elemento(e) if v.ambito_id == b.activo), None)
        except NoEncontrado:
            return None

    def nivel() -> NivelVisibilidad | None:
        return v.nivel if (v := suyo()) is not None else None
    if e.tipo == T.afirmacion:
        c = q.afirmacion(e.id)
        quien = b.nombrar(c.attribution.speaker_entity_id) if c.attribution else None
        dicho = textos.cita(c.evidences[0].quote) if etiquetas.anonima(c) and c.evidences else textos.frase(c, quien)
        return dicho, c.nivel_visibilidad, f"/afirmaciones/{e.id}"
    if e.tipo == T.documento:
        return b.q.documento(e.id).documento.titulo, nivel(), f"/documentos/{e.id}"
    if e.tipo == T.evento:
        ev, x = q.evento(e.id), suyo()                       # de su lugar o su fecha, el texto dice además cuál es
        return x.texto_es if x is not None else ev.label, nivel(), f"/eventos/{ev.event_id}"
    if e.tipo == T.equivalencia_identidad:
        i = next((x for x in q.equivalencias() if x.equivalencia_id == e.id), None)
        if i is None:
            raise NoEncontrado
        return " es la misma identidad que ".join(i.nombres), nivel(), f"/entidades/{i.entidades[0]}"
    if e.tipo == T.evidencia:
        doc = request.query_params.get("documento") or ""
        for v in b.ordenar("fragmentos", doc):
            for x in v.citas:
                if x.elemento == e:
                    return x.texto_es, x.nivel, f"/documentos/{doc}/fragmentos/{v.fragmento.elemento.id}"
        raise NoEncontrado
    f = q.ficha(e.id)
    if e.tipo == T.entidad:
        return f.preferred_label, nivel(), f"/entidades/{e.id}"
    if e.tipo == T.descripcion:
        v = next((v for v in q.nombres_y_descripciones(e.id) if v.elemento == e and v.ambito_id == b.activo), None)
        if v is None:
            raise NoEncontrado
        return v.texto_es, v.nivel, f"/entidades/{e.id}"
    nombre = next((t for t in (f.preferred_label, *(a.text for a in f.aliases)) if subclave_texto(t) == e.subclave), None)
    if nombre is None:
        raise NoEncontrado
    return nombre, nivel(), f"/entidades/{e.id}"


@dataclass(frozen=True)
class Hecha:
    """Una corrección como se cuenta aquí. El motivo, solo si lo da `auditoria`: es texto libre, y solo lo lee quien dirige."""

    correction_id: str
    op: CorrectionOp
    author: str
    created_at: datetime
    undone: bool
    motivo: str = ""


def hechas(b: Boveda) -> list[Hecha]:
    """De la primera a la última: las de `auditoria`, que exige dirigir, y las demás de `correcciones`, que quien solo clasifica también deshace."""
    res = [Hecha(x.correction_id, CorrectionOp(x.op), x.author, x.created_at, x.undone, x.reason_es) for x in b.q.auditoria()]
    ya = {x.correction_id for x in res}
    res += [Hecha(x.correction_id, CorrectionOp(x.op), x.author, datetime.fromisoformat(x.created_at), x.undone)
            for x in b.q.correcciones() if x.correction_id not in ya]
    return sorted(res, key=lambda x: (x.created_at, x.correction_id))


def registrar(app: FastAPI, web: Web) -> None:
    def proponer(b: Boveda, e: ElementoRef, nivel: NivelVisibilidad) -> Propuesta:
        if e.tipo == T.documento:
            c = b.ordenar("que_cierra", e.id, nivel.value)
            return Propuesta(nivel, cierre=c, vista=c.huella or "")
        if e.tipo in NOMBRES:
            try:
                v = b.ordenar("donde_se_lee", e, nivel.value)
            except NoEncontrado:                              # el nombre lo está viendo en la ficha: no se le descubre nada
                raise NombreEnOtroAmbito from None
            return Propuesta(nivel, lectura=v, vista=huella(x.model_dump_json() for x in v.piezas))
        if e.tipo == T.descripcion:
            d = b.ordenar("que_cambia_descripcion", e, nivel.value)
            return Propuesta(nivel, descripcion=d, vista=d.huella)
        if e.tipo in SOLAS:
            try:
                a = b.ordenar("que_abre", e, nivel.value)
            except NoEncontrado:                              # consta en otro ámbito: lo dirá la orden
                return Propuesta(nivel, tipo=e.tipo)
            return Propuesta(nivel, abre=a, vista=a.huella or "", tipo=e.tipo)
        return Propuesta(nivel, tipo=e.tipo)

    def argumentos(p: Propuesta, f: Formulario) -> dict[str, Any]:
        """Lo que se ha elegido para lo que se enseñó. Si ya no es lo que hay, no se manda nada."""
        if p.abre is not None:
            return {"vista": f.texto("vista")}                # vacía también dice algo: que no se enseñó nada
        if p.lectura is None:
            return {"vista": f.texto("vista") or None} if p.cierre is not None or p.descripcion is not None else {}      # la comprueba el servicio
        if f.texto("vista") != p.vista:
            raise VistaCambiada
        todas = f.texto("todas") or p.nivel.value
        return {"piezas": {x.clave: (f.texto(f"pieza-{i}") if p.una_a_una else "") or todas for i, x in enumerate(p.decidibles)},
                "vista": f.texto("sin_cita")}

    def con_lo_elegido(p: Propuesta, f: Formulario | None, avisa: AbiertasSinCita | None) -> Propuesta:
        """La misma pantalla con lo que se había escrito, si se vuelve a ella para confirmar lo que no se verá."""
        if f is None or avisa is None:
            return p
        campos = ["todas", *(f"pieza-{i}" for i in range(len(p.decidibles)))]
        return replace(p, avisa=avisa, elegido={k: f.texto(k) for k in campos if f.texto(k)})

    def hecho(request: Request, b: Boveda, que: str, r: Any, volver: str) -> Response:
        """Lo que ha cambiado y lo que ha quedado abierto: hace falta leerlo, así que no se resume en un aviso."""
        b.al_dia()
        return web.pagina(request, "hecho.html", boveda=b, que=que, r=r, volver=volver)

    def intentar(orden: Callable[[], Response], otra_vez: Callable[..., Response]) -> Response:
        """Un rechazo vuelve a la misma pantalla, con lo que hay ahora."""
        try:
            return orden()
        except AbiertasSinCita as e:
            return otra_vez(e.estado, [e.mensaje_es], e)
        except AplicadaEnParte as e:
            return otra_vez(e.estado, [e.mensaje_es, f"Hecho: {len(e.aplicadas)}. Pendiente: {len(e.pendientes)}. Sin poder confirmarlo: "
                                                     f"{len(e.sin_confirmar)}."])
        except OrdenNoAplicable as e:
            return otra_vez(e.estado, [e.mensaje_es])

    # ------------------------------------------------------------- clasificar
    def pantalla(request: Request, b: Boveda, e: ElementoRef, nivel: NivelVisibilidad | None, estado: int = 200, errores: list[str] | None = None,
                 motivo: str = "", f: Formulario | None = None, avisa: AbiertasSinCita | None = None) -> Response:
        texto, actual, volver = como_se_lee(request, b, e)
        propios = {k: request.query_params.get(k) for k in ("sub", "documento") if request.query_params.get(k)}
        return web.pagina(request, "clasificar.html", estado, boveda=b, e=e, texto=texto, actual=actual, volver=volver, propios=propios,
                          sin_clasificar=e.tipo == T.documento and b.q.documento(e.id).documento.sin_clasificar,
                          ruta=f"/clasificar/{e.tipo.value}/{e.id}", propuesta=con_lo_elegido(proponer(b, e, nivel), f, avisa) if nivel else None,
                          historial=b.q.historial(e), errores=errores or [], motivo=motivo)

    @app.get(BASE + "/clasificar/{tipo}/{elemento_id}", response_model=None)
    def que_cambiaria(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_clasificar()                                 # antes de mirar qué se pide
        nivel = request.query_params.get("nivel")
        return pantalla(request, b, elemento(request, tipo, elemento_id), nivel_valido(nivel) if nivel else None)

    @app.post(BASE + "/clasificar/{tipo}/{elemento_id}", response_model=None)
    def clasificar(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        b.exigir_clasificar()
        e, nivel, motivo = elemento(request, tipo, elemento_id), nivel_valido(f.texto("nivel")), f.texto("motivo")
        if errores := falta_motivo(motivo):
            return pantalla(request, b, e, nivel, PeticionInvalida.estado, errores)

        def orden() -> Response:
            texto, _, volver = como_se_lee(request, b, e)
            r = b.ordenar("clasificar", e, nivel.value, motivo, **argumentos(proponer(b, e, nivel), f))
            return hecho(request, b, f"{texto}: ahora es {etiquetas.es(nivel)}.", r, volver)
        return intentar(orden, lambda estado, errores, avisa=None: pantalla(request, Boveda(web, request, vault_id), e, nivel, estado, errores,
                                                                            motivo, f, avisa))

    # ------------------------------------------------------------- documentos y sus fragmentos
    @app.get(BASE + "/documentos/{document_id}", response_model=None)
    def documento(request: Request, vault_id: str, document_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        leido = b.q.documento(document_id)
        return web.pagina(request, "documento.html", boveda=b, d=leido.documento, citas=paginar(leido.citas, entero(request, "desde"), LIMITE),
                          historial=b.q.historial(ElementoRef(tipo=T.documento, id=document_id)))

    @app.get(BASE + "/documentos/{document_id}/fragmentos", response_model=None)
    def fragmentos(request: Request, vault_id: str, document_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_clasificar()
        d, solo = b.q.documento(document_id).documento, request.query_params.get("solo") == "por-decidir"
        vs = b.ordenar("fragmentos", document_id)
        esperan = [v for v in vs if any(x.por_decidir for x in (v.fragmento, *v.citas, *v.afirmaciones))]
        return web.pagina(request, "fragmentos.html", boveda=b, d=d, solo=solo, esperan=len(esperan), todos=len(vs),
                          pagina=paginar(esperan if solo else vs, entero(request, "desde"), FRAGMENTOS))

    def fragmento(b: Boveda, document_id: str, fragmento_id: str) -> FragmentoView:
        v = next((v for v in b.ordenar("fragmentos", document_id) if v.fragmento.elemento.id == fragmento_id), None)
        if v is None:
            raise NoEncontrado
        return v

    def piezas_de(v: FragmentoView) -> list:
        return [v.fragmento, *v.citas, *v.afirmaciones]

    def un_fragmento(request: Request, b: Boveda, document_id: str, fragmento_id: str, estado: int = 200, errores: list[str] | None = None,
                     f: Formulario | None = None, avisa: AbiertasSinCita | None = None) -> Response:
        v = fragmento(b, document_id, fragmento_id)
        piezas = piezas_de(v)
        return web.pagina(request, "fragmento.html", estado, boveda=b, v=v, piezas=piezas, una_a_una=len(piezas) <= UNA_A_UNA,
                          vista=huella(x.model_dump_json() for x in piezas), errores=errores or [], motivo=f.texto("motivo") if f else "",
                          avisa=avisa, todas=f.texto("todas") if f else "", elegido=[f.texto(f"pieza-{i}") if f else "" for i in range(len(piezas))])

    @app.get(BASE + "/documentos/{document_id}/fragmentos/{fragmento_id}", response_model=None)
    def ver_fragmento(request: Request, vault_id: str, document_id: str, fragmento_id: str) -> Response:
        return un_fragmento(request, Boveda(web, request, vault_id), document_id, fragmento_id)

    @app.post(BASE + "/documentos/{document_id}/fragmentos/{fragmento_id}", response_model=None)
    def decidir_fragmento(request: Request, vault_id: str, document_id: str, fragmento_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        v, motivo = fragmento(b, document_id, fragmento_id), f.texto("motivo")
        piezas = piezas_de(v)

        def otra_vez(estado: int, errores: list[str], avisa: AbiertasSinCita | None = None) -> Response:
            return un_fragmento(request, Boveda(web, request, vault_id), document_id, fragmento_id, estado, errores, f, avisa)
        if errores := falta_motivo(motivo):
            return otra_vez(PeticionInvalida.estado, errores)

        def orden() -> Response:
            if f.texto("vista") != huella(x.model_dump_json() for x in piezas):
                raise VistaCambiada
            niveles = {x.elemento.id: nivel_valido(f.texto(f"pieza-{i}" if len(piezas) <= UNA_A_UNA else "todas")).value
                       for i, x in enumerate(piezas)}
            r = b.ordenar("decidir_fragmento", fragmento_id, niveles, motivo, vista=f.texto("sin_cita"))
            return hecho(request, b, "Fragmento decidido, con sus citas y sus afirmaciones.", r, f"/documentos/{document_id}/fragmentos")
        return intentar(orden, otra_vez)

    # ------------------------------------------------------------- avisos y esperas
    @app.get(BASE + "/avisos", response_model=None)
    def avisos(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_clasificar()
        return web.pagina(request, "avisos.html", boveda=b, avisos=[a for a in b.q.avisos() if a.clase != "por_decidir"], esperas=b.q.esperas(),
                          sin_clasificar=b.q.sin_clasificar())

    def el_aviso(b: Boveda, aviso_id: str) -> AvisoView:
        b.exigir_clasificar()
        a = next((x for x in b.q.avisos() if x.aviso_id == aviso_id and x.ambito_id == b.activo), None)
        if a is None:
            raise NoEncontrado
        return a

    def esperados(a: AvisoView) -> list[str]:
        return [x.id for x in (*a.elementos, *a.uno_a_uno)]

    def su_pagina(request: Request, b: Boveda, e: ElementoRef) -> str | None:
        """Lo que cambió una orden puede no estar ya publicado: entonces no hay página a la que ir."""
        try:
            return como_se_lee(request, b, e)[2] if e.tipo in (T.afirmacion, T.entidad, T.evento, T.documento, T.equivalencia_identidad) else None
        except NoEncontrado:
            return None

    def un_aviso(request: Request, b: Boveda, aviso_id: str, nivel: NivelVisibilidad | None, estado: int = 200, errores: list[str] | None = None,
                 motivo: str = "", f: Formulario | None = None, avisa: AbiertasSinCita | None = None) -> Response:
        a = el_aviso(b, aviso_id)
        documento_id, piezas = a.document_id, []
        if a.clase == "por_decidir":
            esperan = {x.id: x for x in (*a.elementos, *a.uno_a_uno)}
            for v in b.ordenar("fragmentos", documento_id):
                suyo = v.fragmento.elemento.id
                # De un fragmento, lo que dice son sus citas: sin ellas se decidiría a ciegas.
                dice = [c.texto_es for c in v.citas]
                piezas += [(x, suyo, x.elemento in a.uno_a_uno, dice if x is v.fragmento else []) for x in (v.fragmento, *v.citas) if x.elemento.id in esperan]
        decide_aqui = a.clase == "nivel" and a.elemento.tipo != T.fragmento
        paginas = {x.elemento.id: p for x in a.afectados if (p := su_pagina(request, b, x.elemento))}
        # Las órdenes por las que sigue así, si puede deshacerlas o, de una identidad, ya lo están: con ellas se recupera.
        por = [x for x in b.q.correcciones() if a.elemento.id in x.copias or x.correction_id in a.ordenes] if a.clase == "cierre_copiado" else []
        return web.pagina(request, "aviso.html", estado, boveda=b, a=a, documento_id=documento_id, piezas=piezas, decide_aqui=decide_aqui, paginas=paginas, por=por,
                          propuesta=con_lo_elegido(proponer(b, a.elemento, nivel), f, avisa) if nivel and decide_aqui else None, vista=huella(esperados(a)),
                          avisa=avisa, elegido=nivel.value if nivel else "", errores=errores or [], motivo=motivo)

    @app.get(BASE + "/avisos/{aviso_id}", response_model=None)
    def ver_aviso(request: Request, vault_id: str, aviso_id: str) -> Response:
        nivel = request.query_params.get("nivel")
        return un_aviso(request, Boveda(web, request, vault_id), aviso_id, nivel_valido(nivel) if nivel else None)

    @app.post(BASE + "/avisos/{aviso_id}", response_model=None)
    def resolver(request: Request, vault_id: str, aviso_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        a, motivo = el_aviso(b, aviso_id), f.texto("motivo")
        nivel = None if a.clase in SE_DA_POR_VISTO else nivel_valido(f.texto("nivel"))

        def otra_vez(estado: int, errores: list[str], avisa: AbiertasSinCita | None = None) -> Response:
            return un_aviso(request, Boveda(web, request, vault_id), aviso_id, nivel, estado, errores, motivo, f, avisa)
        if errores := falta_motivo(motivo):
            return otra_vez(PeticionInvalida.estado, errores)

        def orden() -> Response:
            if nivel is None:
                b.ordenar("resolver_aviso", aviso_id, None, motivo)
                b.al_dia()
                return ir(b.enlace("/avisos", aviso="aviso_visto"))
            if a.clase == "por_decidir":
                if f.texto("vista") != huella(esperados(a)):
                    raise HayMasPorDecidir
                mas: dict[str, Any] = {"vistos": esperados(a), "vista": f.texto("sin_cita")}
            else:
                mas = argumentos(proponer(b, a.elemento, nivel), f)
            r = b.ordenar("resolver_aviso", aviso_id, nivel.value, motivo, **mas)
            return hecho(request, b, f"{a.texto_es}: decidido, {etiquetas.es(nivel)}.", r, "/avisos")
        return intentar(orden, otra_vez)

    # ------------------------------------------------------------- correcciones
    @app.get(BASE + "/correcciones", response_model=None)
    def correcciones(request: Request, vault_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        suyas = b.q.correcciones()
        return web.pagina(request, "correcciones.html", boveda=b, pagina=paginar(hechas(b)[::-1], entero(request, "desde"), LIMITE),
                          deshacibles={x.correction_id for x in suyas if x.deshacible},
                          con_copias={x.correction_id for x in suyas if x.undone and x.copias})

    def deshaciendo(request: Request, b: Boveda, correction_id: str, estado: int = 200, errores: list[str] | None = None, motivo: str = "",
                    copias: list[str] | None = None) -> Response:
        antes: list[str] = []
        try:
            v = b.ordenar("que_deshace", correction_id, copias=copias or [])
        except DeshacerAntesOtra as e:                        # solo la recibe quien ve también esas
            v, estado, antes, errores = None, e.estado, e.antes, [e.mensaje_es]
        except NoSePuedeDeshacer as e:
            if not copias:
                raise
            v = b.ordenar("que_deshace", correction_id)       # sin ellas sí: entretanto se han recuperado, o ya no son de esa orden
            estado, errores = e.estado, [textos.COPIA_NO_RECUPERABLE]
        suya = next((x for x in hechas(b) if x.correction_id == correction_id), None)
        return web.pagina(request, "deshacer.html", estado, boveda=b, v=v, antes=antes, correction_id=correction_id, errores=errores or [], motivo=motivo,
                          suya=suya)

    @app.get(BASE + "/correcciones/{correction_id}/deshacer", response_model=None)
    def que_deshace(request: Request, vault_id: str, correction_id: str) -> Response:
        return deshaciendo(request, Boveda(web, request, vault_id), correction_id, copias=request.query_params.getlist("copia"))

    @app.post(BASE + "/correcciones/{correction_id}/deshacer", response_model=None)
    def deshacer(request: Request, vault_id: str, correction_id: str) -> Response:
        b, f = Boveda(web, request, vault_id), formulario(request)
        motivo, copias = f.texto("motivo"), f.lista("copia")
        if errores := falta_motivo(motivo):
            return deshaciendo(request, b, correction_id, PeticionInvalida.estado, errores, copias=copias)
        try:
            v = b.ordenar("deshacer", correction_id, motivo, copias=copias, huella=f.texto("huella"))
        except (DeshacerSinVer, VistaCambiada, DeshacerAntesOtra, NoSePuedeDeshacer) as e:      # lo demás no tiene lista que enseñar: su página de error
            if isinstance(e, NoSePuedeDeshacer) and not copias:
                raise
            return deshaciendo(request, Boveda(web, request, vault_id), correction_id, e.estado, [e.mensaje_es], motivo, copias)
        b.al_dia()
        if v.copias or v.ya_no_estan:                         # hay algo que contar además de que está hecho
            return web.pagina(request, "deshecha.html", boveda=b, v=v, correction_id=correction_id)
        return ir(b.enlace("/correcciones", aviso="correccion_deshecha"))
