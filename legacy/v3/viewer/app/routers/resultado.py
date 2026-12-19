# -*- coding: utf-8 -*-
"""Pantallas de RESULTADO de una ejecucion y su PROCEDENCIA. SOLO LECTURA.

FRONTERA DURA: aqui no hay ningun metodo que no sea ``GET``. Este router no
decide, no aplica, no revierte y no reinterpreta la procedencia: ensena lo que
el writer ya escribio, filtrado por la autorizacion que ya existia. La ausencia
de escritura no se promete en prosa, se comprueba por ENUMERACION del espacio
de URL del prefijo en la suite.

POR QUE NO ES UN HUECO DEL CHASIS
---------------------------------
``app/chassis.py`` declara CUATRO huecos (C/B/F/G) y ese contrato --con su
suite, ``test_chassis_mount_contract.py``-- es de otro carril. Anadir un quinto
hueco tocaria las dos cosas. Este router se monta como ``readonly`` y
``review-console``: directamente en ``main``, con su propio prefijo, su propia
guarda YA EXISTENTE y su propio interruptor. No introduce una consola nueva:
son fichas de detalle a las que se llega desde un identificador de ejecucion.

PREFIJO: ``/panel/resultado``. Libre de colisiones --los cuatro huecos son
``/panel/{review,operations,sources,entities}`` y ninguna ruta dinamica
preexistente captura ``/panel/*``--.

AUTORIZACION: ni una regla nueva.

* ROL: ``html_role_guard("reviewer")``, la misma guarda y el mismo rol que
  ``/sources`` y ``/panel/sources``. No se compara ningun rol en este modulo.
* CONTENIDO: ``get_filtered_provider``, el mismo ``PolicyFilteredProvider``
  que sirve ``/entities``. El servicio le pregunta por identidad durable y no
  vuelve a filtrar en ninguna parte: filtrar dos veces en dos sitios es como
  acaban discrepando.

Un recurso no autorizado es INDISTINGUIBLE de uno inexistente: el servicio
devuelve ``None`` en los dos casos y aqui se traduce al MISMO 404 con el MISMO
cuerpo. Un 403 diria "existe pero no es tuyo", que es justo el dato que no se
entrega.

INTERRUPTOR: ``S9K_PANEL_RESULTADO_ENABLED``, con la MISMA semantica que la de
los huecos (``FLAG_ON_VALUES``, importada y no reescrita): se sirve si y solo
si vale exactamente ``true`` o ``1``. Ausente, vacia o ininteligible -> 404.
Apagado por defecto, que es lo correcto para produccion.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth.models import User
from app.authz import juegos
from app.authz.dependencies import get_filtered_provider
from app import chassis, recortes
from app.config import get_settings
from app.providers.base import GraphProvider
from app.providers.provenance_reader import reader_for
from app.routers.readonly import html_role_guard
from app.services import result_provenance as servicio

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

PREFIJO = "/panel/resultado"
FLAG_ENV = "S9K_PANEL_RESULTADO_ENABLED"
RUTA_RESULTADO = "resultado_de_ejecucion"
RUTA_EVIDENCIA = "resultado_evidencia_de_hecho"

#: Cuerpo UNICO del 404, en la forma `CODIGO: frase` que fijo el Corte 1. Se
#: nombra UNA sola vez a proposito: la indistinguibilidad entre "no existe" y
#: "no es tuyo" se rompe el dia que alguien escribe dos mensajes parecidos en
#: dos sitios distintos. Nunca `str(exc)`, nunca el nombre de la clase, nunca
#: una ruta del servidor -- este repositorio es PUBLICO.
NO_ENCONTRADO = servicio.detalle_seguro(servicio.RESULT_NOT_FOUND)

router = APIRouter(prefix=PREFIJO, tags=["resultado"])


def _encendido() -> bool:
    """Interruptor, con la semantica del chasis. Fallo cerrado, se lee siempre.

    Se consulta el entorno en CADA peticion a proposito: un flag cacheado al
    importar convierte "apagar la pantalla" en "reiniciar el proceso".

    Los valores que ENCIENDEN se toman del chasis --importados, no reescritos:
    dos definiciones de "encendido" acaban divergiendo-- pero se leen del
    MODULO en cada llamada, no del simbolo al importar. La diferencia no es
    estilistica y se midio:

      * `from app.chassis import FLAG_ON_VALUES` ata la CARGA de este modulo a
        que ese simbolo exista. La calibracion de la puerta de rutas mutila el
        chasis a proposito para comprobar que sus controles se ponen rojos, y
        con el import rigido la app entera dejaba de cargar: el caso G8 se
        quedaba rojo por "no se pudo cargar la configuracion canonica" en vez
        de por lo que se estaba ablando, y la ablacion no probaba nada
        (`AB-C7` NO-COBRADA). Un modulo mio no puede quitarle a un gate ajeno
        la capacidad de calibrarse.
      * `getattr` con respaldo VACIO conserva la semantica exacta cuando el
        chasis esta entero, y cuando no lo esta no enciende NADA. La ausencia
        de la fuente de la verdad no puede ser permiso: falla cerrado.

    El VALOR se resuelve con `app.config.effective_env_value`: la misma
    autoridad unica que usa `chassis.slot_enabled` para sus cuatro huecos.
    Antes de esto, esta funcion leia `os.environ` directamente y nunca veia
    lo que el operador escribia en `viewer/.env` -- exactamente el mismo
    defecto que tenian los huecos C/B/F/G, corregido aqui a la vez porque es
    la MISMA propiedad ("lo que dice `.env` gobierna").
    """
    from app.config import effective_env_value

    raw = effective_env_value(FLAG_ENV)
    if raw is None:
        return False
    valores = getattr(chassis, "FLAG_ON_VALUES", frozenset())
    return raw.strip().lower() in valores


def esta_encendida() -> bool:
    """¿Esta pantalla se sirve en este despliegue? Lectura PUBLICA del switch.

    Existe para que OTRA pantalla pueda decidir si ofrecer el camino hasta
    aqui sin tocar el privado de este modulo ni —mucho peor— releer la
    variable por su cuenta. Dos lecturas del mismo interruptor acaban
    divergiendo, y la forma en que divergen aqui es especialmente mala: un
    enlace ofrecido hacia una pantalla apagada es un 404 con la pinta de un
    camino que existe.

    No relaja nada: delega en `_encendido`, que es el MISMO fallo cerrado que
    aplica la guarda de las rutas.
    """
    return _encendido()


def _exigir_encendido() -> None:
    """El interruptor, DESPUES de la puerta de rol.

    El orden no es cosmetico: si el interruptor se evaluara antes, un anonimo
    podria averiguar si la pantalla esta encendida comparando 404 contra 302.
    """
    if not _encendido():
        raise HTTPException(status_code=404, detail=NO_ENCONTRADO)


def _contexto(user, **extra) -> dict:
    """Contexto de plantilla. ``auth_user`` con ese nombre EXACTO: ``base.html``
    pinta la barra superior con el, y otro nombre la deja en blanco sin que
    falle nada --ese error ya se cometio en este repo--."""
    ctx = {"auth_user": user if isinstance(user, User) else None}
    ctx.update(extra)
    return ctx


@router.get("/{apply_id}", response_class=HTMLResponse, name=RUTA_RESULTADO)
def resultado_de_ejecucion(
    request: Request,
    apply_id: str,
    workspace: Optional[str] = Query(default=None),
    user=Depends(html_role_guard("reviewer")),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """Que cambio ESA ejecucion: entidades, relaciones y hechos VISIBLES.

    El ``apply_id`` de la URL es la identidad durable del apply
    (``apply:<32hex>``, derivada de workspace+ambito+snapshot+plan_hash). No es
    una posicion, ni un nombre de fichero, ni un ``elementId``.
    """
    # `html_role_guard` es un guardian PASIVO: no deniega por si solo, DEVUELVE
    # la respuesta de denegacion y es el handler quien tiene que devolverla. Si
    # esto no estuviera, la ruta declararia guardian y serviria 200 a un
    # anonimo. Va escrito AQUI, a la vista de la ruta, y no delegado a un
    # ayudante: el censo de rutas (`scripts/route_map`) comprueba por AST que
    # el handler devuelve la salida de SU parametro de guardia, y para eso
    # `_passive_guard_params` tiene que poder IDENTIFICAR ese parametro leyendo
    # el `Depends(...)` de la firma. Escrito aqui, lo identifica. MEDIDO sobre
    # el censo real para estos dos endpoints: `params_guardia_pasivo={'user'}`,
    # o sea la comprobacion se ejerce de verdad sobre esta ruta.
    if isinstance(user, (RedirectResponse, HTMLResponse)):
        return user
    _exigir_encendido()

    ws = workspace or juegos.workspace_por_defecto_de_la_peticion(request)
    try:
        resultado = servicio.resultado_de_apply(
            provider=provider,
            reader=reader_for(provider),
            workspace=ws,
            apply_id=apply_id,
        )
    except servicio.ProcedenciaNoDisponible as exc:
        # 503 y no 404: la dependencia caida no es culpa de quien mira, y un
        # 404 le haria perder el tiempo buscando un identificador que si era
        # bueno. Misma resolucion que el Corte 4 para el almacen de propuestas.
        raise HTTPException(
            status_code=503, detail=servicio.detalle_seguro(exc.code)) from exc
    if resultado is None:
        raise HTTPException(status_code=404, detail=NO_ENCONTRADO)

    return templates.TemplateResponse(
        request, "resultado/resultado.html",
        _contexto(user, resultado=resultado, estados=servicio.ESTADOS,
                  deshacer_disponible=_deshacer_disponible(user)),
    )


def _deshacer_disponible(user) -> bool:
    """G-1. ¿Se ofrece el ENLACE a deshacer? Admin y panel de operaciones encendido.

    Solo decide si se pinta un enlace GET: la regla de verdad (rol, CSRF,
    ambito, estado del plan) la aplica la capacidad al escribir.
    """
    if not (isinstance(user, User) and user.is_admin()):
        return False
    hueco_b = next(s for s in chassis.FEATURE_SLOTS if s.key == "B")
    return chassis.slot_enabled(hueco_b)


@router.get("/{apply_id}/hecho/{assertion_id}", response_class=HTMLResponse,
            name=RUTA_EVIDENCIA)
def resultado_evidencia_de_hecho(
    request: Request,
    apply_id: str,
    assertion_id: str,
    workspace: Optional[str] = Query(default=None),
    user=Depends(html_role_guard("reviewer")),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """La procedencia de UN hecho de ESE apply: evidencia literal y fuente.

    El ``apply_id`` no es decorativo en esta URL: el servicio exige que el
    hecho pertenezca a ESE apply antes de entregar nada. Sin esa comprobacion,
    la pantalla de una ejecucion ensenaria la evidencia de otra --atribucion
    cruzada-- y las dos se verian igual de bien.
    """
    # `html_role_guard` es un guardian PASIVO: no deniega por si solo, DEVUELVE
    # la respuesta de denegacion y es el handler quien tiene que devolverla. Si
    # esto no estuviera, la ruta declararia guardian y serviria 200 a un
    # anonimo. Va escrito AQUI, a la vista de la ruta, y no delegado a un
    # ayudante: el censo de rutas (`scripts/route_map`) comprueba por AST que
    # el handler devuelve la salida de SU parametro de guardia, y para eso
    # `_passive_guard_params` tiene que poder IDENTIFICAR ese parametro leyendo
    # el `Depends(...)` de la firma. Escrito aqui, lo identifica. MEDIDO sobre
    # el censo real para estos dos endpoints: `params_guardia_pasivo={'user'}`,
    # o sea la comprobacion se ejerce de verdad sobre esta ruta.
    if isinstance(user, (RedirectResponse, HTMLResponse)):
        return user
    _exigir_encendido()

    ws = workspace or juegos.workspace_por_defecto_de_la_peticion(request)
    try:
        detalle = servicio.detalle_de_asercion(
            provider=provider,
            reader=reader_for(provider),
            workspace=ws,
            apply_id=apply_id,
            assertion_id=assertion_id,
        )
    except servicio.ProcedenciaNoDisponible as exc:
        raise HTTPException(
            status_code=503, detail=servicio.detalle_seguro(exc.code)) from exc
    if detalle is None:
        raise HTTPException(status_code=404, detail=NO_ENCONTRADO)

    return templates.TemplateResponse(
        request, "resultado/evidencia.html",
        _contexto(user, detalle=detalle, estados=servicio.ESTADOS),
    )


@router.get("/{apply_id}/hecho/{assertion_id}/recorte", name="resultado_recorte_de_fragmento")
def resultado_recorte_de_fragmento(
    request: Request,
    apply_id: str,
    assertion_id: str,
    fragmento: str = Query(default=""),
    workspace: Optional[str] = Query(default=None),
    user=Depends(html_role_guard("reviewer")),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """F-2. El recorte de la region de UN fragmento que sostiene ESE hecho.

    Ni una regla nueva: la MISMA guarda, el MISMO interruptor y la MISMA
    consulta que la ficha del hecho (`detalle_de_asercion`, por el proveedor
    filtrado por politica). Solo se sirve si el fragmento es uno de los
    soportes que esa ficha ensena; todo lo demas es el MISMO 404.
    """
    if isinstance(user, (RedirectResponse, HTMLResponse)):
        return user
    _exigir_encendido()
    # `fragmento` tiene valor por defecto para que la guarda hable ANTES que la
    # validacion (un obligatorio daria 422 al anonimo); vacio, tras ella: 404.
    if not fragmento:
        raise HTTPException(status_code=404, detail=NO_ENCONTRADO)

    ws = workspace or juegos.workspace_por_defecto_de_la_peticion(request)
    try:
        detalle = servicio.detalle_de_asercion(
            provider=provider,
            reader=reader_for(provider),
            workspace=ws,
            apply_id=apply_id,
            assertion_id=assertion_id,
        )
    except servicio.ProcedenciaNoDisponible as exc:
        raise HTTPException(
            status_code=503, detail=servicio.detalle_seguro(exc.code)) from exc
    datos = servicio.recorte_de_asercion(detalle, fragmento)
    if datos is None:
        raise HTTPException(status_code=404, detail=NO_ENCONTRADO)
    return recortes.respuesta(datos)
