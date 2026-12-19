# -*- coding: utf-8 -*-
"""M-1 (y lo imprescindible de M-2…M-6): VARIOS JUEGOS EN UN MISMO DESPLIEGUE.

Decisión documentada (`docs/v3/49` §0-§2.6 y §13, `docs/89` §2, `docs/90`,
USR §4-§5): un despliegue, una raíz de bóvedas y un Neo4j albergan VARIOS
juegos; cada juego es un `workspace` aislado; un usuario tiene acceso por juego
y trabaja con UN juego activo a la vez. N-4: dos carpetas que declaran el mismo
juego se rechazan con un error claro.

Dos niveles en este fichero (el tercero, con Neo4j real, está en
`test_m1_varios_juegos_neo4j.py`):

  1. UNIDAD: las reglas de acceso por juego, el juego activo y el permiso de
     aplicar por juego, sin la aplicación.
  2. INTEGRACIÓN con la app REAL (`app.main.app`), autenticación REAL (auth.db
     temporal, sesiones y CSRF de verdad), una bóveda con DOS juegos en disco,
     el almacén de revisión real y un proveedor de grafo de prueba con
     material de los dos juegos. Sin sustituir el productor de contexto: el
     ámbito lo decide `authz.juegos`, que es lo que se prueba.

Cada negativo tiene su control positivo al lado: un «no ve nada» que también
saldría con la base vacía no prueba ningún aislamiento.
"""
from __future__ import annotations

import html as htmlmod
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.chassis import FEATURE_SLOTS, slot_flag_env

WS_A = "m1-leyenda"
WS_B = "m1-trudvang"
PASSWORD = "M1_Varios_Juegos_1234567890!"
SLOT_C = next(s for s in FEATURE_SLOTS if s.key == "C")
#: Marcas que SOLO aparecen en el material de cada juego: si la de B sale en
#: una respuesta de quien solo tiene A, B se ha filtrado.
MARCA_A = "MarcaDelJuegoLeyenda"
MARCA_B = "MarcaDelJuegoTrudvang"
PARTIDA_B = "partida:mesa-b"

EPISODE = "Ariadna protege la ciudad de Bruma durante el invierno de sangre."
LITERAL = "protege la ciudad de Bruma"


def _propuesta(proposal_id: str, workspace: str, subject: str) -> dict:
    start = EPISODE.index(LITERAL)
    return {
        "proposal_id": proposal_id,
        "workspace": workspace,
        "source_id": f"source-{workspace}",
        "episode_id": f"episode-{proposal_id}",
        "episode_text": EPISODE,
        "evidence": {"start": start, "end": start + len(LITERAL), "literal_text": LITERAL},
        "claim_id": f"claim-{proposal_id}",
        "proposal": {
            "subject": subject, "predicate": "PROTECTS", "object": "Bruma",
            "direction": "SUBJECT_TO_OBJECT", "negated": False, "negation_kind": "NONE",
            "scope": "durante el invierno", "epistemic_status": "ASSERTED",
            "temporal_status": "PRESENT",
        },
        "engine_decision": {
            "decision": "REVIEW", "effective_decision": "REVIEW", "shadow_decision": None,
            "reason_codes": ["AMBIGUOUS_PREDICATE"], "confidence": 0.42,
            "provider": "local", "model": "modelo-x",
            "shadow_findings": [], "ignored_findings": [],
            "effective_findings": ["AMBIGUOUS_PREDICATE"],
            "would_emit_operations": False, "operation_kinds": [],
        },
        "resolution": {"subject": "entity-ariadna", "object": "entity-bruma"},
        "alternatives": {"predicates": [], "directions": []},
        "provenance": {
            "extractors": ["semantic-local"], "providers": ["local"],
            "models": ["modelo-x"], "independent_families": ["rules"],
        },
        "ontology_version": "bruma-v1", "engine_version": "knowledge-v3-test",
        "prompt_version": "p1", "profile_version": "perfil-1",
    }


def _nodo(id_: str, workspace: str, etiqueta: str) -> dict:
    return {
        "id": id_, "label": etiqueta, "type": "Character", "workspace": workspace,
        "visibility": "player", "partida_id": None, "scope": "juego",
        "description": f"Lore de {etiqueta}.", "confidence": 0.9,
        "review_status": "reviewed", "source_document": f"fuente-{workspace}",
    }


def _perfil(raiz: Path, carpeta: str, workspace: str, label: str = "") -> None:
    destino = raiz / carpeta / "perfil-operador.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    datos = {"workspace": workspace}
    if label:
        datos["metadata"] = {"label": label}
    destino.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


def _boveda_dos_juegos(raiz: Path) -> Path:
    _perfil(raiz, "l5r", WS_A, "La Leyenda")
    _perfil(raiz, "trudvang", WS_B, "Crónicas de Trudvang")
    (raiz / "l5r" / "compartido" / "lore").mkdir(parents=True)
    (raiz / "l5r" / "compartido" / "lore" / "corte.md").write_text(
        "La corte de la Grulla.\n", encoding="utf-8")
    nota = raiz / "trudvang" / "partidas" / PARTIDA_B / "material-jugadores" / "nota.md"
    nota.parent.mkdir(parents=True)
    nota.write_text("Fenrir aulla en el bosque.\n", encoding="utf-8")
    return raiz


# ===========================================================================
# NIVEL 1 — UNIDAD
# ===========================================================================

@pytest.fixture
def base_auth(tmp_path):
    from app.auth import db as auth_db

    db_path = tmp_path / "auth.db"
    auth_db.ensure_migrated(db_path)
    return auth_db, db_path


def _usuario(auth_db, conn, nombre: str, rol: str = "viewer"):
    from app.auth.passwords import hash_password

    return auth_db.create_user(conn, username=nombre, display_name=nombre,
                               password_hash=hash_password(PASSWORD), role=rol)


def _autoridad(tmp_path, entorno_ws=WS_A):
    from app.authz import autoridad_workspace

    raiz = _boveda_dos_juegos(tmp_path / "bovedas")
    return autoridad_workspace.resolver(
        {"S9K_VAULT_ROOT": str(raiz), "S9K_DEFAULT_WORKSPACE": entorno_ws})


def test_unidad_la_autoridad_ve_los_dos_juegos(tmp_path):
    autoridad = _autoridad(tmp_path)
    assert autoridad.juegos == (WS_A, WS_B), autoridad.diagnostico()
    assert autoridad.valor == WS_A and autoridad.resuelto and not autoridad.diverge


def test_unidad_reglas_de_acceso_por_juego(tmp_path, base_auth):
    """La regla de `authz.juegos.juegos_accesibles` (USR §4): con varios juegos,
    los del despliegue ∩ los concedidos. Caso a caso, sin acceso heredado (el
    sello ya está puesto: ver los tests del acceso heredado más abajo)."""
    from app.authz import juegos

    auth_db, db_path = base_auth
    autoridad = _autoridad(tmp_path)
    with auth_db.get_conn(db_path) as conn:
        conn.execute("INSERT INTO install_state (key, value, set_at) VALUES (?, ?, 'x')",
                     (auth_db.CLAVE_ACCESO_HEREDADO, WS_A))
        conn.commit()
        admin = _usuario(auth_db, conn, "jefa", "admin")
        nuevo = _usuario(auth_db, conn, "nuevo")
        solo_a = _usuario(auth_db, conn, "solo_a")
        solo_b = _usuario(auth_db, conn, "solo_b")
        por_partida = _usuario(auth_db, conn, "por_partida")
        retirado = _usuario(auth_db, conn, "retirado")
        ambos = _usuario(auth_db, conn, "ambos")
        fantasma = _usuario(auth_db, conn, "fantasma")

        auth_db.set_workspace_access(conn, solo_a.id, WS_A, enabled=True)
        auth_db.set_workspace_access(conn, solo_b.id, WS_B, enabled=True)
        auth_db.grant_partida_access(conn, por_partida.id, WS_B, PARTIDA_B)
        auth_db.set_workspace_access(conn, retirado.id, WS_B, enabled=False)
        for ws in (WS_A, WS_B):
            auth_db.set_workspace_access(conn, ambos.id, ws, enabled=True)
        auth_db.set_workspace_access(conn, fantasma.id, "m1-juego-que-ya-no-existe",
                                     enabled=True)

        def acc(u):
            return juegos.juegos_accesibles(conn, u, autoridad)

        assert acc(admin) == [WS_A, WS_B], "el administrador ve todos los juegos"
        assert acc(nuevo) == [], (
            "con varios juegos, un usuario sin ninguna concesión no recibe el juego "
            "por defecto: solo cuenta lo concedido")
        assert acc(solo_a) == [WS_A]
        assert acc(solo_b) == [WS_B], "un usuario dado de alta solo para B ve A"
        assert acc(ambos) == [WS_A, WS_B]
        assert acc(por_partida) == [], (
            "una partida sin la concesión de su juego no da el juego por sí sola")
        assert acc(retirado) == []
        assert acc(fantasma) == [], (
            "una concesión de un juego que ya no existe no da ni quita nada")
        assert juegos.juegos_accesibles(conn, None, autoridad) == []


def test_unidad_el_juego_activo(tmp_path):
    from app.authz import juegos

    assert juegos.elegir_activo([WS_A, WS_B], WS_B, WS_A) == WS_B
    assert juegos.elegir_activo([WS_A, WS_B], None, WS_A) == WS_A
    assert juegos.elegir_activo([WS_B], WS_A, WS_A) == WS_B, (
        "un juego elegido al que ya no se tiene acceso no se conserva")
    assert juegos.elegir_activo([WS_B], "inventado", WS_A) == WS_B
    assert juegos.elegir_activo([], WS_A, WS_A) == ""


