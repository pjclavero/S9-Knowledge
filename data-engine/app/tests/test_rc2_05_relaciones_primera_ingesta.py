# -*- coding: utf-8 -*-
"""RC2-05 -- la PRIMERA ingesta proyecta las relaciones que la revision aprobo.

EL DEFECTO (RC-E2E final, escenario 8)
--------------------------------------
Con el grafo vacio, la revision aprobo altas de entidad y un hecho entre ellas.
Al sellar salio `PLAN_SEALED_SIN_PROYECCION` y el apply dejo 3 entidades, 2 hechos
y CERO relaciones: las anclas de estado de los extremos salen del snapshot de la
corrida, y una entidad que no estaba en el grafo al ingerir no tiene ancla.

LO QUE SE MIDE AQUI Y LO QUE NO
-------------------------------
Se mide, sin grafo: (1) la composicion del plan sellado por el producto
(`seal_review_plan`), y (2) su ejecucion contra un doble TRANSACCIONAL del
writer (`GrafoVivo`) que hace visibles las escrituras dentro de la transaccion
y las deshace al revertir. Ese doble NO es Neo4j: la visibilidad por ambito de
partida la decide el propio doble (ver el aviso de `test_knowledge_v3_writer`),
asi que lo que depende de Cypher real vive en el test gateado por
`S9K_WRITER_NEO4J_REAL` al final de este fichero (NO EJECUTADO en laboratorio;
lo ejecuta la CI / la RC-3).

Cada afirmacion que falla lo hace con un PREFIJO fijo `RC2-05 <CAUSA>:` --el
calibrador `mutaciones_rc2_05_relaciones_primera_ingesta.py` exige que cada
mutante muera por el suyo--.
"""
from __future__ import annotations

import os
import re

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3 import review_plan  # noqa: E402
from knowledge_v3.writer import InMemoryAppliedKeys, WriterError, codes  # noqa: E402
from knowledge_v3.writer.executor import ExecutionContext, execute_plan  # noqa: E402
from knowledge_v3.writer.view import SignedView  # noqa: E402
from knowledge_v3.writer.writer import OUTCOME_ABORTED, OUTCOME_APPLIED  # noqa: E402

import test_knowledge_v3_writer as W  # noqa: E402

JOB = "job-rc205"
AHORA = "2026-07-27T11:00:00Z"
ILARIA = "entity:rc205:ilaria"
CASA = "entity:rc205:casa-ciervo"
OTRA = "entity:rc205:otra"
HOMONIMA = "entity:rc205:casa-ciervo-homonima"
EXISTENTE = "entity:rc205:ya-existente"


