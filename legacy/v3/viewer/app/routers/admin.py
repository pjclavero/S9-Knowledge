"""Panel de administración: gestión de usuarios y auditoría."""
from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth import audit, db as auth_db
from app.auth.config import get_auth_settings
from app.auth.csrf import get_csrf_token_for_session, validate_csrf
from app.auth.dependencies import require_admin, require_edit_context_label, require_manage_access
from app.auth.models import (
    ETIQUETAS_ROL_EN_PARTIDA,
    ROL_JUGADOR,
    ROL_NARRADOR,
    ROLES,
    ROLES_EN_PARTIDA,
    User,
)
from app.auth.passwords import hash_password, validate_password
from app import chassis, presentacion_etiquetas, sources_catalog, vault_writer
from app import service_identity
from app.authz import autoridad_workspace, existencia, juegos

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(prefix="/admin")


def _vault_no_escribible(exc: Exception) -> str:
    """Mensaje CONTROLADO y ESPECIFICO cuando el servicio no puede escribir la boveda.

    La boveda (``S9K_VAULT_ROOT``) es CONTENIDO DEL OPERADOR, fuera del state root: la aplicacion
    escribe SOLO si el sistema de ficheros ya le concede permiso; nunca hace chown/chmod, nunca
    cae a otro sitio ni copia el perfil bajo el state (H-06/H-08, fase 2b).
    """
    usuario = service_identity.service_state().SERVICE_USER
    causa = (getattr(exc, "strerror", None) or str(exc) or type(exc).__name__)
    return ("perfil-operador.json no es escribible por el usuario %s: %s. La bóveda es contenido "
            "del operador: la aplicación no cambia sus permisos ni guarda el perfil en otro sitio."
            % (usuario, causa))


def _get_db_path() -> Path:
    cfg = get_auth_settings()
    p = Path(cfg.S9K_AUTH_DB_PATH)
    service_identity.ensure_private_dir(p.parent)
    return p


def _get_csrf(request: Request, session_id: int) -> str:
    cfg = get_auth_settings()
    raw = getattr(request.state, "csrf_raw", "")
    return get_csrf_token_for_session(session_id, raw, secret=cfg.S9K_CSRF_SECRET)


def _check_csrf(request: Request, token: str, session_id: int) -> bool:
    cfg = get_auth_settings()
    raw = getattr(request.state, "csrf_raw", "")
    return validate_csrf(token, session_id, raw, secret=cfg.S9K_CSRF_SECRET)


def _normalizado_para_comparacion(texto: str) -> str:
    """R2 (revisión independiente de PR #258, segunda ronda) — la guarda D1
    comparaba `casefold()` crudo, que sólo pliega mayúsculas/minúsculas. Se
    demostró que homóglifos Unicode (fullwidth `ｊｕｅｇｏ-...`, o letras de
    otros bloques como U+217C que se VEN como una "l" ASCII) pasaban el
    filtro intactos y eran indistinguibles del identificador a la vista.
    `unicodedata.normalize("NFKC", ...)` pliega esas formas de compatibilidad
    a su equivalente canónico ANTES de comparar, en los DOS lados de la
    comparación (nunca sólo en el que viene del cliente)."""
    return unicodedata.normalize("NFKC", texto).casefold()


# ---------------------------------------------------------------------------
# GET /admin/users
# ---------------------------------------------------------------------------

@router.get("/users", response_class=HTMLResponse)
async def admin_users(
    request: Request,
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)
    db_path = _get_db_path()
    auth_db.ensure_migrated(db_path)
    with auth_db.get_conn(db_path) as conn:
        users = auth_db.list_users(conn)
    return templates.TemplateResponse(
        request,
        "auth/admin/users.html",
        {
            "users": users,
            "admin": admin,
            "csrf_token": _get_csrf(request, session.id if session else 0),
            "aviso_juego_por_defecto": _aviso_acceso_heredado(),
        },
    )


# ---------------------------------------------------------------------------
# GET /admin/users/new
# ---------------------------------------------------------------------------

@router.get("/users/new", response_class=HTMLResponse)
async def admin_users_new(
    request: Request,
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)
    return templates.TemplateResponse(
        request,
        "auth/admin/user_detail.html",
        {
            "edit_user": None,
            "roles": ROLES,
            "admin": admin,
            "csrf_token": _get_csrf(request, session.id if session else 0),
            "errors": [],
            "mode": "new",
        },
    )


# ---------------------------------------------------------------------------
# POST /admin/users/new
# ---------------------------------------------------------------------------

