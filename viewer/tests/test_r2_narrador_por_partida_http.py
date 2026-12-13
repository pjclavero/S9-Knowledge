"""R-1 / R-2 -- el rol de NARRADOR por partida, atravesando HTTP de punta a punta.

La documentacion lo exige (USR §4 `role_in_workspace`, docs/v3/49 §2.6 y §7) y
hasta aqui no existia: solo habia `admin`, `reviewer` y `viewer`, y la politica
abria el nivel `narrator` con la misma llave que `secret`.

Lo que se mide aqui, sin fabricar ningun contexto a mano:

    panel /admin/partidas -> partida_access.role -> peticion con cookie real
      -> partida activa re-verificada -> rol releido -> contexto -> politica
      -> lo que devuelve el visor

  - el narrador de la partida A ve `player`, `narrator` y `secret` de A
    (tambien lo no revelado de A y sus `aportaciones/`, `secret` hasta
    revision), y de la capa de juego solo `player`: ni `narrator` ni `secret`
    de juego, que es donde cae lo pendiente de clasificar (`entrada/`). NO ve
    nada de B ni de otro juego, ni recibe `admin_full`;
  - el rol se ata al juego: un rol de narrador en otro juego para una partida
    con el MISMO id no concede nada aqui;
  - el jugador sigue viendo exactamente lo que veia;
  - el administrador lo sigue viendo todo;
  - el rol se concede, se cambia y se revoca DESDE LA WEB, con auditoria, y
    cada cambio surte efecto en la siguiente peticion.

Proveedor falso: el objetivo es la CADENA de autorizacion. La misma prueba
contra Neo4j real vive en `test_r2_narrador_neo4j_real.py`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from boveda_seis_a import crear_boveda_minima

WS = "juego:narradores"
OTRO_WS = "juego:ajeno"
P_A = "partida:alfa"
P_B = "partida:beta"
CLAVE = "TestPass_1234567890!"

#: Una pieza por cada cosa que hay que poder distinguir. Todo declara ambito,
#: visibilidad y revelacion: son datos nacidos bajo el contrato vigente.
NODOS = [
    # --- partida A
    {"id": "a_jugador", "label": "A jugador", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_A, "visibility": "player", "known_from_session": 1},
    {"id": "a_narrador", "label": "A narrador", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_A, "visibility": "narrator", "known_from_session": 1},
    {"id": "a_secreto", "label": "A secreto", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_A, "visibility": "secret", "known_from_session": 1},
    {"id": "a_futuro", "label": "A futuro", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_A, "visibility": "player", "known_from_session": 40},
    {"id": "a_narrador_futuro", "label": "A narrador futuro", "type": "Evento",
     "workspace": WS, "scope": "partida", "partida_id": P_A, "visibility": "narrator",
     "known_from_session": 40},
    # aportacion de un jugador de A: `secret` hasta revision, material de A
    {"id": "a_aportacion", "label": "A aportacion", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_A, "visibility": "secret", "known_from_session": 1},
    # --- partida B (mismo juego)
    {"id": "b_jugador", "label": "B jugador", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_B, "visibility": "player", "known_from_session": 0},
    {"id": "b_narrador", "label": "B narrador", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_B, "visibility": "narrator", "known_from_session": 0},
    {"id": "b_secreto", "label": "B secreto", "type": "Evento", "workspace": WS,
     "scope": "partida", "partida_id": P_B, "visibility": "secret", "known_from_session": 0},
    # --- capa juego del mismo juego
    {"id": "lore_jugador", "label": "Lore jugador", "type": "Regla", "workspace": WS,
     "scope": "juego", "visibility": "player"},
    {"id": "lore_narrador", "label": "Lore narrador", "type": "Regla", "workspace": WS,
     "scope": "juego", "visibility": "narrator"},
    {"id": "lore_secreto", "label": "Lore secreto", "type": "Regla", "workspace": WS,
     "scope": "juego", "visibility": "secret"},
    # cuarentena: `entrada/` sin clasificar cae en la capa de juego como `secret`
    # (y puede ser material de la partida B)
    {"id": "entrada_sin_clasificar", "label": "Entrada sin clasificar", "type": "Evento",
     "workspace": WS, "scope": "juego", "visibility": "secret"},
    # --- otro juego
    {"id": "ajeno_jugador", "label": "Ajeno jugador", "type": "Regla",
     "workspace": OTRO_WS, "scope": "juego", "visibility": "player"},
    {"id": "ajeno_narrador", "label": "Ajeno narrador", "type": "Regla",
     "workspace": OTRO_WS, "scope": "juego", "visibility": "narrator"},
    {"id": "ajeno_secreto", "label": "Ajeno secreto", "type": "Regla",
     "workspace": OTRO_WS, "scope": "juego", "visibility": "secret"},
    # --- otra partida con el MISMO id que A, pero en el otro juego
    {"id": "ajeno_a_secreto", "label": "Ajeno A secreto", "type": "Evento",
     "workspace": OTRO_WS, "scope": "partida", "partida_id": P_A, "visibility": "secret",
     "known_from_session": 0},
]
TODOS = {n["id"] for n in NODOS}


class _ProveedorFalso:
    name = "fake"

    def workspaces(self):
        return [WS, OTRO_WS]

    def graph(self, workspace=None, **kw):
        return list(NODOS), []

    def list_entities(self, workspace, **kw):
        return list(NODOS), len(NODOS)

    def entity(self, entity_id, *, workspaces=None):
        for n in NODOS:
            if n["id"] == entity_id:
                if workspaces is not None and n.get("workspace") not in workspaces:
                    return None
                return n
        return None

    def search(self, workspace, q, **kw):
        return [n for n in NODOS if q.lower() in n["label"].lower()]

    def counts(self, workspace=None):
        return len(NODOS), 0

    def entity_types(self, workspace):
        return []

    def list_sources(self, workspace):
        return []

    def quality_metrics(self, workspace=None):
        return {}

    def relations_for_entity(self, entity_id, **kw):
        return []

    def health(self):
        return {"ok": True}


_VARIABLES = ("S9K_AUTH_ENABLED", "S9K_AUTH_DB_PATH", "S9K_DEFAULT_WORKSPACE",
              "S9K_CSRF_SECRET", "S9K_VAULT_ROOT", "S9K_VAULT_REQUIRE_MOUNT")


@pytest.fixture
def entorno(tmp_path):
    """Auth activa, base temporal, boveda REAL con las dos partidas (el panel
    valida contra ella) y proveedor falso inyectado."""
    from app.auth.config import get_auth_settings
    from app.config import get_settings

    previo = {k: os.environ.get(k) for k in _VARIABLES}
    db_path = tmp_path / "auth.db"
    os.environ["S9K_AUTH_ENABLED"] = "true"
    os.environ["S9K_AUTH_DB_PATH"] = str(db_path)
    os.environ["S9K_DEFAULT_WORKSPACE"] = WS
    os.environ["S9K_CSRF_SECRET"] = "clave-csrf-larga-y-aleatoria-de-test-r2-1234567890"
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

    app.dependency_overrides[deps.get_provider] = lambda: _ProveedorFalso()
    yield db_path, auth_db, app
    app.dependency_overrides.pop(deps.get_provider, None)
    for k, v in previo.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    os.environ["S9K_GRAPH_PROVIDER"] = "mock"
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _usuario(auth_db, db_path, nombre, *, role="viewer"):
    from app.auth.passwords import hash_password

    with auth_db.get_conn(db_path) as conn:
        u = auth_db.create_user(conn, username=nombre, display_name=nombre.title(),
                                password_hash=hash_password(CLAVE), role=role)
        auth_db.update_user(conn, u.id, must_change_password=False)
        return auth_db.get_user_by_id(conn, u.id)


def _sesion(auth_db, db_path, usuario, partida=None):
    from app.auth.sessions import create_session

    with auth_db.get_conn(db_path) as conn:
        token, sesion = create_session(conn, usuario)
        if partida:
            auth_db.set_session_active_partida(conn, sesion.id, partida)
    return token, sesion


def _cliente(app, token):
    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set("s9k_session", token)
    return c


def _activar(auth_db, db_path, sesion, partida):
    with auth_db.get_conn(db_path) as conn:
        auth_db.set_session_active_partida(conn, sesion.id, partida)


def _conceder(auth_db, db_path, usuario, partida, *, rol="jugador", tope=1, pj=None):
    """Concesion escrita por el MISMO productor que usa el panel."""
    with auth_db.get_conn(db_path) as conn:
        return auth_db.grant_partida_access(
            conn, usuario.id, WS, partida, granted_by="gm",
            max_visible_session=tope, character_id=pj, role=rol)


def _visibles(cliente):
    r = cliente.get("/api/entities", headers={"accept": "application/json"})
    assert r.status_code == 200, r.text[:300]
    datos = r.json()
    items = datos.get("items", datos) if isinstance(datos, dict) else datos
    return {i.get("id") for i in items}


def _ficha(cliente, nid):
    return cliente.get(f"/api/entities/{nid}", headers={"accept": "application/json"}).status_code


def _narrador_de_A(entorno, nombre="nora"):
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, nombre)
    _conceder(auth_db, db_path, u, P_A, rol="narrador", tope=1)
    token, sesion = _sesion(auth_db, db_path, u, P_A)
    return u, _cliente(app, token), sesion


# ===========================================================================
# 1. Lo que ve cada uno (R-1 + R-2)
# ===========================================================================

def test_el_narrador_de_A_ve_el_material_del_narrador_y_los_secretos_de_A(entorno):
    """El testigo HTTP de `can_view_in_partida` en el registro. ESP R-2: el
    narrador ve el material del narrador y los secretos de SU partida,
    incluidas las aportaciones de sus jugadores (`secret` hasta revision)."""
    _, cliente, _ = _narrador_de_A(entorno)
    vis = _visibles(cliente)
    for esperado in ("a_jugador", "a_narrador", "lore_jugador"):
        assert esperado in vis, (
            f"R2-NARRADOR-NO-VE-SU-CAPA: el narrador de A no ve {esperado}: {sorted(vis)}"
        )
    for esperado in ("a_secreto", "a_aportacion"):
        assert esperado in vis, (
            f"R2-NARRADOR-SIN-SECRETO: el narrador de A no ve {esperado}: {sorted(vis)}"
        )
        assert _ficha(cliente, esperado) == 200, f"la ficha de {esperado} no se abre"


def test_el_narrador_de_A_no_ve_la_capa_de_juego_ni_lo_pendiente_de_clasificar(entorno):
    """El testigo HTTP de `can_view_narrator` en el registro (que hoy solo
    tiene la administracion). En la capa de juego `secret` es la cuarentena:
    lo no clasificado de `entrada/`, que puede ser material de la partida B.
    El rol de una partida no la abre, ni tampoco el `narrator` de juego: eso
    depende de una concesion de juego (ESPECIFICACIONES §3.4.5), pendiente."""
    _, cliente, _ = _narrador_de_A(entorno)
    vis = _visibles(cliente)
    fuga = vis & {"lore_narrador", "lore_secreto", "entrada_sin_clasificar"}
    assert not fuga, (
        f"R2-NARRADOR-ABRE-CAPA-JUEGO: el narrador de A ve la capa de juego: {sorted(fuga)}"
    )
    for nid in ("lore_narrador", "lore_secreto", "entrada_sin_clasificar"):
        assert _ficha(cliente, nid) == 404, (
            f"R2-NARRADOR-ABRE-CAPA-JUEGO: la ficha de {nid} se abre por ID"
        )


def test_el_narrador_de_A_ve_toda_su_partida_sin_el_tope_de_sesion(entorno):
    """USR §4: el narrador recibe `can_view_future`. Su concesion tiene tope 1
    y aun asi ve lo de la sesion 40 de SU partida."""
    _, cliente, _ = _narrador_de_A(entorno)
    vis = _visibles(cliente)
    assert {"a_futuro", "a_narrador_futuro"} <= vis, sorted(vis)


def test_el_narrador_de_A_no_ve_nada_de_la_partida_B(entorno):
    _, cliente, _ = _narrador_de_A(entorno)
    vis = _visibles(cliente)
    fuga = vis & {"b_jugador", "b_narrador", "b_secreto"}
    assert not fuga, f"el narrador de A ve material de la partida B: {sorted(fuga)}"
    for nid in ("b_jugador", "b_narrador", "b_secreto"):
        assert _ficha(cliente, nid) == 404, f"la ficha de {nid} se abre por ID"


def test_el_narrador_de_A_no_ve_nada_de_otro_juego(entorno):
    _, cliente, _ = _narrador_de_A(entorno)
    vis = _visibles(cliente)
    fuga = vis & {"ajeno_jugador", "ajeno_narrador", "ajeno_secreto", "ajeno_a_secreto"}
    assert not fuga, f"el narrador de A ve material de otro juego: {sorted(fuga)}"
    for nid in ("ajeno_narrador", "ajeno_secreto", "ajeno_a_secreto"):
        assert _ficha(cliente, nid) == 404, f"la ficha de {nid} se abre por ID"


def test_el_rol_de_narrador_de_otro_juego_no_concede_nada_aqui(entorno):
    """El rol se ata al juego. La persona narra la partida `P_A` del OTRO
    juego y solo juega la `P_A` de este (mismo id, otra partida). Aqui es
    jugadora: ni la capa del narrador ni los secretos de este juego."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "nora")
    with auth_db.get_conn(db_path) as conn:
        auth_db.grant_partida_access(conn, u.id, OTRO_WS, P_A, granted_by="gm",
                                     max_visible_session=1, role="narrador")
    _conceder(auth_db, db_path, u, P_A, rol="jugador", tope=1)
    token, _ = _sesion(auth_db, db_path, u, P_A)
    vis = _visibles(_cliente(app, token))
    assert "a_jugador" in vis, "control positivo: es jugadora de P_A en este juego"
    fuga = vis & {"a_narrador", "a_secreto", "a_futuro", "lore_narrador", "lore_secreto"}
    assert not fuga, (
        f"R2-ROL-DE-OTRO-JUEGO: el rol de narrador del otro juego concede aqui: {sorted(fuga)}"
    )


