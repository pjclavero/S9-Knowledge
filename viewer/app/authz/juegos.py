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
  - Un juego que no es del despliegue no lo tiene nadie, y una concesion (fila
    o partida) de un juego que ya no existe no da ni quita nada.
  - `admin` (`admin_full`): todos los juegos del despliegue (docs/v3/65).
  - Si hay una fila en `workspace_access` para (usuario, juego): lo que diga
    `enabled`. Una RETIRADA explicita (`enabled=0`) de ESE juego gana a todo
    lo demas.
  - Si no hay fila, pero el usuario tiene una partida concedida en ese juego:
    si. Conceder una partida es conceder su juego (USR §4, 49 §13); desde M-2
    `/admin/partidas/grant` ademas lo deja escrito como concesion de juego.
  - EL JUEGO POR DEFECTO, para todo usuario, salvo retirada expresa de ese
    mismo juego, y solo si alguien lo DECLARO (un solo juego, o el entorno
    nombra uno de los juegos). Es la regla que hace que un despliegue de un
    solo juego se comporte EXACTAMENTE como antes de M-1 (alli todo usuario
    autenticado veia ese juego), y que dar a alguien un SEGUNDO juego, o una
    partida de otro juego, no le quite el primero en silencio.

DECISION DECLARADA (`docs/v3/66`): los usuarios que ya existian cuando se da de
alta un segundo juego conservan el juego por defecto y NO reciben el nuevo: el
administrador lo concede desde la ficha del usuario. Para dejar a alguien SOLO
con un juego que no es el de por defecto, se le retira el de por defecto.
Si con varios juegos nadie declara el juego por defecto (`S9K_DEFAULT_WORKSPACE`
no nombra ninguno), NADIE recibe un juego implicito; la administracion lo ve
avisado en sus pantallas (`autoridad_workspace.aviso_juego_por_defecto`).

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

    del_despliegue = set(juegos)
    filas: dict = {}
    con_partida: set = set()
    if conn is not None and user_id is not None:
        from app.auth import db as auth_db  # noqa: PLC0415

        # Solo cuentan las concesiones de JUEGOS DEL DESPLIEGUE: una fila o una
        # partida de un juego que ya no existe no da ni quita nada.
        filas = {
            f.workspace: f.enabled
            for f in auth_db.list_workspace_access(conn, user_id=user_id)
            if f.workspace in del_despliegue
        }
        con_partida = {
            a.workspace for a in auth_db.list_partida_access(conn, user_id=user_id)
        } & del_despliegue
    # `conn is None` (no hay base de autenticacion que leer) o un principal sin
    # identificador persistido: no hay concesiones que mirar. Con el middleware
    # en marcha ninguno de los dos casos llega aqui: sin base no hay usuario
    # autenticado.
    defecto = autoridad.valor if autoridad.por_defecto_declarado else ""
    resultado = []
    for ws in juegos:
        if ws in filas:
            # Una concesion o una RETIRADA explicita de ESE juego manda.
            permitido = filas[ws]
        elif ws in con_partida:
            permitido = True
        else:
            # EL JUEGO POR DEFECTO, IMPLICITO, salvo retirada expresa de ese
            # mismo juego (la rama de arriba). Dar otro juego, o una partida de
            # otro juego, NO lo quita: antes de M-1 todo usuario lo tenia, y
            # conceder B no puede quitar A en silencio.
            permitido = ws == defecto
        if permitido:
            resultado.append(ws)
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


def admite_sellar_y_aplicar(workspace: Optional[str]) -> bool:
    """¿Se puede sellar o aplicar un plan de ESTE juego? (M-1, N-4)

    Con árbol de bóvedas, solo si es un juego del despliegue
    (`existencia.es_juego_del_despliegue`): un juego que dejó de existir, o que
    dos carpetas declaran a la vez (N-4), no se escribe aunque su corrida y
    sus propuestas sigan en la cola. Sin árbol de bóvedas (un solo directorio
    de fuentes, o el juego del entorno) no hay varios juegos y todo sigue como
    antes de M-1.
    """
    from app import sources_catalog  # noqa: PLC0415
    from app.authz import existencia  # noqa: PLC0415

    if not sources_catalog.modo_boveda():
        return True
    return existencia.es_juego_del_despliegue(workspace)


def hay_varios_juegos() -> bool:
    """¿Tiene este despliegue mas de un juego? Para decidir si se pinta selector."""
    from app.authz import autoridad_workspace  # noqa: PLC0415

    return len(autoridad_workspace.resolver_por_peticion().juegos) > 1
