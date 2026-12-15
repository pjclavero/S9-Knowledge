"""Aceptacion automatica: estado, interruptor y actas. Solo administracion.

`GET /admin/aceptacion-automatica` dice si la politica esta activa, desde
cuando y por quien, con que criterios (y de que documento sale cada uno) y que
ha hecho en las ultimas corridas: cuanto incorporo sola, cuanto dejo para una
persona y por que motivo, cuanto descarto.

`POST /admin/aceptacion-automatica/estado` la enciende o la apaga. Exige
administrador y CSRF, y el cambio queda en la cadena de auditoria del almacen
de revision (`AUTO_ACCEPTANCE_POLICY_ENABLED` / `..._DISABLED`) con su autor.
Activarla no requiere editar ningun fichero: viene ACTIVA por omision, y esa
activacion por omision tambien se anota.
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth.config import get_auth_settings
from app.auth.csrf import get_csrf_token_for_session, validate_csrf
from app.auth.dependencies import require_admin
from app.auth.models import User
from app.services import v3_aceptacion

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(prefix="/admin")

log = logging.getLogger("panel.aceptacion")

#: Cuantas actas se ensenan.
ACTAS = 30


def _csrf(request: Request, session_id: int) -> str:
    cfg = get_auth_settings()
    raw = getattr(request.state, "csrf_raw", "")
    return get_csrf_token_for_session(session_id, raw, secret=cfg.S9K_CSRF_SECRET)


def _csrf_valido(request: Request, token: str, session_id: int) -> bool:
    cfg = get_auth_settings()
    raw = getattr(request.state, "csrf_raw", "")
    return validate_csrf(token, session_id, raw, secret=cfg.S9K_CSRF_SECRET)


@router.get("/aceptacion-automatica", response_class=HTMLResponse,
            name="admin_aceptacion_automatica")
def admin_aceptacion(request: Request, admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)
    politica = v3_aceptacion._politica()
    estado = None
    corridas: list = []
    fallo = None
    try:
        servicio = v3_aceptacion.AceptacionAutomatica()
        estado = servicio.estado()
        corridas = servicio.store.corridas_de_politica(limite=ACTAS)
    except Exception as exc:  # noqa: BLE001 - se dice en pantalla, sin detalle interno
        log.error("aceptacion automatica: almacen no disponible (%s)", type(exc).__name__)
        fallo = getattr(exc, "code", None) or type(exc).__name__
    return templates.TemplateResponse(
        request, "auth/admin/aceptacion_automatica.html",
        {
            "estado": estado,
            "corridas": corridas,
            "fallo": fallo,
            "criterios": politica.CRITERIOS,
            "grupos": politica.GRUPO_ETIQUETAS,
            "identidad": politica.SISTEMA,
            "intervalo": v3_aceptacion.intervalo(),
            "csrf_token": _csrf(request, session.id if session else 0),
        },
    )


@router.post("/aceptacion-automatica/estado")
def admin_aceptacion_estado(
    request: Request,
    activa: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)
    if not _csrf_valido(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")
    if activa not in ("1", "0"):
        raise HTTPException(status_code=400, detail="valor no válido")
    servicio = v3_aceptacion.AceptacionAutomatica()
    servicio.fijar(activa=activa == "1", quien=admin.username)
    return RedirectResponse(url="/admin/aceptacion-automatica", status_code=303)
