"""Rutas de consulta de SOLO LECTURA: listado paginado de entidades y fuentes,
fichas de entidad, detalle de fuente, panel de calidad.

Contratos:
  /entities, /entities/{id}, /api/entities, /api/entities/{id}  → viewer+
  /sources, /sources/{id}, /api/sources, /api/sources/{id}      → reviewer+
  /quality, /api/quality                                          → reviewer+

0 escrituras en Neo4j. Todos los métodos son GET/HEAD/OPTIONS.
"""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth.config import get_auth_settings
from app.auth.dependencies import require_api_role, require_api_authenticated_user
from app.authz.ambito import MENSAJE_SIN_AMBITO, ambito_de_la_peticion, exigir_ambito
from app.authz.dependencies import get_filtered_provider, get_visibility_scope
from app.authz.scope import VisibilityScope
from app.config import get_settings
# OJO: NO importar `get_provider` aqui. Este router debe usar SIEMPRE el
# proveedor filtrado por politica; tener el crudo importado al lado invita
# a usarlo por error, y esa via se salta la autorizacion entera.
#
# Y POR LA MISMA RAZON: NO importar `get_default_workspace` ni leer
# `settings.S9K_DEFAULT_WORKSPACE` para decidir el ambito de una consulta. Ese
# era el patron viejo (`ws = workspace or settings.S9K_DEFAULT_WORKSPACE`,
# ocho veces en este fichero): el ambito lo elegia el cliente, y cuando no lo
# mandaba lo elegia el ENTORNO. La autoridad es `app.authz.ambito`.
from app.labels import review_status_label
from app.providers.base import GraphProvider
from app.serializers import serialize_edge, serialize_node

BASE_DIR = Path(__file__).resolve().parent.parent


def _etiquetar_conteos_por_estado(conteos):
    """Añade etiqueta legible a los contadores agregados de `review_status`.

    Los paneles de calidad y de fuente pintaban la CLAVE CRUDA del contador.
    Eso dejaba el defecto cerrado a medias: `review_status_label` protegía la
    ficha de una entidad, pero un `approved` heredado en el grafo —valor que el
    vocabulario canónico no contiene— seguía apareciendo en el panel de calidad
    como si fuera un estado legítimo del sistema, y encima agregado y contado.

    Un contador no es menos dato que una ficha: si el recuento nombra estados
    que el sistema no reconoce, lo que se está midiendo no es lo que se cree.
    """
    if not conteos:
        return conteos
    if isinstance(conteos, dict):
        return {
            clave: {"clave": clave, "etiqueta": review_status_label(clave) or "—",
                    "count": valor}
            for clave, valor in conteos.items()
        }
    return [
        {**fila, "review_status_label":
            review_status_label(fila.get("review_status")) or "—"}
        for fila in conteos
    ]
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# ---------------------------------------------------------------------------
# Guardias HTML
# ---------------------------------------------------------------------------

def html_guard(request: Request):
    """viewer+: público con auth off; anónimo con auth on -> 302 /login."""
    if not get_auth_settings().S9K_AUTH_ENABLED:
        return None
    user = getattr(request.state, "user", None)
    if user is None:
        return RedirectResponse(url=f"/login?next={request.url.path}", status_code=302)
    return user


def html_role_guard(role: str):
    """reviewer+: público con auth off; 302 /login si anónimo; 403 si rol insuficiente."""
    _rank = {"admin": 3, "reviewer": 2, "viewer": 1}

    async def _guard(request: Request):
        if not get_auth_settings().S9K_AUTH_ENABLED:
            return None
        user = getattr(request.state, "user", None)
        if user is None:
            return RedirectResponse(url=f"/login?next={request.url.path}", status_code=302)
        if _rank.get(user.role, 0) < _rank.get(role, 0):
            raise HTTPException(status_code=403, detail="Acceso denegado")
        return user

    return _guard


# ---------------------------------------------------------------------------
# Helpers de paginación y validación
# ---------------------------------------------------------------------------

_VALID_ORDERS = {"asc", "desc"}
_VALID_SORTS = {"canonical_name", "entity_type", "confidence", "review_status", "created_at"}

_WRITE_TOKENS_RE = re.compile(
    r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|LOAD\s+CSV|FOREACH)\b",
    re.IGNORECASE,
)


def _build_pagination(total: int, limit: int, offset: int) -> dict:
    return {
        "limit": limit,
        "offset": offset,
        "total": total,
        "has_next": offset + limit < total,
        "has_previous": offset > 0,
    }