@router.post("/users/new")
async def admin_users_new_submit(
    request: Request,
    username: str = Form(...),
    display_name: str = Form(...),
    role: str = Form(...),
    password: str = Form(...),
    must_change_password: bool = Form(default=False),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    errors = validate_password(password, username)
    if role not in ROLES:
        errors.append(f"Rol inválido: {role}")

    if errors:
        return templates.TemplateResponse(
            request, "auth/admin/user_detail.html",
            {
                "edit_user": None, "roles": ROLES, "admin": admin,
                "csrf_token": _get_csrf(request, session.id if session else 0),
                "errors": errors, "mode": "new",
            },
            status_code=400,
        )

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        existing = auth_db.get_user_by_username(conn, username)
        if existing:
            return templates.TemplateResponse(
                request, "auth/admin/user_detail.html",
                {
                    "edit_user": None, "roles": ROLES, "admin": admin,
                    "csrf_token": _get_csrf(request, session.id if session else 0),
                    "errors": ["El nombre de usuario ya existe."], "mode": "new",
                },
                status_code=400,
            )
        pw_hash = hash_password(password)
        # M-2: con varios juegos, el acceso que ya tenian los usuarios
        # existentes se escribe ANTES del alta: el usuario nuevo solo tendra
        # los juegos que se le concedan desde su ficha.
        juegos.antes_de_crear_usuario(conn)
        new_user = auth_db.create_user(
            conn, username=username, display_name=display_name,
            password_hash=pw_hash, role=role,
            must_change_password=must_change_password,
            created_by=admin.username,
        )
        audit.log(conn, audit.USER_CREATED, "success",
                  user_id=admin.id, username_snapshot=admin.username,
                  metadata={"new_user": username, "role": role})
    return RedirectResponse(url=f"/admin/users/{new_user.id}", status_code=302)


# ---------------------------------------------------------------------------
# GET /admin/users/{id}
# ---------------------------------------------------------------------------

@router.get("/users/{user_id}", response_class=HTMLResponse)
async def admin_user_detail(
    request: Request,
    user_id: int,
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)
    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        edit_user = auth_db.get_user_by_id(conn, user_id)
        juegos_del_usuario = (
            _juegos_de_la_ficha(conn, edit_user) if edit_user is not None else []
        )
    if edit_user is None:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    return templates.TemplateResponse(
        request,
        "auth/admin/user_detail.html",
        {
            "edit_user": edit_user,
            "roles": ROLES,
            "admin": admin,
            "csrf_token": _get_csrf(request, session.id if session else 0),
            "errors": [],
            "mode": "edit",
            "juegos_del_usuario": juegos_del_usuario,
            "aviso_juego_por_defecto": _aviso_acceso_heredado(),
        },
    )


def _aviso_acceso_heredado():
    """M-2: el aviso de administración «varios juegos y acceso heredado sin escribir»."""
    try:
        with auth_db.get_conn(_get_db_path()) as conn:
            return juegos.aviso_acceso_heredado(conn)
    except Exception:  # noqa: BLE001 - no se pudo mirar: se avisa igual
        return juegos.aviso_acceso_heredado(None)


def _juegos_de_la_ficha(conn, edit_user: User) -> list[dict]:
    """M-2: los juegos del despliegue y si ESTE usuario tiene acceso, y por qué.

    La respuesta «tiene acceso» sale de la MISMA autoridad que decide qué ve
    (`authz.juegos.juegos_accesibles`); el «por qué» se dice en lenguaje de
    producto, para que el administrador no tenga que adivinar de dónde le
    viene a alguien un juego que no recuerda haber concedido.
    """
    resuelta = autoridad_workspace.resolver()
    accesibles = set(juegos.juegos_accesibles(conn, edit_user, resuelta))
    filas = {f.workspace: f for f in auth_db.list_workspace_access(conn, user_id=edit_user.id)}
    con_partida = {a.workspace for a in auth_db.list_partida_access(conn, user_id=edit_user.id)}
    salida = []
    for ws in resuelta.juegos:
        fila = filas.get(ws)
        if edit_user.is_admin():
            motivo = "Administración: ve todos los juegos."
        elif fila is not None and fila.enabled:
            motivo = "Concedido."
        elif fila is not None:
            motivo = "Retirado."
        elif ws in accesibles:
            motivo = ("Único juego de la instalación: lo tienen todos los "
                      "usuarios salvo que se les retire.")
        elif ws in con_partida:
            motivo = ("Sin acceso, aunque tiene una partida de este juego: "
                      "concédele el juego para que pueda verla.")
        else:
            motivo = "Sin acceso."
        salida.append({
            "workspace": ws,
            "acceso": ws in accesibles,
            "motivo": motivo,
            "editable": not edit_user.is_admin(),
        })
    return salida


def _exigir_alcance_del_gestor(conn, gestor: User, target_id: int, workspace: str) -> None:
    """Un gestor de accesos que NO es administrador solo actúa dentro de su alcance.

    Hoy solo el administrador gestiona accesos, pero `can_manage_access` es
    una capacidad propia (C3) y puede llegar a tenerla quien no lo es. Ese
    gestor no puede darse juegos a sí mismo, ni dar o retirar a otros un
    juego al que él no tiene acceso: si pudiera, la capacidad de conceder
    sería una forma de saltarse el aislamiento entre juegos.

    Recibe el IDENTIFICADOR del destinatario, no el usuario: la comprobación
    se hace también cuando ese usuario ya no existe (retirar la partida de
    alguien borrado sigue siendo tocar un juego, y no se salta).
    """
    if gestor.is_admin():
        return
    if target_id == gestor.id:
        raise HTTPException(
            status_code=403,
            detail="No puedes darte ni retirarte juegos o partidas a ti mismo.",
        )
    if workspace not in juegos.juegos_accesibles(conn, gestor):
        raise HTTPException(
            status_code=403,
            detail="Solo puedes gestionar el acceso a los juegos a los que tú tienes acceso.",
        )


@router.post("/users/{user_id}/juegos")
async def admin_user_juegos(
    request: Request,
    user_id: int,
    workspace: str = Form(...),
    accion: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_manage_access),
):
    """M-2: conceder o retirar un JUEGO a un usuario. Auditado.

    Retirar deja la concesión escrita como retirada (no la borra): con un solo
    juego es lo que impide que lo siga teniendo como todos, y una concesión de
    partida no se lo devuelve por la puerta de atrás. Sus partidas de ese juego
    siguen concedidas, pero dejan de verse mientras no tenga el juego.
    """
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    workspace = workspace.strip()
    if accion not in ("conceder", "retirar"):
        raise HTTPException(status_code=400, detail="Acción no reconocida.")
    if not existencia.es_juego_del_despliegue(workspace):
        raise HTTPException(status_code=400, detail="Ese juego no existe en este despliegue.")

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        target = auth_db.get_user_by_id(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        if target.is_admin():
            raise HTTPException(
                status_code=400,
                detail="Un administrador ve todos los juegos: no hay nada que conceder ni retirar.",
            )
        _exigir_alcance_del_gestor(conn, admin, target.id, workspace)
        conceder = accion == "conceder"
        auth_db.set_workspace_access(
            conn, user_id, workspace, enabled=conceder, granted_by=admin.username,
        )
        audit.log(conn,
                  audit.WORKSPACE_ACCESS_GRANTED if conceder else audit.WORKSPACE_ACCESS_REVOKED,
                  "success", user_id=admin.id, username_snapshot=admin.username,
                  metadata={"target_user": target.username, "workspace": workspace})

    return RedirectResponse(url=f"/admin/users/{user_id}", status_code=302)


# ---------------------------------------------------------------------------
# POST /admin/users/{id}
# ---------------------------------------------------------------------------

@router.post("/users/{user_id}")
async def admin_user_update(
    request: Request,
    user_id: int,
    display_name: str = Form(...),
    role: str = Form(...),
    is_active: bool = Form(default=False),
    must_change_password: bool = Form(default=False),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        target = auth_db.get_user_by_id(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")

        # No dejar el sistema sin admins activos
        if target.role == "admin" and target.is_active:
            if (role != "admin" or not is_active):
                if auth_db.count_active_admins(conn) <= 1:
                    raise HTTPException(
                        status_code=409,
                        detail="No se puede degradar/desactivar al único admin activo.",
                    )

        changes: dict = {}
        if target.display_name != display_name:
            changes["display_name"] = display_name
        if target.role != role:
            changes["role_before"] = target.role
            changes["role_after"] = role
        if target.is_active != is_active:
            changes["is_active"] = is_active

        auth_db.update_user(conn, user_id,
                            display_name=display_name,
                            role=role,
                            is_active=is_active,
                            must_change_password=must_change_password)

        event = audit.USER_UPDATED
        if "role_before" in changes:
            event = audit.ROLE_CHANGED
        if not is_active and target.is_active:
            event = audit.USER_DISABLED
            auth_db.revoke_sessions_for_user(conn, user_id)
        elif is_active and not target.is_active:
            event = audit.USER_ENABLED

        audit.log(conn, event, "success",
                  user_id=admin.id, username_snapshot=admin.username,
                  metadata={"target_user": target.username, **changes})

    return RedirectResponse(url=f"/admin/users/{user_id}", status_code=302)


# ---------------------------------------------------------------------------
# POST /admin/users/{id}/unlock
# ---------------------------------------------------------------------------

@router.post("/users/{user_id}/unlock")
async def admin_user_unlock(
    request: Request,
    user_id: int,
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        target = auth_db.get_user_by_id(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        auth_db.update_user(conn, user_id, failed_login_count=0, locked_until="")
        audit.log(conn, audit.USER_UPDATED, "success",
                  user_id=admin.id, username_snapshot=admin.username,
                  metadata={"action": "unlock", "target_user": target.username})

    return RedirectResponse(url=f"/admin/users/{user_id}", status_code=302)


# ---------------------------------------------------------------------------
# POST /admin/users/{id}/revoke-sessions
# ---------------------------------------------------------------------------

@router.post("/users/{user_id}/revoke-sessions")
async def admin_revoke_sessions(
    request: Request,
    user_id: int,
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        target = auth_db.get_user_by_id(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        count = auth_db.revoke_sessions_for_user(conn, user_id)
        audit.log(conn, audit.SESSIONS_REVOKED, "success",
                  user_id=admin.id, username_snapshot=admin.username,
                  metadata={"target_user": target.username, "sessions_revoked": count})

    return RedirectResponse(url=f"/admin/users/{user_id}", status_code=302)


# ---------------------------------------------------------------------------
# GET /admin/audit
# ---------------------------------------------------------------------------

@router.get("/audit", response_class=HTMLResponse)
async def admin_audit(
    request: Request,
    user_param: Optional[str] = None,
    event_type: Optional[str] = None,
    result: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    page = max(1, page)
    page_size = min(max(10, page_size), 200)
    offset = (page - 1) * page_size

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        events = auth_db.list_audit_events(
            conn,
            username=user_param,
            event_type=event_type,
            result=result,
            date_from=date_from,
            date_to=date_to,
            limit=page_size,
            offset=offset,
        )
        total = auth_db.count_audit_events(
            conn,
            username=user_param,
            event_type=event_type,
            result=result,
            date_from=date_from,
            date_to=date_to,
        )

    total_pages = max(1, (total + page_size - 1) // page_size)

    return templates.TemplateResponse(
        request,
        "auth/admin/audit.html",
        {
            "events": events,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "filters": {
                "user": user_param,
                "event_type": event_type,
                "result": result,
                "date_from": date_from,
                "date_to": date_to,
            },
            "event_types": audit.ALL_EVENT_TYPES,
            "admin": admin,
            "csrf_token": _get_csrf(request, session.id if session else 0),
        },
    )


# ---------------------------------------------------------------------------
# M5a — gestión de asignaciones usuario <-> partida (docs/v3/49 §2.6)
# ---------------------------------------------------------------------------

@router.get("/partidas", response_class=HTMLResponse)
async def admin_partidas(
    request: Request,
    # CORTE 6B-2(b): qué partida enseñar en el editor de nombre. Es un
    # `<select>` con GET (recarga de página, sin CSRF -- no muta nada), NUNCA
    # texto libre: la validación real contra `partidas_descubiertas_en_boveda`
    # ocurre abajo, igual que la del propio `<select>` de "Conceder acceso".
    editar_partida: Optional[str] = None,
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)
    db_path = _get_db_path()
    auth_db.ensure_migrated(db_path)
    # M-4: la pantalla de partidas trabaja con el JUEGO ACTIVO del
    # administrador (el que elige en el selector de juego de la barra), no con
    # «el» workspace del despliegue, que con varios juegos ya no existe. Con un
    # solo juego es el mismo valor que antes.
    ws = juegos.juego_activo_de_la_peticion(request)
    varios_juegos = len(juegos.juegos_de_la_peticion(request)) > 1
    # CORTE F-2: la divergencia entre las DOS autoridades efectivas se detecta
    # AQUI, al pintar, y no solo en el preflight de despliegue —que un arranque
    # cualquiera no ejecuta—. Sin esto el operador ve un campo de solo lectura
    # con un workspace, teclea el otro y recibe un 400 sin ninguna explicacion.
    # RONDA 2 · D1: el aviso lo monta el PRODUCTOR UNICO, no esta pantalla.
    # Armarlo aqui fue lo que dejo `/v3/review` y el panel de operaciones mudos.
    aviso = autoridad_workspace.aviso_para_pantalla()
    with auth_db.get_conn(db_path) as conn:
        users = auth_db.list_users(conn)
        access = auth_db.list_partida_access(conn)
        # R-2 sobre M-1: asignaciones cuya persona NO tiene hoy el juego (se le
        # retiró después de concederle la partida). Solo en esas filas es
        # verdad que cambiar el rol no le devuelve el juego: conceder SÍ lo da
        # cuando no hay fila de ese juego (`admin_partidas_grant`).
        por_id = {u.id: u for u in users}
        accesibles_de: dict = {}
        sin_su_juego = set()
        for a in access:
            u = por_id.get(a.user_id)
            if u is None:
                continue
            if u.id not in accesibles_de:
                accesibles_de[u.id] = set(juegos.juegos_accesibles(conn, u))
            if a.workspace not in accesibles_de[u.id]:
                sin_su_juego.add(a.id)

    # CORTE 6A: la pantalla deja de pedir identificadores de memoria y deja de
    # fingir un censo con lo que ya se concedio (eso era la circularidad: para
    # conceder la PRIMERA partida habia que teclearla, porque la unica lista
    # era un eco de concesiones previas). Ahora se enumera la BOVEDA REAL --
    # `sources_catalog.partidas_descubiertas_en_boveda`, que recorre el arbol
    # con `vault_scope.clasificar`, la misma autoridad que ya media el corte
    # anterior -- y esa enumeracion es la unica fuente de opciones.
    #
    # Tres estados posibles, y la pantalla los distingue en vez de aplanarlos
    # a "no hay nada". RONDA 2 DE REVISION: `catalogo_disponible=False` cubre
    # AHORA dos causas reales y distintas, no una:
    #   1a. Montaje/lectura de una boveda DECLARADA que falla (ausente, rota).
    #   1b. Ninguna boveda declarada (`S9K_VAULT_ROOT` sin fijar): el catalogo
    #       cae en modo plano, que por contrato NUNCA declara partida
    #       (`AMBITO_PLANO`, ver `sources_catalog.py`). Antes de este ajuste
    #       `partidas_descubiertas_en_boveda` degradaba este caso a `[]`, y la
    #       pantalla decia "la boveda no tiene ninguna partida todavia" --
    #       FALSO: no hay boveda que preguntar, no es que este vacia.
    #   2. catalogo_disponible=True, partidas_descubribles=[] -> se pregunto a
    #      una boveda REAL y no tiene NINGUNA partida clasificable en este
    #      workspace todavia. Estado cero autentico, distinto del anterior.
    #   3. catalogo_disponible=True, partidas_descubribles=[...] -> hay
    #      opciones reales que seleccionar.
    catalogo_disponible = True
    catalogo_detalle: Optional[str] = None
    try:
        partidas_descubribles = sources_catalog.partidas_descubiertas_en_boveda(ws)
    except sources_catalog.CatalogoNoDisponible as exc:
        catalogo_disponible = False
        catalogo_detalle = str(exc)
        partidas_descubribles = []

    # H3/H4 de la ronda 2: el "camino web" que se ofrece en los dos estados
    # cero SOLO es un enlace de verdad si el hueco B (`/panel/operations`,
    # alta de fuentes) esta encendido. De fabrica esta apagado
    # (`S9K_PANEL_B_ENABLED=false`), y ofrecer el enlace igual seria un enlace
    # muerto (404) -- exactamente el patron que S1 ya cerro para el panel de
    # resultado. Se mide aqui con la MISMA autoridad que decide si el hueco se
    # sirve (`chassis.slot_enabled`), no con un enlace incondicional.
    _slot_b = next(s for s in chassis.FEATURE_SLOTS if s.key == "B")
    panel_operations_disponible = chassis.slot_enabled(_slot_b)

    # CORTE 6B-2 — estado del label editable del workspace canónico (C1: los
    # TRES estados, nunca aplanados). Sin carpeta de bóveda resoluble para
    # `ws` no hay nada que editar: se pinta como "sin bóveda", no como error.
    label_estado = None
    label_causa = None
    label_actual = ws
    # D1 (revisión independiente de PR #258, RANGO 2 bloqueante): el VALOR
    # que se ofrece en el <input> del formulario JAMÁS es el identificador
    # del workspace -- eso es lo que permitía que un POST sin tocar nada
    # escribiera el identificador como nombre humano. Vacío cuando no hay
    # label declarado; el identificador se ofrece como PLACEHOLDER en la
    # plantilla (presentación pura, nunca valor por defecto de escritura).
    # `label_actual` (con el `or ws`) sigue siendo sólo para TEXTO
    # informativo, nunca para el `value` del formulario.
    label_valor_formulario = ""
    label_fingerprint = None
    puede_editar_label = admin.can_edit_context_label()
    if ws:
        carpeta = presentacion_etiquetas.carpeta_de_juego_de_workspace(ws)
        if carpeta is not None:
            lectura = vault_writer.leer_estado_perfil(carpeta / sources_catalog.NOMBRE_PERFIL)
            label_estado = lectura.estado.value
            label_causa = lectura.causa
            label_actual = lectura.label_actual or ws
            label_valor_formulario = lectura.label_actual
            if lectura.huella is not None:
                label_fingerprint = lectura.huella.a_texto()

    # CORTE 6B-2(b) — estado del label editable de UNA partida concreta (C1:
    # los mismos tres estados que el workspace, más el caso degenerado
    # "manifiesto ausente" que `leer_estado_manifiesto_partida` colapsa a
    # CONFORME con label vacío). `editar_partida` SOLO se acepta si está en
    # la enumeración REAL de la bóveda -- la misma guarda que ya protege
    # `/admin/partidas/grant` -- para que la URL no pueda apuntar el editor
    # a una carpeta que la bóveda no reconoce como partida.
    partida_editada = None
    partida_label_estado = None
    partida_label_causa = None
    partida_label_actual = None
    partida_label_valor_formulario = ""
    partida_label_fingerprint = None
    if editar_partida and editar_partida in partidas_descubribles and ws:
        carpeta_juego = presentacion_etiquetas.carpeta_de_juego_de_workspace(ws)
        if carpeta_juego is not None:
            partida_editada = editar_partida
            ruta_manifiesto = (
                carpeta_juego / "partidas" / editar_partida / sources_catalog.NOMBRE_MANIFIESTO_PARTIDA
            )
            lectura_p = vault_writer.leer_estado_manifiesto_partida(ruta_manifiesto)
            partida_label_estado = lectura_p.estado.value
            partida_label_causa = lectura_p.causa
            partida_label_actual = lectura_p.label_actual or editar_partida
            partida_label_valor_formulario = lectura_p.label_actual
            if lectura_p.huella is not None:
                partida_label_fingerprint = lectura_p.huella.a_texto()

    return templates.TemplateResponse(
        request,
        "auth/admin/partidas.html",
        {
            "users": users,
            "access": access,
            "workspace_canonico": ws,
            "varios_juegos": varios_juegos,
            "sin_su_juego": sin_su_juego,
            "autoridad_workspace": aviso,
            "aviso_juego_por_defecto": _aviso_acceso_heredado(),
            "catalogo_disponible": catalogo_disponible,
            "catalogo_detalle": catalogo_detalle,
            "partidas_descubribles": partidas_descubribles,
            "panel_operations_disponible": panel_operations_disponible,
            "admin": admin,
            "csrf_token": _get_csrf(request, session.id if session else 0),
            "errors": [],
            "label_estado": label_estado,
            "label_causa": label_causa,
            "label_actual": label_actual,
            "label_valor_formulario": label_valor_formulario,
            "label_fingerprint": label_fingerprint,
            "puede_editar_label": puede_editar_label,
            "partida_editada": partida_editada,
            "partida_label_estado": partida_label_estado,
            "partida_label_causa": partida_label_causa,
            "partida_label_actual": partida_label_actual,
            "partida_label_valor_formulario": partida_label_valor_formulario,
            "partida_label_fingerprint": partida_label_fingerprint,
            # R-2: roles en la partida con su etiqueta de producto.
            "roles_en_partida": ROLES_EN_PARTIDA,
            "etiquetas_rol_en_partida": ETIQUETAS_ROL_EN_PARTIDA,
        },
    )


@router.post("/partidas/grant")
async def admin_partidas_grant(
    request: Request,
    user_id: int = Form(...),
    workspace: str = Form(...),
    partida_id: str = Form(...),
    csrf_token: str = Form(...),
    # Progresion de campana de ESTA concesion (T2). Vacio = 0 (nada revelado):
    # NO "sin tope". Lo que el operador deja en blanco es la opcion mas
    # restrictiva, no la mas abierta (7a ronda, H6-10: el formulario decia
    # "vacio = sin tope" mientras el backend ya hacia vacio => 0).
    max_visible_session: str = Form(""),
    character_id: str = Form(""),
    # R-2: rol de esa persona EN ESTA partida. Vacio o ausente = «mantener el
    # rol actual»: jugador si la concesion es nueva (un POST antiguo sin el
    # campo no puede dar el rol que mas ve), y el que ya tenia si existe (volver
    # a conceder para cambiar el tope no baja en silencio a un narrador).
    rol: str = Form(""),
    admin: User = Depends(require_manage_access),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    workspace = workspace.strip()
    partida_id = partida_id.strip()
    if not workspace or not partida_id:
        raise HTTPException(status_code=400, detail="workspace y partida_id son obligatorios")
    # Solo el valor VACIO significa «mantener»; cualquier otra cosa (espacios
    # incluidos) tiene que ser un rol valido.
    rol = rol or ""
    if rol:
        rol = rol.strip()
        if rol not in ROLES_EN_PARTIDA:
            raise HTTPException(status_code=400, detail=_ROL_NO_VALIDO)

    # CORTE 1 — PRIMER consumidor de la unidad de control. Conceder era el acto
    # que CREABA existencia: este campo era texto libre y nadie lo miraba, de
    # modo que `workspace=juego:inventado-no-existe` devolvia 302 y una fila
    # viva en «Asignaciones existentes», con fecha y boton de revocar. Y esa
    # fila, a traves de `partida_exists`, teñia de existente su `partida_id` en
    # el workspace REAL. El formulario ya no pide el ambito, pero la guarda vive
    # AQUI: un POST directo sin pasar por la pantalla se rechaza igual.
    # M-1: «el workspace del despliegue» pasa a ser «uno de sus juegos».
    if not existencia.es_juego_del_despliegue(workspace):
        # CORTE F-2 — LA CAUSA, NO SOLO EL PORTAZO. Con los valores de fabrica
        # este 400 lo recibia precisamente quien teclea el workspace DONDE ESTA
        # EL CONOCIMIENTO, porque el perfil de la boveda y el entorno declaran
        # cosas distintas. El rechazo sigue siendo el mismo (fail-closed, y la
        # unidad de control del Corte 1 no se toca): lo que cambia es que ahora
        # dice POR QUE, con un CODIGO traducible.
        #
        # NO SE FABRICA CAUSALIDAD: solo se nombra la divergencia cuando el
        # workspace rechazado es EXACTAMENTE el que declara el perfil. En
        # cualquier otro caso —un nombre inventado, una errata— este codigo no
        # sabe por que se tecleo eso y no lo inventa.
        resuelta = autoridad_workspace.resolver()
        detalle = (
            "Ese juego no existe en este despliegue. Las concesiones solo "
            "pueden crearse en uno de los juegos dados de alta en la bóveda."
        )
        if resuelta.diverge and workspace == resuelta.declarado_por_perfil:
            detalle = f"{detalle} {resuelta.diagnostico()}"
        raise HTTPException(status_code=400, detail=detalle)

    # CORTE 6A — SEGUNDO consumidor de la unidad de control, y el que cierra
    # el punto 6 del corte: manipular el POST no permite inventar contexto.
    # El formulario ya no ofrece texto libre para `partida_id` (es un
    # `<select>` pintado con `partidas_descubiertas_en_boveda`), pero esa
    # guarda vive en el CLIENTE y un POST directo la salta con curl. La
    # autoridad real es la MISMA enumeracion que pinta la pantalla, vuelta a
    # calcular aqui: un `partida_id` que la boveda no clasifica en este
    # workspace se rechaza, exista o no ya una concesion con ese nombre.
    try:
        descubribles = sources_catalog.partidas_descubiertas_en_boveda(workspace)
    except sources_catalog.CatalogoNoDisponible:
        # Sin catalogo consultable no hay enumeracion contra la que validar:
        # fail-closed, igual que el resto de `authz.existencia`.
        raise HTTPException(
            status_code=400,
            detail=(
                "No se puede consultar la boveda ahora mismo: no hay "
                "enumeracion de partidas contra la que validar esta concesion."
            ),
        )
    if partida_id not in descubribles:
        # CORTE 6B-1 (ronda 2) — esta es la RAMA DE ERROR de una pantalla cuyas
        # celdas ya pintan nombres humanos. Dejarla con el identificador crudo
        # era una superficie de operador sin cubrir, no una decision: se cubre
        # por el MISMO resolvedor, con el MISMO ambito de peticion que las
        # celdas. `partida_id` se cita TAL CUAL a proposito: es lo que la
        # persona acaba de teclear/enviar y no existe, asi que no hay nombre
        # que resolver — y ponerle uno seria inventarlo.
        raise HTTPException(
            status_code=400,
            detail=(
                f"«{partida_id}» no es una partida que la boveda conozca en "
                f"«{presentacion_etiquetas.resolvedor_de_peticion(request).workspace(workspace)}». "
                "Solo se puede conceder acceso a partidas que "
                "existen realmente en el arbol de la boveda."
            ),
        )

    tope = (max_visible_session or "").strip()
    if tope:
        if not tope.isdigit():
            raise HTTPException(
                status_code=400,
                detail="max_visible_session debe ser un entero no negativo",
            )
        tope = int(tope)
    else:
        # Se escribe 0 EXPLICITO en vez de NULL. Un NULL en la tabla es
        # indistinguible de una fila migrada, y esa ambiguedad es justo la que
        # hubo que cerrar en `partida_progress`. El panel declara el estado
        # completo de la concesion: lo que no se teclea es 0, y se ve como 0.
        tope = 0
    personaje = (character_id or "").strip() or None

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        target = auth_db.get_user_by_id(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        _exigir_alcance_del_gestor(conn, admin, target.id, workspace)
        # M-2: conceder una partida exige tener concedido su JUEGO, o lo
        # concede de forma explicita y auditada. Si el administrador RETIRO el
        # juego a este usuario, una concesion de partida no se lo devuelve por
        # la puerta de atras: primero hay que volver a darle el juego.
        del_juego = {
            f.workspace: f for f in auth_db.list_workspace_access(conn, user_id=user_id)
        }.get(workspace)
        if del_juego is not None and not del_juego.enabled:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{target.username} no tiene acceso al juego "
                    f"«{presentacion_etiquetas.resolvedor_de_peticion(request).workspace(workspace)}»: "
                    "se le retiró. Vuelve a darle acceso al juego desde su ficha "
                    "de usuario antes de concederle una partida."
                ),
            )
        if del_juego is None:
            auth_db.set_workspace_access(
                conn, user_id, workspace, enabled=True, granted_by=admin.username,
            )
            audit.log(conn, audit.WORKSPACE_ACCESS_GRANTED, "success",
                      user_id=admin.id, username_snapshot=admin.username,
                      metadata={"target_user": target.username, "workspace": workspace,
                                "motivo": "concesion de partida",
                                "partida_id": partida_id})
        previa = _concesion(conn, user_id, workspace, partida_id)
        if not rol:
            # «Mantener el rol actual»: el de la concesion vigente, o jugador.
            rol = previa.role if previa is not None else ROL_JUGADOR
        auth_db.grant_partida_access(
            conn, user_id, workspace, partida_id, granted_by=admin.username,
            max_visible_session=tope, character_id=personaje, role=rol,
        )
        audit.log(conn, audit.PARTIDA_ACCESS_GRANTED, "success",
                  user_id=admin.id, username_snapshot=admin.username,
                  metadata={"target_user": target.username, "workspace": workspace,
                            "partida_id": partida_id, "max_visible_session": tope,
                            "character_id": personaje, "rol": rol})
        # R-2: el cambio de rol se audita como hecho PROPIO, con antes y
        # despues. Una concesion nueva como jugador no cambia ningun permiso
        # mas alla del acceso, que ya registra el evento de arriba.
        anterior = previa.role if previa is not None else None
        if anterior != rol and not (anterior is None and rol == ROL_JUGADOR):
            _auditar_cambio_de_rol(conn, admin, target.username, workspace,
                                   partida_id, anterior, rol)

    return RedirectResponse(url="/admin/partidas", status_code=302)


#: Texto de producto para un rol que no existe (H-30: etiquetas en español).
_ROL_NO_VALIDO = "El rol en la partida tiene que ser Jugador o Narrador."


def _concesion(conn, user_id: int, workspace: str, partida_id: str):
    """La concesion vigente de esa terna, o None."""
    for a in auth_db.list_partida_access(conn, user_id=user_id, workspace=workspace):
        if a.partida_id == partida_id:
            return a
    return None


def _auditar_cambio_de_rol(conn, admin: User, objetivo, workspace: str,
                           partida_id: str, antes: Optional[str],
                           despues: Optional[str]) -> None:
    """Evento `WORKSPACE_PERMISSION_CHANGED` (USR §8): quien, a quien, donde,
    rol anterior y rol nuevo. ``None`` = sin concesion en esa partida."""
    audit.log(conn, audit.WORKSPACE_PERMISSION_CHANGED, "success",
              user_id=admin.id, username_snapshot=admin.username,
              metadata={"target_user": objetivo, "workspace": workspace,
                        "partida_id": partida_id,
                        "rol_anterior": antes, "rol_nuevo": despues})


@router.post("/partidas/{access_id}/rol")
async def admin_partidas_rol(
    request: Request,
    access_id: int,
    # Sin el campo no es un 422 de validacion: es un 400 con el texto de
    # producto, como un rol inventado.
    rol: str = Form(""),
    csrf_token: str = Form(...),
    # Igual que `grant` y `revoke` (M-1): la capacidad de gestionar accesos, y
    # dentro de la peticion `_exigir_alcance_del_gestor`, que limita a un
    # gestor que no es administrador a sus juegos y le impide tocarse a si
    # mismo. Nombrar narrador abre la capa del narrador y los secretos de una
    # partida: es tocar el acceso a ese juego.
    admin: User = Depends(require_manage_access),
):
    """R-2: cambiar SOLO el rol de una concesion existente (jugador/narrador).

    No toca el tope ni el personaje. El rol se relee en cada peticion, asi que
    el cambio surte efecto en la siguiente peticion de esa persona. Tampoco da
    ni quita el acceso al JUEGO (M-2): eso se gestiona en la ficha del usuario.
    """
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    rol = (rol or "").strip()
    if rol not in ROLES_EN_PARTIDA:
        raise HTTPException(status_code=400, detail=_ROL_NO_VALIDO)

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        entry = auth_db.get_partida_access_by_id(conn, access_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Asignación no encontrada")
        # M-2: un gestor que no es administrador no toca roles en juegos fuera
        # de su alcance (ni el suyo propio). Con argumentos por nombre: el
        # calibrador de M-1 ancla en la llamada posicional de `revoke`.
        _exigir_alcance_del_gestor(conn, admin, target_id=entry.user_id,
                                   workspace=entry.workspace)
        # M-1 / N-4: solo se nombra narrador en un juego que este despliegue
        # sirve. Un juego dado de baja, o declarado por dos carpetas (N-4),
        # falla cerrado: no se amplian permisos sobre un ambito sin autoridad.
        # Bajar a jugador si se permite: solo quita.
        if rol == ROL_NARRADOR and not existencia.es_juego_del_despliegue(entry.workspace):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Ese juego no está disponible en este despliegue: no se "
                    "puede cambiar el rol de una asignación suya."
                ),
            )
        if entry.role != rol:
            target = auth_db.get_user_by_id(conn, entry.user_id)
            auth_db.set_partida_role(conn, access_id, rol)
            _auditar_cambio_de_rol(
                conn, admin, target.username if target else entry.user_id,
                entry.workspace, entry.partida_id, entry.role, rol)

    return RedirectResponse(url="/admin/partidas", status_code=302)


@router.post("/partidas/{access_id}/revoke")
async def admin_partidas_revoke(
    request: Request,
    access_id: int,
    csrf_token: str = Form(...),
    admin: User = Depends(require_manage_access),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        entry = auth_db.get_partida_access_by_id(conn, access_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Asignación no encontrada")
        target = auth_db.get_user_by_id(conn, entry.user_id)
        # M-2: un gestor que no es administrador no toca partidas de juegos
        # fuera de su alcance (ni las suyas propias), exista o no todavía el
        # usuario al que se concedieron.
        _exigir_alcance_del_gestor(conn, admin, entry.user_id, entry.workspace)
        auth_db.revoke_partida_access(conn, access_id)
        objetivo = target.username if target else entry.user_id
        audit.log(conn, audit.PARTIDA_ACCESS_REVOKED, "success",
                  user_id=admin.id, username_snapshot=admin.username,
                  metadata={
                      "target_user": objetivo,
                      "workspace": entry.workspace,
                      "partida_id": entry.partida_id,
                      "rol": entry.role,
                  })
        # R-2: revocar la concesion de un narrador le retira el rol; eso
        # tambien es un cambio de permisos y queda con su propio evento.
        if entry.role == ROL_NARRADOR:
            _auditar_cambio_de_rol(conn, admin, objetivo, entry.workspace,
                                   entry.partida_id, entry.role, None)

    return RedirectResponse(url="/admin/partidas", status_code=302)


# ---------------------------------------------------------------------------
# POST /admin/partidas/label — CORTE 6B-2(a): editar el nombre humano del
# workspace canónico. NO crea partidas, NO toca `partida_access`, NO
# normaliza el perfil: sólo muta `metadata.label` si el perfil ya es
# CONFORME (C1).
# ---------------------------------------------------------------------------

@router.post("/partidas/label")
async def admin_partidas_label(
    request: Request,
    workspace: str = Form(...),
    # D2 (revisión independiente de PR #258): `Form("")`, no `Form(...)`.
    # Con `Form(...)`, un campo vacío ("label=" en un POST real de
    # formulario) no llega como cadena vacía: el parser de Starlette lo
    # trata como AUSENTE y FastAPI responde 422 antes de que este código se
    # ejecute. Un label vacío es una entrada VÁLIDA (la señal de borrado),
    # no un campo faltante.
    label: str = Form(""),
    fingerprint: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_edit_context_label),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    workspace = workspace.strip()
    label = label.strip()
    if not workspace:
        raise HTTPException(status_code=400, detail="workspace es obligatorio")
    # D2 (revisión independiente de PR #258, rango 3): `label` vacío (o sólo
    # espacios, ya recortado arriba) YA NO es un error -- es la señal de
    # borrado. Se delega en `vault_writer.escribir_label_workspace`, que es
    # la única autoridad que toca el fichero.

    # MISMA guarda que `/admin/partidas/grant` (Corte F-2/6A): sólo se edita
    # el workspace EFECTIVO de este despliegue, nunca uno inventado por el
    # cliente.
    if not existencia.es_juego_del_despliegue(workspace):
        raise HTTPException(
            status_code=400,
            detail="Ese juego no existe en este despliegue.",
        )

    carpeta = presentacion_etiquetas.carpeta_de_juego_de_workspace(workspace)
    if carpeta is None:
        raise HTTPException(
            status_code=404,
            detail="No se encontró la bóveda de ese workspace: no hay nada que editar.",
        )

    # D1 (revisión independiente de PR #258, RANGO 2 bloqueante): el nombre
    # humano NUNCA puede escribirse igual al identificador canónico del
    # workspace -- eso es derivar el nombre humano del identificador, que
    # está PROHIBIDO por decisión del operador. Comparación normalizada NFKC
    # + insensible a mayúsculas (R2: `casefold()` crudo no basta, un
    # homóglifo Unicode lo sortea) en los DOS lados. Sólo se compara cuando
    # hay label (vacío ya se resolvió arriba como borrado, no como esto).
    if label and _normalizado_para_comparacion(label) == _normalizado_para_comparacion(workspace):
        raise HTTPException(
            status_code=400,
            detail="El nombre humano no puede ser igual al identificador del workspace.",
        )

    try:
        huella_cliente = vault_writer.Huella.desde_texto(fingerprint)
    except ValueError:
        raise HTTPException(status_code=400, detail="El fingerprint recibido no es válido.")

    label_antes = None
    try:
        label_antes = vault_writer.leer_estado_perfil(
            carpeta / sources_catalog.NOMBRE_PERFIL
        ).label_actual
        vault_writer.escribir_label_workspace(carpeta, label, huella_cliente)
    except vault_writer.EntradaInvalidaError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except vault_writer.ConflictoEscrituraError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except vault_writer.DestinoNoSeguroError as exc:
        raise HTTPException(status_code=409, detail=_vault_no_escribible(exc))
    except vault_writer.RutaNoSeguraError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except OSError as exc:
        # H-06/H-08 (TD-H06-02): la boveda es del operador, FUERA del state root; el usuario de
        # servicio puede no poder escribirla. Error CONTROLADO y NOMBRADO, no un 500.
        raise HTTPException(status_code=409, detail=_vault_no_escribible(exc))
    except vault_writer.EscrituraRechazadaError as exc:
        if exc.estado == vault_writer.EstadoPerfil.LEGIBLE_NO_CONFORME:
            detalle = f"legible pero NO editable: {exc.causa}"
        else:
            detalle = f"perfil inválido: {exc.causa}"
        raise HTTPException(status_code=422, detail=detalle)

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        audit.log(
            conn, audit.CONTEXT_LABEL_UPDATED, "success",
            user_id=admin.id, username_snapshot=admin.username,
            metadata={
                "workspace": workspace,
                "label_before": label_antes,
                "label_after": label,
            },
        )

    return RedirectResponse(url="/admin/partidas", status_code=302)


# ---------------------------------------------------------------------------
# POST /admin/partidas/label-partida — CORTE 6B-2(b): editar el nombre humano
# de UNA PARTIDA. Contrato: `app.partida_manifest_contract.ManifiestoPartida`.
# Escritor: `vault_writer.escribir_label_partida`. NO crea partidas (la
# identidad sigue siendo la carpeta descubierta por
# `partidas_descubiertas_en_boveda`, nunca este fichero), NO toca
# `partida_access`.
# ---------------------------------------------------------------------------

@router.post("/partidas/label-partida")
async def admin_partidas_label_partida(
    request: Request,
    workspace: str = Form(...),
    partida_id: str = Form(...),
    # D2 igual que el workspace: `Form("")`, no `Form(...)` -- un campo vacío
    # de un formulario real llega como cadena vacía, no como ausente.
    label: str = Form(""),
    fingerprint: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_edit_context_label),
):
    if isinstance(admin, RedirectResponse):
        return admin
    session = getattr(request.state, "session", None)

    if not _check_csrf(request, csrf_token, session.id if session else 0):
        raise HTTPException(status_code=403, detail="CSRF inválido")

    workspace = workspace.strip()
    partida_id = partida_id.strip()
    label = label.strip()
    if not workspace or not partida_id:
        raise HTTPException(status_code=400, detail="workspace y partida_id son obligatorios")

    # MISMA guarda que `/admin/partidas/grant` y `/admin/partidas/label`: solo
    # el workspace EFECTIVO de este despliegue.
    if not existencia.es_juego_del_despliegue(workspace):
        raise HTTPException(
            status_code=400,
            detail="Ese juego no existe en este despliegue.",
        )

    # MISMA guarda que el `<select>` de "Conceder acceso" (Corte 6A): sólo se
    # puede nombrar una partida que la bóveda REAL clasifica en este
    # workspace ahora mismo -- nunca un `partida_id` inventado por el
    # cliente. Esto también es lo que impide "nombrar" algo que ni siquiera
    # existe: nombrar no crea la partida, y aquí se ve que no puede.
    try:
        descubribles = sources_catalog.partidas_descubiertas_en_boveda(workspace)
    except sources_catalog.CatalogoNoDisponible:
        raise HTTPException(
            status_code=400,
            detail=(
                "No se puede consultar la bóveda ahora mismo: no hay "
                "enumeración de partidas contra la que validar este nombre."
            ),
        )
    if partida_id not in descubribles:
        raise HTTPException(
            status_code=400,
            detail=(
                f"«{partida_id}» no es una partida que la bóveda conozca en "
                f"«{presentacion_etiquetas.resolvedor_de_peticion(request).workspace(workspace)}». "
                "Solo se puede nombrar una partida que existe realmente en "
                "el árbol de la bóveda."
            ),
        )

    # MISMO D1 que el workspace: el nombre humano no puede ser igual al
    # identificador de la partida (NFKC + casefold en los dos lados).
    if label and _normalizado_para_comparacion(label) == _normalizado_para_comparacion(partida_id):
        raise HTTPException(
            status_code=400,
            detail="El nombre humano no puede ser igual al identificador de la partida.",
        )

    carpeta_juego = presentacion_etiquetas.carpeta_de_juego_de_workspace(workspace)
    if carpeta_juego is None:
        raise HTTPException(
            status_code=404,
            detail="No se encontró la bóveda de ese workspace: no hay nada que editar.",
        )
    carpeta_partida = carpeta_juego / "partidas" / partida_id

    try:
        huella_cliente = vault_writer.Huella.desde_texto(fingerprint)
    except ValueError:
        raise HTTPException(status_code=400, detail="El fingerprint recibido no es válido.")

    label_antes = None
    try:
        label_antes = vault_writer.leer_estado_manifiesto_partida(
            carpeta_partida / sources_catalog.NOMBRE_MANIFIESTO_PARTIDA
        ).label_actual
        vault_writer.escribir_label_partida(carpeta_partida, label, huella_cliente)
    except vault_writer.EntradaInvalidaError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except vault_writer.ConflictoEscrituraError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except vault_writer.DestinoNoSeguroError as exc:
        raise HTTPException(status_code=409, detail=_vault_no_escribible(exc))
    except vault_writer.RutaNoSeguraError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except OSError as exc:
        # H-06/H-08 (TD-H06-02): la boveda es del operador, FUERA del state root; el usuario de
        # servicio puede no poder escribirla. Error CONTROLADO y NOMBRADO, no un 500.
        raise HTTPException(status_code=409, detail=_vault_no_escribible(exc))
    except vault_writer.EscrituraRechazadaError as exc:
        if exc.estado == vault_writer.EstadoPerfil.LEGIBLE_NO_CONFORME:
            detalle = f"legible pero NO editable: {exc.causa}"
        else:
            detalle = f"manifiesto inválido: {exc.causa}"
        raise HTTPException(status_code=422, detail=detalle)

    db_path = _get_db_path()
    with auth_db.get_conn(db_path) as conn:
        audit.log(
            conn, audit.CONTEXT_LABEL_UPDATED, "success",
            user_id=admin.id, username_snapshot=admin.username,
            metadata={
                "scope": "partida",
                "workspace": workspace,
                "partida_id": partida_id,
                "label_before": label_antes,
                "label_after": label,
            },
        )

    return RedirectResponse(
        url=f"/admin/partidas?editar_partida={quote(partida_id, safe='')}", status_code=302
    )
