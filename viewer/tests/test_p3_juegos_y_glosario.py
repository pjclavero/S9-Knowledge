# -*- coding: utf-8 -*-
"""P3 (A12 y A47) — el juego y su glosario se administran desde la web.

Con la app REAL (`app.main.app`), autenticación REAL (auth.db temporal,
sesiones y CSRF de verdad), una bóveda de prueba en disco y el almacén de
revisión real (`ReviewService` + SQLite temporal). Lo que se demuestra:

  1. alta de juego sobre una carpeta que ya existe: perfil y catálogo válidos
     para el motor, la autoridad de workspace lo ve y queda auditado;
  2. editar el catálogo y que la SIGUIENTE ingesta (`ingest_cli.run_ingest`,
     con el perfil y el catálogo que el catálogo de fuentes resuelve para la
     fuente) reconozca el alias nuevo;
  3. promover un candidato de la revisión (como alias y como entrada nueva) y
     descartarlo, con su estado y su auditoría;
  4. escritura atómica (temporal + rename, copia de la versión anterior, un
     fallo a mitad no corrompe) y conflicto de concurrencia (no se pisa);
  5. un no administrador no escribe;
  6. aislamiento entre juegos;
  7. un fichero existente válido se conserva al editar;
  8. un fichero inválido se rechaza con un mensaje claro y no se toca.

Sin Neo4j: la ingesta corre en dry-run (`driver=None`, `apply=False`).
"""
from __future__ import annotations

import html as htmlmod
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.routers import v3_review as v3_router
from app.services.v3_review import ReviewService

WS = "leyenda"
WS_T = "trudvang"
NOMBRE_L5R = "La leyenda de los cinco anillos"
PASSWORD = "P3_Juegos_Glosario_1234567890!"
AHORA = "2026-12-01T10:00:00Z"
NOTA_L5R = "La corte de la Grulla recibe hoy a los embajadores del norte.\n"
NOTA_TRUD = "Fenrir aulla en el bosque de los gigantes.\n"


def _propuesta(proposal_id: str, workspace: str, subject: str, resuelta: str | None = None) -> dict:
    episode = f"{subject} protege la ciudad de Bruma durante el invierno."
    literal = "protege la ciudad de Bruma"
    start = episode.index(literal)
    return {
        "proposal_id": proposal_id,
        "workspace": workspace,
        "source_id": f"source-{proposal_id}",
        "episode_id": f"episode-{proposal_id}",
        "episode_text": episode,
        "evidence": {"start": start, "end": start + len(literal), "literal_text": literal},
        "proposal": {
            "subject": subject, "predicate": "PROTECTS", "object": "Bruma",
            "direction": "SUBJECT_TO_OBJECT", "negated": False, "negation_kind": "NONE",
            "scope": "durante el invierno",
        },
        "engine_decision": {"decision": "REVIEW", "reason_codes": ["AMBIGUOUS_PREDICATE"]},
        "resolution": {"subject": resuelta, "object": None},
        "alternatives": {"predicates": [], "directions": []},
        "ontology": {"version": "p3-v1", "allowed_predicates": ["PROTECTS"]},
        "ontology_version": "p3-v1",
        "engine_version": "knowledge-v3-test",
        "provider_trace": [{"name": "rule-local"}],
        "metadata": {"reconciliation": {"support": []}},
    }


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.passwords import hash_password
    from app.config import get_settings

    boveda = tmp_path / "bovedas"
    (boveda / "l5r" / "compartido" / "lore").mkdir(parents=True)
    (boveda / "l5r" / "compartido" / "lore" / "corte.md").write_text(NOTA_L5R, encoding="utf-8")
    (boveda / "trudvang" / "compartido" / "lore").mkdir(parents=True)
    (boveda / "trudvang" / "compartido" / "lore" / "saga.md").write_text(NOTA_TRUD, encoding="utf-8")
    (boveda / "_plantilla").mkdir()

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

    propuestas = tmp_path / "proposals"
    propuestas.mkdir()
    (propuestas / "package.json").write_text(json.dumps({"items": [
        _propuesta("p-alias", WS, "Clan Grulla", "entity:clan-grulla"),
        _propuesta("p-nombre", WS, "Hotaru"),
        _propuesta("p-error", WS, "Clan Grulla", "entity:clan-grulla"),
        _propuesta("p-trud", WS_T, "Fenrir", "entity:fenrir"),
    ]}, ensure_ascii=False), encoding="utf-8")
    servicio = ReviewService(propuestas, tmp_path / "decisions.jsonl",
                             database_path=tmp_path / "review.sqlite3")
    monkeypatch.setattr(v3_router, "_service", lambda: servicio)

    usuarios = {}
    with auth_db.get_conn(db_path) as conn:
        for nombre, rol in (("jefa", "admin"), ("rev", "reviewer")):
            usuarios[nombre] = auth_db.create_user(
                conn, username=nombre, display_name=nombre,
                password_hash=hash_password(PASSWORD), role=rol,
            )

    from app.main import app

    yield {"app": app, "db": db_path, "usuarios": usuarios, "boveda": boveda,
           "servicio": servicio, "tmp": tmp_path}

    app.dependency_overrides.clear()
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Ayudantes
# ---------------------------------------------------------------------------

