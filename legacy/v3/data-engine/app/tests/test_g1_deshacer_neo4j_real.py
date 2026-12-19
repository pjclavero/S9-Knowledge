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

    assert acta["outcome"] == "ROLLED_BACK", (
        "G1-S0: un apply sin nada encima no se pudo deshacer (lo propio se tomo por "
        f"dependiente?): {acta.get('outcome')} {acta.get('dependents')}")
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


# ---------------------------------------------------------------------------
# docs/v3/58 §9 · DOS applies REALES por el camino del producto (GraphWriter).
#
# A crea dos entidades. B, despues, se apoya en ellas: una RELACION entre las
# dos (caso 1) o una AFIRMACION sobre ellas (caso 2). Deshacer A queda
# bloqueado y nombra lo de B; deshacer B quita solo lo de B; y despues deshacer
# A funciona. Y dos applies independientes: deshacer uno no toca el otro.
# ---------------------------------------------------------------------------

from test_knowledge_v3_writer_neo4j_real import (  # noqa: E402
    WORKSPACE as WS_W,
    apply_request,
    create_assertion,
    create_entity,
    link_existing,
    make_plan,
    writer,
)
from knowledge_v3.writer.writer import OUTCOME_APPLIED  # noqa: E402

ENTORNO_W = {"S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": WS_W}


def _aplicar(driver, operaciones: list) -> dict:
    plan = make_plan(operaciones)
    resultado = writer(driver).write(plan, apply_request(plan))
    assert resultado.outcome == OUTCOME_APPLIED, resultado.codes
    return resultado.rollback.to_dict()


def _deshacer(driver, documento: dict, sink: "_Sink | None" = None) -> dict:
    return cli_rollback.ejecutar_reversion(
        cli_rollback.document_from_dict(documento),
        workspace=WS_W, operator="panel:admin-g1", audit_sink=sink or _Sink(),
        env=dict(ENTORNO_W), fabrica=lambda: (lambda: _SinCerrar(driver)),
        comprobar_dependientes=True,
    )


def _version_y_hash(driver, entidad: str) -> tuple:
    with driver.session() as s:
        fila = s.run(
            "MATCH (n:V3Entity {entity_id:$id, workspace:$ws}) "
            "RETURN n.version AS version, n.state_hash AS hash",
            id=entidad, ws=WS_W,
        ).single()
    assert fila is not None, f"{entidad} no esta en el grafo"
    return fila["version"], {"algorithm": "sha256", "value": fila["hash"]}


def _apply_a(driver) -> dict:
    return _aplicar(driver, [
        create_entity("op:a1", "entity:aragorn", "Aragorn"),
        create_entity("op:a2", "entity:gondor", "Gondor"),
    ])


def _apply_b(driver, caso: str) -> dict:
    if caso == "relacion":
        version, huella = _version_y_hash(driver, "entity:aragorn")
        operacion = link_existing("op:b1", "entity:aragorn", "entity:gondor",
                                  decision_id="decision:2", version=version,
                                  state_hash=huella)
    else:
        operacion = create_assertion("op:b1", "assertion:b:reina", "entity:aragorn",
                                     "entity:gondor", decision_id="decision:2")
    return _aplicar(driver, [operacion])