# ---------------------------------------------------------------------------
# Material: el sobre de una corrida y sus propuestas aprobadas
# ---------------------------------------------------------------------------
def _hash(valor: str) -> dict:
    return {"algorithm": "sha256", "value": valor * (64 // len(valor))}


def _altas(*ids: str, nombres: dict | None = None) -> dict:
    nombres = nombres or {}
    return {
        i: {"entity_type": "Character", "name": nombres.get(i, i.rsplit(":", 1)[-1]),
            "aliases": []}
        for i in ids
    }


def _contexto(altas: dict | None = None, anclas: dict | None = None, **extra) -> dict:
    base = {
        "workspace": W.WORKSPACE,
        "source_asset_id": "src-rc205",
        "source_hash": _hash("ab"),
        "snapshot_id": "snapshot:rc205",
        "collection_id": "col-rc205",
        "game_profile": "perfil-rc205",
        "ontology_version": "1.0.0",
        "engine_version": "knowledge-v3",
        "contract_version": "1.0.0",
    }
    if altas is not None:
        base[review_plan.ALTAS_KEY] = altas
    if anclas is not None:
        base[review_plan.ANCHORS_KEY] = anclas
    base.update(extra)
    return base


def _ancla(version: int = 7, hash_: str = "cd") -> dict:
    return {
        "version": version,
        "state_hash": _hash(hash_),
        "pending_creation": False,
        "observed": True,
    }


def _propuesta(n: int, contexto: dict, sujeto: str, objeto: str,
               predicado: str = "LEADS") -> dict:
    pid = f"review:rc205-{n}"
    decision = {
        "decision_id": f"dec-rc205-{n}",
        "claim_id": f"claim:rc205:{n}",
        "decision": "REVIEW",
        "predicate": predicado,
        "direction": "SUBJECT_TO_OBJECT",
        "epistemic_status": "ASSERTED",
        "confidence": 0.9,
        "reason_codes": ["REVIEW_LOW_CONFIDENCE"],
        "evidence_fragment_ids": [f"ef-rc205-{n}"],
    }
    bloque = dict(contexto)
    bloque["decisions"] = {pid: decision}
    return {
        "proposal_id": pid,
        "workspace": W.WORKSPACE,
        "episode_id": f"ep-rc205-{n}",
        "package_runs": (JOB,),
        "plan_context_by_run": {JOB: bloque},
        "proposal": {
            "subject": sujeto,
            "object": objeto,
            "predicate": predicado,
            "direction": "SUBJECT_TO_OBJECT",
            "negated": False,
        },
        "resolution": {"subject": sujeto, "object": objeto},
    }


def _sellar(propuestas, altas_aprobadas=(), *, tipos: dict | None = None):
    tipos = tipos or {}
    entidades = []
    for entity_id in altas_aprobadas:
        alta = {"entity_id": entity_id}
        if entity_id in tipos:
            alta["entity_type"] = tipos[entity_id]
        entidades.append(alta)
    return review_plan.seal_review_plan(
        workspace=W.WORKSPACE,
        job_id=JOB,
        revision=1,
        approved=list(propuestas),
        decision_ids={
            p["proposal_id"]: p["plan_context_by_run"][JOB]["decisions"][p["proposal_id"]][
                "decision_id"
            ]
            for p in propuestas
        },
        now=AHORA,
        approved_entities=entidades,
    )


def _sellar_obs(propuestas, altas_aprobadas, observado, *, propios=(), enlazadas=()):
    """Como `_sellar`, pero CON la lectura del grafo que hace el visor (#301).

    `observado` es `{entity_id: {version, state_hash, written_by_plan_hash}}`
    de lo que el grafo tiene visible; `propios`, los `plan_hash` de esta
    corrida; `enlazadas`, los enlaces con entidad existente aprobados aqui.
    """
    return review_plan.seal_review_plan(
        workspace=W.WORKSPACE,
        job_id=JOB,
        revision=1,
        approved=list(propuestas),
        decision_ids={
            p["proposal_id"]: p["plan_context_by_run"][JOB]["decisions"][p["proposal_id"]][
                "decision_id"
            ]
            for p in propuestas
        },
        now=AHORA,
        approved_entities=[{"entity_id": e} for e in altas_aprobadas],
        observed_entities=observado,
        own_plan_hashes=list(propios),
        linked_entities=list(enlazadas),
    )


def _observado(driver, *ids) -> dict:
    """Lo que el doble transaccional tiene, en la forma que el visor lee del grafo."""
    salida = {}
    for entity_id in ids:
        nodo = driver.nodes.get(("entity", entity_id))
        if nodo is not None:
            salida[entity_id] = {
                "version": nodo.get("version"),
                "state_hash": nodo.get("state_hash"),
                "written_by_plan_hash": nodo.get("written_by_plan_hash"),
            }
    return salida


def _ops_de(plan: dict, tipo: str) -> list:
    return [o for o in plan["mutation_operations"] if o["operation_type"] == tipo]


def _ops(build, tipo: str) -> list:
    return [o for o in build.plan_doc["mutation_operations"] if o["operation_type"] == tipo]


def _codigos(build) -> list:
    return [o.to_dict()["code"] for o in build.projections_omitted]


def _plan_dos_altas():
    """El caso real: dos entidades ausentes del grafo, aprobadas en la misma revision."""
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    return _sellar([prop], [ILARIA, CASA])


# ---------------------------------------------------------------------------
# El doble transaccional del writer
# ---------------------------------------------------------------------------
class TxVivo(W.FakeTx):
    """`FakeTx` que VE sus propias escrituras y las DESHACE al revertir.

    Neo4j lee dentro de una transaccion lo que ella misma escribio y descarta
    todo al hacer rollback. El doble del writer no hacia ninguna de las dos
    cosas, asi que no podia ejercitar una proyeccion anclada a un alta del
    mismo plan.
    """

    def __init__(self, driver):
        super().__init__(driver)
        self._nodos: list = []
        self._aristas: list = []

    def run(self, cypher: str, params: dict):
        if "CREATE (a)-[r:" in cypher and not (
            ("entity", params["subject"]) in self.driver.nodes
            and ("entity", params["object"]) in self.driver.nodes
        ):
            # COMO EL SERVIDOR REAL: el MATCH de los dos extremos no encuentra
            # nada, la consulta no devuelve fila y el writer aborta con
            # `EXEC_TARGET_MISSING`. El doble base da por existente todo nodo
            # que nadie registro, y eso deja pasar una arista sin su alta.
            self.driver.queries.append((cypher, params))
            return W.FakeResult(None)
        if self.driver.fallo_en_arista and "CREATE (a)-[r:" in cypher:
            self.driver.queries.append((cypher, params))
            raise RuntimeError("el driver se cayo (simulado) al crear la arista")
        resultado = super().run(cypher, params)
        if resultado.single() is None:
            return resultado
        if cypher.startswith("CREATE (n:") and "V3Entity" in cypher:
            props = params["props"]
            clave = ("entity", props["entity_id"])
            self.driver.nodes[clave] = {
                "version": props.get("version", 0),
                "state_hash": props.get("state_hash"),
                "partida_id": props.get("partida_id"),
                # RC2-05 (#301): el plan que lo escribio, como lo estampa el
                # writer; es lo que el sellado usa para saber de donde viene.
                "written_by_plan_hash": props.get("written_by_plan_hash"),
            }
            self._nodos.append(clave)
        elif "CREATE (a)-[r:" in cypher:
            tipo = re.search(r"\[r:(\w+)", cypher).group(1)
            arista = (tipo, params["subject"], params["object"])
            self.driver.aristas.append(arista)
            self._aristas.append(arista)
        return resultado

    def rollback(self):
        super().rollback()
        for clave in self._nodos:
            self.driver.nodes.pop(clave, None)
        for arista in self._aristas:
            self.driver.aristas.remove(arista)


class SesionViva(W.FakeSession):
    def begin_transaction(self):
        tx = TxVivo(self.driver)
        self.driver.transactions.append(tx)
        return tx


class GrafoVivo(W.FakeDriver):
    def __init__(self, nodes: dict | None = None):
        super().__init__(nodes=nodes)
        self.aristas: list = []
        self.fallo_en_arista = False

    def session(self):
        return SesionViva(self)


def _entidades_creadas(driver) -> set:
    return {k[1] for k in driver.nodes if k[0] == "entity"}


def _aplicar(plan: dict, driver, keys=None):
    escritor = W.make_writer(driver, applied_keys=keys or InMemoryAppliedKeys())
    return escritor.write(plan, W.apply_request(plan, current_snapshot_id=plan["snapshot_id"]))


def _plan_con_arista(build) -> dict:
    assert _ops(build, "PROJECT_RELATION"), (
        "RC2-05 SIN PROYECCION: el plan sellado por la revision no trae la relacion "
        f"aprobada entre las entidades nuevas (omitidas: {_codigos(build)})"
    )
    return build.plan_doc


# ===========================================================================
# (a) dos entidades nuevas + relacion
# ===========================================================================
def test_a_dos_altas_aprobadas_y_su_relacion_se_proyectan_en_el_plan():
    build = _plan_dos_altas()
    plan = _plan_con_arista(build)

    assert build.projections_omitted == (), (
        "RC2-05 SIN PROYECCION: el plan declara una relacion omitida pese a traer "
        f"las dos altas: {_codigos(build)}"
    )
    altas = {o["target_entity_id"] for o in _ops(build, "CREATE_ENTITY")}
    assert altas == {ILARIA, CASA}
    proyeccion = _ops(build, "PROJECT_RELATION")[0]
    # EL ANCLA ES EL ALTA DEL PLAN, no una version inventada.
    assert proyeccion["expected_state"] == "WOULD_CREATE"
    assert proyeccion["expected_version"] is None and proyeccion["expected_hash"] is None
    assert proyeccion["target_entity_id"] == ILARIA
    assert proyeccion["payload"]["subject_entity_id"] == ILARIA
    assert proyeccion["payload"]["object_entity_id"] == CASA
    # PROCEDENCIA: la arista cita la misma evidencia que la afirmacion.
    asercion = _ops(build, "CREATE_ASSERTION")[0]
    assert proyeccion["evidence_fragment_ids"] == asercion["evidence_fragment_ids"] == [
        "ef-rc205-1"
    ]
    assert proyeccion["decision_id"] == asercion["decision_id"]
    # ORDEN: cada alta va por delante de la arista que la usa.
    tipos = [o["operation_type"] for o in plan["mutation_operations"]]
    assert tipos.index("PROJECT_RELATION") > max(
        i for i, t in enumerate(tipos) if t == "CREATE_ENTITY"
    ), f"RC2-05 ORDEN: la arista va por delante de su alta: {tipos}"


def test_a_el_orden_del_alta_no_depende_del_nombre_del_claim():
    """Con un claim cuyo id ordena ANTES que `op:alta:` el alta sigue yendo primero."""
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    decision = prop["plan_context_by_run"][JOB]["decisions"][prop["proposal_id"]]
    decision["claim_id"] = "a-claim-que-ordena-antes"
    plan = _plan_con_arista(_sellar([prop], [ILARIA, CASA]))
    tipos = [o["operation_type"] for o in plan["mutation_operations"]]
    assert tipos.index("PROJECT_RELATION") > max(
        i for i, t in enumerate(tipos) if t == "CREATE_ENTITY"
    ), f"RC2-05 ORDEN: la arista va por delante de su alta: {tipos}"


def test_a_el_apply_crea_las_dos_entidades_y_la_arista_en_una_transaccion():
    plan = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    resultado = _aplicar(plan, driver)

    assert resultado.outcome == OUTCOME_APPLIED, (
        f"RC2-05 SIN PROYECCION: el apply no termino: {resultado.outcome} {resultado.codes}"
    )
    assert _entidades_creadas(driver) == {ILARIA, CASA}
    assert driver.aristas == [("LEADS", ILARIA, CASA)], (
        f"RC2-05 SIN PROYECCION: la arista no esta tras el apply: {driver.aristas}"
    )
    assert len(driver.transactions) == 1 and driver.committed


# ===========================================================================
# (b) una entidad existente + una nueva
# ===========================================================================
@pytest.mark.parametrize("existente_es_sujeto", [True, False])
def test_b_una_existente_y_una_nueva_se_proyectan(existente_es_sujeto):
    sujeto, objeto = (EXISTENTE, CASA) if existente_es_sujeto else (CASA, EXISTENTE)
    contexto = _contexto(altas=_altas(CASA), anclas={EXISTENTE: _ancla()})
    prop = _propuesta(1, contexto, sujeto, objeto)
    build = _sellar([prop], [CASA])
    plan = _plan_con_arista(build)

    proyeccion = _ops(build, "PROJECT_RELATION")[0]
    if existente_es_sujeto:
        # El sujeto YA existe: su estado previo se COPIA del ancla observada.
        assert proyeccion["expected_version"] == 7, (
            "RC2-05 CONTROL OPTIMISTA: el sujeto que YA existe perdio la version "
            f"esperada al anclar el extremo nuevo: {proyeccion['expected_version']}"
        )
        assert proyeccion["expected_hash"] == _hash("cd"), (
            "RC2-05 CONTROL OPTIMISTA: el sujeto que YA existe perdio el hash esperado"
        )
    else:
        assert proyeccion["expected_version"] is None
    assert proyeccion["expected_state"] == "WOULD_CREATE"

    driver = GrafoVivo(nodes={
        ("entity", EXISTENTE): {"version": 7, "state_hash": "cd" * 32, "partida_id": None},
    })
    resultado = _aplicar(plan, driver)
    assert resultado.outcome == OUTCOME_APPLIED, (
        f"RC2-05 SIN PROYECCION: el apply no termino: {resultado.outcome} {resultado.codes}"
    )
    assert driver.aristas == [("LEADS", sujeto, objeto)]


# ===========================================================================
# (c) rechazo parcial: una de las altas NO entra -> la relacion no se proyecta
# ===========================================================================
def test_c_sin_aprobar_el_alta_la_relacion_no_se_proyecta_y_se_dice():
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    build = _sellar([prop], [ILARIA])  # la de la Casa NO se aprueba

    assert _ops(build, "PROJECT_RELATION") == [], (
        "RC2-05 SIN APROBACION: se proyecto una relacion hacia una entidad cuya "
        "alta nadie aprobo"
    )
    assert _codigos(build) == ["PROJECTION_ALTA_NOT_IN_PLAN"], (
        f"RC2-05 CODIGO DISTINCION: la omision no dice por que: {_codigos(build)}"
    )
    assert {o["target_entity_id"] for o in _ops(build, "CREATE_ENTITY")} == {ILARIA}
    # La afirmacion SI entra: omitir la arista no es excluir la propuesta.
    assert build.included_proposal_ids == (prop["proposal_id"],)


def test_c_un_alta_aprobada_que_el_plan_deja_fuera_no_ancla_la_relacion():
    """Aprobada pero sin tipo: `ALTA_WITHOUT_TYPE`. Tampoco hay arista."""
    altas = _altas(ILARIA, CASA)
    altas[CASA]["entity_type"] = ""
    contexto = _contexto(altas=altas, anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    build = _sellar([prop], [ILARIA, CASA])

    assert [o.code for o in build.altas_omitted] == ["ALTA_WITHOUT_TYPE"]
    assert _ops(build, "PROJECT_RELATION") == [], (
        "RC2-05 ALTA RECHAZADA: se proyecto una relacion hacia una entidad cuya "
        "alta el plan dejo fuera"
    )
    assert _codigos(build) == ["PROJECTION_ALTA_NOT_IN_PLAN"]


def test_c_la_identidad_es_la_del_alta_no_un_nombre_parecido():
    """Dos entidades con el MISMO nombre: solo se ancla la que se aprobo."""
    nombres = {CASA: "Casa del Ciervo", HOMONIMA: "Casa del Ciervo"}
    contexto = _contexto(altas=_altas(ILARIA, CASA, HOMONIMA, nombres=nombres), anclas={})
    buena = _propuesta(1, contexto, ILARIA, CASA)  # la que se aprobo
    parecida = _propuesta(2, contexto, ILARIA, HOMONIMA)  # mismo nombre, otra identidad
    build = _sellar([buena, parecida], [ILARIA, CASA])  # se aprobo CASA, no su homonima

    destinos = [o["payload"]["object_entity_id"] for o in _ops(build, "PROJECT_RELATION")]
    assert destinos == [CASA], (
        "RC2-05 IDENTIDAD: la relacion se resolvio por un nombre parecido y no por "
        f"la identidad del alta aprobada: {destinos}"
    )
    assert _codigos(build) == ["PROJECTION_ALTA_NOT_IN_PLAN"]


# ===========================================================================
# (d) relacion no aprobada -> no se proyecta
# ===========================================================================
def test_d_una_relacion_no_aprobada_no_se_proyecta_ni_arrastra_su_alta():
    contexto = _contexto(altas=_altas(ILARIA, CASA, OTRA), anclas={})
    aprobada = _propuesta(1, contexto, ILARIA, CASA)
    # La propuesta 2 (ILARIA -> OTRA) existe en el almacen pero NO se aprueba.
    build = _sellar([aprobada], [ILARIA, CASA, OTRA])

    destinos = [o["payload"]["object_entity_id"] for o in _ops(build, "PROJECT_RELATION")]
    assert destinos == [CASA], (
        f"RC2-05 SIN APROBACION: hay relaciones que nadie aprobo: {destinos}"
    )
    # El alta aprobada que ninguna afirmacion del plan menciona no crea un nodo suelto.
    assert OTRA not in {o["target_entity_id"] for o in _ops(build, "CREATE_ENTITY")}
    assert [o.code for o in build.altas_omitted] == ["ALTA_NOT_REFERENCED"]


def test_d_un_hecho_negado_no_se_proyecta_aunque_las_altas_esten():
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    prop["proposal"]["negated"] = True
    build = _sellar([prop], [ILARIA, CASA])
    assert _ops(build, "PROJECT_RELATION") == []
    assert _codigos(build) == ["PROJECTION_NEGATED_FACT"]


# ===========================================================================
# (e) fallo a mitad del apply: nada a medias, nada de exito falso
# ===========================================================================
def test_e_un_fallo_tras_crear_los_nodos_y_antes_de_la_arista_no_es_un_exito():
    plan = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    driver.fallo_en_arista = True
    llaves = InMemoryAppliedKeys()
    resultado = _aplicar(plan, driver, llaves)

    assert resultado.outcome == OUTCOME_ABORTED and not resultado.ok, (
        f"RC2-05 EXITO FALSO: un apply que no pudo proyectar la arista termino "
        f"como {resultado.outcome}"
    )
    assert codes.EXEC_DRIVER_FAILURE in resultado.codes
    assert driver.rolled_back and not driver.committed
    # TODO O NADA: los nodos que se llegaron a crear se deshicieron con la arista.
    assert _entidades_creadas(driver) == set(), (
        f"RC2-05 EXITO FALSO: quedaron entidades a medias: {_entidades_creadas(driver)}"
    )
    assert driver.aristas == []
    assert llaves.entries == {}, "RC2-05 EXITO FALSO: se registraron claves como aplicadas"


# ===========================================================================
# (f) reintento: converge sin duplicar
# ===========================================================================
def test_f_el_reintento_tras_el_fallo_converge_a_un_unico_estado():
    plan = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    driver.fallo_en_arista = True
    assert _aplicar(plan, driver, llaves).outcome == OUTCOME_ABORTED
    driver.fallo_en_arista = False
    segundo = _aplicar(plan, driver, llaves)

    assert segundo.outcome == OUTCOME_APPLIED, (
        f"RC2-05 REINTENTO: el reintento no convergio: {segundo.outcome} {segundo.codes}"
    )
    assert _entidades_creadas(driver) == {ILARIA, CASA}
    assert driver.aristas == [("LEADS", ILARIA, CASA)]


def test_f_reaplicar_el_mismo_plan_no_duplica_nodos_ni_aristas():
    plan = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan, driver, llaves).outcome == OUTCOME_APPLIED
    escrituras = len(driver.writes)

    # Segundo intento a nivel de executor: todas las claves ya estan marcadas.
    vista = SignedView.of(plan)
    contexto = ExecutionContext(operator_id="pjc", written_at="2026-07-27T12:00:00Z",
                                applied_keys=llaves)
    try:
        salida = execute_plan(driver, vista, contexto)
    except WriterError as exc:
        pytest.fail(
            "RC2-05 REINTENTO: el segundo apply no fue un no-op y aborto por "
            f"{exc.code}: intento volver a crear lo que ya estaba"
        )

    assert len(driver.writes) == escrituras, (
        "RC2-05 REINTENTO DUPLICA: el segundo apply escribio de nuevo "
        f"({len(driver.writes) - escrituras} escrituras mas)"
    )
    assert _entidades_creadas(driver) == {ILARIA, CASA}
    assert driver.aristas == [("LEADS", ILARIA, CASA)], (
        f"RC2-05 REINTENTO DUPLICA: las aristas tras dos apply son {driver.aristas}"
    )
    assert salida.applied == [] and len(salida.noop_keys) == len(plan["mutation_operations"]), (
        "RC2-05 REINTENTO: el segundo apply volvio a ejecutar operaciones: "
        f"{len(salida.applied)} aplicadas, {len(salida.noop_keys)} no-op"
    )


# ===========================================================================
# (g) sin altas: el plan es el de siempre
# ===========================================================================
#: `plan_hash` del plan de dos entidades YA EXISTENTES, medido sobre `main`
#: ANTES de esta correccion (RC2-05). Si cambia, la correccion movio un plan que
#: hoy funciona.
HASH_PLAN_SIN_ALTAS = "33f6bd8a116b7e100810e08681cb66079bee19a8655d309c9acf8b21ee05aced"


def _plan_sin_altas():
    contexto = _contexto(altas=_altas(), anclas={ILARIA: _ancla(7, "cd"), CASA: _ancla(3, "ef")})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    return _sellar([prop])


def test_g_sin_altas_el_plan_es_identico_al_de_antes():
    build = _plan_sin_altas()
    assert build.plan_doc["plan_hash"]["value"] == HASH_PLAN_SIN_ALTAS, (
        "RC2-05 PLAN MOVIDO: el plan sin altas ya no es el de antes de la correccion: "
        f"{build.plan_doc['plan_hash']['value']}"
    )
    proyeccion = _ops(build, "PROJECT_RELATION")
    assert len(proyeccion) == 1 and _ops(build, "CREATE_ENTITY") == []
    assert proyeccion[0]["expected_state"] == "WOULD_UPDATE"
    assert proyeccion[0]["expected_version"] == 7
    assert proyeccion[0]["expected_hash"] == _hash("cd")
    orden = [o["operation_id"] for o in build.plan_doc["mutation_operations"]]
    assert orden == sorted(orden)


def test_g_la_identidad_logica_del_plan_no_depende_de_las_altas():
    con = _plan_dos_altas()
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    sin = _sellar([_propuesta(1, contexto, ILARIA, CASA)])  # altas sin aprobar
    assert con.plan_doc["plan_id"] == sin.plan_doc["plan_id"]
    assert con.plan_doc["plan_hash"]["value"] != sin.plan_doc["plan_hash"]["value"]


def test_g_sin_ancla_y_sin_alta_declarada_se_sigue_omitiendo_con_su_codigo():
    contexto = _contexto(anclas={})
    build = _sellar([_propuesta(1, contexto, ILARIA, CASA)])
    assert _ops(build, "PROJECT_RELATION") == []
    assert _codigos(build) == ["PROJECTION_NO_ANCHOR"], (
        "RC2-05 CODIGO DISTINCION: sin alta declarada el motivo es la falta de "
        f"ancla: {_codigos(build)}"
    )


# ===========================================================================
# (h) ambito y workspace: nada cruza
# ===========================================================================
def test_h_un_alta_aprobada_que_no_es_de_esta_corrida_no_ancla_nada():
    """El id viene aprobado pero la corrida (su workspace) no lo declara."""
    contexto = _contexto(altas=_altas(ILARIA), anclas={})  # CASA no declarada aqui
    prop = _propuesta(1, contexto, ILARIA, CASA)
    build = _sellar([prop], [ILARIA, CASA], tipos={CASA: "Character"})

    assert CASA not in {o["target_entity_id"] for o in _ops(build, "CREATE_ENTITY")}, (
        "RC2-05 AMBITO: se creo una entidad que la corrida de este ambito no declara"
    )
    assert _ops(build, "PROJECT_RELATION") == [], (
        "RC2-05 AMBITO: se proyecto una relacion hacia una entidad de otro ambito"
    )
    assert [o.code for o in build.altas_omitted] == ["ALTA_NOT_DECLARED_IN_RUN"]
    assert _codigos(build) == ["PROJECTION_NO_ANCHOR"]


def test_h_el_plan_lleva_el_ambito_de_la_corrida():
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={}, partida_id="partida:rc205")
    build = _sellar([_propuesta(1, contexto, ILARIA, CASA)], [ILARIA, CASA])
    plan = _plan_con_arista(build)
    assert plan["workspace"] == W.WORKSPACE
    assert plan["partida_id"] == "partida:rc205"
    assert plan["scope"]["partida_id"] == "partida:rc205"


def test_h_un_extremo_existente_de_otra_partida_aborta_y_no_deja_nada():
    """La arista hacia un nodo que el plan no ve (otra partida) no se escribe.

    El plan es de capa juego; el extremo existente vive en `partida:B`. El
    ancla de la arista es el alta del plan, pero el EXTREMO existente sigue
    sometido a la visibilidad del writer: aborta y revierte las altas.
    """
    contexto = _contexto(altas=_altas(CASA), anclas={EXISTENTE: _ancla()})
    prop = _propuesta(1, contexto, CASA, EXISTENTE)
    plan = _plan_con_arista(_sellar([prop], [CASA]))
    driver = GrafoVivo(nodes={
        ("entity", EXISTENTE): {"version": 7, "state_hash": "cd" * 32, "partida_id": "partida:B"},
    })
    resultado = _aplicar(plan, driver)

    assert resultado.outcome == OUTCOME_ABORTED and codes.EXEC_TARGET_MISSING in resultado.codes, (
        f"RC2-05 AMBITO: la arista cruzo de ambito: {resultado.outcome} {resultado.codes}"
    )
    assert driver.aristas == []
    assert _entidades_creadas(driver) == {EXISTENTE}


def test_h_un_plan_de_otro_workspace_no_se_aplica():
    plan = _plan_con_arista(_plan_dos_altas())
    escritor = W.make_writer(GrafoVivo(), workspace="otro-workspace")
    resultado = escritor.write(
        plan,
        W.apply_request(plan, current_snapshot_id=plan["snapshot_id"],
                        workspace="otro-workspace", env=W.apply_env("otro-workspace")),
    )
    assert not resultado.ok, "RC2-05 AMBITO: un plan de un workspace se aplico en otro"
    assert codes.PLAN_WORKSPACE_MISMATCH in resultado.codes


# ===========================================================================
# H3 -- el alta que sale no-op NO ancla una arista nueva
# ===========================================================================
def _claves_de_altas(plan: dict) -> dict:
    return {
        o["target_entity_id"]: o["idempotency_key"]
        for o in plan["mutation_operations"] if o["operation_type"] == "CREATE_ENTITY"
    }


def _pareja_de_planes_con_alta_compartida():
    """Plan 1 (P1) y plan 2 (P1 + P2, otro predicado) con la MISMA alta.

    Misma corrida y mismo `snapshot_id`; el alta de ILARIA cuelga de la
    decision de P1 en los dos, asi que su `idempotency_key` es la misma.
    """
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    p1 = _propuesta(1, contexto, ILARIA, CASA)
    p2 = _propuesta(2, contexto, ILARIA, CASA, predicado="ALLIED_WITH")
    plan1 = _plan_con_arista(_sellar([p1], [ILARIA, CASA]))
    plan2 = _plan_con_arista(_sellar([p1, p2], [ILARIA, CASA]))
    assert _claves_de_altas(plan1) == _claves_de_altas(plan2), (
        "el escenario exige la misma clave de alta en los dos planes"
    )
    return plan1, plan2


def test_h3_un_alta_no_op_no_ancla_una_arista_nueva():
    plan1, plan2 = _pareja_de_planes_con_alta_compartida()
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan1, driver, llaves).outcome == OUTCOME_APPLIED
    assert driver.aristas == [("LEADS", ILARIA, CASA)]

    vista = SignedView.of(plan2)
    contexto = ExecutionContext(operator_id="pjc", written_at="2026-07-27T12:00:00Z",
                                applied_keys=llaves)
    codigo = None
    try:
        execute_plan(driver, vista, contexto)
    except WriterError as exc:
        codigo = exc.code
    assert codigo == codes.EXEC_ANCHOR_NOT_CREATED_HERE, (
        "RC2-05 ANCLA NO CREADA AQUI: la arista nueva se escribio anclada a un alta "
        f"que esta ejecucion no hizo (codigo={codigo!r}, aristas={driver.aristas})"
    )
    assert driver.aristas == [("LEADS", ILARIA, CASA)], "la arista nueva quedo escrita"
    assert driver.rolled_back


