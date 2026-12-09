"""ACCESO POR JUEGO Y JUEGO ACTIVO — M-2 y M-3 (varios juegos en un despliegue).

LA DECISION DOCUMENTADA
-----------------------
Un despliegue, una raiz de bovedas y un Neo4j albergan VARIOS juegos; cada
juego es un `workspace` aislado; un usuario tiene permisos por juego y en cada
momento trabaja con UNO (`docs/v3/49` §0-§2.6 y §13, USR §4-§5, docx de
especificacion §2/§7/§8/§10). Este modulo responde a las dos preguntas que de
ahi salen, y es el UNICO que las responde:

  1. ¿A que juegos tiene acceso este usuario?  -> `juegos_accesibles`
  2. ¿Con que juego trabaja ESTA peticion?     -> `juego_activo_de_la_peticion`

La respuesta a la 2 es lo que llega a `ViewerContext.allowed_workspaces`, que
sigue teniendo UN elemento: el juego activo. Asi, todo lo que ya filtraba por
`allowed_workspaces` —proveedor filtrado, revision, panel, resultado, trabajos,
etiquetas— aisla por juego sin cambiar ninguna politica de visibilidad.

QUIEN TIENE ACCESO A UN JUEGO (regla completa, en este orden)
-------------------------------------------------------------
  - Un juego que no es del despliegue no lo tiene nadie.
  - `admin` (`admin_full`): todos los juegos del despliegue (docs/v3/65).
  - Si hay una fila en `workspace_access` para (usuario, juego): lo que diga
    `enabled`. Una RETIRADA explicita (`enabled=0`) gana a todo lo demas.
  - Si no hay fila, pero el usuario tiene una partida concedida en ese juego:
    si. Conceder una partida es conceder su juego (USR §4, 49 §13); desde M-2
    `/admin/partidas/grant` ademas lo deja escrito como concesion de juego.
  - USUARIO SIN NINGUNA CONCESION DE JUEGO (ni filas, ni partidas en juegos
    del despliegue): el juego POR DEFECTO, y solo si alguien lo DECLARO (un
    solo juego, o el entorno nombra uno de los juegos). Es la regla que hace
    que un despliegue de un solo juego se comporte EXACTAMENTE como antes de
    M-1: alli todo usuario autenticado veia ese juego. Con varios juegos y un
    defecto que nadie declaro, no se concede nada implicito.

DECISION CONSERVADORA, DECLARADA: la documentacion no dice que pasa con los
usuarios que ya existian cuando se da de alta un segundo juego. Aqui conservan
el juego por defecto (si esta declarado) y NO reciben el nuevo: el
administrador lo concede desde la ficha del usuario.

EL JUEGO ACTIVO
---------------
El que eligio el usuario (`sessions.active_workspace`) si sigue teniendo
acceso; si no, el juego por defecto si lo tiene; si no, el primero de los
suyos por orden; si no tiene ninguno, `""`: sin juego no hay ambito y todo
falla cerrado (409 o vacio), igual que una autoridad sin resolver.

Se re-verifica en CADA peticion: retirar un juego surte efecto en la siguiente
peticion, no en el proximo inicio de sesion (mismo criterio que la partida).
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

#: Atributo de `request.state` donde se memoriza el resultado de UNA peticion.
#: El middleware lo rellena; quien llegue sin middleware lo calcula.
_ESTADO = "s9k_juegos"


def _es_admin(user) -> bool:
    es = getattr(user, "is_admin", None)
    try:
        return bool(es()) if callable(es) else False
    except Exception:
        return False


def juegos_accesibles(conn, user, autoridad=None) -> list:
    """Los juegos del despliegue a los que `user` tiene acceso, ordenados.

    `autoridad` es el resultado de `autoridad_workspace.resolver()`; se acepta
    para no volver a leer los perfiles dentro de la misma peticion.
    """
    if autoridad is None:
        from app.authz import autoridad_workspace  # noqa: PLC0415

        autoridad = autoridad_workspace.resolver_por_peticion()
    juegos = tuple(autoridad.juegos)
    if user is None or not juegos:
        return []
    if _es_admin(user):
        return list(juegos)
    user_id = getattr(user, "id", None)

    filas: dict = {}
    con_partida: set = set()
    if conn is not None and user_id is not None:
        from app.auth import db as auth_db  # noqa: PLC0415

        filas = {
            f.workspace: f.enabled
            for f in auth_db.list_workspace_access(conn, user_id=user_id)
        }
        con_partida = {
            a.workspace for a in auth_db.list_partida_access(conn, user_id=user_id)
        }
    # `conn is None` (no hay base de autenticacion que leer) o un principal sin
    # identificador persistido: no hay concesiones que mirar, y se aplica la
    # regla del usuario sin concesiones, que es EXACTAMENTE lo que este
    # despliegue hacia antes de M-1. Con el middleware en marcha ninguno de los
    # dos casos llega aqui: sin base no hay usuario autenticado.
    resultado = []
    for ws in juegos:
        if ws in filas:
            permitido = filas[ws]
        else:
            permitido = ws in con_partida
        if permitido:
            resultado.append(ws)

    sin_ninguna_concesion = not filas and not (con_partida & set(juegos))
    if sin_ninguna_concesion and autoridad.por_defecto_declarado:
        # La regla de compatibilidad (ver el docstring del modulo): el usuario
        # que nadie ha configurado por juego conserva el juego por defecto.
        return [autoridad.valor] if autoridad.valor in juegos else []
    return resultado


def elegir_activo(accesibles: Iterable[str], elegido: Optional[str], por_defecto: str) -> str:
    """El juego activo entre los accesibles. `""` si no hay ninguno."""
    accesibles = list(accesibles)
    if isinstance(elegido, str) and elegido.strip() in accesibles:
        return elegido.strip()
    if por_defecto and por_defecto in accesibles:
        return por_defecto
    return accesibles[0] if accesibles else ""


def calcular(conn, user, session, autoridad=None) -> tuple:
    """`(accesibles, activo)` para un usuario y su sesion, con una conexion abierta."""
    if autoridad is None:
        from app.authz import autoridad_workspace  # noqa: PLC0415

        autoridad = autoridad_workspace.resolver_por_peticion()
    accesibles = juegos_accesibles(conn, user, autoridad)
    elegido = getattr(session, "active_workspace", None) if session is not None else None
    return accesibles, elegir_activo(accesibles, elegido, autoridad.valor)


def memorizar(request, accesibles: list, activo: str) -> None:
    """Lo deja en la peticion: el middleware lo calcula una vez y lo reusa todo."""
    try:
        setattr(request.state, _ESTADO, (list(accesibles), activo))
    except Exception:
        pass


def olvidar(request) -> None:
    """Borra lo memorizado (la peticion dejo de tener el usuario que lo pidio)."""
    try:
        setattr(request.state, _ESTADO, None)
    except Exception:
        pass


def de_la_peticion(request) -> tuple:
    """`(accesibles, activo)` de ESTA peticion. Fail-closed ante cualquier error.

    Sin usuario (anonimo, o autenticacion apagada) no hay concesiones que mirar:
    el ambito es el juego por defecto, como antes de M-1, y lo que ese ambito
    deja ver a un anonimo lo decide la politica (hoy: nada, LORE-ANONIMO-
    DENEGADO).
    """
    estado = getattr(request, "state", None)
    memorizado = getattr(estado, _ESTADO, None) if estado is not None else None
    if isinstance(memorizado, tuple) and len(memorizado) == 2:
        return memorizado

    from app.authz import autoridad_workspace  # noqa: PLC0415

    autoridad = autoridad_workspace.resolver_por_peticion()
    user = getattr(estado, "user", None) if estado is not None else None
    if user is None:
        resultado = ([autoridad.valor] if autoridad.valor else [], autoridad.valor)
        memorizar(request, *resultado)
        return resultado

    session = getattr(estado, "session", None)
    if _es_admin(user):
        # El administrador ve todos los juegos: no hace falta la base para
        # saberlo, y su juego activo vive en la sesion que ya se cargo.
        accesibles = list(autoridad.juegos)
        elegido = getattr(session, "active_workspace", None) if session is not None else None
        resultado = (accesibles, elegir_activo(accesibles, elegido, autoridad.valor))
        memorizar(request, *resultado)
        return resultado

    from app.auth import db as auth_db  # noqa: PLC0415
    from app.auth.config import get_auth_settings  # noqa: PLC0415

    db_path = Path(get_auth_settings().S9K_AUTH_DB_PATH)
    try:
        if not db_path.exists() or getattr(user, "id", None) is None:
            # Sin base (o sin identificador) no hay concesiones de juego que
            # leer: la regla del usuario sin concesiones, la de antes de M-1.
            # En el producto no se llega aqui: el middleware no autentica a
            # nadie sin base, y deja el calculo memorizado.
            resultado = calcular(None, user, session, autoridad)
        else:
            with auth_db.get_conn(db_path) as conn:
                resultado = calcular(conn, user, session, autoridad)
    except Exception:
        # La base existe y no se puede leer: no poder comprobar nunca concede.
        return [], ""
    memorizar(request, *resultado)
    return resultado


def juego_activo_de_la_peticion(request) -> str:
    """El juego con el que trabaja ESTA peticion, o `""` (fail-closed)."""
    return de_la_peticion(request)[1]


def juegos_de_la_peticion(request) -> list:
    """Los juegos a los que tiene acceso quien hace ESTA peticion."""
    return list(de_la_peticion(request)[0])


def workspace_por_defecto_de_la_peticion(request) -> str:
    """El workspace que consulta una pantalla cuando la peticion no pide uno.

    Con UN solo juego, exactamente lo de antes (`S9K_DEFAULT_WORKSPACE`), para
    que un despliegue de un juego no cambie en nada. Con VARIOS, el juego
    activo de quien pregunta: el valor del entorno podria ser un juego al que
    no tiene acceso, y la pantalla saldria vacia sin explicacion. Esto solo
    elige QUE se consulta; lo que se puede ver lo sigue decidiendo el
    proveedor filtrado con `allowed_workspaces`.
    """
    if not hay_varios_juegos():
        from app.config import get_settings  # noqa: PLC0415

        return get_settings().S9K_DEFAULT_WORKSPACE
    return juego_activo_de_la_peticion(request)


def hay_varios_juegos() -> bool:
    """¿Tiene este despliegue mas de un juego? Para decidir si se pinta selector."""
    from app.authz import autoridad_workspace  # noqa: PLC0415

    return len(autoridad_workspace.resolver_por_peticion().juegos) > 1
