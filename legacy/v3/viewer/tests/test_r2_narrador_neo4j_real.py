"""R-1 / R-2 contra Neo4j REAL: el rol de narrador por partida, por HTTP.

La misma pregunta que `test_r2_narrador_por_partida_http.py`, pero con el grafo
de verdad detras: si `visibility`, `scope`, `partida_id` o `workspace` se
perdieran entre Neo4j y la politica, el narrador veria de mas o de menos y
solo esta prueba lo veria.

    auth.db (partida_access.role) -> cookie real -> partida activa
      -> rol releido -> contexto -> PolicyFilteredProvider
      -> Neo4jGraphProvider REAL -> Neo4j efimero

Se siembra con Cypher (patron de `test_neo4j_integration_authz.py`) en dos
workspaces PROPIOS, y se borra solo lo suyo antes y despues.

NUNCA PRODUCCION. Sin `NEO4J_TEST_URI` y `NEO4J_TEST_PASSWORD` se SALTA, y en
CI corre en el job «Authz integration (Neo4j efimero)», cuyo guard trata un
skip como fallo.
"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from boveda_seis_a import crear_boveda_minima

URI = os.environ.get("NEO4J_TEST_URI")
USER = os.environ.get("NEO4J_TEST_USER", "neo4j")
PASSWORD = os.environ.get("NEO4J_TEST_PASSWORD")

pytestmark = pytest.mark.skipif(
    not URI or not PASSWORD,
    reason="sin Neo4j efimero (define NEO4J_TEST_URI y NEO4J_TEST_PASSWORD)",
)

pytest.importorskip("neo4j")

ANFITRIONES_EFIMEROS = frozenset({"localhost", "127.0.0.1", "::1", "neo4j"})

WS = "juego:r2-narrador"
OTRO_WS = "juego:r2-ajeno"
P_A = "partida:alfa"
P_B = "partida:beta"
CLAVE = "TestPass_1234567890!"

# (id, workspace, scope, partida, visibilidad, sesion de revelacion)
SEMILLA = [
    ("r2n_a_jugador", WS, "partida", P_A, "player", 1),
    ("r2n_a_narrador", WS, "partida", P_A, "narrator", 1),
    ("r2n_a_secreto", WS, "partida", P_A, "secret", 1),
    ("r2n_a_futuro", WS, "partida", P_A, "player", 40),
    ("r2n_b_jugador", WS, "partida", P_B, "player", 0),
    ("r2n_b_narrador", WS, "partida", P_B, "narrator", 0),
    ("r2n_b_secreto", WS, "partida", P_B, "secret", 0),
    ("r2n_lore_jugador", WS, "juego", None, "player", None),
    ("r2n_lore_narrador", WS, "juego", None, "narrator", None),
    ("r2n_lore_secreto", WS, "juego", None, "secret", None),
    # cuarentena: `entrada/` sin clasificar, capa de juego, `secret`
    ("r2n_entrada", WS, "juego", None, "secret", None),
    # aportacion de un jugador de A: `secret` hasta revision, material de A
    ("r2n_a_aportacion", WS, "partida", P_A, "secret", 1),
    ("r2n_ajeno_jugador", OTRO_WS, "juego", None, "player", None),
    ("r2n_ajeno_narrador", OTRO_WS, "juego", None, "narrator", None),
    ("r2n_ajeno_secreto", OTRO_WS, "juego", None, "secret", None),
    # otra partida con el MISMO id que A, en el otro juego
    ("r2n_ajeno_a_secreto", OTRO_WS, "partida", P_A, "secret", 0),
]
DEL_JUEGO = {s[0] for s in SEMILLA if s[1] == WS}
TODOS = {s[0] for s in SEMILLA}


def _exigir_efimera(uri: str) -> None:
    host = (urlparse(uri).hostname or "").strip().lower()
    if host not in ANFITRIONES_EFIMEROS:
        raise RuntimeError(
            f"NEO4J_TEST_URI apunta a {host!r}, que no es una base efimera. "
            f"Anfitriones admitidos: {sorted(ANFITRIONES_EFIMEROS)}."
        )


def _borrar(drv):
    with drv.session() as s:
        s.run("MATCH (n:Entity) WHERE n.workspace IN $ws DETACH DELETE n",
              {"ws": [WS, OTRO_WS]})


@pytest.fixture(scope="module")
def grafo():
    from neo4j import GraphDatabase

    _exigir_efimera(URI)
    drv = GraphDatabase.driver(URI, auth=(USER, PASSWORD))
    drv.verify_connectivity()
    _borrar(drv)
    with drv.session() as s:
        for nid, ws, scope, pid, vis, desde in SEMILLA:
            props = {"entity_id": nid, "canonical_name": nid, "entity_type": "Test",
                     "visibility": vis, "workspace": ws, "scope": scope}
            if pid is not None:
                props["partida_id"] = pid
            if desde is not None:
                props["known_from_session"] = desde
            s.run("CREATE (n:Entity $props)", {"props": props})
    with drv.session() as s:
        sembrados = s.run("MATCH (n:Entity) WHERE n.workspace IN $ws RETURN count(n)",
                          {"ws": [WS, OTRO_WS]}).single()[0]
    assert sembrados == len(SEMILLA), f"la semilla no se escribio entera: {sembrados}"
    yield drv
    _borrar(drv)
    drv.close()


_VARIABLES = ("S9K_AUTH_ENABLED", "S9K_AUTH_DB_PATH", "S9K_DEFAULT_WORKSPACE",
              "S9K_CSRF_SECRET", "S9K_VAULT_ROOT", "S9K_VAULT_REQUIRE_MOUNT")


@pytest.fixture
def entorno(tmp_path, grafo):
    """Auth activa, boveda real con las dos partidas y el proveedor Neo4j REAL
    como proveedor BASE (no se sustituye el filtrado: la cadena entera corre)."""
    from app.auth.config import get_auth_settings
    from app.config import get_settings

    previo = {k: os.environ.get(k) for k in _VARIABLES}
    db_path = tmp_path / "auth.db"
    os.environ["S9K_AUTH_ENABLED"] = "true"
    os.environ["S9K_AUTH_DB_PATH"] = str(db_path)
    os.environ["S9K_DEFAULT_WORKSPACE"] = WS
    os.environ["S9K_CSRF_SECRET"] = "clave-csrf-larga-y-aleatoria-de-test-r2n-1234567890"
    raiz = tmp_path / "bovedas"
    crear_boveda_minima(raiz, WS, P_A)
    crear_boveda_minima(raiz, WS, P_B)
    os.environ["S9K_VAULT_ROOT"] = str(raiz)
    os.environ["S9K_VAULT_REQUIRE_MOUNT"] = "0"
    get_auth_settings.cache_clear()
    get_settings.cache_clear()

    from app.auth import db as auth_db

    auth_db.ensure_migrated(db_path)

    import app.deps as deps
    from app.main import app
    from app.providers.neo4j_provider import Neo4jGraphProvider

    prov = Neo4jGraphProvider(URI, USER, PASSWORD)
    app.dependency_overrides[deps.get_provider] = lambda: prov
    yield db_path, auth_db, app
    app.dependency_overrides.pop(deps.get_provider, None)
    prov._driver.close()
    for k, v in previo.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    os.environ["S9K_GRAPH_PROVIDER"] = "mock"
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _usuario(auth_db, db_path, nombre, role="viewer"):
    from app.auth.passwords import hash_password

    with auth_db.get_conn(db_path) as conn:
        u = auth_db.create_user(conn, username=nombre, display_name=nombre.title(),
                                password_hash=hash_password(CLAVE), role=role)
        auth_db.update_user(conn, u.id, must_change_password=False)
        return auth_db.get_user_by_id(conn, u.id)


def _cliente(auth_db, db_path, app, usuario, partida=None):
    from app.auth.sessions import create_session

    with auth_db.get_conn(db_path) as conn:
        token, sesion = create_session(conn, usuario)
        if partida:
            auth_db.set_session_active_partida(conn, sesion.id, partida)
    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set("s9k_session", token)
    return c


def _conceder(auth_db, db_path, usuario, partida, rol, tope=1):
    with auth_db.get_conn(db_path) as conn:
        auth_db.grant_partida_access(conn, usuario.id, WS, partida, granted_by="gm",
                                     max_visible_session=tope, role=rol)


def _visibles(cliente):
    r = cliente.get("/api/entities", headers={"accept": "application/json"})
    assert r.status_code == 200, r.text[:300]
    datos = r.json()
    items = datos.get("items", datos) if isinstance(datos, dict) else datos
    return {i.get("id") for i in items} & TODOS


def _ficha(cliente, nid):
    return cliente.get(f"/api/entities/{nid}", headers={"accept": "application/json"}).status_code


def test_el_narrador_de_A_ve_player_narrator_y_secret_de_A_y_nada_mas_sobre_neo4j_real(entorno):
    """ESP R-2: el narrador ve `player`, `narrator` y `secret` de SU partida
    (tambien lo no revelado y las aportaciones) y de la capa de juego solo
    `player`: ni `narrator` ni `secret` de juego, donde cae lo pendiente de
    clasificar. Nada de B ni de otro juego."""
    db_path, auth_db, app = entorno
    nora = _usuario(auth_db, db_path, "nora")
    _conceder(auth_db, db_path, nora, P_A, "narrador")
    vis = _visibles(_cliente(auth_db, db_path, app, nora, P_A))
    assert vis == {"r2n_a_jugador", "r2n_a_narrador", "r2n_a_secreto", "r2n_a_futuro",
                   "r2n_a_aportacion", "r2n_lore_jugador"}, sorted(vis)


def test_el_narrador_de_A_no_abre_por_ID_ni_la_capa_de_juego_ni_B_ni_otro_juego(entorno):
    db_path, auth_db, app = entorno
    nora = _usuario(auth_db, db_path, "nora")
    _conceder(auth_db, db_path, nora, P_A, "narrador")
    c = _cliente(auth_db, db_path, app, nora, P_A)
    for nid in ("r2n_a_narrador", "r2n_a_secreto"):
        assert _ficha(c, nid) == 200, f"control positivo: {nid} de su partida SI se abre"
    for nid in ("r2n_b_jugador", "r2n_b_narrador", "r2n_b_secreto",
                "r2n_lore_narrador", "r2n_lore_secreto", "r2n_entrada",
                "r2n_ajeno_narrador", "r2n_ajeno_jugador", "r2n_ajeno_secreto",
                "r2n_ajeno_a_secreto"):
        assert _ficha(c, nid) == 404, f"el narrador de A abre {nid} por ID"


def test_el_rol_de_narrador_de_otro_juego_no_concede_nada_sobre_neo4j_real(entorno):
    """Narradora de la partida `P_A` del OTRO juego y jugadora de la `P_A` de
    este (mismo id, otra partida): aqui solo ve lo de jugadora."""
    db_path, auth_db, app = entorno
    nora = _usuario(auth_db, db_path, "nora")
    with auth_db.get_conn(db_path) as conn:
        auth_db.grant_partida_access(conn, nora.id, OTRO_WS, P_A, granted_by="gm",
                                     max_visible_session=1, role="narrador")
    _conceder(auth_db, db_path, nora, P_A, "jugador")
    vis = _visibles(_cliente(auth_db, db_path, app, nora, P_A))
    assert vis == {"r2n_a_jugador", "r2n_lore_jugador"}, sorted(vis)


def test_el_jugador_sigue_viendo_solo_lo_suyo_sobre_neo4j_real(entorno):
    db_path, auth_db, app = entorno
    ana = _usuario(auth_db, db_path, "ana")
    _conceder(auth_db, db_path, ana, P_A, "jugador")
    vis = _visibles(_cliente(auth_db, db_path, app, ana, P_A))
    assert vis == {"r2n_a_jugador", "r2n_lore_jugador"}, sorted(vis)


def test_el_administrador_lo_ve_todo_sobre_neo4j_real(entorno):
    db_path, auth_db, app = entorno
    gm = _usuario(auth_db, db_path, "gm", role="admin")
    vis = _visibles(_cliente(auth_db, db_path, app, gm, P_A))
    assert DEL_JUEGO <= vis, f"el admin ha dejado de ver: {sorted(DEL_JUEGO - vis)}"


def test_conceder_y_revocar_el_rol_por_la_web_sobre_neo4j_real(entorno):
    """El panel concede narrador, la persona ve su capa; el panel la baja a
    jugador y la pierde; el panel revoca y no ve nada de la partida. Cada
    paso con su evento de auditoria."""
    db_path, auth_db, app = entorno
    gm = _usuario(auth_db, db_path, "gm", role="admin")
    nora = _usuario(auth_db, db_path, "nora")
    admin = _cliente(auth_db, db_path, app, gm)

    def csrf():
        r = admin.get("/admin/partidas")
        assert r.status_code == 200, r.status_code
        return re.search(r'name="csrf_token"\s+value="([^"]+)"', r.text).group(1)

    r = admin.post("/admin/partidas/grant", data={
        "user_id": nora.id, "workspace": WS, "partida_id": P_A, "csrf_token": csrf(),
        "max_visible_session": "1", "character_id": "", "rol": "narrador"})
    assert r.status_code == 302, r.text[:300]
    lectora = _cliente(auth_db, db_path, app, nora, P_A)
    assert "r2n_a_narrador" in _visibles(lectora)

    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=nora.id)
    r = admin.post(f"/admin/partidas/{acceso.id}/rol",
                   data={"rol": "jugador", "csrf_token": csrf()})
    assert r.status_code == 302
    vis = _visibles(lectora)
    assert "r2n_a_narrador" not in vis and "r2n_a_jugador" in vis, sorted(vis)

    r = admin.post(f"/admin/partidas/{acceso.id}/revoke", data={"csrf_token": csrf()})
    assert r.status_code == 302
    assert not (_visibles(lectora) & {"r2n_a_jugador", "r2n_a_narrador"})

    with auth_db.get_conn(db_path) as conn:
        cambios = sorted(auth_db.list_audit_events(
            conn, event_type="WORKSPACE_PERMISSION_CHANGED"), key=lambda e: e.id)
    pasos = [(json.loads(e.metadata_json)["rol_anterior"],
              json.loads(e.metadata_json)["rol_nuevo"]) for e in cambios]
    assert pasos == [(None, "narrador"), ("narrador", "jugador")], pasos

    # La concesion y la revocacion tambien quedan, cada una con el rol que
    # tenia la persona en ese momento y quien lo hizo.
    with auth_db.get_conn(db_path) as conn:
        concedidas = auth_db.list_audit_events(conn, event_type="PARTIDA_ACCESS_GRANTED")
        revocadas = auth_db.list_audit_events(conn, event_type="PARTIDA_ACCESS_REVOKED")
    assert [(e.username_snapshot, json.loads(e.metadata_json)["rol"]) for e in concedidas] \
        == [("gm", "narrador")], "la concesion de narrador no queda en la auditoria"
    assert [(e.username_snapshot, json.loads(e.metadata_json)["rol"]) for e in revocadas] \
        == [("gm", "jugador")], "la revocacion no queda en la auditoria"


def test_revocar_a_una_narradora_por_la_web_le_quita_su_capa_y_queda_auditado(entorno):
    """Revocar directamente a quien narra (sin bajarla antes a jugador): deja de
    ver la capa del narrador y la auditoria registra la retirada del rol."""
    db_path, auth_db, app = entorno
    gm = _usuario(auth_db, db_path, "gm", role="admin")
    nora = _usuario(auth_db, db_path, "nora")
    _conceder(auth_db, db_path, nora, P_A, "narrador")
    lectora = _cliente(auth_db, db_path, app, nora, P_A)
    assert "r2n_a_narrador" in _visibles(lectora), "control positivo"

    admin = _cliente(auth_db, db_path, app, gm)
    pagina = admin.get("/admin/partidas")
    assert pagina.status_code == 200
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', pagina.text).group(1)
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=nora.id)
    r = admin.post(f"/admin/partidas/{acceso.id}/revoke", data={"csrf_token": token})
    assert r.status_code == 302
    assert not (_visibles(lectora) & {"r2n_a_narrador", "r2n_a_jugador", "r2n_a_futuro"})

    with auth_db.get_conn(db_path) as conn:
        (retirada,) = auth_db.list_audit_events(conn, event_type="WORKSPACE_PERMISSION_CHANGED")
        (revocada,) = auth_db.list_audit_events(conn, event_type="PARTIDA_ACCESS_REVOKED")
    meta = json.loads(retirada.metadata_json)
    assert (meta["rol_anterior"], meta["rol_nuevo"], meta["partida_id"]) == ("narrador", None, P_A)
    assert json.loads(revocada.metadata_json)["rol"] == "narrador"