def test_h3_con_el_alta_creada_en_este_apply_la_arista_sigue_anclando():
    """GEMELO: el mismo plan 2 sobre un grafo vacio SI se aplica."""
    _plan1, plan2 = _pareja_de_planes_con_alta_compartida()
    driver = GrafoVivo()
    assert _aplicar(plan2, driver).outcome == OUTCOME_APPLIED
    assert sorted(a[0] for a in driver.aristas) == ["ALLIED_WITH", "LEADS"]


# ===========================================================================
# H11 -- el doble falla como el servidor cuando falta el alta
# ===========================================================================
def test_h11_una_arista_hacia_un_extremo_que_nadie_creo_aborta():
    contexto = _contexto(altas=_altas(CASA), anclas={EXISTENTE: _ancla()})
    plan = _plan_con_arista(_sellar([_propuesta(1, contexto, CASA, EXISTENTE)], [CASA]))
    driver = GrafoVivo()  # EXISTENTE no esta en el grafo
    resultado = _aplicar(plan, driver)
    assert resultado.outcome == OUTCOME_ABORTED and codes.EXEC_TARGET_MISSING in resultado.codes, (
        "RC2-05 EXTREMO FANTASMA: el doble acepto una arista hacia un nodo "
        f"inexistente: {resultado.outcome} {resultado.codes}"
    )
    assert driver.aristas == [] and _entidades_creadas(driver) == set()