def test_unidad_un_solo_juego_se_comporta_como_antes(tmp_path, base_auth):
    """Con UN juego, todo usuario autenticado sin concesiones de juego lo
    tiene (como antes de M-1), y no hay nada que elegir."""
    from app.authz import autoridad_workspace, juegos

    auth_db, db_path = base_auth
    raiz = tmp_path / "solo"
    _perfil(raiz, "l5r", WS_A)
    autoridad = autoridad_workspace.resolver(
        {"S9K_VAULT_ROOT": str(raiz), "S9K_DEFAULT_WORKSPACE": "otro-distinto"})
    assert autoridad.juegos == (WS_A,) and autoridad.valor == WS_A
    assert autoridad.diverge, "la divergencia de siempre se sigue reportando"
    with auth_db.get_conn(db_path) as conn:
        u = _usuario(auth_db, conn, "cualquiera", "reviewer")
        accesibles, activo = juegos.calcular(conn, u, SimpleNamespace(active_workspace=None),
                                             autoridad)
    assert accesibles == [WS_A] and activo == WS_A


def test_unidad_acceso_heredado_escrito_una_vez_y_auditado(tmp_path, base_auth):
    """El paso de uno a varios juegos: quien ya existía conserva el juego de la
    instalación POR ESCRITO, una sola vez, auditado; quien llega después no
    recibe nada que no se le conceda; una retirada expresa se respeta."""
    from app.auth import audit
    from app.authz import juegos

    auth_db, db_path = base_auth
    autoridad = _autoridad(tmp_path)
    with auth_db.get_conn(db_path) as conn:
        jefa = _usuario(auth_db, conn, "jefa", "admin")
        viejo = _usuario(auth_db, conn, "viejo")
        sin_a = _usuario(auth_db, conn, "sin_a")
        auth_db.set_workspace_access(conn, sin_a.id, WS_A, enabled=False)

        assert juegos.juegos_accesibles(conn, viejo, autoridad) == [WS_A], (
            "un usuario que ya trabajaba con el juego de la instalación lo pierde "
            "al pasar a dos juegos")
        assert juegos.juegos_accesibles(conn, sin_a, autoridad) == [], (
            "el acceso heredado se saltó una retirada expresa")
        filas = {(f.user_id, f.workspace): f for f in auth_db.list_workspace_access(conn)}
        assert filas[(viejo.id, WS_A)].enabled
        assert filas[(viejo.id, WS_A)].granted_by == auth_db.ACTOR_ACCESO_HEREDADO
        assert not filas[(sin_a.id, WS_A)].enabled
        assert (jefa.id, WS_A) in filas, "el administrador no conserva el juego si deja de serlo"
        assert auth_db.acceso_heredado_sembrado(conn) == WS_A
        desde = auth_db.varios_juegos_desde(conn)
        assert desde is not None
        eventos = auth_db.list_audit_events(conn, event_type=audit.WORKSPACE_ACCESS_GRANTED)
        assert sorted(json.loads(e.metadata_json)["target_user"] for e in eventos) == [
            "jefa", "viejo"], "el acceso heredado no queda auditado"

        # IDEMPOTENTE: ni filas ni auditoría nuevas.
        assert auth_db.sembrar_acceso_heredado(
            conn, WS_A, audit.WORKSPACE_ACCESS_GRANTED, desde) == []
        assert juegos.asegurar_acceso_heredado(conn, autoridad) == []
        assert len(auth_db.list_audit_events(
            conn, event_type=audit.WORKSPACE_ACCESS_GRANTED)) == 2

        # Quien llega DESPUÉS no recibe nada que no se le conceda.
        llega_tarde = _usuario(auth_db, conn, "llega_tarde")
        assert juegos.juegos_accesibles(conn, llega_tarde, autoridad) == [], (
            "un usuario creado con varios juegos recibe un juego que nadie le dio")
        auth_db.set_workspace_access(conn, llega_tarde.id, WS_B, enabled=True)
        assert juegos.juegos_accesibles(conn, llega_tarde, autoridad) == [WS_B]


def test_unidad_quien_se_crea_con_varios_juegos_no_hereda_al_declarar_el_defecto(
        tmp_path, base_auth):
    """El caso de la revisión: con el ajuste sin declarar, la administración
    crea un jugador solo para B. Al declarar después el juego por defecto, el
    acceso heredado es para quien YA existía antes de haber varios juegos, no
    para él. Y quien ya existía y recibió B mientras tanto conserva A."""
    from app.authz import juegos

    auth_db, db_path = base_auth
    sin_defecto = _autoridad(tmp_path / "uno", entorno_ws="ninguno")
    con_defecto = _autoridad(tmp_path / "dos", entorno_ws=WS_A)
    with auth_db.get_conn(db_path) as conn:
        viejo = _usuario(auth_db, conn, "viejo")
        # Primera vez que hay varios juegos, y nadie ha declarado el defecto.
        assert juegos.juegos_accesibles(conn, viejo, sin_defecto) == []
        assert auth_db.varios_juegos_desde(conn) is not None
        solo_b = _usuario(auth_db, conn, "solo_b")
        auth_db.set_workspace_access(conn, solo_b.id, WS_B, enabled=True)
        auth_db.set_workspace_access(conn, viejo.id, WS_B, enabled=True)

        # Se declara el juego por defecto.
        assert juegos.juegos_accesibles(conn, solo_b, con_defecto) == [WS_B], (
            "un usuario dado de alta solo para B recibió A al declararse el juego "
            "por defecto")
        assert juegos.juegos_accesibles(conn, viejo, con_defecto) == [WS_A, WS_B], (
            "un usuario que ya existía perdió el juego de la instalación por "
            "haber recibido B mientras tanto")


def test_unidad_sin_juego_por_defecto_no_se_hereda_nada_hasta_declararlo(tmp_path, base_auth):
    from app.authz import juegos

    auth_db, db_path = base_auth
    sin_defecto = _autoridad(tmp_path / "uno", entorno_ws="ninguno")
    con_defecto = _autoridad(tmp_path / "dos", entorno_ws=WS_A)
    with auth_db.get_conn(db_path) as conn:
        viejo = _usuario(auth_db, conn, "viejo")
        assert juegos.juegos_accesibles(conn, viejo, sin_defecto) == [], (
            "se adivinó cuál era el juego de la instalación: sin juego por "
            "defecto declarado, un usuario que ya existía recibe uno")
        assert auth_db.acceso_heredado_sembrado(conn) is None, (
            "se adivinó cuál era el juego de la instalación")
        assert juegos.aviso_acceso_heredado(conn, sin_defecto) is not None
        assert juegos.juegos_accesibles(conn, viejo, con_defecto) == [WS_A]
        assert juegos.aviso_acceso_heredado(conn, sin_defecto) is None, (
            "con el acceso heredado ya escrito el aviso sigue saliendo")


def test_unidad_un_solo_juego_no_escribe_nada(tmp_path, base_auth):
    from app.authz import autoridad_workspace, juegos

    auth_db, db_path = base_auth
    raiz = tmp_path / "solo"
    _perfil(raiz, "l5r", WS_A)
    autoridad = autoridad_workspace.resolver(
        {"S9K_VAULT_ROOT": str(raiz), "S9K_DEFAULT_WORKSPACE": WS_A})
    with auth_db.get_conn(db_path) as conn:
        u = _usuario(auth_db, conn, "cualquiera")
        assert juegos.juegos_accesibles(conn, u, autoridad) == [WS_A]
        assert auth_db.list_workspace_access(conn) == []
        assert auth_db.acceso_heredado_sembrado(conn) is None
        auth_db.set_workspace_access(conn, u.id, WS_A, enabled=False)
        assert juegos.juegos_accesibles(conn, u, autoridad) == [], (
            "una retirada expresa no se respeta con un solo juego")


def test_una_base_sellada_en_la_version_actual_sin_los_objetos_de_M1_los_recibe(tmp_path):
    """ORDEN DE FUSION con la v6 del narrador (PR #308). Si esa se fusiona
    antes, una base puede quedar sellada en la versión actual SIN
    `workspace_access` ni `sessions.active_workspace`. La migración mira si los
    objetos existen, no el número: la base los recibe igual, y sin tocar sus
    datos. Se construye esa base quitándoselos a una base ya sellada."""
    import sqlite3

    from app.auth import db as auth_db

    db_path = tmp_path / "auth.db"
    auth_db.ensure_migrated(db_path)
    with auth_db.get_conn(db_path) as conn:
        u = _usuario(auth_db, conn, "ya_estaba")
    crudo = sqlite3.connect(str(db_path))
    crudo.execute("DROP TABLE workspace_access")
    crudo.execute("ALTER TABLE sessions DROP COLUMN active_workspace")
    crudo.commit()
    version = crudo.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    crudo.close()
    assert version == auth_db.SCHEMA_VERSION

    auth_db.ensure_migrated(db_path)

    with auth_db.get_conn(db_path) as conn:
        assert auth_db._tiene_tabla(conn, "workspace_access"), (
            "una base sellada sin los objetos de M-1 no los recibe al migrar")
        assert auth_db._tiene_columna(conn, "sessions", "active_workspace"), (
            "una base sellada sin los objetos de M-1 no los recibe al migrar")
        auth_db.set_workspace_access(conn, u.id, WS_A, enabled=True)
        assert [f.workspace for f in auth_db.list_workspace_access(conn, user_id=u.id)] == [WS_A]
        assert auth_db.get_user_by_id(conn, u.id).username == "ya_estaba"