@pytest.mark.parametrize("caso", ["relacion", "afirmacion"])
def test_dos_applies_reales_B_se_apoya_en_A_bloquea_y_se_deshace_en_orden(limpio, caso):
    driver = limpio.driver
    s0 = censo(driver)
    doc_a = _apply_a(driver)
    s_a = censo(driver)
    doc_b = _apply_b(driver, caso)
    s_ab = censo(driver)
    assert s_ab != s_a, "B no escribio nada: el caso no mide dependientes"

    # 1. Deshacer A queda BLOQUEADO, no borra nada y nombra lo de B.
    sink = _Sink()
    acta = _deshacer(driver, doc_a, sink)
    assert acta["outcome"] == "BLOCKED_DEPENDENTS", (
        f"G1-P6-{caso}: deshacer A no se bloqueo aunque B se apoya en sus entidades: "
        f"{acta.get('outcome')}")
    clases = {d["clase"] for d in acta["dependents"]}
    assert caso in clases, (
        f"G1-P6-{caso}: el bloqueo no nombra la {caso} de B: {acta['dependents']}")
    assert censo(driver) == s_ab, f"G1-P6-{caso}: deshacer A BLOQUEADO borro algo"
    assert [r["outcome"] for r in sink.registros] == ["ATTEMPTED", "BLOCKED_DEPENDENTS"]

    # 2. Deshacer B quita SOLO lo de B.
    acta_b = _deshacer(driver, doc_b)
    assert acta_b["outcome"] == "ROLLED_BACK", acta_b
    assert censo(driver) == s_a, f"G1-P6-{caso}: deshacer B toco algo que no era de B"

    # 3. Y ahora deshacer A funciona y vuelve a S0.
    acta_a = _deshacer(driver, doc_a)
    assert acta_a["outcome"] == "ROLLED_BACK", acta_a
    assert censo(driver) == s0, f"G1-P6-{caso}: deshacer A no volvio a S0"


def test_lo_propio_de_un_apply_no_es_dependiente_de_si_mismo(limpio):
    """Un apply que crea dos entidades Y un hecho entre ellas se deshace entero:
    su propio hecho no le bloquea. (Lo contrario haria imposible deshacer casi
    cualquier ingesta real.)"""
    driver = limpio.driver
    s0 = censo(driver)
    documento = _aplicar(driver, [
        create_entity("op:p1", "entity:aragorn", "Aragorn"),
        create_entity("op:p2", "entity:gondor", "Gondor"),
        create_assertion("op:p3", "assertion:p:reina", "entity:aragorn", "entity:gondor"),
    ])
    acta = _deshacer(driver, documento)
    assert acta["outcome"] == "ROLLED_BACK", (
        "G1-P6-propio: el hecho del PROPIO apply se tomo por dependiente: "
        f"{acta.get('outcome')} {acta.get('dependents')}")
    assert censo(driver) == s0


def test_dos_applies_reales_independientes_deshacer_uno_no_toca_el_otro(limpio):
    driver = limpio.driver
    doc_c = _aplicar(driver, [create_entity("op:c1", "entity:rohan", "Rohan",
                                            decision_id="decision:3")])
    s_c = censo(driver)
    doc_a = _apply_a(driver)
    s_ca = censo(driver)

    acta = _deshacer(driver, doc_a)
    assert acta["outcome"] == "ROLLED_BACK", (
        f"G1-P6-independientes: un apply sin relacion con A bloqueo deshacer A: "
        f"{acta.get('outcome')}")
    assert censo(driver) == s_c, "G1-P6-independientes: deshacer A toco lo de C"

    # Y al reves: rehecho A, deshacer C deja A intacto.
    #
    # Rehacer A es OTRO apply (A'): `make_plan` sortea un `plan_id`, y el writer
    # un `apply_id` y un `claim_token` por apply; de ahi salen `plan_hash`,
    # `state_hash` y las marcas `V3AppliedOperation`. Su censo NO puede ser el
    # de A (`s_ca`), y compararlos mide el sorteo, no el deshacer. La
    # referencia exacta de A' se toma de su propio censo: lo que A' anadio sobre
    # `s_c`. Sin mascaras: igualdad de censo completo.
    _apply_a(driver)
    s_ca2 = censo(driver)
    for clave in ("nodos", "aristas"):
        assert set(s_c[clave]) <= set(s_ca2[clave]), (
            f"G1-P6-independientes: rehacer A toco lo de C ({clave})")
        assert len(s_ca2[clave]) - len(s_c[clave]) == len(s_ca[clave]) - len(s_c[clave]), (
            f"G1-P6-independientes: A' no escribio lo mismo que A ({clave})")
    solo_a2 = {clave: [x for x in s_ca2[clave] if x not in s_c[clave]]
               for clave in ("nodos", "aristas")}
    acta = _deshacer(driver, doc_c)
    assert acta["outcome"] == "ROLLED_BACK", acta
    assert censo(driver) == solo_a2, "G1-P6-independientes: deshacer C toco lo de A'"
    with driver.session() as s:
        quedan = sorted(r["id"] for r in s.run(
            "MATCH (n:V3Entity {workspace:$ws}) RETURN n.entity_id AS id", ws=WS_W))
    assert quedan == ["entity:aragorn", "entity:gondor"], (
        f"G1-P6-independientes: deshacer C toco lo de A: {quedan}")