# ===========================================================================
# H4 / H5 / H10 -- LIMITES DECLARADOS, medidos (caracterizacion, no garantia)
# ===========================================================================
def _altas_declaradas_por(source_id: str, texto: str) -> dict:
    """`{nombre: entity_id}` de las altas que la EXTRACCION declara para una fuente.

    Recorre la cadena entera desde los bytes (grafo vacio, sin catalogo) y llama
    a `entity_decisions.reconcile` con los mismos insumos que
    `review_export.run_entity_altas`: lo que sale es lo que el sobre de la
    corrida publicaria como alta pendiente.
    """
    from knowledge_v3.pipeline import entity_decisions  # noqa: PLC0415
    from knowledge_v3.pipeline.ingest_report import resolution_rows  # noqa: PLC0415
    from knowledge_v3.pipeline.pipeline import KnowledgePipeline  # noqa: PLC0415
    import test_knowledge_v3_e2e_global as G  # noqa: PLC0415

    gold = G.gold_dev()
    resultado = KnowledgePipeline(G.base_config(gold, writer_driver=None)).run(
        [G.raw_case(source_id, texto)], catalog_entities=[]
    )
    nombres = {
        str(m.mention_id): str(m.surface)
        for m in resultado.mentions if getattr(m, "surface", None)
    }
    ledger = entity_decisions.reconcile(
        resolutions=resolution_rows(resultado.resolutions),
        graph_entity_ids=[],
        workspace="",
        source_path="",
        names_by_mention=nombres,
        catalog_by_entity={},
    )
    return {str(d.name): d.entity_id for d in ledger.altas if d.entity_id}


def _id_de(altas: dict, fragmento: str):
    ids = {i for n, i in altas.items() if fragmento in n.lower()}
    return next(iter(ids)) if len(ids) == 1 else None


def test_h4_dos_fuentes_distintas_declaran_la_misma_alta():
    """ALCANZABLE, demostrado por la extraccion y no por una llamada repetida.

    Dos fuentes DISTINTAS (dos textos, dos `source_id`) que mencionan a la
    misma persona, ingeridas contra un grafo vacio, declaran como alta pendiente
    el MISMO `entity_id`: se deriva de (workspace, superficie, tipo), no de la
    fuente. Es la primera ingesta con varias fuentes.
    """
    import test_knowledge_v3_e2e_global as G  # noqa: PLC0415

    a = _altas_declaradas_por("src-n7-a", G.T_HECHO)
    b = _altas_declaradas_por("src-n7-b", G.T_CESACION)
    ida, idb = _id_de(a, "ilaria"), _id_de(b, "ilaria")
    assert ida and idb, (
        f"RC2-05 N7 EXTRACCION: la extraccion no declara el alta de Ilaria: A={a} B={b}"
    )
    assert ida == idb, (
        f"RC2-05 N7 EXTRACCION: dos fuentes declaran ids distintos ({ida} / {idb}): "
        "el limite H4 no seria alcanzable"
    )


def test_h4_otro_lado_sin_aprobar_el_alta_la_relacion_no_se_proyecta_pero_el_plan_aplica():
    """El otro lado del limite H4: si NO se aprueba el alta repetida, el plan de B
    se aplica (afirmaciones fuera de la entidad duplicada) y su relacion no se
    proyecta nunca, con su codigo."""
    plan_a = _plan_con_arista(_plan_dos_altas())
    contexto_b = _contexto(altas=_altas(ILARIA, OTRA), anclas={}, snapshot_id="snapshot:rc205-b2")
    build_b = _sellar([_propuesta(8, contexto_b, ILARIA, OTRA)], [])
    assert _codigos(build_b) == ["PROJECTION_ALTA_NOT_IN_PLAN"], _codigos(build_b)
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan_a, driver, llaves).outcome == OUTCOME_APPLIED
    resultado = _aplicar(build_b.plan_doc, driver, llaves)
    assert resultado.outcome == OUTCOME_APPLIED, f"{resultado.outcome} {resultado.codes}"
    assert driver.aristas == [("LEADS", ILARIA, CASA)], (
        f"la relacion de B no debia proyectarse: {driver.aristas}"
    )


def test_h4_la_segunda_corrida_sellada_antes_aborta_sin_escribir_y_al_resellar_aplica():
    """H4, YA NO ES UN LIMITE (#301). Corrida B sellada ANTES de aplicar A (el
    grafo estaba vacio al sellar) declara la misma entidad: su `CREATE_ENTITY`
    choca al aplicar --el grafo cambio entre el sellado y el APPLY-- y aborta
    SIN escribir nada. Volver a sellar B LEE el grafo: ILARIA no se crea otra
    vez, y con el enlace aprobado la arista de B se ancla en el nodo de A."""
    plan_a = _plan_con_arista(_plan_dos_altas())
    contexto_b = _contexto(altas=_altas(ILARIA, OTRA), anclas={}, snapshot_id="snapshot:rc205-b")
    prop_b = _propuesta(7, contexto_b, ILARIA, OTRA)
    plan_b = _plan_con_arista(_sellar_obs([prop_b], [ILARIA, OTRA], {}))
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan_a, driver, llaves).outcome == OUTCOME_APPLIED
    resultado = _aplicar(plan_b, driver, llaves)
    assert resultado.outcome == OUTCOME_ABORTED, resultado.outcome
    assert codes.EXEC_TARGET_ALREADY_EXISTS in resultado.codes, resultado.codes
    assert driver.aristas == [("LEADS", ILARIA, CASA)]
    assert _entidades_creadas(driver) == {ILARIA, CASA}

    resellado = _sellar_obs([prop_b], [ILARIA, OTRA], _observado(driver, ILARIA, OTRA),
                            enlazadas=[ILARIA])
    creadas = {o["target_entity_id"] for o in _ops(resellado, "CREATE_ENTITY")}
    assert creadas == {OTRA}, (
        f"RC2-05B ALTA EXISTENTE: al resellar se vuelve a crear lo que ya esta: {creadas}"
    )
    segundo = _aplicar(_plan_con_arista(resellado), driver, llaves)
    assert segundo.outcome == OUTCOME_APPLIED, (
        f"RC2-05B ALTA EXISTENTE: el resellado no se aplica: {segundo.outcome} {segundo.codes}"
    )
    assert sorted(driver.aristas) == [("LEADS", ILARIA, CASA), ("LEADS", ILARIA, OTRA)]
    assert _entidades_creadas(driver) == {ILARIA, CASA, OTRA}