def _validate_query_params(
    q: str,
    limit: int,
    offset: int,
    sort: str,
    order: str,
    settings,
) -> tuple[str, int, int, str, str]:
    """Valida y normaliza parámetros de listado. Lanza HTTPException 400 si inválidos."""
    if len(q) > settings.S9K_VIEWER_MAX_SEARCH_LENGTH:
        raise HTTPException(status_code=400, detail="Parámetro 'q' demasiado largo")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset debe ser >= 0")
    if sort not in _VALID_SORTS:
        sort = "canonical_name"  # allowlist silenciosa (no error, se normaliza)
    if order not in _VALID_ORDERS:
        raise HTTPException(status_code=400, detail="order debe ser 'asc' o 'desc'")
    limit = max(1, min(limit, settings.S9K_VIEWER_MAX_PAGE_SIZE))
    return q, limit, offset, sort, order



def _sin_ambito_html(request: Request, user) -> HTMLResponse:
    """Misma decision que el 409 de la API, en HTML.

    Un criterio para todos: con la autoridad sin resolver, la pantalla NO se
    pinta como un workspace normal que resulta estar vacio. Decir "0 entidades"
    ahi es una afirmacion falsa sobre el contenido.
    """
    return templates.TemplateResponse(
        request, "error.html",
        {"code": 409, "message": MENSAJE_SIN_AMBITO, "auth_user": user},
        status_code=409,
    )


router = APIRouter()

# ---------------------------------------------------------------------------
# API /api/entities — listado paginado (viewer+)
# ---------------------------------------------------------------------------

@router.get("/api/entities")
def api_entities(
    workspace: Optional[str] = Query(default=None),
    q: str = Query(default=""),
    entity_type: Optional[str] = Query(default=None),
    source_kind: Optional[str] = Query(default=None),
    review_status: Optional[str] = Query(default=None),
    visibility: Optional[str] = Query(default=None),
    quality_status: Optional[str] = Query(default=None),
    min_confidence: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    sort: str = Query(default="canonical_name"),
    order: str = Query(default="asc"),
    limit: int = Query(default=None),
    offset: int = Query(default=0, ge=0),
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    _=Depends(require_api_authenticated_user),
):
    settings = get_settings()
    if limit is None:
        limit = settings.S9K_VIEWER_DEFAULT_PAGE_SIZE
    q, limit, offset, sort, order = _validate_query_params(q, limit, offset, sort, order, settings)
    # El ambito lo decide la autoridad del servidor (app.authz.ambito),
    # no el parametro del cliente ni el entorno. Sin ambito resuelto: 409.
    ws = exigir_ambito(scope.ctx, workspace)

    try:
        items, total = provider.list_entities(
            ws,
            q=q,
            entity_type=entity_type,
            source_kind=source_kind,
            review_status=review_status,
            visibility=visibility,
            quality_status=quality_status,
            min_confidence=min_confidence,
            sort=sort,
            order=order,
            limit=limit,
            offset=offset,
        )
    except TimeoutError:
        raise HTTPException(status_code=504, detail={"error": {"code": "QUERY_TIMEOUT", "message": "Consulta excedió el tiempo límite"}})
    except Exception:
        raise HTTPException(status_code=503, detail={"error": {"code": "PROVIDER_UNAVAILABLE", "message": "Fuente de datos no disponible"}})

    serialized = [serialize_node(n) for n in items]
    return {
        "items": serialized,
        # PR-2 (USABLE-V1): la respuesta que TRAE los datos dice en qué modo
        # está. Antes, con `S9K_GRAPH_PROVIDER=mock`, este endpoint devolvía
        # las 9 entidades de muestra sin ninguna marca en el JSON: las 12
        # superficies HTML llevaban el aviso DEMO, pero un consumidor de la
        # API necesitaba una SEGUNDA llamada a `/api/status` para saber que
        # eran inventadas. Misma clave y mismo valor que publica `/api/status`
        # (`provider.name`), que es la MISMA autoridad —el proveedor vivo—:
        # no es una segunda lectura de la declaración.
        "provider": provider.name,
        "pagination": _build_pagination(total, limit, offset),
        "filters": {
            "workspace": ws,
            "q": q,
            "entity_type": entity_type,
            "source_kind": source_kind,
            "review_status": review_status,
            "visibility": visibility,
            "quality_status": quality_status,
            "min_confidence": min_confidence,
            "sort": sort,
            "order": order,
        },
    }


# ---------------------------------------------------------------------------
# API /api/entities/{entity_id} — ficha de entidad (viewer+)
# ---------------------------------------------------------------------------