def test_lista_y_ficha_dicen_lo_mismo_para_el_narrador(entorno):
    _, cliente, _ = _narrador_de_A(entorno)
    vis = _visibles(cliente)
    for nid in sorted(TODOS):
        codigo = _ficha(cliente, nid)
        if nid in vis:
            assert codigo == 200, f"{nid} se lista pero su ficha da {codigo}"
        else:
            assert codigo == 404, f"{nid} no se lista pero su ficha da {codigo}"


def test_el_rol_es_de_la_partida_y_no_viaja_a_otra(entorno):
    """La MISMA persona es narradora en A y jugadora en B. Con B activa no
    recibe ninguna llave del narrador: ni la capa del director de B, ni la del
    juego, ni lo no revelado."""
    db_path, auth_db, app = entorno
    u, cliente, sesion = _narrador_de_A(entorno)
    _conceder(auth_db, db_path, u, P_B, rol="jugador", tope=5)
    _activar(auth_db, db_path, sesion, P_B)

    vis = _visibles(cliente)
    assert "b_jugador" in vis, "control positivo: con B activa tiene que ver B"
    assert not (vis & {"b_narrador", "b_secreto", "lore_narrador", "lore_secreto",
                       "a_narrador", "a_secreto", "a_jugador"}), (
        f"el rol de narrador de A ha viajado a la partida B: {sorted(vis)}"
    )