def test_h5_resellar_la_misma_corrida_tras_aplicar_no_vuelve_a_crear_su_alta():
    """H5, YA NO ES UN LIMITE (#301). Aprobar despues una propuesta que ordena
    antes cambiaba la `decision_id` (y la clave) del alta y el resellado chocaba
    con su propio nodo. Con la lectura del grafo el alta YA APLICADA por esta
    corrida no se vuelve a emitir: la clave del alta deja de importar."""
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    p2 = _propuesta(2, contexto, ILARIA, CASA)
    p1 = _propuesta(1, contexto, ILARIA, CASA, predicado="ALLIED_WITH")  # ordena antes
    plan_a = _plan_con_arista(_sellar_obs([p2], [ILARIA, CASA], {}))
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan_a, driver, llaves).outcome == OUTCOME_APPLIED
    build_b = _sellar_obs([p1, p2], [ILARIA, CASA], _observado(driver, ILARIA, CASA),
                          propios=[plan_a["plan_hash"]["value"]])
    assert _ops(build_b, "CREATE_ENTITY") == [], (
        "RC2-05B N1: el resellado de la misma corrida vuelve a crear lo que ella misma creo"
    )
    resultado = _aplicar(_plan_con_arista(build_b), driver, llaves)
    assert resultado.outcome == OUTCOME_APPLIED, (
        f"RC2-05B N1: {resultado.outcome} {resultado.codes}"
    )
    assert sorted(a[0] for a in driver.aristas) == ["ALLIED_WITH", "LEADS"]
    assert _entidades_creadas(driver) == {ILARIA, CASA}


def test_h10_LIMITE_un_plan_de_revision_con_partida_no_es_aplicable():
    """LIMITE DECLARADO (H10), previo a RC2-05: el plan de revision no declara
    `known_from_session` y el writer aborta en ambito de partida. No se arregla
    aqui."""
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={}, partida_id="partida:rc205")
    plan = _sellar([_propuesta(1, contexto, ILARIA, CASA)], [ILARIA, CASA]).plan_doc
    assert plan["partida_id"] == "partida:rc205"
    resultado = _aplicar(plan, GrafoVivo())
    assert resultado.outcome == OUTCOME_ABORTED, resultado.outcome
    assert codes.EXEC_REVELACION_NO_DECLARADA in resultado.codes, resultado.codes


# ===========================================================================
# El texto declarado dice lo que el codigo hace
# ===========================================================================
def test_el_texto_de_sin_ancla_ya_no_promete_lo_que_el_plan_resuelve():
    catalogado = review_plan.PROJECTION_CODES["PROJECTION_NO_ANCHOR"]
    assert "entidad nueva aprobada en esta revision" not in catalogado, (
        "RC2-05 TEXTO RANCIO: PROJECTION_NO_ANCHOR sigue atribuyendo la omision a "
        f"un alta aprobada en esta revision, y eso ya se proyecta: {catalogado!r}"
    )
    nuevo = review_plan.PROJECTION_CODES["PROJECTION_ALTA_NOT_IN_PLAN"]
    assert "no entra en este plan" in nuevo and "arista no se proyecta" in nuevo


# ===========================================================================
# #301 -- EL SELLADO LEE EL GRAFO: entidades que ya existen, varias fuentes,
# relaciones sobre lo que creo un APPLY anterior, carreras y resultados veraces
# ===========================================================================
# Cada fallo lleva el prefijo `RC2-05B <CAUSA>:`, que exige el calibrador.

def test_301_un_alta_de_otra_corrida_no_se_crea_y_sin_enlace_su_arista_no_entra():
    """Punto 1 y 2. La entidad ya esta (la creo otra corrida). Aprobar aqui su
    alta NO es consentir enlazar con ese nodo: no hay `CREATE_ENTITY`, el alta se
    dice omitida con su causa y la arista no se proyecta. El resto SI se aplica."""
    plan_a = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan_a, driver, llaves).outcome == OUTCOME_APPLIED
    contexto_b = _contexto(altas=_altas(ILARIA, OTRA), anclas={}, snapshot_id="snapshot:rc205-b")
    build = _sellar_obs([_propuesta(7, contexto_b, ILARIA, OTRA)], [ILARIA, OTRA],
                        _observado(driver, ILARIA, OTRA))
    creadas = {o["target_entity_id"] for o in _ops(build, "CREATE_ENTITY")}
    assert creadas == {OTRA}, (
        f"RC2-05B ALTA EXISTENTE: el plan vuelve a crear lo que ya esta: {creadas}"
    )
    assert _codigos(build) == ["PROJECTION_EXISTING_NOT_CONFIRMED"], (
        "RC2-05B CONSENTIMIENTO: la arista se cuelga de un nodo de otra corrida sin "
        f"que nadie lo apruebe aqui: {_codigos(build)}"
    )
    assert [o.to_dict() for o in build.altas_omitted] == [
        {"entity_id": ILARIA, "code": "ALTA_ALREADY_IN_GRAPH"}
    ], f"RC2-05B CONSENTIMIENTO: el alta omitida no se dice: {build.altas_omitted}"
    assert build.existing_entities == (
        {"entity_id": ILARIA, "origin": review_plan.ORIGIN_ELSEWHERE, "linked": False,
         "version": 0},
    ), f"RC2-05B ALTA EXISTENTE: {build.existing_entities}"
    assert build.observed is True
    resultado = _aplicar(build.plan_doc, driver, llaves)
    assert resultado.outcome == OUTCOME_APPLIED, (
        f"RC2-05B ALTA EXISTENTE: {resultado.outcome} {resultado.codes}"
    )
    assert driver.aristas == [("LEADS", ILARIA, CASA)]
    assert _entidades_creadas(driver) == {ILARIA, CASA, OTRA}


def test_301_con_el_enlace_aprobado_la_arista_se_ancla_en_el_nodo_existente():
    """Punto 3. Con el enlace aprobado en ESTA corrida, la arista se ancla en el
    nodo de la otra con su version y su hash LEIDOS al sellar, y se aplica."""
    plan_a = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan_a, driver, llaves).outcome == OUTCOME_APPLIED
    contexto_b = _contexto(altas=_altas(ILARIA, OTRA), anclas={}, snapshot_id="snapshot:rc205-b")
    build = _sellar_obs([_propuesta(7, contexto_b, ILARIA, OTRA)], [ILARIA, OTRA],
                        _observado(driver, ILARIA, OTRA), enlazadas=[ILARIA])
    assert build.altas_omitted == () and build.projections_omitted == ()
    arista = _ops(build, "PROJECT_RELATION")
    assert arista, "RC2-05B ENLACE: con el enlace aprobado la arista no entra"
    nodo = driver.nodes[("entity", ILARIA)]
    assert arista[0]["target_entity_id"] == ILARIA
    assert arista[0]["expected_version"] == nodo["version"]
    assert arista[0]["expected_hash"]["value"] == nodo["state_hash"], (
        "RC2-05B VERSION AL SELLAR: el ancla no es la del nodo leido"
    )
    resultado = _aplicar(build.plan_doc, driver, llaves)
    assert resultado.outcome == OUTCOME_APPLIED, f"{resultado.outcome} {resultado.codes}"
    assert sorted(driver.aristas) == [("LEADS", ILARIA, CASA), ("LEADS", ILARIA, OTRA)]
    assert _entidades_creadas(driver) == {ILARIA, CASA, OTRA}


def test_301_N1_la_misma_corrida_anade_una_relacion_nueva_sobre_lo_que_creo():
    """N1. Tras aplicar, la misma corrida aprueba otra relacion sobre lo que ya
    creo. Antes: `EXEC_ANCHOR_NOT_CREATED_HERE` (ver H3). Ahora el sellado ve que
    esos nodos los escribio un plan de ESTA corrida y ancla en ellos."""
    plan1, _legado = _pareja_de_planes_con_alta_compartida()
    driver = GrafoVivo()
    llaves = InMemoryAppliedKeys()
    assert _aplicar(plan1, driver, llaves).outcome == OUTCOME_APPLIED
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    p1 = _propuesta(1, contexto, ILARIA, CASA)
    p2 = _propuesta(2, contexto, ILARIA, CASA, predicado="ALLIED_WITH")
    build = _sellar_obs([p1, p2], [ILARIA, CASA], _observado(driver, ILARIA, CASA),
                        propios=[plan1["plan_hash"]["value"]])
    assert _ops(build, "CREATE_ENTITY") == [], (
        "RC2-05B N1: el resellado vuelve a crear lo que esta corrida ya creo"
    )
    assert build.projections_omitted == (), (
        f"RC2-05B N1: lo creado por esta corrida no se reconoce como suyo: {_codigos(build)}"
    )
    assert all(o["expected_state"] == "WOULD_UPDATE" and o["expected_version"] is not None
               for o in _ops(build, "PROJECT_RELATION"))
    assert {e["origin"] for e in build.existing_entities} == {review_plan.ORIGIN_THIS_RUN}
    resultado = _aplicar(build.plan_doc, driver, llaves)
    assert resultado.outcome == OUTCOME_APPLIED, (
        f"RC2-05B N1: {resultado.outcome} {resultado.codes}"
    )
    assert sorted(a[0] for a in driver.aristas) == ["ALLIED_WITH", "LEADS"]
    assert _entidades_creadas(driver) == {ILARIA, CASA}


