import os
import sys
from pathlib import Path

import pytest

VIEWER_ROOT = Path(__file__).resolve().parents[1]
if str(VIEWER_ROOT) not in sys.path:
    sys.path.insert(0, str(VIEWER_ROOT))

# En corrida combinada (data-engine + viewer), pytest carga data-engine/app
# primero y lo registra en sys.modules['app']. Cuando llega a colectar los
# tests del viewer, la importación top-level `from app.main import app`
# resuelve contra el 'app' cacheado de data-engine en lugar del viewer.
# Limpiamos todos los submodulos de 'app' de data-engine para forzar la
# resolución correcta desde VIEWER_ROOT/app.
_viewer_app = VIEWER_ROOT / 'app'
_stale = [
    mod_name for mod_name, mod in list(sys.modules.items())
    if mod_name == 'app' or mod_name.startswith('app.')
    if not (hasattr(mod, '__file__') and mod.__file__
            and str(_viewer_app) in str(mod.__file__))
]
for _mod_name in _stale:
    sys.modules.pop(_mod_name, None)

# Debe fijarse antes de que algo importe app.config / app.deps (Settings se
# construye con lru_cache, así que el primer valor leído es el que queda).
os.environ.setdefault("S9K_GRAPH_PROVIDER", "mock")
os.environ.setdefault("S9K_DEFAULT_WORKSPACE", "leyenda")
os.environ.setdefault(
    "S9K_SAMPLE_GRAPH_PATH", str(VIEWER_ROOT / "examples" / "sample_graph.json")
)
# Secreto CSRF fuerte por defecto para los tests: sin él, cualquier test que
# active auth y arranque la app (enforce_auth_security) abortaría por "secreto
# por defecto". Los tests del validador de secreto crean su propia config.
import secrets as _secrets  # noqa: E402
os.environ.setdefault("S9K_CSRF_SECRET", _secrets.token_urlsafe(48))
# Desde el corte "instalación cerrada de fábrica", S9K_AUTH_ENABLED por
# defecto en PRODUCTO es `true`. La suite existente es, a propósito, el
# "laboratorio" al que la regla del corte le reserva `false` como opt-out
# EXPLÍCITO: cientos de tests de este árbol se escribieron asumiendo el
# comportamiento anónimo previo y no son el objeto de este corte (que es
# `tests/test_instalacion_cerrada_fabrica.py`, cuyo fixture retira
# explícitamente este valor para medir el default real del producto). Fijarlo
# aquí evita que el primer test que dispare `get_auth_settings()` congele
# `true` en el `lru_cache` del proceso para el resto de la sesión.
os.environ.setdefault("S9K_AUTH_ENABLED", "false")
# El TestClient habla HTTP (http://testserver); una cookie Secure no se
# reenviaría, rompiendo el round-trip de la cookie CSRF de login. En el entorno
# de test desactivamos Secure por defecto; el test dedicado de "cookie Secure"
# lo activa explícitamente e inspecciona la cabecera Set-Cookie.
os.environ.setdefault("S9K_SESSION_SECURE", "false")
# Aceptacion automatica: SIN BUCLE en la suite. Un hilo que cada 20 s procesa
# las corridas completas escribiria decisiones en mitad de pruebas que miden
# otra cosa. Las pruebas de la politica llaman al servicio directamente
# (`test_aceptacion_automatica.py`). EXCEPCION DECLARADA de laboratorio: en
# producto el bucle esta encendido por omision.
os.environ.setdefault("S9K_ACEPTACION_AUTOMATICA_INTERVALO_SEGUNDOS", "0")


@pytest.fixture(autouse=True)
def _s9k_auth_enabled_linea_base_false():
    """Ancla `S9K_AUTH_ENABLED=false` en CADA test de este árbol, no sólo al
    importar el módulo.

    `os.environ.setdefault(...)` de arriba sólo fija el valor la PRIMERA vez
    que se importa `conftest`. Muchos tests activan auth temporalmente y
    "restauran" con `os.environ.pop("S9K_AUTH_ENABLED", None)`: eso BORRA la
    variable en vez de devolverla a `false`, y desde el corte "instalación
    cerrada de fábrica" el default de `AuthSettings` es `true`. Sin este
    ancla, el primer test que hiciera ese pop dejaría el resto de la SESIÓN
    con auth activada por defecto — exactamente lo que la mayoría de esta
    suite no espera (fue escrita contra el default previo, `false`).

    Al ser autouse y vivir en `conftest.py`, pytest lo ejecuta ANTES que los
    fixtures autouse/no-autouse del propio módulo de test, así que un test
    que necesite el default REAL del producto (sin este ancla) puede retirar
    la variable en su propio fixture — exactamente lo que hace
    `test_instalacion_cerrada_fabrica.py`.
    """
    from app.auth.config import get_auth_settings

    os.environ["S9K_AUTH_ENABLED"] = "false"
    get_auth_settings.cache_clear()
    yield
    get_auth_settings.cache_clear()


