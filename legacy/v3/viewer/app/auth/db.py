"""Almacenamiento SQLite con migraciones versionadas para el sistema de auth."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, Optional

from app import config
from app import service_identity
from app.auth.models import (
    ROL_JUGADOR,
    ROL_NARRADOR,
    ROLES_EN_PARTIDA,
    AuditEvent,
    PartidaAccess,
    Session,
    User,
    WorkspaceAccess,
)

#: v5 = M-1 (acceso por juego y juego activo por sesion, PR #307); v6 = R-2
#: (rol en la partida, PR #308). Los dos pasos se aplican por EXISTENCIA de sus
#: objetos, no por numero de version: ver `_faltan_objetos`.
SCHEMA_VERSION = 6

_DB_PATH_DEFAULT = "viewer/state/auth.db"
_local = threading.local()

# ---------------------------------------------------------------------------
# Ruta configurable
# ---------------------------------------------------------------------------

def _db_path() -> Path:
    # `config.effective_env_value`, no `os.environ` a pelo: un operador que
    # declara S9K_AUTH_DB_PATH sólo en `.env` (sin exportarlo) debe llegar a
    # la MISMA base de datos que ve `AuthSettings` (que sí lo lee via
    # `env_file=".env"`) — de lo contrario esta capa abre un `auth.db` en la
    # ruta de fabrica mientras el resto de la app cree que usa otra.
    # PRESENTE PERO VACÍA NO ES UN VALOR: la plantilla (`viewer/.env.example`)
    # trae `S9K_AUTH_DB_PATH=` en blanco, y `AuthSettings._resolver_ruta_por_
    # defecto` trata esa cadena vacía como AUSENCIA (cae a
    # `DEFAULT_AUTH_DB_PATH`). Comparar sólo contra `None` no basta: con la
    # plantilla literal, `effective_env_value` devuelve `''` (no `None`), y
    # `Path('')` es el directorio de trabajo, no un fichero — abre una base
    # distinta de la que ve `AuthSettings` en vez de la MISMA, que es
    # justo lo que este helper existe para garantizar.
    valor = config.effective_env_value("S9K_AUTH_DB_PATH")
    raw = valor if (valor is not None and valor.strip()) else _DB_PATH_DEFAULT
    p = Path(raw)
    # Cada directorio que falte nace con el modo EXACTO de la autoridad (no la umask).
    service_identity.ensure_private_dir(p.parent)
    return p


# ---------------------------------------------------------------------------
# Conexión
# ---------------------------------------------------------------------------

def _crear_privado_si_falta(path: Path) -> None:
    """La base NACE con el modo privado de la autoridad (0600), no con el que
    deje la umask del proceso (H-06 + H-08, N1): el hash de las contraseñas y
    las sesiones no pueden pasar ni un instante legibles por otro usuario. Los
    ``-wal``/``-shm`` que SQLite crea después heredan el modo de ESTA base.
    """
    if str(path) == ":memory:" or str(path).startswith("file:"):
        return
    # Modo EXACTO (O_EXCL + fchmod en la autoridad); root no crea la base (H-1).
    service_identity.create_private_file(path)


def _connect(path: Path) -> sqlite3.Connection:
    # H-1 (ronda 2): abrir la base en WAL como root crearia `-wal`/`-shm` root:root
    # dentro del estado vivo. Root no llega aqui por la CLI (la rechaza), y si llega
    # por otra puerta (`python -c`, herramienta nueva) este punto lo para.
    if str(path) != ":memory:" and not str(path).startswith("file:"):
        service_identity.refuse_root_state_write(path)
    _crear_privado_si_falta(Path(path))
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_conn(db_path: Optional[Path] = None) -> Generator[sqlite3.Connection, None, None]:
    """
    Proporciona una conexión SQLite.
    Crea una conexión nueva por llamada; la cierra al salir del bloque.
    Usar como: `with get_conn(path) as conn: ...`

    LÍMITE CONOCIDO Y DELIBERADO — aquí NO se comprueba el rango de esquema.
    La puerta de `schema_compat` cubre el ARRANQUE (`ensure_migrated`), no cada
    acceso a datos: sobre una base fuera de rango, `get_conn` entrega
    conexiones. Hoy no es alcanzable en el servicio porque el arranque aborta
    antes de que se atienda ninguna petición, pero un entrypoint nuevo escrito
    con el idioma dominante del repo (`with auth_db.get_conn(p) as conn:`) y sin
    pasar por `ensure_migrated` rodearía la puerta.

    No se comprueba aquí por coste medido: `assert_compatible()` abre su propia
    conexión de sólo lectura y encarece cada `get_conn` un 113 % (390 us -> 832
    us por llamada, 2000 iteraciones). Cachearlo devolvería el problema a su
    sitio peor: una caché obsoleta serviría una base cambiada bajo los pies,
    justo en la comprobación que debe ser fail-closed.

    El límite está fijado por prueba en
    `viewer/tests/test_schema_compat_refuse_to_start.py::test_la_puerta_cubre_el_arranque_no_cada_acceso`.
    Si algún día se cierra, esa prueba se pone roja y obliga a actualizar esta
    nota y `docs/65-preparacion-de-release.md` §1.
    """
    path = db_path or _db_path()
    conn = _connect(path)
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# DDL de tablas
# ---------------------------------------------------------------------------

_DDL = [
    # v1
    """
    CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'viewer',
        is_active INTEGER NOT NULL DEFAULT 1,
        must_change_password INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_login_at TEXT,
        failed_login_count INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        created_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id),
        session_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        revoked_at TEXT,
        ip_hash TEXT,
        user_agent_hash TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        user_id INTEGER,
        username_snapshot TEXT,
        event_type TEXT NOT NULL,
        result TEXT NOT NULL,
        route TEXT,
        method TEXT,
        ip_hash TEXT,
        user_agent_hash TEXT,
        metadata_json TEXT
    )
    """,
]

# v2 (M5a — multi-partida, docs/v3/49-multipartida-diseno.md §2.6): partida
# activa por sesión + asignaciones usuario->partida gestionadas por admin.
# Decisión de diseño (ver docs/v3/49, subsección "M5a implementado"): el
# visor tiene su PROPIA fuente de verdad de autorización (esta misma base,
# `auth.db`) — no conoce ni depende de `data-engine/app/access/access_store.py`
# (proceso, DB y ciclo de vida distintos; el visor jamás lo ha leído). Añadir
# aquí la asignación usuario->partida, con la misma forma que `users`/
# `sessions`, evita una segunda fuente de verdad y un acoplamiento nuevo entre
# procesos que hoy no existe.
_DDL_V2_ALTER = [
    "ALTER TABLE sessions ADD COLUMN active_partida TEXT",
]

_DDL_V2_CREATE = [
    """
    CREATE TABLE IF NOT EXISTS partida_access (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id),
        workspace TEXT NOT NULL,
        partida_id TEXT NOT NULL,
        granted_by TEXT,
        granted_at TEXT NOT NULL,
        UNIQUE(user_id, workspace, partida_id)
    )
    """,
]

#: v3 (T2) -- la progresión de campaña vive en la CONCESIÓN de partida, no en la
#: petición. `?max_visible_session=99` decidido por el cliente sería una barrera
#: que el propio protegido puede levantar; por eso el dato sale del servidor.
#: NULL significa "sin tope" (narrador, admin, o partida sin progresión).
#: `character_id` es el personaje con el que ese usuario juega esa partida:
#: hasta ahora `active_character` no lo poblaba nadie y `knows()` devolvía
#: siempre False, con lo que todo el mecanismo `known_by` era inerte.
_DDL_V3_ALTER = [
    "ALTER TABLE partida_access ADD COLUMN max_visible_session INTEGER",
    "ALTER TABLE partida_access ADD COLUMN character_id TEXT",
]

#: v4 -- ESTADO DE INSTALACION, persistente e IRREVERSIBLE.
#:
#: `bootstrap_completed` responde «¿ya se creo el primer administrador de esta
#: instalacion?». NO se deriva de `count_active_admins() == 0`: esa cuenta baja
#: si alguien elimina o desactiva al ultimo administrador, y entonces la puerta
#: anonima de bootstrap se REABRIRIA sobre una instalacion con datos. El estado
#: se sella una vez y no se vuelve a abrir.
#:
#: La clave es PRIMARY KEY a proposito: es el candado de exclusion mutua que
#: hace ATOMICA la creacion del primer administrador (dos peticiones
#: simultaneas -> la segunda choca con IntegrityError, no con una lectura
#: obsoleta).
_DDL_V4_CREATE = [
    """
    CREATE TABLE IF NOT EXISTS install_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        set_at TEXT NOT NULL
    )
    """,
]

#: Clave del sello de bootstrap dentro de `install_state`.
BOOTSTRAP_KEY = "bootstrap_completed"

#: v5 (M-2/M-3, varios juegos) -- ACCESO POR JUEGO y JUEGO ACTIVO POR SESION.
#:
#: `workspace_access` es la concesion usuario -> juego (USR §4
#: `UserWorkspacePermission.enabled`). Vive en ESTA base, no en `access.db`,
#: por la misma decision de 49 §13 que puso aqui `partida_access`: una sola
#: autoridad de autorizacion del visor. SIN `role_in_workspace`: el rol se
#: concede por partida (R-2), y tenerlo en dos sitios seria tener dos
#: respuestas a la misma pregunta.
#:
#: `enabled=0` es una RETIRADA explicita y se conserva la fila: un usuario con
#: el acceso retirado no vuelve a recibir el juego por ninguna regla implicita
#: (`authz.juegos.juegos_accesibles`).
#:
#: `sessions.active_workspace` es el juego con el que trabaja la sesion (USR
#: §5, 49 §13: una mesa activa, ahora tambien un juego activo). NULL = ninguno
#: elegido: se usa el juego por defecto si el usuario lo tiene concedido.
_DDL_V5_ALTER = [
    "ALTER TABLE sessions ADD COLUMN active_workspace TEXT",
]

_DDL_V5_CREATE = [
    """
    CREATE TABLE IF NOT EXISTS workspace_access (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id),
        workspace TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        granted_by TEXT,
        granted_at TEXT NOT NULL,
        UNIQUE(user_id, workspace)
    )
    """,
]

#: v6 (R-2) -- ROL EN LA PARTIDA, dentro de la propia concesión.
#:
#: Va detrás de la v5 de M-1 (`workspace_access` y juego activo por sesión).
#: Como el de M-1, se aplica por EXISTENCIA del objeto (`partida_access.role`),
#: así que el orden de fusión no importa. No depende de M-1: solo toca
#: `partida_access`, cuya clave `(usuario, workspace, partida)` ya liga cada
#: concesión a un único juego.
#:
#: El rol de narrador se concede POR PARTIDA (USR §4 `role_in_workspace`, con
#: la clave `(usuario, workspace, partida_id)` de docs/v3/49 §2.7 (a)). Va en
#: `partida_access` y no en una tabla aparte para que haya UN solo sitio donde
#: mirar qué puede ver alguien en una partida: la misma fila que ya re-verifica
#: la partida activa en cada petición. Revocar la concesión revoca el rol.
#:
#: `NOT NULL DEFAULT 'jugador'`: toda concesión anterior a esta versión queda
#: como jugador, que es exactamente lo que era. Ninguna fila migrada gana nada.
_DDL_V6_ALTER = [
    "ALTER TABLE partida_access ADD COLUMN role TEXT NOT NULL DEFAULT 'jugador'",
]


# ---------------------------------------------------------------------------
# Migraciones
# ---------------------------------------------------------------------------

def _tiene_columna(conn: sqlite3.Connection, tabla: str, columna: str) -> bool:
    """¿Existe ya esa columna en esa tabla? (pasos de migracion por existencia)."""
    filas = conn.execute(f"PRAGMA table_info({tabla})").fetchall()
    return any(f[1] == columna for f in filas)


def _tiene_tabla(conn: sqlite3.Connection, tabla: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (tabla,)
    ).fetchone() is not None


def _faltan_objetos_v5(conn: sqlite3.Connection) -> bool:
    """¿Le falta a esta base algo de la v5 (M-1)? Se mira el OBJETO, no el numero.

    ORDEN DE FUSION con la v6 del narrador (PR #308): si esa se fusiona antes,
    una base puede quedar sellada en v6 sin `workspace_access` ni
    `sessions.active_workspace`. Con un `current < 5` esa base no recibiria
    nunca estos objetos. Mirando si existen, los recibe venga de la version
    que venga. Solo cuenta si la base ya tiene `sessions` (una base vacia la
    crea `_DDL`).
    """
    if not _tiene_tabla(conn, "sessions"):
        return False
    return (not _tiene_tabla(conn, "workspace_access")
            or not _tiene_columna(conn, "sessions", "active_workspace"))


def _faltan_objetos_v6(conn: sqlite3.Connection) -> bool:
    """¿Le falta a esta base la v6 (R-2, `partida_access.role`)? Por OBJETO.

    Simetrica de `_faltan_objetos_v5`: una base sellada en v6 por un orden de
    fusion distinto, sin la columna, la recibe igual. Solo cuenta si la base ya
    tiene `partida_access` (una base vacia la crea la cadena de migracion).
    """
    if not _tiene_tabla(conn, "partida_access"):
        return False
    return not _tiene_columna(conn, "partida_access", "role")


def _faltan_objetos(conn: sqlite3.Connection) -> bool:
    """¿Falta algun objeto de v5 o v6, sea cual sea el numero sellado?"""
    return _faltan_objetos_v5(conn) or _faltan_objetos_v6(conn)


def _current_version(conn: sqlite3.Connection) -> int:
    """Versión de esquema de una conexión ya abierta.

    Antes esto era `try: ... except Exception: return 0`, es decir: una base
    ilegible, corrupta o sin sello de versión se leía como «versión 0» y por
    tanto como «migrable desde cero» sobre datos ya existentes. La ausencia de
    dato no es permiso: aquí sólo se devuelve 0 cuando la base está realmente
    vacía (sin ninguna tabla); cualquier otra ausencia es desconocida y se
    propaga como error para que el proceso se niegue a continuar.
    """
    from app.auth import schema_compat  # import diferido: evita ciclo

    tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if not tables:
        return 0
    if "schema_version" not in tables:
        raise schema_compat.SchemaVersionUnknown(
            f"auth_db: base con tablas ({', '.join(sorted(tables))}) y sin "
            f"tabla 'schema_version'. Versión desconocida: no se asume "
            f"compatibilidad."
        )
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    if row is None or row[0] is None:
        raise schema_compat.SchemaVersionUnknown(
            "auth_db: tabla 'schema_version' vacía. Una versión sin registrar "
            "es desconocida, no es la 0."
        )
    return int(row[0])


def migrate(db_path: Optional[Path] = None) -> None:
    """Aplica migraciones pendientes con bloqueo de archivo para evitar concurrencia."""
    path = db_path or _db_path()
    lock_path = path.with_suffix(".lock")

    # El lock también es privado (H-06): modo EXACTO de la autoridad, no la umask.
    _lock_fd = service_identity.service_state().open_private_write(lock_path)
    with os.fdopen(_lock_fd, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            conn = _connect(path)
            current = _current_version(conn)
            if current > SCHEMA_VERSION:
                # Datos más nuevos que el código: migrar hacia atrás no existe.
                # Se rehúsa en vez de «no hacer nada y seguir», que es como el
                # llamador acababa operando sobre un esquema desconocido.
                from app.auth import schema_compat  # import diferido

                conn.close()
                raise schema_compat.SchemaCompatibilityError(
                    f"auth_db: '{path}' tiene esquema v{current} y esta build "
                    f"escribe v{SCHEMA_VERSION}. No hay migración hacia atrás. "
                    f"Rollback correcto: código N-1 y RESTAURAR la copia v"
                    f"{SCHEMA_VERSION - 1} antes de abrir escrituras."
                )
            if current == SCHEMA_VERSION and not _faltan_objetos(conn):
                conn.close()
                return

            # Backup antes de migrar
            if path.exists() and path.stat().st_size > 0:
                backup = path.with_suffix(f".bak.v{current}")
                shutil.copy2(str(path), str(backup))
                os.chmod(str(backup), service_identity.file_mode())

            for stmt in _DDL:
                conn.execute(stmt)

            if current < 2:
                for stmt in _DDL_V2_ALTER:
                    try:
                        conn.execute(stmt)
                    except sqlite3.OperationalError as exc:
                        # Columna ya presente (DB creada ya en v2, o reintento
                        # tras fallo parcial): idempotente, no es un error real.
                        if "duplicate column" not in str(exc).lower():
                            raise
                for stmt in _DDL_V2_CREATE:
                    conn.execute(stmt)

            # v3 (T2). Va DESPUÉS de v2 porque altera la tabla que v2 crea.
            if current < 3:
                for stmt in _DDL_V3_ALTER:
                    try:
                        conn.execute(stmt)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise

            # v4: sello de instalacion. COMPATIBILIDAD HACIA ATRAS -- una base
            # que YA tiene usuarios (p.ej. administradores creados por la CLI
            # antes de que existiese esta pantalla) queda con el bootstrap
            # CERRADO, no abierto. Abrirlo seria regalar una puerta anonima de
            # creacion de administrador a toda instalacion ya desplegada.
            if current < 4:
                for stmt in _DDL_V4_CREATE:
                    conn.execute(stmt)
                ya_hay_usuarios = conn.execute(
                    "SELECT COUNT(*) FROM users"
                ).fetchone()[0] > 0
                if ya_hay_usuarios:
                    conn.execute(
                        "INSERT OR IGNORE INTO install_state (key, value, set_at) "
                        "VALUES (?, 'true', ?)",
                        (BOOTSTRAP_KEY, _utcnow()),
                    )

            # v5 (M-2/M-3): acceso por juego y juego activo por sesion. NO se
            # rellena `workspace_access` a partir de nada: con un solo juego
            # nadie necesita fila, y el paso a varios juegos escribe el acceso
            # heredado en su momento (`authz.juegos.asegurar_acceso_heredado`).
            #
            # Se aplica por EXISTENCIA de los objetos, no por `current < 5`:
            # ver `_faltan_objetos_v5` (orden de fusion con la v6 del
            # narrador). Los dos pasos son idempotentes.
            if not _tiene_columna(conn, "sessions", "active_workspace"):
                for stmt in _DDL_V5_ALTER:
                    try:
                        conn.execute(stmt)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise
            if not _tiene_tabla(conn, "workspace_access"):
                for stmt in _DDL_V5_CREATE:
                    conn.execute(stmt)

            # v6 (R-2): rol en la partida. Va DESPUES de v2, que crea la tabla.
            # (v5 es de M-1, PR #307: ver `_DDL_V6_ALTER`.)
            #
            # Se aplica por EXISTENCIA del objeto, no por numero de version: si
            # a `partida_access` le falta la columna `role`, se anade, venga la
            # base de la version que venga. Asi el paso es correcto en cualquier
            # orden de fusion con M-1: una base sellada por M-1 en v5 (o en la
            # version que le toque) sin la columna la recibe igual.
            if not _tiene_columna(conn, "partida_access", "role"):
                for stmt in _DDL_V6_ALTER:
                    try:
                        conn.execute(stmt)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise

            conn.execute(
                "INSERT OR REPLACE INTO schema_version (version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, _utcnow()),
            )
            conn.commit()
            conn.close()
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def ensure_migrated(db_path: Optional[Path] = None) -> None:
    """Comprueba el rango de esquema soportado y migra si hace falta.

    ALCANCE EXACTO: esto cubre el ARRANQUE. Es el punto por el que pasan el
    startup del visor, el middleware, los routers y la CLI antes de servir
    nada, así que un proceso no llega a atender peticiones sobre una base fuera
    de rango. Lo que NO es: una puerta en el acceso a datos. `get_conn()` no la
    llama (ver su docstring y el coste medido), de modo que un entrypoint nuevo
    que abra conexiones sin pasar por aquí la rodea. La garantía es «ningún
    proceso arranca fuera de rango», no «ningún acceso ocurre fuera de rango».

    Antes, `if v < SCHEMA_VERSION: migrate()` significaba que una base con
    versión SUPERIOR (código N-1 sobre datos N) simplemente seguía adelante en
    silencio, sirviendo con controles que no conoce. Ahora levanta
    `SchemaCompatibilityError`: el proceso se niega a arrancar.
    """
    from app.auth import schema_compat  # import diferido: evita ciclo

    path = db_path or _db_path()
    schema_compat.assert_compatible(path)  # fuera de rango o desconocida -> raise
    conn = _connect(path)
    v = _current_version(conn)
    faltan = _faltan_objetos(conn)
    conn.close()
    if v < SCHEMA_VERSION or faltan:
        migrate(path)


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _utcnow() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def _parse_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:  # None o string vacío (p.ej. locked_until="" al desbloquear)
        return None
    return datetime.fromisoformat(s)


def _row_to_user(row: sqlite3.Row) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        display_name=row["display_name"],
        password_hash=row["password_hash"],
        role=row["role"],
        is_active=bool(row["is_active"]),
        must_change_password=bool(row["must_change_password"]),
        created_at=_parse_dt(row["created_at"]),
        updated_at=_parse_dt(row["updated_at"]),
        last_login_at=_parse_dt(row["last_login_at"]),
        failed_login_count=row["failed_login_count"],
        locked_until=_parse_dt(row["locked_until"]),
        created_by=row["created_by"],
    )


def _row_to_session(row: sqlite3.Row) -> Session:
    keys = row.keys()
    return Session(
        id=row["id"],
        user_id=row["user_id"],
        session_hash=row["session_hash"],
        created_at=_parse_dt(row["created_at"]),
        expires_at=_parse_dt(row["expires_at"]),
        last_seen_at=_parse_dt(row["last_seen_at"]),
        revoked_at=_parse_dt(row["revoked_at"]),
        ip_hash=row["ip_hash"],
        user_agent_hash=row["user_agent_hash"],
        # Columna añadida en v2: ausente si la conexión ve una DB aún no
        # migrada (no debería ocurrir tras ensure_migrated, pero es fail-safe).
        active_partida=row["active_partida"] if "active_partida" in keys else None,
        # Columna de v5 (M-3). Mismo trato que la de v2.
        active_workspace=row["active_workspace"] if "active_workspace" in keys else None,
    )


def _row_to_partida_access(row: sqlite3.Row) -> PartidaAccess:
    return PartidaAccess(
        id=row["id"],
        user_id=row["user_id"],
        workspace=row["workspace"],
        partida_id=row["partida_id"],
        granted_by=row["granted_by"],
        granted_at=_parse_dt(row["granted_at"]),
        max_visible_session=(
            row["max_visible_session"] if "max_visible_session" in row.keys() else None
        ),
        character_id=row["character_id"] if "character_id" in row.keys() else None,
        # R-2: lo que no sea literalmente `narrador` se presenta como jugador,
        # que es también lo que lee la autorización (`partida_role`).
        role=(
            ROL_NARRADOR
            if "role" in row.keys() and row["role"] == ROL_NARRADOR
            else ROL_JUGADOR
        ),
    )


# ---------------------------------------------------------------------------
# Identidad de la base (device/inode) — sanitizada, sin secretos
# ---------------------------------------------------------------------------

def db_identity(db_path: Optional[Path] = None) -> dict:
    """Identidad sanitizada de la base: ruta canónica, device, inode, schema.

    Sirve para demostrar que login, cambio de contraseña y CLI operan sobre el
    MISMO fichero físico. No expone usuarios, hashes ni tokens.
    """
    path = (db_path or _db_path()).resolve()
    info: dict = {
        "path": str(path),
        "exists": path.exists(),
        "device": None,
        "inode": None,
        "size": None,
        "schema_version": None,
    }
    if path.exists():
        st = path.stat()
        info["device"] = st.st_dev
        info["inode"] = st.st_ino
        info["size"] = st.st_size
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
            info["schema_version"] = row[0] if row else None
            conn.close()
        except Exception:
            info["schema_version"] = "error"
    return info


def verify_persisted_password(db_path: Path, user_id: int, password: str) -> bool:
    """Verifica un password contra el hash YA PERSISTIDO, con una conexión NUEVA.

    Se usa justo después de un cambio de contraseña (web o CLI): si el hash que
    quedó en disco no verifica el password todavía en memoria, el cambio NO debe
    declararse exitoso. Nunca registra el password.
    """
    from app.auth.passwords import verify_password

    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return False
        return verify_password(password, row["password_hash"])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CRUD de usuarios
# ---------------------------------------------------------------------------

def insert_user_row(
    conn: sqlite3.Connection,
    username: str,
    display_name: str,
    password_hash: str,
    role: str = "viewer",
    must_change_password: bool = False,
    created_by: Optional[str] = None,
) -> int:
    """Inserta la fila de usuario SIN commit y devuelve su id.

    Existe para que el alta del primer administrador pueda ocurrir DENTRO de la
    misma transaccion que sella el bootstrap, sin abrir un segundo sistema de
    usuarios: es exactamente el INSERT que usa `create_user`.
    """
    now = _utcnow()
    cur = conn.execute(
        """
        INSERT INTO users
            (username, display_name, password_hash, role, is_active, must_change_password,
             created_at, updated_at, failed_login_count, created_by)
        VALUES (?, ?, ?, ?, 1, ?, ?, ?, 0, ?)
        """,
        (username, display_name, password_hash, role, int(must_change_password), now, now, created_by),
    )
    return int(cur.lastrowid)


def create_user(
    conn: sqlite3.Connection,
    username: str,
    display_name: str,
    password_hash: str,
    role: str = "viewer",
    must_change_password: bool = False,
    created_by: Optional[str] = None,
) -> User:
    user_id = insert_user_row(
        conn, username=username, display_name=display_name,
        password_hash=password_hash, role=role,
        must_change_password=must_change_password, created_by=created_by,
    )
    conn.commit()
    return get_user_by_id(conn, user_id)


def get_user_by_id(conn: sqlite3.Connection, user_id: int) -> Optional[User]:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def get_user_by_username(conn: sqlite3.Connection, username: str) -> Optional[User]:
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return _row_to_user(row) if row else None


def list_users(conn: sqlite3.Connection) -> list[User]:
    rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
    return [_row_to_user(r) for r in rows]


def update_user(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    display_name: Optional[str] = None,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    must_change_password: Optional[bool] = None,
    password_hash: Optional[str] = None,
    last_login_at: Optional[str] = None,
    failed_login_count: Optional[int] = None,
    locked_until: Optional[str] = None,
) -> Optional[User]:
    fields: list[str] = ["updated_at = ?"]
    values: list = [_utcnow()]
    if display_name is not None:
        fields.append("display_name = ?")
        values.append(display_name)
    if role is not None:
        fields.append("role = ?")
        values.append(role)
    if is_active is not None:
        fields.append("is_active = ?")
        values.append(int(is_active))
    if must_change_password is not None:
        fields.append("must_change_password = ?")
        values.append(int(must_change_password))
    if password_hash is not None:
        fields.append("password_hash = ?")
        values.append(password_hash)
    if last_login_at is not None:
        fields.append("last_login_at = ?")
        values.append(last_login_at)
    if failed_login_count is not None:
        fields.append("failed_login_count = ?")
        values.append(failed_login_count)
    if locked_until is not None:
        # "" significa "sin bloqueo": se persiste como NULL real, no como
        # cadena vacía, para que la columna tenga un único valor de desbloqueo.
        fields.append("locked_until = ?")
        values.append(locked_until or None)
    values.append(user_id)
    conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)
    conn.commit()
    return get_user_by_id(conn, user_id)


def count_active_admins(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1"
    ).fetchone()
    return row[0] if row else 0


# ---------------------------------------------------------------------------
# CRUD de sesiones
# ---------------------------------------------------------------------------

def create_session(
    conn: sqlite3.Connection,
    user_id: int,
    session_hash: str,
    expires_at: str,
    ip_hash: Optional[str] = None,
    user_agent_hash: Optional[str] = None,
) -> Session:
    now = _utcnow()
    cur = conn.execute(
        """
        INSERT INTO sessions
            (user_id, session_hash, created_at, expires_at, last_seen_at, ip_hash, user_agent_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, session_hash, now, expires_at, now, ip_hash, user_agent_hash),
    )
    conn.commit()
    return get_session_by_id(conn, cur.lastrowid)