def _cliente(e, nombre: str) -> TestClient:
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.sessions import create_session

    with auth_db.get_conn(e["db"]) as conn:
        token, _ = create_session(conn, e["usuarios"][nombre])
    c = TestClient(e["app"], raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    return c


def _csrf_de(texto: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', texto)
    assert m, "la página no trae csrf_token"
    return htmlmod.unescape(m.group(1))


def _valor(texto: str, accion: str, campo: str) -> str:
    inicio = texto.index(f'action="{accion}"')
    m = re.compile(rf'name="{campo}"\s+value="([^"]*)"').search(texto, inicio)
    assert m, f"el formulario {accion} no trae {campo}"
    return htmlmod.unescape(m.group(1))


def _ruta(e, carpeta: str, nombre: str) -> Path:
    return e["boveda"] / carpeta / nombre


def _perfil(e, carpeta="l5r") -> Path:
    return _ruta(e, carpeta, "perfil-operador.json")


def _catalogo(e, carpeta="l5r") -> Path:
    return _ruta(e, carpeta, "catalogo-workspace.json")


def _alta(c, carpeta="l5r", nombre=NOMBRE_L5R, identificador=WS, confirmar=""):
    pagina = c.get("/admin/juegos")
    assert pagina.status_code == 200, pagina.text[:300]
    return c.post("/admin/juegos/nuevo", data={
        "carpeta": carpeta, "nombre": nombre, "identificador": identificador,
        "confirmar_identificador": confirmar, "csrf_token": _csrf_de(pagina.text),
    })


def _glosario(c, carpeta="l5r") -> str:
    r = c.get(f"/admin/juegos/glosario?juego={carpeta}")
    assert r.status_code == 200, r.text[:300]
    return r.text


def _guardar_entrada(c, nombre, tipo, alias="", entidad="", carpeta="l5r", huella=None):
    pagina = _glosario(c, carpeta)
    return c.post("/admin/juegos/glosario/entidad", data={
        "juego": carpeta, "entidad": entidad, "nombre": nombre, "tipo": tipo, "alias": alias,
        "huella": huella if huella is not None else _valor(
            pagina, "/admin/juegos/glosario/entidad", "huella"),
        "csrf_token": _csrf_de(pagina),
    })


def _entradas(e, carpeta="l5r") -> dict:
    datos = json.loads(_catalogo(e, carpeta).read_text(encoding="utf-8"))
    return {x["entity_id"]: x for x in datos["entities"]}


def _sembrar(e, proposal_id: str, workspace: str, correccion: dict) -> dict:
    servicio = e["servicio"]
    item = next(i for i in servicio.queue(workspace).items if i["proposal_id"] == proposal_id)
    servicio.record(
        proposal_id=proposal_id, workspace=workspace, reviewer="semilla",
        human_decision="CORRECT", request_id=f"semilla-{proposal_id}",
        correction=correccion, expected_proposal_hash=item["proposal_hash"],
    )
    valor = next(iter(correccion.values()))
    return next(c for c in servicio.glossary_candidates(workspace)
                if c["candidate_value"] == valor)


def _candidato(e, workspace: str, candidate_id: str) -> dict:
    return next(c for c in e["servicio"].glossary_candidates(workspace)
                if c["candidate_id"] == candidate_id)


def _incorporar(c, workspace, candidato, *, accion, juego="l5r", **campos):
    pagina = c.get("/admin/juegos/candidato", params={
        "workspace": workspace, "candidato": candidato["candidate_id"]})
    assert pagina.status_code == 200, pagina.text[:300]
    formulario = "/admin/juegos/candidato/incorporar"
    huella = (_valor(pagina.text, formulario, "huella")
              if f'action="{formulario}"' in pagina.text else "x:0:0:0")
    datos = {
        "workspace": workspace, "candidato": candidato["candidate_id"],
        "candidato_hash": candidato["candidate_hash"], "juego": juego, "accion": accion,
        "huella": huella, "csrf_token": _csrf_de(pagina.text),
        "entidad": "", "nombre": "", "tipo": "", "alias": "",
    }
    datos.update(campos)
    return c.post(formulario, data=datos)


def _eventos(e, tipo: str) -> list[dict]:
    from app.auth import db as auth_db

    with auth_db.get_conn(e["db"]) as conn:
        eventos = auth_db.list_audit_events(conn, event_type=tipo)
    return [json.loads(ev.metadata_json) for ev in eventos]


def _ingesta(e, etiqueta: str) -> dict:
    """La ingesta REAL de la nota de L5R, con el perfil y el catálogo que el
    catálogo de fuentes resuelve para ella (los mismos que el panel pondría en
    el trabajo)."""
    from app import sources_catalog
    from knowledge_v3.pipeline import ingest_cli

    fuentes, _rechazos = sources_catalog.listar_fuentes_boveda()
    fuente = next(f for f in fuentes if f.ruta.name == "corte.md")
    assert fuente.catalogo is not None, "la fuente no lleva el catálogo del juego"
    return ingest_cli.run_ingest(
        fuente.ruta,
        profile_path=fuente.perfil,
        catalog_path=fuente.catalogo,
        workspace=fuente.ambito.workspace,
        now=AHORA,
        ingested_at=AHORA,
        review_proposals_dir=e["tmp"] / f"propuestas-{etiqueta}",
    )


def _menciones(informe: dict) -> set:
    return {(m.get("surface"), (m.get("metadata") or {}).get("canonical_surface"))
            for m in informe["mentions"]}


# ---------------------------------------------------------------------------
# 1. Alta de juego
# ---------------------------------------------------------------------------

def test_alta_de_juego_crea_perfil_y_catalogo_que_el_motor_acepta(entorno):
    from app.authz import autoridad_workspace
    from app.auth import audit
    from knowledge_v3.contracts.game_profile import GameProfile

    e = entorno
    c = _cliente(e, "jefa")
    pagina = c.get("/admin/juegos")
    assert pagina.status_code == 200
    assert 'data-carpeta="l5r"' in pagina.text and 'data-carpeta="trudvang"' in pagina.text
    assert "_plantilla" not in pagina.text, "la plantilla no es un juego"
    # Se sugiere el identificador que la instalación ya usa.
    assert re.search(rf'name="identificador"[^>]*value="{WS}"', pagina.text), (
        "no se sugiere el identificador que ya usa la instalación")

    r = _alta(c)
    assert r.status_code == 303, r.text[:400]
    assert r.headers["location"] == "/admin/juegos/glosario?juego=l5r"

    perfil = json.loads(_perfil(e).read_text(encoding="utf-8"))
    GameProfile.from_dict(perfil, validate=True)
    assert perfil["workspace"] == WS
    assert perfil["metadata"]["label"] == NOMBRE_L5R
    assert json.loads(_catalogo(e).read_text(encoding="utf-8")) == {"workspace": WS, "entities": []}

    # La autoridad de workspace y el catálogo de fuentes ven el juego nuevo.
    autoridad = autoridad_workspace.resolver()
    assert autoridad.valor == WS and not autoridad.diverge
    from app import sources_catalog
    fuentes, _ = sources_catalog.listar_fuentes_boveda()
    assert [f.ambito.workspace for f in fuentes if f.ruta.name == "corte.md"] == [WS]

    eventos = _eventos(e, audit.GAME_REGISTERED)
    assert len(eventos) == 1
    assert eventos[0]["carpeta"] == "l5r" and eventos[0]["workspace"] == WS
    assert {d["documento"] for d in eventos[0]["documentos"]} == {
        "perfil-operador.json", "catalogo-workspace.json"}

    assert NOMBRE_L5R in _glosario(c)


def test_alta_no_pisa_un_juego_ni_repite_su_identificador_ni_inventa_carpetas(entorno):
    """M-5: un segundo juego SÍ se puede dar de alta (antes, `UnSoloJuego`).
    Lo que sigue sin poderse: pisar un juego, repetir el identificador de otro
    juego (N-4) o inventar carpetas."""
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    antes = _perfil(e).read_bytes()

    otra = _alta(c, carpeta="l5r", nombre="Otro nombre", identificador="otro")
    assert otra.status_code == 409
    assert "ya tiene perfil de juego" in otra.text
    assert _perfil(e).read_bytes() == antes

    repetido = _alta(c, carpeta="trudvang", nombre="Crónicas de Trudvang",
                     identificador=WS, confirmar="si")
    assert repetido.status_code == 409, (
        f"se dio de alta un juego con el identificador de otro: HTTP {repetido.status_code}")
    assert "ya declara el juego" in htmlmod.unescape(repetido.text)
    assert not _perfil(e, "trudvang").exists(), (
        "se dio de alta un juego con el identificador de otro")
    assert not _catalogo(e, "trudvang").exists()

    for carpeta in ("no-existe", "../fuera", "_plantilla"):
        r = _alta(c, carpeta=carpeta, nombre="X", identificador="x", confirmar="si")
        assert r.status_code == 404, (carpeta, r.status_code)
    assert sorted(p.name for p in e["boveda"].iterdir()) == ["_plantilla", "l5r", "trudvang"]
    assert not (e["boveda"] / "_plantilla" / "perfil-operador.json").exists()


def test_alta_de_un_segundo_juego_desde_la_web(entorno):
    """M-5: el segundo juego se da de alta por la web, con su propio
    identificador (que hay que confirmar: no se puede cambiar después), y la
    autoridad de workspace ve LOS DOS juegos, cada uno con su material."""
    from app import sources_catalog
    from app.auth import audit
    from app.authz import autoridad_workspace

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303

    pagina = c.get("/admin/juegos").text
    assert 'data-state="un-solo-juego"' not in pagina
    assert re.search(r'name="identificador"[^>]*value="trudvang"', pagina), (
        "para el segundo juego no se sugiere un identificador propio")

    sin_confirmar = _alta(c, carpeta="trudvang", nombre="Crónicas de Trudvang",
                          identificador=WS_T)
    assert sin_confirmar.status_code == 400 and "Marca la casilla" in htmlmod.unescape(
        sin_confirmar.text)
    assert not _perfil(e, "trudvang").exists()

    segundo = _alta(c, carpeta="trudvang", nombre="Crónicas de Trudvang",
                    identificador=WS_T, confirmar="si")
    assert segundo.status_code == 303, segundo.text[:400]
    assert json.loads(_perfil(e, "trudvang").read_text(encoding="utf-8"))["workspace"] == WS_T

    resuelta = autoridad_workspace.resolver()
    assert resuelta.juegos == tuple(sorted((WS, WS_T))), resuelta.diagnostico()
    assert resuelta.valor == WS and resuelta.resuelto and not resuelta.diverge
    fuentes, _ = sources_catalog.listar_fuentes_boveda()
    assert {f.ruta.name: f.ambito.workspace for f in fuentes} == {
        "corte.md": WS, "saga.md": WS_T}
    assert sorted(ev["workspace"] for ev in _eventos(e, audit.GAME_REGISTERED)) == sorted(
        [WS, WS_T])


def test_dos_carpetas_con_el_mismo_juego_se_rechazan_con_un_error_claro(entorno):
    """N-4: si la bóveda ya tiene dos carpetas que declaran el mismo juego
    (escritas a mano), la pantalla de juegos lo dice, y ninguna de las dos
    aporta material ni es un juego del despliegue."""
    from app import glosario_juego as gj
    from app import sources_catalog
    from app.authz import autoridad_workspace

    e = entorno
    for carpeta in ("l5r", "trudvang"):
        _perfil(e, carpeta).write_text(
            json.dumps(gj.perfil_nuevo(WS, NOMBRE_L5R), ensure_ascii=False), encoding="utf-8")

    c = _cliente(e, "jefa")
    pagina = htmlmod.unescape(c.get("/admin/juegos").text)
    assert 'data-state="juego-repetido"' in pagina
    assert "declaran el mismo juego" in pagina
    assert pagina.count("Juego repetido:") == 2

    resuelta = autoridad_workspace.resolver()
    assert WS not in resuelta.juegos and resuelta.juegos_duplicados == (WS,)
    fuentes, rechazos = sources_catalog.listar_fuentes_boveda()
    assert fuentes == []
    assert {r["ruta"] for r in rechazos if r["motivo"] == "JUEGO_REPETIDO"} == {"l5r", "trudvang"}

    r = c.get("/admin/juegos/glosario?juego=l5r")
    assert r.status_code == 409 and "mismo juego" in htmlmod.unescape(r.text)


def test_alta_valida_el_identificador_y_el_nombre(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    r = _alta(c, identificador="con espacios")
    assert r.status_code == 400 and "identificador" in r.text
    r = _alta(c, nombre="", identificador=WS)
    assert r.status_code == 400 and "obligatorio" in r.text
    r = _alta(c, nombre="LEYENDA", identificador=WS)
    assert r.status_code == 400 and "igual a su identificador" in r.text
    assert not _perfil(e).exists()


# ---------------------------------------------------------------------------
# 2. Edición del catálogo -> la siguiente ingesta usa el alias nuevo
# ---------------------------------------------------------------------------

def test_editar_el_glosario_y_la_siguiente_ingesta_usa_el_alias_nuevo(entorno):
    from app.auth import audit

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    r = _guardar_entrada(c, "Clan Grulla", "Faction")
    assert r.status_code == 303, r.text[:400]
    assert _entradas(e)["entity:clan-grulla"]["aliases"] == []

    antes = _ingesta(e, "antes")
    assert not any(s == "Grulla" for s, _ in _menciones(antes)), _menciones(antes)

    r = _guardar_entrada(c, "Clan Grulla", "Faction", alias="Grulla\nla Grulla del Este",
                         entidad="entity:clan-grulla")
    assert r.status_code == 303, r.text[:400]
    assert _entradas(e)["entity:clan-grulla"]["aliases"] == ["Grulla", "la Grulla del Este"]

    despues = _ingesta(e, "despues")
    assert ("Grulla", "Clan Grulla") in _menciones(despues), _menciones(despues)

    cambios = [ev["cambio"] for ev in _eventos(e, audit.GLOSSARY_UPDATED)]
    assert {"accion": "crear", "entity_id": "entity:clan-grulla"} in cambios
    assert {"accion": "editar", "entity_id": "entity:clan-grulla"} in cambios

    # Quitar una entrada también es editar el glosario.
    r = _guardar_entrada(c, "Doji Hotaru", "Character", alias="Hotaru")
    assert r.status_code == 303
    pagina = _glosario(c)
    r = c.post("/admin/juegos/glosario/entidad/borrar", data={
        "juego": "l5r", "entidad": "entity:doji-hotaru",
        "huella": _valor(pagina, "/admin/juegos/glosario/entidad/borrar", "huella"),
        "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 303
    assert "entity:doji-hotaru" not in _entradas(e)


def test_editar_el_perfil_nombre_y_titulos(entorno):
    from app.auth import audit

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    pagina = _glosario(c)
    antes = _perfil(e).read_bytes()
    # Una lista con un título repetido NO se recorta en silencio: se rechaza.
    r = c.post("/admin/juegos/glosario/perfil", data={
        "juego": "l5r", "nombre": "Rokugan", "titulos": "daimyo\nmagistrado\ndaimyo",
        "huella": _valor(pagina, "/admin/juegos/glosario/perfil", "huella"),
        "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 400 and "repetido" in r.text
    assert _perfil(e).read_bytes() == antes
    r = c.post("/admin/juegos/glosario/perfil", data={
        "juego": "l5r", "nombre": "Rokugan", "titulos": "daimyo\nmagistrado",
        "huella": _valor(pagina, "/admin/juegos/glosario/perfil", "huella"),
        "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 303, r.text[:400]
    perfil = json.loads(_perfil(e).read_text(encoding="utf-8"))
    assert perfil["metadata"]["label"] == "Rokugan"
    assert perfil["titles"] == ["daimyo", "magistrado"]
    evento = _eventos(e, audit.GAME_PROFILE_UPDATED)[0]
    assert evento["nombre_antes"] == NOMBRE_L5R and evento["nombre_despues"] == "Rokugan"


def test_un_nombre_no_puede_senalar_dos_entradas(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction", alias="Grulla").status_code == 303
    antes = _catalogo(e).read_bytes()
    r = _guardar_entrada(c, "Grulla", "Character")
    assert r.status_code == 400
    assert "ya es el nombre o un alias de «Clan Grulla»" in htmlmod.unescape(r.text)
    r = _guardar_entrada(c, "Kakita", "Tipo inventado")
    assert r.status_code == 400 and "Elige un tipo" in r.text
    assert _catalogo(e).read_bytes() == antes


# ---------------------------------------------------------------------------
# 3. Candidatos de glosario: incorporar y descartar
# ---------------------------------------------------------------------------

def test_promover_un_candidato_como_alias_lo_ve_la_siguiente_ingesta(entorno):
    from app.auth import audit

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    candidato = _sembrar(e, "p-alias", WS, {"subject_alias": "Grulla"})
    assert candidato["status"] == "PROPOSED"

    lista = c.get(f"/v3/review/glossary-candidates?workspace={WS}")
    assert lista.status_code == 200
    assert "/admin/juegos/candidato?" in lista.text, "el administrador no tiene la acción"

    pagina = c.get("/admin/juegos/candidato", params={
        "workspace": WS, "candidato": candidato["candidate_id"]})
    assert pagina.status_code == 200
    assert 'value="entity:clan-grulla" selected' in pagina.text, "no sugiere la entrada resuelta"

    r = _incorporar(c, WS, candidato, accion="alias", entidad="entity:clan-grulla")
    assert r.status_code == 303, r.text[:400]
    assert r.headers["location"] == f"/v3/review/glossary-candidates?workspace={WS}"
    assert "Grulla" in _entradas(e)["entity:clan-grulla"]["aliases"]

    resuelto = _candidato(e, WS, candidato["candidate_id"])
    assert resuelto["status"] == "PROMOTED"
    assert resuelto["resolution"]["entity_id"] == "entity:clan-grulla"
    assert resuelto["resolution"]["by"] == "jefa"
    assert "Incorporado al glosario" in c.get(
        f"/v3/review/glossary-candidates?workspace={WS}").text
    evento = _eventos(e, audit.GLOSSARY_CANDIDATE_PROMOTED)[0]
    assert evento["candidate_id"] == candidato["candidate_id"] and evento["carpeta"] == "l5r"
    store_eventos = e["servicio"].store.audit_events(WS)
    assert any(ev["event_type"] == "GLOSSARY_CANDIDATE_PROMOTED" for ev in store_eventos)

    assert ("Grulla", "Clan Grulla") in _menciones(_ingesta(e, "promovido"))

    # Decidir dos veces no vuelve a escribir.
    antes = _catalogo(e).read_bytes()
    otra = _incorporar(c, WS, candidato, accion="alias", entidad="entity:clan-grulla")
    assert otra.status_code == 409
    assert _catalogo(e).read_bytes() == antes


def test_promover_un_candidato_como_entrada_nueva(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    candidato = _sembrar(e, "p-nombre", WS, {"subject_canonical_name": "Doji Hotaru"})
    assert candidato["candidate_type"] == "CANONICAL_TERM_CANDIDATE"
    r = _incorporar(c, WS, candidato, accion="nueva", nombre="Doji Hotaru",
                    tipo="Character", alias="Hotaru")
    assert r.status_code == 303, r.text[:400]
    entrada = _entradas(e)["entity:doji-hotaru"]
    assert entrada["type"] == "Character" and entrada["aliases"] == ["Hotaru"]
    assert _candidato(e, WS, candidato["candidate_id"])["status"] == "PROMOTED"


def test_descartar_un_candidato_y_un_error_de_transcripcion_no_es_un_alias(entorno):
    from app.auth import audit

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    candidato = _sembrar(e, "p-error", WS, {"misrecognition": "Gruya"})
    antes = _catalogo(e).read_bytes()

    r = _incorporar(c, WS, candidato, accion="alias", entidad="entity:clan-grulla")
    assert r.status_code == 400 and "sólo se puede descartar" in r.text
    assert _catalogo(e).read_bytes() == antes

    pagina = c.get("/admin/juegos/candidato", params={
        "workspace": WS, "candidato": candidato["candidate_id"]})
    r = c.post("/admin/juegos/candidato/descartar", data={
        "workspace": WS, "candidato": candidato["candidate_id"],
        "candidato_hash": candidato["candidate_hash"], "motivo": "es una errata del audio",
        "csrf_token": _csrf_de(pagina.text),
    })
    assert r.status_code == 303, r.text[:400]
    resuelto = _candidato(e, WS, candidato["candidate_id"])
    assert resuelto["status"] == "DISCARDED"
    assert resuelto["resolution"]["reason"] == "es una errata del audio"
    assert _catalogo(e).read_bytes() == antes
    assert _eventos(e, audit.GLOSSARY_CANDIDATE_DISCARDED)[0]["candidate_id"] == candidato["candidate_id"]
    assert "Descartado" in c.get(f"/v3/review/glossary-candidates?workspace={WS}").text


# ---------------------------------------------------------------------------
# 4. Escritura atómica y concurrencia
# ---------------------------------------------------------------------------

def test_escritura_atomica_con_copia_de_la_version_anterior(entorno):
    from app import sources_catalog

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    anterior = _catalogo(e).read_bytes()
    inodo = _catalogo(e).stat().st_ino

    assert _guardar_entrada(c, "Doji Hotaru", "Character").status_code == 303
    copia = e["boveda"] / "l5r" / ".catalogo-workspace.json.s9k-anterior"
    assert copia.read_bytes() == anterior, "la copia no es la versión anterior, byte a byte"
    assert _catalogo(e).stat().st_ino != inodo, "no se publicó por rename"
    restos = [p.name for p in (e["boveda"] / "l5r").iterdir() if p.name.startswith(".s9k-probe-")]
    assert restos == []
    _fuentes, rechazos = sources_catalog.listar_fuentes_boveda()
    assert not any("s9k-anterior" in r["ruta"] for r in rechazos), rechazos


def test_un_fallo_a_mitad_de_la_escritura_no_corrompe_el_glosario(entorno, monkeypatch):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    antes = _catalogo(e).read_bytes()
    pagina = _glosario(c)

    real = os.replace

    def _replace_que_falla(origen, destino, *a, **k):
        if str(destino).endswith(os.sep + "catalogo-workspace.json"):
            raise OSError(28, "No space left on device")
        return real(origen, destino, *a, **k)

    monkeypatch.setattr(os, "replace", _replace_que_falla)
    r = c.post("/admin/juegos/glosario/entidad", data={
        "juego": "l5r", "entidad": "", "nombre": "Doji Hotaru", "tipo": "Character", "alias": "",
        "huella": _valor(pagina, "/admin/juegos/glosario/entidad", "huella"),
        "csrf_token": _csrf_de(pagina),
    })
    monkeypatch.setattr(os, "replace", real)
    assert r.status_code == 409, r.text[:400]
    assert _catalogo(e).read_bytes() == antes
    restos = [p.name for p in (e["boveda"] / "l5r").iterdir() if p.name.startswith(".s9k-probe-")]
    assert restos == [], restos


def test_conflicto_de_concurrencia_no_pisa_lo_que_otro_escribio(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    pagina = _glosario(c)
    huella_vieja = _valor(pagina, "/admin/juegos/glosario/entidad", "huella")

    ajeno = {"workspace": WS, "entities": [
        {"entity_id": "entity:kakita", "type": "Character", "name": "Kakita", "aliases": []}]}
    _catalogo(e).write_text(json.dumps(ajeno, ensure_ascii=False), encoding="utf-8")
    ajeno_bytes = _catalogo(e).read_bytes()

    r = _guardar_entrada(c, "Doji Hotaru", "Character", huella=huella_vieja)
    assert r.status_code == 409
    assert "Alguien ha cambiado" in r.text
    assert _catalogo(e).read_bytes() == ajeno_bytes, "se pisó lo que escribió otro"

    # El perfil, igual.
    huella_perfil = _valor(pagina, "/admin/juegos/glosario/perfil", "huella")
    perfil = json.loads(_perfil(e).read_text(encoding="utf-8"))
    perfil["titles"] = ["shogun"]
    _perfil(e).write_text(json.dumps(perfil, ensure_ascii=False), encoding="utf-8")
    perfil_bytes = _perfil(e).read_bytes()
    r = c.post("/admin/juegos/glosario/perfil", data={
        "juego": "l5r", "nombre": "Otro", "titulos": "", "huella": huella_perfil,
        "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 409
    assert _perfil(e).read_bytes() == perfil_bytes


# ---------------------------------------------------------------------------
# 5. Un no administrador no escribe
# ---------------------------------------------------------------------------

def test_un_revisor_ve_los_candidatos_pero_no_escribe(entorno):
    e = entorno
    jefa = _cliente(e, "jefa")
    assert _alta(jefa).status_code == 303
    assert _guardar_entrada(jefa, "Clan Grulla", "Faction").status_code == 303
    candidato = _sembrar(e, "p-alias", WS, {"subject_alias": "Grulla"})
    perfil, catalogo = _perfil(e).read_bytes(), _catalogo(e).read_bytes()

    rev = _cliente(e, "rev")
    lista = rev.get(f"/v3/review/glossary-candidates?workspace={WS}")
    assert lista.status_code == 200
    assert "Grulla" in lista.text
    assert "/admin/juegos/candidato" not in lista.text, "un revisor no decide"
    assert 'data-nav="glossary_candidates"' in lista.text
    assert 'data-nav="admin_juegos"' not in lista.text

    datos = {"csrf_token": "x", "juego": "l5r", "carpeta": "trudvang", "nombre": "X",
             "identificador": "x", "entidad": "", "tipo": "Faction", "alias": "", "titulos": "",
             "huella": "x:0:0:0", "workspace": WS, "candidato": candidato["candidate_id"],
             "candidato_hash": candidato["candidate_hash"], "accion": "alias", "motivo": ""}
    assert rev.get("/admin/juegos").status_code == 403
    assert rev.get("/admin/juegos/glosario?juego=l5r").status_code == 403
    for ruta in ("/admin/juegos/nuevo", "/admin/juegos/glosario/perfil",
                 "/admin/juegos/glosario/entidad", "/admin/juegos/glosario/entidad/borrar",
                 "/admin/juegos/candidato/incorporar", "/admin/juegos/candidato/descartar"):
        assert rev.post(ruta, data=datos).status_code == 403, ruta
    assert _perfil(e).read_bytes() == perfil and _catalogo(e).read_bytes() == catalogo
    assert not _perfil(e, "trudvang").exists()
    assert _candidato(e, WS, candidato["candidate_id"])["status"] == "PROPOSED"

    # Y el administrador sí tiene los dos enlaces en el menú.
    menu = jefa.get("/admin/juegos").text
    assert 'data-nav="admin_juegos"' in menu and 'data-nav="glossary_candidates"' in menu


# ---------------------------------------------------------------------------
# 6. Aislamiento entre juegos
# ---------------------------------------------------------------------------

def test_un_juego_no_ve_ni_edita_el_glosario_de_otro(entorno):
    from app import glosario_juego as gj

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    # Trudvang ya existía, escrito a mano en la bóveda.
    _perfil(e, "trudvang").write_text(
        json.dumps(gj.perfil_nuevo(WS_T, "Trudvang"), ensure_ascii=False), encoding="utf-8")
    _catalogo(e, "trudvang").write_text(json.dumps({"workspace": WS_T, "entities": [
        {"entity_id": "entity:fenrir", "type": "Character", "name": "Fenrir", "aliases": []},
    ]}, ensure_ascii=False), encoding="utf-8")
    trud = _catalogo(e, "trudvang").read_bytes()

    assert _guardar_entrada(c, "Kakita Ryoku", "Character").status_code == 303
    assert _catalogo(e, "trudvang").read_bytes() == trud
    assert "Kakita Ryoku" not in _glosario(c, "trudvang")
    assert "Fenrir" not in _glosario(c, "l5r")

    de_l5r = _sembrar(e, "p-alias", WS, {"subject_alias": "Grulla"})
    l5r = _catalogo(e).read_bytes()
    r = _incorporar(c, WS, de_l5r, accion="alias", juego="trudvang", entidad="entity:fenrir")
    assert r.status_code == 400 and "no se puede incorporar al glosario de otro juego" in r.text
    assert _catalogo(e).read_bytes() == l5r and _catalogo(e, "trudvang").read_bytes() == trud
    assert _candidato(e, WS, de_l5r["candidate_id"])["status"] == "PROPOSED"

    de_trud = _sembrar(e, "p-trud", WS_T, {"subject_alias": "Lobo Gris"})
    pagina = c.get("/admin/juegos/candidato", params={
        "workspace": WS_T, "candidato": de_trud["candidate_id"]})
    assert pagina.status_code == 200
    assert "Fenrir" in pagina.text and "Clan Grulla" not in pagina.text
    r = _incorporar(c, WS_T, de_trud, accion="alias", juego="trudvang", entidad="entity:fenrir")
    assert r.status_code == 303, r.text[:400]
    assert _entradas(e, "trudvang")["entity:fenrir"]["aliases"] == ["Lobo Gris"]
    assert _catalogo(e).read_bytes() == l5r


# ---------------------------------------------------------------------------
# 7. Un fichero existente válido se conserva; 8. uno inválido se rechaza
# ---------------------------------------------------------------------------

def _ejemplo(nombre: str) -> dict:
    raiz = Path(__file__).resolve().parents[2] / "examples" / "ingesta-v3"
    return json.loads((raiz / nombre).read_text(encoding="utf-8"))


def test_un_perfil_y_un_catalogo_existentes_se_conservan_al_editar(entorno):
    e = entorno
    perfil = _ejemplo("perfil-operador.json")
    perfil["workspace"] = WS
    perfil["source_asset_id"] = f"profile:{WS}"
    catalogo = _ejemplo("catalogo-workspace.json")
    catalogo["workspace"] = WS
    _perfil(e).write_text(json.dumps(perfil, ensure_ascii=False), encoding="utf-8")
    _catalogo(e).write_text(json.dumps(catalogo, ensure_ascii=False), encoding="utf-8")

    c = _cliente(e, "jefa")
    pagina = c.get("/admin/juegos").text
    assert "Dado de alta" in pagina and "Sin dar de alta" in pagina

    r = _guardar_entrada(c, "Sela Marrec", "Character", alias="Sela\nla Maestra",
                         entidad="entity:sela-marrec")
    assert r.status_code == 303, r.text[:400]
    nuevo = json.loads(_catalogo(e).read_text(encoding="utf-8"))
    assert nuevo["comentario"] == catalogo["comentario"]
    assert nuevo["workspace"] == WS
    por_id = {x["entity_id"]: x for x in nuevo["entities"]}
    for original in catalogo["entities"]:
        if original["entity_id"] != "entity:sela-marrec":
            assert por_id[original["entity_id"]] == original
    assert por_id["entity:sela-marrec"]["aliases"] == ["Sela", "la Maestra"]
    assert por_id["entity:bren-halloway"]["provisional"] is True

    pagina = _glosario(c)
    r = c.post("/admin/juegos/glosario/perfil", data={
        "juego": "l5r", "nombre": "Cofradía", "titulos": "magistrado\nsenescal",
        "huella": _valor(pagina, "/admin/juegos/glosario/perfil", "huella"),
        "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 303, r.text[:400]
    tras = json.loads(_perfil(e).read_text(encoding="utf-8"))
    for clave, valor in perfil.items():
        if clave not in ("titles", "metadata"):
            assert tras[clave] == valor, clave
    assert tras["titles"] == ["magistrado", "senescal"]
    assert tras["metadata"] == {"label": "Cofradía"}


def test_un_catalogo_invalido_se_rechaza_con_mensaje_claro_y_no_se_toca(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303

    for roto in (b"{ esto no es json", json.dumps({"workspace": WS, "entities": [
            {"entity_id": "entity:x", "name": "Sin tipo"}]}).encode("utf-8")):
        _catalogo(e).write_bytes(roto)
        pagina = _glosario(c)
        assert 'data-state="glosario-no-editable"' in pagina
        assert 'action="/admin/juegos/glosario/entidad"' not in pagina
        from app import vault_writer
        _bytes, huella = vault_writer.leer_documento_de_juego(_catalogo(e))
        r = c.post("/admin/juegos/glosario/entidad", data={
            "juego": "l5r", "entidad": "", "nombre": "Doji Hotaru", "tipo": "Character",
            "alias": "", "huella": huella.a_texto(), "csrf_token": _csrf_de(pagina),
        })
        assert r.status_code == 422, r.status_code
        assert "no se puede editar desde aquí" in r.text
        assert _catalogo(e).read_bytes() == roto
    assert not (e["boveda"] / "l5r" / ".catalogo-workspace.json.s9k-anterior").exists()


def test_un_perfil_invalido_se_rechaza_con_mensaje_claro_y_no_se_toca(entorno):
    e = entorno
    roto = json.dumps({"contract_id": "game-profile/v3-internal-v1", "workspace": WS,
                       "campo_que_no_existe": 1}).encode("utf-8")
    _perfil(e).write_bytes(roto)
    c = _cliente(e, "jefa")
    pagina = c.get("/admin/juegos").text
    assert "Perfil con errores" in pagina
    r = c.get("/admin/juegos/glosario?juego=l5r")
    assert r.status_code == 422 and "no es válido" in r.text
    # En lenguaje de producto: ni el texto crudo del contrato ni sus claves.
    for crudo in ("game-profile", "campo_que_no_existe", "V3ContractError", "campos desconocidos"):
        assert crudo not in r.text and crudo not in pagina, crudo
    r = c.post("/admin/juegos/glosario/perfil", data={
        "juego": "l5r", "nombre": "Rokugan", "titulos": "", "huella": "x:0:0:0",
        "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 422
    assert "Corrígelo en la bóveda" in r.text
    assert _perfil(e).read_bytes() == roto
    # Tampoco se puede «dar de alta» encima.
    r = _alta(c)
    assert r.status_code == 409 and _perfil(e).read_bytes() == roto


# ---------------------------------------------------------------------------
# La autoridad de escritura, sin HTTP
# ---------------------------------------------------------------------------

def test_el_escritor_de_documentos_de_juego_solo_escribe_lo_suyo_y_sin_pisar(entorno):
    from app import vault_writer

    e = entorno
    carpeta = e["boveda"] / "l5r"
    with pytest.raises(vault_writer.RutaNoSeguraError):
        vault_writer.escribir_documento_de_juego(
            carpeta, "otro.json", {}, vault_writer.huella_ausente(), validar=lambda d: None)
    with pytest.raises(vault_writer.EntradaInvalidaError):
        vault_writer.escribir_documento_de_juego(
            carpeta, "catalogo-workspace.json", {"entities": "no"},
            vault_writer.huella_ausente(), validar=lambda d: "Catálogo no válido.")
    assert not _catalogo(e).exists()

    res = vault_writer.escribir_documento_de_juego(
        carpeta, "catalogo-workspace.json", {"entities": []},
        vault_writer.huella_ausente(), validar=lambda d: None)
    assert res.sha_antes is None and not res.copia_anterior
    with pytest.raises(vault_writer.ConflictoEscrituraError):
        vault_writer.escribir_documento_de_juego(
            carpeta, "catalogo-workspace.json", {"entities": [1]},
            vault_writer.huella_ausente(), validar=lambda d: None)
    _bytes, huella = vault_writer.leer_documento_de_juego(_catalogo(e))
    igual = vault_writer.escribir_documento_de_juego(
        carpeta, "catalogo-workspace.json", {"entities": []}, huella, validar=lambda d: None)
    assert igual.sin_cambios and not (carpeta / ".catalogo-workspace.json.s9k-anterior").exists()


def test_la_plantilla_del_perfil_no_diverge_de_la_del_operador_y_es_valida():
    from app import glosario_juego as gj
    from knowledge_v3.contracts.game_profile import GameProfile

    ejemplo = _ejemplo("perfil-operador.json")
    nuevo = gj.perfil_nuevo("juego-x", "Juego X")
    GameProfile.from_dict(nuevo, validate=True)
    for clave in ("contract_id", "contract_version", "provider_trace", "produced_by_step",
                  "profile_id", "profile_version", "core_ontology_version", "entity_types",
                  "predicates", "source_priorities"):
        assert nuevo[clave] == ejemplo[clave], clave
    for vacia in ("aliases", "titles", "factions", "calendars", "identity_rules",
                  "ambiguous_terms", "evaluation_examples"):
        assert nuevo[vacia] == [], vacia


# ===========================================================================
# Segunda ronda (revisión de #304): P2 y P3
# ===========================================================================

def _perfil_en_disco(e, carpeta, datos):
    _perfil(e, carpeta).write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


def test_dos_altas_simultaneas_no_pasan_las_dos(entorno, monkeypatch):
    """P2.1(a): sin cerrojo global, las dos altas pasaban la comprobación
    antes de que ninguna escribiera. M-5: con varios juegos permitidos, lo que
    el cerrojo impide es que dos altas SIMULTÁNEAS con el MISMO identificador
    pasen las dos la comprobación de «nadie declara ya este juego» y dejen dos
    carpetas con el mismo juego (N-4)."""
    import threading
    import time

    from app import glosario_juego as gj

    e = entorno
    original = gj.guardar_perfil

    def _lento(*a, **k):
        time.sleep(0.5)
        return original(*a, **k)

    monkeypatch.setattr(gj, "guardar_perfil", _lento)
    resultados = {}

    def _alta_directa(carpeta):
        try:
            gj.dar_de_alta(carpeta, "Juego " + carpeta, WS,
                           declarado_por_despliegue=WS, confirmar_nuevo=True)
            resultados[carpeta] = "alta"
        except gj.JuegoYaDeclarado:
            resultados[carpeta] = "rechazada"

    hilos = [threading.Thread(target=_alta_directa, args=(c,)) for c in ("l5r", "trudvang")]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(30)
    assert sorted(resultados.values()) == ["alta", "rechazada"], resultados
    perfiles = [c for c in ("l5r", "trudvang") if _perfil(e, c).exists()]
    assert len(perfiles) == 1, perfiles


def test_un_perfil_roto_en_otra_carpeta_tambien_cierra_el_alta(entorno):
    """P2.1(b): un perfil inválido o a medio sincronizar en otra carpeta cuenta.

    M-5: ya no porque haya «otro juego» (se admiten varios), sino porque no se
    sabe QUÉ juego declara: podría ser el mismo que se va a dar de alta, y dos
    carpetas con el mismo juego dejarían las dos fuera de servicio (N-4).
    Decisión conservadora: se rechaza hasta que se corrija."""
    e = entorno
    _perfil(e, "trudvang").write_bytes(b'{"workspace": "trudv')
    c = _cliente(e, "jefa")
    pagina = c.get("/admin/juegos").text
    assert 'action="/admin/juegos/nuevo"' not in pagina, "se ofrece un alta que se rechazaría"
    assert 'data-state="alta-cerrada-perfil-ilegible"' in pagina
    r = _alta(c)
    assert r.status_code == 409 and "no se puede leer" in htmlmod.unescape(r.text)
    assert "trudvang" in r.text
    assert not _perfil(e).exists() and not _catalogo(e).exists()


def test_el_identificador_es_el_del_despliegue(entorno):
    """P2.2: con un identificador distinto del que declara el despliegue, el
    perfil cambiaría el ámbito de todo el producto (DIVERGENT)."""
    e = entorno
    c = _cliente(e, "jefa")
    pagina = c.get("/admin/juegos").text
    assert re.search(rf'type="hidden" name="identificador" value="{WS}"', pagina), (
        "el identificador del despliegue no viene fijado en el formulario")
    # Se envía, pero no se pinta: no hace falta para dar de alta.
    assert f"<code>{WS}</code>" not in pagina
    r = _alta(c, identificador="otro-juego")
    assert r.status_code == 400 and "el que ya usa esta instalación" in r.text
    assert not _perfil(e).exists()


def test_sin_identificador_en_el_despliegue_hay_que_confirmar_uno_nuevo(entorno, monkeypatch):
    from app.authz import autoridad_workspace
    from app.config import get_settings

    e = entorno
    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", "")
    get_settings.cache_clear()
    assert autoridad_workspace.declaracion_de_entorno() == ""
    c = _cliente(e, "jefa")
    pagina = c.get("/admin/juegos").text
    assert 'name="confirmar_identificador"' in pagina
    r = _alta(c, identificador="rokugan")
    assert r.status_code == 400 and "Marca la casilla" in r.text
    assert not _perfil(e).exists()
    r = _alta(c, identificador="rokugan", confirmar="si")
    assert r.status_code == 303, r.text[:300]
    assert json.loads(_perfil(e).read_text(encoding="utf-8"))["workspace"] == "rokugan"
    get_settings.cache_clear()


def test_promocion_a_medias_lo_dice_y_queda_auditada(entorno, monkeypatch):
    """P2.3: si el glosario se escribe y luego no se puede marcar el candidato,
    la respuesta lo dice tal cual y la escritura queda en la auditoría."""
    from app.auth import audit
    from app.services import v3_review_store

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    candidato = _sembrar(e, "p-alias", WS, {"subject_alias": "Grulla"})

    def _falla(self, *a, **k):
        raise v3_review_store.GlossaryCandidateAlreadyResolved("PROMOTED")

    monkeypatch.setattr(v3_review_store.SQLiteReviewStore, "resolve_glossary_candidate", _falla)
    r = _incorporar(c, WS, candidato, accion="alias", entidad="entity:clan-grulla")
    assert r.status_code == 409, r.text[:300]
    texto = htmlmod.unescape(r.text)
    assert "SÍ se ha actualizado" in texto and "No se ha cambiado nada" not in texto
    assert "Grulla" in _entradas(e)["entity:clan-grulla"]["aliases"]
    cambios = [ev["cambio"] for ev in _eventos(e, audit.GLOSSARY_UPDATED)]
    assert any(cb.get("accion") == "incorporar_candidato"
               and cb.get("candidate_id") == candidato["candidate_id"] for cb in cambios), cambios
    assert _eventos(e, audit.GLOSSARY_CANDIDATE_PROMOTED) == []


def test_una_entrada_nueva_tiene_que_contener_lo_propuesto(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    candidato = _sembrar(e, "p-nombre", WS, {"subject_canonical_name": "Doji Hotaru"})
    antes = _catalogo(e).read_bytes()
    r = _incorporar(c, WS, candidato, accion="nueva", nombre="Kakita Ryoku", tipo="Character")
    assert r.status_code == 400 and "tiene que incluir" in r.text
    assert _catalogo(e).read_bytes() == antes
    assert _candidato(e, WS, candidato["candidate_id"])["status"] == "PROPOSED"


def test_editar_una_entrada_conserva_su_tipo_aunque_el_perfil_no_lo_ofrezca(entorno):
    """P2.4: antes el `<select>` sin el tipo actual mandaba «Personaje»."""
    from app import glosario_juego as gj

    e = entorno
    perfil = gj.perfil_nuevo(WS, NOMBRE_L5R)
    perfil["entity_types"] = [t for t in perfil["entity_types"] if t != "Object"]
    perfil["predicates"] = [p for p in perfil["predicates"]
                            if "Object" not in p["domain"] + p["range"]]
    _perfil_en_disco(e, "l5r", perfil)
    _catalogo(e).write_text(json.dumps({"workspace": WS, "entities": [
        {"entity_id": "entity:katana", "type": "Object", "name": "Katana de Doji", "aliases": []},
    ]}, ensure_ascii=False), encoding="utf-8")
    c = _cliente(e, "jefa")
    pagina = _glosario(c)
    assert '<option value="Object" selected>' in pagina, "el tipo actual no viene preseleccionado"
    r = _guardar_entrada(c, "Katana de Doji", "Object", alias="la katana",
                         entidad="entity:katana")
    assert r.status_code == 303, r.text[:300]
    assert _entradas(e)["entity:katana"]["type"] == "Object"
    r = _guardar_entrada(c, "Katana de Doji", "", alias="la katana\nla hoja",
                         entidad="entity:katana")
    assert r.status_code == 303, r.text[:300]
    assert _entradas(e)["entity:katana"]["type"] == "Object"
    assert _entradas(e)["entity:katana"]["aliases"] == ["la katana", "la hoja"]


def test_los_alias_no_se_reescriben_en_silencio(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    antes = _catalogo(e).read_bytes()
    r = _guardar_entrada(c, "Clan Grulla", "Faction", alias="Grulla\ngrulla")
    assert r.status_code == 400 and "repetido" in r.text
    r = _guardar_entrada(c, "Clan Grulla", "Faction", alias="clan grulla")
    assert r.status_code == 400 and "ya es el nombre" in r.text
    assert _catalogo(e).read_bytes() == antes
    assert _guardar_entrada(c, "Clan Grulla", "Faction", alias="la  Grulla").status_code == 303
    assert _entradas(e)["entity:clan-grulla"]["aliases"] == ["la  Grulla"]


def _modo(ruta: Path) -> int:
    import stat as stat_mod

    return stat_mod.S_IMODE(ruta.stat().st_mode)


def test_los_ficheros_nuevos_nacen_legibles_por_el_operador(entorno):
    """P2.5: con la UMask=0077 del servicio nacían 0600. Carpeta del modelo
    «dueño» (0755) -> 0644."""
    e = entorno
    (e["boveda"] / "l5r").chmod(0o755)
    c = _cliente(e, "jefa")
    previa = os.umask(0o077)
    try:
        assert _alta(c).status_code == 303
    finally:
        os.umask(previa)
    assert _modo(_perfil(e)) == 0o644
    assert _modo(_catalogo(e)) == 0o644


def test_en_una_carpeta_de_grupo_nacen_0664(entorno):
    """Carpeta del modelo «grupo del servicio» (2775) -> 0664."""
    e = entorno
    (e["boveda"] / "l5r").chmod(0o2775)
    c = _cliente(e, "jefa")
    previa = os.umask(0o077)
    try:
        assert _alta(c).status_code == 303
    finally:
        os.umask(previa)
    assert _modo(_perfil(e)) == 0o664
    assert _modo(_catalogo(e)) == 0o664


def test_un_glosario_ilegible_o_que_es_un_enlace_no_da_500_ni_se_sigue(entorno, tmp_path):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    _catalogo(e).unlink()
    _catalogo(e).mkdir()
    pagina = _glosario(c)
    assert 'data-state="glosario-no-editable"' in pagina and "no se puede leer" in pagina
    _catalogo(e).rmdir()
    fuera = tmp_path / "fuera.json"
    fuera.write_text(json.dumps({"entities": [
        {"entity_id": "entity:x", "type": "Character", "name": "SECRETO-FUERA"}]}), encoding="utf-8")
    _catalogo(e).symlink_to(fuera)
    pagina = _glosario(c)
    assert "enlace simbólico" in pagina and "SECRETO-FUERA" not in pagina
    r = c.post("/admin/juegos/glosario/entidad", data={
        "juego": "l5r", "entidad": "", "nombre": "Doji Hotaru", "tipo": "Character", "alias": "",
        "huella": "x:0:0:0", "csrf_token": _csrf_de(pagina),
    })
    assert r.status_code == 422
    assert "SECRETO-FUERA" in fuera.read_text(encoding="utf-8")
    assert "Doji" not in fuera.read_text(encoding="utf-8")


def test_se_conserva_el_original_del_operador_ademas_de_la_ultima_version(entorno):
    e = entorno
    operador = json.dumps({"workspace": WS, "comentario": "del operador", "entities": []},
                          ensure_ascii=False).encode("utf-8")
    _catalogo(e).write_bytes(operador)
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _catalogo(e).read_bytes() == operador, "el alta no respeta un catálogo existente"
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    tras_primera = _catalogo(e).read_bytes()
    assert _guardar_entrada(c, "Doji Hotaru", "Character").status_code == 303
    carpeta = e["boveda"] / "l5r"
    assert (carpeta / ".catalogo-workspace.json.s9k-original").read_bytes() == operador
    assert (carpeta / ".catalogo-workspace.json.s9k-anterior").read_bytes() == tras_primera


def test_el_destino_no_cachea_un_fallo(tmp_path, monkeypatch):
    from app import vault_writer

    carpeta = tmp_path / "juego"
    carpeta.mkdir()
    real = vault_writer._probar_destino
    respuestas = iter([(False, "carpeta sin permisos")])
    monkeypatch.setattr(vault_writer, "_probar_destino",
                        lambda d: next(respuestas, None) or real(d))
    assert vault_writer.destino_admite_escritura_segura(carpeta) == (False, "carpeta sin permisos")
    assert vault_writer.destino_admite_escritura_segura(carpeta)[0] is True


def test_un_respaldo_pendiente_se_dice_como_tal(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    respaldo = e["boveda"] / "l5r" / ".catalogo-workspace.json.s9k-respaldo"
    respaldo.write_text("no es un sobre de respaldo", encoding="utf-8")
    antes = _catalogo(e).read_bytes()
    r = _guardar_entrada(c, "Clan Grulla", "Faction")
    assert r.status_code == 409
    assert "se interrumpió" in r.text and "Alguien ha cambiado" not in r.text
    assert _catalogo(e).read_bytes() == antes


def test_sin_boveda_la_pantalla_habla_en_lenguaje_de_producto(entorno, monkeypatch):
    monkeypatch.delenv("S9K_VAULT_ROOT", raising=False)
    c = _cliente(entorno, "jefa")
    r = c.get("/admin/juegos")
    assert r.status_code == 200
    assert "bóveda de juegos" in r.text and "S9K_VAULT_ROOT" not in r.text


def test_un_glosario_del_operador_de_otro_dueno_se_escribe_en_el_sitio(entorno, monkeypatch):
    """El camino REAL en producción: el fichero es del operador (otro dueño) y
    escribible por el grupo. Se escribe EN EL SITIO —mismo inodo— con respaldo
    previo, no por rename."""
    from app import vault_writer

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    inodo = _catalogo(e).stat().st_ino
    anterior = _catalogo(e).read_bytes()
    monkeypatch.setattr(vault_writer, "_es_del_proceso", lambda st: False)
    assert _guardar_entrada(c, "Doji Hotaru", "Character").status_code == 303
    assert _catalogo(e).stat().st_ino == inodo, "no se escribió en el sitio"
    assert "entity:doji-hotaru" in _entradas(e)
    carpeta = e["boveda"] / "l5r"
    assert not list(carpeta.glob("*.s9k-respaldo")), "quedó un respaldo"
    assert (carpeta / ".catalogo-workspace.json.s9k-anterior").read_bytes() == anterior


def test_la_segunda_comprobacion_de_huella_no_pisa(entorno, monkeypatch):
    """Alguien escribe DESPUÉS de la primera comprobación y ANTES de escribir:
    la segunda huella lo detecta y lo suyo queda en disco."""
    from app import vault_writer

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    ajeno = json.dumps({"workspace": WS, "entities": [
        {"entity_id": "entity:kakita", "type": "Character", "name": "Kakita", "aliases": []},
    ]}).encode("utf-8")
    real = vault_writer._exigir_perfil_escribible

    def _se_cuela(ruta):
        if ruta.name == "catalogo-workspace.json":
            ruta.write_bytes(ajeno)
        return real(ruta)

    monkeypatch.setattr(vault_writer, "_exigir_perfil_escribible", _se_cuela)
    r = _guardar_entrada(c, "Doji Hotaru", "Character")
    assert r.status_code == 409, r.text[:300]
    assert _catalogo(e).read_bytes() == ajeno


def test_con_la_autenticacion_desactivada_nadie_escribe(entorno, monkeypatch):
    from app.auth.config import get_auth_settings

    e = entorno
    monkeypatch.setenv("S9K_AUTH_ENABLED", "false")
    get_auth_settings.cache_clear()
    anonimo = TestClient(e["app"], raise_server_exceptions=False, follow_redirects=False)
    assert anonimo.get("/admin/juegos").status_code in (302, 401, 403)
    r = anonimo.post("/admin/juegos/nuevo", data={
        "carpeta": "l5r", "nombre": NOMBRE_L5R, "identificador": WS, "csrf_token": "x"})
    assert r.status_code in (302, 401, 403), r.status_code
    assert not _perfil(e).exists()
    get_auth_settings.cache_clear()


def test_aislamiento_con_un_solo_juego_dado_de_alta(entorno):
    """Sin dos perfiles: un candidato de un juego que NO está dado de alta no
    entra en el glosario del que sí lo está."""
    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    l5r = _catalogo(e).read_bytes()
    ajeno = _sembrar(e, "p-trud", WS_T, {"subject_alias": "Lobo Gris"})
    pagina = c.get("/admin/juegos/candidato", params={
        "workspace": WS_T, "candidato": ajeno["candidate_id"]})
    assert pagina.status_code == 200
    assert 'data-state="juego-no-disponible"' in pagina.text and "Clan Grulla" not in pagina.text
    r = c.post("/admin/juegos/candidato/incorporar", data={
        "workspace": WS_T, "candidato": ajeno["candidate_id"],
        "candidato_hash": ajeno["candidate_hash"], "juego": "l5r", "accion": "alias",
        "entidad": "entity:clan-grulla", "nombre": "", "tipo": "", "alias": "",
        "huella": _valor(_glosario(c), "/admin/juegos/glosario/entidad", "huella"),
        "csrf_token": _csrf_de(pagina.text),
    })
    assert r.status_code == 404, r.status_code
    assert _catalogo(e).read_bytes() == l5r
    assert _candidato(e, WS_T, ajeno["candidate_id"])["status"] == "PROPOSED"


# ===========================================================================
# Tercera ronda (P3a): la pantalla dice la verdad sin tocar el motor
# ===========================================================================

class _GrafoDePrueba:
    """Doble mínimo del proveedor de grafo del visor: sabe qué `entity_id` están
    ya en el conocimiento y apunta cada consulta para comprobar su ámbito."""

    def __init__(self, ids):
        self.ids = set(ids)
        self.consultas = []

    def is_connected(self):
        return True

    def entity(self, entity_id, *, workspaces=None):
        self.consultas.append((entity_id, workspaces))
        if entity_id in self.ids and workspaces == frozenset({WS}):
            return {"id": entity_id, "workspace": WS}
        return None


def _bloque(pagina: str, entity_id: str) -> str:
    m = re.search(rf'data-entrada="{re.escape(entity_id)}".*?</article>', pagina, re.S)
    assert m, f"la entrada {entity_id} no aparece en la página"
    return m.group(0)


def test_la_pantalla_dice_que_cambios_usa_la_siguiente_ingesta(entorno, monkeypatch):
    """Sin cambiar el motor: para una entrada que YA está en el conocimiento, los
    cambios del glosario todavía no se aplican al reconocimiento, y la pantalla
    lo dice entrada a entrada y antes de confirmar una incorporación."""
    from app.routers import juegos as juegos_router

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    assert _guardar_entrada(c, "Doji Hotaru", "Character").status_code == 303
    grafo = _GrafoDePrueba({"entity:clan-grulla"})
    monkeypatch.setattr(juegos_router, "_proveedor", lambda: grafo)

    pagina = _glosario(c)
    assert 'data-state="alcance-del-glosario"' in pagina
    assert 'data-state="conocimiento-sin-comprobar"' not in pagina
    assert 'data-estado-conocimiento="en-conocimiento"' in _bloque(pagina, "entity:clan-grulla")
    assert 'data-estado-conocimiento="fuera"' in _bloque(pagina, "entity:doji-hotaru")
    assert grafo.consultas and all(w == frozenset({WS}) for _i, w in grafo.consultas), (
        "la comprobación no se acota al juego")

    candidato = _sembrar(e, "p-alias", WS, {"subject_alias": "Grulla"})
    decidir = c.get("/admin/juegos/candidato", params={
        "workspace": WS, "candidato": candidato["candidate_id"]})
    assert decidir.status_code == 200
    assert 'data-state="alias-sin-efecto"' in decidir.text, (
        "no avisa ANTES de confirmar de que el alias no se usará todavía")
    assert "ya en el conocimiento: el alias no se usará todavía" in decidir.text

    lista = c.get(f"/v3/review/glossary-candidates?workspace={WS}").text
    assert 'data-state="alcance-del-glosario"' in lista

    # Una entrada que NO está en el conocimiento: sin aviso de «sin efecto».
    otro = _sembrar(e, "p-nombre", WS, {"subject_alias": "Hotaru-sama"})
    decidir = c.get("/admin/juegos/candidato", params={
        "workspace": WS, "candidato": otro["candidate_id"]})
    assert 'data-state="alias-sin-efecto"' not in decidir.text


def test_si_no_se_puede_mirar_el_conocimiento_se_dice(entorno, monkeypatch):
    from app.routers import juegos as juegos_router

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction").status_code == 303
    monkeypatch.setattr(juegos_router, "_proveedor", lambda: None)
    pagina = _glosario(c)
    assert 'data-state="conocimiento-sin-comprobar"' in pagina
    assert "data-estado-conocimiento=" not in pagina, "afirma un estado que no ha podido mirar"


def test_si_el_glosario_ya_lo_tenia_no_se_dice_que_se_actualizo(entorno, monkeypatch):
    """Escritura `sin_cambios` + fallo al marcar: ni «SÍ se ha actualizado» ni
    `GLOSSARY_UPDATED` de la incorporación."""
    from app.auth import audit
    from app.services import v3_review_store

    e = entorno
    c = _cliente(e, "jefa")
    assert _alta(c).status_code == 303
    assert _guardar_entrada(c, "Clan Grulla", "Faction", alias="Grulla").status_code == 303
    candidato = _sembrar(e, "p-alias", WS, {"subject_alias": "Grulla"})
    antes = _catalogo(e).read_bytes()

    def _falla(self, *a, **k):
        raise v3_review_store.GlossaryCandidateAlreadyResolved("PROMOTED")

    monkeypatch.setattr(v3_review_store.SQLiteReviewStore, "resolve_glossary_candidate", _falla)
    r = _incorporar(c, WS, candidato, accion="alias", entidad="entity:clan-grulla")
    assert r.status_code == 409, r.text[:300]
    texto = htmlmod.unescape(r.text)
    assert "SÍ se ha actualizado" not in texto and "No se ha cambiado nada" in texto
    assert _catalogo(e).read_bytes() == antes
    cambios = [ev["cambio"] for ev in _eventos(e, audit.GLOSSARY_UPDATED)]
    assert not any(cb.get("accion") == "incorporar_candidato" for cb in cambios), cambios