@router.get("/api/entities/{entity_id}")
def api_entity_detail(
    entity_id: str,
    provider: GraphProvider = Depends(get_filtered_provider),
    _=Depends(require_api_authenticated_user),
):
    try:
        node = provider.entity(entity_id)
    except Exception:
        raise HTTPException(status_code=503, detail={"error": {"code": "PROVIDER_UNAVAILABLE", "message": "Fuente de datos no disponible"}})

    if node is None:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "ENTITY_NOT_FOUND", "message": "Entidad no encontrada"}},
        )

    try:
        outgoing, incoming = provider.relations_for_entity(entity_id)
    except Exception:
        outgoing, incoming = [], []

    def _with_other(edge: dict, other_key: str) -> dict:
        s = serialize_edge(edge)
        try:
            other = provider.entity(edge.get(other_key))
            s["other_entity"] = serialize_node(other) if other else None
        except Exception:
            s["other_entity"] = None
        return s

    return {
        "entity": serialize_node(node),
        "outgoing": [_with_other(e, "to") for e in outgoing],
        "incoming": [_with_other(e, "from") for e in incoming],
    }


# ---------------------------------------------------------------------------
# API /api/entities/{entity_id}/procedencia — documento, página y cita (reviewer+)
# ---------------------------------------------------------------------------
# Carril D. La ficha del árbol (`/graph`) y la ficha completa piden aquí de
# dónde sale lo que se sabe de una entidad. Misma política y MISMO rol que
# `/panel/resultado/.../hecho/...` (docs/v3/64 §2 y §5): reviewer, entidad
# visible, hecho sólo con TODOS sus extremos visibles, sólo el fragmento que lo
# sostiene. Sólo GET; no escribe nada.

@router.get("/api/entities/{entity_id}/procedencia")
def api_entity_provenance(
    entity_id: str,
    request: Request,
    provider: GraphProvider = Depends(get_filtered_provider),
    _=Depends(require_api_role("reviewer")),
):
    from app.providers.provenance_reader import reader_for  # noqa: PLC0415
    from app.services import entity_provenance  # noqa: PLC0415
    from app.services import result_provenance as servicio  # noqa: PLC0415

    try:
        datos = entity_provenance.procedencia_de_entidad(
            provider, reader_for(provider), entity_id)
    except servicio.ProcedenciaNoDisponible as exc:
        raise HTTPException(
            status_code=503, detail=servicio.detalle_seguro(exc.code)) from exc
    if datos is None:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "ENTITY_NOT_FOUND", "message": "Entidad no encontrada"}},
        )
    # REEVALUAR (carril D): para quien puede pedir una ingesta (admin, hueco B
    # encendido), cada cita lleva el `handle` del catálogo del servidor si su
    # documento identifica UNA fuente del juego. Es un slug, no una ruta.
    from app import graph_acceso  # noqa: PLC0415

    usuario = getattr(request.state, "user", None)
    if graph_acceso.reevaluacion_para(request.app, usuario) is not None:
        nombres = [c.get("documento") for h in datos.get("hechos") or []
                   for c in (h.get("citas") or [])]
        handles = graph_acceso.handles_de_documentos(datos.get("workspace") or "", nombres)
        for h in datos.get("hechos") or []:
            for c in h.get("citas") or []:
                c["reevaluar"] = handles.get(c.get("documento"))
    return datos


# ---------------------------------------------------------------------------
# HTML /entities — listado (viewer+)
# ---------------------------------------------------------------------------

@router.get("/entities", response_class=HTMLResponse)
def entities_page(
    request: Request,
    workspace: Optional[str] = None,
    q: str = "",
    entity_type: Optional[str] = None,
    source_kind: Optional[str] = None,
    review_status: Optional[str] = None,
    min_confidence: Optional[float] = None,
    sort: str = "canonical_name",
    order: str = "asc",
    limit: Optional[int] = None,
    offset: int = 0,
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    user=Depends(html_guard),
):
    if isinstance(user, RedirectResponse):
        return user
    settings = get_settings()
    if limit is None:
        limit = settings.S9K_VIEWER_DEFAULT_PAGE_SIZE
    q, limit, offset, sort, order = _validate_query_params(q, limit, offset, sort, order, settings)
    # Misma autoridad que la API hermana; el fail-closed se pinta como
    # tal (409), no como un workspace normal y vacio.
    ws = ambito_de_la_peticion(scope.ctx, workspace)
    if ws is None:
        return _sin_ambito_html(request, user)

    try:
        items, total = provider.list_entities(
            ws,
            q=q,
            entity_type=entity_type,
            source_kind=source_kind,
            review_status=review_status,
            min_confidence=min_confidence,
            sort=sort,
            order=order,
            limit=limit,
            offset=offset,
        )
    except Exception:
        items, total = [], 0

    serialized = [serialize_node(n) for n in items]
    pagination = _build_pagination(total, limit, offset)
    types = provider.entity_types(ws)

    return templates.TemplateResponse(
        request,
        "entities.html",
        {
            "workspace": ws,
            "q": q,
            "entity_type": entity_type or "",
            "types": types,
            "page": {**pagination, "items": serialized},
            "auth_user": user,
            "sort": sort,
            "order": order,
            "limit": limit,
        },
    )


