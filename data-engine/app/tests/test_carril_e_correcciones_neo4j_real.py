# -*- coding: utf-8 -*-
"""Carril E · Corregir lo ya aplicado contra un Neo4j REAL, y deshacerlo.

El conocimiento de partida lo escribe el PRODUCTO (`_b_completo`: fichero ->
reconciliar -> aprobar -> apply), sin una linea de Cypher de siembra. Sobre
eso, cada correccion:

1. se construye leyendo el grafo (`correction_plan`), se sella y se aplica por
   `apply_v3` --el mismo camino que el panel--;
2. deja en el grafo exactamente lo que dice (estado, motivo, arista cerrada,
   hechos re-anclados, version avanzada);
3. y G-1 (`ejecutar_reversion` con `comprobar_dependientes=True`, lo que pide
   el panel) devuelve el grafo EXACTAMENTE al censo de antes de corregir.

Y la guarda optimista: una correccion preparada sobre un estado que otra
escritura movio NO se aplica y no toca nada.

Saltadas por defecto; el paso «Cobertura Neo4j REAL» de CI las corre:

    S9K_WRITER_NEO4J_REAL=1 python -m pytest \
        data-engine/app/tests/test_carril_e_correcciones_neo4j_real.py -q
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest

pytest.importorskip("jsonschema")
pytest.importorskip("neo4j")

from test_knowledge_v3_writer_neo4j_real import neo4j_efimero_conexion  # noqa: E402
from test_knowledge_v3_tanda3_integracion_neo4j_real import (  # noqa: E402
    WS_B,
    _b_completo,
)
from test_knowledge_v3_equipo4b_mando_rollback_neo4j_real import censo  # noqa: E402

from knowledge_v3 import correction_plan as cp  # noqa: E402
from knowledge_v3.writer import GraphWriter, OperatorRequest, cli_rollback, cypher  # noqa: E402
from knowledge_v3.writer.apply import ProvenanceBundle, apply_v3  # noqa: E402
from knowledge_v3.writer.writer import OUTCOME_APPLIED  # noqa: E402

LIVE = os.environ.get("S9K_WRITER_NEO4J_REAL", "").strip() == "1"
pytestmark = pytest.mark.skipif(
    not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1"
)

ENTORNO = {"S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": WS_B}
PAQUETE_VACIO = {"source_asset": None, "episodes": [], "fragments": []}
CERRADOS = ("SUPERSEDED", "RETRACTED")


@pytest.fixture(scope="module")
def conexion():
    with neo4j_efimero_conexion("s9k-carril-e") as cx:
        yield cx


@pytest.fixture()
def sembrado(conexion):
    """Grafo limpio + el conocimiento que escribe la ruta real de B."""
    with conexion.driver.session() as s:
        s.run("MATCH (n) DETACH DELETE n")
    informe = _b_completo(conexion.driver)
    assert informe["write"]["outcome"] == "APPLIED", informe["write"]
    return conexion.driver


class _SinCerrar:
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


def _ahora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lector(driver):
    def leer(q):
        with driver.session() as s:
            return [dict(r) for r in s.run(q.cypher, q.params)]
    return leer


def _filas(driver, consulta, **params):
    with driver.session() as s:
        return [r.data() for r in s.run(consulta, {"ws": WS_B, **params})]


def _entidades_vivas(driver) -> list:
    return [f["id"] for f in _filas(
        driver,
        f"MATCH (n:{cypher.LABEL_ENTITY} {{workspace:$ws}}) "
        "WHERE n.status IS NULL OR NOT n.status IN $c RETURN n.entity_id AS id "
        "ORDER BY id", c=list(CERRADOS))]


def _hecho_proyectado(driver) -> dict:
    """Un hecho VIVO con su arista vigente. Sin el, el caso no mide nada."""
    leer = _lector(driver)
    for f in _filas(driver,
                    f"MATCH (a:{cypher.LABEL_ASSERTION} {{workspace:$ws}}) "
                    "RETURN a.assertion_id AS id ORDER BY id"):
        leido = cp.observar_asercion(leer, WS_B, f["id"])
        if leido and leido[1] > 0 and leido[0].get("status") not in CERRADOS:
            return leido[0]
    raise AssertionError("la ruta real no dejo ningun hecho proyectado: el caso no mide nada")


def _aristas_del_hecho(driver, hecho: dict) -> list:
    return _filas(
        driver,
        f"MATCH (:{cypher.LABEL_ENTITY} {{entity_id:$s, workspace:$ws}})-[r]->"
        f"(:{cypher.LABEL_ENTITY} {{entity_id:$o, workspace:$ws}}) "
        "WHERE type(r) = $p AND r.decision_id = $d "
        "RETURN r.status AS status, r.reason_code AS motivo, r.visibility AS visibilidad, "
        "r.visibility_source AS fuente",
        s=hecho["subject_entity_id"], o=hecho["object_entity_id"],
        p=hecho["predicate"], d=hecho["decision_id"])


def _nodo(driver, etiqueta: str, campo: str, ident: str) -> dict:
    filas = _filas(driver, f"MATCH (n:{etiqueta} {{{campo}:$id, workspace:$ws}}) "
                           "RETURN properties(n) AS p", id=ident)
    assert len(filas) == 1, filas
    return filas[0]["p"]


def _aplicar(driver, build):
    plan = build.plan_doc
    n = len(plan["mutation_operations"])
    peticion = OperatorRequest(
        apply=True, operator_id="panel:admin-carril-e", workspace=WS_B,
        expected_plan_hash=plan["plan_hash"]["value"], max_operations=n,
        current_snapshot_id=plan["snapshot_id"], env=dict(ENTORNO),
    )
    paquete = (ProvenanceBundle.from_dict(PAQUETE_VACIO)
               if cp.tiene_afirmaciones_nuevas(plan) else None)
    return apply_v3(plan, peticion, writer=GraphWriter(workspace=WS_B, driver=driver),
                    provenance=paquete)


def _deshacer(driver, salida) -> tuple:
    sink = _Sink()
    acta = cli_rollback.ejecutar_reversion(
        cli_rollback.document_from_dict(salida.rollback.to_dict()),
        workspace=WS_B, operator="panel:admin-carril-e", audit_sink=sink,
        env=dict(ENTORNO), fabrica=lambda: (lambda: _SinCerrar(driver)),
        comprobar_dependientes=True,
    )
    return acta, sink


def _corrige_y_deshaz(driver, build, comprobar):
    """Aplicar -> comprobar lo escrito -> deshacer -> censo identico al de antes."""
    s0 = censo(driver)
    salida = _aplicar(driver, build)
    assert salida.write_result.outcome == OUTCOME_APPLIED, salida.write_result
    assert salida.rollback is not None, "una correccion aplicada sin documento para deshacerla"
    s1 = censo(driver)
    assert s1 != s0, "la correccion dijo APPLIED y el grafo no cambio"
    comprobar()
    acta, sink = _deshacer(driver, salida)
    assert acta["outcome"] == "ROLLED_BACK", (acta.get("outcome"), acta)
    s2 = censo(driver)
    assert s2 == s0, {
        "nodos_distintos": [n for n in s2["nodos"] if n not in s0["nodos"]],
        "aristas_distintas": [a for a in s2["aristas"] if a not in s0["aristas"]],
    }
    assert [r["outcome"] for r in sink.registros] == ["ATTEMPTED", "ROLLED_BACK"]


# ---------------------------------------------------------------------------

def test_retractar_un_hecho_cierra_hecho_y_arista_y_se_deshace(sembrado):
    driver = sembrado
    hecho = _hecho_proyectado(driver)
    build = cp.build_retract_assertion(leer=_lector(driver), workspace=WS_B,
                                       assertion_id=hecho["assertion_id"], now=_ahora())

    def comprobar():
        nodo = _nodo(driver, cypher.LABEL_ASSERTION, "assertion_id", hecho["assertion_id"])
        assert nodo["status"] == "RETRACTED" and nodo["reason_code"] == build.reason_code
        assert nodo["version"] == hecho["version"] + 1
        aristas = _aristas_del_hecho(driver, hecho)
        assert aristas and all(a["status"] == "RETRACTED" for a in aristas), aristas

    _corrige_y_deshaz(driver, build, comprobar)


def test_editar_una_entidad_y_deshacerlo(sembrado):
    driver = sembrado
    eid = _entidades_vivas(driver)[0]
    antes = _nodo(driver, cypher.LABEL_ENTITY, "entity_id", eid)
    build = cp.build_edit_entity(leer=_lector(driver), workspace=WS_B, entity_id=eid,
                                 now=_ahora(), name="Nombre Corregido",
                                 aliases=["Alias Nuevo"])

    def comprobar():
        nodo = _nodo(driver, cypher.LABEL_ENTITY, "entity_id", eid)
        assert nodo["canonical_name"] == "Nombre Corregido"
        assert nodo["aliases"] == ["Alias Nuevo"]
        assert nodo["version"] == antes["version"] + 1
        assert nodo["state_hash"] != antes.get("state_hash")
        assert nodo.get("status") not in CERRADOS, "editar no cierra"

    _corrige_y_deshaz(driver, build, comprobar)


def test_override_de_visibilidad_de_un_hecho_y_su_arista_y_deshacerlo(sembrado):
    driver = sembrado
    hecho = _hecho_proyectado(driver)
    nivel = "secret" if hecho.get("visibility") != "secret" else "narrator"
    build = cp.build_visibility_override(leer=_lector(driver), workspace=WS_B, now=_ahora(),
                                         level=nivel, assertion_id=hecho["assertion_id"])

    def comprobar():
        nodo = _nodo(driver, cypher.LABEL_ASSERTION, "assertion_id", hecho["assertion_id"])
        assert nodo["visibility"] == nivel
        assert nodo["visibility_source"] == cypher.VISIBILITY_SOURCE_OVERRIDE
        assert nodo.get("status") not in CERRADOS, "cambiar la visibilidad no cierra el hecho"
        aristas = _aristas_del_hecho(driver, hecho)
        assert aristas and all(a["visibilidad"] == nivel for a in aristas), aristas

    _corrige_y_deshaz(driver, build, comprobar)


def test_retractar_una_entidad_en_cascada_y_deshacerlo(sembrado):
    driver = sembrado
    hecho = _hecho_proyectado(driver)
    eid = hecho["subject_entity_id"]
    build = cp.build_retract_entity(leer=_lector(driver), workspace=WS_B, entity_id=eid,
                                    now=_ahora())
    assert build.summary["hechos_retractados"] >= 1

    def comprobar():
        assert _nodo(driver, cypher.LABEL_ENTITY, "entity_id", eid)["status"] == "RETRACTED"
        assert (_nodo(driver, cypher.LABEL_ASSERTION, "assertion_id",
                      hecho["assertion_id"])["status"] == "RETRACTED")

    _corrige_y_deshaz(driver, build, comprobar)


def test_fusionar_dos_entidades_y_deshacerlo(sembrado):
    driver = sembrado
    hecho = _hecho_proyectado(driver)
    absorbida = hecho["subject_entity_id"]
    otras = [e for e in _entidades_vivas(driver)
             if e not in (absorbida, hecho["object_entity_id"])]
    superviviente = otras[0] if otras else hecho["object_entity_id"]
    build = cp.build_merge(leer=_lector(driver), workspace=WS_B, absorbed_id=absorbida,
                           survivor_id=superviviente, now=_ahora())

    def comprobar():
        nodo = _nodo(driver, cypher.LABEL_ENTITY, "entity_id", absorbida)
        assert nodo["status"] == "SUPERSEDED" and nodo["superseded_by"] == superviviente
        viejo = _nodo(driver, cypher.LABEL_ASSERTION, "assertion_id", hecho["assertion_id"])
        assert viejo["status"] == "SUPERSEDED"
        if build.summary["hechos_reanclados"]:
            nuevos = _filas(driver,
                            f"MATCH (a:{cypher.LABEL_ASSERTION} {{workspace:$ws}}) "
                            "WHERE a.subject_entity_id = $s OR a.object_entity_id = $s "
                            "RETURN a.status AS status", s=superviviente)
            assert any(f["status"] not in CERRADOS for f in nuevos), nuevos

    _corrige_y_deshaz(driver, build, comprobar)


def test_una_correccion_preparada_sobre_un_estado_movido_no_se_aplica(sembrado):
    driver = sembrado
    eid = _entidades_vivas(driver)[0]
    leer = _lector(driver)
    ahora = _ahora()
    primera = cp.build_edit_entity(leer=leer, workspace=WS_B, entity_id=eid, now=ahora,
                                   name="Primera")
    segunda = cp.build_edit_entity(leer=leer, workspace=WS_B, entity_id=eid, now=ahora,
                                   name="Segunda")
    assert _aplicar(driver, primera).write_result.outcome == OUTCOME_APPLIED
    tras_primera = censo(driver)
    salida = _aplicar(driver, segunda)
    assert salida.write_result.outcome != OUTCOME_APPLIED, (
        "una correccion anclada a una version que ya no existe se aplico encima")
    assert censo(driver) == tras_primera, "el intento rechazado toco el grafo"
    assert _nodo(driver, cypher.LABEL_ENTITY, "entity_id", eid)["canonical_name"] == "Primera"


def test_deshacer_no_pisa_lo_que_otra_correccion_escribio_despues(sembrado):
    """La restauracion va guardada por version y sello: si otra escritura movio
    el nodo, deshacer la primera NO lo devuelve a su estado previo a ciegas."""
    driver = sembrado
    eid = _entidades_vivas(driver)[0]
    primera = cp.build_edit_entity(leer=_lector(driver), workspace=WS_B, entity_id=eid,
                                   now=_ahora(), name="Primera")
    salida = _aplicar(driver, primera)
    assert salida.write_result.outcome == OUTCOME_APPLIED
    segunda = cp.build_edit_entity(leer=_lector(driver), workspace=WS_B, entity_id=eid,
                                   now=_ahora(), name="Segunda")
    assert _aplicar(driver, segunda).write_result.outcome == OUTCOME_APPLIED
    tras_segunda = _nodo(driver, cypher.LABEL_ENTITY, "entity_id", eid)
    acta, _sink = _deshacer(driver, salida)
    assert acta["outcome"] != "ROLLED_BACK", acta
    # Se mira la ENTIDAD, no el censo entero: lo que se afirma es que su valor
    # no vuelve a ciegas a «antes de la primera», no que el resto del
    # documento (p. ej. la marca de operacion aplicada) quede intacto.
    ahora = _nodo(driver, cypher.LABEL_ENTITY, "entity_id", eid)
    assert ahora["canonical_name"] == "Segunda", "deshacer la primera piso la segunda"
    assert ahora["version"] == tras_segunda["version"]
    assert ahora["updated_at"] == tras_segunda["updated_at"]