def test_la_siembra_no_confirma_una_transaccion_ajena(tmp_path, base_auth):
    """`sembrar_acceso_heredado` no hace commit de trabajo a medias de quien llama."""
    from app.auth import audit

    auth_db, db_path = base_auth
    with auth_db.get_conn(db_path) as conn:
        _usuario(auth_db, conn, "viejo")
        conn.execute("INSERT INTO install_state (key, value, set_at) "
                     "VALUES ('ajena', 'a-medias', 'x')")
        assert conn.in_transaction
        with pytest.raises(RuntimeError):
            auth_db.sembrar_acceso_heredado(
                conn, WS_A, audit.WORKSPACE_ACCESS_GRANTED, "9999")
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM install_state WHERE key = 'ajena'"
                            ).fetchone()[0] == 0, (
            "la siembra confirmó una transacción que no era suya")


# --- M-6: permiso de aplicar POR JUEGO --------------------------------------

ALLOW = "S9K_ALLOW_REAL_INGEST"
WRITER = "S9K_WRITER_WORKSPACE"


@pytest.fixture
def sin_permiso(tmp_path, monkeypatch):
    """Directorio de trabajo sin `.env` y sin las dos declaraciones heredadas."""
    for clave in (ALLOW, WRITER):
        monkeypatch.delenv(clave, raising=False)
    trabajo = tmp_path / "cwd"
    trabajo.mkdir()
    monkeypatch.chdir(trabajo)
    return monkeypatch


def test_unidad_permiso_de_aplicar_por_juego(sin_permiso):
    from app.services import v3_apply

    sin_permiso.setenv(ALLOW, "1")
    sin_permiso.setenv(WRITER, f"{WS_A},{WS_B}")

    for ws in (WS_A, WS_B):
        p = v3_apply.permiso_de_aplicar(ws)
        assert p.habilitado and p.juego == ws, (ws, p.para_pantalla())
        assert f"«{ws}»" in p.mensaje
        assert v3_apply.entorno_del_gate(ws)[WRITER] == ws, (
            "el gate tiene que recibir EXACTAMENTE el juego del plan")

    otro = v3_apply.permiso_de_aplicar("m1-otro")
    assert otro.causa == v3_apply.PERMISO_OTRO_JUEGO
    assert f"«{WS_A}»" in otro.mensaje and f"«{WS_B}»" in otro.mensaje
    assert "«m1-otro»" in otro.mensaje and "«m1-otro»" in otro.que_hacer
    # Un juego NO habilitado no recibe su nombre en el entorno del gate: el
    # gate ve la declaración tal cual y la rechaza por no coincidir.
    assert v3_apply.entorno_del_gate("m1-otro")[WRITER] == f"{WS_A},{WS_B}", (
        "el gate recibe el nombre de un juego NO habilitado para escribir")

    general = v3_apply.permiso_de_aplicar()
    assert general.habilitado and general.juegos == (WS_A, WS_B)
    assert f"«{WS_A}», «{WS_B}»" in general.mensaje


def test_unidad_el_permiso_compara_con_valor_exacto(sin_permiso):
    from app.services import v3_apply

    sin_permiso.setenv(ALLOW, "1")
    sin_permiso.setenv(WRITER, f"{WS_A}, {WS_B}")
    assert v3_apply.permiso_de_aplicar(WS_A).habilitado
    assert v3_apply.permiso_de_aplicar(WS_B).causa == v3_apply.PERMISO_OTRO_JUEGO, (
        "« m1-trudvang» con espacio no es «m1-trudvang»: nada se recorta")
    sin_permiso.setenv(ALLOW, "true")
    assert v3_apply.permiso_de_aplicar(WS_A).causa == v3_apply.PERMISO_DESACTIVADO


def test_unidad_un_solo_juego_de_escritura_sigue_igual(sin_permiso):
    from app.services import v3_apply

    sin_permiso.setenv(ALLOW, "1")
    sin_permiso.setenv(WRITER, WS_A)
    p = v3_apply.permiso_de_aplicar(WS_A)
    assert p.habilitado and p.juego == WS_A and p.juegos == (WS_A,)
    assert p.mensaje == f"Añadir al conocimiento está habilitado para el juego «{WS_A}»."
    assert v3_apply.entorno_del_gate()[WRITER] == WS_A
    otro = v3_apply.permiso_de_aplicar(WS_B)
    assert otro.mensaje.startswith(
        f"Añadir al conocimiento está habilitado solo para el juego «{WS_A}»")


class _AlmacenDeEnsayo:
    """Lo mínimo del almacén de decisiones para que `aplicar()` llegue al gate."""

    def __init__(self, plan_hash: str):
        self._plan = {
            "plan_id": "plan-m1", "plan_hash": plan_hash,
            "plan_json": '{"mutation_operations": [{"op": "ensayo"}], '
                         '"snapshot_id": "snap-m1"}',
            "provenance_json": None,
        }

    def sealed_plan(self, *, workspace, job_id):
        return {"plan_id": self._plan["plan_id"]}

    def claim_for_apply(self, *, plan_id, now):
        return {"claimed": True, "plan": dict(self._plan)}

    def record_apply_result(self, **kwargs):
        pass


def _aplicar_hasta_el_gate(monkeypatch, workspace: str):
    """`ReviewApplyService.aplicar()` de verdad hasta el gate REAL del writer
    (`knowledge_v3.writer.gate.evaluate`), sin escribir nada."""
    from app.services import v3_apply

    real = v3_apply._motor()
    from knowledge_v3.writer import gate

    plan_hash = "b" * 64
    visto: dict = {}

    def apply_v3_de_ensayo(documento, peticion, *, writer, provenance):
        vista = SimpleNamespace(plan_hash_value=plan_hash,
                                mutation_operations=documento["mutation_operations"])
        visto["gate"] = gate.evaluate(vista, peticion, audit_available=True)
        raise RuntimeError("fin del ensayo: no se escribe nada")

    monkeypatch.setattr(v3_apply, "_motor", lambda: v3_apply._Motor(
        review_plan=real.review_plan, apply_v3=apply_v3_de_ensayo,
        ProvenanceBundle=real.ProvenanceBundle, verify_effects=real.verify_effects,
        OperatorRequest=real.OperatorRequest, GraphWriter=lambda **kw: object(),
        MODE_APPLY=real.MODE_APPLY,
    ))
    servicio = v3_apply.ReviewApplyService(
        review=SimpleNamespace(store=_AlmacenDeEnsayo(plan_hash)))
    with pytest.raises(v3_apply.ApplyError) as exc:
        servicio.aplicar(workspace=workspace, job_id="job-m1", operator_id="panel:m1")
    return exc.value.code, visto.get("gate")


def test_aplicar_en_cada_juego_habilitado_llega_al_gate_y_el_gate_lo_admite(sin_permiso):
    """M-6 con el gate REAL: la configuración habilita DOS juegos y el gate,
    que no se ha tocado, admite el plan de cada uno (valor exacto, juego
    coincidente). Con la lista tal cual el gate lo rechazaría."""
    sin_permiso.setenv(ALLOW, "1")
    sin_permiso.setenv(WRITER, f"{WS_A},{WS_B}")
    for ws in (WS_A, WS_B):
        codigo, veredicto = _aplicar_hasta_el_gate(sin_permiso, ws)
        assert veredicto is not None, f"aplicar() en {ws} no llegó al gate ({codigo})"
        assert veredicto.allowed, (ws, veredicto.codes)
        assert codigo == "APPLY_FAILED"


def test_aplicar_en_un_juego_no_habilitado_no_llega_al_gate(sin_permiso):
    sin_permiso.setenv(ALLOW, "1")
    sin_permiso.setenv(WRITER, WS_A)
    codigo, veredicto = _aplicar_hasta_el_gate(sin_permiso, WS_B)
    assert codigo == "APPLY_NOT_ENABLED" and veredicto is None, (
        "se aplicó en un juego que la configuración no habilita para escribir")


# --- `S9K_WRITER_WORKSPACE=*`: cualquier juego reconocido en la bóveda --------

@pytest.fixture
def toda_la_boveda(sin_permiso, tmp_path):
    """Dos juegos con perfil, uno solo con carpeta, y lo que NO es un juego."""
    raiz = _boveda_dos_juegos(tmp_path / "bovedas")
    (raiz / "sin-perfil").mkdir()
    (raiz / "_plantilla").mkdir()
    (raiz / ".oculta").mkdir()
    (raiz / "con espacio").mkdir()
    fuera = tmp_path / "fuera"
    fuera.mkdir()
    (raiz / "enlazada").symlink_to(fuera, target_is_directory=True)
    _perfil(raiz, "repe-uno", "m1-repetido")
    _perfil(raiz, "repe-dos", "m1-repetido")
    sin_permiso.setenv(ALLOW, "1")
    sin_permiso.setenv(WRITER, "*")
    sin_permiso.setenv("S9K_VAULT_ROOT", str(raiz))
    sin_permiso.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")
    return sin_permiso, raiz


