# -*- coding: utf-8 -*-
"""ACEPTACION AUTOMATICA en el visor -- sin grafo.

Lo que se mide aqui:

* FALLA CERRADO con una ingesta REAL (`run_ingest` sobre la nota del ejemplo):
  con la visibilidad reservada o sin declarar, la politica no aprueba nada, no
  sella nada y deja las propuestas en la cola, agrupadas como `RESERVADO`.
* Sin permiso de escritura del despliegue no registra NI UNA decision.
* Apagada, no hace nada; y apagarla y encenderla queda en la cadena de
  auditoria con su autor.
* La identidad de la politica esta RESERVADA: una persona no decide con ella.
* La pantalla de administracion la enciende y la apaga, solo para admin y con
  CSRF, y la de configuracion enlaza con ella sin ganar un formulario.

El recorrido que SI escribe --ingesta, aceptacion, grafo Neo4j real y vuelta
atras-- vive en `test_panel_apply_desde_la_ui.py` (pasos `@neo4j_real`).

Las afirmaciones llevan el prefijo `ACEPTACION <CAUSA>:` que el calibrador
`scripts/calibracion/mutaciones_aceptacion_automatica.py` busca.
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[2]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
FUENTE = EJEMPLOS / "nota-cofradia-de-ambar.md"
WS = "ws-cofradia"
AHORA = "2026-12-01T10:00:00Z"
PASSWORD = "Contrasena-De-Prueba-1"


def _motor_en_ruta():
    import sys

    raiz = str(REPO / "data-engine" / "app")
    if raiz not in sys.path:
        sys.path.insert(0, raiz)


@pytest.fixture
def servicio(tmp_path, monkeypatch, almacen_fresh):
    """Almacenes PROPIOS y vacios, por la costura del producto (variables)."""
    from app.services.v3_aceptacion import AceptacionAutomatica

    propuestas = tmp_path / "reviews-v3" / "proposals"
    base = tmp_path / "reviews-v3" / "review.sqlite3"
    monkeypatch.setenv("S9K_V3_REVIEW_PROPOSALS_DIR", str(propuestas))
    monkeypatch.setenv("S9K_V3_REVIEW_DECISIONS_PATH",
                       str(tmp_path / "reviews-v3" / "decisions.jsonl"))
    monkeypatch.setenv("S9K_V3_REVIEW_DATABASE_PATH", str(base))
    almacen_fresh(base)
    return {"propuestas": propuestas, "base": base, "nuevo": AceptacionAutomatica}


@pytest.fixture
def escritura_declarada(monkeypatch):
    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", WS)


def _ingesta(propuestas: Path, visibilidad) -> str:
    """La ingesta REAL de la nota del ejemplo, en seco y sin grafo."""
    _motor_en_ruta()
    from knowledge_v3.pipeline import ingest_cli

    job_id = f"job-acept-{uuid.uuid4().hex[:10]}"
    ingest_cli.run_ingest(
        FUENTE,
        profile_path=EJEMPLOS / "perfil-operador.json",
        catalog_path=EJEMPLOS / "catalogo-workspace.json",
        workspace=WS, now=AHORA, ingested_at=AHORA,
        visibility=visibilidad,
        review_proposals_dir=propuestas,
        job_id=job_id,
    )
    return job_id


def _de_la_politica(servicio_obj) -> list:
    return [d for d in servicio_obj.store.decisions()
            if str(d.get("reviewer") or "").startswith("sistema/politica@")]


# ---------------------------------------------------------------------------
# Falla cerrado: lo reservado no se publica solo
# ---------------------------------------------------------------------------

def _trabajo(declarada, ruta, aplicada) -> dict:
    """El registro del trabajo tal y como lo deja `ingest_v3` (`result.visibilidad`)."""
    return {"result": {"visibilidad": {
        "declarada": declarada, "ruta": ruta, "aplicada": aplicada}}}


#: (visibilidad escrita en la corrida, registro del trabajo). Ninguno puede
#: incorporarse solo: secreto, sin declarar, `reservado/` que se iba a
#: escribir mas abierto que `narrator`, y una corrida cuya ruta nadie verifico.
CASOS_RESERVADOS = {
    "secreto": ("secret", _trabajo("secret", "secret", "secret")),
    "sin-declarar": (None, _trabajo(None, None, None)),
    "reservado-mas-abierto": ("player", _trabajo("player", "narrator", "player")),
    "sin-verificar": ("player", None),
}


@pytest.mark.parametrize("caso", sorted(CASOS_RESERVADOS))
def test_lo_reservado_no_se_aprueba_ni_se_sella(servicio, escritura_declarada, caso):
    from app.services.v3_review import ReviewService, load_proposals

    visibilidad, trabajo = CASOS_RESERVADOS[caso]
    job_id = _ingesta(servicio["propuestas"], visibilidad)
    todas = [p for p in load_proposals(servicio["propuestas"], incluir_aceptadas=True)
             if job_id in (p.get("package_runs") or ())]
    assert todas, "la ingesta del ejemplo no dejo propuestas: el caso no mide nada"

    politica = servicio["nuevo"]()
    acta = politica.procesar_corrida(workspace=WS, job_id=job_id, trabajo=trabajo)

    assert acta["estado"] == "sin_aceptadas", (
        f"ACEPTACION RESERVADO: con visibilidad {visibilidad!r} la politica llego a "
        f"sellar o aplicar: {acta}")
    assert acta["aceptadas"] == 0, f"ACEPTACION RESERVADO: {acta}"
    aprobadas = [d for d in _de_la_politica(politica) if d["human_decision"] == "APPROVE"]
    assert aprobadas == [], (
        f"ACEPTACION RESERVADO: la politica aprobo material {visibilidad!r}: "
        f"{[d['proposal_id'] for d in aprobadas]}")
    assert politica.store.last_plan(workspace=WS, job_id=job_id) is None, (
        "ACEPTACION RESERVADO: hay un plan sellado de material reservado")
    assert politica.store.entity_altas_aprobadas(workspace=WS, job_id=job_id) == [], (
        "ACEPTACION RESERVADO: se aprobaron altas de material reservado")

    # Lo que queda es EXCEPCION y se ve como tal en la cola, agrupado.
    cola = ReviewService().queue(WS)
    grupos = {g["grupo"]: g["cuenta"] for g in cola.grupos}
    assert grupos.get("RESERVADO", 0) > 0, (
        f"ACEPTACION RESERVADO: la cola no agrupa lo reservado: {grupos}")
    assert set(grupos) <= {"RESERVADO", "SIN_CONTEXTO"}, grupos
    assert all(i.get("politica") for i in cola.items), (
        "la cola ensena propuestas que la politica no clasifico")


def test_la_visibilidad_solo_se_da_por_verificada_si_todo_coincide():
    from app.services.v3_aceptacion import visibilidad_verificada

    assert visibilidad_verificada(_trabajo("narrator", "narrator", "narrator"), "j") == "narrator"
    assert visibilidad_verificada(_trabajo("player", "player", "player"), "j") == "player"
    for trabajo in (_trabajo("player", "narrator", "player"),
                    _trabajo("player", "narrator", "narrator"),
                    _trabajo("narrator", "player", "narrator"),
                    _trabajo(None, None, None),
                    {"result": {}}, {"result": None}, {}):
        assert visibilidad_verificada(trabajo, "j") is None, (
            f"ACEPTACION RESERVADO: se dio por verificada la visibilidad de {trabajo}")


def test_repetir_la_corrida_no_la_procesa_dos_veces(servicio, escritura_declarada):
    job_id = _ingesta(servicio["propuestas"], None)
    politica = servicio["nuevo"]()
    primera = politica.procesar_corrida(workspace=WS, job_id=job_id)
    assert primera["estado"] == "sin_aceptadas", primera
    antes = len(politica.store.decisions())
    segunda = politica.procesar_corrida(workspace=WS, job_id=job_id)
    assert segunda == {"estado": "ya_procesada"}, segunda
    assert len(politica.store.decisions()) == antes


# ---------------------------------------------------------------------------
# Sin permiso, sin interruptor: nada
# ---------------------------------------------------------------------------

def test_sin_permiso_de_escritura_no_se_registra_nada(servicio, monkeypatch):
    monkeypatch.delenv("S9K_ALLOW_REAL_INGEST", raising=False)
    monkeypatch.delenv("S9K_WRITER_WORKSPACE", raising=False)
    job_id = _ingesta(servicio["propuestas"], "player")
    politica = servicio["nuevo"]()
    acta = politica.procesar_corrida(workspace=WS, job_id=job_id)
    assert acta == {"estado": "no_habilitado"}, acta
    assert politica.store.decisions() == []
    assert not politica.store.corrida_reclamada(workspace=WS, job_id=job_id), (
        "una corrida sin permiso quedo marcada y ya no se procesaria al habilitarlo")


def test_apagada_no_hace_nada_y_el_cambio_queda_auditado(servicio, escritura_declarada):
    politica = servicio["nuevo"]()
    estado = politica.estado()
    assert estado["activa"] is True, "ACTIVA por omision"
    politica.fijar(activa=False, quien="operadora")
    assert politica.estado()["activa"] is False

    job_id = _ingesta(servicio["propuestas"], "player")
    assert politica.procesar_corrida(workspace=WS, job_id=job_id) == {"estado": "desactivada"}
    assert politica.store.decisions() == []

    eventos = politica.store.audit_events(politica.store.AMBITO_POLITICA)
    tipos = [e["event_type"] for e in eventos]
    assert tipos == ["AUTO_ACCEPTANCE_POLICY_ENABLED", "AUTO_ACCEPTANCE_POLICY_DISABLED"], (
        f"ACEPTACION AUDITORIA: el interruptor no quedo en la cadena: {tipos}")
    assert eventos[0]["por_omision"] is True and eventos[1]["quien"] == "operadora"
    with politica.store.connection() as conexion:
        politica.store.verify_audit_chain(conexion, politica.store.AMBITO_POLITICA)


def test_el_acta_de_la_corrida_queda_en_la_cadena(servicio, escritura_declarada):
    job_id = _ingesta(servicio["propuestas"], None)
    politica = servicio["nuevo"]()
    politica.procesar_corrida(workspace=WS, job_id=job_id)
    actas = [e for e in politica.store.audit_events(WS)
             if e["event_type"] == "AUTO_ACCEPTANCE_RUN" and e["job_id"] == job_id]
    assert len(actas) == 1, f"ACEPTACION AUDITORIA: la corrida no dejo acta: {actas}"
    corridas = politica.store.corridas_de_politica()
    assert [c["job_id"] for c in corridas] == [job_id]
    assert corridas[0]["resumen"]["revisar"] > 0


# ---------------------------------------------------------------------------
# La identidad de la politica esta reservada
# ---------------------------------------------------------------------------

def test_una_persona_no_puede_decidir_como_la_politica(tmp_path):
    from app.services import v3_review as v3r

    servicio_obj = v3r.ReviewService(
        proposals_dir=tmp_path / "p", database_path=tmp_path / "r.sqlite3")
    with pytest.raises(v3r.ReviewError) as exc:
        servicio_obj.record(proposal_id="x", workspace=WS, reviewer="sistema/politica@1",
                            human_decision="APPROVE", request_id="r1")
    assert exc.value.code == v3r.RESERVED_REVIEWER
    with pytest.raises(v3r.ReviewError) as exc:
        servicio_obj.record(proposal_id="x", workspace=WS, reviewer="operadora",
                            human_decision="APPROVE", request_id="r2", por_politica=True)
    assert exc.value.code == v3r.RESERVED_REVIEWER


# ---------------------------------------------------------------------------
# Pantalla de administracion
# ---------------------------------------------------------------------------

@pytest.fixture
def auth_on(tmp_path):
    from app.auth import db as auth_db_mod
    from app.auth.config import get_auth_settings

    db_path = tmp_path / "auth.db"
    os.environ["S9K_AUTH_ENABLED"] = "true"
    os.environ["S9K_AUTH_DB_PATH"] = str(db_path)
    get_auth_settings.cache_clear()
    auth_db_mod.ensure_migrated(db_path)
    yield db_path
    os.environ.pop("S9K_AUTH_DB_PATH", None)
    os.environ["S9K_AUTH_ENABLED"] = "false"
    get_auth_settings.cache_clear()


def _cliente(db_path: Path, username: str, role: str) -> TestClient:
    from app.auth import db as auth_db_mod
    from app.auth.config import get_auth_settings
    from app.auth.passwords import hash_password
    from app.auth.sessions import create_session
    from app.main import app

    with auth_db_mod.get_conn(db_path) as conn:
        user = auth_db_mod.create_user(
            conn, username=username, display_name=username.title(),
            password_hash=hash_password(PASSWORD), role=role,
        )
        auth_db_mod.update_user(conn, user.id, must_change_password=False)
        user = auth_db_mod.get_user_by_id(conn, user.id)
        token, _ = create_session(conn, user)
    cliente = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    cliente.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    cliente.headers.update({"accept": "text/html"})
    return cliente


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    assert m, "la pantalla no publico ningun token CSRF"
    return m.group(1)


def test_la_pantalla_enciende_y_apaga_con_auditoria(servicio, auth_on):
    admin = _cliente(auth_on, "acept_admin", "admin")
    pantalla = admin.get("/admin/aceptacion-automatica")
    assert pantalla.status_code == 200, pantalla.status_code
    assert 'data-estado="activa"' in pantalla.text
    for clave in ("C1", "C2", "C3", "C4", "C5", "C6"):
        assert f'data-criterio="{clave}"' in pantalla.text

    malo = admin.post("/admin/aceptacion-automatica/estado",
                      data={"activa": "0", "csrf_token": "no-vale"})
    assert malo.status_code == 403, malo.status_code

    envio = admin.post("/admin/aceptacion-automatica/estado",
                       data={"activa": "0", "csrf_token": _csrf(pantalla.text)})
    assert envio.status_code == 303, envio.status_code
    assert 'data-estado="inactiva"' in admin.get("/admin/aceptacion-automatica").text

    politica = servicio["nuevo"]()
    eventos = politica.store.audit_events(politica.store.AMBITO_POLITICA)
    assert eventos[-1]["event_type"] == "AUTO_ACCEPTANCE_POLICY_DISABLED"
    assert eventos[-1]["quien"] == "acept_admin", (
        "ACEPTACION AUDITORIA: el cambio no dice quien lo hizo")


def test_la_pantalla_es_solo_de_administracion(servicio, auth_on):
    revisor = _cliente(auth_on, "acept_revisor", "reviewer")
    assert revisor.get("/admin/aceptacion-automatica").status_code in (302, 303, 401, 403)
    envio = revisor.post("/admin/aceptacion-automatica/estado",
                         data={"activa": "0", "csrf_token": "x"})
    assert envio.status_code in (302, 303, 401, 403)
    assert servicio["nuevo"]().estado()["activa"] is True


def test_la_ruta_de_escritura_no_admite_get(servicio, auth_on):
    admin = _cliente(auth_on, "acept_admin2", "admin")
    assert admin.get("/admin/aceptacion-automatica/estado").status_code == 405


def test_configuracion_enlaza_sin_ganar_un_formulario(servicio, auth_on):
    admin = _cliente(auth_on, "acept_admin3", "admin")
    pagina = admin.get("/admin/configuracion")
    assert pagina.status_code == 200
    assert 'href="/admin/aceptacion-automatica"' in pagina.text
    assert "<form" not in pagina.text.split('data-role="configuracion-efectiva"', 1)[1]


# ---------------------------------------------------------------------------
# La entidad que otro fragmento dio de alta mientras tanto
# ---------------------------------------------------------------------------

class _AplicadorDeMentira:
    """Registra lo que la politica pide; `existentes` es lo que el sellado vio."""

    def __init__(self, existentes):
        self._existentes = existentes
        self.pasos: list = []

    def ya_en_el_conocimiento(self, **_kw):
        return frozenset(), frozenset()

    def sellar(self, **_kw):
        self.pasos.append("sellar")
        return {"en_el_plan": 1, "revision": 1}

    def existentes(self, **_kw):
        return self._existentes

    def aprobar_enlace(self, *, entity_id, quien, **_kw):
        self.pasos.append((entity_id, quien))

    def aplicar(self, **_kw):
        self.pasos.append("aplicar")
        return {"afirmaciones_escritas": 1}


def test_un_alta_que_otro_fragmento_ya_creo_se_enlaza_y_se_resella(monkeypatch, servicio):
    from types import SimpleNamespace

    from app.services import v3_aceptacion as va

    politica = va._politica()
    resultado = politica.ResultadoCorrida(job_id="j1")
    resultado.clasificaciones.append(
        politica.Clasificacion("p1", politica.ACEPTAR_AUTO, None, ()))
    resultado.altas_aprobadas["entity:prov:a"] = "Character"
    monkeypatch.setattr(politica, "clasificar_corrida", lambda *a, **k: resultado)
    monkeypatch.setattr(va, "load_proposals", lambda *a, **k: [
        {"proposal_id": "p1", "workspace": WS, "package_runs": ["j1"]}])
    aplicador = _AplicadorDeMentira([
        {"entity_id": "entity:prov:a", "enlazable": True},
        # La nombra la corrida, pero esta politica no aprobo su alta: no se toca.
        {"entity_id": "entity:ajena", "enlazable": True},
    ])
    store = SimpleNamespace(
        decisions=lambda: [], approve_entity_alta=lambda **_k: None,
        cerrar_corrida=lambda **_k: None)
    review = SimpleNamespace(store=store, proposals_dir=None, record=lambda **_k: None)
    acta = va.AceptacionAutomatica(review, aplicador)._procesar(politica, WS, "j1", None)

    assert aplicador.pasos == [
        "sellar", ("entity:prov:a", politica.SISTEMA), "sellar", "aplicar"], aplicador.pasos
    assert acta["estado"] == va.ESTADO_APLICADA and acta["enlaces"] == 1, acta