def get_session_by_id(conn: sqlite3.Connection, session_id: int) -> Optional[Session]:
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return _row_to_session(row) if row else None


def get_session_by_hash(conn: sqlite3.Connection, session_hash: str) -> Optional[Session]:
    row = conn.execute(
        "SELECT * FROM sessions WHERE session_hash = ?", (session_hash,)
    ).fetchone()
    return _row_to_session(row) if row else None


def update_session_last_seen(conn: sqlite3.Connection, session_id: int) -> None:
    conn.execute(
        "UPDATE sessions SET last_seen_at = ? WHERE id = ?",
        (_utcnow(), session_id),
    )
    conn.commit()


def revoke_session(conn: sqlite3.Connection, session_id: int) -> None:
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE id = ?",
        (_utcnow(), session_id),
    )
    conn.commit()


def revoke_sessions_for_user(conn: sqlite3.Connection, user_id: int) -> int:
    now = _utcnow()
    cur = conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (now, user_id),
    )
    conn.commit()
    return cur.rowcount


def cleanup_expired_sessions(conn: sqlite3.Connection) -> int:
    now = _utcnow()
    cur = conn.execute(
        "DELETE FROM sessions WHERE expires_at < ? AND revoked_at IS NOT NULL",
        (now,),
    )
    conn.commit()
    return cur.rowcount