def test_301_la_deriva_entre_la_ingesta_y_el_sellado_se_sigue_detectando():
    """Lado 1 del refresco ACOTADO. Lo que la corrida observo al ingerir (v7)
    conserva su ancla aunque al sellar el grafo diga v9: el plan es el mismo que
    sin lectura y el APPLY aborta por version (`EXEC_VERSION_MISMATCH`), como en
    `main`. Un hecho extraido contra la v7 no se aplica contra la v9 sin revision.
    Igual si el nodo ya no esta: el plan no cambia y el APPLY lo detecta."""
    contexto = _contexto(altas=_altas(CASA), anclas={EXISTENTE: _ancla(7, "cd")})
    prop = _propuesta(1, contexto, EXISTENTE, CASA)
    legado = _sellar([prop], [CASA])
    leido = _sellar_obs([prop], [CASA], {EXISTENTE: {"version": 9, "state_hash": "ef" * 32}})
    arista = _ops(leido, "PROJECT_RELATION")[0]
    assert (arista["expected_version"], arista["expected_hash"]["value"]) == (7, "cd" * 32), (
        f"RC2-05B DERIVA: el ancla de la ingesta se refresco al sellar: {arista}"
    )
    assert leido.plan_doc == legado.plan_doc, (
        "RC2-05B DERIVA: leer el grafo cambia el plan de lo que la ingesta ya observo"
    )
    actual = {("entity", EXISTENTE): {"version": 9, "state_hash": "ef" * 32, "partida_id": None}}
    resultado = _aplicar(leido.plan_doc, GrafoVivo(nodes=dict(actual)))
    assert resultado.outcome == OUTCOME_ABORTED and codes.EXEC_VERSION_MISMATCH in resultado.codes, (
        f"RC2-05B DERIVA: la deriva v7 -> v9 no se detecta: {resultado.outcome} {resultado.codes}"
    )
    desaparecida = _sellar_obs([prop], [CASA], {})
    assert desaparecida.plan_doc == legado.plan_doc and _codigos(desaparecida) == []


def test_301_lo_que_creo_esta_corrida_se_ancla_en_lo_leido_al_sellar():
    """Lado 2. Una entidad que creo un APPLY anterior de ESTA corrida no tiene
    ancla de la ingesta: se ancla en la version y el hash leidos al sellar (el
    `plan_hash` cambia con ellos; `snapshot_id` y `plan_id`, no)."""
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)

    def con(version, valor):
        return _sellar_obs([prop], [ILARIA, CASA], {ILARIA: {
            "version": version, "state_hash": valor * 32, "written_by_plan_hash": "propio"}},
            propios=["propio"])

    uno, otro = con(9, "ef"), con(11, "ab")
    arista = _ops(otro, "PROJECT_RELATION")[0]
    assert (arista["expected_version"], arista["expected_hash"]["value"]) == (11, "ab" * 32), (
        f"RC2-05B VERSION AL SELLAR: el ancla no es la leida al sellar: {arista}"
    )
    assert uno.plan_doc["plan_hash"] != otro.plan_doc["plan_hash"], (
        "RC2-05B VERSION AL SELLAR: el plan_hash no cambia con lo que se leyo"
    )
    assert uno.plan_doc["snapshot_id"] == otro.plan_doc["snapshot_id"]
    assert uno.plan_doc["plan_id"] == otro.plan_doc["plan_id"]


def test_301_observar_un_grafo_vacio_no_cambia_el_plan():
    """Sin nada visible el plan es el de siempre: misma identidad, mismo hash."""
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    prop = _propuesta(1, contexto, ILARIA, CASA)
    legado = _sellar([prop], [ILARIA, CASA])
    observado = _sellar_obs([prop], [ILARIA, CASA], {})
    assert observado.plan_doc == legado.plan_doc, (
        "RC2-05B PLAN MOVIDO: observar un grafo sin nada cambia el plan"
    )
    assert legado.observed is False and observado.observed is True


def test_301_la_pregunta_al_grafo_nombra_extremos_y_altas_con_el_ambito_del_plan():
    contexto = _contexto(altas=_altas(ILARIA, CASA, OTRA), anclas={}, partida_id="partida:rc205")
    prop = _propuesta(1, contexto, ILARIA, CASA)
    peticion = review_plan.observation_request([prop], JOB, [{"entity_id": OTRA}])
    assert peticion == {
        "workspace": W.WORKSPACE, "partida_id": "partida:rc205",
        "entity_ids": sorted([ILARIA, CASA, OTRA]),
    }, f"RC2-05B PETICION: {peticion}"
    assert review_plan.observation_request([], JOB) is None


def test_301_la_lectura_del_sellado_esta_acotada_y_no_escribe():
    """La consulta: workspace en el MATCH, el predicado de VISIBILIDAD del writer
    y nada que escriba. Lo que hace de verdad lo mide el caso con Neo4j real."""
    from knowledge_v3.writer import cypher

    con_partida = cypher.read_entities_for_seal([ILARIA], W.WORKSPACE, "partida:A")
    assert "{workspace: $ws}" in con_partida.cypher and con_partida.params["ws"] == W.WORKSPACE
    assert cypher._visible_predicate("n", "partida:A") in con_partida.cypher, (
        "RC2-05B AMBITO CYPHER: la lectura del sellado no acota por partida"
    )
    assert con_partida.params["partida_id"] == "partida:A"
    juego = cypher.read_entities_for_seal([ILARIA], W.WORKSPACE, None)
    assert cypher._visible_predicate("n", None) in juego.cypher, (
        "RC2-05B AMBITO CYPHER: la lectura de capa juego no exige capa juego"
    )
    for palabra in ("CREATE", "MERGE", "SET ", "DELETE", "REMOVE"):
        assert palabra not in con_partida.cypher.upper(), palabra


class _Restriccion(Exception):
    """Lo que el driver de Neo4j levanta al violar una restriccion de unicidad."""

    code = "Neo.ClientError.Schema.ConstraintValidationFailed"


class TxCarrera(TxVivo):
    def run(self, cypher: str, params: dict):
        if (cypher.startswith("CREATE (n:") and "V3Entity" in cypher
                and params["props"]["entity_id"] == self.driver.en_carrera):
            self.driver.queries.append((cypher, params))
            raise _Restriccion("Node already exists with label `V3Entity`")
        return super().run(cypher, params)

    def commit(self):
        if self.driver.carrera_al_confirmar:
            raise _Restriccion("ya existe (al confirmar)")
        return super().commit()


class SesionCarrera(SesionViva):
    def begin_transaction(self):
        tx = TxCarrera(self.driver)
        self.driver.transactions.append(tx)
        return tx


class GrafoConCarrera(GrafoVivo):
    def __init__(self, en_carrera=None, al_confirmar=False):
        super().__init__()
        self.en_carrera = en_carrera
        self.carrera_al_confirmar = al_confirmar

    def session(self):
        return SesionCarrera(self)


@pytest.mark.parametrize("al_confirmar", [False, True], ids=["al-crear", "al-confirmar"])
def test_301_dos_apply_a_la_vez_creando_la_misma_entidad_dicen_ya_existe(al_confirmar):
    """Punto 4. Otro APPLY confirma el mismo nodo entre la lectura previa y el
    CREATE (o el COMMIT): el servidor lo para por unicidad. Se dice «ya existe»,
    no «fallo el grafo», y no queda nada escrito."""
    plan = _plan_con_arista(_plan_dos_altas())
    driver = GrafoConCarrera(en_carrera=None if al_confirmar else ILARIA,
                             al_confirmar=al_confirmar)
    resultado = _aplicar(plan, driver)
    assert resultado.outcome == OUTCOME_ABORTED
    assert codes.EXEC_TARGET_ALREADY_EXISTS in resultado.codes, (
        f"RC2-05B CARRERA: la carrera se dice como otra cosa: {resultado.codes}"
    )
    assert codes.EXEC_DRIVER_FAILURE not in resultado.codes
    assert driver.aristas == [] and _entidades_creadas(driver) == set()


def test_301_un_fallo_del_driver_que_no_es_la_carrera_sigue_siendo_fallo_del_driver():
    plan = _plan_con_arista(_plan_dos_altas())
    driver = GrafoVivo()
    driver.fallo_en_arista = True
    resultado = _aplicar(plan, driver)
    assert codes.EXEC_DRIVER_FAILURE in resultado.codes, resultado.codes
    assert codes.EXEC_TARGET_ALREADY_EXISTS not in resultado.codes


# ===========================================================================
# CON NEO4J REAL (NO EJECUTADO en laboratorio: lo ejecuta la CI / la RC-3)
# ===========================================================================
LIVE = os.environ.get("S9K_WRITER_NEO4J_REAL", "").strip() == "1"

CENSO = (
    "CALL () { MATCH (n:V3Entity) RETURN count(n) AS entidades } "
    "CALL () { MATCH (n:V3Assertion) RETURN count(n) AS aserciones } "
    "CALL () { MATCH (:V3Entity)-[r]->(:V3Entity) RETURN count(r) AS aristas } "
    "RETURN entidades, aserciones, aristas"
)


