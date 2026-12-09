# -*- coding: utf-8 -*-
"""P3 · P1 — un alias añadido desde la web a una entidad QUE YA ESTÁ EN EL GRAFO
llega a la siguiente ingesta, por el camino del producto y contra Neo4j REAL.

EL DEFECTO QUE CIERRA
---------------------
`ingest_cli.merge_catalogo` descartaba entera toda entrada del catálogo cuyo
`entity_id` ya estaba en el grafo, y el handler del producto
(`jobs/handlers/ingest_v3.py`) SIEMPRE abre un driver de lectura. Resultado: lo
que el administrador añadía en el glosario a una entidad ya escrita —el caso
normal de promover un candidato de la revisión— no llegaba nunca al glosario de
la ingesta. La prueba anterior lo «demostraba» con `run_ingest` SIN driver, que
no es el camino del producto.

EL RECORRIDO, sin atajos
------------------------
1. El grafo arranca vacío y se COMPRUEBA. La entidad se escribe por la ruta de
   operador (ingesta en seco -> reconciliar -> aprobar el alta -> APPLY real),
   igual que `test_equipo8a_reutilizacion_entidad_neo4j_real.py`: este fichero
   no ejecuta ni un `CREATE`/`MERGE`/`SET` propio.
2. Ingesta «antes», con driver: la mención por el alias nuevo NO existe.
3. El alias se añade por la WEB (`POST /admin/juegos/glosario/entidad`, con
   sesión de administrador, CSRF y huella reales).
4. Ingesta «después», con el perfil y el catálogo que el catálogo de fuentes
   resuelve para la fuente —los que el panel pone en el trabajo— y con driver
   de lectura, como el handler: la mención existe y ENLAZA a la entidad
   existente. El nodo del grafo no cambia (la ingesta es en seco).

Se SALTA sin `S9K_WRITER_NEO4J_REAL=1`; el paso «Cobertura Neo4j REAL del
recorrido del visor» de la CI lo ejecuta por nombre y falla si sale `skipped`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

WRITER_REAL = os.environ.get("S9K_WRITER_NEO4J_REAL") == "1"
neo4j_real = pytest.mark.skipif(
    not WRITER_REAL,
    reason="sin S9K_WRITER_NEO4J_REAL=1 no hay grafo: el glosario no se mide contra Neo4j",
)

REPO = Path(__file__).resolve().parents[2]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
WS = "ws-cofradia"
CARPETA = "cofradia"
ENTIDAD = "entity:cofradia-ambar"
CANONICO = "Cofradia de Ambar"
ALIAS_NUEVO = "la Hermandad"
AHORA = "2026-12-01T10:00:00Z"
ENV_APPLY = {"S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": WS}
PASSWORD = "P3_Glosario_Neo4j_1234567890!"
#: Prefijo PROPIO de los contenedores: se retiran por nombre, nunca con `prune`.
PREFIJO_CONTENEDOR = "s9k-p3-glosario"


def _docker(*args, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, text=True, **kwargs)


def _puerto_libre() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def grafo():
    """Un Neo4j EFÍMERO Y PROPIO, con el esquema que instala el producto."""
    if not WRITER_REAL:
        pytest.skip("sin S9K_WRITER_NEO4J_REAL=1")
    import neo4j

    imagen = os.environ.get("S9K_WRITER_NEO4J_IMAGE", "neo4j:5.26-community")
    nombre = f"{PREFIJO_CONTENEDOR}-{uuid.uuid4().hex[:10]}"
    puerto = _puerto_libre()
    clave = "s9k-p3-" + uuid.uuid4().hex[:12]
    arranque = _docker(
        "run", "--rm", "--detach", "--name", nombre,
        "--publish", f"127.0.0.1:{puerto}:7687",
        "--env", f"NEO4J_AUTH=neo4j/{clave}",
        "--env", "NEO4J_server_memory_heap_max__size=512m",
        imagen,
    )
    if arranque.returncode != 0:
        # ASSERT, NO SKIP: «Docker no arrancó» no puede pasar como verde.
        raise AssertionError(f"no se pudo arrancar Neo4j: {arranque.stderr[:200]}")
    driver = None
    try:
        limite = time.time() + 180
        ultimo = None
        while time.time() < limite:
            try:
                driver = neo4j.GraphDatabase.driver(f"bolt://127.0.0.1:{puerto}",
                                                    auth=("neo4j", clave))
                driver.verify_connectivity()
                break
            except Exception as exc:  # noqa: BLE001
                ultimo = exc
                if driver is not None:
                    driver.close()
                    driver = None
                time.sleep(2)
        if driver is None:
            raise AssertionError(f"Neo4j no llegó a estar listo: {ultimo}")
        raiz = str(REPO / "data-engine" / "app")
        if raiz not in sys.path:
            sys.path.insert(0, raiz)
        from knowledge_v3.writer.schema import bootstrap_writer_schema
        bootstrap_writer_schema(driver)
        yield driver
    finally:
        if driver is not None:
            driver.close()
        _docker("rm", "-f", nombre)


@pytest.fixture
def entorno(tmp_path, monkeypatch, grafo):
    """Bóveda con el juego de la Cofradía (perfil y catálogo del operador), una
    fuente clasificada, visor con autenticación real y grafo LIMPIO."""
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.passwords import hash_password
    from app.config import get_settings

    with grafo.session() as s:
        s.run("MATCH (n) WHERE n.workspace = $ws DETACH DELETE n", ws=WS)

    boveda = tmp_path / "bovedas"
    juego = boveda / CARPETA
    (juego / "compartido" / "lore").mkdir(parents=True)
    shutil.copyfile(EJEMPLOS / "perfil-operador.json", juego / "perfil-operador.json")
    shutil.copyfile(EJEMPLOS / "catalogo-workspace.json", juego / "catalogo-workspace.json")
    (juego / "compartido" / "lore" / "hermandad.md").write_text(
        "# Nota posterior\n\nLa Hermandad acoge hoy a Sela Marrec.\n", encoding="utf-8")

    db_path = tmp_path / "auth.db"
    for clave, valor in {
        "S9K_AUTH_ENABLED": "true",
        "S9K_AUTH_DB_PATH": str(db_path),
        "S9K_DEFAULT_WORKSPACE": WS,
        "S9K_VAULT_ROOT": str(boveda),
        "S9K_VAULT_REQUIRE_MOUNT": "0",
    }.items():
        monkeypatch.setenv(clave, valor)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    auth_db.ensure_migrated(db_path)
    with auth_db.get_conn(db_path) as conn:
        admin = auth_db.create_user(conn, username="jefa", display_name="jefa",
                                    password_hash=hash_password(PASSWORD), role="admin")

    from app.main import app

    yield {"app": app, "db": db_path, "admin": admin, "boveda": boveda,
           "juego": juego, "tmp": tmp_path, "driver": grafo}

    app.dependency_overrides.clear()
    with grafo.session() as s:
        s.run("MATCH (n) WHERE n.workspace = $ws DETACH DELETE n", ws=WS)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _cliente(e) -> TestClient:
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.sessions import create_session

    with auth_db.get_conn(e["db"]) as conn:
        token, _ = create_session(conn, e["admin"])
    c = TestClient(e["app"], raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    return c


def _sembrar_la_entidad(e) -> None:
    """La entidad llega al grafo por la RUTA DE OPERADOR: seco -> reconciliar
    -> aprobar las altas -> APPLY real (mismo recorrido que el equipo 8A)."""
    from knowledge_v3.pipeline import entity_decisions, graph_catalog, ingest_cli

    driver = e["driver"]
    perfil = e["juego"] / "perfil-operador.json"
    catalogo = e["juego"] / "catalogo-workspace.json"
    fuente = e["tmp"] / "semilla.md"
    fuente.write_text("# Nota de sesion\n\nSela Marrec es miembro de la Cofradia.\n",
                      encoding="utf-8")

    def _ingesta(**kw):
        return ingest_cli.run_ingest(
            fuente, profile_path=perfil, catalog_path=catalogo, driver=driver,
            now=AHORA, ingested_at=AHORA,
            review_proposals_dir=e["tmp"] / f"propuestas-semilla-{uuid.uuid4().hex[:6]}", **kw)

    seco = _ingesta()
    cand = seco.get("candidates") or {}
    resoluciones = list((cand.get("link_existing") or []) + (cand.get("create_entity") or [])
                        + (cand.get("review_identity") or []))
    filas = graph_catalog.catalog_rows(driver, WS, None)
    ledger = entity_decisions.reconcile(
        resolutions=resoluciones,
        graph_entity_ids=graph_catalog.entity_ids(filas),
        workspace=WS,
        source_path=str(fuente),
        generated_at=AHORA,
        names_by_mention=ingest_cli._nombres_por_mencion(seco),
        catalog_by_entity=ingest_cli.identidades_por_entidad(
            ingest_cli.merge_catalogo(filas, ingest_cli.load_catalog(catalogo))),
    )
    ids = sorted({d.entity_id for d in ledger.altas if d.entity_id
                  and not d.entity_id.startswith(("entity:prov:", "entity:new:"))})
    assert ENTIDAD in ids, f"la semilla no propone el alta de {ENTIDAD}: {ids}"
    aprobado = entity_decisions.approve(ledger, ids, reviewer="jefa", at=AHORA)
    _ingesta(approved_altas=entity_decisions.approved_snapshot_entities(aprobado),
             apply=True, operator_id="jefa", writer_env=ENV_APPLY)


def _nodo(driver) -> dict:
    with driver.session() as s:
        filas = s.run(
            "MATCH (n:V3Entity) WHERE n.workspace = $ws AND n.entity_id = $eid "
            "RETURN n.name AS name, n.aliases AS aliases, n.entity_type AS entity_type",
            ws=WS, eid=ENTIDAD).data()
    assert len(filas) == 1, f"la entidad {ENTIDAD} no está (una sola vez) en el grafo: {filas}"
    return filas[0]


def _ingesta_del_producto(e, etiqueta: str) -> dict:
    """Lo que hace el handler del producto: la fuente resuelta por el catálogo
    de fuentes, SU perfil y SU catálogo, y driver de LECTURA (dry-run)."""
    from app import sources_catalog
    from knowledge_v3.pipeline import ingest_cli

    fuentes, _rechazos = sources_catalog.listar_fuentes_boveda()
    fuente = next(f for f in fuentes if f.ruta.name == "hermandad.md")
    assert fuente.catalogo is not None
    return ingest_cli.run_ingest(
        fuente.ruta,
        profile_path=fuente.perfil,
        catalog_path=fuente.catalogo,
        workspace=fuente.ambito.workspace,
        partida_id=fuente.ambito.partida_id,
        driver=e["driver"],
        apply=False,
        now=AHORA,
        ingested_at=AHORA,
        review_proposals_dir=e["tmp"] / f"propuestas-{etiqueta}",
    )


def _mencion(informe: dict):
    return next((m for m in informe.get("mentions") or () if m.get("surface") == ALIAS_NUEVO), None)


@neo4j_real
def test_un_alias_anadido_en_la_web_a_una_entidad_del_grafo_lo_usa_la_siguiente_ingesta(entorno):
    e = entorno
    with e["driver"].session() as s:
        vacio = s.run("MATCH (n:V3Entity) WHERE n.workspace = $ws RETURN count(n) AS n",
                      ws=WS).single()["n"]
    assert vacio == 0, "el grafo no arranca vacío"

    # 1. La entidad YA está en el grafo, escrita por el producto.
    _sembrar_la_entidad(e)
    nodo = _nodo(e["driver"])
    assert nodo["name"] == CANONICO
    assert ALIAS_NUEVO not in (nodo["aliases"] or [])

    # 2. Antes: la siguiente ingesta NO conoce el alias.
    assert _mencion(_ingesta_del_producto(e, "antes")) is None

    # 3. El alias se añade por la WEB.
    c = _cliente(e)
    pagina = c.get(f"/admin/juegos/glosario?juego={CARPETA}")
    assert pagina.status_code == 200, pagina.text[:300]
    texto = pagina.text
    huella = re.compile(r'name="huella"\s+value="([^"]*)"').search(
        texto, texto.index('action="/admin/juegos/glosario/entidad"')).group(1)
    csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', texto).group(1)
    r = c.post("/admin/juegos/glosario/entidad", data={
        "juego": CARPETA, "entidad": ENTIDAD, "nombre": CANONICO, "tipo": "Faction",
        "alias": f"la Cofradia\n{ALIAS_NUEVO}", "huella": huella, "csrf_token": csrf,
    })
    assert r.status_code == 303, r.text[:400]
    catalogo = json.loads((e["juego"] / "catalogo-workspace.json").read_text(encoding="utf-8"))
    entrada = next(x for x in catalogo["entities"] if x["entity_id"] == ENTIDAD)
    assert ALIAS_NUEVO in entrada["aliases"]

    # 4. Después: la ingesta del producto, con driver, encuentra la mención por
    #    el alias nuevo y la ENLAZA a la entidad que ya existía.
    informe = _ingesta_del_producto(e, "despues")
    mencion = _mencion(informe)
    assert mencion is not None, (
        "la siguiente ingesta no reconoce el alias añadido en la web: "
        f"{[m.get('surface') for m in informe.get('mentions') or ()]}")
    assert (mencion.get("metadata") or {}).get("canonical_surface") == CANONICO
    enlaces = [f for f in (informe.get("candidates") or {}).get("link_existing") or []
               if f.get("selected_entity_id") == ENTIDAD
               and mencion["mention_id"] in (f.get("mention_ids") or ())]
    assert enlaces, (
        "la mención por el alias nuevo no enlaza con la entidad existente: "
        f"{(informe.get('candidates') or {})}")

    # La identidad de lo ya escrito no cambia (la ingesta es en seco).
    assert _nodo(e["driver"]) == nodo