# ---------------------------------------------------------------------------
# CRUD de auditoría
# ---------------------------------------------------------------------------

def log_audit_event(
    conn: sqlite3.Connection,
    event_type: str,
    result: str,
    *,
    user_id: Optional[int] = None,
    username_snapshot: Optional[str] = None,
    route: Optional[str] = None,
    method: Optional[str] = None,
    ip_hash: Optional[str] = None,
    user_agent_hash: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> None:
    conn.execute(
        """
        INSERT INTO audit_events
            (created_at, user_id, username_snapshot, event_type, result,
             route, method, ip_hash, user_agent_hash, metadata_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _utcnow(),
            user_id,
            username_snapshot,
            event_type,
            result,
            route,
            method,
            ip_hash,
            user_agent_hash,
            json.dumps(metadata, ensure_ascii=False) if metadata else None,
        ),
    )
    conn.commit()


def list_audit_events(
    conn: sqlite3.Connection,
    *,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    event_type: Optional[str] = None,
    result: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> list[AuditEvent]:
    where: list[str] = []
    params: list = []
    if user_id is not None:
        where.append("user_id = ?")
        params.append(user_id)
    if username is not None:
        where.append("username_snapshot = ?")
        params.append(username)
    if event_type is not None:
        where.append("event_type = ?")
        params.append(event_type)
    if result is not None:
        where.append("result = ?")
        params.append(result)
    if date_from is not None:
        where.append("created_at >= ?")
        params.append(date_from)
    if date_to is not None:
        where.append("created_at <= ?")
        params.append(date_to)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    params += [limit, offset]
    rows = conn.execute(
        f"SELECT * FROM audit_events {clause} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        params,
    ).fetchall()
    return [_row_to_audit(r) for r in rows]


def count_audit_events(
    conn: sqlite3.Connection,
    *,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    event_type: Optional[str] = None,
    result: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> int:
    where: list[str] = []
    params: list = []
    if user_id is not None:
        where.append("user_id = ?")
        params.append(user_id)
    if username is not None:
        where.append("username_snapshot = ?")
        params.append(username)
    if event_type is not None:
        where.append("event_type = ?")
        params.append(event_type)
    if result is not None:
        where.append("result = ?")
        params.append(result)
    if date_from is not None:
        where.append("created_at >= ?")
        params.append(date_from)
    if date_to is not None:
        where.append("created_at <= ?")
        params.append(date_to)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    row = conn.execute(f"SELECT COUNT(*) FROM audit_events {clause}", params).fetchone()
    return row[0] if row else 0


# ---------------------------------------------------------------------------
# M5a: partida activa de sesión + asignaciones usuario->partida
# ---------------------------------------------------------------------------

def set_session_active_partida(
    conn: sqlite3.Connection, session_id: int, partida_id: Optional[str]
) -> None:
    """Fija (o limpia, con None) la partida activa de una sesión.

    Una cadena en blanco NO es una partida: se normaliza a None (capa juego),
    para que `""` nunca llegue a `allowed_partida_ids` como si fuese un id.
    """
    if isinstance(partida_id, str) and not partida_id.strip():
        partida_id = None
    conn.execute(
        "UPDATE sessions SET active_partida = ? WHERE id = ?",
        (partida_id, session_id),
    )
    conn.commit()


def grant_partida_access(
    conn: sqlite3.Connection,
    user_id: int,
    workspace: str,
    partida_id: str,
    granted_by: Optional[str] = None,
    max_visible_session: Optional[int] = None,
    character_id: Optional[str] = None,
    role: str = ROL_JUGADOR,
) -> PartidaAccess:
    """Concede a un usuario acceso a una partida. Idempotente (INSERT OR IGNORE).

    R-2: ``role`` es el rol de esa persona EN ESTA partida (``jugador`` o
    ``narrador``). Como el tope y el personaje, reconceder DECLARA el estado
    completo: reconceder sin decir ``narrador`` deja la concesión como jugador.

    `max_visible_session` y `character_id` son parte de la concesion, no
    decorado: sin ellos la regla de sesion de revelacion no se evalua y
    `knows()` devuelve siempre False. Se anadieron al esquema (v3) y al lector
    antes que aqui, y durante un tiempo NADIE los escribia: la barrera existia,
    estaba probada, y no se aplicaba a ninguna peticion real. Es el mismo
    defecto que se venia persiguiendo, un nivel mas abajo -- por eso hay ahora
    una prueba que exige un productor real para cada campo que el motor consume.
    """
    now = _utcnow()
    if max_visible_session is not None:
        if isinstance(max_visible_session, bool) or not isinstance(max_visible_session, int) \
                or max_visible_session < 0:
            raise ValueError(
                f"max_visible_session invalido: {max_visible_session!r}; "
                "debe ser un entero no negativo o None (sin tope)"
            )
    if character_id is not None and (not isinstance(character_id, str) or not character_id.strip()):
        raise ValueError(f"character_id invalido: {character_id!r}")
    if role not in ROLES_EN_PARTIDA:
        raise ValueError(
            f"rol en la partida invalido: {role!r}; debe ser uno de {ROLES_EN_PARTIDA}"
        )
    conn.execute(
        """
        INSERT OR IGNORE INTO partida_access
            (user_id, workspace, partida_id, granted_by, granted_at,
             max_visible_session, character_id, role)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, workspace, partida_id, granted_by, now,
         max_visible_session, character_id, role),
    )
    # INSERT OR IGNORE no actualiza una concesion ya existente, y la progresion
    # de campana CAMBIA con cada sesion jugada: sin esto, subir el tope no
    # tendria efecto y el operador creeria haberlo subido.
    # `COALESCE` conservaba el valor anterior cuando se pasaba None, asi que la
    # concesion de personaje NO SE PODIA REVOCAR desde el panel: un operador que
    # reconcedia dejando el campo en blanco creia haberlo quitado y no lo habia
    # quitado. Y `active_character` salta la regla de nivel, o sea que lo que
    # sobrevivia era un bypass invisible en la interfaz. Ahora el UPDATE fija
    # exactamente lo que se declara: reconceder es declarar el estado completo.
    conn.execute(
        "UPDATE partida_access SET max_visible_session = ?, character_id = ?, role = ? "
        "WHERE user_id = ? AND workspace = ? AND partida_id = ?",
        (max_visible_session, character_id, role, user_id, workspace, partida_id),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM partida_access WHERE user_id = ? AND workspace = ? AND partida_id = ?",
        (user_id, workspace, partida_id),
    ).fetchone()
    return _row_to_partida_access(row)


