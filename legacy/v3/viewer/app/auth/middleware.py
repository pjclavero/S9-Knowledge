"""Middleware de autenticación: inyecta user, session y csrf_raw en request.state."""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from pathlib import Path
from typing import Optional

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, RedirectResponse, Response

from app.auth import db as auth_db
from app.auth.config import get_auth_settings
from app.auth.csrf import get_csrf_token_for_session
from app.auth.sessions import get_valid_session
from app.authz import existencia, juegos

log = logging.getLogger("s9k.auth.middleware")

_CSRF_COOKIE = "_s9k_csrf"

# Rutas permitidas mientras must_change_password=true. Todo lo demas queda
# cerrado hasta que el usuario fije su contrasena definitiva.
#
# Vive en el middleware, no en cada guarda de ruta: una obligacion que hay que
# recordar aplicar en cada endpoint nuevo acaba olvidandose. Antes la marca solo
# dirigia la redireccion posterior al login, asi que bastaba teclear /entities
# para saltarsela.
CHANGE_PASSWORD_PATH = "/account/change-password"
_MUST_CHANGE_ALLOWED_EXACT = frozenset({
    CHANGE_PASSWORD_PATH,
    "/logout",
    "/login",          # permitido para no encerrar al usuario en un bucle
    "/favicon.ico",
})
_MUST_CHANGE_ALLOWED_PREFIXES = ("/static/",)


def _must_change_allows(path: str) -> bool:
    return (path in _MUST_CHANGE_ALLOWED_EXACT
            or path.startswith(_MUST_CHANGE_ALLOWED_PREFIXES))


def _es_estatico_publico(path: str, status_code: int) -> bool:
    """Único contenido que puede cachearse: un estático público que SE SIRVIÓ.

    Un 404 bajo `/static/` no es un fichero estático sino una página de error
    (con barra, usuario y token CSRF si hay sesión): no se exime.
    """
    return ((path.startswith("/static/") or path == "/favicon.ico")
            and status_code in (200, 206, 304))


