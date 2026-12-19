"""Endpoints sobre la cola de jobs (data-engine/job_store).

Los GET son de solo lectura: no crean, cancelan, reintentan ni borran jobs. Si
jobs.db no existe o no es legible, responden de forma amable (ok: false) en vez
de romper.

J-1. Tres POST de ADMINISTRACION: `/api/jobs/{id}/retry|cancel|ignore`. Hacen
lo mismo que los botones de la ficha y que la consola (`jobs.acciones`, via
`app.jobs_acciones`), con las mismas reglas de estado. Exigen rol admin con la
autenticacion ACTIVADA (`require_api_admin`: con auth apagada, 403) y el token
CSRF de la sesion en la cabecera `X-CSRF-Token` (o en el campo `csrf_token`).
Responden `{"ok", "code", "message"}`; un trabajo fuera de ambito responde
igual que uno que no existe.

Aislamiento (M5a): un job pertenece a un workspace y, si lo declara, a una
partida. Estas rutas aplican el MISMO ámbito que el resto del visor
(``get_visibility_scope``): lo que no es visible no se lista, no se cuenta y no
se puede consultar por id. Además, el detalle operativo (payload con rutas de
fichero del servidor, resultado, mensaje de error) se recorta para quien no es
admin.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.auth.config import get_auth_settings
from app.auth.csrf import validate_csrf
from app.auth.dependencies import require_api_admin
from app.authz.dependencies import get_visibility_scope
from app.authz.scope import VisibilityScope
from app.jobs_client import jobs_db_status, scoped_counts, scoped_job, scoped_jobs

router = APIRouter()

#: Mismo registro de auditoria que las capacidades del panel.
audit = logging.getLogger("panel.audit")


@router.get("/api/jobs")
def api_jobs(
    workspace: str | None = Query(default=None),
    status: str | None = Query(default=None),
    job_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    status_info = jobs_db_status()
    if not status_info["ok"]:
        return {"ok": False, "error": status_info["error"]}

    jobs = scoped_jobs(scope, workspace=workspace, status=status,
                       job_type=job_type, limit=limit)
    return {"ok": True, "jobs": jobs}


@router.get("/api/jobs/counts")
def api_jobs_counts(
    workspace: str | None = Query(default=None),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    status_info = jobs_db_status()
    if not status_info["ok"]:
        return {"ok": False, "error": status_info["error"]}

    return {"ok": True, "counts": scoped_counts(scope, workspace=workspace)}


@router.get("/api/jobs/{job_id}")
def api_job_detail(
    job_id: str,
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    status_info = jobs_db_status()
    if not status_info["ok"]:
        return {"ok": False, "error": status_info["error"]}

    job = scoped_job(scope, job_id)
    if job is None:
        # Fuera de ámbito e inexistente se responden igual: no se revela la
        # existencia de un job de otra partida/workspace.
        return {"ok": False, "error": "job_not_found"}
    return {"ok": True, "job": job}


# ---------------------------------------------------------------------------
# J-1. Reintentar, cancelar e ignorar, por API (solo administracion)
# ---------------------------------------------------------------------------

#: Rechazo -> estado HTTP. El cuerpo lleva SIEMPRE el codigo y su frase.
_HTTP_DEL_RECHAZO = {
    "JOB_NOT_FOUND": 404,
    "JOB_ACTION_UNKNOWN": 400,
    "QUEUE_UNAVAILABLE": 503,
}


#: Accion -> sufijo de la ruta. La ruta y su capacidad declarada se derivan de
#: aqui: `app.chassis.WRITE_CAPABILITIES` (`via="api"`) es la autoridad.
_SUFIJOS = {"reintentar": "retry", "cancelar": "cancel", "ignorar": "ignore"}


def _capacidad_de_api(accion: str):
    from app.chassis import declared_write  # noqa: PLC0415

    return declared_write(f"/api/jobs/{{job_id}}/{_SUFIJOS[accion]}", "POST")


def _admin_auditado(accion: str):
    """`require_api_admin()`, con el rechazo por rol en la auditoria persistente.

    El 403 de la guarda nace dentro de la dependencia, antes del manejador:
    esta envoltura llama a la MISMA guarda y, si rechaza, lo apunta.
    """
    from app.auth.dependencies import get_current_api_user  # noqa: PLC0415

    comprobar = require_api_admin()

    async def _guarda(request: Request, user=Depends(get_current_api_user)):
        try:
            return await comprobar(request, user)
        except HTTPException as exc:
            if exc.status_code == 403:
                from app import auditoria_operaciones  # noqa: PLC0415

                cap = _capacidad_de_api(accion)
                auditoria_operaciones.denegado(
                    auditoria_operaciones.MOTIVO_ROL,
                    capacidad=cap.name if cap else f"api.jobs.{accion}",
                    user=user, route=cap.path if cap else None)
            raise

    return _guarda


def _panel_encendido_o_404(accion: str) -> None:
    """El interruptor del hueco B, como en la web: apagado -> 404.

    El hueco se saca de la capacidad DECLARADA: una ruta sin declarar no tiene
    hueco y responde 404 tambien (falla cerrado).
    """
    from app.chassis import slot_de_capacidad_api, slot_enabled  # noqa: PLC0415

    cap = _capacidad_de_api(accion)
    slot = slot_de_capacidad_api(cap.path, "POST") if cap else None
    if slot is None or not slot_enabled(slot):
        raise HTTPException(status_code=404, detail="El panel de operaciones está apagado")


async def _verificar_csrf_de_api(request: Request, accion: str = "", user=None) -> None:
    """El token CSRF de la sesion: cabecera `X-CSRF-Token` o campo `csrf_token`.

    Misma verificacion que los formularios del panel (`validate_csrf`). Sin
    token valido, 403 y no se mira siquiera que trabajo se pidio. El rechazo
    queda en la auditoria persistente.
    """
    cfg = get_auth_settings()
    token = request.headers.get("x-csrf-token") or ""
    if not token:
        tipo = request.headers.get("content-type") or ""
        if tipo.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
            formulario = await request.form()
            token = str(formulario.get("csrf_token") or "")
    session = getattr(request.state, "session", None)
    raw = getattr(request.state, "csrf_raw", "")
    if not validate_csrf(token, session.id if session else 0, raw,
                         secret=cfg.S9K_CSRF_SECRET):
        from app import auditoria_operaciones  # noqa: PLC0415

        cap = _capacidad_de_api(accion) if accion in _SUFIJOS else None
        auditoria_operaciones.denegado(
            auditoria_operaciones.MOTIVO_CSRF,
            capacidad=cap.name if cap else f"api.jobs.{accion}",
            user=user, route=cap.path if cap else None)
        raise HTTPException(status_code=403, detail="CSRF inválido")


async def _accion_de_api(request: Request, accion: str, job_id: str, user,
                         scope: VisibilityScope, forzar: bool = False):
    """La accion, ya pasados rol (dependencia), interruptor y CSRF (en cada ruta)."""
    from app import auditoria_operaciones, jobs_acciones, panel_errors  # noqa: PLC0415
    from app.auth import audit as auth_audit  # noqa: PLC0415

    quien = getattr(user, "username", None)
    hecho = jobs_acciones.ejecutar(scope, accion, job_id, forzar=forzar)
    codigo = hecho["code"]
    cap = _capacidad_de_api(accion)
    auditoria_operaciones.registrar(
        auth_audit.JOB_ACTION,
        auditoria_operaciones.RESULTADO_OK if hecho["ok"]
        else auditoria_operaciones.RESULTADO_RECHAZADO,
        capacidad=cap.name, user=user, route=cap.path,
        metadata={"accion": accion, "trabajo": job_id, "codigo": codigo,
                  "estado": hecho.get("estado"), "forzado": bool(forzar), "via": "api"},
    )
    if hecho["ok"]:
        audit.info("api=jobs.%s operador=%s trabajo=%s resultado=OK codigo=%s "
                   "estado_previo=%s forzado=%s", accion, quien, job_id, codigo,
                   hecho.get("estado"), bool(forzar))
        acuse = jobs_acciones.acuse(codigo, job_id=job_id) or {}
        return {"ok": True, "code": codigo, "message": acuse.get("message", "")}
    audit.warning("api=jobs.%s operador=%s trabajo=%s resultado=RECHAZADO codigo=%s "
                  "estado=%s", accion, quien, job_id, codigo, hecho.get("estado"))
    return JSONResponse(
        status_code=_HTTP_DEL_RECHAZO.get(codigo, 409),
        content={"ok": False, "code": codigo,
                 "message": panel_errors.CATALOGO.get(codigo, "")},
    )


@router.post("/api/jobs/{job_id}/retry")
async def api_job_retry(
    job_id: str,
    request: Request,
    forzar: bool = Query(default=False),
    user=Depends(_admin_auditado("reintentar")),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Reintentar. `forzar=true` es la confirmacion expresa de un fallo permanente."""
    # Orden: rol (dependencia) -> interruptor del hueco -> CSRF -> accion. La
    # verificacion del CSRF va AQUI, en la ruta: es la evidencia de escritura
    # que lee `scripts/route_map/write_spec.py`.
    _panel_encendido_o_404("reintentar")
    await _verificar_csrf_de_api(request, "reintentar", user)
    return await _accion_de_api(request, "reintentar", job_id, user, scope, forzar=forzar)