def revoke_partida_access(conn: sqlite3.Connection, access_id: int) -> bool:
    cur = conn.execute("DELETE FROM partida_access WHERE id = ?", (access_id,))
    conn.commit()
    return cur.rowcount > 0


def list_partida_access(
    conn: sqlite3.Connection,
    *,
    user_id: Optional[int] = None,
    workspace: Optional[str] = None,
) -> list[PartidaAccess]:
    where: list[str] = []
    params: list = []
    if user_id is not None:
        where.append("user_id = ?")
        params.append(user_id)
    if workspace is not None:
        where.append("workspace = ?")
        params.append(workspace)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT * FROM partida_access {clause} ORDER BY workspace, partida_id", params
    ).fetchall()
    return [_row_to_partida_access(r) for r in rows]


def user_allowed_partidas(
    conn: sqlite3.Connection, user_id: int, workspace: Optional[str] = None
) -> list[str]:
    """Partidas que un usuario puede seleccionar (asignadas por un admin)."""
    return [a.partida_id for a in list_partida_access(conn, user_id=user_id, workspace=workspace)]


def partida_progress(
    conn: sqlite3.Connection, user_id: int, workspace: str, partida_id: str
) -> tuple[Optional[int], Optional[str]]:
    """Progresión de campaña de esa concesión: ``(max_visible_session, character_id)``.

    Es la fuente SERVIDOR del tope de sesión (T2). Nunca llega del cliente: un
    ``?max_visible_session=99`` dejaría que el propio protegido levantara la
    barrera.

    **La ausencia de tope declarado NO significa "sin tope": significa 0.**
    Esto se corrigio tras el quinto dictamen. El arreglo anterior anadio el
    escritor pero lo dejo OPT-IN: `NULL` seguia valiendo "sin limite", y un
    `ALTER TABLE ADD COLUMN` deja a NULL todas las concesiones anteriores --
    justo las que motivaron el hallazgo. La barrera solo actuaba si el operador
    se acordaba de rellenar un campo opcional del formulario.

    Es la misma regla que ya rige el ambito: una propiedad ausente nunca se
    interpreta como el permiso mas amplio. Quien deba ver material no revelado
    lo obtiene por una capacidad EXPLICITA (`can_view_future`, que ya tienen
    reviewer y admin), no por un hueco en una tabla.
    """
    row = conn.execute(
        "SELECT max_visible_session, character_id FROM partida_access "
        "WHERE user_id = ? AND workspace = ? AND partida_id = ?",
        (user_id, workspace, partida_id),
    ).fetchone()
    if row is None:
        # Sin fila de concesion no hay progresion que declarar: 0, no "sin tope".
        return 0, None
    tope = row["max_visible_session"]
    if tope is None or isinstance(tope, bool) or not isinstance(tope, int) or tope < 0:
        # Ausente, NULL heredado de la migracion, o corrupto: el tope mas
        # restrictivo. Un dato que no se puede leer no puede abrir nada.
        tope = 0
    pj = row["character_id"]
    if not isinstance(pj, str) or not pj.strip():
        pj = None
    return tope, pj


