# -*- coding: utf-8 -*-
"""P4 -- la visibilidad de la carpeta llega, sin perderse, hasta lo que se escribe.

EL DEFECTO
----------
El catalogo de la boveda calcula la visibilidad inicial de cada fuente por su
carpeta (docs/89 §3: `compartido/` -> `player`, `reservado/` -> `narrator`,
`secretos/` -> `secret`...). El alta la ponia en el payload del trabajo y ahi
se quedaba: `run_ingest` no tenia ese parametro y el executor llamaba a
`cypher.create_*` sin `visibility`. Todo acababa `secret` con
`visibility_source=default_fail_closed`, y los jugadores no veian nada.

Y la sesion de revelacion (A20/H-07): el formulario no la pedia, el handler no
la pasaba, y TODO lo de `partidas/` terminaba `PARTIDA_SIN_SESION_DECLARADA`.
Por la ruta de revision, ademas, el plan sellado no la llevaba nunca: aunque
la corrida la hubiese declarado, el apply abortaba con
`EXEC_REVELACION_NO_DECLARADA` (H10 de RC2-05).

LA CADENA QUE SE MIDE AQUI, SIN GRAFO
-------------------------------------
    payload del trabajo -> handler -> run_ingest -> PipelineConfig -> engine.run
      -> PlanContext -> planner (payload de CADA operacion)
      -> sobre de propuestas (plan_context) -> sellado de la revision
      -> writer (`nivel_inicial` -> `visibility.stamp`) -> Cypher

Contra un doble del driver: lo que se mira es lo que el writer ENTREGA al
driver, no lo que el grafo devuelve. La lectura por la politica de verdad, sobre
Neo4j real, vive en `viewer/tests/test_p4_visibilidad_writer_a_visor_neo4j.py`.

Cada afirmacion que falla lo hace con un PREFIJO fijo `P4 <CAUSA>:`. El
calibrador `scripts/calibracion/mutaciones_p4_visibilidad.py` exige que cada
mutante muera por el suyo.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3 import review_plan  # noqa: E402
from knowledge_v3.engine.errors import EnginePlanError  # noqa: E402
from knowledge_v3.pipeline import ingest_cli  # noqa: E402
from knowledge_v3.pipeline.errors import PipelineError  # noqa: E402
from knowledge_v3.writer import codes  # noqa: E402
from knowledge_v3.writer.visibility import (  # noqa: E402
    NIVELES_INICIALES,
    SOURCE_DEFAULT,
    SOURCE_EXPLICIT,
)
from knowledge_v3.writer.writer import OUTCOME_ABORTED, OUTCOME_APPLIED  # noqa: E402

import test_knowledge_v3_writer as W  # noqa: E402
import test_rc2_05_relaciones_primera_ingesta as R  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
FUENTE = EJEMPLOS / "nota-cofradia-de-ambar.md"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"
AHORA = "2026-09-05T10:00:00Z"
PARTIDA = "p4-campana"


# ---------------------------------------------------------------------------
# Utillaje
# ---------------------------------------------------------------------------
def _con(op: dict, **payload) -> dict:
    nueva = copy.deepcopy(op)
    nueva["payload"].update(payload)
    return nueva


#: Como EMPIEZAN las consultas que escriben conocimiento: entidad o afirmacion
#: (`CREATE (n:...`) y arista (`MATCH (a:...` ... `CREATE (a)-[r:...`).
_CONSULTAS_DE_CONOCIMIENTO = ("CREATE (n:Entity", "CREATE (n:V3Assertion", "MATCH (a:V3Entity")


def _escrituras(driver) -> list[dict]:
    """Las propiedades de cada nodo o arista de CONOCIMIENTO que el writer entrego.

    Entidades y afirmaciones (`CREATE (n:...`) y aristas (`CREATE (a)-[r:...`).
    Las marcas de idempotencia y la procedencia no son conocimiento y no entran.
    """
    return [
        params["props"]
        for consulta, params in driver.writes
        if consulta.startswith(_CONSULTAS_DE_CONOCIMIENTO) and "props" in params
    ]


def _aplicar(operaciones: list, driver=None, nodes=None):
    driver = driver or W.FakeDriver(nodes=nodes)
    plan = W.make_plan(operations=operaciones)
    resultado = W.make_writer(driver).write(plan, W.apply_request(plan))
    return resultado, driver


# ===========================================================================
# 1. EL WRITER ESTAMPA LO QUE EL PLAN DECLARA, POR EL CAMINO QUE YA EXISTIA
# ===========================================================================
@pytest.mark.parametrize("nivel", sorted(NIVELES_INICIALES))
def test_el_writer_estampa_la_visibilidad_que_declara_la_operacion(nivel):
    """Entidad, afirmacion y arista: las tres nacen con el nivel declarado."""
    ops = [
        _con(W.op_create_entity("op:0001", "decision:0001", "entity:p4-nueva"),
             visibility=nivel),
        _con(W.op_create_assertion("op:0002", "decision:0001", "assertion:p4",
                                   "entity:daiki", "entity:casa-del-ciervo"),
             visibility=nivel),
        _con(W.op_link("op:0003", "decision:0001", "entity:daiki",
                       "entity:casa-del-ciervo"),
             visibility=nivel),
    ]
    resultado, driver = _aplicar(ops, nodes=W.entity_state("entity:daiki"))
    assert resultado.outcome == OUTCOME_APPLIED, (
        f"P4 WRITER PIERDE: el plan no se aplico ({resultado.outcome}, "
        f"{resultado.codes})"
    )
    escritas = _escrituras(driver)
    assert len(escritas) == 3, f"P4 WRITER PIERDE: se esperaban 3 CREATE, hay {len(escritas)}"
    for props in escritas:
        assert props["visibility"] == nivel, (
            f"P4 WRITER PIERDE: el plan declaro {nivel!r} y el writer escribio "
            f"{props['visibility']!r}"
        )
        assert props["visibility_source"] == SOURCE_EXPLICIT, (
            f"P4 WRITER PIERDE: una visibilidad declarada se escribio como "
            f"{props['visibility_source']!r}"
        )
        assert props["known_by"] == [], (
            "P4 CONOCIMIENTO: la visibilidad de la carpeta ha concedido "
            f"conocimiento a {props['known_by']!r}"
        )


def test_sin_visibilidad_declarada_el_writer_escribe_secret_como_siempre():
    """Fail-closed: lo que no declara su visibilidad no se publica."""
    ops = [W.op_create_entity("op:0001", "decision:0001", "entity:p4-nueva")]
    resultado, driver = _aplicar(ops)
    assert resultado.outcome == OUTCOME_APPLIED, resultado.codes
    (props,) = _escrituras(driver)
    assert props["visibility"] == "secret", (
        f"P4 DEFECTO: sin visibilidad declarada se escribio {props['visibility']!r}"
    )
    assert props["visibility_source"] == SOURCE_DEFAULT, (
        f"P4 DEFECTO: el defecto no se declara como defecto ({props['visibility_source']!r})"
    )


@pytest.mark.parametrize("valor", ["deny", "publico", "", "PLAYER", 1, ["player"],
                                   {"visibility": "player", "known_by": ["pc:ana"]}])
def test_una_visibilidad_que_el_writer_no_admite_aborta_sin_escribir(valor):
    """Ni se degrada en silencio ni se cuela: el plan aborta entero."""
    ops = [_con(W.op_create_entity("op:0001", "decision:0001", "entity:p4-nueva"),
                visibility=valor)]
    resultado, driver = _aplicar(ops)
    assert resultado.outcome == OUTCOME_ABORTED, (
        f"P4 ASCENSO: el writer acepto la visibilidad {valor!r} ({resultado.outcome})"
    )
    assert codes.EXEC_UNSUPPORTED_PAYLOAD in resultado.codes, (
        f"P4 ASCENSO: {valor!r} no se rechazo como payload no admitido ({resultado.codes})"
    )
    assert not _escrituras(driver), "P4 ASCENSO: se escribio algo con una visibilidad invalida"


def test_el_payload_no_puede_colar_conocimiento_por_su_cuenta():
    """La visibilidad viaja como NIVEL; `known_by` no tiene canal en el plan."""
    ops = [_con(W.op_create_entity("op:0001", "decision:0001", "entity:p4-nueva"),
                visibility="player", known_by=["pc:ana"])]
    resultado, driver = _aplicar(ops)
    assert resultado.outcome == OUTCOME_ABORTED, (
        "P4 CONOCIMIENTO: un payload con `known_by` se aplico"
    )
    assert not _escrituras(driver)


def test_la_simulacion_rechaza_lo_mismo_que_el_apply():
    """El dry-run comparte validacion: no presenta como ejecutable lo invalido."""
    ops = [_con(W.op_create_entity("op:0001", "decision:0001", "entity:p4-nueva"),
                visibility="publico")]
    plan = W.make_plan(operations=ops)
    resultado = W.make_writer(W.ExplodingDriver()).write(plan, W.dry_request())
    assert codes.EXEC_UNSUPPORTED_PAYLOAD in resultado.codes, (
        f"P4 ASCENSO: la simulacion dio por buena una visibilidad invalida "
        f"({resultado.outcome}, {resultado.codes})"
    )


# ===========================================================================
# 2. EL MOTOR LA PONE EN CADA OPERACION, Y SOLO SI SE DECLARO
# ===========================================================================
def _ingesta(**kw):
    return ingest_cli.run_ingest(
        FUENTE, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA, **kw
    )


@pytest.fixture
def sin_declarar():
    # Por caso, no por modulo: asi corre DESPUES de que `conftest.py` aisle el
    # almacen de propuestas y el de decisiones de este caso.
    return _ingesta()


def test_sin_declarar_el_plan_es_el_de_siempre(sin_declarar):
    """Lo ya ingerido sin carpeta no cambia de plan: ni una clave nueva."""
    ops = sin_declarar["plan"]["mutation_operations"]
    assert ops, "el corpus de ejemplo ya no produce operaciones: esto no mide nada"
    con_clave = [o["operation_id"] for o in ops if "visibility" in o["payload"]]
    assert not con_clave, (
        f"P4 PLAN MOVIDO: sin visibilidad declarada el plan lleva la clave en {con_clave}"
    )


@pytest.mark.parametrize("nivel", ["player", "narrator", "secret", "reference"])
def test_la_visibilidad_declarada_llega_a_cada_operacion_del_plan(sin_declarar, nivel):
    informe = _ingesta(visibility=nivel)
    ops = informe["plan"]["mutation_operations"]
    assert ops
    perdidas = [o["operation_id"] for o in ops if o["payload"].get("visibility") != nivel]
    assert not perdidas, (
        f"P4 PLAN SIN VISIBILIDAD: {perdidas} no llevan la visibilidad {nivel!r} "
        "que declaro la corrida"
    )
    # LA IDENTIDAD NO SE MUEVE: mismas afirmaciones y mismas entidades. Lo que
    # cambia es la declaracion (y con ella la firma), no lo que se afirma.
    def identidades(plan):
        return sorted(
            (o["operation_type"], o.get("assertion_id"), o.get("target_entity_id"))
            for o in plan["mutation_operations"]
        )
    assert identidades(informe["plan"]) == identidades(sin_declarar["plan"]), (
        "P4 IDENTIDAD: declarar la visibilidad ha cambiado la identidad de lo escrito"
    )


def test_partida_lleva_sesion_y_visibilidad_en_cada_operacion():
    informe = _ingesta(partida_id=PARTIDA, known_from_session=4, visibility="narrator")
    ops = informe["plan"]["mutation_operations"]
    assert ops
    for o in ops:
        assert o["payload"].get("known_from_session") == 4, (
            f"P4 SESION IGNORADA: {o['operation_id']} lleva "
            f"{o['payload'].get('known_from_session')!r}"
        )
        assert o["payload"].get("visibility") == "narrator", (
            f"P4 PLAN SIN VISIBILIDAD: {o['operation_id']} en partida"
        )


@pytest.mark.parametrize("valor", ["deny", "publico", "Player"])
def test_una_visibilidad_desconocida_no_llega_al_motor(valor):
    # Por conducta, no por redaccion (carril 5): falla en la etapa de AMBITO,
    # antes de extraer, y no produce informe.
    with pytest.raises(PipelineError) as exc:
        _ingesta(visibility=valor)
    assert exc.value.stage == "scope", exc.value.stage


def test_el_contexto_del_plan_rechaza_una_visibilidad_fuera_del_vocabulario():
    from knowledge_v3.engine.planner import PlanContext

    # Sin `deny` el mismo contexto se construye: el rechazo es por la visibilidad.
    PlanContext(
        workspace="ws-cofradia", source_asset_id="x", source_hash={},
        collection_id="c", game_profile="generic",
        ontology_version="core-1.4.0", snapshot=None, now=AHORA,
        visibility="narrator",
    )
    with pytest.raises(EnginePlanError):
        PlanContext(
            workspace="ws-cofradia", source_asset_id="x", source_hash={},
            collection_id="c", game_profile="generic",
            ontology_version="core-1.4.0", snapshot=None, now=AHORA,
            visibility="deny",
        )


# ===========================================================================
# 3. EL SOBRE DE PROPUESTAS LA CONSERVA, Y EL SELLADO LA PONE EN EL PLAN
# ===========================================================================
def test_el_sobre_de_la_corrida_publica_lo_declarado(tmp_path):
    """Sin esto el plan revisado no tiene de donde sacarlo: se perdia aqui."""
    directorio = tmp_path / "propuestas"
    _ingesta(partida_id=PARTIDA, known_from_session=6, visibility="player",
             review_proposals_dir=directorio, job_id="job-p4-sobre")
    paquetes = sorted(directorio.glob("*.json"))
    assert paquetes, "la corrida no exporto ningun paquete de revision"
    contexto = json.loads(paquetes[0].read_text(encoding="utf-8"))[review_plan.PLAN_CONTEXT_KEY]
    assert contexto.get(review_plan.VISIBILIDAD_KEY) == "player", (
        f"P4 SOBRE PIERDE: el sobre no publica la visibilidad ({sorted(contexto)})"
    )
    assert contexto.get(review_plan.SESION_KEY) == 6, (
        f"P4 SOBRE PIERDE: el sobre no publica la sesion ({sorted(contexto)})"
    )


def test_sin_declarar_el_sobre_no_gana_claves(tmp_path):
    directorio = tmp_path / "propuestas"
    _ingesta(review_proposals_dir=directorio, job_id="job-p4-sobre-vacio")
    (paquete,) = sorted(directorio.glob("*.json"))
    contexto = json.loads(paquete.read_text(encoding="utf-8"))[review_plan.PLAN_CONTEXT_KEY]
    assert review_plan.VISIBILIDAD_KEY not in contexto, "P4 PLAN MOVIDO: clave inventada"
    assert review_plan.SESION_KEY not in contexto, "P4 PLAN MOVIDO: clave inventada"


def _sellado(**extra):
    contexto = R._contexto(altas=R._altas(R.ILARIA, R.CASA), anclas={}, **extra)
    return R._sellar([R._propuesta(1, contexto, R.ILARIA, R.CASA)], [R.ILARIA, R.CASA])


def test_el_plan_sellado_lleva_la_visibilidad_en_cada_operacion():
    plan = _sellado(**{review_plan.VISIBILIDAD_KEY: "player"}).plan_doc
    tipos = {o["operation_type"] for o in plan["mutation_operations"]}
    assert {"CREATE_ENTITY", "CREATE_ASSERTION", "PROJECT_RELATION"} <= tipos, tipos
    perdidas = [o["operation_id"] for o in plan["mutation_operations"]
                if o["payload"].get("visibility") != "player"]
    assert not perdidas, f"P4 SELLADO PIERDE: {perdidas} sin la visibilidad de la corrida"


def test_sin_declarar_el_plan_sellado_es_el_de_siempre():
    plan = _sellado().plan_doc
    assert all("visibility" not in o["payload"] for o in plan["mutation_operations"]), (
        "P4 PLAN MOVIDO: el sellado inventa una visibilidad"
    )
    assert plan["plan_hash"] == R._plan_dos_altas().plan_doc["plan_hash"], (
        "P4 PLAN MOVIDO: sin declaracion el plan sellado ya no es el de antes"
    )


def test_el_sellado_aplicado_escribe_la_visibilidad_de_la_carpeta():
    plan = _sellado(**{review_plan.VISIBILIDAD_KEY: "player"}).plan_doc
    driver = R.GrafoVivo()
    resultado = R._aplicar(plan, driver)
    assert resultado.outcome == OUTCOME_APPLIED, resultado.codes
    escritas = _escrituras(driver)
    assert escritas
    malas = [p.get("visibility") for p in escritas if p.get("visibility") != "player"]
    assert not malas, f"P4 SELLADO PIERDE: el apply del plan revisado escribio {malas}"


def test_el_sellado_de_partida_lleva_la_sesion_y_ya_se_aplica():
    """Cierra el LIMITE H10 de RC2-05 cuando la corrida SI declaro la sesion."""
    build = _sellado(partida_id=PARTIDA, **{review_plan.SESION_KEY: 3,
                                            review_plan.VISIBILIDAD_KEY: "narrator"})
    plan = build.plan_doc
    sin_sesion = [o["operation_id"] for o in plan["mutation_operations"]
                  if o["payload"].get("known_from_session") != 3]
    assert not sin_sesion, f"P4 SELLADO SIN SESION: {sin_sesion}"
    driver = R.GrafoVivo()
    resultado = R._aplicar(plan, driver)
    assert resultado.outcome == OUTCOME_APPLIED, (
        f"P4 SELLADO SIN SESION: el plan de partida no se aplica ({resultado.codes})"
    )
    for props in _escrituras(driver):
        assert props["known_from_session"] == 3, f"P4 SELLADO SIN SESION: {props}"
        assert props["visibility"] == "narrator", f"P4 SELLADO PIERDE: {props}"
        assert props["scope"] == "partida" and props["partida_id"] == PARTIDA


def test_en_capa_juego_el_sellado_no_estampa_sesion():
    plan = _sellado(**{review_plan.SESION_KEY: 3}).plan_doc
    assert all("known_from_session" not in o["payload"]
               for o in plan["mutation_operations"]), (
        "P4 SESION SIN PARTIDA: el sellado estampa sesion en capa juego"
    )


# ===========================================================================
# 4. EL HANDLER DE LA COLA: lo que llega del alta, tal cual y validado
# ===========================================================================
class _Cerrable:
    def close(self):
        return None


@pytest.fixture
def handler(monkeypatch):
    """El handler REAL con el nucleo y la conexion sustituidos por espias."""
    from jobs.handlers import ingest_v3

    llamadas: list[dict] = []
    abiertas: list = []

    def espia(path, **kw):
        llamadas.append(kw)
        return {"totals": {}, "run": {}, "cola_de_revision": None}

    def conexion():
        abiertas.append(True)
        return _Cerrable()

    monkeypatch.setattr(ingest_v3, "run_ingest", espia)
    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", conexion)
    return ingest_v3, llamadas, abiertas


def _payload(**extra):
    base = {
        "source_path": str(FUENTE),
        "profile_path": str(PERFIL),
        "catalog_path": str(CATALOGO),
        "workspace": "ws-cofradia",
        "partida_id": None,
    }
    base.update(extra)
    return base


@pytest.mark.parametrize("nivel", ["player", "narrator", "secret", "reference"])
def test_el_handler_pasa_la_visibilidad_de_la_carpeta_al_nucleo(handler, nivel):
    mod, llamadas, _ = handler
    mod.handle_ingest_v3(_payload(visibility=nivel), job_id="job-p4")
    assert llamadas and llamadas[0].get("visibility") == nivel, (
        f"P4 HANDLER PIERDE: el nucleo recibio {llamadas[0].get('visibility')!r} "
        f"y la carpeta dijo {nivel!r}"
    )


@pytest.mark.parametrize("valor", [None, "", "publico", "deny", "PLAYER", 3, ["player"]])
def test_el_handler_trata_lo_desconocido_como_no_declarado(handler, valor):
    """Fail-closed: lo raro nunca se convierte en algo mas visible que `secret`."""
    mod, llamadas, _ = handler
    mod.handle_ingest_v3(_payload(visibility=valor), job_id="job-p4")
    assert llamadas[0].get("visibility") is None, (
        f"P4 ASCENSO: {valor!r} llego al nucleo como {llamadas[0].get('visibility')!r}"
    )


def test_el_handler_pasa_la_sesion_declarada(handler):
    mod, llamadas, _ = handler
    mod.handle_ingest_v3(
        _payload(partida_id=PARTIDA, visibility="player", known_from_session=4),
        job_id="job-p4",
    )
    assert llamadas[0].get("known_from_session") == 4, (
        f"P4 SESION IGNORADA: el nucleo recibio "
        f"{llamadas[0].get('known_from_session')!r} y la persona declaro 4"
    )
    assert llamadas[0].get("partida_id") == PARTIDA


def _error_del_handler(mod, payload):
    """El `IngestV3Error` que levanta el handler, o `None` si no levanta.

    No se usa `pytest.raises`: su rojo («DID NOT RAISE») no dice la causa, y el
    calibrador exige que cada mutante muera por la suya.
    """
    try:
        mod.handle_ingest_v3(payload, job_id="job-p4")
    except mod.IngestV3Error as exc:
        return exc
    return None


def test_partida_sin_sesion_la_rechaza_el_motor_con_su_codigo(monkeypatch):
    """Con el NUCLEO REAL: la ausencia la detecta el motor, y se traduce.

    No se adelanta en el handler a proposito: que este rojo lo de el motor es
    lo que demuestra que la partida llega hasta el (si no llegara, la ingesta
    terminaria «bien» en capa juego). Ver `_sesion_de_revelacion`.
    """
    from jobs.handlers import ingest_v3

    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", lambda: _Cerrable())
    error = _error_del_handler(ingest_v3, _payload(partida_id=PARTIDA, visibility="player"))
    assert error is not None and error.code == "PARTIDA_SIN_SESION_DECLARADA", (
        f"P4 SIN SESION: material de partida sin sesion no fallo con su causa "
        f"({getattr(error, 'code', 'sin error')})"
    )
    assert error.retryable is False, "P4 SIN SESION: se reintentaria algo que no cambia"


@pytest.mark.parametrize("valor", [-1, True, "3", 2.0, "tres"])
def test_una_sesion_invalida_se_rechaza_con_su_codigo(handler, valor):
    mod, llamadas, _ = handler
    error = _error_del_handler(mod, _payload(partida_id=PARTIDA, known_from_session=valor))
    assert error is not None and error.code == "SESION_DE_REVELACION_INVALIDA", (
        f"P4 SIN SESION: {valor!r} dio {getattr(error, 'code', 'sin error')}"
    )
    assert not llamadas


def test_el_codigo_nuevo_es_permanente_y_el_panel_lo_sabe_pintar():
    from jobs.handlers import ingest_v3

    assert "SESION_DE_REVELACION_INVALIDA" in ingest_v3.CODIGOS
    assert "SESION_DE_REVELACION_INVALIDA" in ingest_v3.PERMANENTES