def _get_real_ip(request: Request) -> Optional[str]:
    cfg = get_auth_settings()
    if cfg.S9K_AUTH_TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _must_change_password_response(request: Request) -> Optional[Response]:
    """Corta la peticion si el usuario aun no ha fijado su contrasena.

    Devuelve None si la ruta esta permitida. Las APIs reciben 403 JSON en vez de
    una redireccion: un cliente que espera JSON no sabe seguir un 302 a HTML.
    """
    path = request.url.path
    if _must_change_allows(path):
        return None
    if path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
        return JSONResponse(
            status_code=403,
            content={"detail": "Debes cambiar tu contraseña antes de continuar.",
                     "change_password_url": CHANGE_PASSWORD_PATH},
        )
    return RedirectResponse(url=CHANGE_PASSWORD_PATH, status_code=302)


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Para cada petición:
    - Lee la cookie de sesión.
    - Valida el token y carga usuario.
    - Inyecta en request.state: user, session, csrf_raw (o None/vacío si no autenticado).
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        cfg = get_auth_settings()
        request.state.user = None
        request.state.session = None
        request.state.csrf_raw = ""
        request.state.csrf_token = ""
        # M5a: partida activa de la sesión + partidas asignadas al usuario
        # (para pintar el selector en la nav sin que cada ruta tenga que
        # acordarse de pasarlo explícitamente al contexto de plantilla).
        request.state.active_partida = None
        request.state.user_partidas = []
        # M-3: juegos a los que tiene acceso el usuario y su juego activo (para
        # pintar el selector de juego en la barra, igual que el de partida).
        request.state.user_juegos = []
        request.state.juego_activo = None

        if cfg.S9K_AUTH_ENABLED:
            token = request.cookies.get(cfg.S9K_SESSION_COOKIE_NAME)
            if token:
                db_path = Path(cfg.S9K_AUTH_DB_PATH)
                try:
                    # Fail-closed sin recrear: sqlite3.connect crearía una base
                    # vacía si la DB desapareció con el proceso vivo.
                    if not db_path.exists():
                        raise FileNotFoundError("auth DB ausente en tiempo de petición")
                    auth_db.ensure_migrated(db_path)
                    with auth_db.get_conn(db_path) as conn:
                        result = get_valid_session(conn, token)
                        if result is not None:
                            session, user = result
                            request.state.user = user
                            request.state.session = session
                            request.state.active_partida = session.active_partida
                            # M-3: el juego activo y los juegos accesibles, de
                            # la UNICA autoridad (`authz.juegos`), una vez por
                            # peticion; el contexto de visibilidad reutiliza
                            # este mismo calculo.
                            user_juegos, juego_activo = juegos.calcular(conn, user, session)
                            juegos.memorizar(request, user_juegos, juego_activo)
                            request.state.user_juegos = user_juegos
                            request.state.juego_activo = juego_activo
                            # S1: la misma autoridad que /partida/select, no una
                            # lectura paralela sin filtrar por workspace -- ver
                            # app.authz.existencia.partidas_seleccionables. Con
                            # M-3, en el JUEGO ACTIVO: el selector de partida
                            # solo ofrece partidas del juego con que se trabaja.
                            request.state.user_partidas = existencia.partidas_seleccionables(
                                conn, user, juego_activo,
                            )
                            # Token CSRF: derivado del session_hash para no requerir DB
                            csrf_raw = hmac.new(
                                cfg.S9K_CSRF_SECRET.encode(),
                                f"csrf:{session.id}:{session.session_hash[:8]}".encode(),
                                hashlib.sha256,
                            ).hexdigest()
                            request.state.csrf_raw = csrf_raw
                            # Token CSRF listo para usar en plantillas que no lo
                            # pasan explícitamente al contexto (p.ej. el
                            # selector de partida de base.html, que aparece en
                            # TODAS las páginas, no solo las que ya calculaban
                            # su propio csrf_token de ruta).
                            request.state.csrf_token = get_csrf_token_for_session(
                                session.id, csrf_raw, secret=cfg.S9K_CSRF_SECRET,
                            )
                except Exception as exc:
                    # Fail-closed: ante cualquier fallo de auth (DB, sesión,
                    # migración, cookie) el usuario queda NO autenticado y las
                    # rutas protegidas denegarán el acceso. Log sanitizado: sin
                    # token, cookie, hash ni secreto; solo tipo de excepción.
                    request.state.user = None
                    request.state.session = None
                    request.state.csrf_raw = ""
                    request.state.csrf_token = ""
                    request.state.active_partida = None
                    request.state.user_partidas = []
                    request.state.user_juegos = []
                    request.state.juego_activo = None
                    # Lo calculado para el usuario no sobrevive a su caida a
                    # anonimo: la peticion se resuelve como la de un anonimo.
                    juegos.olvidar(request)
                    log.error(
                        "Fallo en el backend de autenticación (%s): acceso tratado "
                        "como anónimo (fail-closed).",
                        type(exc).__name__,
                    )

        user = request.state.user
        if user is not None and user.must_change_password:
            blocked = _must_change_password_response(request)
            if blocked is not None:
                return blocked

        response = await call_next(request)

        # NAV-01 · UN solo punto. Nada de lo que sirve el visor es cacheable por
        # el navegador ni por un proxy, salvo los estáticos públicos: si una
        # pantalla protegida (HTML o JSON) quedara en la caché, tras «Salir» el
        # botón «atrás» la repintaría. Se aplica aquí, a TODA respuesta, para que
        # una ruta nueva lo herede sin acordarse; la excepción es explícita y
        # mínima (`_es_estatico_publico`). `no-cache` no basta: `no-store`.
        # Una ruta que ya fijó su propio Cache-Control lo conserva, salvo en las
        # de autenticación y en los 401/403, que siempre son `no-store`.
        path = request.url.path
        if (path in ("/login", "/logout", "/account")
                or path.startswith("/account/")
                or response.status_code in (401, 403)):
            response.headers["Cache-Control"] = "no-store"
        elif not _es_estatico_publico(path, response.status_code):
            response.headers.setdefault("Cache-Control", "no-store")
        return response