def partida_role(
    conn: sqlite3.Connection, user_id: int, workspace: str, partida_id: str
) -> str:
    """Rol de esa persona EN ESA partida (R-2): ``narrador`` o ``jugador``.

    Solo devuelve ``narrador`` si la concesión de ESA terna
    ``(usuario, workspace, partida)`` lo dice LITERALMENTE. Sin fila, con NULL,
    con un valor desconocido o corrupto: ``jugador``. Un dato que no se puede
    leer no concede el rol que más ve (la regla de `partida_progress`).
    """
    row = conn.execute(
        "SELECT role FROM partida_access "
        "WHERE user_id = ? AND workspace = ? AND partida_id = ?",
        (user_id, workspace, partida_id),
    ).fetchone()
    if row is None:
        return ROL_JUGADOR
    return ROL_NARRADOR if row["role"] == ROL_NARRADOR else ROL_JUGADOR


def set_partida_role(conn: sqlite3.Connection, access_id: int, role: str) -> bool:
    """Cambia SOLO el rol de una concesión existente (R-2).

    No toca el tope ni el personaje: cambiar quién narra no es reconceder.
    Devuelve False si la concesión no existe.
    """
    if role not in ROLES_EN_PARTIDA:
        raise ValueError(
            f"rol en la partida invalido: {role!r}; debe ser uno de {ROLES_EN_PARTIDA}"
        )
    cur = conn.execute(
        "UPDATE partida_access SET role = ? WHERE id = ?", (role, access_id)
    )
    conn.commit()
    return cur.rowcount > 0