# ---------------------------------------------------------------------------
# HTML /entities/{entity_id} — ficha de entidad (viewer+)
# ---------------------------------------------------------------------------

@router.get("/entities/{entity_id}", response_class=HTMLResponse)
def entity_detail_page(
    request: Request,
    entity_id: str,
    provider: GraphProvider = Depends(get_filtered_provider),
    user=Depends(html_guard),
):
    if isinstance(user, RedirectResponse):
        return user

    try:
        node = provider.entity(entity_id)
    except Exception:
        return templates.TemplateResponse(
            request, "error.html",
            {"code": 503, "message": "Fuente de datos no disponible", "auth_user": user},
            status_code=503,
        )

    if node is None:
        return templates.TemplateResponse(
            request, "error.html",
            {"code": 404, "message": "Entidad no encontrada", "auth_user": user},
            status_code=404,
        )

    try:
        outgoing, incoming = provider.relations_for_entity(entity_id)
    except Exception:
        outgoing, incoming = [], []

    def _with_other(edge: dict, other_key: str) -> dict:
        s = serialize_edge(edge)
        try:
            other = provider.entity(edge.get(other_key))
            s["other_entity"] = serialize_node(other) if other else None
        except Exception:
            s["other_entity"] = None
        return s

    return templates.TemplateResponse(
        request,
        "entity_detail.html",
        {
            "entity": serialize_node(node),
            "outgoing": [_with_other(e, "to") for e in outgoing],
            "incoming": [_with_other(e, "from") for e in incoming],
            "auth_user": user,
            # Carril D: las superficies de corrección que YA existen, resueltas
            # por rol, ruta montada y hueco encendido (`app.graph_acceso`).
            "correcciones": _correcciones(request, user),
            # Carril E: los formularios para CORREGIR lo ya aplicado (editar,
            # retractar, fusionar, visibilidad). Solo admin con el hueco B
            # encendido; `None` en cualquier otro caso y no se pinta nada.
            "correccion_web": _correccion_web(request, user, provider, node),
        },
    )


def _correccion_web(request: Request, user, provider, node):
    from app import graph_acceso  # noqa: PLC0415

    if isinstance(user, RedirectResponse):
        return None
    try:
        return graph_acceso.ficha_de_correccion(request, user, provider, node)
    except Exception:  # noqa: BLE001 - la ficha se lee aunque no se pueda corregir
        return None


def _correcciones(request: Request, user) -> list:
    from app import graph_acceso  # noqa: PLC0415

    if isinstance(user, RedirectResponse):
        return []
    return graph_acceso.correcciones_para(request.app, user)


# ---------------------------------------------------------------------------
# API /api/sources — listado de fuentes (reviewer+)
# ---------------------------------------------------------------------------

@router.get("/api/sources")
def api_sources(
    workspace: Optional[str] = Query(default=None),
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    _=Depends(require_api_role("reviewer")),
):
    # El ambito lo decide la autoridad del servidor (app.authz.ambito),
    # no el parametro del cliente ni el entorno. Sin ambito resuelto: 409.
    ws = exigir_ambito(scope.ctx, workspace)
    try:
        sources = provider.list_sources(ws)
    except Exception:
        raise HTTPException(status_code=503, detail={"error": {"code": "PROVIDER_UNAVAILABLE", "message": "Fuente de datos no disponible"}})
    return {"workspace": ws, "sources": sources}


# ---------------------------------------------------------------------------
# API /api/sources/{source_id} — detalle de fuente (reviewer+)
# ---------------------------------------------------------------------------

