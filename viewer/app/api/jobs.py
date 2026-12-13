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


async def _verificar_csrf_de_api(request: Request) -> None:
    """El token CSRF de la sesion: cabecera `X-CSRF-Token` o campo `csrf_token`.

    Misma verificacion que los formularios del panel (`validate_csrf`). Sin
    token valido, 403 y no se mira siquiera que trabajo se pidio.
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
        raise HTTPException(status_code=403, detail="CSRF inválido")


async def _accion_de_api(request: Request, accion: str, job_id: str, user,
                         scope: VisibilityScope, forzar: bool = False):
    from app import jobs_acciones, panel_errors  # noqa: PLC0415

    # (El CSRF lo verifica cada manejador ANTES de llamar aqui.)
    quien = getattr(user, "username", None)
    hecho = jobs_acciones.ejecutar(scope, accion, job_id, forzar=forzar)
    codigo = hecho["code"]
    if hecho["ok"]:
        audit.info("api=jobs.%s operador=%s trabajo=%s resultado=OK codigo=%s "
                   "estado_previo=%s forzado=%s", accion, quien, job_id, codigo,
                   hecho.get("estado"), bool(forzar))
        return {"ok": True, "code": codigo, "message": jobs_acciones.ACUSES.get(codigo, "")}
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
    user=Depends(require_api_admin()),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Reintentar. `forzar=true` es la confirmacion expresa de un fallo permanente."""
    await _verificar_csrf_de_api(request)
    return await _accion_de_api(request, "reintentar", job_id, user, scope, forzar=forzar)


@router.post("/api/jobs/{job_id}/cancel")
async def api_job_cancel(
    job_id: str,
    request: Request,
    user=Depends(require_api_admin()),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Cancelar. Si esta en curso, el worker detiene su proceso."""
    await _verificar_csrf_de_api(request)
    return await _accion_de_api(request, "cancelar", job_id, user, scope)


@router.post("/api/jobs/{job_id}/ignore")
async def api_job_ignore(
    job_id: str,
    request: Request,
    user=Depends(require_api_admin()),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Marcar como revisado: no se reintenta."""
    await _verificar_csrf_de_api(request)
    return await _accion_de_api(request, "ignorar", job_id, user, scope)
