"""Dependencias FastAPI de autorización de contenido (visibilidad RPG).

Exponen:
  - ``get_visibility_context``: construye el ViewerContext de la petición.
  - ``get_filtered_provider`` : envuelve el provider base con la política.
  - ``get_visibility_scope``  : ámbito (workspace+partida) para material que no
                                proviene del GraphProvider (revisión, jobs).

Se apoya en el provider base (``app.deps.get_provider``) y en la identidad ya
inyectada por el middleware de auth en ``request.state.user``.

Con auth DESACTIVADA el contexto es ANÓNIMO: mínimo privilegio. Esta línea decía
lo contrario --"el contexto es ``admin_full`` (visor abierto heredado)"-- y
siguió diciéndolo después de que P0-AUTH cerrase esa vía, que es la peor clase
de comentario obsoleto: describe una concesión de autoridad, en el módulo que
construye el contexto, y quien lo leyera montaría su banco de medida sobre una
premisa falsa. Sin autenticación no hay principal, luego no hay autoridad.

La partida activa de la sesión se RE-VERIFICA en cada petición contra
``partida_access`` (M5a): revocar el acceso surte efecto en la siguiente
petición, no en el próximo login.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import Depends, Request

from app.auth.config import get_auth_settings
from app.authz import juegos
from app.authz.context import build_viewer_context
from app.authz.filtered_provider import PolicyFilteredProvider
from app.authz.scope import VisibilityScope
from app.config import get_settings
from app.deps import get_provider
from app.policies.models import NO_APLICA, ViewerContext
from app.providers.base import GraphProvider


def _still_has_access(user, partida_id: str, workspace: Optional[str] = None) -> bool:
    """¿Sigue vigente el acceso del usuario a esa partida, AHORA MISMO?

    Una consulta a auth.db por petición (SQLite local, con índice único sobre
    ``user_id, workspace, partida_id``): coste asumible a cambio de que una
    revocación tenga efecto inmediato sobre las sesiones ya abiertas.

    Un admin no tiene asignaciones propias, pero tampoco puede activar una
    partida inventada: se admite cualquier partida que exista canónicamente en
    ESTE workspace. CORTE 1: antes se admitía «cualquier partida que exista en
    la tabla», sin mirar el workspace de la fila, con lo que una concesión en un
    ámbito ajeno o inventado re-verificaba como válida en el ámbito real.

    M-3: `workspace` es el JUEGO ACTIVO de la petición: la partida activa se
    re-verifica en el juego con el que se trabaja, nunca en otro. Sin él (un
    llamante interno), el juego por defecto del despliegue.
    """
    from app.auth import db as auth_db
    from app.authz import existencia

    # CORTE 1: mismo origen de ámbito que los otros dos consumidores.
    if workspace is None:
        workspace = existencia.juego_por_defecto()
    if not workspace:
        # Fail-closed: sin workspace efectivo determinable, no se concede acceso.
        return False

    db_path = Path(get_auth_settings().S9K_AUTH_DB_PATH)
    if not db_path.exists():
        return False
    try:
        with auth_db.get_conn(db_path) as conn:
            if getattr(user, "is_admin", None) is not None and user.is_admin():
                return existencia.partida_existe(conn, workspace, partida_id)
            return partida_id in auth_db.user_allowed_partidas(conn, user.id, workspace=workspace)
    except Exception:
        # Fail-closed: si no se puede comprobar el acceso, no se concede.
        return False


def _clear_active_partida(session) -> None:
    from app.auth import db as auth_db

    db_path = Path(get_auth_settings().S9K_AUTH_DB_PATH)
    try:
        with auth_db.get_conn(db_path) as conn:
            auth_db.set_session_active_partida(conn, session.id, None)
    except Exception:
        pass  # el contexto ya degradó a capa juego; la limpieza es best-effort
    try:
        session.active_partida = None
    except Exception:
        pass


def _effective_active_partida(request: Request, juego: Optional[str] = None) -> Optional[str]:
    """Partida activa REALMENTE vigente para esta petición.

    Devuelve None (capa juego) si no hay ninguna seleccionada, si el valor
    almacenado está en blanco, o si el acceso fue revocado desde que se
    seleccionó. En ese último caso limpia además ``sessions.active_partida``
    para que la degradación sea persistente y no haya que repetir la consulta.

    M-3: se re-verifica en el JUEGO ACTIVO (`juego`); sin juego activo no hay
    partida que valga.
    """
    if juego is None:
        juego = juegos.juego_activo_de_la_peticion(request)
    session = getattr(request.state, "session", None)
    raw = getattr(session, "active_partida", None) if session is not None else None
    if raw is None:
        return None
    partida_id = raw.strip() if isinstance(raw, str) else raw
    if not partida_id:
        return None

    user = getattr(request.state, "user", None)
    if user is None:
        return None
    if _still_has_access(user, partida_id, juego):
        return partida_id

    _clear_active_partida(session)
    return None


def get_visibility_context(request: Request) -> ViewerContext:
    settings = get_settings()
    auth_enabled = get_auth_settings().S9K_AUTH_ENABLED
    user = getattr(request.state, "user", None)
    role = getattr(user, "role", None) if user is not None else None
    # M-3: EL JUEGO ACTIVO de la peticion, de la unica autoridad
    # (`authz.juegos`). Con autenticacion apagada no hay principal ni
    # concesiones: el juego por defecto, como antes de M-1.
    juego = (
        _juego_activo_de_la_peticion(request)
        if auth_enabled else _workspace_canonico_de_la_peticion(settings)
    )
    active_partida = _effective_active_partida(request, juego) if auth_enabled else None
    # T2: la progresión de campaña sale del SERVIDOR (la concesión de partida),
    # no de la petición. Antes no la poblaba nadie: `max_visible_session` era
    # siempre None, así que la regla de sesión futura no se evaluaba jamás, y
    # `active_character` tampoco, con lo que `knows()` devolvía siempre False y
    # todo el mecanismo `known_by` era inerte en producción.
    tope, personaje = _progresion_de_campana(request, active_partida, juego)
    # R-2: el rol en la partida sale de la MISMA concesión que re-verifica la
    # partida activa, releída en cada petición: revocar o bajar a jugador surte
    # efecto en la siguiente petición.
    #
    # El rol se lee con el JUEGO ACTIVO (`juego`), el mismo que acota el
    # contexto (abajo, `default_workspace`) y con el que `_still_has_access` y
    # `_progresion_de_campana` leen la concesión, y se le dice al constructor de
    # qué juego se leyó: el constructor solo lo aplica si coincide con el único
    # workspace del contexto. Así el rol de la partida P del juego A no abre
    # nada de otra partida P del juego B: con B activo se lee la concesión de B.
    workspace_del_rol = juego
    rol = _rol_en_partida_activa(request, active_partida, workspace_del_rol)
    return build_viewer_context(
        role=role,
        auth_enabled=auth_enabled,
        # RONDA 3 — EL CABLEADO QUE CIERRA LA 1a Y LA 5a A LA VEZ.
        #
        # Aqui se leia `settings.S9K_DEFAULT_WORKSPACE` DIRECTAMENTE, y ese era
        # el extremo de authz del mismo hueco: el conocimiento se materializaba
        # en el workspace del perfil y la autorizacion resolvia el del entorno.
        #
        # M-1/M-3: `allowed_workspaces` SIGUE TENIENDO UN ELEMENTO, pero ya no
        # es el del DESPLIEGUE (que puede tener varios juegos): es el JUEGO
        # ACTIVO del usuario, uno de los que tiene concedidos. Asi un usuario
        # con acceso solo al juego A no ve nada del B por ningun camino que
        # filtre por `allowed_workspaces`, y no se toca ninguna politica.
        default_workspace=juego,
        active_partida=active_partida,
        max_visible_session=tope,
        active_character=personaje,
        rol_en_partida=rol,
        workspace_del_rol=workspace_del_rol,
    )


def _juego_activo_de_la_peticion(request) -> str:
    """El juego activo de ESTA peticion (M-3), o `""` (fail-closed).

    Un solo sitio lo decide (`authz.juegos`): el juego que el usuario eligio,
    si sigue teniendo acceso; si no, el juego por defecto si lo tiene; si no,
    el primero de los suyos. Con un solo juego en el despliegue es el mismo
    valor que `_workspace_canonico_de_la_peticion` para todo usuario que tenga
    ese juego, que hasta M-2 eran todos.
    """
    return juegos.juego_activo_de_la_peticion(request)


def _rol_en_partida_activa(
    request: Request, partida_id: Optional[str], workspace: Optional[str]
) -> Optional[str]:
    """Rol que declara la concesión de la partida activa (R-2), o None.

    Se lee de la concesión ``(usuario, workspace, partida)`` con el workspace
    que RECIBE: el juego activo, el mismo que acota el contexto de esta
    petición. No lo
    resuelve por su cuenta: así el rol no puede salir de la concesión de otro
    juego que tenga una partida con el mismo id. El constructor vuelve a
    comprobar que ese workspace es el único del contexto. Cualquier fallo (sin
    partida, sin usuario, sin base, sin workspace, error de lectura) devuelve
    None, que no concede nada.
    """
    if not partida_id:
        return None
    user = getattr(request.state, "user", None)
    if user is None or getattr(user, "id", None) is None:
        return None
    from app.auth import db as auth_db

    if not isinstance(workspace, str) or not workspace:
        return None
    db_path = Path(get_auth_settings().S9K_AUTH_DB_PATH)
    if not db_path.exists():
        return None
    try:
        with auth_db.get_conn(db_path) as conn:
            return auth_db.partida_role(conn, user.id, workspace, partida_id)
    except Exception:
        # No poder leer el rol nunca concede el rol que más ve.
        return None


def _workspace_canonico_de_la_peticion(settings) -> str:
    """El juego POR DEFECTO del despliegue, con el perfil como autoridad.

    M-1: con varios juegos esto ya no es «el» workspace de la peticion (eso es
    `_juego_activo_de_la_peticion`); es el que se abre si nadie eligio otro, y
    el ambito de quien no tiene principal (autenticacion apagada).

    RONDA 3. Se usa la variante cacheada por firma del arbol: esto corre en
    cada peticion y sin cache seria E/S de disco por peticion (medido: 176 us
    en modo plano, 611 us con 12 bovedas; con cache, 72 y 243).

    INVERSION DE CAPAS, DECLARADA: `authz` pasa a depender de `sources_catalog`
    a traves de `autoridad_workspace`. Es deliberado y es el precio de tener
    UNA sola autoridad: la alternativa es que authz siga teniendo la suya, que
    es exactamente el defecto. La dependencia es de UN SOLO SENTIDO
    (`sources_catalog` no conoce `authz`) y esta acotada a este resolvedor.

    FALLA CERRADO: si no hay autoridad resoluble el resolvedor devuelve `""`, y
    `""` es lo que el resto del codigo ya trata como denegar. No se cae al
    entorno por nuestra cuenta: el fallback al entorno lo decide el CONTRATO
    del resolvedor (solo cuando no hay perfil), no este llamante.
    """
    from app.authz import autoridad_workspace  # noqa: PLC0415

    return autoridad_workspace.resolver_por_peticion().valor


def _progresion_de_campana(
    request: Request, partida_id: Optional[str], workspace: Optional[str] = None
) -> tuple[object, Optional[str]]:
    """``(max_visible_session, character_id)`` de la concesión vigente.

    El tope se devuelve en TRI-ESTADO (7ª ronda): un entero, ``NO_APLICA``, o
    ``0``. Nunca ``None`` "sin tope": esa lectura dejaba a un usuario
    autenticado SIN partida activa menos restringido que un anónimo, que sí
    recibía 0. Un permiso que crece al quitarle contexto al lector es un fallo
    abierto por definición.
    """
    if not partida_id:
        # Sin partida activa el contenido de partida ya está fuera de alcance
        # (regla 2b: `allowed_partida_ids` vacío). El tope NO APLICA, y se
        # declara como tal en vez de devolver un `None` que el motor leía como
        # "sin tope".
        return NO_APLICA, None
    user = getattr(request.state, "user", None)
    if user is None or getattr(user, "id", None) is None:
        return 0, None
    from app.auth import db as auth_db

    db_path = Path(get_auth_settings().S9K_AUTH_DB_PATH)
    if not db_path.exists():
        return 0, None
    try:
        # R-0 (sobre M-1): la concesion se lee en SU juego, el juego activo de
        # la peticion, y no en `S9K_DEFAULT_WORKSPACE`. Con el entorno, una
        # concesion de partida en otro juego (o en el juego del perfil cuando
        # el entorno diverge) no se encontraba y el tope caia a 0 en silencio.
        if workspace is None:
            workspace = _juego_activo_de_la_peticion(request)
        if not workspace:
            return 0, None
        with auth_db.get_conn(db_path) as conn:
            return auth_db.partida_progress(conn, user.id, workspace, partida_id)
    except Exception:
        # Si no se puede leer la progresión se aplica el tope más restrictivo.
        # Devolver `None` aquí "para no inventar un tope" inventaba el más
        # permisivo de todos, que es el error de sentido que ya se corrigió un
        # nivel más abajo: no poder comprobar algo nunca concede.
        return 0, None


def get_filtered_provider(
    request: Request,
    base: GraphProvider = Depends(get_provider),
) -> GraphProvider:
    ctx = get_visibility_context(request)
    return PolicyFilteredProvider(base, ctx)


def get_visibility_scope(request: Request) -> VisibilityScope:
    """Ámbito visible para material fuera del grafo (revisión, glosario, jobs)."""
    return VisibilityScope(get_visibility_context(request))