@pytest.fixture(scope="module")
def _driver_rc205():
    import test_knowledge_v3_writer_neo4j_real as WR

    with WR.neo4j_efimero("s9k-rc205-test") as driver:
        yield driver


@pytest.fixture()
def graph(_driver_rc205):
    import test_knowledge_v3_writer_neo4j_real as WR

    probe = WR.GraphProbe(_driver_rc205)
    probe.clean()
    yield probe
    probe.clean()


def _censo_real(graph) -> dict:
    return graph.run(CENSO, {})[0]


def _aristas_reales(graph) -> list:
    return graph.run(
        "MATCH (a:V3Entity)-[r]->(b:V3Entity) RETURN type(r) AS tipo, "
        "a.entity_id AS desde, b.entity_id AS hasta, r.idempotency_key AS clave, "
        "r.decision_id AS decision, r.evidence_fragment_ids AS evidencia, "
        "r.written_by_plan_hash AS plan_hash ORDER BY tipo, desde, hasta",
        {},
    )


def _marcas_reales(graph) -> int:
    return graph.run("MATCH (m:V3AppliedOperation) RETURN count(m) AS n", {})[0]["n"]


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_primera_ingesta_proyecta_la_relacion_y_reaplicar_no_duplica(graph):
    """Plan del producto -> apply -> arista presente -> segundo apply sin cambios.

    Lo ejecuta el paso «Cobertura Neo4j REAL» de la CI (el modulo lee
    `S9K_WRITER_NEO4J_REAL`, asi que el descubridor lo recoge solo).
    """
    import test_knowledge_v3_e2e_neo4j_real as E  # noqa: PLC0415

    plan = _plan_con_arista(_plan_dos_altas())
    proyeccion = _ops_de(plan, "PROJECT_RELATION")[0]
    antes = _censo_real(graph)
    assert antes["entidades"] == 0 and antes["aserciones"] == 0 and antes["aristas"] == 0, antes

    primero = E.writer_for(plan, graph.driver, InMemoryAppliedKeys()).write(
        plan, E.request_for(plan)
    )
    assert primero.outcome == "APPLIED", (primero.outcome, primero.codes)
    despues = _censo_real(graph)
    assert despues["entidades"] == 2 and despues["aserciones"] == 1, despues
    assert despues["aristas"] == 1, (
        f"RC2-05 SIN PROYECCION: el primer apply no materializo la relacion: {despues}"
    )
    aristas = _aristas_reales(graph)
    assert [(f["tipo"], f["desde"], f["hasta"]) for f in aristas] == [("LEADS", ILARIA, CASA)]
    # PROPIEDADES de la arista: lo que la une a su plan, su decision y su evidencia.
    assert aristas[0]["clave"] == proyeccion["idempotency_key"], (
        "RC2-05 SIN PROYECCION: la arista no lleva la clave de idempotencia del plan"
    )
    assert aristas[0]["decision"] == proyeccion["decision_id"]
    assert sorted(aristas[0]["evidencia"] or []) == sorted(proyeccion["evidence_fragment_ids"])
    assert aristas[0]["plan_hash"] == plan["plan_hash"]["value"]
    marcas = _marcas_reales(graph)
    assert marcas == len(plan["mutation_operations"]), marcas

    # REINTENTO con un almacen de claves NUEVO: lo unico que recuerda lo aplicado
    # son las marcas del propio grafo. No se duplica ni un nodo ni una arista.
    segundo = E.writer_for(plan, graph.driver, InMemoryAppliedKeys()).write(
        plan, E.request_for(plan)
    )
    assert segundo.outcome == "APPLIED", (
        f"RC2-05 REINTENTO DUPLICA: el segundo apply no termino en APPLIED: "
        f"{segundo.outcome} {segundo.codes}"
    )
    assert segundo.applied_operations == 0 and segundo.noop_operations == len(
        plan["mutation_operations"]
    ), (
        f"RC2-05 REINTENTO DUPLICA: el segundo apply escribio {segundo.applied_operations} "
        f"y dejo {segundo.noop_operations} como no-op"
    )
    assert _censo_real(graph) == despues, "RC2-05 REINTENTO DUPLICA: el censo cambio"
    assert _aristas_reales(graph) == aristas
    assert _marcas_reales(graph) == marcas


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_alta_sin_aprobar_no_deja_arista(graph):
    """Rechazo parcial: la relacion no se proyecta y el grafo no la tiene."""
    import test_knowledge_v3_e2e_neo4j_real as E  # noqa: PLC0415

    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    build = _sellar([_propuesta(1, contexto, ILARIA, CASA)], [ILARIA])  # CASA sin aprobar
    plan = build.plan_doc
    assert _ops(build, "PROJECT_RELATION") == [], "RC2-05 SIN APROBACION: hay arista en el plan"

    resultado = E.writer_for(plan, graph.driver, InMemoryAppliedKeys()).write(
        plan, E.request_for(plan)
    )
    assert resultado.outcome == "APPLIED", (resultado.outcome, resultado.codes)
    censo = _censo_real(graph)
    assert censo["entidades"] == 1 and censo["aserciones"] == 1, censo
    assert censo["aristas"] == 0, (
        f"RC2-05 SIN APROBACION: el grafo tiene una arista que nadie aprobo: {censo}"
    )


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
@pytest.mark.parametrize("existente_es_sujeto", [True, False])
def test_neo4j_real_extremo_existente_y_extremo_nuevo(graph, existente_es_sujeto):
    """Una entidad que YA esta en el grafo (con su estado real) y una nueva.

    El ancla del extremo existente se LEE del grafo (version y hash reales) y el
    plan la copia: el control optimista contra un servidor de verdad.
    """
    import test_knowledge_v3_e2e_neo4j_real as E  # noqa: PLC0415

    # 1. Siembra por el producto: EXISTENTE y OTRA, con una relacion.
    contexto0 = _contexto(altas=_altas(EXISTENTE, OTRA), anclas={}, snapshot_id="snapshot:rc205-s0")
    plan0 = _plan_con_arista(_sellar([_propuesta(5, contexto0, EXISTENTE, OTRA)], [EXISTENTE, OTRA]))
    r0 = E.writer_for(plan0, graph.driver, InMemoryAppliedKeys()).write(plan0, E.request_for(plan0))
    assert r0.outcome == "APPLIED", (r0.outcome, r0.codes)
    fila = graph.run(
        "MATCH (e:V3Entity {entity_id: $id}) RETURN e.version AS version, e.state_hash AS hash",
        {"id": EXISTENTE},
    )[0]
    ancla = {"version": fila["version"], "state_hash": {"algorithm": "sha256", "value": fila["hash"]},
             "pending_creation": False, "observed": True}

    # 2. Plan nuevo: el extremo existente con su ancla REAL + una alta nueva.
    sujeto, objeto = (EXISTENTE, CASA) if existente_es_sujeto else (CASA, EXISTENTE)
    contexto1 = _contexto(altas=_altas(CASA), anclas={EXISTENTE: ancla}, snapshot_id="snapshot:rc205-s1")
    plan1 = _plan_con_arista(_sellar([_propuesta(6, contexto1, sujeto, objeto)], [CASA]))
    antes = _censo_real(graph)
    r1 = E.writer_for(plan1, graph.driver, InMemoryAppliedKeys()).write(plan1, E.request_for(plan1))
    assert r1.outcome == "APPLIED", (
        f"RC2-05 SIN PROYECCION: el caso mixto no se aplico: {r1.outcome} {r1.codes}"
    )
    despues = _censo_real(graph)
    assert despues["entidades"] == antes["entidades"] + 1
    assert despues["aristas"] == antes["aristas"] + 1, (
        f"RC2-05 SIN PROYECCION: falta la arista del caso mixto: {antes} -> {despues}"
    )
    assert ("LEADS", sujeto, objeto) in [
        (f["tipo"], f["desde"], f["hasta"]) for f in _aristas_reales(graph)
    ]


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_fallo_a_mitad_revierte_todo_y_no_es_exito(graph):
    """El extremo existente que el plan da por observado NO esta en el grafo: el
    apply crea la alta, falla al enlazar y REVIERTE todo (nodos, afirmacion y
    marcas de idempotencia). Nunca `APPLIED`."""
    import test_knowledge_v3_e2e_neo4j_real as E  # noqa: PLC0415

    contexto = _contexto(altas=_altas(CASA), anclas={EXISTENTE: _ancla()})
    plan = _plan_con_arista(_sellar([_propuesta(1, contexto, CASA, EXISTENTE)], [CASA]))
    antes = _censo_real(graph)
    assert antes == {"entidades": 0, "aserciones": 0, "aristas": 0}, antes
    resultado = E.writer_for(plan, graph.driver, InMemoryAppliedKeys()).write(
        plan, E.request_for(plan)
    )
    assert resultado.outcome == "ABORTED" and not resultado.ok, (
        f"RC2-05 EXITO FALSO: un apply que no pudo enlazar termino como {resultado.outcome}"
    )
    assert "EXEC_TARGET_MISSING" in resultado.codes, resultado.codes
    assert _censo_real(graph) == antes, (
        "RC2-05 EXITO FALSO: el fallo a mitad dejo estado en el grafo"
    )
    assert _marcas_reales(graph) == 0, "RC2-05 EXITO FALSO: quedaron marcas de idempotencia"


# ---------------------------------------------------------------------------
# #301 CON NEO4J REAL: la lectura del sellado y lo que habilita
# ---------------------------------------------------------------------------
def _observado_real(graph, ids, partida_id=None, workspace=None) -> dict:
    """La MISMA lectura que hace el visor al sellar, en sesion de LECTURA."""
    from knowledge_v3.writer import cypher  # noqa: PLC0415

    consulta = cypher.read_entities_for_seal(ids, workspace or W.WORKSPACE, partida_id)
    with graph.driver.session(default_access_mode="READ") as sesion:
        filas = [dict(f) for f in sesion.run(consulta.cypher, consulta.params)]
    return {
        f["entity_id"]: {"version": f["version"], "state_hash": f["state_hash"],
                         "written_by_plan_hash": f["written_by_plan_hash"],
                         "workspace": f["workspace"], "partida_id": f["partida_id"]}
        for f in filas
    }