def partida_exists(conn: sqlite3.Connection, workspace: str, partida_id: str) -> bool:
    """¿Existe esa partida como asignación de algún usuario EN ESE WORKSPACE?

    Es la única definición de "partida conocida" que tiene el visor hoy (no hay
    catálogo de partidas). Sirve para que un admin no pueda activar una partida
    inventada por error tipográfico.

    CORTE 1. La consulta filtraba SÓLO por `partida_id`, y esa omisión convertía
    la promesa de este docstring en falsa: una concesión en un workspace
    cualquiera —incluido uno inventado y tecleado a mano en `/admin/partidas`—
    hacía «existir» ese `partida_id` en TODOS los workspaces, el real incluido.
    La unidad de existencia es el PAR `(workspace, partida_id)`.

    El parámetro `workspace` va POSICIONALMENTE ANTES que `partida_id` a
    propósito: un llamante que no se haya actualizado falla con `TypeError`, no
    pasa un `partida_id` como si fuera un workspace y devuelve `False` en
    silencio. Un fail-closed mudo aquí sería indistinguible de la guarda
    funcionando.

    Esta función responde por la TABLA. Quién es un workspace canónico lo decide
    `app.authz.existencia`, que es el sitio por el que entran los tres
    consumidores; no la llames directamente desde un router.
    """
    if not isinstance(workspace, str) or not workspace.strip():
        return False
    if not isinstance(partida_id, str) or not partida_id.strip():
        return False
    row = conn.execute(
        "SELECT 1 FROM partida_access WHERE workspace = ? AND partida_id = ? LIMIT 1",
        (workspace.strip(), partida_id.strip()),
    ).fetchone()
    return row is not None


