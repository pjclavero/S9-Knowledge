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
import re
import sqlite3

import pytest

from app import jobs_client
from test_panel_apply_desde_la_ui import (  # noqa: F401
    FLAG_B, _aprobar_una, _aviso_de, _cliente, _cookie, _csrf, _elementos, _entorno_limpio,
    _fila_de_plan, _filas_de_plan, _grafo_de_mentira, _salud_aislada, _sellar, _sellado_del_arnes,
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
        assert _elementos(r.text, "data-role", "sin-acciones")
    if "cancelar" in esperado:
        # F4: la pantalla DICE que cancelar no retira propuestas ya publicadas.
        from app import panel_errors

        aviso = _elementos(r.text, "data-role", "aviso-propuestas")
        assert aviso, "J1-M12: la ficha no avisa de que cancelar no retira propuestas (F4)"
        # Lo que dice es la frase DECLARADA del catalogo, no otra.
        declarada = " ".join(panel_errors.AVISO_PROPUESTAS_DE_TRABAJO.split())
        assert [e["texto"] for e in aviso] == [declarada], (
            f"el aviso de propuestas no es el declarado: {[e['texto'] for e in aviso]}")


def test_un_fallo_permanente_pide_confirmacion_en_la_ficha(real_app, paneles_on, cola, operador):
    job_id = _trabajo(cola, estado="failed", job_type="ingest_v3", codigo=PERMANENTE)
    r = operador.get(f"/jobs/{job_id}")
    assert _elementos(r.text, "data-role", "fallo-permanente")
    assert _elementos(r.text, "name", "forzar", etiqueta="input")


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
    real_app, paneles_on, cola, operador, auth_on
):
    job_id = _trabajo(cola, estado="failed")
    r = _post(operador, "reintentar", job_id, token=_csrf(operador))
    assert r.status_code == 303
    assert r.headers["location"] == f"/jobs/{job_id}?aviso=JOB_RETRIED"
    assert _estado(cola, job_id) == "pending"
    # La auditoria es el EVENTO PERSISTIDO, campo a campo; no el texto del log.
    eventos = [(u, m) for e, r_, u, m in _auditoria_con_quien(auth_on)
               if e == "JOB_ACTION" and r_ == "success"]
    assert ("apply_operador", {"capacidad": "reintento_de_trabajo", "trabajo": job_id,
                               "codigo": "JOB_RETRIED", "accion": "reintentar"}) in [
        (u, {k: m.get(k) for k in ("capacidad", "trabajo", "codigo", "accion")})
        for u, m in eventos], eventos
    # Y la ficha lo cuenta.
    pagina = operador.get(r.headers["location"])
    assert _elementos(pagina.text, "data-aviso-codigo", "JOB_RETRIED")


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
    real_app, paneles_on, cola, operador, ruta, estado, codigo, auth_on
):
    job_id = _trabajo(cola, estado=estado)
    antes = _store().get_job(job_id, db_path=str(cola))
    r = _post(operador, ruta, job_id, token=_csrf(operador))
    assert _aviso_de(r) == codigo
    assert _store().get_job(job_id, db_path=str(cola)) == antes
    rechazos = [(m.get("trabajo"), m.get("codigo"))
                for e, r_, _u, m in _auditoria_con_quien(auth_on)
                if e == "JOB_ACTION" and r_ == "rejected"]
    assert (job_id, codigo) in rechazos, rechazos
    # El rechazo se pinta con su frase, no con el codigo pelado.
    pagina = operador.get(r.headers["location"]).text
    assert _elementos(pagina, "data-aviso-codigo", codigo)


def test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando(
    real_app, paneles_on, cola, operador
):
    job_id = _trabajo(cola, estado="failed", job_type="ingest_v3", codigo=PERMANENTE)
    r = _post(operador, "reintentar", job_id, token=_csrf(operador))
    assert _aviso_de(r) == "JOB_RETRY_PERMANENT"
    assert _estado(cola, job_id) == "failed"
    # Un valor que no es la confirmacion expresa es un «no».
    r = _post(operador, "reintentar", job_id, token=_csrf(operador), forzar="true")
    assert _aviso_de(r) == "JOB_RETRY_PERMANENT", (
        "J1-M11: un valor de forzar que no es la confirmacion expresa se tomo como si")
    r = _post(operador, "reintentar", job_id, token=_csrf(operador), forzar="si")
    assert _aviso_de(r) == "JOB_RETRIED"
    assert _estado(cola, job_id) == "pending"


@pytest.mark.parametrize("ruta", ["reintentar", "cancelar", "ignorar"])
def test_sin_csrf_403_y_nada_cambia(real_app, paneles_on, cola, operador, ruta):
    job_id = _trabajo(cola, estado="failed" if ruta != "cancelar" else "pending")
    antes = _estado(cola, job_id)
    for token in (None, "falso"):
        codigo = _post(operador, ruta, job_id, token=token).status_code
        assert codigo == 403, f"J1-M7: la web de {ruta} acepto token={token!r}: {codigo}"
    assert _estado(cola, job_id) == antes


@pytest.mark.parametrize("ruta", ["reintentar", "cancelar", "ignorar"])
def test_sin_rol_de_administracion_403_y_nada_cambia(
    real_app, paneles_on, cola, revisor, ruta
):
    job_id = _trabajo(cola, estado="failed" if ruta != "cancelar" else "pending")
    antes = _estado(cola, job_id)
    r = _post(revisor, ruta, job_id, token=_csrf(revisor))
    assert r.status_code == 403, (
        f"J1-M10: la web de {ruta} no exigio administracion: {r.status_code}")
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


