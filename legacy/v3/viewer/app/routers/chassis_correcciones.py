"""Carril E · CORREGIR conocimiento YA APLICADO desde la ficha (hueco B).

Cinco acciones POST, declaradas como capacidades del hueco B en
`app.chassis.WRITE_CAPABILITIES` (admin, auditadas):

* `/correcciones/editar`      nombre, tipo o alias de una entidad;
* `/correcciones/retractar`   una entidad (con sus hechos vigentes) o un hecho;
* `/correcciones/fusionar`    absorber una entidad en otra del mismo ámbito;
* `/correcciones/visibilidad` `EXPLICIT_VISIBILITY_OVERRIDE` (docs/89 §3);
* `/correcciones/aplicar`     aplicar una corrección que quedó sellada.

Mismo esqueleto que el resto del panel, EN ESTE ORDEN: guarda del hueco con
rechazo auditado (rol), interruptor del hueco, CSRF auditado, y después el
ÁMBITO, que no sale del formulario sino de lo que el lector VE: la entidad se
vuelve a leer por el proveedor FILTRADO y su `workspace` es el del nodo. Un id
que no se ve responde igual que uno que no existe.

Nada de esto escribe en Neo4j: construye un plan sellado
(`app.services.v3_correccion`) y lo aplica por el apply de siempre. Lo
aplicado se deshace desde G-1 (`/panel/operations/deshacer?apply=…`).

Panel G (docs/77) sigue siendo de solo lectura: estos formularios viven en la
ficha de la entidad y en la ficha del árbol, no allí.
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

from fastapi import Depends, Form, Request
from fastapi.responses import RedirectResponse

from app import auditoria_operaciones, panel_errors
from app.auth.models import User
from app.authz.dependencies import get_filtered_provider
from app.chassis import capabilities_for_slot
from app.providers.base import GraphProvider
from app.routers import chassis_operations as ops

audit = logging.getLogger("panel.audit")

#: EL ROUTER DEL HUECO B, no uno propio: las rutas se registran directamente
#: en el que el chasis monta, con su prefijo. Así da igual qué módulo se
#: importe primero (este o `chassis_operations`): no hay una copia de rutas
#: hecha a destiempo que pueda quedarse vacía.
router = ops.router


def _capacidad(nombre: str):
    return next(c for c in capabilities_for_slot(ops.SLOT.key) if c.name == nombre)


CAPACIDAD_EDITAR = _capacidad("correccion_editar_entidad")
CAPACIDAD_RETRACTAR = _capacidad("correccion_retractar")
CAPACIDAD_FUSIONAR = _capacidad("correccion_fusionar_entidades")
CAPACIDAD_VISIBILIDAD = _capacidad("correccion_visibilidad")
CAPACIDAD_APLICAR = _capacidad("correccion_aplicar_pendiente")


def _ruta(capacidad) -> str:
    return capacidad.path[len(ops.SLOT.prefix):]


def _alias(texto: str) -> Optional[list]:
    """`"a, b"` -> `["a", "b"]`. Vacío = no tocar los alias (None)."""
    if texto is None:
        return None
    partes = [p.strip() for p in str(texto).split(",")]
    return [p for p in partes if p] if str(texto).strip() else None


def _vuelta(request: Request, entity_id: str, codigo: str, *,
            apply_id: Optional[str] = None, pendiente: Optional[str] = None) -> RedirectResponse:
    """303 a la ficha de la entidad. H-05: PATH relativo, nunca `Host`."""
    base = request.app.url_path_for("entity_detail_page", entity_id=entity_id or "-")
    url = f"{base}?correccion={codigo}"
    if apply_id:
        url += "&apply=" + quote(str(apply_id), safe=":")
    if pendiente:
        url += "&pendiente=" + quote(str(pendiente), safe=":")
    return RedirectResponse(url=url, status_code=303)


def _quien(user) -> Optional[str]:
    return getattr(user, "username", None) if isinstance(user, User) else None


def _corregir(request: Request, user, provider: GraphProvider, capacidad, *,
              accion: str, entidad: str, datos: dict, confirmo: Optional[str] = None,
              con: Optional[str] = None, pendiente: Optional[str] = None):
    """El cuerpo común. Devuelve SIEMPRE un 303 a una ficha, nunca una traza."""
    from app.auth import audit as auth_audit  # noqa: PLC0415
    from app.authz import juegos  # noqa: PLC0415
    from app.services.v3_apply import ApplyError  # noqa: PLC0415
    from app.services.v3_correccion import (  # noqa: PLC0415
        CorreccionError, CorreccionService,
    )

    quien = _quien(user)
    entidad = (entidad or "").strip()
    volver_a = entidad

    def _auditar(resultado: str, codigo: str, **extra) -> None:
        auditoria_operaciones.registrar(
            auth_audit.KNOWLEDGE_CORRECTION, resultado, capacidad=capacidad.name,
            user=user, route=capacidad.path,
            metadata={"accion": accion, "entidad": entidad, "codigo": codigo, **extra},
        )

    def _fallo(codigo: str, exc: Optional[BaseException] = None) -> RedirectResponse:
        panel_errors.registrar(codigo, exc, entidad=entidad, operador=quien)
        audit.warning("capacidad=%s operador=%s entidad=%s resultado=RECHAZADO codigo=%s",
                      capacidad.name, quien, entidad, codigo)
        _auditar(auditoria_operaciones.RESULTADO_RECHAZADO, codigo)
        return _vuelta(request, volver_a, codigo)

    # EL AMBITO SALE DEL NODO QUE ESTE LECTOR VE, no del formulario.
    try:
        nodo = provider.entity(entidad) if entidad else None
    except Exception as exc:  # noqa: BLE001
        return _fallo("CORRECTION_GRAPH_UNAVAILABLE", exc)
    if nodo is None:
        return _fallo("CORRECTION_TARGET_MISSING")
    workspace = str(nodo.get("workspace") or "")
    if not workspace or not ops._al_alcance_del_gestor(request, user, workspace):
        return _fallo("CORRECTION_TARGET_MISSING")
    if not juegos.admite_sellar_y_aplicar(workspace):
        return _fallo("JUEGO_NO_DISPONIBLE")
    if confirmo is not None and confirmo != "si":
        return _fallo("CORRECTION_NOT_CONFIRMED")

    # UN HECHO concreto: tiene que ser uno de los hechos vigentes VISIBLES de
    # esta entidad. Un id de otro juego o de otra entidad no se acepta.
    hecho = (datos.get("hecho") or "").strip()
    if hecho:
        try:
            visibles = provider.list_assertions(workspace, subject_entity_id=entidad)
        except Exception as exc:  # noqa: BLE001
            return _fallo("CORRECTION_GRAPH_UNAVAILABLE", exc)
        if hecho not in {a.get("assertion_id") for a in visibles or []}:
            return _fallo("CORRECTION_TARGET_MISSING")
        datos["hecho"] = hecho

    # LA SUPERVIVIENTE de una fusión: visible para este lector y del mismo juego.
    if con is not None:
        con = con.strip()
        if not con:
            return _fallo("CORRECTION_TARGET_MISSING")
        if con == entidad:
            return _fallo("MERGE_SAME_ENTITY")
        try:
            otra = provider.entity(con)
        except Exception as exc:  # noqa: BLE001
            return _fallo("CORRECTION_GRAPH_UNAVAILABLE", exc)
        if otra is None or str(otra.get("workspace") or "") != workspace:
            return _fallo("CORRECTION_TARGET_MISSING")
        datos["con"] = con

    operador = f"panel:{quien}" if quien else "panel:anonimo"
    servicio = CorreccionService()
    try:
        if pendiente is not None:
            hecho_ = servicio.aplicar_pendiente(workspace=workspace, job_id=pendiente.strip(),
                                                operador=operador)
        else:
            hecho_ = servicio.corregir(accion=accion, workspace=workspace,
                                       datos={**datos, "entidad": entidad}, operador=operador)
    except CorreccionError as exc:
        return _fallo(exc.code if exc.code in panel_errors.CATALOGO else "CORRECTION_FAILED")
    except ApplyError as exc:
        return _fallo(exc.code)
    except Exception as exc:  # noqa: BLE001 - nada tecnico llega al operador
        return _fallo("CORRECTION_FAILED", exc)

    if accion == "fusionar" and hecho_.get("aviso") == "CORRECTION_APPLIED":
        volver_a = datos["con"]
    audit.info("capacidad=%s operador=%s entidad=%s correccion=%s apply=%s resultado=OK",
               capacidad.name, quien, entidad, hecho_.get("job_id"), hecho_.get("apply_id"))
    _auditar(auditoria_operaciones.RESULTADO_OK, hecho_["aviso"],
             correccion=hecho_.get("job_id"), apply=hecho_.get("apply_id"),
             motivo=hecho_.get("motivo"), resumen=hecho_.get("resumen") or {})
    return _vuelta(
        request, volver_a, hecho_["aviso"], apply_id=hecho_.get("apply_id"),
        pendiente=hecho_.get("job_id") if hecho_["aviso"] == "CORRECTION_PENDING" else None,
    )


def _preambulo(request: Request, user, token: str, capacidad):
    denegado = ops._authorize(request, user)
    if denegado is not None:
        return denegado
    ops._csrf_auditado(request, token, capacidad, user)
    return None


@router.post(_ruta(CAPACIDAD_EDITAR), name="chassis_operations_correccion_editar")
def corregir_editar(
    request: Request,
    entidad: str = Form(default=""),
    nombre: str = Form(default=""),
    tipo: str = Form(default=""),
    alias: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(ops._guarda_auditada(CAPACIDAD_EDITAR)),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """Edición mínima en el sitio. Un campo vacío NO se toca (no se borra)."""
    parado = _preambulo(request, user, csrf_token, CAPACIDAD_EDITAR)
    if parado is not None:
        return parado
    return _corregir(request, user, provider, CAPACIDAD_EDITAR, accion="editar",
                     entidad=entidad, datos={
                         "nombre": nombre.strip() or None,
                         "tipo": tipo.strip() or None,
                         "alias": _alias(alias),
                     })


@router.post(_ruta(CAPACIDAD_RETRACTAR), name="chassis_operations_correccion_retractar")
def corregir_retractar(
    request: Request,
    entidad: str = Form(default=""),
    hecho: str = Form(default=""),
    motivo: str = Form(default=""),
    confirmo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(ops._guarda_auditada(CAPACIDAD_RETRACTAR)),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """Retracta la entidad (y sus hechos vigentes) o, con `hecho`, ese hecho."""
    parado = _preambulo(request, user, csrf_token, CAPACIDAD_RETRACTAR)
    if parado is not None:
        return parado
    return _corregir(request, user, provider, CAPACIDAD_RETRACTAR, accion="retractar",
                     entidad=entidad, confirmo=confirmo,
                     datos={"hecho": hecho, "motivo": motivo.strip() or None})


@router.post(_ruta(CAPACIDAD_FUSIONAR), name="chassis_operations_correccion_fusionar")
def corregir_fusionar(
    request: Request,
    entidad: str = Form(default=""),
    con: str = Form(default=""),
    confirmo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(ops._guarda_auditada(CAPACIDAD_FUSIONAR)),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """`entidad` se absorbe en `con`, que es la que queda."""
    parado = _preambulo(request, user, csrf_token, CAPACIDAD_FUSIONAR)
    if parado is not None:
        return parado
    return _corregir(request, user, provider, CAPACIDAD_FUSIONAR, accion="fusionar",
                     entidad=entidad, confirmo=confirmo, con=con, datos={})


@router.post(_ruta(CAPACIDAD_VISIBILIDAD), name="chassis_operations_correccion_visibilidad")
def corregir_visibilidad(
    request: Request,
    entidad: str = Form(default=""),
    hecho: str = Form(default=""),
    nivel: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(ops._guarda_auditada(CAPACIDAD_VISIBILIDAD)),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """Override EXPLÍCITO de visibilidad sobre la entidad o, con `hecho`, el hecho."""
    parado = _preambulo(request, user, csrf_token, CAPACIDAD_VISIBILIDAD)
    if parado is not None:
        return parado
    return _corregir(request, user, provider, CAPACIDAD_VISIBILIDAD, accion="visibilidad",
                     entidad=entidad, datos={"hecho": hecho, "nivel": nivel.strip()})


@router.post(_ruta(CAPACIDAD_APLICAR), name="chassis_operations_correccion_aplicar")
def corregir_aplicar_pendiente(
    request: Request,
    entidad: str = Form(default=""),
    pendiente: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(ops._guarda_auditada(CAPACIDAD_APLICAR)),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    """Aplica la corrección SELLADA `pendiente` del juego de `entidad`."""
    parado = _preambulo(request, user, csrf_token, CAPACIDAD_APLICAR)
    if parado is not None:
        return parado
    return _corregir(request, user, provider, CAPACIDAD_APLICAR, accion="aplicar",
                     entidad=entidad, datos={}, pendiente=pendiente)


__all__ = [
    "CAPACIDAD_APLICAR", "CAPACIDAD_EDITAR", "CAPACIDAD_FUSIONAR",
    "CAPACIDAD_RETRACTAR", "CAPACIDAD_VISIBILIDAD", "router",
]
