# -*- coding: utf-8 -*-
"""M-1 / M-7 · DOS JUEGOS EN EL MISMO NEO4J, de verdad.

La decisión documentada (`docs/v3/49` §0-§2.6, `docs/89` §2, USR §4-§5): un
despliegue y UN Neo4j albergan varios juegos, separados por la propiedad
`workspace` y la unicidad `(workspace, entity_id)`. El criterio de cierre de B1
(`PLAN_USABLE_V1` §6) pedía un «negativo real con dos workspaces» y la auditoría
global lo dejó en NOT MEASURED. Esto lo mide contra una base REAL:

  1. INGERIR Y APLICAR EN LOS DOS. La fuente de ejemplo del producto se ingiere
     en dos juegos (dos perfiles de bóveda que sólo difieren en el juego) por la
     ruta de operador (`ingest_cli.run_ingest`: fichero -> reconciliar ->
     aprobar -> apply con procedencia). El entorno que recibe el gate lo
     construye el VISOR (`v3_apply.entorno_del_gate(juego)`) a partir de UNA
     configuración que habilita los dos juegos: es el permiso de aplicar por
     juego (M-6), contra el gate REAL, que no se ha tocado.
  2. PERMISO DE OTRO JUEGO. Con la escritura habilitada sólo para A, el plan de
     B no se escribe (`GATE_WORKSPACE_DECLARATION_MISMATCH`) y la lista tal
     cual tampoco abre el gate: lo que habilita es el juego coincidente, con
     valor exacto.
  3. LO YA ESCRITO NO CAMBIA DE IDENTIDAD. Las entidades de A (identificador,
     versión y huella) son las mismas antes y después de escribir B.
  4. AISLAMIENTO EN LA LECTURA. Un usuario con acceso sólo a A no ve nada de B
     por ninguna API; el administrador ve cada juego por separado y alterna; un
     usuario con los dos juegos alterna con el selector.

Ni una línea de Cypher de ESCRITURA para el conocimiento de los dos juegos: lo
escribe el producto. Lo único sembrado a mano es un nodo de lore VISIBLE por
juego, porque el writer estampa `visibility='secret'` (fail-closed) y sin algo
visible un «no ve nada de B» saldría igual con la autorización rota.

NUNCA PRODUCCIÓN. Solo instancia efímera y local.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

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


def _exigir_efimera(uri: str) -> None:
    """Lista BLANCA: esta suite BORRA los nodos de sus dos juegos."""
    host = (urlparse(uri).hostname or "").strip().lower()
    if host not in ANFITRIONES_EFIMEROS:
        raise RuntimeError(
            f"NEO4J_TEST_URI apunta a {host!r}, que no es una base efimera. "
            f"Anfitriones admitidos: {sorted(ANFITRIONES_EFIMEROS)}."
        )


RAIZ = pathlib.Path(__file__).resolve().parents[2]
EJEMPLOS = RAIZ / "examples" / "ingesta-v3"
FUENTE = EJEMPLOS / "nota-cofradia-de-ambar.md"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"

#: Dos juegos PROPIOS de este fichero, disjuntos de los de las otras suites que
#: comparten la instancia (cada una borra sólo lo suyo).
WS_A = "m1-neo4j-leyenda"
WS_B = "m1-neo4j-trudvang"
JUEGOS = (WS_A, WS_B)
OPERADOR = "m1-varios-juegos"
PASSWORD_USUARIO = "M1Neo4jVariosJuegos_1234567890!"
ALLOW = "S9K_ALLOW_REAL_INGEST"
WRITER = "S9K_WRITER_WORKSPACE"
LORE = {WS_A: "m1n-lore-leyenda", WS_B: "m1n-lore-trudvang"}
MARCA = {WS_A: "LoreSoloDeLeyenda", WS_B: "LoreSoloDeTrudvang"}

AHORA = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ===========================================================================
# La bóveda: dos carpetas de juego que sólo difieren en el juego que declaran
# ===========================================================================

@pytest.fixture(scope="module")
def boveda(tmp_path_factory) -> dict:
    raiz = tmp_path_factory.mktemp("m1-bovedas")
    perfil = json.loads(PERFIL.read_text(encoding="utf-8"))
    catalogo = json.loads(CATALOGO.read_text(encoding="utf-8"))
    salida = {"raiz": raiz}
    for carpeta, ws in (("leyenda", WS_A), ("trudvang", WS_B)):
        base = raiz / carpeta
        nota = base / "compartido" / "lore" / FUENTE.name
        nota.parent.mkdir(parents=True)
        shutil.copyfile(FUENTE, nota)
        (base / "perfil-operador.json").write_text(json.dumps(
            {**perfil, "workspace": ws, "source_asset_id": f"profile:{ws}"},
            ensure_ascii=False), encoding="utf-8")
        (base / "catalogo-workspace.json").write_text(json.dumps(
            {**catalogo, "workspace": ws}, ensure_ascii=False), encoding="utf-8")
        salida[ws] = {"perfil": base / "perfil-operador.json",
                      "catalogo": base / "catalogo-workspace.json", "nota": nota}
    return salida


@pytest.fixture(scope="module")
def driver():
    from neo4j import GraphDatabase

    _exigir_efimera(URI)
    drv = GraphDatabase.driver(URI, auth=(USER, PASSWORD))
    drv.verify_connectivity()
    with drv.session() as s:
        s.run("MATCH (n) WHERE n.workspace IN $ws DETACH DELETE n", {"ws": list(JUEGOS)})
    yield drv
    with drv.session() as s:
        s.run("MATCH (n) WHERE n.workspace IN $ws DETACH DELETE n", {"ws": list(JUEGOS)})
    drv.close()


def _ingesta(driver, boveda, ws, *, altas=(), apply=False, env=None):
    from knowledge_v3.pipeline import ingest_cli

    return ingest_cli.run_ingest(
        boveda[ws]["nota"],
        profile_path=boveda[ws]["perfil"],
        catalog_path=boveda[ws]["catalogo"],
        workspace=ws,
        driver=driver,
        now=AHORA,
        ingested_at=AHORA,
        approved_altas=list(altas),
        apply=apply,
        operator_id=OPERADOR,
        writer_env=env,
    )


def _altas_aprobadas(driver, boveda, ws):
    """REVIEW / PROMOCIÓN por la ruta del producto: reconciliar -> aprobar."""
    from knowledge_v3.pipeline import entity_decisions

    primera = _ingesta(driver, boveda, ws)
    ledger = entity_decisions.reconcile(
        resolutions=(primera["candidates"]["link_existing"]
                     + primera["candidates"]["create_entity"]),
        graph_entity_ids=[],
        workspace=ws,
        source_path=str(boveda[ws]["nota"]),
        names_by_mention={},
        catalog_by_entity={},
    )
    assert ledger.altas, f"sin altas pendientes en {ws} no hay nada que aplicar"
    aprobado = entity_decisions.approve(
        ledger, [d.entity_id for d in ledger.altas], reviewer=OPERADOR, at=AHORA)
    altas = entity_decisions.approved_snapshot_entities(aprobado)
    assert altas, f"sin altas aprobadas en {ws} el plan no traeria CREATE_ENTITY"
    return altas


def _identidades(driver, ws) -> list:
    with driver.session() as s:
        return [r.data() for r in s.run(
            "MATCH (n:V3Entity {workspace:$ws}) RETURN n.entity_id AS id, "
            "n.version AS version, n.state_hash AS state_hash ORDER BY id", {"ws": ws})]


def _cuenta(driver, ws) -> int:
    with driver.session() as s:
        return list(s.run("MATCH (n:V3Entity {workspace:$ws}) RETURN count(n) AS c",
                          {"ws": ws}))[0]["c"]


class _Entorno:
    """Las dos declaraciones de escritura, en el entorno del proceso, y nada más.

    `effective_env_value_exacto` lee primero el entorno del proceso, así que el
    `.env` de quien ejecute la suite no interviene.
    """

    def __init__(self):
        self._previos = {k: os.environ.get(k) for k in (ALLOW, WRITER)}

    def poner(self, **valores):
        for clave, valor in valores.items():
            os.environ[clave] = valor

    def restaurar(self):
        for clave, valor in self._previos.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


@pytest.fixture(scope="module")
def escritos(driver, boveda):
    """Ingesta y apply en los DOS juegos, con el permiso de aplicar POR JUEGO.

    Devuelve lo que pasó en cada paso; los `assert` fuertes viven en los tests.
    """
    from app.services import v3_apply
    from knowledge_v3.writer import bootstrap_writer_schema

    bootstrap_writer_schema(driver)
    entorno = _Entorno()
    pasos = {}
    try:
        # --- PERMISO DE OTRO JUEGO: la escritura sólo está habilitada para A.
        entorno.poner(**{ALLOW: "1", WRITER: WS_A})
        altas_b = _altas_aprobadas(driver, boveda, WS_B)
        gate_b = v3_apply.entorno_del_gate(WS_B)
        pasos["b_no_habilitado"] = {
            "permiso": v3_apply.permiso_de_aplicar(WS_B).causa,
            "entorno": gate_b.get(WRITER),
            "informe": _ingesta(driver, boveda, WS_B, altas=altas_b, apply=True,
                                env=gate_b)["write"],
            "entidades": _cuenta(driver, WS_B),
        }

        # --- LA LISTA TAL CUAL NO ABRE EL GATE: el gate exige el juego exacto.
        entorno.poner(**{WRITER: f"{WS_A},{WS_B}"})
        altas_a = _altas_aprobadas(driver, boveda, WS_A)
        crudo = {**os.environ, ALLOW: "1", WRITER: f"{WS_A},{WS_B}"}
        pasos["lista_cruda"] = {
            "informe": _ingesta(driver, boveda, WS_A, altas=altas_a, apply=True,
                                env=crudo)["write"],
            "entidades": _cuenta(driver, WS_A),
        }

        # --- LOS DOS JUEGOS HABILITADOS: el visor entrega a cada plan SU juego.
        for ws in JUEGOS:
            altas = _altas_aprobadas(driver, boveda, ws)
            gate = v3_apply.entorno_del_gate(ws)
            pasos[ws] = {
                "permiso": v3_apply.permiso_de_aplicar(ws).causa,
                "entorno": gate.get(WRITER),
                "informe": _ingesta(driver, boveda, ws, altas=altas, apply=True,
                                    env=gate)["write"],
                "identidades": _identidades(driver, ws),
            }
        pasos["a_tras_escribir_b"] = _identidades(driver, WS_A)
    finally:
        entorno.restaurar()
    return pasos


@pytest.fixture(scope="module")
def sembrado(driver, escritos):
    """Un nodo de lore VISIBLE por juego (capa juego, `player`).

    Es lo único escrito a mano, y está declarado en el docstring del módulo: el
    writer estampa `secret` y un lector sin ese permiso no vería nada de NINGÚN
    juego, con lo que «no ve nada de B» no distinguiría aislamiento de vacío.
    """
    with driver.session() as s:
        for ws in JUEGOS:
            s.run("CREATE (n:Entity $props)", {"props": {
                "entity_id": LORE[ws], "canonical_name": MARCA[ws], "entity_type": "Concept",
                "visibility": "player", "workspace": ws, "scope": "juego",
            }})
    return escritos


# ===========================================================================
# 1-3. EL ESCRITOR: dos juegos, el permiso por juego y la identidad estable
# ===========================================================================

def test_dos_juegos_en_el_mismo_neo4j_se_ingieren_y_se_aplican_los_dos(escritos):
    for ws in JUEGOS:
        paso = escritos[ws]
        assert paso["permiso"] == "habilitado", paso
        assert paso["entorno"] == ws, (
            f"el gate recibio {paso['entorno']!r} para un plan de {ws}")
        assert paso["informe"]["outcome"] == "APPLIED", paso["informe"]
        assert paso["informe"]["applied_operations"] > 0, paso["informe"]
        assert paso["identidades"], f"{ws}: APPLIED y ninguna entidad en el grafo"
    # La misma fuente en los dos juegos: los mismos identificadores, DOS veces,
    # cada uno en su juego. Es la unicidad `(workspace, entity_id)` trabajando.
    ids_a = {e["id"] for e in escritos[WS_A]["identidades"]}
    ids_b = {e["id"] for e in escritos[WS_B]["identidades"]}
    assert ids_a and ids_b


def test_el_permiso_de_aplicar_de_otro_juego_no_escribe(escritos):
    paso = escritos["b_no_habilitado"]
    assert paso["permiso"] == "otro_juego", paso
    assert paso["entorno"] == WS_A, (
        "a un juego NO habilitado el visor le entrego su nombre en el entorno del gate")
    assert paso["informe"]["outcome"] != "APPLIED", paso["informe"]
    assert "GATE_WORKSPACE_DECLARATION_MISMATCH" in paso["informe"]["codes"], paso["informe"]
    assert paso["entidades"] == 0, "se escribio en un juego sin permiso de escritura"


def test_la_lista_de_juegos_tal_cual_no_abre_el_gate(escritos):
    paso = escritos["lista_cruda"]
    assert paso["informe"]["outcome"] != "APPLIED", paso["informe"]
    assert "GATE_WORKSPACE_DECLARATION_MISMATCH" in paso["informe"]["codes"], paso["informe"]
    assert paso["entidades"] == 0


def test_lo_ya_escrito_en_un_juego_no_cambia_de_identidad_al_escribir_otro(escritos):
    assert escritos["a_tras_escribir_b"] == escritos[WS_A]["identidades"], (
        "escribir el juego B cambio la identidad (id, version o huella) de lo de A")


# ===========================================================================
# 4. EL VISOR: aislamiento en la lectura, con el proveedor de Neo4j REAL
# ===========================================================================

@pytest.fixture
def visor(sembrado, boveda, tmp_path, monkeypatch):
    import app.deps as deps
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.passwords import hash_password
    from app.config import get_settings
    from app.main import app
    from app.providers.neo4j_provider import Neo4jGraphProvider

    db_path = tmp_path / "auth.db"
    for clave, valor in {
        "S9K_AUTH_ENABLED": "true", "S9K_AUTH_DB_PATH": str(db_path),
        "S9K_DEFAULT_WORKSPACE": WS_A, "S9K_VAULT_ROOT": str(boveda["raiz"]),
        "S9K_VAULT_REQUIRE_MOUNT": "0",
    }.items():
        monkeypatch.setenv(clave, valor)
    get_settings.cache_clear()
    get_auth_settings.cache_clear()
    auth_db.ensure_migrated(db_path)

    tokens = {}
    from app.auth.sessions import create_session
    with auth_db.get_conn(db_path) as conn:
        for nombre, rol, juegos in (("jefa", "admin", ()), ("lectora_a", "viewer", (WS_A,)),
                                    ("revisora_a", "reviewer", (WS_A,)),
                                    ("ambos", "viewer", JUEGOS)):
            u = auth_db.create_user(conn, username=nombre, display_name=nombre,
                                    password_hash=hash_password(PASSWORD_USUARIO), role=rol)
            auth_db.update_user(conn, u.id, must_change_password=False)
            for ws in juegos:
                auth_db.set_workspace_access(conn, u.id, ws, enabled=True)
            tokens[nombre], _ = create_session(conn, auth_db.get_user_by_id(conn, u.id))

    _exigir_efimera(URI)
    proveedor = Neo4jGraphProvider(URI, USER, PASSWORD)
    app.dependency_overrides[deps.get_provider] = lambda: proveedor

    def cliente(nombre):
        c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, tokens[nombre])
        return c

    yield {"cliente": cliente, "escritos": sembrado}
    app.dependency_overrides.pop(deps.get_provider, None)
    proveedor._driver.close()
    get_settings.cache_clear()
    get_auth_settings.cache_clear()


def _items(c, ruta, **params) -> list:
    r = c.get(ruta, params=params, headers={"accept": "application/json"})
    if r.status_code != 200:
        return []
    cuerpo = r.json()
    return cuerpo.get("items") or cuerpo.get("results") or cuerpo.get("nodes") or []


def _pares(items) -> set:
    return {(i.get("workspace"), i.get("id")) for i in items}


def _elegir_juego(c, ws):
    import html as htmlmod
    import re

    pagina = c.get("/").text
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', pagina)
    assert m, "la pagina no trae csrf_token"
    return c.post("/juego/select", data={"workspace": ws, "next": "/",
                                         "csrf_token": htmlmod.unescape(m.group(1))})


def test_quien_solo_tiene_A_no_ve_nada_de_B_por_ninguna_api(visor):
    c = visor["cliente"]("lectora_a")
    # CONTROL POSITIVO: el lore visible de A SÍ lo ve. Sin esto, el cero de B
    # sería indistinguible de una autorización que lo deniega todo.
    assert (WS_A, LORE[WS_A]) in _pares(_items(c, "/api/entities"))

    for ruta, extra in (("/api/entities", {}), ("/api/graph", {"limit": 2000}),
                        ("/api/search", {"q": MARCA[WS_B]})):
        for params in ({}, {"workspace": WS_B}):
            vistos = _pares(_items(c, ruta, **params, **extra))
            assert not any(ws == WS_B for ws, _ in vistos), (ruta, params, vistos)
    assert c.get(f"/api/entity/{LORE[WS_B]}").status_code == 404
    assert c.get(f"/entity/{LORE[WS_B]}").status_code == 404
    assert WS_B not in json.dumps(c.get("/api/workspaces").json())
    assert WS_B not in json.dumps(c.get("/api/status").json())
    assert _elegir_juego(c, WS_B).status_code == 403


def test_una_revisora_de_A_no_ve_las_fuentes_de_B(visor):
    c = visor["cliente"]("revisora_a")
    propias = c.get("/api/sources", params={"workspace": WS_A})
    assert propias.status_code == 200
    ajenas = c.get("/api/sources", params={"workspace": WS_B})
    texto = json.dumps(ajenas.json()) if ajenas.status_code == 200 else ""
    assert WS_B not in texto and "trudvang" not in texto.lower(), texto[:300]


def test_el_admin_ve_cada_juego_por_separado_y_alterna(visor):
    c = visor["cliente"]("jefa")
    escritos = visor["escritos"]
    esperado = {ws: {(ws, e["id"]) for e in escritos[ws]["identidades"]} | {(ws, LORE[ws])}
                for ws in JUEGOS}

    en_a = _pares(_items(c, "/api/entities", limit=200))
    assert esperado[WS_A] <= en_a and not any(ws == WS_B for ws, _ in en_a), en_a

    assert _elegir_juego(c, WS_B).status_code == 302
    en_b = _pares(_items(c, "/api/entities", limit=200))
    assert esperado[WS_B] <= en_b and not any(ws == WS_A for ws, _ in en_b), en_b

    # `?workspace=` sigue siendo el selector del admin (docs/v3/65).
    otra_vez_a = _pares(_items(c, "/api/entities", workspace=WS_A, limit=200))
    assert esperado[WS_A] <= otra_vez_a


def test_quien_tiene_los_dos_juegos_alterna_con_el_selector(visor):
    c = visor["cliente"]("ambos")
    assert 'data-role="selector-de-juego"' in c.get("/").text
    vistos = _pares(_items(c, "/api/entities"))
    assert (WS_A, LORE[WS_A]) in vistos and not any(ws == WS_B for ws, _ in vistos)

    assert _elegir_juego(c, WS_B).status_code == 302
    vistos = _pares(_items(c, "/api/entities"))
    assert (WS_B, LORE[WS_B]) in vistos and not any(ws == WS_A for ws, _ in vistos)
    # Lo escrito por el writer es `secret`: tampoco con su juego activo lo ve un
    # lector sin ese permiso. Elegir juego no amplía la política de visibilidad.
    assert {ws_id for _, ws_id in vistos} == {LORE[WS_B]}