def get_partida_access_by_id(conn: sqlite3.Connection, access_id: int) -> Optional[PartidaAccess]:
    row = conn.execute("SELECT * FROM partida_access WHERE id = ?", (access_id,)).fetchone()
    return _row_to_partida_access(row) if row else None


# ---------------------------------------------------------------------------
# v5 (M-2/M-3): acceso por juego + juego activo de la sesion
# ---------------------------------------------------------------------------

def set_session_active_workspace(
    conn: sqlite3.Connection, session_id: int, workspace: Optional[str]
) -> None:
    """Fija (o limpia, con None) el juego activo de una sesion.

    Cambiar de juego LIMPIA la partida activa en la MISMA escritura: una
    partida es de un juego, y dejarla puesta al cambiar de juego seria pedir a
    la re-verificacion que la busque en un juego que no es el suyo (M-3).
    """
    if isinstance(workspace, str) and not workspace.strip():
        workspace = None
    conn.execute(
        "UPDATE sessions SET active_workspace = ?, active_partida = NULL WHERE id = ?",
        (workspace, session_id),
    )
    conn.commit()


def _row_to_workspace_access(row: sqlite3.Row) -> WorkspaceAccess:
    return WorkspaceAccess(
        id=row["id"],
        user_id=row["user_id"],
        workspace=row["workspace"],
        enabled=bool(row["enabled"]),
        granted_by=row["granted_by"],
        granted_at=_parse_dt(row["granted_at"]),
    )


def list_workspace_access(
    conn: sqlite3.Connection,
    *,
    user_id: Optional[int] = None,
    workspace: Optional[str] = None,
) -> list[WorkspaceAccess]:
    """Las concesiones de juego (habilitadas y retiradas), por usuario y juego."""
    where: list[str] = []
    params: list = []
    if user_id is not None:
        where.append("user_id = ?")
        params.append(user_id)
    if workspace is not None:
        where.append("workspace = ?")
        params.append(workspace)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT * FROM workspace_access {clause} ORDER BY user_id, workspace", params
    ).fetchall()
    return [_row_to_workspace_access(r) for r in rows]


def set_workspace_access(
    conn: sqlite3.Connection,
    user_id: int,
    workspace: str,
    *,
    enabled: bool,
    granted_by: Optional[str] = None,
) -> WorkspaceAccess:
    """Concede (`enabled=True`) o RETIRA (`enabled=False`) un juego a un usuario.

    La retirada NO borra la fila: una fila con `enabled=0` es una decision
    explicita del administrador, y es lo que impide que una regla implicita
    (las partidas del usuario, o el juego por defecto) se lo vuelva a dar.
    """
    if not isinstance(workspace, str) or not workspace.strip():
        raise ValueError("set_workspace_access exige un workspace no vacio")
    ws = workspace.strip()
    now = _utcnow()
    conn.execute(
        """
        INSERT INTO workspace_access (user_id, workspace, enabled, granted_by, granted_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id, workspace) DO UPDATE SET
            enabled = excluded.enabled,
            granted_by = excluded.granted_by,
            granted_at = excluded.granted_at
        """,
        (user_id, ws, 1 if enabled else 0, granted_by, now),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM workspace_access WHERE user_id = ? AND workspace = ?",
        (user_id, ws),
    ).fetchone()
    return _row_to_workspace_access(row)


#: Clave de `install_state` que deja escrito que el ACCESO HEREDADO ya se
#: convirtio en concesiones explicitas, y de que juego (`sembrar_acceso_heredado`).
CLAVE_ACCESO_HEREDADO = "acceso_heredado_por_juego"

#: Quien firma esas concesiones (`granted_by`) y su auditoria.
ACTOR_ACCESO_HEREDADO = "sistema: acceso heredado al pasar a varios juegos"


