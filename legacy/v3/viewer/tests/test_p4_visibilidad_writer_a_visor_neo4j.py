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
`reviewer` y `admin`. Desde R-1/R-2 la capa del narrador tiene llave propia,
`can_view_narrator`, independiente de `can_view_secret`. Esas dos llaves valen
en todo el workspace, incluida la capa de juego, y hoy solo las tiene la
administracion. El «lector con la llave global del narrador» de este fichero
es un `ViewerContext` con esa llave y sin bypass de administrador, y se dice
como tal. Quien narra una partida (rol de la concesion) es otro lector, del
productor real: abre `narrator` y `secret` SOLO en material de su partida
(`can_view_in_partida`), nunca en la capa de juego, donde `secret` es la
cuarentena de lo no clasificado. El recorrido del rol por la concesion y por
HTTP vive en `test_r2_narrador_neo4j_real.py`.

Cada workspace es PROPIO (`ws-p4-*`) y sus identificadores de entidad llevan
sufijo: dos workspaces de verdad no comparten `entity_id`, y el proveedor
declararia identidad ambigua si lo hicieran.

NUNCA PRODUCCION. Solo instancia efimera y local.
"""
from __future__ import annotations

import json
import os
import uuid
import warnings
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


def _aristas(driver, ws) -> list[dict]:
    """Las aristas entidad -> entidad que escribio el writer, con su visibilidad."""
    with driver.session() as s:
        return [r.data() for r in s.run(
            "MATCH (a:V3Entity {workspace:$ws})-[r]->(b:V3Entity {workspace:$ws}) "
            "RETURN type(r) AS tipo, r.visibility AS visibility, "
            "r.visibility_source AS fuente ORDER BY tipo",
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


def _llave_global_del_narrador(ws):
    """La llave GLOBAL de la capa del narrador (`can_view_narrator`, R-1), SIN
    bypass. Hoy solo la tiene la administracion; no es el rol de narrador de
    una partida (ver `_narrador_de_partida`)."""
    from app.policies.models import ViewerContext
    return ViewerContext(
        role="viewer", allowed_workspaces=frozenset({ws}), can_view_narrator=True,
        can_view_reference=True, can_view_lore=True, session_public=True,
    )


def _narrador_de_partida(ws, partida):
    """Quien narra `partida`, por el productor real (R-2): rol de la concesion
    de la partida activa, atado a su juego."""
    from app.authz.context import build_viewer_context
    return build_viewer_context(
        role="viewer", auth_enabled=True, default_workspace=ws,
        allowed_workspaces=[ws], active_partida=partida, max_visible_session=0,
        rol_en_partida="narrador", workspace_del_rol=ws,
    )


@pytest.fixture(scope="module")
def proveedor():
    from app.providers.neo4j_provider import Neo4jGraphProvider

    _exigir_efimera(URI)
    prov = Neo4jGraphProvider(URI, USER, PASSWORD)
    yield prov
    prov.close()


def _ve(proveedor, ws, ctx) -> dict:
    """Lo que ESE lector ve de ESE workspace: entidades, hechos y aristas."""
    from app.authz.filtered_provider import PolicyFilteredProvider

    filtrado = PolicyFilteredProvider(proveedor, ctx)
    entidades, _ = filtrado.list_entities(ws, limit=1000)
    hechos = filtrado.list_assertions(ws)
    _nodos, aristas = filtrado.graph(ws, limit=1000)
    return {"entidades": len(entidades), "hechos": len(hechos), "aristas": len(aristas)}


def _todo(proveedor, ws, *, con_aristas=False) -> dict:
    visto = _ve(proveedor, ws, _admin(ws))
    assert visto["entidades"] > 0 and visto["hechos"] > 0, (
        f"ni el administrador ve nada en {ws}: el escenario no escribio nada ({visto})"
    )
    if con_aristas:
        assert visto["aristas"] > 0, (
            f"el apply no dejo ni una arista en {ws}: la visibilidad de las "
            f"aristas no se esta midiendo ({visto})"
        )
    return visto


def _nada(visto: dict) -> bool:
    return visto == {"entidades": 0, "hechos": 0, "aristas": 0}


# ===========================================================================
# 1. CADA CARPETA, SU LECTOR (aristas incluidas)
# ===========================================================================
def test_lo_de_compartido_lo_ve_el_jugador_del_juego(driver, proveedor, tmp_path):
    ws = PREFIJO + "compartido"
    _por_la_cli(driver, tmp_path, ws, visibility="player")
    censo = _censo(driver, ws)
    assert censo and all(f["visibility"] == "player" for f in censo), (
        f"P4 REAL COMPARTIDO: el grafo no tiene lo que la carpeta decidio: {censo}"
    )
    assert all(f["fuente"] == "explicit" and f["known_by"] == [] for f in censo), censo
    todo = _todo(proveedor, ws, con_aristas=True)
    aristas = _aristas(driver, ws)
    assert aristas and all(a["visibility"] == "player" for a in aristas), (
        f"P4 REAL ARISTAS: las aristas no llevan la visibilidad de la carpeta: {aristas}"
    )
    assert _ve(proveedor, ws, _jugador(ws)) == todo, (
        "P4 REAL COMPARTIDO: un jugador con acceso al juego no ve lo de "
        "`compartido/` (entidades, hechos o aristas)"
    )
    # La capa juego no se abre a quien no es nadie (LORE-ANONIMO-DENEGADO).
    assert _nada(_ve(proveedor, ws, _anonimo(ws)))


def test_lo_de_reservado_del_juego_lo_ve_la_llave_global_y_no_el_jugador_ni_el_narrador_de_una_partida(
        driver, proveedor, tmp_path):
    ws = PREFIJO + "reservado"
    _por_la_cli(driver, tmp_path, ws, visibility="narrator")
    assert all(f["visibility"] == "narrator" for f in _censo(driver, ws))
    todo = _todo(proveedor, ws, con_aristas=True)
    assert all(a["visibility"] == "narrator" for a in _aristas(driver, ws)), (
        f"P4 REAL ARISTAS: {_aristas(driver, ws)}"
    )
    assert _nada(_ve(proveedor, ws, _jugador(ws))), (
        "P4 REAL RESERVADO: el jugador ve material del narrador (o sus aristas)"
    )
    assert _nada(_ve(proveedor, ws, _revisor(ws))), (
        "P4 REAL RESERVADO: el revisor ve material del narrador"
    )
    assert _ve(proveedor, ws, _llave_global_del_narrador(ws)) == todo, (
        "P4 REAL RESERVADO: quien tiene la llave global del narrador no lo ve"
    )
    # R-2: el `reservado/` del JUEGO es capa de juego. El rol de narrador de una
    # partida no la abre (depende de una concesion de juego, pendiente).
    assert _nada(_ve(proveedor, ws, _narrador_de_partida(ws, PARTIDA))), (
        "P4 REAL RESERVADO: el narrador de una partida ve el material del "
        "narrador de la capa de juego"
    )


def test_lo_de_referencia_lo_ve_quien_tiene_la_llave_de_referencia(
        driver, proveedor, tmp_path):
    ws = PREFIJO + "referencia"
    _por_la_cli(driver, tmp_path, ws, visibility="reference")
    assert all(f["visibility"] == "reference" for f in _censo(driver, ws))
    todo = _todo(proveedor, ws)
    assert _ve(proveedor, ws, _jugador(ws)) == todo, (
        "P4 REAL REFERENCIA: el jugador (que tiene la llave de referencia) no ve "
        "lo de `referencia/`"
    )
    from app.policies.models import ViewerContext
    sin_llave = ViewerContext(role="viewer", allowed_workspaces=frozenset({ws}),
                              can_view_lore=True, can_view_reference=False)
    assert _nada(_ve(proveedor, ws, sin_llave)), (
        "P4 REAL REFERENCIA: un lector sin la llave de referencia ve `referencia/`"
    )


def test_lo_de_secretos_de_una_partida_solo_lo_ven_su_narrador_y_la_administracion(
        driver, proveedor, tmp_path):
    ws = PREFIJO + "secretos"
    _por_la_cli(driver, tmp_path, ws, visibility="secret", partida=PARTIDA, sesion=0)
    censo = _censo(driver, ws)
    assert censo and all(f["visibility"] == "secret" and f["fuente"] == "explicit"
                         for f in censo), censo
    todo = _todo(proveedor, ws)
    for nombre, ctx in (("jugador de la partida", _jugador(ws, PARTIDA, 99)),
                        ("revisor", _revisor(ws)), ("anonimo", _anonimo(ws)),
                        ("narrador de otra partida",
                         _narrador_de_partida(ws, "partida:otra-p4"))):
        assert _nada(_ve(proveedor, ws, ctx)), (
            f"P4 REAL SECRETOS: el {nombre} ve lo de `secretos/`"
        )
    # R-2 (ESP R-2): los secretos de SU partida si los ve su narrador. Si todo
    # lo escrito es de la partida, lo ve entero; si el writer dejo algo en la
    # capa de juego, eso no (es cuarentena), pero lo de la partida si.
    visto = _ve(proveedor, ws, _narrador_de_partida(ws, PARTIDA))
    if all(f["scope"] == "partida" for f in censo):
        assert visto == todo, (
            "P4 REAL SECRETOS: el narrador de la partida no ve los secretos de su "
            f"partida ({visto} frente a {todo})"
        )
    else:
        assert visto["entidades"] + visto["hechos"] > 0, (
            "P4 REAL SECRETOS: el narrador de la partida no ve nada de su partida"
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
    # Lo no clasificado de la capa de juego es la CUARENTENA: ni el narrador de
    # una partida la ve (podria ser material de otra partida).
    assert _nada(_ve(proveedor, ws, _narrador_de_partida(ws, PARTIDA))), (
        "P4 REAL DEFECTO: el narrador de una partida ve lo pendiente de clasificar"
    )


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
#: Donde vive la fuente en la boveda de cada caso. El worker vuelve a
#: clasificar la ruta (P4): la carpeta tiene que decir lo mismo que el trabajo.
CARPETA_DE = {
    "player": ("compartido", "lore"),
    "secret": ("entrada",),
    None: ("entrada",),
}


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


def _juego_en_boveda(tmp_path, ws) -> dict:
    """`<raiz>/<ws>/` con perfil y catalogo PROPIOS: la forma que el catalogo
    de la boveda da al trabajo (perfil en la carpeta del juego)."""
    juego = tmp_path / "bovedas" / ws
    return {"juego": juego, **_material(juego, ws)}


def _colocar(juego: Path, visibility, partida=None) -> Path:
    """Copia la fuente en la carpeta que corresponde, y BORRA cualquier otra
    copia: es un MOVIMIENTO de fichero, no un duplicado."""
    for vieja in juego.rglob(FUENTE.name):
        vieja.unlink()
    if partida is not None:
        destino = juego / "partidas" / partida / "sesiones" / "sesion-01" / FUENTE.name
    else:
        destino = juego.joinpath(*CARPETA_DE[visibility], FUENTE.name)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(FUENTE.read_text(encoding="utf-8"), encoding="utf-8")
    return destino


def _ingerir_por_la_cola(web, m, ws, *, visibility, partida=None, sesion=None) -> str:
    """El MISMO payload que encola el panel, y el handler real. Su `job_id`."""
    from app.config import get_settings
    from jobs.handlers.ingest_v3 import handle_ingest_v3

    web.setenv("S9K_WRITER_WORKSPACE", ws)
    get_settings.cache_clear()
    fuente = _colocar(m["juego"], visibility, partida)
    payload = {
        "source_path": str(fuente),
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
    return job_id


def _aprobar(job_id: str, proposal_id: str | None = None) -> dict:
    """Aprueba UNA propuesta aplicable de la corrida (o la que se diga)."""
    from test_panel_apply_desde_la_ui import _aplicable, _decidir, _propuestas

    propuestas = _propuestas(Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"]))
    if proposal_id is None:
        elegida = _aplicable(propuestas, job_id)
    else:
        elegida = next((p for p in propuestas if p["proposal_id"] == proposal_id
                        and job_id in (p.get("package_runs") or ())), None)
    assert elegida is not None, "ninguna propuesta aplicable: el caso no mide nada"
    _decidir(elegida, "APPROVE")
    return elegida


def _sellar_y_aplicar(ws, job_id):
    """Sella y aplica. Devuelve `(salida, codigo_de_error)`."""
    from app.services.v3_apply import ApplyError, ReviewApplyService

    servicio = ReviewApplyService()
    servicio.sellar(workspace=ws, job_id=job_id)
    try:
        return servicio.aplicar(workspace=ws, job_id=job_id, operator_id="panel:p4"), None
    except ApplyError as exc:
        return None, exc.code


def _por_la_web(web, tmp_path, ws, *, visibility, partida=None, sesion=None) -> str:
    m = _juego_en_boveda(tmp_path, ws)
    job_id = _ingerir_por_la_cola(web, m, ws, visibility=visibility,
                                  partida=partida, sesion=sesion)
    _aprobar(job_id)
    _salida, codigo = _sellar_y_aplicar(ws, job_id)
    assert codigo is None, f"el apply por la web fallo con {codigo}"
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


# ===========================================================================
# 5. P2: LA MISMA FUENTE, REINGERIDA CON OTRA VISIBILIDAD
# ===========================================================================
def _reingesta(driver, web, tmp_path, ws, primera, segunda) -> dict:
    """Ingesta -> aprobar -> APPLY; deshacer la aprobacion (la misma propuesta
    vuelve a la cola); MOVER el fichero a la carpeta de `segunda`; reingesta ->
    aprobar LA MISMA propuesta -> sellar -> APPLY."""
    from app.services.v3_apply import ReviewApplyService
    from app.services.v3_review import ReviewService

    m = _juego_en_boveda(tmp_path, ws)
    job_a = _ingerir_por_la_cola(web, m, ws, visibility=primera)
    elegida = _aprobar(job_a)
    _salida, codigo_a = _sellar_y_aplicar(ws, job_a)
    assert codigo_a is None, f"la primera ingesta no se aplico: {codigo_a}"
    antes = _censo(driver, ws)

    ReviewService().undo_last(workspace=ws, reviewer="apply_operador",
                              request_id="req-p4-deshacer-" + uuid.uuid4().hex[:8])
    job_b = _ingerir_por_la_cola(web, m, ws, visibility=segunda)
    _aprobar(job_b, elegida["proposal_id"])
    salida_b, codigo_b = _sellar_y_aplicar(ws, job_b)
    estado = ReviewApplyService().estado(workspace=ws, job_id=job_b)
    return {"antes": antes, "despues": _censo(driver, ws),
            "salida": salida_b, "codigo": codigo_b, "estado": estado}


def test_reingerir_la_misma_fuente_con_otra_visibilidad_lo_dice_y_no_cambia_nada(
        driver, web, tmp_path):
    """El fichero se mueve de `entrada/` (secreto) a `compartido/` (jugadores)."""
    from app import panel_errors

    ws = PREFIJO + "reingesta"
    r = _reingesta(driver, web, tmp_path, ws, "secret", "player")
    assert r["codigo"] == "APPLY_REJECTED_OTRA_VISIBILIDAD", (
        f"P4 REAL OTRA VISIBILIDAD: la reingesta con otra visibilidad acabo en "
        f"{r['codigo']!r} (salida {r['salida']})"
    )
    frase = panel_errors.CATALOGO[r["codigo"]]
    assert "otra ingesta" not in frase and "otra visibilidad" in frase
    assert r["despues"] == r["antes"], (
        "P4 REAL OTRA VISIBILIDAD: la reingesta cambio lo ya escrito: "
        f"{r['antes']} -> {r['despues']}"
    )
    assert r["antes"] and all(f["visibility"] == "secret" for f in r["despues"])
    # SIN BUCLE: no se ofrece volver a preparar lo mismo, y se dice por que.
    assert r["estado"].causa_superseded == "PLAN_SUPERSEDED_OTRA_VISIBILIDAD", (
        f"P4 REAL OTRA VISIBILIDAD: causa {r['estado'].causa_superseded!r}"
    )
    assert r["estado"].sellable is False, (
        "P4 REAL OTRA VISIBILIDAD: la pantalla ofrece volver a preparar lo que "
        "va a abortar igual (bucle)"
    )


def test_MEDIDA_reingerir_sin_cambiar_la_visibilidad(driver, web, tmp_path):
    """MEDIDA, no garantia nueva: lo que hacia la misma reingesta ANTES de P4
    (ninguna de las dos corridas declara visibilidad). Se deja dicho en el
    resumen de avisos de pytest y se exige solo lo que no se negocia: que no
    cambie nada en el grafo y que no se culpe a la visibilidad."""
    ws = PREFIJO + "reingesta-igual"
    r = _reingesta(driver, web, tmp_path, ws, None, None)
    warnings.warn(
        f"P4 MEDIDA reingesta sin visibilidad declarada: codigo={r['codigo']!r} "
        f"salida={'sin cambios' if r['salida'] and r['salida'].get('sin_cambios') else r['salida']} "
        f"causa={r['estado'].causa_superseded!r}",
        UserWarning, stacklevel=1,
    )
    assert r["despues"] == r["antes"], (
        f"P4 REAL MEDIDA: la reingesta cambio lo ya escrito: {r['antes']} -> {r['despues']}"
    )
    assert r["codigo"] != "APPLY_REJECTED_OTRA_VISIBILIDAD", (
        "P4 REAL MEDIDA: sin cambiar la visibilidad se culpa a la visibilidad"
    )