def test_el_cerrojo_hace_esperar_a_una_arista_ajena_concurrente(limpio, monkeypatch):
    """Revision de #310 (P2): el cerrojo, medido por el CAMINO REAL.

    Se ejerce `ejecutar_reversion` (lo que llama el panel) contra Neo4j real, y
    otra sesion intenta colgar una arista ajena de una entidad de A JUSTO
    ENTRE la consulta de dependientes y el borrado: la escritura concurrente se
    lanza desde dentro de `dependientes`, con la transaccion de la reversion
    abierta.

    * CON el cerrojo (`bloquear_entidades` antes de mirar), esa escritura
      tiene que ESPERAR: crear una arista exige el cerrojo de sus extremos. A
      los 3 s sigue esperando; cuando la reversion confirma, la entidad ya no
      existe y la escritura ajena FALLA (su autor se entera). El grafo vuelve
      a S0.
    * SIN el cerrojo, la consulta de dependientes solo LEE: la arista ajena se
      confirma en milisegundos, despues el `DETACH DELETE` se la lleva sin
      decirlo, y su autor cree que la escribio. Eso es lo que esta prueba
      tiene que ver ROJO (mutante M20).

    Determinista: con el cerrojo tomado la otra transaccion no PUEDE terminar
    antes de que la reversion confirme, asi que «sigue viva a los 3 s» no
    depende de la carga; sin el, termina en cuanto Neo4j la atiende.
    """
    import threading

    driver = limpio.driver
    s0 = censo(driver)
    documento = _apply_a(driver)
    otra: dict = {}
    medido: dict = {}

    def _otra_sesion():
        try:
            with driver.session() as s:
                s.run(
                    "MATCH (a:V3Entity {entity_id:'entity:aragorn', workspace:$ws}) "
                    "MERGE (x:G1Ajeno {id:'intruso'}) "
                    "CREATE (x)-[:ALIADO_DE {idempotency_key:'clave-ajena'}]->(a)",
                    ws=WS_W,
                ).consume()
            otra["termino"] = "sin error"
        except Exception as exc:  # noqa: BLE001 - lo que importa es si se confirmo
            otra["termino"] = type(exc).__name__

    hilo = threading.Thread(target=_otra_sesion, daemon=True)
    dependientes_real = cli_rollback.dependientes

    def _dependientes_y_entretanto_una_arista_ajena(tx, doc):
        hallados = dependientes_real(tx, doc)
        # Ya se miro y aun no se ha borrado: aqui es donde se colaria.
        hilo.start()
        hilo.join(3)
        medido["viva_a_los_3s"] = hilo.is_alive()
        medido["termino_entretanto"] = otra.get("termino")
        return hallados

    monkeypatch.setattr(cli_rollback, "dependientes",
                        _dependientes_y_entretanto_una_arista_ajena)
    acta = _deshacer(driver, documento)
    hilo.join(60)
    assert not hilo.is_alive(), "la otra sesion sigue colgada tras confirmar la reversion"

    assert medido.get("viva_a_los_3s") is True, (
        "G1-P2-cerrojo: la arista ajena NO espero a la reversion; se confirmo entre "
        "la consulta de dependientes y el borrado (termino con "
        f"{medido.get('termino_entretanto')!r})")
    assert acta["outcome"] == "ROLLED_BACK", acta
    assert otra.get("termino") != "sin error", (
        "G1-P2-cerrojo: la escritura ajena se dio por buena y la reversion la borro "
        "sin decirlo")
    with driver.session() as s:
        ajenas = s.run("MATCH ()-[r:ALIADO_DE]->() RETURN count(r) AS n").single()["n"]
    assert ajenas == 0, f"G1-P2-cerrojo: se colo una arista ajena ({otra.get('termino')})"
    assert censo(driver) == s0, "G1-P2-cerrojo: el grafo no volvio a S0"
