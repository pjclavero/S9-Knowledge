# -*- coding: utf-8 -*-
"""P4 · CONTRA NEO4J REAL: lo que la carpeta decide es lo que el lector ve.

LA PREGUNTA
-----------
No «¿estampa el writer `player`?» -- eso lo mide el doble del driver -- sino:
lo que una fuente de `compartido/` escribe por el camino del producto, ¿lo ve
un jugador con acceso a ese juego cuando lo lee el visor con la politica de
verdad? ¿y lo de `reservado/`, `secretos/` o una sesion futura, NO?

    run_ingest / handler de la cola -> plan -> [revision -> sellado] -> writer
      -> Neo4j efimero -> Neo4jGraphProvider -> PolicyFilteredProvider
      -> VisibilityPolicy -> lo que ve cada lector

AQUI NO SE SIEMBRA NI UNA LINEA DE CYPHER. Todo nodo lo escribe el writer; el
unico Cypher de este fichero es de censo y de limpieza de SUS workspaces.

LOS LECTORES SON LOS DEL PRODUCTO
---------------------------------
`build_viewer_context` es el productor real de contextos: `viewer` (jugador),
`reviewer` y `admin`. El producto NO tiene un rol de narrador: la capa del
narrador la abre `can_view_secret`, que hoy solo lleva `admin`. El «lector
narrador» de este fichero es un `ViewerContext` con esa llave y sin bypass de
administrador, y se dice como tal. Con la politica actual esa llave abre a la
vez `narrator` y `secret` (regla 3 de `policies/engine.py`): separar ambos
niveles en lectura es un cambio de politica que este paquete no hace.

Cada workspace es PROPIO (`ws-p4-*`) y sus identificadores de entidad llevan
sufijo: dos workspaces de verdad no comparten `entity_id`, y el proveedor
declararia identidad ambigua si lo hicieran.

NUNCA PRODUCCION. Solo instancia efimera y local.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest

URI = os.environ.get("NEO4J_TEST_URI")
USER = os.environ.get("NEO4J_TEST_USER", "neo4j")
PASSWORD = os.environ.get("NEO4J_TEST_PASSWORD")

pytestmark = pytest.mark.skipif(
    not URI or not PASSWORD,
    reason="sin Neo4j efimero (define NEO4J_TEST_URI y NEO4J_TEST_PASSWORD)",
)

pytest.importorskip("jsonschema")
pytest.importorskip("neo4j")

ANFITRIONES_EFIMEROS = frozenset({"localhost", "127.0.0.1", "::1", "neo4j"})
PREFIJO = "ws-p4-"

RAIZ = Path(__file__).resolve().parents[2]
EJEMPLOS = RAIZ / "examples" / "ingesta-v3"
FUENTE = EJEMPLOS / "nota-cofradia-de-ambar.md"
AHORA = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
PARTIDA = "p4-campana"
OTRA_PARTIDA = "p4-otra"


def _exigir_efimera(uri: str) -> None:
    host = (urlparse(uri).hostname or "").strip().lower()
    if host not in ANFITRIONES_EFIMEROS:
        raise RuntimeError(
            f"NEO4J_TEST_URI apunta a {host!r}, que no es una base efimera."
        )


def _limpiar(drv) -> None:
    with drv.session() as s:
        s.run("MATCH (n) WHERE n.workspace STARTS WITH $p DETACH DELETE n",
              {"p": PREFIJO})


@pytest.fixture(scope="module")
def driver():
    from neo4j import GraphDatabase

    from knowledge_v3.writer import bootstrap_writer_schema

    _exigir_efimera(URI)
    drv = GraphDatabase.driver(URI, auth=(USER, PASSWORD))
    drv.verify_connectivity()
    _limpiar(drv)
    bootstrap_writer_schema(drv)
    yield drv
    _limpiar(drv)
    drv.close()


def _material(destino: Path, ws: str) -> dict:
    """Perfil y catalogo del ejemplo, con el workspace y los ids PROPIOS."""
    destino.mkdir(parents=True, exist_ok=True)
    salida = {}
    for clave, nombre in (("perfil", "perfil-operador.json"),
                          ("catalogo", "catalogo-workspace.json")):
        doc = json.loads((EJEMPLOS / nombre).read_text(encoding="utf-8"))
        doc["workspace"] = ws
        if str(doc.get("source_asset_id", "")).startswith("profile:"):
            doc["source_asset_id"] = f"profile:{ws}"
        for entidad in doc.get("entities") or []:
            entidad["entity_id"] = f"{entidad['entity_id']}-{ws}"
        ruta = destino / nombre
        ruta.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        salida[clave] = ruta
    return salida


def _por_la_cli(driver, tmp_path, ws, *, visibility=None, partida=None, sesion=None):
    """La ruta de operador entera: corrida en seco, altas aprobadas, APPLY."""
    from knowledge_v3.pipeline import entity_decisions, ingest_cli

    m = _material(tmp_path / ws, ws)

    def ingesta(**kw):
        return ingest_cli.run_ingest(
            FUENTE, profile_path=m["perfil"], catalog_path=m["catalogo"],
            driver=driver, workspace=ws, now=AHORA, ingested_at=AHORA,
            partida_id=partida, known_from_session=sesion, visibility=visibility,
            review_proposals_dir=tmp_path / ws / "propuestas", **kw,
        )

    primera = ingesta()
    ledger = entity_decisions.reconcile(
        resolutions=(primera["candidates"]["link_existing"]
                     + primera["candidates"]["create_entity"]),
        graph_entity_ids=[], workspace=ws, source_path=str(FUENTE),
        names_by_mention={}, catalog_by_entity={},
    )
    assert ledger.altas, "sin altas no hay entidades que escribir: el caso no mide nada"
    aprobado = entity_decisions.approve(
        ledger, [d.entity_id for d in ledger.altas], reviewer="p4", at=AHORA)
    informe = ingesta(
        approved_altas=entity_decisions.approved_snapshot_entities(aprobado),
        apply=True, operator_id="p4-operador",
        writer_env={"S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": ws},
    )
    assert informe["write"]["outcome"] == "APPLIED", informe["write"]
    assert informe["write"]["applied_operations"] > 0, informe["write"]


def _censo(driver, ws) -> list[dict]:
    """Lo que el writer dejo, leido del grafo. Una consulta, por identidad."""
    with driver.session() as s:
        return [r.data() for r in s.run(
            "MATCH (n) WHERE n.workspace = $ws AND (n:V3Entity OR n:V3Assertion) "
            "RETURN coalesce(n.entity_id, n.assertion_id) AS id, "
            "n.visibility AS visibility, n.visibility_source AS fuente, "
            "n.known_by AS known_by, n.scope AS scope, "
            "n.known_from_session AS sesion ORDER BY id",
            {"ws": ws})]


# ---------------------------------------------------------------------------
# Los lectores, por el productor de contextos del producto
# ---------------------------------------------------------------------------
def _jugador(ws, partida=None, tope=None):
    from app.authz.context import build_viewer_context
    return build_viewer_context(
        role="viewer", auth_enabled=True, default_workspace=ws,
        allowed_workspaces=[ws], active_partida=partida, max_visible_session=tope,
    )


def _revisor(ws):
    from app.authz.context import build_viewer_context
    return build_viewer_context(role="reviewer", auth_enabled=True,
                                default_workspace=ws, allowed_workspaces=[ws])


def _anonimo(ws):
    from app.authz.context import build_viewer_context
    return build_viewer_context(role="anonymous", auth_enabled=True,
                                default_workspace=ws, allowed_workspaces=[ws])


def _admin(ws):
    from app.authz.context import build_viewer_context
    return build_viewer_context(role="admin", auth_enabled=True,
                                default_workspace=ws, allowed_workspaces=[ws])


def _narrador(ws):
    """La llave de la capa del narrador (`can_view_secret`), SIN bypass."""
    from app.policies.models import ViewerContext
    return ViewerContext(
        role="viewer", allowed_workspaces=frozenset({ws}), can_view_secret=True,
        can_view_reference=True, can_view_lore=True, session_public=True,
    )


@pytest.fixture(scope="module")
def proveedor():
    from app.providers.neo4j_provider import Neo4jGraphProvider

    _exigir_efimera(URI)
    prov = Neo4jGraphProvider(URI, USER, PASSWORD)
    yield prov
    prov.close()


def _ve(proveedor, ws, ctx) -> dict:
    """Lo que ESE lector ve de ESE workspace: entidades y hechos."""
    from app.authz.filtered_provider import PolicyFilteredProvider

    filtrado = PolicyFilteredProvider(proveedor, ctx)
    entidades, _ = filtrado.list_entities(ws, limit=1000)
    hechos = filtrado.list_assertions(ws)
    return {"entidades": len(entidades), "hechos": len(hechos)}


def _todo(proveedor, ws) -> dict:
    visto = _ve(proveedor, ws, _admin(ws))
    assert visto["entidades"] > 0 and visto["hechos"] > 0, (
        f"ni el administrador ve nada en {ws}: el escenario no escribio nada ({visto})"
    )
    return visto


def _nada(visto: dict) -> bool:
    return visto == {"entidades": 0, "hechos": 0}


# ===========================================================================
# 1. CADA CARPETA, SU LECTOR
# ===========================================================================
def test_lo_de_compartido_lo_ve_el_jugador_del_juego(driver, proveedor, tmp_path):
    ws = PREFIJO + "compartido"
    _por_la_cli(driver, tmp_path, ws, visibility="player")
    censo = _censo(driver, ws)
    assert censo and all(f["visibility"] == "player" for f in censo), (
        f"P4 REAL COMPARTIDO: el grafo no tiene lo que la carpeta decidio: {censo}"
    )
    assert all(f["fuente"] == "explicit" and f["known_by"] == [] for f in censo), censo
    todo = _todo(proveedor, ws)
    assert _ve(proveedor, ws, _jugador(ws)) == todo, (
        "P4 REAL COMPARTIDO: un jugador con acceso al juego no ve lo de "
        "`compartido/`"
    )
    # La capa juego no se abre a quien no es nadie (LORE-ANONIMO-DENEGADO).
    assert _nada(_ve(proveedor, ws, _anonimo(ws)))


def test_lo_de_reservado_lo_ve_el_narrador_y_no_el_jugador(driver, proveedor, tmp_path):
    ws = PREFIJO + "reservado"
    _por_la_cli(driver, tmp_path, ws, visibility="narrator")
    assert all(f["visibility"] == "narrator" for f in _censo(driver, ws))
    todo = _todo(proveedor, ws)
    assert _nada(_ve(proveedor, ws, _jugador(ws))), (
        "P4 REAL RESERVADO: el jugador ve material del narrador"
    )
    assert _nada(_ve(proveedor, ws, _revisor(ws))), (
        "P4 REAL RESERVADO: el revisor ve material del narrador"
    )
    assert _ve(proveedor, ws, _narrador(ws)) == todo, (
        "P4 REAL RESERVADO: quien tiene la llave del narrador no lo ve"
    )


def test_lo_de_secretos_no_lo_ve_ningun_lector_salvo_administracion(
        driver, proveedor, tmp_path):
    ws = PREFIJO + "secretos"
    _por_la_cli(driver, tmp_path, ws, visibility="secret", partida=PARTIDA, sesion=0)
    censo = _censo(driver, ws)
    assert censo and all(f["visibility"] == "secret" and f["fuente"] == "explicit"
                         for f in censo), censo
    _todo(proveedor, ws)
    for nombre, ctx in (("jugador de la partida", _jugador(ws, PARTIDA, 99)),
                        ("revisor", _revisor(ws)), ("anonimo", _anonimo(ws))):
        assert _nada(_ve(proveedor, ws, ctx)), (
            f"P4 REAL SECRETOS: el {nombre} ve lo de `secretos/`"
        )


def test_sin_visibilidad_declarada_se_escribe_secret_y_no_lo_ve_el_jugador(
        driver, proveedor, tmp_path):
    ws = PREFIJO + "sin-declarar"
    _por_la_cli(driver, tmp_path, ws)
    censo = _censo(driver, ws)
    assert censo and all(f["visibility"] == "secret"
                         and f["fuente"] == "default_fail_closed" for f in censo), (
        f"P4 REAL DEFECTO: sin declaracion no se escribio `secret` por defecto: {censo}"
    )
    _todo(proveedor, ws)
    assert _nada(_ve(proveedor, ws, _jugador(ws)))


# ===========================================================================
# 2. LA SESION DE REVELACION Y EL TOPE DEL JUGADOR
# ===========================================================================
def test_la_partida_respeta_el_tope_de_sesion_del_jugador(driver, proveedor, tmp_path):
    ws = PREFIJO + "partida"
    _por_la_cli(driver, tmp_path, ws, visibility="player", partida=PARTIDA, sesion=3)
    censo = _censo(driver, ws)
    assert censo and all(f["sesion"] == 3 and f["scope"] == "partida" for f in censo), (
        f"P4 REAL SESION: el grafo no lleva la sesion declarada: {censo}"
    )
    todo = _todo(proveedor, ws)
    assert _nada(_ve(proveedor, ws, _jugador(ws, PARTIDA, 2))), (
        "P4 REAL SESION: un jugador en la sesion 2 ve lo que se revela en la 3"
    )
    assert _ve(proveedor, ws, _jugador(ws, PARTIDA, 3)) == todo, (
        "P4 REAL SESION: un jugador en la sesion 3 no ve lo revelado en la 3"
    )
    assert _nada(_ve(proveedor, ws, _jugador(ws, OTRA_PARTIDA, 99))), (
        "P4 REAL AMBITO: un jugador de OTRA partida ve material de esta"
    )
    assert _nada(_ve(proveedor, ws, _jugador(ws))), (
        "P4 REAL AMBITO: un jugador sin partida activa ve material de partida"
    )


# ===========================================================================
# 3. NEGATIVO: NADA VISIBLE FUERA DE SU AMBITO
# ===========================================================================
def test_lo_de_un_juego_no_lo_ve_el_jugador_de_otro(driver, proveedor, tmp_path):
    ws = PREFIJO + "juego-a"
    otro = PREFIJO + "juego-b"
    _por_la_cli(driver, tmp_path, ws, visibility="player")
    _todo(proveedor, ws)
    assert _nada(_ve(proveedor, ws, _jugador(otro))), (
        "P4 REAL AMBITO: un jugador de otro juego ve el material de `compartido/`"
    )


# ===========================================================================
# 4. EL CAMINO DE LA WEB: cola -> propuestas -> revision -> sellado -> APPLY
# ===========================================================================
@pytest.fixture
def web(monkeypatch, tmp_path):
    """El entorno de un despliegue: credencial en fichero privado y escritura
    declarada para el workspace de cada caso."""
    from app.config import get_settings

    fichero = tmp_path / "neo4j-password"
    fichero.write_text(PASSWORD, encoding="utf-8")
    fichero.chmod(0o600)
    monkeypatch.setenv("S9K_NEO4J_URI", URI)
    monkeypatch.setenv("S9K_NEO4J_USER", USER)
    monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(fichero))
    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _por_la_web(web, tmp_path, ws, *, visibility, partida=None, sesion=None) -> str:
    """Lo que hace el producto tras el formulario: el MISMO payload que el
    panel encola, el handler real, una aprobacion, el sellado y el APPLY."""
    from app.config import get_settings
    from app.services.v3_apply import ReviewApplyService
    from jobs.handlers.ingest_v3 import handle_ingest_v3

    from test_panel_apply_desde_la_ui import _aplicable, _decidir, _propuestas

    web.setenv("S9K_WRITER_WORKSPACE", ws)
    get_settings.cache_clear()
    m = _material(tmp_path / ws, ws)
    payload = {
        "source_path": str(FUENTE),
        "profile_path": str(m["perfil"]),
        "catalog_path": str(m["catalogo"]),
        "workspace": ws,
        "partida_id": partida,
        "visibility": visibility,
    }
    if sesion is not None:
        payload["known_from_session"] = sesion
    job_id = "job-p4-" + uuid.uuid4().hex[:10]
    handle_ingest_v3(payload, job_id=job_id)
    propuestas = _propuestas(Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"]))
    elegida = _aplicable(propuestas, job_id)
    assert elegida is not None, "ninguna propuesta aplicable: el caso no mide nada"
    _decidir(elegida, "APPROVE")
    servicio = ReviewApplyService()
    servicio.sellar(workspace=ws, job_id=job_id)
    servicio.aplicar(workspace=ws, job_id=job_id, operator_id="panel:p4")
    return job_id


def test_por_la_web_lo_de_compartido_llega_al_jugador(driver, proveedor, web, tmp_path):
    ws = PREFIJO + "web"
    _por_la_web(web, tmp_path, ws, visibility="player")
    censo = _censo(driver, ws)
    assert censo and all(f["visibility"] == "player" for f in censo), (
        f"P4 REAL WEB: el sellado de la revision perdio la visibilidad: {censo}"
    )
    visto = _ve(proveedor, ws, _jugador(ws))
    assert visto["hechos"] > 0, (
        "P4 REAL WEB: lo aprobado en la revision de una fuente de `compartido/` "
        f"no lo ve el jugador ({visto})"
    )


def test_por_la_web_lo_de_una_partida_se_aplica_y_respeta_el_tope(
        driver, proveedor, web, tmp_path):
    """Antes abortaba entero (`EXEC_REVELACION_NO_DECLARADA`): el sellado no
    llevaba la sesion aunque la corrida la hubiese declarado."""
    ws = PREFIJO + "web-partida"
    _por_la_web(web, tmp_path, ws, visibility="player", partida=PARTIDA, sesion=3)
    censo = _censo(driver, ws)
    assert censo and all(f["sesion"] == 3 and f["visibility"] == "player"
                         for f in censo), (
        f"P4 REAL WEB: el plan sellado no llevo la sesion o la visibilidad: {censo}"
    )
    assert _ve(proveedor, ws, _jugador(ws, PARTIDA, 2))["hechos"] == 0, (
        "P4 REAL WEB: un jugador en la sesion 2 ve lo que se revela en la 3"
    )
    assert _ve(proveedor, ws, _jugador(ws, PARTIDA, 3))["hechos"] > 0, (
        "P4 REAL WEB: un jugador en la sesion 3 no ve lo aprobado para la 3"
    )