@router.post("/api/jobs/{job_id}/cancel")
async def api_job_cancel(
    job_id: str,
    request: Request,
    user=Depends(_admin_auditado("cancelar")),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Cancelar. Si esta en curso, el worker detiene su proceso."""
    # Orden: rol (dependencia) -> interruptor del hueco -> CSRF -> accion. La
    # verificacion del CSRF va AQUI, en la ruta: es la evidencia de escritura
    # que lee `scripts/route_map/write_spec.py`.
    _panel_encendido_o_404("cancelar")
    await _verificar_csrf_de_api(request, "cancelar", user)
    return await _accion_de_api(request, "cancelar", job_id, user, scope)


@router.post("/api/jobs/{job_id}/ignore")
async def api_job_ignore(
    job_id: str,
    request: Request,
    user=Depends(_admin_auditado("ignorar")),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Marcar como revisado: no se reintenta."""
    # Orden: rol (dependencia) -> interruptor del hueco -> CSRF -> accion. La
    # verificacion del CSRF va AQUI, en la ruta: es la evidencia de escritura
    # que lee `scripts/route_map/write_spec.py`.
    _panel_encendido_o_404("ignorar")
    await _verificar_csrf_de_api(request, "ignorar", user)
    return await _accion_de_api(request, "ignorar", job_id, user, scope)
