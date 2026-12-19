"""Carril E · Corregir conocimiento YA APLICADO desde la web.

Lo que se fija aquí, sin grafo ni almacén reales (los dos tienen sus pruebas
propias: `data-engine/app/tests/test_carril_e_correcciones*.py`):

1. las cinco rutas existen, son POST, del hueco B, y exigen admin + CSRF, con
   el hueco apagado = 404 (el mismo orden que el resto de Operaciones);
2. el ÁMBITO sale del NODO que el lector ve, nunca del formulario: una
   entidad invisible, un hecho de otra entidad o una superviviente de otro
   juego responden «no existe» y no llegan al servicio;
3. la corrección se audita (`KNOWLEDGE_CORRECTION`) y vuelve con un 303 a la
   ficha, con el código de catálogo y el `apply_id` para deshacerla;
4. el servicio sella por el MISMO `seal_plan` del almacén, con la guarda B1
   de decisiones, adjunta el paquete de procedencia SOLO si el plan crea
   afirmaciones, y sin permiso de escritura deja la corrección PENDIENTE;
5. la ficha sólo ofrece los formularios a un admin con el hueco encendido.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.chassis import FEATURE_SLOTS, capabilities_for_slot, slot_flag_env

SLOT = next(s for s in FEATURE_SLOTS if s.key == "B")
FLAG = slot_flag_env(SLOT)
PASSWORD = "PanelBCorreccion_1234567890!"
WS = "ws-correccion"
OTRO_WS = "ws-ajeno"

RUTAS = {
    "editar": "/panel/operations/correcciones/editar",
    "retractar": "/panel/operations/correcciones/retractar",
    "fusionar": "/panel/operations/correcciones/fusionar",
    "visibilidad": "/panel/operations/correcciones/visibilidad",
    "aplicar": "/panel/operations/correcciones/aplicar",
}


# --- fixtures -----------------------------------------------------------------

@pytest.fixture
def real_app():
    from app.main import app
    return app


@pytest.fixture(autouse=True)
def _entorno_limpio():
    from app.auth.config import get_auth_settings
    from app.config import get_settings
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    yield
    for var in ("S9K_AUTH_ENABLED", "S9K_AUTH_DB_PATH", FLAG):
        os.environ.pop(var, None)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


@pytest.fixture
def panel_on():
    os.environ[FLAG] = "true"
    yield
    os.environ.pop(FLAG, None)


@pytest.fixture
def auth_on(tmp_path):
    from app.auth import db as auth_db_mod
    from app.auth.config import get_auth_settings

    db_path = tmp_path / "auth.db"
    os.environ["S9K_AUTH_ENABLED"] = "true"
    os.environ["S9K_AUTH_DB_PATH"] = str(db_path)
    get_auth_settings.cache_clear()
    auth_db_mod.ensure_migrated(db_path)
    return db_path


def _cookie(db_path: Path, username: str, role: str) -> str:
    from app.auth import db as auth_db_mod
    from app.auth.passwords import hash_password
    from app.auth.sessions import create_session

    with auth_db_mod.get_conn(db_path) as conn:
        user = auth_db_mod.create_user(
            conn, username=username, display_name=username.title(),
            password_hash=hash_password(PASSWORD), role=role,
        )
        auth_db_mod.update_user(conn, user.id, must_change_password=False)
        user = auth_db_mod.get_user_by_id(conn, user.id)
        token, _ = create_session(conn, user)
    return token


def _cliente(app, cookie=None) -> TestClient:
    from app.auth.config import get_auth_settings

    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    if cookie:
        c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, cookie)
    c.headers.update({"accept": "text/html"})
    return c


def _csrf(cliente: TestClient) -> str:
    r = cliente.get("/")
    assert r.status_code == 200, r.status_code
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r.text)
    assert m, "base.html no publicó ningún token CSRF"
    return m.group(1)


class Proveedor:
    """Lo que el LECTOR ve: dos entidades de WS, una de otro juego."""

    def __init__(self):
        self.nodos = {
            "entity:a": {"id": "entity:a", "entity_id": "entity:a", "label": "Alfa",
                         "type": "Personaje", "workspace": WS, "partida_id": None,
                         "aliases": [], "visibility": "player", "status": "ACTIVE"},
            "entity:b": {"id": "entity:b", "entity_id": "entity:b", "label": "Beta",
                         "type": "Lugar", "workspace": WS, "partida_id": None,
                         "aliases": [], "visibility": "player", "status": "ACTIVE"},
            "entity:z": {"id": "entity:z", "entity_id": "entity:z", "label": "Zeta",
                         "type": "Lugar", "workspace": OTRO_WS, "partida_id": None},
        }
        self.hechos = {"entity:a": [{"assertion_id": "assertion:ab", "predicate": "MEMBER_OF",
                                     "object_entity_id": "entity:b", "negated": False,
                                     "visibility": "player"}]}

    def entity(self, entity_id, **_kw):
        return self.nodos.get(entity_id)

    def relations_for_entity(self, entity_id, **_kw):
        return [], []

    def list_assertions(self, workspace, *, subject_entity_id=None):
        nodo = self.nodos.get(subject_entity_id) or {}
        if nodo.get("workspace") != workspace:
            return []
        return list(self.hechos.get(subject_entity_id, []))

    def list_entities(self, workspace, **_kw):
        items = [n for n in self.nodos.values() if n.get("workspace") == workspace]
        return items, len(items)


class Servicio:
    llamadas: list = []
    respuesta = {"aviso": "CORRECTION_APPLIED", "apply_id": "apply:carril-e",
                 "job_id": "correccion:abc", "motivo": "M", "resumen": {}}

    def __init__(self, *a, **k):
        pass

    def corregir(self, **kw):
        Servicio.llamadas.append(("corregir", kw))
        return dict(Servicio.respuesta)

    def aplicar_pendiente(self, **kw):
        Servicio.llamadas.append(("aplicar_pendiente", kw))
        return dict(Servicio.respuesta)


@pytest.fixture
def mundo(real_app, monkeypatch):
    from app.authz import juegos
    from app.authz.dependencies import get_filtered_provider
    from app.services import v3_correccion

    proveedor = Proveedor()
    real_app.dependency_overrides[get_filtered_provider] = lambda: proveedor
    Servicio.llamadas = []
    monkeypatch.setattr(v3_correccion, "CorreccionService", Servicio)
    monkeypatch.setattr(juegos, "admite_sellar_y_aplicar", lambda ws: ws == WS)
    auditados: list = []
    from app import auditoria_operaciones
    monkeypatch.setattr(auditoria_operaciones, "registrar",
                        lambda evento, resultado, **kw: auditados.append(
                            (evento, resultado, kw)) or True)
    yield SimpleNamespace(proveedor=proveedor, auditados=auditados)
    real_app.dependency_overrides.pop(get_filtered_provider, None)


@pytest.fixture
def admin(real_app, auth_on):
    return _cliente(real_app, _cookie(auth_on, "admin_correccion", "admin"))


@pytest.fixture
def revisor(real_app, auth_on):
    return _cliente(real_app, _cookie(auth_on, "revisor_correccion", "reviewer"))


def _post(cliente, ruta, token, **datos):
    return cliente.post(ruta, data={"csrf_token": token, **datos})


def _vuelta(r):
    assert r.status_code == 303, (r.status_code, r.text[:300])
    return r.headers["location"]


# --- 1. contrato y puertas -------------------------------------------------------

def test_las_cinco_capacidades_estan_declaradas_y_montadas(real_app):
    # La tabla EFECTIVA: segun la version de FastAPI, el hueco B queda
    # aplanado en `app.routes` o envuelto con su prefijo (el mismo recorrido
    # que usa el censo N3; mirar solo `app.routes` no ve el panel montado).
    from test_c1_n3_rutas_consumidoras import _rutas_efectivas

    declaradas = {c.path: c for c in capabilities_for_slot("B")}
    montadas = {(m, camino) for camino, r in _rutas_efectivas(real_app.routes)
                for m in (getattr(r, "methods", None) or ())}
    for ruta in RUTAS.values():
        c = declaradas[ruta]
        assert c.methods == frozenset({"POST"}) and c.role == "admin" and c.audited
        assert ("POST", ruta) in montadas, ruta
        assert ("GET", ruta) not in montadas, ruta


@pytest.mark.parametrize("accion", sorted(RUTAS))
def test_sin_csrf_403_y_no_llega_al_servicio(admin, panel_on, mundo, accion):
    r = _post(admin, RUTAS[accion], "token-falso", entidad="entity:a")
    assert r.status_code == 403
    assert Servicio.llamadas == []


@pytest.mark.parametrize("accion", sorted(RUTAS))
def test_un_revisor_no_corrige(revisor, panel_on, mundo, accion):
    r = _post(revisor, RUTAS[accion], _csrf(revisor), entidad="entity:a")
    assert r.status_code == 403
    assert Servicio.llamadas == []


def test_con_el_hueco_apagado_404(admin, mundo):
    r = _post(admin, RUTAS["editar"], _csrf(admin), entidad="entity:a", nombre="X")
    assert r.status_code == 404
    assert Servicio.llamadas == []


# --- 2. el ámbito sale del nodo -----------------------------------------------------

def test_editar_usa_el_juego_del_nodo_y_vuelve_a_la_ficha_con_deshacer(admin, panel_on, mundo):
    r = _post(admin, RUTAS["editar"], _csrf(admin), entidad="entity:a",
              nombre=" Alfa Corregida ", tipo="", alias="uno, dos,",
              workspace=OTRO_WS)  # un workspace en el formulario NO cuenta
    destino = _vuelta(r)
    assert destino.startswith("/entities/entity:a?")
    assert "correccion=CORRECTION_APPLIED" in destino and "apply=apply:carril-e" in destino
    (que, kw), = Servicio.llamadas
    assert que == "corregir" and kw["accion"] == "editar" and kw["workspace"] == WS
    assert kw["datos"]["nombre"] == "Alfa Corregida"
    assert kw["datos"]["tipo"] is None, "un campo vacío no se toca"
    assert kw["datos"]["alias"] == ["uno", "dos"]
    assert kw["operador"] == "panel:admin_correccion"
    evento, resultado, extra = mundo.auditados[-1]
    assert evento == "KNOWLEDGE_CORRECTION" and resultado == "success"
    assert extra["capacidad"] == "correccion_editar_entidad"


@pytest.mark.parametrize("entidad", ["entity:nadie", "entity:z", ""])
def test_una_entidad_que_no_se_ve_o_de_otro_juego_no_se_corrige(admin, panel_on, mundo, entidad):
    r = _post(admin, RUTAS["retractar"], _csrf(admin), entidad=entidad, confirmo="si")
    assert "correccion=CORRECTION_TARGET_MISSING" in _vuelta(r) or entidad == "entity:z"
    if entidad == "entity:z":
        # Visible, pero su juego no admite escribir aquí.
        assert "correccion=JUEGO_NO_DISPONIBLE" in r.headers["location"]
    assert Servicio.llamadas == []
    assert mundo.auditados[-1][1] == "rejected"


def test_un_hecho_que_no_es_de_la_entidad_no_se_corrige(admin, panel_on, mundo):
    r = _post(admin, RUTAS["retractar"], _csrf(admin), entidad="entity:b",
              hecho="assertion:ab", confirmo="si")
    assert "correccion=CORRECTION_TARGET_MISSING" in _vuelta(r)
    assert Servicio.llamadas == []


def test_retractar_un_hecho_suyo_con_confirmacion(admin, panel_on, mundo):
    r = _post(admin, RUTAS["retractar"], _csrf(admin), entidad="entity:a",
              hecho="assertion:ab", motivo="", confirmo="si")
    assert "correccion=CORRECTION_APPLIED" in _vuelta(r)
    (_, kw), = Servicio.llamadas
    assert kw["datos"]["hecho"] == "assertion:ab" and kw["datos"]["motivo"] is None


def test_retractar_sin_confirmar_no_hace_nada(admin, panel_on, mundo):
    r = _post(admin, RUTAS["retractar"], _csrf(admin), entidad="entity:a")
    assert "correccion=CORRECTION_NOT_CONFIRMED" in _vuelta(r)
    assert Servicio.llamadas == []


def test_fusionar_con_una_de_otro_juego_no(admin, panel_on, mundo):
    r = _post(admin, RUTAS["fusionar"], _csrf(admin), entidad="entity:a", con="entity:z",
              confirmo="si")
    assert "correccion=CORRECTION_TARGET_MISSING" in _vuelta(r)
    r = _post(admin, RUTAS["fusionar"], _csrf(admin), entidad="entity:a", con="entity:a",
              confirmo="si")
    assert "correccion=MERGE_SAME_ENTITY" in _vuelta(r)
    assert Servicio.llamadas == []


def test_fusionar_vuelve_a_la_ficha_de_la_que_queda(admin, panel_on, mundo):
    r = _post(admin, RUTAS["fusionar"], _csrf(admin), entidad="entity:a", con="entity:b",
              confirmo="si")
    assert _vuelta(r).startswith("/entities/entity:b?")


def test_un_fallo_del_servicio_se_dice_con_su_codigo_y_sin_traza(admin, panel_on, mundo,
                                                                monkeypatch):
    from app.services.v3_correccion import CorreccionError

    def _falla(self, **kw):
        raise CorreccionError("MERGE_SCOPE_MIXED", "detalle interno /ruta/secreta")

    monkeypatch.setattr(Servicio, "corregir", _falla)
    r = _post(admin, RUTAS["fusionar"], _csrf(admin), entidad="entity:a", con="entity:b",
              confirmo="si")
    destino = _vuelta(r)
    assert "correccion=MERGE_SCOPE_MIXED" in destino and "secreta" not in destino


def test_pendiente_vuelve_con_la_referencia_para_aplicarla(admin, panel_on, mundo, monkeypatch):
    monkeypatch.setattr(Servicio, "respuesta", {"aviso": "CORRECTION_PENDING", "apply_id": None,
                                                "job_id": "correccion:abc"})
    r = _post(admin, RUTAS["visibilidad"], _csrf(admin), entidad="entity:a", nivel="secret")
    destino = _vuelta(r)
    assert "correccion=CORRECTION_PENDING" in destino and "pendiente=correccion:abc" in destino
    r = _post(admin, RUTAS["aplicar"], _csrf(admin), entidad="entity:a",
              pendiente="correccion:abc")
    _vuelta(r)
    assert Servicio.llamadas[-1][0] == "aplicar_pendiente"
    assert Servicio.llamadas[-1][1]["workspace"] == WS


# --- 4. el servicio --------------------------------------------------------------------

class _Almacen:
    def __init__(self):
        self.sellados: list = []

    def decisions(self):
        return []

    def seal_plan(self, **kw):
        self.sellados.append(kw)
        return {"plan_id": kw["plan_id"]}

    def sealed_plan(self, *, workspace, job_id):
        return {"job_id": job_id} if self.sellados else None

    def last_plan(self, *, workspace, job_id):
        return {"apply_id": "apply:hecho"}


class _Apply:
    def __init__(self):
        self.store = _Almacen()
        self.aplicados: list = []

    def aplicar(self, **kw):
        self.aplicados.append(kw)
        return {}


def _construido(crea: bool):
    tipos = ["CREATE_ASSERTION"] if crea else ["UPDATE_ENTITY"]
    plan = {"plan_id": "plan:correccion:x",
            "mutation_operations": [{"operation_type": t} for t in tipos]}
    return SimpleNamespace(plan_doc=plan, plan_hash="h" * 64, job_id="correccion:x",
                           decision_id="decision:correccion:x", action="MERGE",
                           reason_code="CORRECTED_EXTRACTION", target_id="entity:a",
                           summary={"absorbida": "entity:a"})


@pytest.fixture
def servicio(monkeypatch):
    from app.services import v3_apply, v3_correccion

    falso_cp = SimpleNamespace(
        tiene_afirmaciones_nuevas=lambda doc: any(
            o["operation_type"] == "CREATE_ASSERTION" for o in doc["mutation_operations"]),
        es_job_de_correccion=lambda j: str(j).startswith("correccion:"),
    )
    monkeypatch.setattr(v3_correccion, "_motor_de_correccion",
                        lambda: (falso_cp, None, frozenset({"player"})))
    monkeypatch.setattr(v3_correccion, "active_decision_ids",
                        lambda registros, ws: ["decision:activa"])
    estado = {"habilitado": True}
    monkeypatch.setattr(v3_apply, "permiso_de_aplicar",
                        lambda ws=None: SimpleNamespace(habilitado=estado["habilitado"]))
    apply = _Apply()
    s = v3_correccion.CorreccionService(apply_service=apply)
    return SimpleNamespace(s=s, apply=apply, estado=estado, mod=v3_correccion)


@pytest.mark.parametrize("crea", [True, False])
def test_el_servicio_sella_con_la_guarda_b1_y_procedencia_solo_si_crea(servicio, monkeypatch,
                                                                       crea):
    monkeypatch.setattr(servicio.s, "_construir", lambda *a: _construido(crea))
    out = servicio.s.corregir(accion="fusionar", workspace=WS, datos={"entidad": "entity:a",
                                                                       "con": "entity:b"},
                              operador="panel:x")
    sello, = servicio.apply.store.sellados
    assert sello["workspace"] == WS and sello["job_id"] == "correccion:x"
    assert sello["expected_decision_ids"] == ["decision:activa"]
    assert sello["decision_ids"] == ["decision:correccion:x"] and sello["proposal_ids"] == []
    if crea:
        assert json.loads(sello["provenance_json"]) == servicio.mod.PAQUETE_VACIO
    else:
        assert sello["provenance_json"] is None, (
            "un paquete vacío sin afirmaciones nuevas enlazaría TODO el juego")
    assert json.loads(sello["insumos_json"])["correccion"]["objetivo"] == "entity:a"
    assert servicio.apply.aplicados == [{"workspace": WS, "job_id": "correccion:x",
                                         "operator_id": "panel:x"}]
    assert out["aviso"] == "CORRECTION_APPLIED" and out["apply_id"] == "apply:hecho"


def test_sin_permiso_de_escritura_queda_sellada_y_pendiente(servicio, monkeypatch):
    monkeypatch.setattr(servicio.s, "_construir", lambda *a: _construido(False))
    servicio.estado["habilitado"] = False
    out = servicio.s.corregir(accion="editar", workspace=WS, datos={"entidad": "entity:a"},
                              operador="panel:x")
    assert out["aviso"] == "CORRECTION_PENDING" and out["apply_id"] is None
    assert len(servicio.apply.store.sellados) == 1 and servicio.apply.aplicados == []


def test_el_conflicto_de_sellado_se_dice(servicio, monkeypatch):
    from app.services.v3_review_store import SealConflict

    monkeypatch.setattr(servicio.s, "_construir", lambda *a: _construido(False))

    def _conflicto(**kw):
        raise SealConflict("cambiaron")

    monkeypatch.setattr(servicio.apply.store, "seal_plan", _conflicto)
    with pytest.raises(servicio.mod.CorreccionError) as e:
        servicio.s.corregir(accion="editar", workspace=WS, datos={"entidad": "entity:a"},
                            operador="panel:x")
    assert e.value.code == "CORRECTION_SEAL_CONFLICT"
    assert servicio.apply.aplicados == []


def test_una_accion_inventada_no_construye_nada(servicio):
    with pytest.raises(servicio.mod.CorreccionError) as e:
        servicio.s.corregir(accion="borrar", workspace=WS, datos={}, operador="panel:x")
    assert e.value.code == "CORRECTION_UNKNOWN_ACTION"


def test_aplicar_pendiente_solo_correcciones(servicio):
    with pytest.raises(servicio.mod.CorreccionError) as e:
        servicio.s.aplicar_pendiente(workspace=WS, job_id="job-de-ingesta", operador="panel:x")
    assert e.value.code == "CORRECTION_NOT_PENDING"
    assert servicio.apply.aplicados == []


# --- 5. la ficha ---------------------------------------------------------------------------

class _Usuario:
    def __init__(self, admin: bool, revisor: bool):
        self._a, self._r = admin, revisor

    def can_access_admin(self):
        return self._a

    def can_see_reviews(self):
        return self._r


def test_la_ficha_solo_ofrece_corregir_a_un_admin_con_el_hueco_encendido(real_app, monkeypatch):
    from app import graph_acceso

    monkeypatch.setenv(FLAG, "false")
    assert graph_acceso.correccion_web_para(real_app, _Usuario(True, True)) is None
    monkeypatch.setenv(FLAG, "true")
    assert graph_acceso.correccion_web_para(real_app, _Usuario(False, True)) is None
    assert graph_acceso.correccion_web_para(real_app, None) is None
    web = graph_acceso.correccion_web_para(real_app, _Usuario(True, True))
    assert web is not None
    assert {k: web["urls"][k] for k in RUTAS} == RUTAS
    assert web["urls"]["deshacer"] == "/panel/operations/deshacer"


def test_la_ficha_de_la_entidad_pinta_los_formularios_del_hueco_b(admin, panel_on, mundo):
    r = admin.get("/entities/entity:a?correccion=CORRECTION_APPLIED&apply=apply:carril-e")
    assert r.status_code == 200, r.status_code
    html = r.text
    assert 'data-role="correccion-web"' in html
    for clave in ("editar", "retractar", "fusionar", "visibilidad"):
        assert f'data-role="form-correccion-{clave}"' in html, clave
        assert f'action="{RUTAS[clave]}"' in html
    # El hecho de la entidad y la candidata a fusión del MISMO juego, no la ajena.
    assert 'value="assertion:ab"' in html
    assert 'value="entity:b"' in html and 'value="entity:z"' not in html
    assert 'data-code="CORRECTION_APPLIED"' in html
    assert "/panel/operations/deshacer?apply=apply%3Acarril-e" in html \
        or "/panel/operations/deshacer?apply=apply:carril-e" in html


def test_un_aviso_inventado_en_la_url_no_se_refleja(admin, panel_on, mundo):
    r = admin.get("/entities/entity:a?correccion=<script>x</script>")
    assert r.status_code == 200
    assert 'data-role="aviso-correccion"' not in r.text
    assert "<script>x</script>" not in r.text


def test_la_ficha_del_arbol_corrige_con_lo_que_da_el_servidor():
    js = (Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "graph.js").read_text(
        encoding="utf-8")
    assert "acceso.corregir" in js and "corregirHtml(node)" in js
    assert "corregirHechoHtml(nodeId, h.assertion_id)" in js


# --- 6. G-1 sobre una corrección: deshacer RESTAURA, no borra --------------------

class _ServicioDeReversion:
    """Lo que G-1 necesita del apply: la reversión de la fila y revertirla."""

    revertidas: list = []

    def reversion(self, fila):
        return {"estado": "applied", "motivo": None, "habilitado": True,
                "contenido": None, "ultimo": None}

    def revertir(self, fila, *, operator_id):
        _ServicioDeReversion.revertidas.append((fila["apply_id"], operator_id))
        return {"aviso": "PLAN_ROLLED_BACK", "hechos": {}}


@pytest.fixture
def correccion_aplicada(real_app, monkeypatch):
    from app.authz import juegos
    from app.routers import chassis_operations as ops

    fila = {"apply_id": "apply:correccion", "job_id": "correccion:abc", "workspace": WS}
    _ServicioDeReversion.revertidas = []
    monkeypatch.setattr(ops, "_plan_visible",
                        lambda scope, apply_id: (_ServicioDeReversion(), dict(fila)))
    monkeypatch.setattr(juegos, "admite_sellar_y_aplicar", lambda ws: ws == WS)
    return fila


def test_deshacer_una_correccion_dice_que_restaura_los_valores_anteriores(
        admin, panel_on, correccion_aplicada):
    r = admin.get("/panel/operations/deshacer?apply=apply:correccion")
    assert r.status_code == 200, r.text[:300]
    assert 'data-deshacer-tipo="correccion"' in r.text
    assert "restauran los valores" in r.text
    assert "borra del conocimiento" not in r.text
    assert "se quitará del conocimiento" not in r.text


def test_deshecha_la_correccion_el_acuse_dice_restaurado_no_borrado(
        admin, panel_on, correccion_aplicada):
    token = _csrf(admin)
    r = _post(admin, "/panel/operations/deshacer", token,
              apply="apply:correccion", confirmo="si")
    destino = _vuelta(r)
    assert destino.endswith("aviso=CORRECTION_ROLLED_BACK"), destino
    assert _ServicioDeReversion.revertidas == [("apply:correccion", "panel:admin_correccion")]
    pantalla = admin.get(destino)
    assert "Se han restaurado los valores anteriores" in pantalla.text
    assert "ya no forma parte del conocimiento" not in pantalla.text