def test_sin_partida_activa_el_narrador_no_tiene_llaves_de_narrador(entorno):
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "nora")
    _conceder(auth_db, db_path, u, P_A, rol="narrador")
    token, _ = _sesion(auth_db, db_path, u, None)
    vis = _visibles(_cliente(app, token))
    assert "lore_jugador" in vis, "control positivo: la capa juego de jugador"
    assert not (vis & {"lore_narrador", "lore_secreto"}), (
        "sin partida activa el rol de una partida no puede abrir la capa del director"
    )


def test_el_jugador_sigue_viendo_lo_mismo_que_antes(entorno):
    """Un jugador de A no gana nada con R-1/R-2: ni la capa del narrador, ni el
    secreto, ni lo no revelado, ni la otra partida."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "ana")
    _conceder(auth_db, db_path, u, P_A, rol="jugador", tope=1)
    token, _ = _sesion(auth_db, db_path, u, P_A)
    vis = _visibles(_cliente(app, token))
    assert not (vis & {"a_narrador", "lore_narrador", "a_narrador_futuro"}), (
        f"R2-JUGADOR-VE-NARRADOR: el jugador ve la capa del narrador: {sorted(vis)}"
    )
    assert vis == {"a_jugador", "lore_jugador"}, sorted(vis)


def test_una_concesion_sin_rol_declarado_es_de_jugador(entorno):
    """El productor sin el argumento `role` concede jugador: ningun llamador
    antiguo puede dar el rol que mas ve por omision."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "ana")
    with auth_db.get_conn(db_path) as conn:
        auth_db.grant_partida_access(conn, u.id, WS, P_A, max_visible_session=1)
    token, _ = _sesion(auth_db, db_path, u, P_A)
    assert "a_narrador" not in _visibles(_cliente(app, token))


