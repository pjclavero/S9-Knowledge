# -*- coding: utf-8 -*-
"""J-1 y G-1 desde la WEB: reintentar/cancelar/ignorar un trabajo, y deshacer.

App REAL, auth REAL, cola REAL y almacen de revision REAL (el arnes de
`test_panel_apply_desde_la_ui.py`). Lo que se afirma, por accion:

* la puerta: solo administracion (revisor 403, anonimo a /login), con CSRF
  (sin token 403), y con el panel de operaciones encendido (apagado 404);
* la regla de estado: lo que no se admite se rechaza con su codigo y SIN
  escribir; un fallo permanente no se reintenta sin confirmacion expresa;
* la auditoria: cada accion deja su linea en `panel.audit`;
* lo mismo por la API (`/api/jobs/{id}/retry|cancel|ignore`), con JSON.

G-1 sin grafo: la reversion se sustituye por un doble EN EL PUNTO EXACTO en que
el panel llama a la pieza de la consola (`cli_rollback.ejecutar_reversion`), y
se mide lo que el panel hace con cada desenlace: el estado del plan, el acta,
la cadena de auditoria y lo que la pantalla dice. Que la reversion devuelva el
grafo a S0 contra Neo4j real se mide en `test_panel_apply_desde_la_ui.py`
(`@neo4j_real`) y en `data-engine/app/tests/test_g1_deshacer_neo4j_real.py`.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3

import pytest

from app import jobs_client
from test_panel_apply_desde_la_ui import (  # noqa: F401
    FLAG_B, _aprobar_una, _aviso_de, _cliente, _cookie, _csrf, _entorno_limpio,
    _fila_de_plan, _grafo_de_mentira, _salud_aislada, _sellar, _sellado_del_arnes,
    almacenes, auth_on, cola, operador, paneles_on, real_app, revisor,
)

WS = "ws-cofradia"
PERMANENTE = "SOURCE_PACKAGE_INVALID"


# ===========================================================================
# Utillaje
# ===========================================================================

def _store():
    store = jobs_client._load_job_store()
    assert store is not None
    return store


def _trabajo(cola, *, estado: str = "pending", job_type: str = "echo",
             codigo: str | None = None) -> str:
    """Un trabajo REAL en la cola, llevado a `estado` por las funciones del motor."""
    store = _store()
    db = str(cola)
    job_id = store.create_job(WS, job_type=job_type, db_path=db, max_attempts=1)
    if estado in ("running", "failed", "complete"):
        assert store.claim_next_job("w-web", db_path=db)["job_id"] == job_id
    if estado == "failed":
        store.mark_failed(job_id, f"{codigo or 'X'}: frase", retry=False, db_path=db,
                          error_code=codigo)
    if estado == "complete":
        store.mark_complete(job_id, result={}, db_path=db)
    assert store.get_job(job_id, db_path=db)["status"] == estado
    return job_id


def _estado(cola, job_id: str) -> str:
    return _store().get_job(job_id, db_path=str(cola))["status"]


def _post(cliente, ruta: str, job_id: str, *, token: str | None, **extra):
    datos = {"trabajo": job_id, **extra}
    if token is not None:
        datos["csrf_token"] = token
    return cliente.post(f"/panel/operations/trabajos/{ruta}", data=datos)


def _formularios(html: str) -> set:
    return set(re.findall(r'data-role="form-(reintentar|cancelar|ignorar)"', html))


# ===========================================================================
# J-1 · la ficha del trabajo ofrece lo que el estado admite
# ===========================================================================

@pytest.mark.parametrize("estado, esperado", [
    ("pending", {"cancelar", "ignorar"}),
    ("running", {"cancelar"}),
    ("failed", {"reintentar", "ignorar"}),
    ("complete", set()),
])
def test_la_ficha_ofrece_solo_lo_que_el_estado_admite(
    real_app, paneles_on, cola, operador, estado, esperado
):
    job_id = _trabajo(cola, estado=estado)
    r = operador.get(f"/jobs/{job_id}")
    assert r.status_code == 200, r.status_code
    assert _formularios(r.text) == esperado, r.text[-1500:]
    if not esperado:
        assert 'data-role="sin-acciones"' in r.text
    if "cancelar" in esperado:
        # F4: la pantalla DICE que cancelar no retira propuestas ya publicadas.
        assert 'data-role="aviso-propuestas"' in r.text
        assert "no retira" in r.text.lower() or "no se retiran" in r.text.lower(), (
            "la pantalla de cancelar no avisa de que las propuestas publicadas siguen")


def test_un_fallo_permanente_pide_confirmacion_en_la_ficha(real_app, paneles_on, cola, operador):
    job_id = _trabajo(cola, estado="failed", job_type="ingest_v3", codigo=PERMANENTE)
    r = operador.get(f"/jobs/{job_id}")
    assert 'data-role="fallo-permanente"' in r.text
    assert 'name="forzar"' in r.text


def test_sin_panel_o_sin_rol_no_se_ofrece_nada(real_app, cola, operador, revisor, paneles_on):
    job_id = _trabajo(cola, estado="failed")
    # Revisor: ni un formulario (aunque vea la ficha).
    assert _formularios(revisor.get(f"/jobs/{job_id}").text) == set()
    # Panel apagado: tampoco para administracion.
    import os
    os.environ.pop(FLAG_B, None)
    assert _formularios(operador.get(f"/jobs/{job_id}").text) == set()


# ===========================================================================
# J-1 · por la web: acciones, negativos y auditoria
# ===========================================================================

def test_reintentar_desde_la_web_lo_devuelve_a_la_cola_y_lo_audita(
    real_app, paneles_on, cola, operador, caplog
):
    job_id = _trabajo(cola, estado="failed")
    with caplog.at_level(logging.INFO, logger="panel.audit"):
        r = _post(operador, "reintentar", job_id, token=_csrf(operador))
    assert r.status_code == 303
    assert r.headers["location"] == f"/jobs/{job_id}?aviso=JOB_RETRIED"
    assert _estado(cola, job_id) == "pending"
    lineas = [m.getMessage() for m in caplog.records if m.name == "panel.audit"]
    assert any("capacidad=reintento_de_trabajo" in l and "operador=apply_operador" in l
               and f"trabajo={job_id}" in l and "resultado=OK" in l
               and "codigo=JOB_RETRIED" in l for l in lineas), lineas
    # Y la ficha lo cuenta.
    pagina = operador.get(r.headers["location"])
    assert 'data-aviso-codigo="JOB_RETRIED"' in pagina.text


def test_cancelar_e_ignorar_desde_la_web(real_app, paneles_on, cola, operador):
    a = _trabajo(cola, estado="pending")
    r = _post(operador, "cancelar", a, token=_csrf(operador))
    assert _aviso_de(r) == "JOB_CANCELLED_BY_OPERATOR"
    assert _estado(cola, a) == "cancelled"

    b = _trabajo(cola, estado="running")
    r = _post(operador, "cancelar", b, token=_csrf(operador))
    assert _aviso_de(r) == "JOB_CANCEL_STOPPING"
    assert _estado(cola, b) == "cancelled"

    c = _trabajo(cola, estado="failed", codigo="UN_CODIGO")
    r = _post(operador, "ignorar", c, token=_csrf(operador))
    assert _aviso_de(r) == "JOB_IGNORED"
    job = _store().get_job(c, db_path=str(cola))
    assert (job["status"], job["error_code"]) == ("ignored", "UN_CODIGO")


@pytest.mark.parametrize("ruta, estado, codigo", [
    ("reintentar", "pending", "JOB_RETRY_NOT_ALLOWED"),
    ("cancelar", "failed", "JOB_CANCEL_NOT_ALLOWED"),
    ("cancelar", "complete", "JOB_CANCEL_NOT_ALLOWED"),
    ("ignorar", "running", "JOB_IGNORE_NOT_ALLOWED"),
])
def test_un_estado_no_admitido_se_rechaza_sin_escribir(
    real_app, paneles_on, cola, operador, ruta, estado, codigo, caplog
):
    job_id = _trabajo(cola, estado=estado)
    antes = _store().get_job(job_id, db_path=str(cola))
    with caplog.at_level(logging.INFO, logger="panel.audit"):
        r = _post(operador, ruta, job_id, token=_csrf(operador))
    assert _aviso_de(r) == codigo
    assert _store().get_job(job_id, db_path=str(cola)) == antes
    assert any("resultado=RECHAZADO" in m.getMessage() and codigo in m.getMessage()
               for m in caplog.records if m.name == "panel.audit")
    # El rechazo se pinta con su frase, no con el codigo pelado.
    pagina = operador.get(r.headers["location"]).text
    assert f'data-aviso-codigo="{codigo}"' in pagina


def test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando(
    real_app, paneles_on, cola, operador
):
    job_id = _trabajo(cola, estado="failed", job_type="ingest_v3", codigo=PERMANENTE)
    r = _post(operador, "reintentar", job_id, token=_csrf(operador))
    assert _aviso_de(r) == "JOB_RETRY_PERMANENT"
    assert _estado(cola, job_id) == "failed"
    # Un valor que no es la confirmacion expresa es un «no».
    r = _post(operador, "reintentar", job_id, token=_csrf(operador), forzar="true")
    assert _aviso_de(r) == "JOB_RETRY_PERMANENT"
    r = _post(operador, "reintentar", job_id, token=_csrf(operador), forzar="si")
    assert _aviso_de(r) == "JOB_RETRIED"
    assert _estado(cola, job_id) == "pending"


@pytest.mark.parametrize("ruta", ["reintentar", "cancelar", "ignorar"])
def test_sin_csrf_403_y_nada_cambia(real_app, paneles_on, cola, operador, ruta):
    job_id = _trabajo(cola, estado="failed" if ruta != "cancelar" else "pending")
    antes = _estado(cola, job_id)
    assert _post(operador, ruta, job_id, token=None).status_code == 403
    assert _post(operador, ruta, job_id, token="falso").status_code == 403
    assert _estado(cola, job_id) == antes


@pytest.mark.parametrize("ruta", ["reintentar", "cancelar", "ignorar"])
def test_sin_rol_de_administracion_403_y_nada_cambia(
    real_app, paneles_on, cola, revisor, ruta
):
    job_id = _trabajo(cola, estado="failed" if ruta != "cancelar" else "pending")
    antes = _estado(cola, job_id)
    r = _post(revisor, ruta, job_id, token=_csrf(revisor))
    assert r.status_code == 403, r.status_code
    assert _estado(cola, job_id) == antes


@pytest.mark.parametrize("ruta", ["reintentar", "cancelar", "ignorar"])
def test_un_anonimo_va_al_login_y_nada_cambia(real_app, paneles_on, cola, auth_on, ruta):
    from fastapi.testclient import TestClient

    anonimo = TestClient(real_app, raise_server_exceptions=False, follow_redirects=False)
    job_id = _trabajo(cola, estado="failed" if ruta != "cancelar" else "pending")
    antes = _estado(cola, job_id)
    r = anonimo.post(f"/panel/operations/trabajos/{ruta}", data={"trabajo": job_id},
                     headers={"accept": "text/html"})
    assert r.status_code in (302, 303, 401, 403), r.status_code
    assert _estado(cola, job_id) == antes


def test_con_el_panel_apagado_404(real_app, cola, operador, auth_on):
    job_id = _trabajo(cola, estado="failed")
    r = _post(operador, "reintentar", job_id, token=_csrf(operador))
    assert r.status_code == 404
    assert _estado(cola, job_id) == "failed"


def test_un_trabajo_que_no_existe_vuelve_a_la_consola(real_app, paneles_on, cola, operador):
    r = _post(operador, "cancelar", "no-existe-de-verdad", token=_csrf(operador))
    assert r.status_code == 303
    assert r.headers["location"].startswith("/panel/operations")
    assert "aviso=JOB_NOT_FOUND" in r.headers["location"]


# ===========================================================================
# J-1 · por la API
# ===========================================================================

def _api(cliente, accion: str, job_id: str, *, token: str | None, consulta: str = ""):
    cabeceras = {"accept": "application/json"}
    if token is not None:
        cabeceras["X-CSRF-Token"] = token
    return cliente.post(f"/api/jobs/{job_id}/{accion}{consulta}", headers=cabeceras)


def test_api_reintentar_cancelar_ignorar(real_app, cola, operador):
    token = _csrf(operador)
    a = _trabajo(cola, estado="failed")
    r = _api(operador, "retry", a, token=token)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "code": "JOB_RETRIED", "message": r.json()["message"]}
    assert r.json()["message"], "el acuse de la API no dice nada"
    assert _estado(cola, a) == "pending"

    r = _api(operador, "cancel", a, token=token)
    assert (r.status_code, r.json()["code"]) == (200, "JOB_CANCELLED_BY_OPERATOR")
    assert _estado(cola, a) == "cancelled"

    b = _trabajo(cola, estado="failed")
    r = _api(operador, "ignore", b, token=token)
    assert (r.status_code, r.json()["code"]) == (200, "JOB_IGNORED")
    assert _estado(cola, b) == "ignored"


def test_api_estado_no_admitido_409_con_codigo(real_app, cola, operador):
    job_id = _trabajo(cola, estado="complete")
    r = _api(operador, "cancel", job_id, token=_csrf(operador))
    assert r.status_code == 409
    assert r.json()["ok"] is False and r.json()["code"] == "JOB_CANCEL_NOT_ALLOWED"
    assert r.json()["message"]
    assert _estado(cola, job_id) == "complete"


def test_api_fallo_permanente_solo_con_forzar(real_app, cola, operador):
    job_id = _trabajo(cola, estado="failed", job_type="ingest_v3", codigo=PERMANENTE)
    token = _csrf(operador)
    r = _api(operador, "retry", job_id, token=token)
    assert (r.status_code, r.json()["code"]) == (409, "JOB_RETRY_PERMANENT")
    assert _estado(cola, job_id) == "failed"
    r = _api(operador, "retry", job_id, token=token, consulta="?forzar=true")
    assert (r.status_code, r.json()["code"]) == (200, "JOB_RETRIED")


def test_api_trabajo_inexistente_404(real_app, cola, operador):
    r = _api(operador, "cancel", "no-existe", token=_csrf(operador))
    assert (r.status_code, r.json()["code"]) == (404, "JOB_NOT_FOUND")


@pytest.mark.parametrize("accion", ["retry", "cancel", "ignore"])
def test_api_sin_csrf_403(real_app, cola, operador, accion):
    job_id = _trabajo(cola, estado="failed" if accion != "cancel" else "pending")
    antes = _estado(cola, job_id)
    assert _api(operador, accion, job_id, token=None).status_code == 403
    assert _api(operador, accion, job_id, token="falso").status_code == 403
    assert _estado(cola, job_id) == antes


@pytest.mark.parametrize("accion", ["retry", "cancel", "ignore"])
def test_api_sin_rol_403_y_anonimo_401(real_app, cola, revisor, auth_on, accion):
    from fastapi.testclient import TestClient

    job_id = _trabajo(cola, estado="failed" if accion != "cancel" else "pending")
    antes = _estado(cola, job_id)
    assert _api(revisor, accion, job_id, token=_csrf(revisor)).status_code == 403
    anonimo = TestClient(real_app, raise_server_exceptions=False)
    assert _api(anonimo, accion, job_id, token=None).status_code == 401
    assert _estado(cola, job_id) == antes


def test_api_con_la_autenticacion_apagada_403(real_app, cola, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth.config import get_auth_settings

    monkeypatch.setenv("S9K_AUTH_ENABLED", "false")
    get_auth_settings.cache_clear()
    job_id = _trabajo(cola, estado="failed")
    cliente = TestClient(real_app, raise_server_exceptions=False)
    assert _api(cliente, "retry", job_id, token=None).status_code == 403
    assert _estado(cola, job_id) == "failed"


# ===========================================================================
# G-1 · deshacer desde la web, sin grafo (doble en el punto de la consola)
# ===========================================================================

APPLY_ID = "apply:" + "ab" * 16


def _documento_de(fila: dict) -> dict:
    """Un documento de reversion con la FORMA del writer, sobre el plan sellado."""
    plan = json.loads(fila["plan_json"])
    instrucciones = []
    for op in reversed(plan.get("mutation_operations") or []):
        instrucciones.append({
            "operation_id": op.get("operation_id") or op["idempotency_key"],
            "action": "DELETE_NODE",
            "target_id": op.get("assertion_id"),
            "detail": {"label": "V3Assertion", "idempotency_key": op["idempotency_key"],
                       "workspace": fila["workspace"], "partida_id": None},
        })
    assert instrucciones, "el plan sellado no declara operaciones: no hay nada que deshacer"
    return {"workspace": fila["workspace"], "snapshot_id": "snap", "plan_hash": "h",
            "apply_id": APPLY_ID, "instructions": instrucciones, "unrecoverable": []}


def _aplicado(operador, cola, almacenes, monkeypatch, *, con_documento=True) -> dict:
    """Aprobar -> sellar -> dejar el almacen APLICADO por el camino del producto."""
    from app.services.v3_review import ReviewService

    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", WS)
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    fila = _fila_de_plan(almacenes["base"])
    store = ReviewService().store
    assert store.claim_for_apply(plan_id=fila["plan_id"], now="2026-01-01T00:00:00Z")["claimed"]
    store.record_apply_result(
        plan_id=fila["plan_id"], apply_id=APPLY_ID, ok=True, now="2026-01-01T00:00:01Z",
        applied_operations=1, notes=["APPLY_PROVENANCE_PERSISTED"],
        rollback=_documento_de(fila) if con_documento else None,
    )
    return _fila_de_plan(almacenes["base"])


@pytest.fixture
def reversion_doble(monkeypatch):
    """Sustituye `cli_rollback.ejecutar_reversion` y anota con que se le llamo."""
    from app.services import v3_apply

    modulo = v3_apply._modulo_de_reversion()
    llamadas: list = []
    respuesta: dict = {}

    def _doble(documento, **kw):
        llamadas.append({"documento": documento, **kw})
        return dict(respuesta["acta"])

    monkeypatch.setattr(modulo, "ejecutar_reversion", _doble)
    return {"llamadas": llamadas, "respuesta": respuesta}


def _confirmacion(cliente, apply_id: str = APPLY_ID):
    r = cliente.get(f"/panel/operations/deshacer?apply={apply_id}")
    return r, dict(re.findall(r'data-deshacer-([a-z-]+)="([^"]*)"', r.text))


def _deshacer(cliente, *, token, confirmo: str | None = "si", apply_id: str = APPLY_ID):
    datos = {"apply": apply_id}
    if token is not None:
        datos["csrf_token"] = token
    if confirmo is not None:
        datos["confirmo"] = confirmo
    return cliente.post("/panel/operations/deshacer", data=datos)


def _eventos(base) -> list:
    conexion = sqlite3.connect(f"file:{base}?mode=ro", uri=True)
    try:
        return [f[0] for f in conexion.execute(
            "SELECT event_type FROM decision_audit ORDER BY audit_seq")]
    finally:
        conexion.close()


def _cadena_intacta(almacenes) -> None:
    from app.services.v3_review import ReviewService

    store = ReviewService().store
    with store.connection() as conexion:
        store.verify_audit_chain(conexion, WS)


def test_la_confirmacion_dice_que_se_quitaria_y_ofrece_deshacer(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    r, attrs = _confirmacion(operador)
    assert r.status_code == 200, r.text[:300]
    assert attrs.get("estado") == "applied", attrs
    assert attrs.get("motivo") == ""
    ops = len(json.loads(fila["plan_json"])["mutation_operations"])
    m = re.search(r"data-total-hechos>(\d+)<", r.text)
    assert m and int(m.group(1)) == ops, "la pantalla no cuenta los hechos que se quitarian"
    assert 'data-role="form-deshacer"' in r.text
    assert 'name="confirmo"' in r.text and "required" in r.text
    assert reversion_doble["llamadas"] == [], "mirar la confirmacion NO puede deshacer nada"
    # Y la consola de la ingesta enlaza aqui.
    panel = operador.get(f"/panel/operations?solicitado={fila['job_id']}").text
    assert 'data-role="deshacer-lo-aplicado"' in panel
    assert f"apply={APPLY_ID}".replace(":", "%3A") in panel or f"apply={APPLY_ID}" in panel


def test_deshacer_limpio_deja_el_plan_deshecho_con_auditoria(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble, caplog
):
    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    reversion_doble["respuesta"]["acta"] = {
        "ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
        "hechos": {"deleted_nodes": 3, "deleted_relationships": 2, "deleted_marks": 1},
        "_rc": 0,
    }
    with caplog.at_level(logging.INFO, logger="panel.audit"):
        r = _deshacer(operador, token=_csrf(operador))
    assert _aviso_de(r) == "PLAN_ROLLED_BACK"
    # LA PIEZA DE LA CONSOLA, con lo que el panel tiene que pasarle.
    (llamada,) = reversion_doble["llamadas"]
    assert llamada["workspace"] == WS
    assert llamada["operator"] == "panel:apply_operador"
    assert llamada["comprobar_dependientes"] is True
    assert llamada["env"]["S9K_ALLOW_REAL_INGEST"] == "1"
    assert llamada["audit_sink"].available()
    assert len(llamada["documento"].instructions) == len(_documento_de(fila)["instructions"])

    despues = _fila_de_plan(almacenes["base"])
    assert despues["state"] == "rolled_back"
    assert despues["rolled_back_at"]
    assert json.loads(despues["rollback_outcome_json"])["outcome"] == "ROLLED_BACK"
    eventos = _eventos(almacenes["base"])
    assert eventos[-2:] == ["REVIEW_PLAN_ROLLBACK_CLAIMED", "REVIEW_PLAN_ROLLED_BACK"], eventos
    _cadena_intacta(almacenes)
    assert any("capacidad=reversion_del_plan_aplicado" in m.getMessage()
               and "resultado=OK" in m.getMessage() for m in caplog.records
               if m.name == "panel.audit")

    # La pantalla cuenta el desenlace REAL y ya no ofrece repetirlo.
    pagina, attrs = _confirmacion(operador)
    assert attrs["estado"] == "rolled_back"
    assert attrs["motivo"] == "ROLLBACK_ALREADY_DONE"
    assert 'data-role="form-deshacer"' not in pagina.text
    assert re.search(r"data-borrados-nodos>3<", pagina.text)
    # Repetir no vuelve a llamar a la reversion.
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_ALREADY_DONE"
    assert len(reversion_doble["llamadas"]) == 1


def test_un_deshacer_imposible_no_borra_y_dice_por_que(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    reversion_doble["respuesta"]["acta"] = {
        "ok": False, "outcome": "BLOCKED_DEPENDENTS",
        "dependents": [{"clase": "afirmacion", "entidad": "entity:x",
                        "predicado": "ALIADO_DE", "sujeto": "entity:x",
                        "objeto": "entity:y", "otro": "assertion:ajena"}],
        "hechos": {"ran": False}, "_rc": 1,
    }
    r = _deshacer(operador, token=_csrf(operador))
    assert _aviso_de(r) == "ROLLBACK_BLOCKED_DEPENDENTS"
    despues = _fila_de_plan(almacenes["base"])
    assert despues["state"] == "applied", "nada se borro: el plan sigue aplicado"
    assert _eventos(almacenes["base"])[-1] == "REVIEW_PLAN_ROLLBACK_FAILED"
    _cadena_intacta(almacenes)

    pagina = operador.get(r.headers["location"]).text
    assert 'data-aviso-codigo="ROLLBACK_BLOCKED_DEPENDENTS"' in pagina
    assert 'data-role="dependientes"' in pagina
    assert "ALIADO_DE" in pagina, "la pantalla no dice QUE se apoya en lo que se quitaria"
    assert 'data-role="nada-borrado"' in pagina
    # Se puede volver a intentar cuando el dependiente desaparezca.
    assert 'data-role="form-deshacer"' in pagina


def test_un_deshacer_que_no_termina_limpio_se_dice_y_se_puede_repetir(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    reversion_doble["respuesta"]["acta"] = {
        "ok": False, "outcome": "INCOMPLETE", "report": {"executed": ["x"]},
        "hechos": {"deleted_nodes": 1, "residues": 1}, "_rc": 1,
    }
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_INCOMPLETE"
    assert _fila_de_plan(almacenes["base"])["state"] == "rollback_incomplete"
    pagina, attrs = _confirmacion(operador)
    assert attrs["estado"] == "rollback_incomplete"
    assert 'data-role="residuos"' in pagina.text
    assert 'data-role="form-deshacer"' in pagina.text

    # Segundo intento, limpio.
    reversion_doble["respuesta"]["acta"] = {
        "ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
        "hechos": {"deleted_nodes": 0}, "_rc": 0,
    }
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "PLAN_ROLLED_BACK"
    assert _fila_de_plan(almacenes["base"])["state"] == "rolled_back"


def test_sin_documento_no_se_ofrece_y_se_dice(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch, con_documento=False)
    pagina, attrs = _confirmacion(operador)
    assert attrs["motivo"] == "ROLLBACK_DOCUMENT_MISSING"
    assert 'data-role="form-deshacer"' not in pagina.text
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_DOCUMENT_MISSING"
    assert reversion_doble["llamadas"] == []


def test_sin_permiso_de_escritura_no_se_ofrece(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    monkeypatch.delenv("S9K_ALLOW_REAL_INGEST", raising=False)
    pagina, _ = _confirmacion(operador)
    assert 'data-motivo="ROLLBACK_NOT_AUTHORIZED"' in pagina.text
    assert 'data-role="form-deshacer"' not in pagina.text
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_NOT_AUTHORIZED"
    assert reversion_doble["llamadas"] == []
    assert _fila_de_plan(almacenes["base"])["state"] == "applied"


def test_sin_confirmar_no_se_deshace(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    for confirmo in (None, "", "no", "true"):
        r = _deshacer(operador, token=_csrf(operador), confirmo=confirmo)
        assert _aviso_de(r) == "ROLLBACK_NOT_CONFIRMED", confirmo
    assert reversion_doble["llamadas"] == []
    assert _fila_de_plan(almacenes["base"])["state"] == "applied"


def test_deshacer_sin_csrf_403(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    assert _deshacer(operador, token=None).status_code == 403
    assert _deshacer(operador, token="falso").status_code == 403
    assert reversion_doble["llamadas"] == []
    assert _fila_de_plan(almacenes["base"])["state"] == "applied"


def test_deshacer_sin_rol_403(
    real_app, paneles_on, cola, operador, revisor, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    assert revisor.get(f"/panel/operations/deshacer?apply={APPLY_ID}").status_code == 403
    assert _deshacer(revisor, token=_csrf(revisor)).status_code == 403
    assert reversion_doble["llamadas"] == []
    assert _fila_de_plan(almacenes["base"])["state"] == "applied"


def test_un_apply_que_no_existe_se_dice_igual_que_uno_ajeno(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    otro = "apply:" + "cd" * 16
    r, _ = _confirmacion(operador, otro)
    assert r.status_code == 404
    assert 'data-deshacer-estado="sin-aplicacion"' in r.text
    assert _aviso_de(_deshacer(operador, token=_csrf(operador), apply_id=otro)) == "ROLLBACK_UNKNOWN"
    assert reversion_doble["llamadas"] == []