def test_comodin_escribe_en_cualquier_juego_de_la_boveda_con_su_nombre_exacto(toda_la_boveda):
    from app.services import v3_apply

    monkeypatch, _raiz = toda_la_boveda
    for ws in (WS_A, WS_B, "sin-perfil"):
        p = v3_apply.permiso_de_aplicar(ws)
        assert p.habilitado and p.juego == ws, (ws, p.para_pantalla())
        assert v3_apply.entorno_del_gate(ws)[WRITER] == ws
        codigo, veredicto = _aplicar_hasta_el_gate(monkeypatch, ws)
        assert veredicto is not None and veredicto.allowed, (ws, codigo, veredicto)
    general = v3_apply.permiso_de_aplicar()
    assert general.habilitado and general.juegos == tuple(sorted((WS_A, WS_B, "sin-perfil")))


@pytest.mark.parametrize("ws", [
    "no-existe", "*", "", "fuera", "enlazada", "_plantilla", ".oculta", "con espacio",
    "l5r", "m1-repetido", "repe-uno", WS_A.upper(), f"{WS_A},{WS_B}", "../bovedas",
])
def test_comodin_no_escribe_en_lo_que_no_es_un_juego_de_la_boveda(toda_la_boveda, ws):
    """`l5r` es una carpeta, pero su perfil declara OTRO juego: manda el perfil."""
    from app.services import v3_apply

    monkeypatch, _raiz = toda_la_boveda
    p = v3_apply.permiso_de_aplicar(ws)
    assert p.causa == v3_apply.PERMISO_OTRO_JUEGO, (
        "ESCRITURA FUERA DE LA BÓVEDA: «*» admite %r" % ws)
    assert "no es uno de ellos" in p.mensaje and "reiniciar" in p.que_hacer
    # El gate recibe la declaración tal cual y la rechaza por no coincidir.
    assert v3_apply.entorno_del_gate(ws)[WRITER] == "*"
    if ws:
        codigo, veredicto = _aplicar_hasta_el_gate(monkeypatch, ws)
        assert codigo == "APPLY_NOT_ENABLED" and veredicto is None


def test_comodin_un_juego_nuevo_no_pide_configuracion_ni_reinicio(toda_la_boveda):
    from app.services import v3_apply

    _monkeypatch, raiz = toda_la_boveda
    assert not v3_apply.permiso_de_aplicar("mundo-nuevo").habilitado
    (raiz / "mundo-nuevo").mkdir()
    assert v3_apply.permiso_de_aplicar("mundo-nuevo").habilitado
    # Y un segundo con el mismo nombre declarado lo cierra (N-4).
    _perfil(raiz, "impostor", "mundo-nuevo")
    assert not v3_apply.permiso_de_aplicar("mundo-nuevo").habilitado


def test_comodin_sin_boveda_o_sin_permiso_sigue_cerrado(toda_la_boveda, tmp_path):
    from app.services import v3_apply

    monkeypatch, raiz = toda_la_boveda
    monkeypatch.setenv(ALLOW, "0")
    assert v3_apply.permiso_de_aplicar(WS_A).causa == v3_apply.PERMISO_DESACTIVADO
    monkeypatch.setenv(ALLOW, "1")
    for vault in (None, str(tmp_path / "no-montada")):
        if vault is None:
            monkeypatch.delenv("S9K_VAULT_ROOT")
        else:
            monkeypatch.setenv("S9K_VAULT_ROOT", vault)
        for ws in (WS_A, None):
            p = v3_apply.permiso_de_aplicar(ws)
            assert p.causa == v3_apply.PERMISO_SIN_JUEGO and p.mensaje and p.que_hacer
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.delenv(WRITER)
    assert v3_apply.permiso_de_aplicar(WS_A).causa == v3_apply.PERMISO_SIN_JUEGO


def test_el_comodin_solo_vale_entero_no_dentro_de_una_lista(toda_la_boveda):
    from app.services import v3_apply

    monkeypatch, _raiz = toda_la_boveda
    for declarado in (f"{WS_A},*", " *", "* ", "**", "m1-*"):
        monkeypatch.setenv(WRITER, declarado)
        assert not v3_apply.permiso_de_aplicar(WS_B).habilitado, declarado


def test_configuracion_dice_en_que_juegos_se_puede_escribir_con_el_comodin(toda_la_boveda):
    from app import configuracion_efectiva

    monkeypatch, raiz = toda_la_boveda
    fila = next(f for f in configuracion_efectiva._aplicar()["filas"]
                if f["ajuste"] == WRITER)
    for ws in (WS_A, WS_B, "sin-perfil"):
        assert ws in fila["valor"], fila
    assert "m1-repetido" not in fila["valor"] and fila["estado"] == "ok"
    assert str(raiz) not in fila["valor"]
    monkeypatch.delenv("S9K_VAULT_ROOT")
    fila = next(f for f in configuracion_efectiva._aplicar()["filas"]
                if f["ajuste"] == WRITER)
    assert "ninguno" in fila["valor"] and fila["estado"] == "aviso"


# ===========================================================================
# NIVEL 2 — INTEGRACIÓN con la app real
# ===========================================================================

@pytest.fixture
def entorno(tmp_path, monkeypatch):
    from app import deps
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.config import get_settings
    from app.providers.mock_provider import MockGraphProvider
    from app.routers import chassis_review as panel_router
    from app.routers import v3_review as v3_router
    from app.services.v3_review import ReviewService

    raiz = _boveda_dos_juegos(tmp_path / "bovedas")
    db_path = tmp_path / "auth.db"
    for clave, valor in {
        "S9K_AUTH_ENABLED": "true",
        "S9K_AUTH_DB_PATH": str(db_path),
        "S9K_DEFAULT_WORKSPACE": WS_A,
        "S9K_VAULT_ROOT": str(raiz),
        "S9K_VAULT_REQUIRE_MOUNT": "0",
        slot_flag_env(SLOT_C): "true",
    }.items():
        monkeypatch.setenv(clave, valor)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    auth_db.ensure_migrated(db_path)

    propuestas = tmp_path / "proposals"
    propuestas.mkdir()
    (propuestas / "package.json").write_text(json.dumps({"items": [
        _propuesta("pa-1", WS_A, MARCA_A),
        _propuesta("pb-1", WS_B, MARCA_B),
    ]}, ensure_ascii=False), encoding="utf-8")
    servicio = ReviewService(propuestas, tmp_path / "decisions.jsonl")
    monkeypatch.setattr(v3_router, "_service", lambda: servicio)
    monkeypatch.setattr(panel_router, "_service", lambda: servicio)

    grafo = tmp_path / "grafo.json"
    grafo.write_text(json.dumps({"workspace": WS_A, "nodes": [
        _nodo("m1-nodo-a", WS_A, MARCA_A), _nodo("m1-nodo-b", WS_B, MARCA_B),
    ], "edges": []}, ensure_ascii=False), encoding="utf-8")
    proveedor = MockGraphProvider(grafo)

    usuarios = {}
    with auth_db.get_conn(db_path) as conn:
        for nombre, rol in (("jefa", "admin"), ("rev_a", "reviewer"), ("rev_b", "reviewer"),
                            ("ambos", "reviewer"), ("nuevo", "viewer"), ("lectora_a", "viewer")):
            u = _usuario(auth_db, conn, nombre, rol)
            auth_db.update_user(conn, u.id, must_change_password=False)
            usuarios[nombre] = auth_db.get_user_by_id(conn, u.id)
        auth_db.set_workspace_access(conn, usuarios["rev_a"].id, WS_A, enabled=True)
        auth_db.set_workspace_access(conn, usuarios["lectora_a"].id, WS_A, enabled=True)
        auth_db.set_workspace_access(conn, usuarios["rev_b"].id, WS_B, enabled=True)
        # Estos usuarios ya existían cuando la instalación pasó a tener dos
        # juegos: en la primera petición su acceso al juego de la instalación
        # (A) se deja ESCRITO. A rev_b se le había retirado A expresamente.
        auth_db.set_workspace_access(conn, usuarios["rev_b"].id, WS_A, enabled=False)
        for ws in (WS_A, WS_B):
            auth_db.set_workspace_access(conn, usuarios["ambos"].id, ws, enabled=True)

    from app.main import app

    app.dependency_overrides[deps.get_provider] = lambda: proveedor
    yield {"app": app, "db": db_path, "usuarios": usuarios, "servicio": servicio,
           "raiz": raiz, "tmp": tmp_path}
    app.dependency_overrides.pop(deps.get_provider, None)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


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


def _elegir_juego(c: TestClient, workspace: str):
    pagina = c.get("/")
    assert pagina.status_code == 200, pagina.status_code
    return c.post("/juego/select", data={
        "workspace": workspace, "next": "/", "csrf_token": _csrf_de(pagina.text)})