def test_el_administrador_lo_sigue_viendo_todo(entorno):
    db_path, auth_db, app = entorno
    gm = _usuario(auth_db, db_path, "gm", role="admin")
    token, _ = _sesion(auth_db, db_path, gm, P_A)
    vis = _visibles(_cliente(app, token))
    del_juego = {n["id"] for n in NODOS if n["workspace"] == WS}
    assert del_juego <= vis, f"el admin ha dejado de ver: {sorted(del_juego - vis)}"


def test_un_revisor_narrador_ve_los_secretos_de_su_partida_y_no_los_de_otra(entorno):
    """El rol de narrador se suma al rol global del revisor igual que al del
    jugador: secretos de SU partida si, de la otra partida no."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "rita", role="reviewer")
    _conceder(auth_db, db_path, u, P_A, rol="narrador")
    token, _ = _sesion(auth_db, db_path, u, P_A)
    vis = _visibles(_cliente(app, token))
    assert {"a_narrador", "a_secreto"} <= vis, sorted(vis)
    assert not (vis & {"b_secreto", "ajeno_secreto", "ajeno_a_secreto", "lore_narrador",
                       "lore_secreto", "entrada_sin_clasificar"}), sorted(vis)


def test_un_revisor_que_no_narra_sigue_sin_ver_el_secreto(entorno):
    """Lo que el revisor veia hoy no cambia: sin rol de narrador, sin secretos."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "rita", role="reviewer")
    _conceder(auth_db, db_path, u, P_A, rol="jugador")
    token, _ = _sesion(auth_db, db_path, u, P_A)
    vis = _visibles(_cliente(app, token))
    assert not (vis & {"a_secreto", "lore_secreto"}), sorted(vis)