def test_api_reintentar_cancelar_ignorar(real_app, paneles_on, cola, operador):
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


def test_api_estado_no_admitido_409_con_codigo(real_app, paneles_on, cola, operador):
    job_id = _trabajo(cola, estado="complete")
    r = _api(operador, "cancel", job_id, token=_csrf(operador))
    assert r.status_code == 409
    assert r.json()["ok"] is False and r.json()["code"] == "JOB_CANCEL_NOT_ALLOWED"
    assert r.json()["message"]
    assert _estado(cola, job_id) == "complete"


def test_api_fallo_permanente_solo_con_forzar(real_app, paneles_on, cola, operador):
    job_id = _trabajo(cola, estado="failed", job_type="ingest_v3", codigo=PERMANENTE)
    token = _csrf(operador)
    r = _api(operador, "retry", job_id, token=token)
    assert (r.status_code, r.json()["code"]) == (409, "JOB_RETRY_PERMANENT")
    assert _estado(cola, job_id) == "failed"
    r = _api(operador, "retry", job_id, token=token, consulta="?forzar=true")
    assert (r.status_code, r.json()["code"]) == (200, "JOB_RETRIED")


def test_api_trabajo_inexistente_404(real_app, paneles_on, cola, operador):
    r = _api(operador, "cancel", "no-existe", token=_csrf(operador))
    assert (r.status_code, r.json()["code"]) == (404, "JOB_NOT_FOUND")


@pytest.mark.parametrize("accion", ["retry", "cancel", "ignore"])
def test_api_sin_csrf_403(real_app, paneles_on, cola, operador, accion):
    job_id = _trabajo(cola, estado="failed" if accion != "cancel" else "pending")
    antes = _estado(cola, job_id)
    for token in (None, "falso"):
        codigo = _api(operador, accion, job_id, token=token).status_code
        assert codigo == 403, f"J1-M8: la API de {accion} acepto token={token!r}: {codigo}"
    assert _estado(cola, job_id) == antes


@pytest.mark.parametrize("accion", ["retry", "cancel", "ignore"])
def test_api_sin_rol_403_y_anonimo_401(real_app, paneles_on, cola, revisor, auth_on, accion):
    from fastapi.testclient import TestClient

    job_id = _trabajo(cola, estado="failed" if accion != "cancel" else "pending")
    antes = _estado(cola, job_id)
    codigo = _api(revisor, accion, job_id, token=_csrf(revisor)).status_code
    assert codigo == 403, f"J1-M9: la API de {accion} no exigio administracion: {codigo}"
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
    assert _elementos(r.text, "data-role", "form-deshacer", etiqueta="form")
    (casilla,) = _elementos(r.text, "name", "confirmo", etiqueta="input")
    assert "required" in casilla["atributos"], "la casilla de confirmacion no es obligatoria"
    assert reversion_doble["llamadas"] == [], "mirar la confirmacion NO puede deshacer nada"
    # Y la consola de la ingesta enlaza aqui.
    panel = operador.get(f"/panel/operations?solicitado={fila['job_id']}").text
    from urllib.parse import parse_qs, urlsplit

    enlaces = [parse_qs(urlsplit(e["atributos"].get("href", "")).query).get("apply")
               for e in _elementos(panel, "data-role", "deshacer-lo-aplicado", etiqueta="a")]
    assert enlaces and all(a == [APPLY_ID] for a in enlaces), enlaces


def test_deshacer_limpio_deja_el_plan_deshecho_con_auditoria(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble, auth_on
):
    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    reversion_doble["respuesta"]["acta"] = {
        "ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
        "hechos": {"deleted_nodes": 3, "deleted_relationships": 2, "deleted_marks": 1},
        "_rc": 0,
    }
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
    hechos = [(u, m.get("apply"), m.get("codigo"))
              for e, r_, u, m in _auditoria_con_quien(auth_on)
              if e == "APPLY_ROLLBACK" and r_ == "success"
              and m.get("capacidad") == "reversion_del_plan_aplicado"]
    assert hechos == [("apply_operador", APPLY_ID, "PLAN_ROLLED_BACK")], hechos

    # La pantalla cuenta el desenlace REAL y ya no ofrece repetirlo.
    pagina, attrs = _confirmacion(operador)
    assert attrs["estado"] == "rolled_back"
    assert attrs["motivo"] == "ROLLBACK_ALREADY_DONE"
    assert not _elementos(pagina.text, "data-role", "form-deshacer")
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
    assert despues["state"] == "applied", (
        "G1-M17: un deshacer que no borro nada dejo el plan como deshecho")
    assert _eventos(almacenes["base"])[-1] == "REVIEW_PLAN_ROLLBACK_FAILED"
    _cadena_intacta(almacenes)

    pagina = operador.get(r.headers["location"]).text
    assert _elementos(pagina, "data-aviso-codigo", "ROLLBACK_BLOCKED_DEPENDENTS")
    assert _elementos(pagina, "data-role", "dependientes")
    predicados = [e["texto"] for e in _elementos(pagina, "data-dependiente-predicado")]
    assert predicados == ["ALIADO_DE"], (
        f"la pantalla no dice QUE se apoya en lo que se quitaria: {predicados}")
    assert _elementos(pagina, "data-role", "nada-borrado")
    # Se puede volver a intentar cuando el dependiente desaparezca.
    assert _elementos(pagina, "data-role", "form-deshacer")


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
    assert _elementos(pagina.text, "data-role", "residuos")
    assert _elementos(pagina.text, "data-role", "form-deshacer")

    # Segundo intento, limpio.
    reversion_doble["respuesta"]["acta"] = {
        "ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
        "hechos": {"deleted_nodes": 0}, "_rc": 0,
    }
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "PLAN_ROLLED_BACK"
    assert _fila_de_plan(almacenes["base"])["state"] == "rolled_back"