@router.get("/api/sources/{source_id}")
def api_source_detail(
    source_id: str,
    workspace: Optional[str] = Query(default=None),
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    _=Depends(require_api_role("reviewer")),
):
    # El ambito lo decide la autoridad del servidor (app.authz.ambito),
    # no el parametro del cliente ni el entorno. Sin ambito resuelto: 409.
    ws = exigir_ambito(scope.ctx, workspace)
    try:
        detail = provider.source_detail(ws, source_id)
    except Exception:
        raise HTTPException(status_code=503, detail={"error": {"code": "PROVIDER_UNAVAILABLE", "message": "Fuente de datos no disponible"}})

    if detail is None:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "SOURCE_NOT_FOUND", "message": "Fuente no encontrada"}},
        )
    return detail


# ---------------------------------------------------------------------------
# HTML /sources — listado de fuentes (reviewer+)
# ---------------------------------------------------------------------------

@router.get("/sources", response_class=HTMLResponse)
def sources_page(
    request: Request,
    workspace: Optional[str] = None,
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    user=Depends(html_role_guard("reviewer")),
):
    if isinstance(user, RedirectResponse):
        return user
    # Misma autoridad que la API hermana; el fail-closed se pinta como
    # tal (409), no como un workspace normal y vacio.
    ws = ambito_de_la_peticion(scope.ctx, workspace)
    if ws is None:
        return _sin_ambito_html(request, user)
    try:
        sources = provider.list_sources(ws)
    except Exception:
        sources = []
    return templates.TemplateResponse(
        request, "sources.html",
        {"workspace": ws, "sources": sources, "auth_user": user},
    )


# ---------------------------------------------------------------------------
# HTML /sources/{source_id} — detalle de fuente (reviewer+)
# ---------------------------------------------------------------------------

@router.get("/sources/{source_id}", response_class=HTMLResponse)
def source_detail_page(
    request: Request,
    source_id: str,
    workspace: Optional[str] = None,
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    user=Depends(html_role_guard("reviewer")),
):
    if isinstance(user, RedirectResponse):
        return user
    # Misma autoridad que la API hermana; el fail-closed se pinta como
    # tal (409), no como un workspace normal y vacio.
    ws = ambito_de_la_peticion(scope.ctx, workspace)
    if ws is None:
        return _sin_ambito_html(request, user)

    try:
        detail = provider.source_detail(ws, source_id)
    except Exception:
        return templates.TemplateResponse(
            request, "error.html",
            {"code": 503, "message": "Fuente de datos no disponible", "auth_user": user},
            status_code=503,
        )

    if detail is None:
        return templates.TemplateResponse(
            request, "error.html",
            {"code": 404, "message": "Fuente no encontrada", "auth_user": user},
            status_code=404,
        )

    detail = dict(detail)
    detail["by_review_status"] = _etiquetar_conteos_por_estado(
        detail.get("by_review_status")
    )
    return templates.TemplateResponse(
        request, "source_detail.html",
        {"workspace": ws, "source": detail, "auth_user": user},
    )


# ---------------------------------------------------------------------------
# API /api/quality — métricas de calidad (reviewer+)
# ---------------------------------------------------------------------------

@router.get("/api/quality")
def api_quality(
    workspace: Optional[str] = Query(default=None),
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    _=Depends(require_api_role("reviewer")),
):
    # El ambito lo decide la autoridad del servidor (app.authz.ambito),
    # no el parametro del cliente ni el entorno. Sin ambito resuelto: 409.
    ws = exigir_ambito(scope.ctx, workspace)
    try:
        metrics = provider.quality_metrics(ws)
    except Exception:
        raise HTTPException(status_code=503, detail={"error": {"code": "PROVIDER_UNAVAILABLE", "message": "Fuente de datos no disponible"}})
    return metrics


# ---------------------------------------------------------------------------
# HTML /quality — panel de calidad (reviewer+)
# ---------------------------------------------------------------------------

@router.get("/quality", response_class=HTMLResponse)
def quality_page(
    request: Request,
    workspace: Optional[str] = None,
    provider: GraphProvider = Depends(get_filtered_provider),
    scope: VisibilityScope = Depends(get_visibility_scope),
    user=Depends(html_role_guard("reviewer")),
):
    if isinstance(user, RedirectResponse):
        return user
    # Misma autoridad que la API hermana; el fail-closed se pinta como
    # tal (409), no como un workspace normal y vacio.
    ws = ambito_de_la_peticion(scope.ctx, workspace)
    if ws is None:
        return _sin_ambito_html(request, user)
    try:
        metrics = provider.quality_metrics(ws)
    except Exception:
        metrics = {}
    metrics = dict(metrics)
    metrics["by_review_status"] = _etiquetar_conteos_por_estado(
        metrics.get("by_review_status")
    )
    return templates.TemplateResponse(
        request, "quality.html",
        {"workspace": ws, "metrics": metrics, "auth_user": user},
    )