def test_un_revisor_que_no_narra_sigue_sin_ver_la_capa_del_narrador(entorno):
    """Lo que el revisor veia hoy no cambia: `narrator` le seguia denegado."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "rita", role="reviewer")
    _conceder(auth_db, db_path, u, P_A, rol="jugador")
    token, _ = _sesion(auth_db, db_path, u, P_A)
    vis = _visibles(_cliente(app, token))
    assert "a_narrador" not in vis and "lore_narrador" not in vis, sorted(vis)
    assert "a_futuro" in vis, "control positivo: el revisor ve lo no revelado"


def test_un_rol_corrupto_en_la_base_no_concede_nada(entorno):
    """Lo que no sea literalmente `narrador` se lee como jugador."""
    db_path, auth_db, app = entorno
    u = _usuario(auth_db, db_path, "ana")
    _conceder(auth_db, db_path, u, P_A, rol="jugador")
    for corrupto in ("NARRADOR", "narrador ", "narrator", "admin", ""):
        with auth_db.get_conn(db_path) as conn:
            conn.execute("UPDATE partida_access SET role = ? WHERE user_id = ?",
                         (corrupto, u.id))
            conn.commit()
        token, _ = _sesion(auth_db, db_path, u, P_A)
        vis = _visibles(_cliente(app, token))
        assert "a_narrador" not in vis, f"el rol {corrupto!r} abrio la capa del narrador"


# ===========================================================================
# 2. Conceder, cambiar y revocar el rol desde la web, con auditoria
# ===========================================================================

def _admin_web(entorno):
    db_path, auth_db, app = entorno
    gm = _usuario(auth_db, db_path, "gm", role="admin")
    token, _ = _sesion(auth_db, db_path, gm)
    return _cliente(app, token)


def _csrf(cliente):
    r = cliente.get("/admin/partidas")
    assert r.status_code == 200, r.status_code
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', r.text)
    assert m, "el formulario no trae csrf_token"
    return m.group(1), r.text


def _conceder_web(cliente, usuario, partida, rol=None, tope="1"):
    tok, _ = _csrf(cliente)
    datos = {"user_id": usuario.id, "workspace": WS, "partida_id": partida,
             "csrf_token": tok, "max_visible_session": tope, "character_id": ""}
    if rol is not None:
        datos["rol"] = rol
    return cliente.post("/admin/partidas/grant", data=datos)


def _eventos(auth_db, db_path, tipo):
    """Eventos de ese tipo en ORDEN DE ESCRITURA (la lista viene por fecha
    descendente; se ordena por id para que `[-1]` sea el ultimo)."""
    with auth_db.get_conn(db_path) as conn:
        eventos = sorted(auth_db.list_audit_events(conn, event_type=tipo),
                         key=lambda e: e.id)
    return [json.loads(e.metadata_json or "{}") for e in eventos]


def test_conceder_el_rol_de_narrador_desde_la_web_surte_efecto_y_se_audita(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    nora = _usuario(auth_db, db_path, "nora")

    r = _conceder_web(admin, nora, P_A, rol="narrador")
    assert r.status_code == 302, r.text[:300]

    token, _ = _sesion(auth_db, db_path, nora, P_A)
    vis = _visibles(_cliente(app, token))
    assert {"a_narrador", "a_secreto"} <= vis, sorted(vis)

    cambios = _eventos(auth_db, db_path, "WORKSPACE_PERMISSION_CHANGED")
    assert cambios == [{"target_user": "nora", "workspace": WS, "partida_id": P_A,
                        "rol_anterior": None, "rol_nuevo": "narrador"}], (
        f"R2-SIN-AUDITORIA: conceder el rol de narrador no deja su evento: {cambios}"
    )
    concedidos = _eventos(auth_db, db_path, "PARTIDA_ACCESS_GRANTED")
    assert concedidos and concedidos[-1]["rol"] == "narrador", concedidos


def test_cambiar_a_jugador_desde_la_web_retira_la_capa_en_la_siguiente_peticion(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    nora = _usuario(auth_db, db_path, "nora")
    _conceder_web(admin, nora, P_A, rol="narrador")
    token, _ = _sesion(auth_db, db_path, nora, P_A)
    cliente = _cliente(app, token)
    assert "a_narrador" in _visibles(cliente)

    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=nora.id)
    tok, _ = _csrf(admin)
    r = admin.post(f"/admin/partidas/{acceso.id}/rol",
                   data={"rol": "jugador", "csrf_token": tok})
    assert r.status_code == 302, r.text[:300]

    # MISMA cookie: el rol se relee en cada peticion.
    vis = _visibles(cliente)
    assert "a_narrador" not in vis and "a_futuro" not in vis, (
        f"R2-BAJAR-A-JUGADOR-SIN-EFECTO: sigue viendo la capa del narrador: {sorted(vis)}"
    )
    assert "a_jugador" in vis, "bajar a jugador no puede quitar el acceso a la partida"

    with auth_db.get_conn(db_path) as conn:
        (despues,) = auth_db.list_partida_access(conn, user_id=nora.id)
    assert despues.max_visible_session == acceso.max_visible_session, (
        "cambiar el rol ha tocado el tope de la concesion"
    )
    cambios = _eventos(auth_db, db_path, "WORKSPACE_PERMISSION_CHANGED")
    assert cambios[-1] == {"target_user": "nora", "workspace": WS, "partida_id": P_A,
                           "rol_anterior": "narrador", "rol_nuevo": "jugador"}, (
        f"R2-ROL-SIN-AUDITORIA: cambiar el rol desde la fila no deja su evento: {cambios}"
    )


def test_cambiar_a_narrador_desde_la_fila_de_la_asignacion(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    _conceder_web(admin, ana, P_A, rol="jugador")
    assert _eventos(auth_db, db_path, "WORKSPACE_PERMISSION_CHANGED") == [], (
        "una concesion nueva de jugador no cambia ningun permiso mas alla del acceso"
    )
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    tok, _ = _csrf(admin)
    admin.post(f"/admin/partidas/{acceso.id}/rol", data={"rol": "narrador", "csrf_token": tok})

    token, _ = _sesion(auth_db, db_path, ana, P_A)
    assert "a_narrador" in _visibles(_cliente(app, token))
    cambios = _eventos(auth_db, db_path, "WORKSPACE_PERMISSION_CHANGED")
    assert cambios[-1]["rol_anterior"] == "jugador" and cambios[-1]["rol_nuevo"] == "narrador"


def test_revocar_la_asignacion_revoca_el_rol_y_se_audita(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    nora = _usuario(auth_db, db_path, "nora")
    _conceder_web(admin, nora, P_A, rol="narrador")
    token, _ = _sesion(auth_db, db_path, nora, P_A)
    cliente = _cliente(app, token)
    assert "a_narrador" in _visibles(cliente)

    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=nora.id)
    tok, _ = _csrf(admin)
    r = admin.post(f"/admin/partidas/{acceso.id}/revoke", data={"csrf_token": tok})
    assert r.status_code == 302

    vis = _visibles(cliente)
    assert not (vis & {"a_narrador", "a_jugador", "lore_narrador"}), sorted(vis)
    revocados = _eventos(auth_db, db_path, "PARTIDA_ACCESS_REVOKED")
    assert revocados[-1]["rol"] == "narrador", revocados
    cambios = _eventos(auth_db, db_path, "WORKSPACE_PERMISSION_CHANGED")
    assert cambios[-1] == {"target_user": "nora", "workspace": WS, "partida_id": P_A,
                           "rol_anterior": "narrador", "rol_nuevo": None}, cambios


def test_un_rol_inventado_se_rechaza_y_no_se_escribe_nada(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    # (Un campo VACIO no esta aqui: el parser del formulario lo trata como
    # ausente y cae al valor por defecto, jugador; lo cubre el test del POST
    # sin el campo.)
    for rol in ("admin", "narrator", "NARRADOR", "observador", " "):
        r = _conceder_web(admin, ana, P_A, rol=rol)
        assert r.status_code == 400, (rol, r.status_code)
        assert "Jugador o Narrador" in r.text, r.text[:300]
    with auth_db.get_conn(db_path) as conn:
        assert auth_db.list_partida_access(conn, user_id=ana.id) == []


def test_cambiar_el_rol_a_uno_inventado_se_rechaza(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    _conceder_web(admin, ana, P_A, rol="jugador")
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    tok, _ = _csrf(admin)
    r = admin.post(f"/admin/partidas/{acceso.id}/rol", data={"rol": "admin", "csrf_token": tok})
    assert r.status_code == 400
    with auth_db.get_conn(db_path) as conn:
        (despues,) = auth_db.list_partida_access(conn, user_id=ana.id)
    assert despues.role == "jugador"


def test_un_POST_sin_el_campo_rol_concede_jugador(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    assert _conceder_web(admin, ana, P_A, rol=None).status_code == 302
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    assert acceso.role == "jugador", (
        f"R2-DEFECTO-NARRADOR: un POST sin rol concede {acceso.role!r}"
    )


def test_quien_no_administra_accesos_no_puede_cambiar_un_rol(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    _conceder_web(admin, ana, P_A, rol="jugador")
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    token, _ = _sesion(auth_db, db_path, ana, P_A)
    r = _cliente(app, token).post(f"/admin/partidas/{acceso.id}/rol",
                                  data={"rol": "narrador", "csrf_token": "x"})
    assert r.status_code in (302, 303, 401, 403), r.status_code
    with auth_db.get_conn(db_path) as conn:
        (despues,) = auth_db.list_partida_access(conn, user_id=ana.id)
    assert despues.role == "jugador", "un jugador se ha nombrado narrador a si mismo"


def test_sin_CSRF_valido_no_se_cambia_el_rol(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    _conceder_web(admin, ana, P_A, rol="jugador")
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    r = admin.post(f"/admin/partidas/{acceso.id}/rol", data={"rol": "narrador", "csrf_token": "falso"})
    assert r.status_code == 403, f"R2-ROL-SIN-CSRF: /rol acepta un CSRF falso ({r.status_code})"
    with auth_db.get_conn(db_path) as conn:
        (despues,) = auth_db.list_partida_access(conn, user_id=ana.id)
    assert despues.role == "jugador"


def test_la_pantalla_ofrece_el_rol_y_lo_muestra_en_lenguaje_de_producto(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    nora = _usuario(auth_db, db_path, "nora")
    _conceder_web(admin, nora, P_A, rol="narrador")
    _, html = _csrf(admin)
    assert 'name="rol"' in html and "Rol en esta partida" in html
    assert ">Jugador<" in html and ">Narrador<" in html
    assert 'data-rol="narrador"' in html, "la fila no dice que esa persona es narradora"
    texto = ("El narrador ve el material del narrador y los secretos de esta partida "
             "y todas sus sesiones; nada de otra partida, otro juego ni el material "
             "pendiente de clasificar.")
    assert html.count(texto) == 2, (
        "la pantalla no dice, en los dos sitios y con el mismo texto, que ve el narrador"
    )
    assert "secretos de su juego" not in html and "capa de su juego" not in html, (
        "la pantalla promete al narrador la capa de juego"
    )
    assert "Mantener el rol actual" in html, "el formulario no ofrece mantener el rol"
    assert "aportaciones de los jugadores de su partida" in html, (
        "la pantalla no dice que el narrador ve las aportaciones de su partida"
    )
    assert "sin-su-juego" not in html and "dar-el-juego" not in html, (
        "con un solo juego y la persona con su juego no hay aviso ni enlace"
    )
    assert 'action="/admin/partidas/' in html and '/rol"' in html


def test_volver_a_conceder_sin_elegir_rol_no_baja_al_narrador(entorno):
    """Volver a conceder (p. ej. para subir el tope) con el formulario tal
    como viene no puede bajar en silencio a un narrador a jugador."""
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    nora = _usuario(auth_db, db_path, "nora")
    assert _conceder_web(admin, nora, P_A, rol="narrador").status_code == 302
    assert _conceder_web(admin, nora, P_A, rol="", tope="5").status_code == 302
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=nora.id)
    assert acceso.role == "narrador", (
        f"R2-RECONCEDER-BAJA-AL-NARRADOR: volver a conceder la deja como {acceso.role!r}"
    )
    assert acceso.max_visible_session == 5, "volver a conceder no ha aplicado el tope nuevo"
    # Y elegir otro rol de forma explicita si lo cambia.
    assert _conceder_web(admin, nora, P_A, rol="jugador").status_code == 302
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=nora.id)
    assert acceso.role == "jugador"


def test_cambiar_el_rol_sin_el_campo_es_un_400_con_texto(entorno):
    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    _conceder_web(admin, ana, P_A, rol="jugador")
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    tok, _ = _csrf(admin)
    r = admin.post(f"/admin/partidas/{acceso.id}/rol", data={"csrf_token": tok})
    assert r.status_code == 400, r.status_code
    assert "Jugador o Narrador" in r.text, r.text[:300]


def _csrf_valido_de(sesion):
    """El token CSRF que el visor espera para ESA sesion, con la misma
    derivacion que el middleware (`auth/middleware.py`) y el formulario."""
    import hashlib
    import hmac

    from app.auth.config import get_auth_settings
    from app.auth.csrf import get_csrf_token_for_session

    secreto = get_auth_settings().S9K_CSRF_SECRET
    crudo = hmac.new(secreto.encode(), f"csrf:{sesion.id}:{sesion.session_hash[:8]}".encode(),
                     hashlib.sha256).hexdigest()
    return get_csrf_token_for_session(sesion.id, crudo, secret=secreto)


def test_el_csrf_derivado_en_las_pruebas_es_el_del_visor(entorno):
    """Control positivo de `_csrf_valido_de`: con el token derivado, la
    administracion SI cambia un rol. Sin esto, el 403 del gestor podria ser
    un CSRF mal derivado y no el permiso."""
    db_path, auth_db, app = entorno
    gm = _usuario(auth_db, db_path, "gm2", role="admin")
    ana = _usuario(auth_db, db_path, "ana")
    _conceder(auth_db, db_path, ana, P_A, rol="jugador")
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    token, sesion = _sesion(auth_db, db_path, gm)
    r = _cliente(app, token).post(f"/admin/partidas/{acceso.id}/rol",
                                  data={"rol": "narrador", "csrf_token": _csrf_valido_de(sesion)})
    assert r.status_code == 302, r.status_code
    with auth_db.get_conn(db_path) as conn:
        (despues,) = auth_db.list_partida_access(conn, user_id=ana.id)
    assert despues.role == "narrador"


def test_un_gestor_de_accesos_fuera_de_su_alcance_no_cambia_roles(entorno):
    """Como `grant` y `revoke` (M-1): un gestor de accesos que no es
    administrador solo actua en los juegos a los que el tiene acceso. Con el
    juego RETIRADO al gestor, cambiar un rol en ese juego da 403 y no cambia
    nada. (El caso con dos juegos esta en `test_r2_narrador_varios_juegos.py`.)"""
    import dataclasses

    from app.auth.dependencies import require_authenticated_user

    db_path, auth_db, app = entorno
    admin = _admin_web(entorno)
    ana = _usuario(auth_db, db_path, "ana")
    _conceder_web(admin, ana, P_A, rol="jugador")
    with auth_db.get_conn(db_path) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=ana.id)
    gestor = _usuario(auth_db, db_path, "gestora", role="viewer")
    gestor = dataclasses.replace(gestor, capability_overrides={"can_manage_access": True})
    assert gestor.can_manage_access() and not gestor.is_admin()
    with auth_db.get_conn(db_path) as conn:
        auth_db.set_workspace_access(conn, gestor.id, WS, enabled=False, granted_by="gm")
    token, sesion = _sesion(auth_db, db_path, gestor)
    cliente = _cliente(app, token)
    # Un CSRF VALIDO para su sesion (la pantalla de partidas es de
    # administracion y no se lo daria): asi el 403 solo puede venir del permiso.
    tok = _csrf_valido_de(sesion)
    app.dependency_overrides[require_authenticated_user] = lambda: gestor
    try:
        r = cliente.post(f"/admin/partidas/{acceso.id}/rol",
                         data={"rol": "narrador", "csrf_token": tok})
    finally:
        app.dependency_overrides.pop(require_authenticated_user, None)
    assert r.status_code == 403, (
        f"R2-ROL-FUERA-DE-ALCANCE: un gestor cambia roles fuera de su alcance ({r.status_code})"
    )
    with auth_db.get_conn(db_path) as conn:
        (despues,) = auth_db.list_partida_access(conn, user_id=ana.id)
    assert despues.role == "jugador", "R2-ROL-FUERA-DE-ALCANCE: el rol ha cambiado"


# ===========================================================================
# 3. Migracion: las concesiones anteriores quedan como jugador
# ===========================================================================

def test_la_migracion_del_rol_deja_las_concesiones_previas_como_jugador(tmp_path):
    from app.auth import db as auth_db

    db = tmp_path / "auth.db"
    auth_db.migrate(db)
    with auth_db.get_conn(db) as conn:
        u = auth_db.create_user(conn, username="ana", display_name="Ana",
                                password_hash="x", role="viewer")
    # Se fabrica una base v4 REAL: la columna no existe y la version es 4.
    c = sqlite3.connect(db)
    c.execute("ALTER TABLE partida_access DROP COLUMN role")
    c.execute("INSERT INTO partida_access (user_id, workspace, partida_id, granted_at, "
              "max_visible_session) VALUES (?, ?, ?, '2026-01-01T00:00:00', 3)",
              (u.id, WS, P_A))
    c.execute("DELETE FROM schema_version")
    c.execute("INSERT INTO schema_version VALUES (4, '2026-01-01T00:00:00')")
    c.commit()
    c.close()

    auth_db.ensure_migrated(db)
    with auth_db.get_conn(db) as conn:
        (acceso,) = auth_db.list_partida_access(conn, user_id=u.id)
        assert acceso.role == "jugador", (
            f"R2-MIGRACION: una concesion previa queda como {acceso.role!r}"
        )
        assert auth_db.partida_role(conn, u.id, WS, P_A) == "jugador"
        assert acceso.max_visible_session == 3, "la migracion ha tocado el tope"
        assert auth_db._tiene_columna(conn, "partida_access", "role")


def test_la_migracion_del_rol_parte_de_una_base_v5_con_las_tablas_de_M1(tmp_path):
    """Orden de fusion con M-1 (#307): una base que M-1 ya sello en v5, con
    `workspace_access` y `sessions.active_workspace` pero SIN la columna `role`,
    recibe la columna por EXISTENCIA del objeto, no por numero de version, y lo
    de M-1 queda intacto."""
    from app.auth import db as auth_db

    db = tmp_path / "auth.db"
    auth_db.migrate(db)
    with auth_db.get_conn(db) as conn:
        u = auth_db.create_user(conn, username="ana", display_name="Ana",
                                password_hash="x", role="viewer")
    c = sqlite3.connect(db)
    c.execute("ALTER TABLE partida_access DROP COLUMN role")
    # La base ya tiene lo que M-1 escribe en su v5 (`workspace_access` y
    # `sessions.active_workspace`): la ha creado esta misma build.
    c.execute("INSERT INTO workspace_access (user_id, workspace, enabled, granted_at) "
              "VALUES (?, ?, 1, '2026-01-01T00:00:00')", (u.id, WS))
    c.execute("INSERT INTO partida_access (user_id, workspace, partida_id, granted_at, "
              "max_visible_session) VALUES (?, ?, ?, '2026-01-01T00:00:00', 2)",
              (u.id, WS, P_A))
    c.execute("DELETE FROM schema_version")
    c.execute("INSERT INTO schema_version VALUES (5, '2026-01-01T00:00:00')")
    c.commit()
    c.close()

    auth_db.ensure_migrated(db)
    with auth_db.get_conn(db) as conn:
        assert auth_db._tiene_columna(conn, "partida_access", "role"), (
            "R2-MIGRACION-POR-VERSION: una base v5 de M-1 sin la columna `role` no la recibe"
        )
        (acceso,) = auth_db.list_partida_access(conn, user_id=u.id)
        assert acceso.role == "jugador" and acceso.max_visible_session == 2
        filas = conn.execute("SELECT user_id, workspace, enabled FROM workspace_access").fetchall()
        assert [tuple(f) for f in filas] == [(u.id, WS, 1)], "la migracion ha tocado lo de M-1"
        assert auth_db._tiene_columna(conn, "sessions", "active_workspace")
        version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert version == auth_db.SCHEMA_VERSION


def test_una_base_sellada_en_v6_sin_la_columna_del_rol_la_recibe(tmp_path):
    """Simetrico del de M-1 (`test_una_base_sellada_en_la_version_actual_sin_
    los_objetos_de_M1_los_recibe`): una base ya sellada en la version ACTUAL
    pero sin `partida_access.role` (otro orden de fusion) la recibe al migrar.
    Por numero de version no se migraria nada: aqui solo vale la existencia."""
    from app.auth import db as auth_db

    db = tmp_path / "auth.db"
    auth_db.ensure_migrated(db)
    with auth_db.get_conn(db) as conn:
        u = auth_db.create_user(conn, username="ana", display_name="Ana",
                                password_hash="x", role="viewer")
    c = sqlite3.connect(db)
    c.execute("ALTER TABLE partida_access DROP COLUMN role")
    c.execute("INSERT INTO partida_access (user_id, workspace, partida_id, granted_at, "
              "max_visible_session) VALUES (?, ?, ?, '2026-01-01T00:00:00', 4)",
              (u.id, WS, P_A))
    c.commit()
    version = c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    c.close()
    assert version == auth_db.SCHEMA_VERSION

    auth_db.ensure_migrated(db)
    with auth_db.get_conn(db) as conn:
        assert auth_db._tiene_columna(conn, "partida_access", "role"), (
            "R2-MIGRACION-POR-VERSION: una base sellada en v6 sin `role` no la recibe"
        )
        (acceso,) = auth_db.list_partida_access(conn, user_id=u.id)
        assert acceso.role == "jugador" and acceso.max_visible_session == 4