#: URL pública DECLARADA del entorno de tests (H-05 corte B). Dominio
#: reservado `.example` (RFC 2606): ni es un host real ni el placeholder.
URL_PUBLICA_DE_TESTS = "https://knowledge.tests.example"


@pytest.fixture(scope="session", autouse=True)
def _h05b_entorno_de_tests_declarado():
    """Declara EXPLÍCITAMENTE el entorno de tests de la frontera de host.

    El visor es fail-closed (H-05 corte B): sin `S9K_PUBLIC_BASE_URL` válida
    no arranca ni atiende peticiones, y `testserver` (el Host del
    `TestClient`) no figura en la lista de producción. Este fixture:

      1. declara la URL pública del entorno de tests (variable real, la misma
         autoridad que lee producción), y
      2. declara `testserver` como host EXTRA, por la costura de tests
         `app.public_host_middleware.HOSTS_EXTRA_DE_PRUEBAS`, la única vía
         por la que ese nombre llega a la lista.

    NO se deduce el modo test por hostname ni por ausencia de configuración.
    Los tests que miden la frontera real (`test_h05b_trusted_host.py`) retiran
    o sustituyen estos valores en su propio fixture.
    """
    from app import public_host_middleware

    # Ámbito de SESIÓN: los fixtures de módulo (p. ej. un servidor uvicorn o
    # un banco que monta la app) se crean ANTES que cualquier fixture de
    # función y también necesitan el entorno declarado.
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("S9K_PUBLIC_BASE_URL", URL_PUBLICA_DE_TESTS)
        mp.setattr(public_host_middleware, "HOSTS_EXTRA_DE_PRUEBAS", ("testserver",))
        yield


@pytest.fixture
def lector_por_dependencia():
    """Instala un LECTOR LEGÍTIMO sustituyendo las dependencias que SÍ muerden.

    LORE-ANÓNIMO-DENEGADO (V3 RC, 2026-08-14): las suites que piden sin
    autenticar dejan de recibir material, porque la capa juego ya no se concede
    por la ausencia de partida. Las que sólo comprueban la FORMA de una
    respuesta o de una pantalla necesitan un lector con derecho.

    Aquí se sustituyen `get_filtered_provider` y `get_visibility_scope`, que
    entran por `Depends` de verdad en los routers. NO se sustituye
    `get_visibility_context`: ése es el punto CONGELADO —`get_filtered_provider`
    lo llama como función normal— y sustituirlo es inerte, sale verde por no
    morder y ya produjo aquí cifras ciertas por no mirar.

    El contexto lo produce `build_viewer_context`, el productor único; no se
    fabrica un `ViewerContext` a mano.
    """
    from app.authz.context import build_viewer_context
    from app.authz.dependencies import get_filtered_provider, get_visibility_scope
    from app.authz.filtered_provider import PolicyFilteredProvider
    from app.authz.scope import VisibilityScope
    from app.config import get_settings
    from app.deps import get_provider

    instalados = []

    def instalar(app, *, role="reviewer", workspace=None):
        # B1 (USABLE-V1) · H-03: la revisión V3 COMPARA ya el workspace. Una
        # suite que mide la FORMA de la consola sobre material de otro
        # workspace (`alpha`, `bench-dev`...) tiene que instalar un lector CON
        # CONCESIÓN en ese workspace; antes pasaba porque no se comparaba.
        ctx = build_viewer_context(
            role=role, auth_enabled=True,
            default_workspace=workspace or get_settings().S9K_DEFAULT_WORKSPACE,
        )
        assert ctx.can_view_lore is True, (
            "el lector de este ayudante no tiene la llave de la capa juego: "
            "estaria instalando el mismo ambito que ya tiene el anonimo y las "
            "pruebas seguirian sin ejercer nada"
        )
        app.dependency_overrides[get_filtered_provider] = (
            lambda: PolicyFilteredProvider(get_provider(), ctx)
        )
        app.dependency_overrides[get_visibility_scope] = lambda: VisibilityScope(ctx)
        instalados.append(app)
        return ctx

    yield instalar

    for app in instalados:
        app.dependency_overrides.pop(get_filtered_provider, None)
        app.dependency_overrides.pop(get_visibility_scope, None)


