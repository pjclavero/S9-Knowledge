"""Selector de partida activa (M5a, docs/v3/49-multipartida-diseno.md §2.6).

Un usuario logueado puede tener varias partidas asignadas por un admin
(``partida_access``), pero solo una activa por sesión (``sessions.
active_partida``). Este router expone el único punto de escritura de ese
estado: elegir cuál está activa ahora mismo. No hace ninguna otra cosa —
el aislamiento real ocurre en ``app.policies.engine.VisibilityPolicy``
sobre el valor que aquí se fija.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.auth import audit, db as auth_db
from app.auth.config import get_auth_settings
from app.auth.csrf import validate_csrf
from app.auth.dependencies import require_authenticated_user
from app.auth.models import User
from app.auth.next_url import ruta_interna_o_defecto
from app.authz import existencia, juegos

router = APIRouter()


def _get_db_path() -> Path:
    return Path(get_auth_settings().S9K_AUTH_DB_PATH)


def _safe_next(next_url: Optional[str]) -> str:
    """Anti open-redirect: mismo criterio que ``/login`` porque es el MISMO
    código, no una copia que dice serlo. Ver ``app.auth.next_url``."""
    return ruta_interna_o_defecto(next_url)


@router.post("/partida/select")
async def select_partida(
    request: Request,
    partida_id: str = Form(default=""),
    next: str = Form(default="/"),
    csrf_token: str = Form(...),
    user: User = Depends(require_authenticated_user),
):
    if isinstance(user, RedirectResponse):
        return user

    session = getattr(request.state, "session", None)
    cfg = get_auth_settings()
    raw = getattr(request.state, "csrf_raw", "")
    if not validate_csrf(csrf_token, session.id if session else 0, raw, secret=cfg.S9K_CSRF_SECRET):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    # Cadena vacía (o solo espacios) = "volver a la capa juego", nunca una
    # partida llamada "". Semántica explícita, igual que en M4.
    chosen = partida_id.strip() or None
    db_path = _get_db_path()
    # CORTE 1: el ámbito sale del ÚNICO sitio que lo decide, no de una lectura
    # propia de settings. Vacío = no determinable = fail-closed, igual que antes.
    # M-3: ese ámbito es el JUEGO ACTIVO de la sesión: una partida se elige
    # dentro del juego con el que se trabaja, nunca en otro.
    workspace = juegos.juego_activo_de_la_peticion(request)
    with auth_db.get_conn(db_path) as conn:
        if chosen is not None:
            if not user.is_admin():
                # S1: misma autoridad que pinta el selector -- fail-closed sin
                # workspace efectivo determinable, sin repetir aquí ese cálculo.
                allowed = [
                    a.partida_id
                    for a in existencia.partidas_seleccionables(conn, user, workspace)
                ]
                if chosen not in allowed:
                    raise HTTPException(
                        status_code=403,
                        detail="No tienes asignada esa partida.",
                    )
            elif not existencia.partida_existe(conn, workspace, chosen):
                # El admin ve todo igualmente (admin_full), pero fijar una
                # partida inexistente solo puede ser un error: se rechaza para
                # que no quede estado sin sentido en la sesión.
                raise HTTPException(
                    status_code=400,
                    detail="Esa partida no existe.",
                )
        if session is not None:
            auth_db.set_session_active_partida(conn, session.id, chosen)
        audit.log(
            conn, audit.PARTIDA_SELECTED, "success",
            user_id=user.id, username_snapshot=user.username,
            metadata={"partida_id": chosen},
        )

    return RedirectResponse(url=_safe_next(next), status_code=302)


@router.post("/juego/select")
async def select_juego(
    request: Request,
    workspace: str = Form(default=""),
    next: str = Form(default="/"),
    csrf_token: str = Form(...),
    user: User = Depends(require_authenticated_user),
):
    """Elige el JUEGO ACTIVO de la sesión (M-3; USR §5, 49 §13).

    Igual que la partida: un usuario puede tener varios juegos concedidos, pero
    trabaja con uno a la vez. Solo se acepta un juego que la MISMA autoridad
    que pinta el selector (`authz.juegos`) dice que este usuario tiene. Cambiar
    de juego limpia la partida activa (una partida es de un juego).
    """
    if isinstance(user, RedirectResponse):
        return user

    session = getattr(request.state, "session", None)
    cfg = get_auth_settings()
    raw = getattr(request.state, "csrf_raw", "")
    if not validate_csrf(csrf_token, session.id if session else 0, raw, secret=cfg.S9K_CSRF_SECRET):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    elegido = workspace.strip()
    if not elegido or elegido not in juegos.juegos_de_la_peticion(request):
        # Un juego inventado y un juego ajeno dan la MISMA respuesta: distinguirlos
        # convertiría este formulario en un enumerador de juegos ajenos.
        raise HTTPException(status_code=403, detail="No tienes acceso a ese juego.")

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        if session is not None:
            auth_db.set_session_active_workspace(conn, session.id, elegido)
        audit.log(
            conn, audit.WORKSPACE_SELECTED, "success",
            user_id=user.id, username_snapshot=user.username,
            metadata={"workspace": elegido},
        )

    return RedirectResponse(url=_safe_next(next), status_code=302)