def _paquete_con_regiones(propuestas, digito: str, *, workspace: str, job_id: str,
                          fragmentos) -> None:
    """Un paquete de revision con la FORMA del exportador que cita regiones (F-2):
    cada evidencia con caja lleva su `fragment_id`, y el sobre su corrida."""
    propuestas.mkdir(parents=True, exist_ok=True)
    caja = {"x": 0.1, "y": 0.1, "width": 0.5, "height": 0.2}
    documento = {
        "workspace": workspace,
        "run": {"job_id": job_id},
        "items": [{"evidence": {"start": 0, "end": 1, "literal_text": "x",
                                "bbox": dict(caja), "fragment_id": f}}
                  for f in fragmentos],
        "resolved": [],
    }
    (propuestas / f"{workspace}--{digito * 64}.json").write_text(
        json.dumps(documento), encoding="utf-8")


def test_deshacer_retira_los_recortes_que_dejo_ese_trabajo(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    """G-1 + F-2 (punto 4 de la revision de #309): al deshacer LIMPIO un apply se
    borran los recortes de region que dejo SU trabajo. No los que cita tambien
    otro trabajo del juego, ni los de otro juego; y un deshacer que no termina
    limpio no borra ninguno."""
    from app import recortes

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    job_id = fila["job_id"]
    propuestas = almacenes["propuestas"]
    _paquete_con_regiones(propuestas, "a", workspace=WS, job_id=job_id,
                          fragmentos=["frag:propio", "frag:compartido"])
    _paquete_con_regiones(propuestas, "b", workspace=WS, job_id="otro-trabajo",
                          fragmentos=["frag:compartido", "frag:ajeno"])
    _paquete_con_regiones(propuestas, "c", workspace="ws-otro-juego", job_id=job_id,
                          fragmentos=["frag:propio"])
    base = recortes.almacen()
    assert base is not None and base.resolve() == propuestas.resolve(), (base, propuestas)
    ficheros = {
        (ws, f): recortes.ruta(base, ws, f)
        for ws, f in ((WS, "frag:propio"), (WS, "frag:compartido"), (WS, "frag:ajeno"),
                      ("ws-otro-juego", "frag:propio"))
    }
    for ruta in ficheros.values():
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(recortes.FIRMA_PNG + b"recorte")

    # Un deshacer que NO termina limpio no toca ningun recorte.
    reversion_doble["respuesta"]["acta"] = {
        "ok": False, "outcome": "INCOMPLETE", "report": {"executed": ["x"]},
        "hechos": {"deleted_nodes": 1, "residues": 1}, "_rc": 1,
    }
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_INCOMPLETE"
    quedan = sorted(k for k, r in ficheros.items() if r.exists())
    assert quedan == sorted(ficheros), (
        f"G1-F2-recortes: un deshacer INCOMPLETO borro recortes: quedan {quedan}")

    reversion_doble["respuesta"]["acta"] = {
        "ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
        "hechos": {"deleted_nodes": 1}, "_rc": 0,
    }
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "PLAN_ROLLED_BACK"
    assert not ficheros[(WS, "frag:propio")].exists(), (
        "G1-F2-recortes: deshacer el apply deja en disco el recorte de region que "
        "genero su trabajo")
    vivos = {k for k, r in ficheros.items() if r.exists()}
    assert vivos == {(WS, "frag:compartido"), (WS, "frag:ajeno"),
                     ("ws-otro-juego", "frag:propio")}, (
        f"G1-F2-recortes: deshacer borro un recorte que no era solo de su trabajo: "
        f"quedan {sorted(vivos)}")


def test_sin_documento_no_se_ofrece_y_se_dice(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch, con_documento=False)
    pagina, attrs = _confirmacion(operador)
    assert attrs["motivo"] == "ROLLBACK_DOCUMENT_MISSING"
    assert not _elementos(pagina.text, "data-role", "form-deshacer")
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_DOCUMENT_MISSING"
    assert reversion_doble["llamadas"] == []


def test_sin_permiso_de_escritura_no_se_ofrece(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    monkeypatch.delenv("S9K_ALLOW_REAL_INGEST", raising=False)
    pagina, _ = _confirmacion(operador)
    assert _elementos(pagina.text, "data-motivo", "ROLLBACK_NOT_AUTHORIZED")
    assert not _elementos(pagina.text, "data-role", "form-deshacer")
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_NOT_AUTHORIZED"
    assert reversion_doble["llamadas"] == []
    assert _fila_de_plan(almacenes["base"])["state"] == "applied"


def test_sin_confirmar_no_se_deshace(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    for confirmo in (None, "", "no", "true"):
        r = _deshacer(operador, token=_csrf(operador), confirmo=confirmo)
        assert _aviso_de(r) == "ROLLBACK_NOT_CONFIRMED", (
            f"G1-M13: se deshizo sin la casilla de confirmacion (confirmo={confirmo!r})")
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
    assert _elementos(r.text, "data-deshacer-estado", "sin-aplicacion")
    assert _aviso_de(_deshacer(operador, token=_csrf(operador), apply_id=otro)) == "ROLLBACK_UNKNOWN"
    assert reversion_doble["llamadas"] == []


# ===========================================================================
# Revision del PR #310 · P3: un fallo a mitad NO es «no se borro nada»
# ===========================================================================

def test_un_deshacer_de_desenlace_incierto_no_vuelve_a_aplicado_ni_dice_nada_borrado(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    reversion_doble["respuesta"]["acta"] = {
        "ok": False, "outcome": "ERROR", "error": "ConnectionError: se cayo",
        "fase": "confirmando", "borrado_incierto": True,
        "hechos": {"ran": None, "deleted_anything": None}, "_rc": 1,
    }
    r = _deshacer(operador, token=_csrf(operador))
    assert _aviso_de(r) == "ROLLBACK_UNCERTAIN", (
        "J1G1-P3-incierto: un fallo al confirmar se presento como otra cosa")
    assert _fila_de_plan(almacenes["base"])["state"] == "rollback_incomplete", (
        "J1G1-P3-incierto: con borrado incierto el plan volvio a su estado anterior")
    pagina = operador.get(r.headers["location"]).text
    assert _elementos(pagina, "data-role", "borrado-incierto")
    assert not _elementos(pagina, "data-role", "nada-borrado"), (
        "J1G1-P3-incierto: la pantalla dice «no se borro nada» sin saberlo")
    assert _elementos(pagina, "data-role", "form-deshacer"), "no se ofrece reintentar"
    _cadena_intacta(almacenes)


def test_una_reversion_huerfana_se_da_por_interrumpida_y_se_puede_reintentar(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    from app.services.v3_review import ReviewService

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    store = ReviewService().store
    # El proceso que deshacia murio hace mucho: la fila se quedo `rolling_back`.
    assert store.claim_for_rollback(plan_id=fila["plan_id"],
                                    now="2026-01-01T00:00:02Z")["claimed"]
    pagina, attrs = _confirmacion(operador)
    assert attrs["estado"] == "rollback_incomplete", (
        f"J1G1-P3-huerfana: un rolling_back huerfano no se reconcilio: {attrs}")
    assert _elementos(pagina.text, "data-role", "borrado-incierto")
    assert "REVIEW_PLAN_ROLLBACK_INTERRUPTED" in _eventos(almacenes["base"])
    _cadena_intacta(almacenes)
    reversion_doble["respuesta"]["acta"] = {
        "ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
        "hechos": {"deleted_nodes": 0}, "_rc": 0,
    }
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "PLAN_ROLLED_BACK"


def test_una_reversion_en_curso_reciente_no_se_libera(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    from app.services import v3_apply
    from app.services.v3_review import ReviewService

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    store = ReviewService().store
    assert store.claim_for_rollback(plan_id=fila["plan_id"], now=v3_apply._ahora())["claimed"]
    _, attrs = _confirmacion(operador)
    assert attrs["estado"] == "rolling_back", (
        "J1G1-P3-reciente: se libero una reversion que puede estar viva")


# ===========================================================================
# Revision del PR #310 · P2: deshacer y aplicar se excluyen en el mismo juego
# ===========================================================================

def _otro_plan_en(base, estado: str, latido: str | None = None) -> None:
    """Otro plan del MISMO juego, en ``estado``. ``latido``: su ultimo latido
    (`None` = ninguno: una reserva huerfana)."""
    conexion = sqlite3.connect(str(base))
    try:
        conexion.execute(
            "INSERT INTO sealed_plans (plan_id, workspace, job_id, revision, state, "
            "plan_json, plan_hash, decision_ids_json, proposal_ids_json, sealed_at, "
            "latido_at) "
            "VALUES ('plan:otro', ?, 'job-otro', 1, ?, '{}', 'h', '[]', '[]', "
            "'2026-01-01T00:00:00Z', ?)", (WS, estado, latido))
        conexion.commit()
    finally:
        conexion.close()


def test_no_se_deshace_mientras_hay_un_apply_en_vuelo_en_el_mismo_juego(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    from app.services import v3_apply

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    # Un apply VIVO: su latido es de ahora mismo.
    _otro_plan_en(almacenes["base"], "applying", latido=v3_apply._ahora())
    reversion_doble["respuesta"]["acta"] = {"ok": True, "outcome": "ROLLED_BACK",
                                            "report": {}, "hechos": {}, "_rc": 0}
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "ROLLBACK_WAITS_APPLY", (
        "J1G1-P2-deshacer-con-apply: se deshizo con un apply en vuelo en el mismo juego")
    assert reversion_doble["llamadas"] == []
    estados = {f["plan_id"]: f["state"] for f in _filas_de_plan(almacenes["base"])}
    assert estados[fila["plan_id"]] == "applied", estados


def test_un_apply_huerfano_de_otro_plan_no_bloquea_el_deshacer(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    """Revision de #310 (P2). Un `applying` sin latido reciente no escribe nada:
    no puede bloquear para siempre el deshacer de OTROS planes del juego."""
    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    _otro_plan_en(almacenes["base"], "applying", latido="2026-01-01T00:00:00Z")
    reversion_doble["respuesta"]["acta"] = {"ok": True, "outcome": "ROLLED_BACK",
                                            "report": {}, "hechos": {}, "_rc": 0}
    aviso = _aviso_de(_deshacer(operador, token=_csrf(operador)))
    assert aviso == "PLAN_ROLLED_BACK", (
        f"J1G1-P2-huerfano-vivo: un apply huerfano de otro plan bloqueo el deshacer: {aviso}")
    estados = {f["plan_id"]: f["state"] for f in _filas_de_plan(almacenes["base"])}
    assert estados[fila["plan_id"]] == "rolled_back", estados
    assert estados["plan:otro"] == "applying", "el apply huerfano ajeno no es cosa de este deshacer"


def test_el_apply_propio_huerfano_se_dice_y_no_promete_un_momento(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """El plan propio en `applying`: vivo -> «vuelve en un momento»; huerfano
    -> se dice que dejo de dar senales y no se promete nada."""
    from app import panel_errors
    from app.services import v3_apply

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    for latido, esperado in (("2026-01-01T00:00:00Z", "ROLLBACK_PLAN_APPLY_ORPHANED"),
                             (v3_apply._ahora(), "ROLLBACK_PLAN_STILL_APPLYING")):
        conexion = sqlite3.connect(str(almacenes["base"]))
        try:
            conexion.execute("UPDATE sealed_plans SET state='applying', latido_at=? "
                             "WHERE plan_id=?", (latido, fila["plan_id"]))
            conexion.commit()
        finally:
            conexion.close()
        pagina, attrs = _confirmacion(operador)
        assert attrs.get("motivo") == esperado, (
            f"J1G1-P2-apply-propio: con latido {latido} el motivo es {attrs.get('motivo')}")
        # La pantalla dice la frase DECLARADA para ESE motivo, y la del huerfano
        # no es la de «vuelve en un momento» del que sigue vivo.
        (motivo,) = _elementos(pagina.text, "data-motivo", esperado, etiqueta="p")
        assert motivo["texto"] == " ".join(panel_errors.CATALOGO[esperado].split()), (
            f"J1G1-P2-apply-propio: la frase de {esperado} no es la declarada: "
            f"{motivo['texto']!r}")
    assert (panel_errors.CATALOGO["ROLLBACK_PLAN_APPLY_ORPHANED"]
            != panel_errors.CATALOGO["ROLLBACK_PLAN_STILL_APPLYING"]), (
        "J1G1-P2-apply-propio: a un apply huerfano se le promete «un momento»")


def test_no_se_aplica_mientras_se_deshace_algo_del_mismo_juego(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    from app.services.v3_review import ReviewService

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    _otro_plan_en(almacenes["base"], "sealed")
    store = ReviewService().store
    assert store.claim_for_rollback(plan_id=fila["plan_id"],
                                    now="2026-01-01T00:00:02Z")["claimed"]
    tomado = store.claim_for_apply(plan_id="plan:otro", now="2026-01-01T00:00:03Z")
    assert tomado["claimed"] is False, (
        "J1G1-P2-apply-con-deshacer: se tomo un plan para aplicar con una reversion en curso")
    assert tomado["reversion_en_curso"] is True


def test_una_reversion_huerfana_no_bloquea_para_siempre_los_applies_del_juego(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """La exclusion no puede convertirse en un candado eterno: si el proceso que
    deshacia murio (su latido caduco), la reserva del apply la da por
    interrumpida (en su misma transaccion) y toma el plan."""
    from app.services.v3_review import ReviewService

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    _otro_plan_en(almacenes["base"], "sealed")
    store = ReviewService().store
    assert store.claim_for_rollback(plan_id=fila["plan_id"],
                                    now="2026-01-01T00:00:02Z")["claimed"]
    tarde = "2026-01-01T01:00:00Z"  # una hora sin latir
    tomado = store.claim_for_apply(plan_id="plan:otro", now=tarde)
    assert tomado["claimed"] is True, (
        "J1G1-P3-huerfana-apply: una reversion huerfana bloqueo el apply del juego")
    estados = {f["plan_id"]: f["state"] for f in _filas_de_plan(almacenes["base"])}
    assert estados[fila["plan_id"]] == "rollback_incomplete", estados


def test_una_reversion_lenta_que_sigue_latiendo_no_se_libera_nunca(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Revision de #310 (P2): «viva» lo dice el LATIDO, no el reloj de arranque.
    Una reversion que empezo hace mucho pero sigue latiendo no se da por
    huerfana; una que dejo de latir, si, aunque empezara hace poco."""
    from app.services.v3_review import ReviewService

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    store = ReviewService().store
    inicio = "2026-01-01T00:00:00Z"
    tomado = store.claim_for_rollback(plan_id=fila["plan_id"], now=inicio)
    assert tomado["claimed"] and tomado["token"]
    # Lleva casi una hora, y su ultimo latido es de hace 10 s.
    assert store.renovar_latido(plan_id=fila["plan_id"], now="2026-01-01T00:59:50Z",
                                token=tomado["token"])
    assert store.liberar_reversiones_huerfanas(now="2026-01-01T01:00:00Z") == [], (
        "J1G1-P2-latido: se libero una reversion LENTA que seguia latiendo")
    assert {f["plan_id"]: f["state"] for f in _filas_de_plan(almacenes["base"])}[
        fila["plan_id"]] == "rolling_back"
    # Otro latido con un token que no es el suyo no la mantiene viva.
    assert not store.renovar_latido(plan_id=fila["plan_id"], now="2026-01-01T01:00:30Z",
                                    token="otro")
    # Deja de latir: un minuto despues del ultimo latido, huerfana.
    assert store.liberar_reversiones_huerfanas(now="2026-01-01T01:00:50Z") == [
        fila["plan_id"]], "J1G1-P2-latido: una reserva sin latido no se libero"


def test_el_latido_se_renueva_desde_otro_hilo_y_se_para_al_salir():
    """`_Latido` late mientras la operacion trabaja (en su hilo) y se calla al
    terminar; si la reserva ya no es suya, deja de latir por si solo."""
    import time

    from app.services import v3_apply

    class _Almacen:
        def __init__(self, suya: bool = True):
            self.latidos: list = []
            self.suya = suya

        def renovar_latido(self, *, plan_id, now, token=None):
            self.latidos.append((plan_id, token))
            return self.suya

    almacen = _Almacen()
    with v3_apply._Latido(almacen, "plan:x", token="t", cada_s=0.05):
        limite = time.monotonic() + 5
        while len(almacen.latidos) < 2 and time.monotonic() < limite:
            time.sleep(0.02)
    assert len(almacen.latidos) >= 2, (
        f"J1G1-P2-latido: la reserva no late mientras se trabaja: {almacen.latidos}")
    assert set(almacen.latidos) == {("plan:x", "t")}
    vistos = len(almacen.latidos)
    time.sleep(0.2)
    assert len(almacen.latidos) == vistos, "el latido sigue tras terminar la operacion"

    ajena = _Almacen(suya=False)
    with v3_apply._Latido(ajena, "plan:y", cada_s=0.05):
        time.sleep(0.4)
    assert len(ajena.latidos) == 1, "siguio latiendo sobre una reserva que ya no era suya"


def test_el_desenlace_tardio_de_una_reserva_liberada_no_pisa_al_siguiente(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble
):
    """Revision de #310 (P2). Mientras una reversion espera a Neo4j, su reserva
    se da por huerfana y la toma otro intento. El desenlace del primero NO se
    escribe sobre la reserva del segundo: va a la cadena, y la pantalla lo dice."""
    from app.services import v3_apply
    from app.services.v3_review import ReviewService

    fila = _aplicado(operador, cola, almacenes, monkeypatch)
    store = ReviewService().store
    modulo = v3_apply._modulo_de_reversion()
    segundo: dict = {}

    def _tarda_y_entretanto_la_toma_otro(documento, **kw):  # noqa: ARG001
        futuro = "2099-01-01T00:00:00Z"
        assert store.liberar_reversiones_huerfanas(now=futuro) == [fila["plan_id"]]
        segundo.update(store.claim_for_rollback(plan_id=fila["plan_id"], now=futuro))
        return {"ok": True, "outcome": "ROLLED_BACK", "report": {"executed": []},
                "hechos": {"deleted_nodes": 3}, "_rc": 0}

    monkeypatch.setattr(modulo, "ejecutar_reversion", _tarda_y_entretanto_la_toma_otro)
    aviso = _aviso_de(_deshacer(operador, token=_csrf(operador)))
    assert segundo.get("claimed"), segundo
    filas = {f["plan_id"]: f for f in _filas_de_plan(almacenes["base"])}
    assert filas[fila["plan_id"]]["state"] == "rolling_back", (
        "J1G1-P2-token: el desenlace tardio piso la reserva del siguiente intento: "
        f"{filas[fila['plan_id']]['state']}")
    assert filas[fila["plan_id"]]["reserva_token"] == segundo["token"]
    assert aviso == "ROLLBACK_RESULT_AFTER_RELEASE", (
        f"J1G1-P2-token: la pantalla no dice que el desenlace llego tarde: {aviso}")
    assert "REVIEW_PLAN_ROLLBACK_RESULT_AFTER_RELEASE" in _eventos(almacenes["base"]), (
        "J1G1-P2-token: el desenlace real del primer intento se perdio")
    _cadena_intacta(almacenes)
    # El segundo intento SI escribe sobre su propia reserva.
    assert store.record_rollback_result(
        plan_id=fila["plan_id"], ok=True, now="2099-01-01T00:00:10Z", operator="x",
        acta={"ok": True, "outcome": "ROLLED_BACK"}, token=segundo["token"]) is True

# ===========================================================================
# Revision del PR #310 · P5: la API obedece al interruptor del panel
# ===========================================================================

@pytest.mark.parametrize("accion", ["retry", "cancel", "ignore"])
def test_api_con_el_panel_apagado_404_y_nada_cambia(real_app, cola, operador, accion):
    job_id = _trabajo(cola, estado="failed" if accion != "cancel" else "pending")
    antes = _estado(cola, job_id)
    r = _api(operador, accion, job_id, token=_csrf(operador))
    assert r.status_code == 404, (
        f"J1G1-P5-interruptor: la API de {accion} respondio {r.status_code} con el panel apagado")
    assert _estado(cola, job_id) == antes


def test_las_rutas_de_la_api_estan_declaradas_en_el_hueco_B(real_app):
    from app.chassis import (
        capabilities_for_slot, iter_mounted_routes, route_path, write_methods,
    )

    declaradas = {(c.path, tuple(sorted(c.methods)))
                  for c in capabilities_for_slot("B", via="api")}
    montadas = {
        (route_path(r), tuple(sorted(write_methods(r))))
        for r in iter_mounted_routes(real_app)
        if write_methods(r) and route_path(r).startswith("/api/jobs/")
    }
    assert montadas == declaradas, (montadas, declaradas)
    assert len(declaradas) == 3


# ===========================================================================
# Revision del PR #310 · P8: la auditoria persiste, tambien los rechazos
# ===========================================================================

def _auditoria(db) -> list:
    conexion = sqlite3.connect(str(db))
    try:
        return [
            (f[0], f[1], json.loads(f[2] or "{}"))
            for f in conexion.execute(
                "SELECT event_type, result, metadata_json FROM audit_events ORDER BY id")
        ]
    finally:
        conexion.close()


def _auditoria_con_quien(db) -> list:
    """Como `_auditoria`, con el usuario que la tabla atribuye a cada evento."""
    conexion = sqlite3.connect(str(db))
    try:
        return [
            (f[0], f[1], f[2], json.loads(f[3] or "{}"))
            for f in conexion.execute(
                "SELECT event_type, result, username_snapshot, metadata_json "
                "FROM audit_events ORDER BY id")
        ]
    finally:
        conexion.close()


def test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos(
    real_app, paneles_on, cola, operador, revisor, auth_on
):
    # Los dos se crean ANTES de reintentar: reintentado, `a` vuelve a `pending`
    # y `_trabajo` (que reclama el siguiente) lo tomaria en lugar de `b`.
    a = _trabajo(cola, estado="failed")
    b = _trabajo(cola, estado="failed")
    assert _aviso_de(_post(operador, "reintentar", a, token=_csrf(operador))) == "JOB_RETRIED"
    assert _api(operador, "ignore", b, token=_csrf(operador)).status_code == 200
    assert _post(operador, "cancelar", a, token="falso").status_code == 403
    assert _api(operador, "cancel", a, token="falso").status_code == 403
    assert _post(revisor, "ignorar", a, token=_csrf(revisor)).status_code == 403
    assert _api(revisor, "ignore", a, token=_csrf(revisor)).status_code == 403

    eventos = _auditoria(auth_on)
    acciones = [(e, r, m.get("capacidad"), m.get("codigo")) for e, r, m in eventos
                if e == "JOB_ACTION"]
    assert ("JOB_ACTION", "success", "reintento_de_trabajo", "JOB_RETRIED") in acciones, (
        f"J1G1-P8-persistencia: la accion por la web no quedo en audit_events: {eventos}")
    assert ("JOB_ACTION", "success", "ignorado_de_trabajo_por_api", "JOB_IGNORED") in acciones, (
        f"J1G1-P8-persistencia: la accion por la API no quedo en audit_events: {eventos}")
    denegados = sorted((m.get("capacidad"), m.get("motivo")) for e, r, m in eventos
                       if e == "ACCESS_DENIED" and r == "denied")
    assert ("cancelacion_de_trabajo", "CSRF") in denegados, (
        f"J1G1-P8-rechazos: el CSRF invalido de la web no se audito: {denegados}")
    assert ("cancelacion_de_trabajo_por_api", "CSRF") in denegados, (
        f"J1G1-P8-rechazos: el CSRF invalido de la API no se audito: {denegados}")
    assert ("ignorado_de_trabajo", "ROL") in denegados, (
        f"J1G1-P8-rechazos: el rol insuficiente en la web no se audito: {denegados}")
    assert ("ignorado_de_trabajo_por_api", "ROL") in denegados, (
        f"J1G1-P8-rechazos: el rol insuficiente en la API no se audito: {denegados}")


def test_con_la_autenticacion_apagada_los_rechazos_no_llenan_la_auditoria(
    real_app, paneles_on, cola, auth_on
):
    """Revision de #310 (P3). Con la auth apagada la API de administracion
    rechaza a todos por construccion y no hay a quien atribuir: no se persiste
    una fila por peticion (decision documentada en `auditoria_operaciones`)."""
    import os as _os

    from fastapi.testclient import TestClient

    from app.auth.config import get_auth_settings

    job_id = _trabajo(cola, estado="failed")
    antes = len(_auditoria(auth_on))
    _os.environ["S9K_AUTH_ENABLED"] = "false"
    get_auth_settings.cache_clear()
    try:
        cliente = TestClient(real_app, raise_server_exceptions=False)
        for _ in range(5):
            assert _api(cliente, "retry", job_id, token=None).status_code == 403
    finally:
        _os.environ["S9K_AUTH_ENABLED"] = "true"
        get_auth_settings.cache_clear()
    assert len(_auditoria(auth_on)) == antes, (
        "J1G1-P8-auth-apagada: cada rechazo anonimo con la auth apagada dejo una fila")


def test_deshacer_deja_auditoria_persistente(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, reversion_doble, auth_on
):
    _aplicado(operador, cola, almacenes, monkeypatch)
    assert _deshacer(operador, token="falso").status_code == 403
    assert _aviso_de(_deshacer(operador, token=_csrf(operador), confirmo="")) == (
        "ROLLBACK_NOT_CONFIRMED")
    reversion_doble["respuesta"]["acta"] = {"ok": True, "outcome": "ROLLED_BACK",
                                            "report": {}, "hechos": {}, "_rc": 0}
    assert _aviso_de(_deshacer(operador, token=_csrf(operador))) == "PLAN_ROLLED_BACK"
    eventos = [(e, r, m.get("codigo") or m.get("motivo")) for e, r, m in _auditoria(auth_on)
               if m.get("capacidad") == "reversion_del_plan_aplicado"]
    assert eventos == [
        ("ACCESS_DENIED", "denied", "CSRF"),
        ("APPLY_ROLLBACK", "rejected", "ROLLBACK_NOT_CONFIRMED"),
        ("APPLY_ROLLBACK", "success", "PLAN_ROLLED_BACK"),
    ], f"J1G1-P8-deshacer: la auditoria persistente de deshacer no es la esperada: {eventos}"


# ===========================================================================
# Revision del PR #310 · P9: cancelar un pendiente dice la verdad
# ===========================================================================

@pytest.mark.parametrize("publico, esperado", [
    (False, "JOB_CANCELLED_BY_OPERATOR"),
    (True, "ACUSE_CANCELADO_CON_PROPUESTAS_PREVIAS"),
    (None, "ACUSE_CANCELADO_SIN_SABER_SI_PUBLICO"),
])
def test_cancelar_un_pendiente_dice_si_una_corrida_anterior_dejo_propuestas(
    real_app, paneles_on, cola, operador, monkeypatch, publico, esperado
):
    from app import jobs_acciones, panel_errors

    vistos: list = []

    def _dejo(job_id):
        vistos.append(job_id)
        return publico

    monkeypatch.setattr(jobs_acciones, "dejo_propuestas", _dejo)
    job_id = _trabajo(cola, estado="pending")
    r = _post(operador, "cancelar", job_id, token=_csrf(operador))
    assert _aviso_de(r) == "JOB_CANCELLED_BY_OPERATOR"
    pagina = operador.get(r.headers["location"]).text
    frase = (panel_errors.ACUSES_DE_TRABAJO["JOB_CANCELLED_BY_OPERATOR"]
             if esperado == "JOB_CANCELLED_BY_OPERATOR" else getattr(panel_errors, esperado))
    acuses = [e["texto"] for e in _elementos(pagina, "data-aviso-codigo",
                                             "JOB_CANCELLED_BY_OPERATOR")]
    assert acuses == [" ".join(frase.split())], (
        f"J1G1-P9-cancelar: el acuse no corresponde a publico={publico}: {acuses}")
    assert job_id in vistos, "J1G1-P9-cancelar: no se miro si el trabajo publico"


def test_dejo_propuestas_lo_lee_del_almacen_por_la_corrida(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    from app import jobs_acciones

    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert jobs_acciones.dejo_propuestas(job_id) is True, (
        "J1G1-P9-cancelar: una corrida que dejo su paquete no consta como publicada")
    assert jobs_acciones.dejo_propuestas("job-que-no-publico") is False


# ===========================================================================
# Revision del PR #310 · P10: un solo origen para nombres, codigos y frases
# ===========================================================================

def test_el_motor_se_resuelve_en_cada_llamada_no_al_importar(monkeypatch):
    """Revision de #310 (P3): si el visor arranca sin cola y la cola aparece
    despues, las acciones existen desde ese momento, sin reiniciar."""
    from app import jobs_acciones

    real = jobs_acciones._modulo
    monkeypatch.setattr(jobs_acciones, "_modulo", lambda: None)
    assert jobs_acciones.REINTENTAR is None and jobs_acciones.ACCIONES == ()
    assert jobs_acciones.ejecutar(None, "reintentar", "j")["code"] == "QUEUE_UNAVAILABLE"
    monkeypatch.setattr(jobs_acciones, "_modulo", real)
    assert jobs_acciones.REINTENTAR == "reintentar", (
        "J1G1-P10-motor: el motor se fijo al importar y no se vuelve a mirar")


def test_las_acciones_y_los_codigos_del_visor_son_los_del_motor():
    """El visor no redeclara las acciones ni los codigos: son `jobs.acciones`.
    Y cada codigo de exito del motor tiene SU frase en el catalogo unico de la
    web (`panel_errors`), y cada rechazo, la suya."""
    import ast
    from pathlib import Path

    from app import jobs_acciones, panel_errors

    motor = jobs_acciones._modulo()
    assert motor is not None
    assert (jobs_acciones.REINTENTAR, jobs_acciones.CANCELAR, jobs_acciones.IGNORAR) == (
        motor.REINTENTAR, motor.CANCELAR, motor.IGNORAR), "J1G1-P10: acciones distintas"
    exitos = {motor.OK_REINTENTADO, motor.OK_CANCELADO, motor.OK_CANCELADO_EN_CURSO,
              motor.OK_IGNORADO}
    assert set(jobs_acciones.ACUSES) == exitos, (
        f"J1G1-P10: acuses fuera del motor: {set(jobs_acciones.ACUSES) ^ exitos}")
    assert jobs_acciones.ACUSES is panel_errors.ACUSES_DE_TRABAJO
    for codigo in jobs_acciones.CODIGOS_DE_RECHAZO:
        assert codigo in panel_errors.CATALOGO, f"J1G1-P10: {codigo} sin frase"
    # Ningun literal de codigo del motor escrito a mano en el modulo del visor.
    fuente = Path(jobs_acciones.__file__).read_text(encoding="utf-8")
    literales = {n.value for n in ast.walk(ast.parse(fuente))
                 if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    codigos_del_motor = {v for k, v in vars(motor).items()
                         if k.isupper() and isinstance(v, str) and v.startswith("JOB_")}
    assert not (literales & codigos_del_motor), (
        f"J1G1-P10: el visor redeclara codigos del motor: {literales & codigos_del_motor}")