def _aplicar_real(plan, graph, keys=None):
    import test_knowledge_v3_e2e_neo4j_real as E  # noqa: PLC0415

    return E.writer_for(plan, graph.driver, keys or InMemoryAppliedKeys()).write(
        plan, E.request_for(plan))


def _cuenta_entidad(graph, entity_id) -> int:
    return graph.run(
        "MATCH (e:V3Entity {entity_id: $id, workspace: $ws}) RETURN count(e) AS n",
        {"id": entity_id, "ws": W.WORKSPACE},
    )[0]["n"]


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_301_dos_fuentes_con_la_misma_entidad(graph):
    """Puntos 1, 2, 3 y 5 contra Neo4j real. Fuente A crea ILARIA; fuente B la
    vuelve a proponer. B NO la crea otra vez; sin enlace su arista no entra (y el
    resto de B si); con el enlace aprobado, resellar B ancla la arista en el
    nodo de A con su version y hash REALES, y lo ya aplicado sale sin cambios."""
    plan_a = _plan_con_arista(_plan_dos_altas())
    assert _aplicar_real(plan_a, graph).outcome == "APPLIED"
    contexto_b = _contexto(altas=_altas(ILARIA, OTRA), anclas={}, snapshot_id="snapshot:rc205-b")
    prop_b = _propuesta(7, contexto_b, ILARIA, OTRA)

    sin_enlace = _sellar_obs([prop_b], [ILARIA, OTRA], _observado_real(graph, [ILARIA, OTRA]))
    assert {o["target_entity_id"] for o in _ops(sin_enlace, "CREATE_ENTITY")} == {OTRA}, (
        "RC2-05B ALTA EXISTENTE: contra el grafo real, B vuelve a crear ILARIA"
    )
    assert _codigos(sin_enlace) == ["PROJECTION_EXISTING_NOT_CONFIRMED"], (
        f"RC2-05B CONSENTIMIENTO: {_codigos(sin_enlace)}"
    )
    primero = _aplicar_real(sin_enlace.plan_doc, graph)
    assert primero.outcome == "APPLIED", (primero.outcome, primero.codes)
    assert _cuenta_entidad(graph, ILARIA) == 1
    assert [(f["tipo"], f["desde"], f["hasta"]) for f in _aristas_reales(graph)] == [
        ("LEADS", ILARIA, CASA)
    ], "RC2-05B CONSENTIMIENTO: sin enlace aprobado la arista de B esta en el grafo"

    con_enlace = _sellar_obs(
        [prop_b], [ILARIA, OTRA], _observado_real(graph, [ILARIA, OTRA]),
        propios=[sin_enlace.plan_doc["plan_hash"]["value"]], enlazadas=[ILARIA],
    )
    assert _ops(con_enlace, "CREATE_ENTITY") == [], (
        "RC2-05B N1: el resellado de B vuelve a crear OTRA, que B ya creo"
    )
    nodo = graph.run(
        "MATCH (e:V3Entity {entity_id: $id}) RETURN e.version AS v, e.state_hash AS h",
        {"id": ILARIA},
    )[0]
    arista = _ops(con_enlace, "PROJECT_RELATION")[0]
    assert (arista["expected_version"], arista["expected_hash"]["value"]) == (nodo["v"], nodo["h"])
    segundo = _aplicar_real(con_enlace.plan_doc, graph)
    assert segundo.outcome == "APPLIED", (
        f"RC2-05B ENLACE: {segundo.outcome} {segundo.codes}"
    )
    assert sorted((f["tipo"], f["desde"], f["hasta"]) for f in _aristas_reales(graph)) == [
        ("LEADS", ILARIA, CASA), ("LEADS", ILARIA, OTRA),
    ]
    censo = _censo_real(graph)
    assert censo == {"entidades": 3, "aserciones": 2, "aristas": 2}, censo
    assert _cuenta_entidad(graph, ILARIA) == 1


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_301_N1_la_misma_corrida_anade_una_relacion_sobre_lo_que_creo(graph):
    contexto = _contexto(altas=_altas(ILARIA, CASA), anclas={})
    p1 = _propuesta(1, contexto, ILARIA, CASA)
    p2 = _propuesta(2, contexto, ILARIA, CASA, predicado="ALLIED_WITH")
    plan1 = _plan_con_arista(_sellar_obs([p1], [ILARIA, CASA], _observado_real(graph, [ILARIA, CASA])))
    assert _aplicar_real(plan1, graph).outcome == "APPLIED"
    build = _sellar_obs([p1, p2], [ILARIA, CASA], _observado_real(graph, [ILARIA, CASA]),
                        propios=[plan1["plan_hash"]["value"]])
    assert _ops(build, "CREATE_ENTITY") == [] and build.projections_omitted == (), (
        f"RC2-05B N1: {_codigos(build)}"
    )
    resultado = _aplicar_real(build.plan_doc, graph)
    assert resultado.outcome == "APPLIED", (
        f"RC2-05B N1: {resultado.outcome} {resultado.codes}"
    )
    assert sorted(f["tipo"] for f in _aristas_reales(graph)) == ["ALLIED_WITH", "LEADS"]
    assert _censo_real(graph) == {"entidades": 2, "aserciones": 2, "aristas": 2}


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_301_la_lectura_del_sellado_no_escribe_y_no_sale_de_su_ambito(graph):
    """La sesion de LECTURA no puede escribir (lo impide el servidor), y la
    consulta no devuelve lo que esta en otro workspace ni en otra partida."""
    graph.run(
        "CREATE (:V3Entity {entity_id: $x, workspace: $ws, version: 1, state_hash: 'aa'}) "
        "CREATE (:V3Entity {entity_id: $x, workspace: 'ws-ajeno', version: 5}) "
        "CREATE (:V3Entity {entity_id: $y, workspace: $ws, partida_id: 'partida:B', version: 2})",
        {"x": ILARIA, "y": OTRA, "ws": W.WORKSPACE},
    )
    juego = _observado_real(graph, [ILARIA, OTRA])
    assert set(juego) == {ILARIA} and juego[ILARIA]["workspace"] == W.WORKSPACE, (
        f"RC2-05B AMBITO: la lectura de capa juego ve otro ambito: {juego}"
    )
    assert juego[ILARIA]["version"] == 1
    desde_a = _observado_real(graph, [ILARIA, OTRA], partida_id="partida:A")
    assert set(desde_a) == {ILARIA}, f"RC2-05B AMBITO: desde A se ve la partida B: {desde_a}"
    desde_b = _observado_real(graph, [ILARIA, OTRA], partida_id="partida:B")
    assert set(desde_b) == {ILARIA, OTRA}
    escribio = False
    try:
        with graph.driver.session(default_access_mode="READ") as sesion:
            sesion.run("CREATE (:SondaDeEscritura {x: 1})").consume()
            escribio = True
    except Exception:  # noqa: BLE001 - el servidor rechaza la escritura
        pass
    restos = graph.run("MATCH (s:SondaDeEscritura) RETURN count(s) AS n", {})[0]["n"]
    assert not escribio and restos == 0, (
        "RC2-05B SOLO LECTURA: una sesion de lectura pudo escribir en el grafo"
    )


@pytest.mark.skipif(not LIVE, reason="Neo4j real efimero: activar con S9K_WRITER_NEO4J_REAL=1")
def test_neo4j_real_301_dos_apply_a_la_vez_crean_la_misma_entidad_una_sola_vez(graph):
    """Punto 4. Dos planes (dos corridas) con la MISMA alta, sellados sobre un
    grafo vacio y aplicados A LA VEZ: uno entra; el otro aborta diciendo «ya
    existe» y no deja nada; ILARIA existe una sola vez."""
    import threading

    plan_a = _plan_con_arista(_plan_dos_altas())
    contexto_b = _contexto(altas=_altas(ILARIA, OTRA), anclas={}, snapshot_id="snapshot:rc205-c")
    plan_b = _plan_con_arista(_sellar_obs([_propuesta(9, contexto_b, ILARIA, OTRA)],
                                          [ILARIA, OTRA], {}))
    salida: dict = {}
    listos = threading.Barrier(2)

    def correr(nombre, plan):
        listos.wait()
        salida[nombre] = _aplicar_real(plan, graph)

    hilos = [threading.Thread(target=correr, args=(n, p)) for n, p in (("a", plan_a), ("b", plan_b))]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    desenlaces = sorted(r.outcome for r in salida.values())
    assert desenlaces == ["ABORTED", "APPLIED"], (
        f"RC2-05B CARRERA: {[(r.outcome, r.codes) for r in salida.values()]}"
    )
    perdedor = next(r for r in salida.values() if r.outcome == "ABORTED")
    assert "EXEC_TARGET_ALREADY_EXISTS" in perdedor.codes, (
        f"RC2-05B CARRERA: el perdedor no dice «ya existe»: {perdedor.codes}"
    )
    assert _cuenta_entidad(graph, ILARIA) == 1
    ganador = "a" if salida["a"].outcome == "APPLIED" else "b"
    otra_del_perdedor = OTRA if ganador == "a" else CASA
    assert _cuenta_entidad(graph, otra_del_perdedor) == 0, (
        "RC2-05B CARRERA: el apply que perdio dejo escrita su otra alta"
    )
    assert _censo_real(graph) == {"entidades": 2, "aserciones": 1, "aristas": 1}