def _sesion(e, nombre: str):
    from app.auth import db as auth_db

    with auth_db.get_conn(e["db"]) as conn:
        fila = conn.execute(
            "SELECT id FROM sessions WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (e["usuarios"][nombre].id,)).fetchone()
        return auth_db.get_session_by_id(conn, fila["id"])


def _ids_api(c: TestClient, ruta: str, **params) -> set:
    r = c.get(ruta, params=params, headers={"accept": "application/json"})
    if r.status_code != 200:
        return set()
    cuerpo = r.json()
    items = cuerpo.get("items") or cuerpo.get("results") or cuerpo.get("nodes") or []
    return {i.get("id") for i in items}


def _filas(e) -> int:
    return len(e["servicio"].store.decisions())


def _hash(e, workspace: str, proposal_id: str) -> str:
    return next(i for i in e["servicio"].queue(workspace, include_decided=True).items
                if i["proposal_id"] == proposal_id)["proposal_hash"]


def _decidir(c, csrf, workspace, proposal_id, proposal_hash, request_id):
    return c.post("/v3/review/decide", data={
        "workspace": workspace, "proposal_id": proposal_id,
        "human_decision": "APPROVE", "request_id": request_id,
        "expected_proposal_hash": proposal_hash, "csrf_token": csrf,
    })


# --- un usuario con acceso solo a A no ve nada de B -------------------------

def test_quien_solo_tiene_A_no_ve_nada_de_B_en_el_grafo_ni_en_la_api(entorno):
    e = entorno
    c = _cliente(e, "lectora_a")
    # CONTROL POSITIVO: lo de A sí lo ve (el cero de B no es una base vacía).
    assert "m1-nodo-a" in _ids_api(c, "/api/entities")
    for ruta, extra in (("/api/entities", {}), ("/api/search", {"q": MARCA_B}),
                        ("/api/graph", {})):
        for params in ({}, {"workspace": WS_B}):
            assert "m1-nodo-b" not in _ids_api(c, ruta, **params, **extra), (ruta, params)
    assert c.get("/api/entity/m1-nodo-b").status_code == 404
    workspaces = c.get("/api/workspaces").json()["workspaces"]
    assert workspaces == [WS_A], workspaces
    for ruta in ("/", "/graph", "/status", "/api/status"):
        r = c.get(ruta)
        assert MARCA_B not in r.text and WS_B not in r.text, ruta


def test_quien_solo_tiene_A_no_ve_ni_decide_en_la_revision_de_B(entorno):
    e = entorno
    c = _cliente(e, "rev_a")
    pagina = c.get(f"/v3/review?workspace={WS_A}")
    assert pagina.status_code == 200 and MARCA_A in htmlmod.unescape(pagina.text)
    csrf = _csrf_de(pagina.text)

    cola_b = c.get(f"/v3/review?workspace={WS_B}")
    assert MARCA_B not in htmlmod.unescape(cola_b.text)
    assert c.get("/panel/review/item/pb-1", params={"workspace": WS_B}).status_code == 404

    antes = _filas(e)
    r = _decidir(c, csrf, WS_B, "pb-1", _hash(e, WS_B, "pb-1"), "m1-neg-a-b")
    assert r.status_code in (403, 404), r.status_code
    assert _filas(e) == antes, "se escribió una decisión fuera del juego concedido"

    # CONTROL POSITIVO: en su juego sí decide.
    r = _decidir(c, csrf, WS_A, "pa-1", _hash(e, WS_A, "pa-1"), "m1-pos-a")
    assert r.status_code == 303, (r.status_code, r.text[:300])
    assert _filas(e) == antes + 1


def test_y_quien_solo_tiene_B_no_ve_nada_de_A(entorno):
    """Simétrico: B no es «el segundo juego» con menos derechos."""
    e = entorno
    c = _cliente(e, "rev_b")
    assert "m1-nodo-b" in _ids_api(c, "/api/entities")
    assert "m1-nodo-a" not in _ids_api(c, "/api/entities", workspace=WS_A)
    pagina = c.get(f"/v3/review?workspace={WS_B}")
    assert pagina.status_code == 200 and MARCA_B in htmlmod.unescape(pagina.text)
    assert MARCA_A not in htmlmod.unescape(c.get(f"/v3/review?workspace={WS_A}").text)


def test_sin_acceso_a_ningun_juego_no_hay_ambito(entorno):
    """Retirados todos sus juegos: sin juego no hay ámbito (409), no «vacío»."""
    from app.auth import db as auth_db

    e = entorno
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.set_workspace_access(conn, e["usuarios"]["lectora_a"].id, WS_A, enabled=False)
    c = _cliente(e, "lectora_a")
    assert c.get("/api/workspaces").status_code == 409
    assert "m1-nodo-a" not in _ids_api(c, "/api/entities")


# --- juego activo y su selector ---------------------------------------------

def test_selector_de_juego(entorno):
    from app.auth import audit
    from app.auth import db as auth_db

    e = entorno
    c = _cliente(e, "ambos")
    pagina = htmlmod.unescape(c.get("/").text)
    selector = re.search(r'<form[^>]*data-role="selector-de-juego".*?</form>', pagina, re.S)
    assert selector, "con dos juegos no se pinta el selector de juego"
    assert re.findall(r'<option value="([^"]+)"', selector.group(0)) == [WS_A, WS_B]
    assert "La Leyenda" in selector.group(0) and "Crónicas de Trudvang" in selector.group(0)

    # Por defecto trabaja con el juego por defecto del despliegue (A).
    assert "m1-nodo-a" in _ids_api(c, "/api/entities")
    assert "m1-nodo-b" not in _ids_api(c, "/api/entities")

    with auth_db.get_conn(e["db"]) as conn:
        auth_db.set_session_active_partida(conn, _sesion(e, "ambos").id, "partida:vieja")
    r = _elegir_juego(c, WS_B)
    assert r.status_code == 302, r.status_code
    sesion = _sesion(e, "ambos")
    assert sesion.active_workspace == WS_B
    assert sesion.active_partida is None, "cambiar de juego limpia la partida activa"
    assert "m1-nodo-b" in _ids_api(c, "/api/entities"), (
        "el juego elegido se ignora: con B elegido no se ve lo de B")
    assert "m1-nodo-a" not in _ids_api(c, "/api/entities"), (
        "con B activo se sigue viendo A: el juego activo no aísla")
    assert MARCA_A not in htmlmod.unescape(c.get(f"/v3/review?workspace={WS_A}").text)
    with auth_db.get_conn(e["db"]) as conn:
        eventos = auth_db.list_audit_events(conn, event_type=audit.WORKSPACE_SELECTED)
    assert [json.loads(ev.metadata_json)["workspace"] for ev in eventos] == [WS_B]


def test_con_un_juego_activo_la_revision_no_muestra_el_otro(entorno):
    """Tener acceso a dos juegos no es ver los dos a la vez: la cola de
    revisión del juego NO activo no se enseña ni admite decisiones (USR §5,
    49 §13: un juego activo, como una mesa activa)."""
    e = entorno
    c = _cliente(e, "ambos")
    assert _elegir_juego(c, WS_B).status_code == 302
    propia = c.get(f"/v3/review?workspace={WS_B}")
    assert propia.status_code == 200 and MARCA_B in htmlmod.unescape(propia.text)
    csrf = _csrf_de(propia.text)
    otra = htmlmod.unescape(c.get(f"/v3/review?workspace={WS_A}").text)
    assert MARCA_A not in otra, "el juego activo no aísla la revisión"
    antes = _filas(e)
    r = _decidir(c, csrf, WS_A, "pa-1", _hash(e, WS_A, "pa-1"), "m1-ambos-a")
    assert r.status_code in (403, 404) and _filas(e) == antes, (
        "el juego activo no aísla la revisión")


def test_el_selector_no_acepta_un_juego_sin_acceso_ni_inventado(entorno):
    e = entorno
    c = _cliente(e, "lectora_a")
    # El mensaje nombra la CAUSA, no el síntoma: si aparece el selector es
    # porque se le ofrece un juego al que no tiene acceso.
    assert 'data-role="selector-de-juego"' not in c.get("/").text, (
        "se ofrece un juego sin acceso: con un solo juego concedido no hay "
        "nada que elegir")
    for ws in (WS_B, "m1-inventado", ""):
        r = _elegir_juego(c, ws)
        assert r.status_code == 403, (
            f"se aceptó el juego {ws!r} sin acceso: HTTP {r.status_code}")
    assert _sesion(e, "lectora_a").active_workspace is None
    assert "m1-nodo-b" not in _ids_api(c, "/api/entities")

    sin_csrf = c.post("/juego/select", data={"workspace": WS_A, "csrf_token": "x"})
    assert sin_csrf.status_code == 403


def test_retirar_el_juego_activo_surte_efecto_en_la_siguiente_peticion(entorno):
    from app.auth import db as auth_db

    e = entorno
    c = _cliente(e, "ambos")
    assert _elegir_juego(c, WS_B).status_code == 302
    assert "m1-nodo-b" in _ids_api(c, "/api/entities")
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.set_workspace_access(conn, e["usuarios"]["ambos"].id, WS_B, enabled=False)
    ids = _ids_api(c, "/api/entities")
    assert "m1-nodo-b" not in ids and "m1-nodo-a" in ids


def test_el_admin_ve_los_dos_juegos_y_alterna(entorno):
    e = entorno
    c = _cliente(e, "jefa")
    assert "m1-nodo-a" in _ids_api(c, "/api/entities")
    assert "m1-nodo-b" in _ids_api(c, "/api/entities", workspace=WS_B), (
        "el admin conserva `?workspace=` como selector (docs/v3/65)")
    assert _elegir_juego(c, WS_B).status_code == 302
    assert "m1-nodo-b" in _ids_api(c, "/api/entities")
    for ws in (WS_A, WS_B):
        assert c.get(f"/v3/review?workspace={ws}").status_code == 200


# --- concesiones por juego desde la ficha del usuario -----------------------

def _juegos_en_la_ficha(c, user_id) -> dict:
    pagina = htmlmod.unescape(c.get(f"/admin/users/{user_id}").text)
    tabla = re.search(r'<table data-role="juegos-del-usuario".*?</table>', pagina, re.S)
    assert tabla, "la ficha del usuario no dice a qué juegos tiene acceso"
    filas = re.findall(r'<tr data-acceso="(si|no)".*?name="workspace" value="([^"]+)"',
                       tabla.group(0), re.S)
    return {ws: acceso for acceso, ws in filas}


def test_el_admin_da_y_retira_un_juego_desde_la_ficha(entorno):
    from app.auth import audit
    from app.auth import db as auth_db

    e = entorno
    admin = _cliente(e, "jefa")
    lectora = e["usuarios"]["lectora_a"]
    assert _juegos_en_la_ficha(admin, lectora.id) == {WS_A: "si", WS_B: "no"}

    pagina = admin.get(f"/admin/users/{lectora.id}").text
    r = admin.post(f"/admin/users/{lectora.id}/juegos", data={
        "workspace": WS_B, "accion": "conceder", "csrf_token": _csrf_de(pagina)})
    assert r.status_code == 302, (r.status_code, r.text[:300])
    assert _juegos_en_la_ficha(admin, lectora.id) == {WS_A: "si", WS_B: "si"}
    c = _cliente(e, "lectora_a")
    assert _elegir_juego(c, WS_B).status_code == 302
    assert "m1-nodo-b" in _ids_api(c, "/api/entities")

    r = admin.post(f"/admin/users/{lectora.id}/juegos", data={
        "workspace": WS_B, "accion": "retirar", "csrf_token": _csrf_de(pagina)})
    assert r.status_code == 302
    assert "m1-nodo-b" not in _ids_api(c, "/api/entities")

    inventado = admin.post(f"/admin/users/{lectora.id}/juegos", data={
        "workspace": "m1-inventado", "accion": "conceder", "csrf_token": _csrf_de(pagina)})
    assert inventado.status_code == 400
    with auth_db.get_conn(e["db"]) as conn:
        concedidos = [ev for ev in auth_db.list_audit_events(
            conn, event_type=audit.WORKSPACE_ACCESS_GRANTED) if ev.username_snapshot == "jefa"]
        retirados = auth_db.list_audit_events(conn, event_type=audit.WORKSPACE_ACCESS_REVOKED)
    assert len(concedidos) == 1 and len(retirados) == 1

    no_admin = _cliente(e, "rev_a")
    r = no_admin.post(f"/admin/users/{lectora.id}/juegos", data={
        "workspace": WS_B, "accion": "conceder", "csrf_token": _csrf_de(no_admin.get("/").text)})
    assert r.status_code in (302, 303, 403), r.status_code
    assert _juegos_en_la_ficha(admin, lectora.id)[WS_B] == "no"


def test_conceder_una_partida_da_su_juego_y_respeta_una_retirada(entorno):
    from app.auth import db as auth_db

    e = entorno
    admin = _cliente(e, "jefa")
    assert _elegir_juego(admin, WS_B).status_code == 302
    pagina = admin.get("/admin/partidas")
    assert pagina.status_code == 200
    assert f'value="{WS_B}" readonly' in pagina.text, (
        "la pantalla de partidas no trabaja con el juego activo del admin")
    assert 'data-role="juego-de-la-pantalla"' in pagina.text

    nuevo = e["usuarios"]["nuevo"]
    r = admin.post("/admin/partidas/grant", data={
        "user_id": nuevo.id, "workspace": WS_B, "partida_id": PARTIDA_B,
        "csrf_token": _csrf_de(pagina.text), "max_visible_session": "1"})
    assert r.status_code == 302, (r.status_code, r.text[:300])
    with auth_db.get_conn(e["db"]) as conn:
        filas = {f.workspace: f.enabled
                 for f in auth_db.list_workspace_access(conn, user_id=nuevo.id)}
    assert filas == {WS_A: True, WS_B: True}, (
        "conceder la partida no dejó escrito su juego (B), o el usuario perdió el "
        "juego que ya tenía (A, acceso heredado)")
    # Y NO le quita el juego A que ya tenía.
    c = _cliente(e, "nuevo")
    ids = _ids_api(c, "/api/entities")
    assert "m1-nodo-a" in ids, (
        "conceder una partida de B quitó el juego A en silencio")
    assert 'data-role="selector-de-juego"' in c.get("/").text
    assert _elegir_juego(c, WS_B).status_code == 302
    assert "m1-nodo-b" in _ids_api(c, "/api/entities")

    lectora = e["usuarios"]["lectora_a"]
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.set_workspace_access(conn, lectora.id, WS_B, enabled=False)
    r = admin.post("/admin/partidas/grant", data={
        "user_id": lectora.id, "workspace": WS_B, "partida_id": PARTIDA_B,
        "csrf_token": _csrf_de(pagina.text), "max_visible_session": "1"})
    assert r.status_code == 400, (
        f"una concesión de partida devolvió un juego retirado: HTTP {r.status_code}")
    assert "se le retiró" in htmlmod.unescape(r.text)
    with auth_db.get_conn(e["db"]) as conn:
        assert auth_db.list_partida_access(conn, user_id=lectora.id) == []


def test_la_partida_activa_se_elige_dentro_del_juego_activo(entorno):
    """Una partida de B no se puede activar con A activo, y sí con B."""
    from app.auth import db as auth_db

    e = entorno
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.grant_partida_access(conn, e["usuarios"]["ambos"].id, WS_B, PARTIDA_B,
                                     max_visible_session=1)
    c = _cliente(e, "ambos")
    pagina = c.get("/").text
    assert PARTIDA_B not in pagina, "con A activo se ofrece una partida de B"
    r = c.post("/partida/select", data={"partida_id": PARTIDA_B, "next": "/",
                                        "csrf_token": _csrf_de(pagina)})
    assert r.status_code == 403
    assert _elegir_juego(c, WS_B).status_code == 302
    pagina = c.get("/").text
    r = c.post("/partida/select", data={"partida_id": PARTIDA_B, "next": "/",
                                        "csrf_token": _csrf_de(pagina)})
    assert r.status_code == 302
    assert _sesion(e, "ambos").active_partida == PARTIDA_B


def test_quien_ya_existia_conserva_su_juego_por_escrito_y_no_recibe_el_nuevo(entorno):
    """El paso de uno a dos juegos no quita nada a nadie: quien ya trabajaba
    (sin concesiones de juego) conserva el juego de la instalación, ahora por
    ESCRITO y auditado, y NO recibe el nuevo."""
    from app.auth import audit
    from app.auth import db as auth_db

    e = entorno
    c = _cliente(e, "nuevo")
    ids = _ids_api(c, "/api/entities")
    assert "m1-nodo-a" in ids, "un usuario que ya existía perdió su juego"
    assert 'data-role="selector-de-juego"' not in c.get("/").text, (
        "un usuario sin concesiones de juego recibe juegos que nadie le dio")
    assert _elegir_juego(c, WS_B).status_code == 403, (
        "un usuario sin concesiones de juego recibe juegos que nadie le dio")
    assert "m1-nodo-b" not in _ids_api(c, "/api/entities")
    with auth_db.get_conn(e["db"]) as conn:
        filas = {f.workspace: f for f in auth_db.list_workspace_access(
            conn, user_id=e["usuarios"]["nuevo"].id)}
        eventos = [json.loads(ev.metadata_json) for ev in auth_db.list_audit_events(
            conn, event_type=audit.WORKSPACE_ACCESS_GRANTED)]
    assert set(filas) == {WS_A} and filas[WS_A].enabled
    assert any(ev.get("target_user") == "nuevo" and ev.get("workspace") == WS_A
               for ev in eventos), "el acceso heredado no queda auditado"


def test_un_usuario_creado_con_dos_juegos_solo_ve_lo_que_se_le_concede(entorno):
    """USR §4: juegos del despliegue ∩ concedidos. Un usuario dado de alta
    (por la pantalla) cuando ya hay dos juegos no recibe ninguno; dado de alta
    solo para B, no ve el lore de A."""
    from app.auth import db as auth_db

    e = entorno
    admin = _cliente(e, "jefa")
    pagina = admin.get("/admin/users/new")
    assert pagina.status_code == 200, pagina.status_code
    r = admin.post("/admin/users/new", data={
        "username": "recien", "display_name": "Recien llegada", "role": "viewer",
        "password": PASSWORD, "csrf_token": _csrf_de(pagina.text)})
    assert r.status_code == 302, (r.status_code, r.text[:300])
    with auth_db.get_conn(e["db"]) as conn:
        recien = auth_db.get_user_by_username(conn, "recien")
        auth_db.update_user(conn, recien.id, must_change_password=False)
        e["usuarios"]["recien"] = auth_db.get_user_by_id(conn, recien.id)
    assert _juegos_en_la_ficha(admin, recien.id) == {WS_A: "no", WS_B: "no"}, (
        "un usuario creado con dos juegos recibe un juego que nadie le dio")
    c = _cliente(e, "recien")
    assert c.get("/api/workspaces").status_code == 409

    ficha = admin.get(f"/admin/users/{recien.id}").text
    r = admin.post(f"/admin/users/{recien.id}/juegos", data={
        "workspace": WS_B, "accion": "conceder", "csrf_token": _csrf_de(ficha)})
    assert r.status_code == 302, r.status_code
    assert _juegos_en_la_ficha(admin, recien.id) == {WS_A: "no", WS_B: "si"}
    ids = _ids_api(c, "/api/entities")
    assert "m1-nodo-b" in ids, "control positivo: con B concedido ve B"
    assert "m1-nodo-a" not in ids, "un usuario dado de alta solo para B ve el lore de A"
    assert _elegir_juego(c, WS_A).status_code == 403


def test_dos_carpetas_con_el_mismo_juego_no_cargan_ninguna(tmp_path):
    """N-4 en la autoridad y en el catálogo de fuentes: el juego repetido queda
    fuera de los dos, y el otro juego sigue funcionando."""
    from app import sources_catalog
    from app.authz import autoridad_workspace

    raiz = _boveda_dos_juegos(tmp_path / "bovedas")
    _perfil(raiz, "l5r-copia", WS_A)
    (raiz / "l5r-copia" / "compartido").mkdir()
    (raiz / "l5r-copia" / "compartido" / "otra.md").write_text("Otra.\n", encoding="utf-8")
    env = {"S9K_VAULT_ROOT": str(raiz), "S9K_VAULT_REQUIRE_MOUNT": "0",
           "S9K_DEFAULT_WORKSPACE": WS_A}

    autoridad = autoridad_workspace.resolver(env)
    assert WS_A not in autoridad.juegos, "dos carpetas con el mismo juego se cargaron"
    assert autoridad.juegos == (WS_B,) and autoridad.juegos_duplicados == (WS_A,)
    fuentes, rechazos = sources_catalog.listar_fuentes_boveda(env)
    assert all(f.ambito.workspace == WS_B for f in fuentes), (
        "dos carpetas con el mismo juego se cargaron")
    assert {r["ruta"] for r in rechazos
            if r["motivo"] == sources_catalog.MOTIVO_JUEGO_REPETIDO} == {"l5r", "l5r-copia"}


def test_los_nombres_de_juegos_sin_acceso_no_se_pintan(entorno):
    """El nombre humano de un juego sólo lo ve quien tiene acceso a él."""
    from app import presentacion_etiquetas as pe

    e = entorno
    c = _cliente(e, "lectora_a")
    r = c.get("/")
    assert "La Leyenda" in htmlmod.unescape(r.text) or WS_A in r.text
    assert "Crónicas de Trudvang" not in htmlmod.unescape(r.text)
    peticion = SimpleNamespace(state=SimpleNamespace(
        user=e["usuarios"]["lectora_a"], session=None, user_partidas=[],
        s9k_juegos=([WS_A], WS_A)))
    assert pe.ambito_de_peticion(peticion) == frozenset({WS_A})


# --- P2-1: dar un segundo juego no quita el primero -------------------------

def test_dar_el_juego_B_desde_la_ficha_no_quita_el_A(entorno):
    """El escenario más obvio: un usuario sin concesiones de juego trabaja con
    el juego por defecto; el admin le da B. Conserva A y ahora elige."""
    e = entorno
    admin = _cliente(e, "jefa")
    nuevo = e["usuarios"]["nuevo"]
    assert _juegos_en_la_ficha(admin, nuevo.id) == {WS_A: "si", WS_B: "no"}
    pagina = admin.get(f"/admin/users/{nuevo.id}").text
    r = admin.post(f"/admin/users/{nuevo.id}/juegos", data={
        "workspace": WS_B, "accion": "conceder", "csrf_token": _csrf_de(pagina)})
    assert r.status_code == 302, r.status_code
    assert _juegos_en_la_ficha(admin, nuevo.id) == {WS_A: "si", WS_B: "si"}, (
        "dar el juego B quitó el juego A en silencio")
    c = _cliente(e, "nuevo")
    assert "m1-nodo-a" in _ids_api(c, "/api/entities"), (
        "dar el juego B quitó el juego A en silencio")

    # Y retirarle A, expresamente, sí se lo quita.
    r = admin.post(f"/admin/users/{nuevo.id}/juegos", data={
        "workspace": WS_A, "accion": "retirar", "csrf_token": _csrf_de(pagina)})
    assert r.status_code == 302
    assert _juegos_en_la_ficha(admin, nuevo.id) == {WS_A: "no", WS_B: "si"}
    ids = _ids_api(c, "/api/entities")
    assert "m1-nodo-a" not in ids and "m1-nodo-b" in ids


@pytest.fixture
def sin_juego_por_defecto(entorno, monkeypatch):
    """La transición de uno a dos juegos con `S9K_DEFAULT_WORKSPACE` sin un
    juego que coincida (el valor de fábrica «leyenda»)."""
    from app.config import get_settings

    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", "leyenda")
    get_settings.cache_clear()
    yield entorno
    get_settings.cache_clear()


def test_sin_juego_por_defecto_la_administracion_lo_ve_avisado(sin_juego_por_defecto):
    e = sin_juego_por_defecto
    admin = _cliente(e, "jefa")
    for ruta in ("/admin/juegos", "/admin/users", f"/admin/users/{e['usuarios']['nuevo'].id}",
                 "/admin/partidas"):
        r = admin.get(ruta)
        assert r.status_code == 200, (ruta, r.status_code)
        assert 'data-testid="aviso-juego-por-defecto"' in r.text, (
            f"{ruta}: con dos juegos y ninguno por defecto, nadie avisa de que los "
            "usuarios que ya existían se quedan sin juego")
    # Y la consecuencia que se avisa es real: quien no tiene juegos no ve nada.
    assert _cliente(e, "nuevo").get("/api/workspaces").status_code == 409
    # Quien tiene su juego concedido sigue trabajando.
    assert "m1-nodo-a" in _ids_api(_cliente(e, "lectora_a"), "/api/entities")


def test_al_declarar_el_juego_por_defecto_se_hereda_y_el_aviso_desaparece(
        sin_juego_por_defecto, monkeypatch):
    from app.config import get_settings

    from app.auth import db as auth_db

    e = sin_juego_por_defecto
    assert _cliente(e, "nuevo").get("/api/workspaces").status_code == 409
    # Mientras no hay juego por defecto, se da de alta a alguien solo para B.
    with auth_db.get_conn(e["db"]) as conn:
        u = _usuario(auth_db, conn, "solo_b")
        auth_db.update_user(conn, u.id, must_change_password=False)
        auth_db.set_workspace_access(conn, u.id, WS_B, enabled=True)
        e["usuarios"]["solo_b"] = auth_db.get_user_by_id(conn, u.id)
    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", WS_A)
    get_settings.cache_clear()
    admin = _cliente(e, "jefa")
    assert 'data-testid="aviso-juego-por-defecto"' not in admin.get("/admin/users").text
    assert "m1-nodo-a" in _ids_api(_cliente(e, "nuevo"), "/api/entities"), (
        "declarado el juego de la instalación, quien ya existía sigue sin él")
    ids = _ids_api(_cliente(e, "solo_b"), "/api/entities")
    assert "m1-nodo-b" in ids, "control positivo: con B concedido ve B"
    assert "m1-nodo-a" not in ids, (
        "un usuario dado de alta solo para B recibió A al declararse el juego "
        "por defecto")
    # Una vez escrito, el aviso no vuelve aunque el ajuste cambie.
    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", "leyenda")
    get_settings.cache_clear()
    assert 'data-testid="aviso-juego-por-defecto"' not in admin.get("/admin/users").text
    assert "m1-nodo-a" in _ids_api(_cliente(e, "nuevo"), "/api/entities")


def test_con_juego_por_defecto_no_hay_aviso(entorno):
    """Simétrico: con el ajuste nombrando un juego, ni un adorno."""
    admin = _cliente(entorno, "jefa")
    assert 'data-testid="aviso-juego-por-defecto"' not in admin.get("/admin/users").text


# --- P2-2: el aviso de configuración no revela juegos ajenos ----------------

def test_un_revisor_de_A_no_ve_los_identificadores_de_otros_juegos(sin_juego_por_defecto):
    """Con el entorno nombrando un juego que no existe hay divergencia, y el
    diagnóstico enumera TODOS los juegos: solo la administración lo ve."""
    e = sin_juego_por_defecto
    revisor = _cliente(e, "rev_a")
    r = revisor.get(f"/v3/review?workspace={WS_A}")
    assert r.status_code == 200, r.status_code
    texto = htmlmod.unescape(r.text)
    assert WS_B not in texto and "Trudvang" not in texto, (
        "un revisor que solo tiene A recibe los identificadores de los demás juegos")
    assert 'data-testid="aviso-autoridad-workspace"' not in r.text

    admin = htmlmod.unescape(_cliente(e, "jefa").get(f"/v3/review?workspace={WS_A}").text)
    assert 'data-testid="aviso-autoridad-workspace"' in admin
    assert 'data-role="aviso-varios-juegos"' in admin
    cartel = admin.split('data-testid="aviso-autoridad-workspace"', 1)[1].split("</div>", 1)[0]
    assert "en todo el" not in cartel, (
        "con varios juegos el aviso no puede decir que un juego rige en todo el producto")


# --- P3: N-4 con el MISMO criterio en todos los consumidores ----------------

def test_n4_un_perfil_incompleto_tambien_repite_y_lo_ven_igual_todos(entorno):
    """Los perfiles de esta bóveda solo declaran `workspace` (no son perfiles
    completos para el motor). Repetir uno cuenta como repetición para la
    autoridad, el catálogo y la pantalla de juegos por igual."""
    from app import glosario_juego as gj
    from app import sources_catalog
    from app.authz import autoridad_workspace

    raiz = entorno["raiz"]
    _perfil(raiz, "l5r-copia", WS_A)
    assert autoridad_workspace.resolver().juegos_duplicados == (WS_A,)
    _fuentes, rechazos = sources_catalog.listar_fuentes_boveda()
    assert {r["ruta"] for r in rechazos
            if r["motivo"] == sources_catalog.MOTIVO_JUEGO_REPETIDO} == {"l5r", "l5r-copia"}
    estados = {j.carpeta: j.estado for j in gj.listar_juegos()}
    assert estados["l5r"] == gj.JUEGO_REPETIDO and estados["l5r-copia"] == gj.JUEGO_REPETIDO, (
        "la pantalla de juegos no ve como repetido lo que la autoridad sí")


def test_n4_enlaces_y_carpetas_reservadas_no_son_juegos_para_nadie(entorno):
    """Un enlace simbólico a la carpeta de un juego, o una carpeta `_`/oculta
    con el mismo perfil, NO repiten el juego en ningún consumidor."""
    import os

    from app import glosario_juego as gj
    from app import sources_catalog
    from app.authz import autoridad_workspace

    raiz = entorno["raiz"]
    os.symlink(raiz / "l5r", raiz / "l5r-enlace", target_is_directory=True)
    _perfil(raiz, "_copia", WS_A)
    _perfil(raiz, ".oculta", WS_A)
    resuelta = autoridad_workspace.resolver()
    assert resuelta.juegos == (WS_A, WS_B) and resuelta.juegos_duplicados == ()
    _fuentes, rechazos = sources_catalog.listar_fuentes_boveda()
    assert not [r for r in rechazos if r["motivo"] == sources_catalog.MOTIVO_JUEGO_REPETIDO]
    assert {j.carpeta for j in gj.listar_juegos()} == {"l5r", "trudvang"}
    assert all(j.estado != gj.JUEGO_REPETIDO for j in gj.listar_juegos())


# --- P3: el gestor de accesos que no es administrador ----------------------

def test_un_gestor_no_administrador_no_se_da_juegos_ni_da_juegos_ajenos(entorno):
    import dataclasses

    from app.auth.dependencies import require_authenticated_user

    e = entorno
    gestor = dataclasses.replace(e["usuarios"]["lectora_a"],
                                 capability_overrides={"can_manage_access": True})
    app = e["app"]
    app.dependency_overrides[require_authenticated_user] = lambda: gestor
    try:
        c = _cliente(e, "lectora_a")
        csrf = _csrf_de(c.get("/").text)
        a_si_mismo = c.post(f"/admin/users/{gestor.id}/juegos", data={
            "workspace": WS_B, "accion": "conceder", "csrf_token": csrf})
        assert a_si_mismo.status_code == 403, (
            f"un gestor se dio un juego a sí mismo: HTTP {a_si_mismo.status_code}")
        ajeno = c.post(f"/admin/users/{e['usuarios']['nuevo'].id}/juegos", data={
            "workspace": WS_B, "accion": "conceder", "csrf_token": csrf})
        assert ajeno.status_code == 403, (
            f"un gestor dio un juego al que él no tiene acceso: HTTP {ajeno.status_code}")
        propio = c.post(f"/admin/users/{e['usuarios']['nuevo'].id}/juegos", data={
            "workspace": WS_A, "accion": "conceder", "csrf_token": csrf})
        assert propio.status_code == 302, propio.status_code
    finally:
        app.dependency_overrides.pop(require_authenticated_user, None)


def test_un_gestor_no_retira_partidas_ajenas_aunque_el_usuario_ya_no_exista(
        entorno, monkeypatch):
    """La comprobación del gestor no se salta cuando el destinatario de la
    partida ya no existe: retirar esa partida sigue siendo tocar un juego."""
    import dataclasses

    from app.auth import db as auth_db
    from app.auth.dependencies import require_authenticated_user

    e = entorno
    with auth_db.get_conn(e["db"]) as conn:
        acceso = auth_db.grant_partida_access(conn, e["usuarios"]["nuevo"].id, WS_B,
                                              PARTIDA_B, max_visible_session=1)
    id_borrado = e["usuarios"]["nuevo"].id
    original = auth_db.get_user_by_id

    def sin_destinatario(conn, user_id):
        return None if user_id == id_borrado else original(conn, user_id)

    gestor = dataclasses.replace(e["usuarios"]["lectora_a"],
                                 capability_overrides={"can_manage_access": True})
    app = e["app"]
    app.dependency_overrides[require_authenticated_user] = lambda: gestor
    try:
        c = _cliente(e, "lectora_a")
        csrf = _csrf_de(c.get("/").text)
        monkeypatch.setattr(auth_db, "get_user_by_id", sin_destinatario)
        r = c.post(f"/admin/partidas/{acceso.id}/revoke", data={"csrf_token": csrf})
    finally:
        monkeypatch.setattr(auth_db, "get_user_by_id", original)
        app.dependency_overrides.pop(require_authenticated_user, None)
    assert r.status_code == 403, (
        "un gestor retiró una partida de un juego fuera de su alcance porque el "
        f"usuario ya no existe: HTTP {r.status_code}")
    with auth_db.get_conn(e["db"]) as conn:
        assert auth_db.get_partida_access_by_id(conn, acceso.id) is not None


# --- revalidación de la partida activa y pantallas por defecto -------------

def test_la_partida_activa_se_reverifica_en_el_juego_activo(entorno):
    """Con B activo, una partida concedida SOLO en A no vale aunque esté en la
    sesión: se limpia en la siguiente petición."""
    from app.auth import db as auth_db

    e = entorno
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.grant_partida_access(conn, e["usuarios"]["ambos"].id, WS_A,
                                     "partida:solo-en-a", max_visible_session=1)
    c = _cliente(e, "ambos")
    assert _elegir_juego(c, WS_B).status_code == 302
    sesion = _sesion(e, "ambos")
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.set_session_active_partida(conn, sesion.id, "partida:solo-en-a")
    assert c.get("/api/entities").status_code == 200
    assert _sesion(e, "ambos").active_partida is None, (
        "la partida activa no se re-verifica en el juego activo")


def test_las_pantallas_sin_juego_en_la_url_abren_el_juego_activo(entorno):
    e = entorno
    c = _cliente(e, "ambos")
    assert "La Leyenda" in htmlmod.unescape(c.get("/").text)
    assert _elegir_juego(c, WS_B).status_code == 302
    portada = htmlmod.unescape(c.get("/").text)
    assert "Workspace: Crónicas de Trudvang" in portada, (
        "con varios juegos la portada no abre el juego activo")


# --- un solo juego: exactamente como antes ----------------------------------

@pytest.fixture
def un_solo_juego(tmp_path, monkeypatch):
    from app import deps
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.config import get_settings
    from app.providers.mock_provider import MockGraphProvider

    raiz = tmp_path / "bovedas"
    _perfil(raiz, "l5r", WS_A)
    db_path = tmp_path / "auth.db"
    for clave, valor in {
        "S9K_AUTH_ENABLED": "true", "S9K_AUTH_DB_PATH": str(db_path),
        "S9K_DEFAULT_WORKSPACE": WS_A, "S9K_VAULT_ROOT": str(raiz),
        "S9K_VAULT_REQUIRE_MOUNT": "0",
    }.items():
        monkeypatch.setenv(clave, valor)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    auth_db.ensure_migrated(db_path)
    grafo = tmp_path / "grafo.json"
    grafo.write_text(json.dumps({"workspace": WS_A, "nodes": [
        _nodo("m1-nodo-a", WS_A, MARCA_A)], "edges": []}), encoding="utf-8")
    proveedor = MockGraphProvider(grafo)
    usuarios = {}
    with auth_db.get_conn(db_path) as conn:
        for nombre, rol in (("jefa", "admin"), ("lector", "viewer"), ("rev", "reviewer")):
            u = _usuario(auth_db, conn, nombre, rol)
            auth_db.update_user(conn, u.id, must_change_password=False)
            usuarios[nombre] = auth_db.get_user_by_id(conn, u.id)
    from app.main import app

    app.dependency_overrides[deps.get_provider] = lambda: proveedor
    yield {"app": app, "db": db_path, "usuarios": usuarios}
    app.dependency_overrides.pop(deps.get_provider, None)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def test_un_solo_juego_todo_usuario_lo_ve_y_no_hay_selector(un_solo_juego):
    from app.authz import autoridad_workspace

    e = un_solo_juego
    assert autoridad_workspace.resolver().juegos == (WS_A,)
    for nombre in ("lector", "rev", "jefa"):
        c = _cliente(e, nombre)
        assert "m1-nodo-a" in _ids_api(c, "/api/entities"), nombre
        assert c.get("/api/workspaces").json()["workspaces"] == [WS_A]
        assert 'data-role="selector-de-juego"' not in c.get("/").text, nombre
    admin = _cliente(e, "jefa")
    pagina = admin.get("/admin/partidas").text
    assert f'value="{WS_A}" readonly' in pagina
    assert "Este despliegue sirve un solo workspace" in pagina
    assert 'data-role="juego-de-la-pantalla"' not in pagina
    from app.auth import db as auth_db

    with auth_db.get_conn(e["db"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM workspace_access").fetchone()[0] == 0, (
            "con un solo juego nadie necesita concesiones de juego")


# --- el preflight lee la lista igual que el visor ---------------------------

def test_el_preflight_y_el_visor_leen_igual_la_lista_de_juegos_de_escritura():
    import importlib.util
    import sys

    from app.services import v3_apply

    ruta = Path(__file__).resolve().parents[2] / "deploy" / "scripts" / "preflight_ensayo_rc.py"
    spec = importlib.util.spec_from_file_location("_m1_preflight", ruta)
    modulo = importlib.util.module_from_spec(spec)
    # `@dataclass` busca el modulo en `sys.modules` al definir sus clases: sin
    # registrarlo antes, cargarlo por ruta revienta con AttributeError.
    sys.modules[spec.name] = modulo
    try:
        spec.loader.exec_module(modulo)
    finally:
        sys.modules.pop(spec.name, None)
    for valor in ("", "a", "a,b", "a, b", ",a,,b,", None):
        assert modulo._juegos_con_escritura(valor) == v3_apply.juegos_con_escritura(valor), valor
