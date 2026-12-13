# -*- coding: utf-8 -*-
"""G-1 (H-14) · Deshacer contra un Neo4j REAL, por el nucleo que usa el panel.

Dos propiedades, medidas por censo completo del grafo (sin `elementId`):

1. LO QUE SE PUEDE DESHACER VUELVE A S0. `ejecutar_reversion` con
   `comprobar_dependientes=True` (lo que pide el panel) sobre un apply real
   devuelve el grafo EXACTAMENTE al estado anterior, y la auditoria tiene el
   intento y el desenlace.
2. LO QUE NO SE PUEDE, NO SE TOCA Y SE DICE POR QUE. Si DESPUES del apply otra
   escritura se apoya en una entidad que este apply creo, la reversion no
   borra NADA (el grafo queda como estaba) y el acta nombra al dependiente.
   La alternativa --`DETACH DELETE` sin mirar-- se llevaria por delante, sin
   decirlo, lo que escribio otro.

Saltadas por defecto; el paso «Cobertura Neo4j REAL» de CI las corre:

    S9K_WRITER_NEO4J_REAL=1 python -m pytest \
        data-engine/app/tests/test_g1_deshacer_neo4j_real.py -q
"""
from __future__ import annotations

import os

import pytest

pytest.importorskip("jsonschema")
pytest.importorskip("neo4j")

from test_knowledge_v3_writer_neo4j_real import neo4j_efimero_conexion  # noqa: E402
from test_knowledge_v3_tanda3_integracion_neo4j_real import (  # noqa: E402
    WS_B,
    _b_completo,
)
from test_knowledge_v3_equipo4b_mando_rollback_neo4j_real import censo  # noqa: E402

from knowledge_v3.writer import cli_rollback  # noqa: E402

LIVE = os.environ.get("S9K_WRITER_NEO4J_REAL", "").strip() == "1"
pytestmark = pytest.mark.skipif(
    not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1"
)

ENTORNO = {"S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": WS_B}


@pytest.fixture(scope="module")
def conexion():
    with neo4j_efimero_conexion("s9k-g1-deshacer") as cx:
        yield cx


@pytest.fixture()
def limpio(conexion):
    with conexion.driver.session() as s:
        s.run("MATCH (n) DETACH DELETE n")
    return conexion


class _SinCerrar:
    """El driver del modulo, sin que la reversion lo cierre al terminar."""

    def __init__(self, driver):
        self._driver = driver

    def session(self, *a, **k):
        return self._driver.session(*a, **k)

    def close(self):
        return None


class _Sink:
    def __init__(self):
        self.registros: list = []

    def available(self) -> bool:
        return True

    def append(self, record) -> None:
        self.registros.append(record.to_dict())


def _revertir(driver, documento: dict, sink: _Sink) -> dict:
    return cli_rollback.ejecutar_reversion(
        cli_rollback.document_from_dict(documento),
        workspace=WS_B, operator="panel:admin-g1", audit_sink=sink,
        env=dict(ENTORNO), fabrica=lambda: (lambda: _SinCerrar(driver)),
        comprobar_dependientes=True,
    )


def _entidad_creada(documento: dict) -> dict:
    for ins in documento["instructions"]:
        detalle = ins.get("detail") or {}
        if ins["action"] == "DELETE_NODE" and detalle.get("label") == "V3Entity":
            return detalle | {"entity_id": detalle.get("created_id") or ins["target_id"]}
    raise AssertionError("el apply no creo ninguna entidad: el caso no mide dependientes")


def test_lo_deshecho_vuelve_a_S0_con_auditoria_completa(limpio):
    driver = limpio.driver
    s0 = censo(driver)
    informe = _b_completo(driver)
    assert informe["write"]["outcome"] == "APPLIED", informe["write"]
    s1 = censo(driver)
    assert len(s1["nodos"]) > len(s0["nodos"]), "el apply no escribio nada"

    sink = _Sink()
    acta = _revertir(driver, informe["rollback"], sink)

    assert acta["outcome"] == "ROLLED_BACK", acta
    assert acta["ok"] is True and acta["_rc"] == 0
    assert acta["hechos"]["deleted_nodes"] > 0, acta["hechos"]
    s2 = censo(driver)
    assert s2 == s0, {
        "nodos_de_mas": [n for n in s2["nodos"] if n not in s0["nodos"]],
        "aristas_de_mas": [a for a in s2["aristas"] if a not in s0["aristas"]],
    }
    desenlaces = [r["outcome"] for r in sink.registros]
    assert desenlaces == ["ATTEMPTED", "ROLLED_BACK"], desenlaces
    assert all(r["operator_id"] == "panel:admin-g1" for r in sink.registros)
    assert all(r["mode"] == "ROLLBACK" for r in sink.registros)


def test_una_escritura_posterior_que_se_apoya_en_lo_creado_lo_impide(limpio):
    driver = limpio.driver
    informe = _b_completo(driver)
    assert informe["write"]["outcome"] == "APPLIED", informe["write"]
    entidad = _entidad_creada(informe["rollback"])

    # OTRO apply, posterior, que nombra a la entidad. Se escribe por Cypher a
    # proposito y se dice: el producto no tiene un mando para fabricar un
    # segundo apply ajeno dentro de una prueba; lo que se mide aqui es que la
    # reversion lo VE y se detiene, y para eso basta con que exista.
    with driver.session() as s:
        s.run(
            "CREATE (:V3Assertion {workspace:$ws, assertion_id:'assertion:ajena:g1', "
            "partida_id:$partida, idempotency_key:'clave-de-otro-apply', "
            "predicate:'ALIADO_DE', subject_entity_id:$id, "
            "object_entity_id:'entity:otra'})",
            ws=WS_B, id=entidad["entity_id"], partida=entidad.get("partida_id"),
        )
    antes = censo(driver)

    sink = _Sink()
    acta = _revertir(driver, informe["rollback"], sink)

    assert acta["outcome"] == "BLOCKED_DEPENDENTS", acta
    assert acta["ok"] is False and acta["_rc"] != 0
    assert any(d.get("otro") == "assertion:ajena:g1" for d in acta["dependents"]), (
        acta["dependents"])
    assert "report" not in acta
    assert censo(driver) == antes, "la reversion BLOQUEADA borro algo del grafo"
    assert [r["outcome"] for r in sink.registros] == ["ATTEMPTED", "BLOCKED_DEPENDENTS"]

    # Retirado el dependiente, la misma reversion SI se ejecuta: el bloqueo era
    # por el dependiente, no por otra cosa.
    with driver.session() as s:
        s.run("MATCH (a:V3Assertion {assertion_id:'assertion:ajena:g1'}) DELETE a")
    acta = _revertir(driver, informe["rollback"], _Sink())
    assert acta["outcome"] == "ROLLED_BACK", acta