#: Clave de `install_state` con el MOMENTO en que esta instalacion tuvo varios
#: juegos por primera vez (`marcar_varios_juegos`). El acceso heredado solo se
#: escribe a los usuarios creados ANTES de ese momento.
CLAVE_VARIOS_JUEGOS_DESDE = "varios_juegos_desde"


def varios_juegos_desde(conn: sqlite3.Connection) -> Optional[str]:
    """Cuando se vio por primera vez mas de un juego, o `None` si nunca."""
    row = conn.execute(
        "SELECT value FROM install_state WHERE key = ?", (CLAVE_VARIOS_JUEGOS_DESDE,)
    ).fetchone()
    return row["value"] if row is not None else None


def marcar_varios_juegos(conn: sqlite3.Connection) -> str:
    """Deja escrito, UNA vez, el momento en que hay varios juegos. Devuelve el sello.

    Es lo que separa a «los usuarios que ya existian cuando la instalacion
    tenia un solo juego» (heredan su juego) de los creados despues (solo
    tienen lo que se les conceda). Se escribe aunque el juego por defecto no
    este declarado: un usuario creado mientras tanto, por ejemplo solo para B,
    no puede recibir A cuando se declare. No confirma una transaccion ajena.
    """
    ya = varios_juegos_desde(conn)
    if ya is not None:
        return ya
    if conn.in_transaction:
        raise RuntimeError("marcar_varios_juegos: hay una transaccion abierta")
    conn.execute(
        "INSERT OR IGNORE INTO install_state (key, value, set_at) VALUES (?, ?, ?)",
        (CLAVE_VARIOS_JUEGOS_DESDE, _utcnow(), _utcnow()),
    )
    conn.commit()
    return varios_juegos_desde(conn)


def acceso_heredado_sembrado(conn: sqlite3.Connection) -> Optional[str]:
    """El juego cuyo acceso heredado ya se dejo escrito, o `None` si aun no."""
    row = conn.execute(
        "SELECT value FROM install_state WHERE key = ?", (CLAVE_ACCESO_HEREDADO,)
    ).fetchone()
    return row["value"] if row is not None else None


def sembrar_acceso_heredado(
    conn: sqlite3.Connection, workspace: str, evento: str, desde: str
) -> list[str]:
    """M-2: convierte en CONCESION ESCRITA el acceso que cada usuario tenia sin fila.

    Con un solo juego, todo usuario lo ve sin concesion (como antes de M-1). Al
    pasar a varios juegos solo cuenta lo concedido (USR §4: juegos del
    despliegue ∩ concesiones habilitadas), asi que quien ya trabajaba con ese
    juego lo conservaria solo si alguien lo escribe: esto lo escribe.

    * Una fila `enabled=1` de `workspace` para cada usuario CREADO ANTES de
      `desde` (el momento en que hubo varios juegos, `marcar_varios_juegos`)
      que no tiene ninguna fila de ese juego (una retirada explicita se
      respeta: no se reescribe). Un usuario creado despues no hereda nada:
      dado de alta solo para B, no recibe A aunque el juego por defecto se
      declare mas tarde. Tambien a los administradores que ya existian: hoy
      ven todos los juegos por su rol, y si un dia dejan de serlo conservan
      el que ya tenian.
    * Un evento de auditoria `evento` por cada concesion escrita.
    * El sello `CLAVE_ACCESO_HEREDADO` con el juego.

    Todo en UNA transaccion: o queda escrito entero o no queda nada, y se
    vuelve a intentar en la siguiente peticion. IDEMPOTENTE: con el sello ya
    puesto no hace nada, y dos procesos a la vez no duplican ni filas
    (`UNIQUE(user_id, workspace)`) ni auditoria (`BEGIN IMMEDIATE`).
    Devuelve los nombres de usuario a los que se escribio la concesion.
    """
    if not isinstance(workspace, str) or not workspace.strip():
        raise ValueError("sembrar_acceso_heredado exige un juego")
    if not isinstance(desde, str) or not desde:
        raise ValueError("sembrar_acceso_heredado exige el momento de varios juegos")
    ws = workspace.strip()
    if conn.in_transaction:
        # No se cierra una transaccion AJENA: confirmarla aqui convertiria
        # trabajo a medias de quien llama en definitivo. Se deja para la
        # siguiente peticion, que llega sin transaccion abierta.
        raise RuntimeError("sembrar_acceso_heredado: hay una transaccion abierta")
    conn.execute("BEGIN IMMEDIATE")
    try:
        if acceso_heredado_sembrado(conn) is not None:
            conn.rollback()
            return []
        now = _utcnow()
        candidatos = conn.execute(
            """
            SELECT u.id, u.username FROM users u
            WHERE u.created_at < ?
              AND NOT EXISTS (SELECT 1 FROM workspace_access w
                              WHERE w.user_id = u.id AND w.workspace = ?)
            ORDER BY u.id
            """,
            (desde, ws),
        ).fetchall()
        escritos: list[str] = []
        for fila in candidatos:
            cur = conn.execute(
                "INSERT OR IGNORE INTO workspace_access "
                "(user_id, workspace, enabled, granted_by, granted_at) VALUES (?, ?, 1, ?, ?)",
                (fila["id"], ws, ACTOR_ACCESO_HEREDADO, now),
            )
            if cur.rowcount != 1:
                continue
            escritos.append(fila["username"])
            conn.execute(
                """
                INSERT INTO audit_events
                    (created_at, user_id, username_snapshot, event_type, result,
                     route, method, ip_hash, user_agent_hash, metadata_json)
                VALUES (?, NULL, ?, ?, 'success', NULL, NULL, NULL, NULL, ?)
                """,
                (now, ACTOR_ACCESO_HEREDADO, evento, json.dumps({
                    "target_user": fila["username"], "workspace": ws,
                    "motivo": "acceso heredado: ya trabajaba con este juego "
                              "cuando la instalacion tenia uno solo",
                }, ensure_ascii=False)),
            )
        conn.execute(
            "INSERT INTO install_state (key, value, set_at) VALUES (?, ?, ?)",
            (CLAVE_ACCESO_HEREDADO, ws, now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return escritos


def _row_to_audit(row: sqlite3.Row) -> AuditEvent:
    return AuditEvent(
        id=row["id"],
        created_at=_parse_dt(row["created_at"]),
        user_id=row["user_id"],
        username_snapshot=row["username_snapshot"],
        event_type=row["event_type"],
        result=row["result"],
        route=row["route"],
        method=row["method"],
        ip_hash=row["ip_hash"],
        user_agent_hash=row["user_agent_hash"],
        metadata_json=row["metadata_json"],
    )