@pytest.fixture
def cliente_lector(tmp_path):
    """Cliente HTTP de un LECTOR LEGÍTIMO: usuario real, sesión real, rol real.

    LORE-ANÓNIMO-DENEGADO (decisión del operador, V3 RC, 2026-08-14). Muchas
    suites de este visor pedían sin autenticar y recibían material: con
    `S9K_AUTH_ENABLED` apagado el contexto es anónimo, y hasta ahora el anónimo
    SÍ veía la capa juego porque la llave de la capa juego era, literalmente,
    NO TENER PARTIDA. Cerrada esa vía, un visitante sin principal no recibe
    nada, y esas suites —que no miden autorización sino la FORMA de la API y de
    las pantallas— se quedaban sin material que comprobar.

    Este ayudante les devuelve un lector con derecho: enciende la
    autenticación contra una `auth.db` temporal, crea el usuario con el rol que
    se pida y devuelve un `TestClient` con su cookie de sesión.

    Se autentica DE VERDAD en vez de inyectar un contexto a propósito: el punto
    de inyección de este visor está congelado (`get_filtered_provider` llama a
    `get_visibility_context` como función normal, no vía `Depends`), así que un
    contexto inyectado sería inerte y saldría verde por no morder.
    """
    from fastapi.testclient import TestClient

    creados = []

    def construir(app, *, role="reviewer", username="lector_legitimo"):
        from app.auth import db as auth_db
        from app.auth.config import get_auth_settings
        from app.auth.passwords import hash_password
        from app.auth.sessions import create_session
        from app.config import get_settings

        db_path = tmp_path / "auth_lector.db"
        os.environ["S9K_AUTH_ENABLED"] = "true"
        os.environ["S9K_AUTH_DB_PATH"] = str(db_path)
        get_auth_settings.cache_clear()
        get_settings.cache_clear()
        auth_db.ensure_migrated(db_path)

        with auth_db.get_conn(db_path) as conn:
            user = auth_db.create_user(
                conn, username=username, display_name=username.title(),
                password_hash=hash_password("TestPass_1234567890!"), role=role,
            )
            auth_db.update_user(conn, user.id, must_change_password=False)
            user = auth_db.get_user_by_id(conn, user.id)
            token, _ = create_session(conn, user)

        c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
        creados.append(c)
        return c

    yield construir

    from app.auth.config import get_auth_settings
    from app.config import get_settings

    for k in ("S9K_AUTH_ENABLED", "S9K_AUTH_DB_PATH"):
        os.environ.pop(k, None)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def clear_settings_cache():
    """Limpia el lru_cache de get_settings (y de get_provider, que depende de
    la MISMA pregunta sobre el entorno) antes y después de cada test.

    Sin esto, el primer test que llame a get_settings() fija el valor en caché
    y los tests siguientes ven el mismo Settings aunque hayan cambiado variables
    de entorno vía monkeypatch (ej: S9K_JOBS_DB apuntando a una ruta inexistente).

    `get_provider` entra en el mismo trinquete desde PR-2 (USABLE-V1): antes,
    cualquier valor no reconocido de `S9K_GRAPH_PROVIDER` —incluida su
    AUSENCIA, el estado que deja un test que hace `os.environ.pop(...)` en su
    teardown sin restaurarla— degradaba en silencio a `mock`, así que el
    proveedor cacheado por el PRIMER test de la sesión seguía siendo
    "correcto" aunque el entorno cambiara después. Desde PR-2 esa ausencia
    construye, a propósito, un proveedor DISTINTO (`not_configured`): sin
    limpiar aquí también `get_provider`, el proveedor que vio el primer test
    de la sesión queda fijo para TODOS los que vienen detrás, aunque hayan
    restaurado `S9K_GRAPH_PROVIDER=mock` en el entorno.
    """
    from app.config import get_settings
    from app.deps import get_provider
    get_settings.cache_clear()
    get_provider.cache_clear()
    yield
    get_settings.cache_clear()
    get_provider.cache_clear()
