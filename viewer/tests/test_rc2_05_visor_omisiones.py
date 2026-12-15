# -*- coding: utf-8 -*-
"""RC2-05 (ronda 3) -- lo que el visor dice de las relaciones aprobadas que no entran.

Casos SIN grafo y sin ingesta (puros o contra un almacen SQLite temporal):

  * N3: la omision identifica CUAL relacion no se proyecto, descarta el hecho
    negado (no es una relacion perdida), deja constancia en la nota del apply y
    en el evento de auditoria, y se pinta con el tipo `aviso` y escapada;
  * N4: el rechazo «lo que iba a crear ya existe» dice su causa, deja el plan
    `superseded` con su causa propia y la pantalla no ofrece repetirlo;
  * N6: un almacen de revision ANTERIOR (sin la columna
    `projections_omitted_json`) migra al abrirse y se lee sin fallar;
  * N7 (lado del visor): ningun camino del producto revoca un alta aprobada.

Cada fallo lleva un PREFIJO `RC2-05 <CAUSA>:` que el calibrador exige.
"""
from __future__ import annotations

import json
import re
import socket
import sqlite3
from pathlib import Path

import pytest

from app import panel_errors
from app.services import v3_apply as va
from app.services import v3_review_store as store_mod
from app.services.v3_review_store import SealConflict, SQLiteReviewStore
from markupsafe import escape

# El arnes del recorrido, reutilizado tal cual (no se duplica «como se ingiere»).
from test_panel_apply_desde_la_ui import (  # noqa: F401
    JUEGO_A,
    JUEGO_B,
    _boveda_de_dos_juegos,
    _conceder_y_elegir,
    _gestor_de,
    _aplicable,
    _aprobar_alta_panel,
    _sellado_esperado,
    _aviso_de,
    _bloque_aviso,
    _bloque_plan,
    _cliente,
    _cookie,
    _csrf,
    _decidir,
    _entorno_limpio,
    _filas_de_plan,
    _grafo_de_mentira,
    _ingerir,
    _panel,
    _pantalla_operaciones,
    _propuesta_con_altas,
    _propuestas,
    _salud_aislada,
    _sellar,
    almacenes,
    auth_on,
    cola,
    operador,
    paneles_on,
    real_app,
)
from test_corte_altas_de_entidad import corrida  # noqa: F401  (fixture)

WS = "ws-n3"
JOB = "job-n3"


class _Omitida:
    """Lo que `OmittedProjection.to_dict()` devuelve, sin importar el motor."""

    def __init__(self, proposal_id: str, code: str):
        self._d = {"proposal_id": proposal_id, "code": code}

    def to_dict(self) -> dict:
        return dict(self._d)


def _propuesta(pid: str, sujeto: str, objeto: str, predicado: str, nombres: dict) -> dict:
    return {
        "proposal_id": pid,
        "proposal": {"subject": sujeto, "object": objeto, "predicate": predicado},
        "resolution": {"subject": sujeto, "object": objeto},
        "plan_context_by_run": {JOB: {"entity_altas": {
            k: {"name": v} for k, v in nombres.items()
        }}},
    }


def _plan_en(almacen: SQLiteReviewStore, plan_id: str, omitidas_json, **extra) -> dict:
    return almacen.seal_plan(
        workspace=WS, job_id=JOB, plan_id=plan_id,
        plan_json="{}", plan_hash="h" * 64, decision_ids=[], proposal_ids=[],
        sealed_at="2026-01-01T00:00:00Z", expected_decision_ids=[],
        projections_omitted_json=omitidas_json, **extra,
    )


# ---------------------------------------------------------------------------
# N3 -- la omision dice CUAL, y el hecho negado no cuenta
# ---------------------------------------------------------------------------
def test_entradas_de_omision_identifican_la_relacion_y_descartan_el_hecho_negado():
    aprobadas = [
        _propuesta("p1", "entity:a", "entity:b", "LEADS",
                   {"entity:a": "Ilaria <b>Vandreth</b>", "entity:b": "Casa del Ciervo"}),
        _propuesta("p2", "entity:a", "entity:b", "LEADS", {}),
    ]
    entradas = va.entradas_de_omision(
        [_Omitida("p1", "PROJECTION_ALTA_NOT_IN_PLAN"),
         _Omitida("p2", "PROJECTION_NEGATED_FACT")],
        aprobadas, JOB,
    )
    assert [e["proposal_id"] for e in entradas] == ["p1"], (
        "RC2-05 N3 NEGADO: un hecho negado se cuenta como relacion aprobada que no "
        f"se anade: {entradas}"
    )
    entrada = entradas[0]
    assert (entrada["subject"], entrada["predicate"], entrada["object"]) == (
        "Ilaria <b>Vandreth</b>", "LEADS", "Casa del Ciervo"
    ), f"RC2-05 N3 RELACION: la omision no identifica cual es la relacion: {entrada}"
    assert entrada["code"] == "PROJECTION_ALTA_NOT_IN_PLAN"


def test_las_omisiones_persistidas_se_leen_con_la_relacion_y_sin_el_hecho_negado():
    crudo = json.dumps([
        {"proposal_id": "p1", "code": "PROJECTION_ALTA_NOT_IN_PLAN",
         "subject": "A", "predicate": "LEADS", "object": "B"},
        {"proposal_id": "p2", "code": "PROJECTION_NEGATED_FACT",
         "subject": "C", "predicate": "LEADS", "object": "D"},
    ])
    leidas = va._proyecciones_omitidas_de({"projections_omitted_json": crudo})
    assert len(leidas) == 1, f"RC2-05 N3 NEGADO: se leyo el hecho negado como omision: {leidas}"
    assert (leidas[0]["sujeto"], leidas[0]["predicado"], leidas[0]["objeto"]) == (
        "A", "LEADS", "B"
    ), f"RC2-05 N3 RELACION: la lectura pierde la relacion: {leidas}"
    assert va._proyecciones_omitidas_de({"projections_omitted_json": None}) == ()
    assert va._proyecciones_omitidas_de({}) == ()


def test_la_nota_del_apply_distingue_aplicado_con_omisiones():
    con = va.notas_con_omisiones(["X"], ({"code": "PROJECTION_ALTA_NOT_IN_PLAN"},))
    assert "APPLY_RELATIONS_NOT_PROJECTED" in con, (
        "RC2-05 H7 NOTA: el apply con relaciones fuera no deja su nota"
    )
    sin = va.notas_con_omisiones(["X"], ())
    assert sin == ["X"], f"RC2-05 H7 NOTA: el apply entero lleva la nota de omision: {sin}"


def test_el_evento_de_auditoria_distingue_aplicado_con_omisiones(tmp_path):
    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    con = json.dumps([{"proposal_id": "p1", "code": "PROJECTION_ALTA_NOT_IN_PLAN"}])
    plan = _plan_en(almacen, "plan:con", con)
    almacen.claim_for_apply(plan_id=plan["plan_id"], now="2026-01-01T00:00:01Z")
    almacen.record_apply_result(
        plan_id=plan["plan_id"], apply_id="apply:" + "a" * 32, ok=True,
        now="2026-01-01T00:00:02Z", applied_operations=1, notes=[], complete=True,
    )
    sin = _plan_en(almacen, "plan:sin", None)
    almacen.claim_for_apply(plan_id=sin["plan_id"], now="2026-01-01T00:00:03Z")
    almacen.record_apply_result(
        plan_id=sin["plan_id"], apply_id="apply:" + "b" * 32, ok=True,
        now="2026-01-01T00:00:04Z", applied_operations=1, notes=[], complete=True,
    )
    eventos = [e for e in almacen.audit_events(WS) if e["event_type"] == "REVIEW_PLAN_APPLIED"]
    por_plan = {e["plan_id"]: e for e in eventos}
    assert por_plan["plan:con"].get("projections_omitted") == 1, (
        "RC2-05 N3 AUDITORIA: el evento de un apply con omisiones no lo distingue "
        f"del de un apply entero: {por_plan['plan:con']}"
    )
    assert por_plan["plan:con"].get("projections_omitted_codes") == ["PROJECTION_ALTA_NOT_IN_PLAN"]
    assert "projections_omitted" not in por_plan["plan:sin"], (
        "RC2-05 N3 AUDITORIA: un apply entero lleva campo de omisiones"
    )


# ---------------------------------------------------------------------------
# N6 -- un almacen ANTERIOR migra y se lee
# ---------------------------------------------------------------------------
def test_un_almacen_anterior_sin_la_columna_migra_y_se_lee(tmp_path):
    ruta: Path = tmp_path / "antiguo.sqlite"
    esquema_viejo = store_mod.SCHEMA.replace("  projections_omitted_json TEXT,\n", "")
    assert esquema_viejo != store_mod.SCHEMA, "el esquema actual ya no trae la columna"
    conexion = sqlite3.connect(ruta)
    conexion.executescript(esquema_viejo)
    conexion.execute(
        """INSERT INTO sealed_plans
           (plan_id, workspace, job_id, revision, state, plan_json, plan_hash,
            decision_ids_json, proposal_ids_json, sealed_at)
           VALUES ('plan:viejo', ?, ?, 1, 'sealed', '{}', ?, '[]', '[]', '2025-01-01T00:00:00Z')""",
        (WS, JOB, "h" * 64),
    )
    conexion.commit()
    columnas = {f[1] for f in conexion.execute("PRAGMA table_info(sealed_plans)")}
    conexion.close()
    assert "projections_omitted_json" not in columnas, "la premisa (almacen viejo) no se cumple"

    almacen = SQLiteReviewStore(ruta)  # abrirlo migra
    with almacen.connection() as c:
        columnas = {f["name"] for f in c.execute("PRAGMA table_info(sealed_plans)")}
    assert "projections_omitted_json" in columnas, (
        "RC2-05 MIGRACION: abrir un almacen anterior no anade la columna nueva"
    )
    fila = almacen.last_plan(workspace=WS, job_id=JOB)
    assert fila is not None and fila["plan_id"] == "plan:viejo"
    # AUSENCIA DE CONSTANCIA, no «sin omisiones»: la pantalla no afirma nada.
    assert va._proyecciones_omitidas_de(fila) == ()
    assert va.causa_de_superseded(fila) == "PLAN_SUPERSEDED"
    # Y el almacen migrado sigue sellando con la columna nueva.
    nuevo = _plan_en(almacen, "plan:nuevo", json.dumps(
        [{"proposal_id": "p", "code": "PROJECTION_NO_ANCHOR"}]))
    assert len(va._proyecciones_omitidas_de(nuevo)) == 1


# ---------------------------------------------------------------------------
# N4 -- «lo que iba a crear ya existe» dice su causa y no invita a repetir
# ---------------------------------------------------------------------------
class _R:
    def __init__(self, code, detail):
        self.code, self.detail = code, detail


_PLAN_CON_TRES_OPERACIONES = {"mutation_operations": [
    {"operation_id": "op:alta", "operation_type": "CREATE_ENTITY", "decision_id": "d-alta"},
    {"operation_id": "op:afirm", "operation_type": "CREATE_ASSERTION", "decision_id": "d-afirm"},
    {"operation_id": "op:rel", "operation_type": "PROJECT_RELATION", "decision_id": "d-afirm"},
]}


def test_el_rechazo_por_entidad_que_ya_existe_dice_su_causa():
    # Sin saber que operacion choco (rechazo suelto), cada codigo tiene su frase.
    assert va._codigo_de_rechazo(["EXEC_TARGET_ALREADY_EXISTS"]) == "APPLY_REJECTED_YA_EXISTE", (
        "RC2-05 N4 RECHAZO: EXEC_TARGET_ALREADY_EXISTS sale como un rechazo generico"
    )
    # N9: el ancla que no se creo aqui NO es «volver a dar de alta»: otra frase.
    assert va._codigo_de_rechazo(["EXEC_ANCHOR_NOT_CREATED_HERE"]) == (
        "APPLY_REJECTED_ANCLA_YA_APLICADA"
    ), "RC2-05 N9 ANCLA: el ancla no creada aqui se explica con la frase del alta repetida"
    assert va._codigo_de_rechazo(["EXEC_ALGO_NUEVO"]) == "APPLY_REJECTED"


def test_el_conflicto_se_clasifica_por_la_operacion_que_choco():
    """N8: la causa y el remedio dependen de QUE operacion choco, y eso sale del
    plan sellado (tipo de la operacion), no del texto del rechazo."""
    alta = va.clasificar_conflicto(
        [_R("EXEC_TARGET_ALREADY_EXISTS", {"operation_id": "op:alta"})],
        _PLAN_CON_TRES_OPERACIONES)
    assert alta and alta["nota"] == va.NOTA_CONFLICTO_DE_ENTIDAD, (
        f"RC2-05 N8 CLASE: un alta repetida no se clasifica como alta: {alta}"
    )
    assert alta["operador"] == "APPLY_REJECTED_YA_EXISTE" and alta["decision_id"] == "d-alta"
    afirmacion = va.clasificar_conflicto(
        [_R("EXEC_TARGET_ALREADY_EXISTS", {"operation_id": "op:afirm"})],
        _PLAN_CON_TRES_OPERACIONES)
    assert afirmacion and afirmacion["nota"] == va.NOTA_CONFLICTO_DE_AFIRMACION, (
        "RC2-05 N8 CLASE: una afirmacion repetida se trata como un alta repetida "
        f"(y bloquearia el boton para siempre): {afirmacion}"
    )
    assert afirmacion["operador"] == "APPLY_REJECTED_AFIRMACION_YA_EXISTE"
    ancla = va.clasificar_conflicto(
        [_R("EXEC_ANCHOR_NOT_CREATED_HERE", {"operation_id": "op:rel"})],
        _PLAN_CON_TRES_OPERACIONES)
    assert ancla and ancla["nota"] == va.NOTA_CONFLICTO_DE_ANCLA
    assert ancla["operador"] == "APPLY_REJECTED_ANCLA_YA_APLICADA"
    # Lo que no es de esta familia, o no se puede situar, NO se clasifica.
    assert va.clasificar_conflicto(
        [_R("EXEC_ALGO_NUEVO", {"operation_id": "op:alta"})],
        _PLAN_CON_TRES_OPERACIONES) is None
    assert va.clasificar_conflicto(
        [_R("EXEC_TARGET_ALREADY_EXISTS", {"operation_id": "op:desconocida"})],
        _PLAN_CON_TRES_OPERACIONES) is None
    assert va.clasificar_conflicto([], _PLAN_CON_TRES_OPERACIONES) is None


def test_cada_conflicto_deja_su_causa_de_superseded_y_ninguno_bloquea_preparar():
    """#301: preparar de nuevo LEE el grafo, asi que ya no repite el choque del
    alta: es justo el remedio, y la pantalla tiene que ofrecerlo siempre."""
    for nota, superseded in (
        (va.NOTA_CONFLICTO_DE_ENTIDAD, "PLAN_SUPERSEDED_YA_EXISTE"),
        (va.NOTA_CONFLICTO_DE_AFIRMACION, "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE"),
        (va.NOTA_CONFLICTO_DE_ANCLA, "PLAN_SUPERSEDED_ANCLA_YA_APLICADA"),
    ):
        fila = {"apply_notes_json": json.dumps([nota])}
        assert va.causa_de_superseded(fila) == superseded, (
            f"RC2-05 N4 SUPERSEDED: la nota {nota} no deja su causa {superseded}"
        )
        estado = va.EstadoDelPlan(estado="superseded", aprobadas=1, causa_superseded=superseded)
        assert estado.sellable is True, (
            f"RC2-05 N8 BLOQUEO: {superseded} sellable={estado.sellable}; preparar de "
            "nuevo es el remedio y no se ofrece"
        )
    generico = {"apply_notes_json": json.dumps(["APPLY_FAILED"])}
    assert va.causa_de_superseded(generico) == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO"
    ordinario = va.EstadoDelPlan(estado="superseded", aprobadas=1,
                                 causa_superseded="PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO")
    assert ordinario.sellable is True


def test_decisiones_cambiaron_compara_las_selladas_con_las_activas():
    fila = {"proposal_ids_json": json.dumps(["p1", "p2"]),
            "decision_ids_json": json.dumps(["d1", "d2"])}
    assert va.decisiones_cambiaron(fila, {"p1": "d1", "p2": "d2"}) is False
    assert va.decisiones_cambiaron(fila, {"p1": "d1", "p2": "d9"}) is True, (
        "RC2-05 N8 LEVANTA: una decision corregida no cuenta como cambio"
    )
    assert va.decisiones_cambiaron(fila, {"p1": "d1"}) is True, (
        "RC2-05 N8 LEVANTA: una propuesta que ya no esta aprobada no cuenta como cambio"
    )
    # Sin dato legible no se bloquea a ciegas.
    assert va.decisiones_cambiaron({}, {"p1": "d1"}) is True


def _servicio_con_plan_superseded(tmp_path, monkeypatch, notas, activas):
    """Un servicio con un plan `superseded` por `notas` y las decisiones `activas`
    (proposal_id -> decision_id) que la corrida tiene AHORA."""
    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    plan = almacen.seal_plan(
        workspace=WS, job_id=JOB, plan_id="plan:conflicto",
        plan_json=json.dumps(_PLAN_CON_TRES_OPERACIONES), plan_hash="h" * 64,
        decision_ids=["d1", "d2"], proposal_ids=["p1", "p2"],
        sealed_at="2026-01-01T00:00:00Z", expected_decision_ids=[],
    )
    almacen.claim_for_apply(plan_id=plan["plan_id"], now="2026-01-01T00:00:01Z")
    almacen.record_apply_result(plan_id=plan["plan_id"], apply_id=None, ok=False,
                                now="2026-01-01T00:00:02Z", notes=notas)
    servicio = object.__new__(va.ReviewApplyService)
    # `store` es una propiedad del servicio (el almacen de planes): se sustituye
    # en la clase, y `monkeypatch` lo deshace al terminar el caso.
    monkeypatch.setattr(va.ReviewApplyService, "store", property(lambda self: almacen))
    aprobadas = [
        _propuesta(pid, "entity:a", "entity:b", "LEADS", {"entity:a": "Ilaria", "entity:b": "Casa"})
        | {"proposal_id": pid}
        for pid in activas
    ]
    monkeypatch.setattr(servicio, "_habilitado", lambda workspace: True)
    monkeypatch.setattr(servicio, "_aprobadas",
                        lambda workspace, job_id, autores=None: (aprobadas, dict(activas), 0, []))
    return servicio


def test_tras_un_alta_que_ya_existia_se_ofrece_preparar_y_se_dice_cual_choco(
    tmp_path, monkeypatch
):
    """N8 + #301: la pantalla dice CUAL propuesta nombra el alta que choco y
    ofrece preparar de nuevo (el sellado ya no volvera a crearla)."""
    notas = [va.NOTA_CONFLICTO_DE_ENTIDAD, va.PREFIJO_PROPUESTA_EN_CONFLICTO + "p2"]
    igual = _servicio_con_plan_superseded(
        tmp_path, monkeypatch, notas, {"p1": "d1", "p2": "d2"}).estado(
        workspace=WS, job_id=JOB)
    assert igual.causa_superseded == "PLAN_SUPERSEDED_YA_EXISTE"
    assert igual.sellable is True, (
        "RC2-05 N8 BLOQUEO: tras un alta que ya existia no se ofrece preparar de nuevo"
    )
    assert igual.conflicto and igual.conflicto["sujeto"] == "Ilaria", (
        f"RC2-05 N8 CULPABLE: la pantalla no dice CUAL propuesta choco: {igual.conflicto}"
    )
    assert igual.conflicto["predicado"] == "LEADS" and igual.conflicto["objeto"] == "Casa"


def test_cambiar_una_decision_cambia_la_causa_y_olvida_el_culpable(tmp_path, monkeypatch):
    notas = [va.NOTA_CONFLICTO_DE_ENTIDAD, va.PREFIJO_PROPUESTA_EN_CONFLICTO + "p2"]
    # El revisor rechazo p2: ya no esta entre las aprobadas.
    cambiado = _servicio_con_plan_superseded(
        tmp_path, monkeypatch, notas, {"p1": "d1"}).estado(workspace=WS, job_id=JOB)
    assert cambiado.sellable is True
    assert cambiado.causa_superseded == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO", (
        "RC2-05 N8 LEVANTA: tras cambiar una decision la pantalla sigue culpando al "
        f"choque anterior: {cambiado.causa_superseded}"
    )
    assert cambiado.conflicto is None


def test_un_conflicto_de_afirmacion_dice_cual_y_no_bloquea(tmp_path, monkeypatch):
    notas = [va.NOTA_CONFLICTO_DE_AFIRMACION, va.PREFIJO_PROPUESTA_EN_CONFLICTO + "p1"]
    estado = _servicio_con_plan_superseded(
        tmp_path, monkeypatch, notas, {"p1": "d1", "p2": "d2"}).estado(
        workspace=WS, job_id=JOB)
    assert estado.causa_superseded == "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE"
    assert estado.sellable is True, (
        "RC2-05 N8 BLOQUEO: una afirmacion repetida bloquea el boton de preparar"
    )
    assert estado.conflicto and estado.conflicto["predicado"] == "LEADS"


def test_la_propuesta_culpable_se_identifica_por_la_decision_del_motor(monkeypatch):
    """La decision de una operacion del plan es la de la corrida (`decisions[...]`
    del sobre), no la humana: CI midio que comparar con la humana no encuentra nada."""
    servicio = object.__new__(va.ReviewApplyService)
    p1 = _propuesta("p1", "entity:a", "entity:b", "LEADS", {})
    p1["plan_context_by_run"][JOB]["decisions"] = {"p1": {"decision_id": "motor-1"}}
    p2 = _propuesta("p2", "entity:a", "entity:b", "LEADS", {})
    p2["plan_context_by_run"][JOB]["decisions"] = {"p2": {"decision_id": "motor-2"}}
    monkeypatch.setattr(servicio, "_aprobadas",
                        lambda workspace, job_id, autores=None: ([p1, p2], {"p1": "humana-1", "p2": "humana-2"}, 0, []))
    assert servicio._propuesta_de_decision(WS, JOB, "motor-2") == "p2", (
        "RC2-05 N8 CULPABLE: no se identifica la propuesta por la decision del motor"
    )
    assert servicio._propuesta_de_decision(WS, JOB, "humana-2") is None
    assert servicio._propuesta_de_decision(WS, JOB, None) is None


def test_los_catalogos_cubren_los_codigos_nuevos():
    nuevos = ("APPLY_REJECTED_YA_EXISTE", "PLAN_SUPERSEDED_YA_EXISTE",
              "APPLY_REJECTED_AFIRMACION_YA_EXISTE", "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE",
              "APPLY_REJECTED_ANCLA_YA_APLICADA", "PLAN_SUPERSEDED_ANCLA_YA_APLICADA")
    for codigo in nuevos:
        assert codigo in va.CODIGOS
        frase = panel_errors.CATALOGO.get(codigo, "")
        assert frase and "EXEC_" not in frase, f"RC2-05 N4 RECHAZO: frase de {codigo}: {frase!r}"
        # N8(c): el remedio lo tiene quien revisa; no se le manda a administracion.
        assert "administra" not in frase.lower(), (
            f"RC2-05 N8 TEXTO: {codigo} manda a quien administra algo que arregla quien revisa"
        )
    # N9: dos frases distintas, cada una con SU causa.
    alta = panel_errors.CATALOGO["APPLY_REJECTED_YA_EXISTE"]
    ancla = panel_errors.CATALOGO["APPLY_REJECTED_ANCLA_YA_APLICADA"]
    assert alta != ancla
    assert "no des de alta" not in ancla.lower(), (
        "RC2-05 N9 ANCLA: la frase del ancla manda a no dar de alta algo que el operador no dio"
    )
    assert "ya esta" in alta.lower() or "ya existe" in alta.lower()


# ---------------------------------------------------------------------------
# N3 -- el acuse parcial no se pinta como exito, y lo pintado se escapa
# ---------------------------------------------------------------------------
def test_el_acuse_de_exito_parcial_se_pinta_como_aviso_y_no_como_exito():
    from app.routers import chassis_operations as co

    for codigo in ("PLAN_APPLIED_SIN_PROYECCION", "PLAN_SEALED_SIN_PROYECCION",
                   "PLAN_SEALED_SIN_PROYECCION_ALTA"):
        acuse = co._aviso(codigo, None, None)
        assert acuse["tipo"] == "aviso", (
            f"RC2-05 N3 TIPO: {codigo} se pinta con el tipo {acuse['tipo']!r}, el del exito pleno"
        )
    assert co._aviso("PLAN_APPLIED", None, None)["tipo"] == "ok"
    assert co._aviso("PLAN_SEALED", None, None)["tipo"] == "ok"


def test_las_plantillas_escapan_lo_que_pintan():
    from app.main import templates

    entorno = templates.env
    activo = entorno.autoescape
    activo = activo("chassis/operations.html") if callable(activo) else bool(activo)
    assert activo, (
        "RC2-05 N3 ESCAPADO: la plantilla del plan no escapa; los nombres de las "
        "entidades que pinta vienen del texto de la fuente"
    )
    pintado = entorno.from_string("{{ x }}", globals={}).render(x="<script>")
    assert "<script>" not in pintado


# ---------------------------------------------------------------------------
# N7 -- la irrevocabilidad del alta, medida sobre la API
# ---------------------------------------------------------------------------
def test_ningun_camino_del_producto_revoca_un_alta(tmp_path):
    """N7/N11. Dos comprobaciones, y se declara lo que cada una es.

    * POR EFECTO (la que sostiene el limite H4): tras aprobar un alta, repetir la
      aprobacion no la quita ni la duplica, y la unica ruta que muta altas es la
      de aprobar. Se lee la TABLA DE RUTAS de la aplicacion, no nombres de metodo.
    * POR SUPERFICIE (una red, no una prueba): ningun metodo del almacen o del
      servicio con «alta» en el nombre suena a quitarla. Si alguien anade un
      revocador con otro nombre, la parte de efecto es la que debe saltar al
      revisar la tabla de rutas.
    """
    from app.chassis import iter_mounted_routes, route_path, write_methods
    from app.main import app as aplicacion
    from app.routers import chassis_operations as co

    # Se recorre la app con el censo aplanado, no `app.routes` a pelo: las rutas
    # del chasis cuelgan de routers montados (medido en CI: la enumeracion plana
    # devuelve el conjunto vacio).
    mutadoras = sorted(
        (route_path(ruta), sorted(write_methods(ruta)))
        for ruta in iter_mounted_routes(aplicacion)
        if write_methods(ruta) and "alta" in route_path(ruta).lower()
    )
    assert len(mutadoras) == 1 and mutadoras[0][0].endswith(co._RUTA_ALTA) and (
        mutadoras[0][1] == ["POST"]
    ), (
        "RC2-05 IRREVOCABLE: hay mas de una ruta que muta altas, o una no es el "
        f"POST de aprobar: {mutadoras}"
    )
    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    for _ in range(2):
        almacen.approve_entity_alta(
            workspace=WS, job_id=JOB, entity_id="entity:x", entity_type="Person",
            approved_by="revisor", approved_at="2026-01-01T00:00:00Z")
    filas = almacen.entity_altas_aprobadas(workspace=WS, job_id=JOB)
    assert len(filas) == 1, (
        f"RC2-05 IRREVOCABLE: repetir la aprobacion de un alta deja {len(filas)} filas"
    )

    marcas = ("revoc", "revoke", "retir", "undo", "delete", "remove", "desaprob",
              "unapprove", "borr", "quit")
    nombres = [
        n for clase in (SQLiteReviewStore, va.ReviewApplyService)
        for n in dir(clase)
        if "alta" in n.lower() and not n.startswith("__")
    ]
    assert nombres, "premisa: debe haber metodos de alta que mirar"
    revocadores = [n for n in nombres if any(m in n.lower() for m in marcas)]
    assert revocadores == [], (
        f"RC2-05 IRREVOCABLE: aparece un camino que revoca altas ({revocadores}); "
        "el limite H4 declarado en docs/92 dejo de ser cierto"
    )


# ---------------------------------------------------------------------------
# H14 + H7 + N2 + N3, POR EL PANEL: sin aprobar el alta
# ---------------------------------------------------------------------------
def test_rc2_05_sin_aprobar_el_alta_el_acuse_dice_la_causa_y_el_plan_guarda_cual_relacion(
    operador, corrida, almacenes
):
    """Se aprueba la propuesta y NO sus altas.

    * el acuse dice la CAUSA y manda a donde se arregla, y NO aconseja aprobar
      sin advertir del caso «la entidad ya entro por otra ingesta» (N2);
    * la omision se PERSISTE con el plan e identifica CUAL relacion es (N3):
      extremos y predicado de la propuesta, escapados;
    * el acuse se pinta con el tipo `aviso`, no con el del exito pleno.

    ROJA ASI: `RC2-05 ACUSE GENERICO: ...`, `RC2-05 OMISION MUDA: ...` o
    `RC2-05 N3 RELACION: ...`.
    """
    job_id = corrida["job_id"]
    propuesta, altas = _propuesta_con_altas(corrida["propuestas"], job_id)
    assert propuesta is not None, "RC2-05 SIN CORPUS: no hay propuesta con extremo alta"
    _decidir(propuesta, "APPROVE")
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "PLAN_SEALED_SIN_PROYECCION_ALTA", (
        "RC2-05 ACUSE GENERICO: con todas las relaciones omitidas por un alta ausente "
        f"el acuse es {aviso!r}"
    )
    pantalla = _pantalla_operaciones(operador, job_id, aviso)
    bloque = _bloque_aviso(pantalla)
    assert 'data-aviso-tipo="aviso"' in bloque, (
        "RC2-05 N3 TIPO: el acuse de exito parcial se pinta como el exito pleno"
    )
    assert "entidades nuevas" in bloque, "RC2-05 ACUSE GENERICO: no manda a la pantalla de altas"
    # N2 + #301: el acuse dice que pasa si esa entidad ya entro por otra
    # ingesta --no se crea otra vez y se ofrece usarla-- y ya no prohibe
    # aprobarla (aprobarla ya no aborta nada). La rama «si ya lo tiene»
    # (inalcanzable) no esta.
    assert "ya está en el conocimiento" in bloque and "no se creará otra vez" in bloque, (
        "RC2-05 ACUSE GENERICO: el acuse no dice que pasa con un alta que ya existe"
    )
    assert "«Usar la entidad que ya existe»" in bloque, (
        "RC2-05 ACUSE GENERICO: el acuse no nombra la accion real (usar la existente)"
    )
    assert "NO la apruebes" not in bloque and "no se puede deshacer" not in bloque, (
        "RC2-05 ACUSE GENERICO: el acuse sigue prohibiendo aprobar un alta que ya no aborta"
    )
    assert "si ya lo tiene" not in bloque.lower(), (
        "RC2-05 ACUSE GENERICO: queda la rama inalcanzable «si ya lo tiene»"
    )
    assert "avisa a quien administra" not in bloque.lower(), (
        "RC2-05 ACUSE GENERICO: el acuse manda al administrador por algo que arregla "
        "quien revisa"
    )

    fila = [f for f in _filas_de_plan(almacenes["base"]) if f["state"] == "sealed"][0]
    guardadas = json.loads(fila["projections_omitted_json"] or "[]")
    assert guardadas and all(g["code"] == "PROJECTION_ALTA_NOT_IN_PLAN" for g in guardadas), (
        f"RC2-05 OMISION MUDA: el plan sellado no guarda sus relaciones omitidas: {guardadas}"
    )
    marcado = _bloque_plan(_panel(operador, job_id))["texto"]
    assert 'data-plan-aviso="RELACIONES_NO_PROYECTADAS"' in marcado, (
        "RC2-05 OMISION MUDA: la pantalla del plan no dice que falta una relacion aprobada"
    )
    assert 'data-relacion-omitida="PROJECTION_ALTA_NOT_IN_PLAN"' in marcado

    # N3: CUAL relacion. Los extremos salen del nombre que la corrida declaro
    # (o del identificador) y se pintan escapados; el predicado, el de la
    # propuesta.
    declaradas = corrida["declaradas"]
    resolucion = propuesta["resolution"]

    def _nombre(entity_id):
        return str((declaradas.get(entity_id) or {}).get("name") or entity_id)

    esperado_sujeto = str(escape(_nombre(resolucion["subject"])))
    esperado_objeto = str(escape(_nombre(resolucion["object"])))
    assert f"<span data-relacion-sujeto>{esperado_sujeto}</span>" in marcado, (
        "RC2-05 N3 RELACION: la pantalla no identifica el sujeto de la relacion omitida"
    )
    assert f"<span data-relacion-objeto>{esperado_objeto}</span>" in marcado, (
        "RC2-05 N3 RELACION: la pantalla no identifica el objeto de la relacion omitida"
    )
    predicado = str(escape(propuesta["proposal"]["predicate"]))
    assert f"<span data-relacion-predicado>{predicado}</span>" in marcado, (
        "RC2-05 N3 RELACION: la pantalla no dice el predicado de la relacion omitida"
    )


def test_el_log_dice_que_operacion_provoco_un_rechazo_por_entidad_existente():
    """N4: el rechazo entra en el mecanismo de causas del log (#296), con el id de
    la operacion y no con el texto del rechazo."""

    class _R:
        def __init__(self, code, detail):
            self.code, self.detail = code, detail

    causas = va._causas_de_rechazo([
        _R("EXEC_TARGET_ALREADY_EXISTS", {"operation_id": "op:alta:entity:x", "target_id": "t"}),
        _R("EXEC_ANCHOR_NOT_CREATED_HERE", {"operation_id": "op:c:project"}),
        _R("EXEC_ALGO_NUEVO", {"operation_id": "op:z"}),
    ])
    assert causas == [
        "EXEC_TARGET_ALREADY_EXISTS/op:alta:entity:x",
        "EXEC_ANCHOR_NOT_CREATED_HERE/op:c:project",
    ], f"RC2-05 N4 LOG: el log no dice que operacion choco con lo que ya existia: {causas}"


# ===========================================================================
# #301 -- EL SELLADO LEE EL GRAFO (con el doble del arnes: sin Neo4j)
# ===========================================================================
# Lo que depende de Cypher real (ambito evaluado por el servidor, sesion de
# lectura que no puede escribir, carreras) se mide contra Neo4j real en
# `test_panel_apply_desde_la_ui.py` y en el modulo del motor. Prefijo de cada
# fallo: `RC2-05B <CAUSA>:`.

def _hasta_aprobar_con_alta(operador, corrida):
    """Aprueba una propuesta con extremo alta y sus altas. `(job, propuesta, altas)`."""
    job_id = corrida["job_id"]
    propuesta, altas = _propuesta_con_altas(corrida["propuestas"], job_id)
    assert propuesta is not None and altas, (
        "RC2-05B SIN CORPUS: no hay propuesta con extremo alta en el corpus"
    )
    _decidir(propuesta, "APPROVE")
    for entity_id in altas:
        tipo = (corrida["declaradas"].get(entity_id) or {}).get("entity_type") or "Character"
        assert _aprobar_alta_panel(operador, job_id, entity_id, tipo) == "ALTA_APPROVED"
    return job_id, propuesta, altas


def _como_si_otra_ingesta_la_hubiera_creado(doble, entity_ids, version=4):
    import grafo_doble  # noqa: PLC0415

    for entity_id in entity_ids:
        doble.filas.append({
            "entity_id": entity_id, "entity_type": "Character", "name": entity_id,
            "aliases": [], "version": version, "state_hash": grafo_doble.HASH_FALSO,
            "partida_id": None, "status": "ACTIVE", "labels": ["V3Entity"],
            # La escribio un plan que NO es de esta corrida.
            "written_by_plan_hash": "f" * 64,
        })


def _enlazar(operador, job_id, entity_id):
    return operador.post(
        "/panel/operations/enlaces",
        data={"trabajo": job_id, "entidad": entity_id, "csrf_token": _csrf(operador)},
    )


def _sellada(base):
    filas = [f for f in _filas_de_plan(base) if f["state"] == "sealed"]
    assert len(filas) == 1, f"se esperaba un plan vigente: {[f['state'] for f in _filas_de_plan(base)]}"
    return filas[0]


def test_301_el_origen_de_esta_ingesta_es_la_misma_cadena_en_motor_y_visor():
    assert va.ORIGEN_ESTA_INGESTA == va._motor().review_plan.ORIGIN_THIS_RUN, (
        "RC2-05B ORIGEN: el visor y el motor nombran distinto lo creado por esta ingesta"
    )


def test_301_un_alta_que_ya_existe_se_dice_y_se_resuelve_con_la_accion_real(
    operador, corrida, almacenes, _grafo_de_mentira
):
    """Puntos 1, 3 y 5 por el panel. La entidad aprobada como alta YA esta (la
    puso otra ingesta): no se crea, el acuse lo dice y manda a la accion que
    existe; la pantalla de entidades nuevas la ofrece; aprobarla invalida lo
    preparado; al volver a preparar la relacion se ancla en ese nodo."""
    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    _como_si_otra_ingesta_la_hubiera_creado(_grafo_de_mentira, altas)
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "PLAN_SEALED_SIN_ENLACE", (
        f"RC2-05B ALTA EXISTENTE: el acuse de un alta que ya existe es {aviso!r}"
    )
    fila = _sellada(almacenes["base"])
    plan = json.loads(fila["plan_json"])
    creadas = {o["target_entity_id"] for o in plan["mutation_operations"]
               if o["operation_type"] == "CREATE_ENTITY"}
    assert not creadas & set(altas), (
        f"RC2-05B ALTA EXISTENTE: el plan vuelve a crear lo que ya esta: {creadas}"
    )
    omitidas = json.loads(fila["altas_omitidas_json"] or "[]")
    assert {o["entity_id"] for o in omitidas if o["code"] == "ALTA_ALREADY_IN_GRAPH"} == set(altas)
    assert "PROJECTION_EXISTING_NOT_CONFIRMED" in (fila["projections_omitted_json"] or "")
    vistas = json.loads(fila["existing_entities_json"] or "[]")
    assert {(v["entity_id"], v["origin"], v["linked"]) for v in vistas} == {
        (e, "ELSEWHERE", False) for e in altas
    }

    acuse = _bloque_aviso(_pantalla_operaciones(operador, job_id, aviso))
    assert 'data-aviso-tipo="aviso"' in acuse and "«Usar la entidad que ya existe»" in acuse, (
        "RC2-05B TEXTO: el acuse no se pinta como aviso o no nombra la accion real"
    )
    marcado = _bloque_plan(_panel(operador, job_id))["texto"]
    assert 'data-plan-aviso="ENLACES_PENDIENTES"' in marcado, (
        "RC2-05B TEXTO: la pantalla del plan no dice que hay entidades por enlazar"
    )
    assert 'data-relacion-omitida="PROJECTION_EXISTING_NOT_CONFIRMED"' in marcado

    pantalla = operador.get(f"/panel/operations/altas?trabajo={job_id}")
    assert pantalla.status_code == 200
    formularios = re.findall(r'<form[^>]*data-role="form-enlace".*?</form>', pantalla.text, re.S)
    assert all("/panel/operations/enlaces" in f for f in formularios)
    assert sorted(
        v for f in formularios for v in re.findall(r'name="entidad"[^>]*value="([^"]*)"', f)
    ) == sorted(altas), "RC2-05B ENLACE: la pantalla no ofrece usar la entidad que ya existe"
    assert 'data-alta-origen="otra"' in pantalla.text

    for entity_id in altas:
        respuesta = _enlazar(operador, job_id, entity_id)
        assert respuesta.status_code == 303
        destino = respuesta.headers["location"]
        assert destino.startswith("/panel/operations/altas?") and "aviso=ENLACE_APPROVED" in destino, (
            f"RC2-05B ENLACE: aprobar el enlace no acaba donde se pulso: {destino}"
        )
        assert _aviso_de(_enlazar(operador, job_id, entity_id)) == "ENLACE_YA_APROBADO"
    assert [f for f in _filas_de_plan(almacenes["base"]) if f["state"] == "sealed"] == [], (
        "RC2-05B ENLACE: aprobar el enlace no invalida lo preparado"
    )
    eventos = SQLiteReviewStore(almacenes["base"]).audit_events(propuesta["workspace"])
    assert {e.get("entity_id") for e in eventos if e["event_type"] == "ENTITY_LINK_APPROVED"} == set(altas), (
        "RC2-05B ENLACE AUDITADO: el enlace aprobado no esta en la cadena de auditoria"
    )

    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED", (
        "RC2-05B ENLACE: con el enlace aprobado lo preparado sigue dejando fuera la relacion"
    )
    plan = json.loads(_sellada(almacenes["base"])["plan_json"])
    assert not {o["target_entity_id"] for o in plan["mutation_operations"]
                if o["operation_type"] == "CREATE_ENTITY"} & set(altas)
    aristas = [o for o in plan["mutation_operations"] if o["operation_type"] == "PROJECT_RELATION"]
    assert aristas and all(
        {o["payload"]["subject_entity_id"], o["payload"]["object_entity_id"]} & set(altas)
        for o in aristas
    ), f"RC2-05B ENLACE: la relacion no se ancla en la entidad existente: {aristas}"
    for o in aristas:
        if o["target_entity_id"] in altas:
            assert o["expected_version"] == 4, (
                f"RC2-05B VERSION AL SELLAR: el ancla no es la version leida: {o}"
            )


def test_301_lo_que_creo_esta_misma_ingesta_se_reconoce_al_preparar_de_nuevo(
    operador, corrida, almacenes, _grafo_de_mentira
):
    """N1 en el visor: un nodo escrito por un plan de ESTA corrida (su
    `written_by_plan_hash`) no es «de otra ingesta»: no pide enlace y no se crea."""
    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    _aviso_de(_sellar(operador, job_id))
    propio = _sellada(almacenes["base"])["plan_hash"]
    _como_si_otra_ingesta_la_hubiera_creado(_grafo_de_mentira, altas)
    for fila in _grafo_de_mentira.filas:
        if fila["entity_id"] in altas:
            fila["written_by_plan_hash"] = propio
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "PLAN_SEALED", (
        f"RC2-05B N1: lo que creo esta misma ingesta se trata como ajeno: {aviso!r}"
    )
    fila = _sellada(almacenes["base"])
    assert {(v["entity_id"], v["origin"]) for v in json.loads(fila["existing_entities_json"])} == {
        (e, "THIS_RUN") for e in altas}
    assert not {o["target_entity_id"] for o in json.loads(fila["plan_json"])["mutation_operations"]
                if o["operation_type"] == "CREATE_ENTITY"} & set(altas)


def test_301_el_enlace_solo_acepta_lo_que_el_sellado_vio(
    operador, corrida, almacenes, _grafo_de_mentira
):
    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    assert _aviso_de(_enlazar(operador, job_id, "")) == "ENLACE_NO_SELECCIONADO"
    # Sin ningun sellado que la haya visto en el conocimiento, no hay enlace posible.
    assert _aviso_de(_enlazar(operador, job_id, altas[0])) == "ENLACE_DESCONOCIDO", (
        "RC2-05B ENLACE: se aprueba usar una entidad que ningun sellado vio en el conocimiento"
    )
    _aviso_de(_sellar(operador, job_id))
    assert _aviso_de(_enlazar(operador, job_id, altas[0])) == "ENLACE_DESCONOCIDO", (
        "RC2-05B ENLACE: se aprueba usar una entidad que el sellado no vio en el conocimiento"
    )
    assert _aviso_de(_enlazar(operador, job_id, "entity:inventada")) == "ENLACE_DESCONOCIDO"
    assert SQLiteReviewStore(almacenes["base"]).entity_enlaces_aprobados(
        workspace=propuesta["workspace"], job_id=job_id) == []
    _como_si_otra_ingesta_la_hubiera_creado(_grafo_de_mentira, altas)
    _aviso_de(_sellar(operador, job_id))
    assert _aviso_de(_enlazar(operador, job_id, altas[0])) == "ENLACE_APPROVED"


def test_301_lo_que_esta_fuera_del_ambito_no_se_revela_al_sellar(
    operador, corrida, almacenes, _grafo_de_mentira
):
    """Negativo: la MISMA entidad en otro workspace o en otra partida es «no
    visible», no «existe». El sellado sale igual que si no estuviera, aunque la
    lectura devuelva esas filas (el visor comprueba el ambito de cada una)."""
    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    import grafo_doble  # noqa: PLC0415

    for entity_id in altas:
        for workspace, partida in (("ws-ajeno", None), (propuesta["workspace"], "partida:ajena")):
            _grafo_de_mentira.extra_sellado.append({
                "entity_id": entity_id, "version": 3, "state_hash": grafo_doble.HASH_FALSO,
                "written_by_plan_hash": None, "workspace": workspace, "partida_id": partida,
            })
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == _sellado_esperado(propuesta, job_id, altas), (
        f"RC2-05B ORACULO: una entidad de otro ambito cambia el acuse: {aviso!r}"
    )
    fila = _sellada(almacenes["base"])
    assert json.loads(fila["existing_entities_json"] or "[]") == [], (
        "RC2-05B ORACULO: el sellado declara que existe algo de otro ambito"
    )
    creadas = {o["target_entity_id"] for o in json.loads(fila["plan_json"])["mutation_operations"]
               if o["operation_type"] == "CREATE_ENTITY"}
    assert set(altas) <= creadas


def test_301_el_sellado_lee_una_vez_en_modo_lectura_y_con_su_consulta(
    operador, corrida, _grafo_de_mentira
):
    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    _grafo_de_mentira.modos.clear()
    antes = len(_grafo_de_mentira.consultas)
    _aviso_de(_sellar(operador, job_id))
    nuevas = _grafo_de_mentira.consultas[antes:]
    assert _grafo_de_mentira.modos == [va.ACCESO_LECTURA] == ["READ"], (
        f"RC2-05B SOLO LECTURA: el sellado no abre la sesion en modo lectura: "
        f"{_grafo_de_mentira.modos}"
    )
    assert len(nuevas) == 1, f"RC2-05B SOLO LECTURA: mas de una lectura por sellado: {nuevas}"
    texto, parametros = nuevas[0]
    cypher = va._motor().cypher
    assert texto == cypher.read_entities_for_seal(
        parametros["ids"], parametros["ws"], parametros.get("partida_id")).cypher
    assert parametros["ws"] == propuesta["workspace"]
    resolucion = propuesta["resolution"]
    assert {resolucion["subject"], resolucion["object"], *altas} <= set(parametros["ids"])
    # CON LIMITE DE TIEMPO: el de las lecturas del visor (10 s por defecto).
    assert _grafo_de_mentira.limites == [va._limite_de_lectura()] and va._limite_de_lectura() > 0, (
        f"RC2-05B LIMITE: la lectura del sellado no lleva limite de tiempo: "
        f"{_grafo_de_mentira.limites}"
    )


class _DriverQueNoContesta:
    def session(self, **_kw):
        raise RuntimeError("el grafo no contesta (simulado)")

    def close(self):
        return None


def test_301_si_el_grafo_no_contesta_no_se_sella_y_se_dice(
    operador, corrida, almacenes, monkeypatch
):
    """Negativo: grafo caido = NO se sella. Ni una fila de plan, y el acuse dice
    que no se pudo comprobar el conocimiento."""
    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    monkeypatch.setattr(va, "_driver_de_lectura", lambda: _DriverQueNoContesta())
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "SEAL_GRAPH_UNAVAILABLE", (
        f"RC2-05B GRAFO CAIDO: con el grafo sin contestar se sello igual: {aviso!r}"
    )
    assert _filas_de_plan(almacenes["base"]) == [], (
        "RC2-05B GRAFO CAIDO: quedo un plan sellado sin haber leido el grafo"
    )
    acuse = _bloque_aviso(_pantalla_operaciones(operador, job_id, aviso))
    assert "No se ha podido comprobar el conocimiento" in acuse

    def abridor_que_falla():
        raise RuntimeError("sin conexion declarada (simulado)")

    monkeypatch.setattr(va, "_driver_de_lectura", abridor_que_falla)
    assert _aviso_de(_sellar(operador, job_id)) == "SEAL_GRAPH_UNAVAILABLE"
    assert _filas_de_plan(almacenes["base"]) == []


def test_301_con_el_driver_de_verdad_y_el_grafo_inalcanzable_tampoco_se_sella(
    operador, corrida, almacenes, monkeypatch, _grafo_de_mentira
):
    """El abridor DE VERDAD (`neo4j`), contra un puerto donde no escucha nadie."""
    from app.config import get_settings

    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    monkeypatch.setenv("S9K_NEO4J_URI", f"bolt://127.0.0.1:{puerto}")
    monkeypatch.setenv("S9K_NEO4J_USER", "neo4j")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD", "no-es-un-secreto")
    get_settings.cache_clear()
    monkeypatch.setattr(va, "_driver_de_lectura", _grafo_de_mentira.real_sellado)
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "SEAL_GRAPH_UNAVAILABLE", (
        f"RC2-05B GRAFO CAIDO: el driver real sin grafo no impide sellar: {aviso!r}"
    )
    assert _filas_de_plan(almacenes["base"]) == []


def test_301_aprobar_un_enlace_invalida_lo_preparado_queda_auditado_y_el_sellado_lo_vigila(
    tmp_path
):
    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    _plan_en(almacen, "plan:e1", None)
    hecho = almacen.approve_entity_link(
        workspace=WS, job_id=JOB, entity_id="entity:x", approved_by="panel:rev",
        approved_at="2026-01-01T00:00:01Z")
    assert hecho["nuevo"] and hecho["planes_invalidados"] == 1, (
        f"RC2-05B GUARDA ENLACES: aprobar un enlace no invalida lo preparado: {hecho}"
    )
    assert almacen.last_plan(workspace=WS, job_id=JOB)["state"] == "superseded", (
        "RC2-05B GUARDA ENLACES: lo preparado sigue vigente tras aprobar un enlace"
    )
    assert almacen.approve_entity_link(
        workspace=WS, job_id=JOB, entity_id="entity:x", approved_by="panel:otro",
        approved_at="2026-01-01T00:00:02Z")["nuevo"] is False
    assert [f["approved_by"] for f in almacen.entity_enlaces_aprobados(
        workspace=WS, job_id=JOB)] == ["panel:rev"]
    eventos = [e for e in almacen.audit_events(WS) if e["event_type"] == "ENTITY_LINK_APPROVED"]
    assert len(eventos) == 1 and eventos[0]["entity_id"] == "entity:x", (
        f"RC2-05B ENLACE AUDITADO: {eventos}"
    )
    try:
        _plan_en(almacen, "plan:e2", None, expected_link_ids=[])
        conflicto = False
    except SealConflict:
        conflicto = True
    assert conflicto and almacen.sealed_plan(workspace=WS, job_id=JOB) is None, (
        "RC2-05B GUARDA ENLACES: se sello con un conjunto de enlaces que ya no es el vigente"
    )
    _plan_en(almacen, "plan:e3", None, expected_link_ids=["entity:x"])
    assert almacen.sealed_plan(workspace=WS, job_id=JOB)["plan_id"] == "plan:e3"


def test_301_la_auditoria_dice_que_ya_existia_y_que_altas_no_entraron(tmp_path):
    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    existentes = json.dumps([
        {"entity_id": "entity:a", "origin": "ELSEWHERE", "linked": False, "version": 1},
        {"entity_id": "entity:b", "origin": "THIS_RUN", "linked": False, "version": 0},
    ])
    plan = _plan_en(
        almacen, "plan:aud", None, existing_entities_json=existentes,
        altas_omitidas_json=json.dumps([{"entity_id": "entity:a", "code": "ALTA_ALREADY_IN_GRAPH"}]),
    )
    sellado = [e for e in almacen.audit_events(WS) if e["event_type"] == "REVIEW_PLAN_SEALED"][-1]
    assert sellado.get("existing_entities") == ["entity:a", "entity:b"], (
        f"RC2-05B AUDITORIA: el sellado no deja constancia de lo que ya existia: {sellado}"
    )
    assert sellado.get("pending_link") == ["entity:a"]
    almacen.claim_for_apply(plan_id=plan["plan_id"], now="2026-01-01T00:00:01Z")
    almacen.record_apply_result(plan_id=plan["plan_id"], apply_id="apply:" + "e" * 32, ok=True,
                                now="2026-01-01T00:00:02Z", applied_operations=1, notes=[],
                                complete=True)
    aplicado = [e for e in almacen.audit_events(WS) if e["event_type"] == "REVIEW_PLAN_APPLIED"][-1]
    assert aplicado.get("altas_omitted") == ["entity:a:ALTA_ALREADY_IN_GRAPH"], (
        f"RC2-05B AUDITORIA: «aplicado» calla el alta que no entro: {aplicado}"
    )
    sin = _plan_en(almacen, "plan:limpio", None)
    assert "existing_entities" not in [
        e for e in almacen.audit_events(WS) if e.get("plan_id") == sin["plan_id"]][0]


def _servicio_aplicado(tmp_path, monkeypatch, insumos, activas, enlaces=()):
    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    plan = almacen.seal_plan(
        workspace=WS, job_id=JOB, plan_id="plan:aplicado",
        plan_json=json.dumps(_PLAN_CON_TRES_OPERACIONES), plan_hash="a" * 64,
        decision_ids=["d1"], proposal_ids=["p1"], sealed_at="2026-01-01T00:00:00Z",
        expected_decision_ids=[],
        insumos_json=json.dumps(insumos) if insumos is not None else None,
    )
    almacen.claim_for_apply(plan_id=plan["plan_id"], now="2026-01-01T00:00:01Z")
    almacen.record_apply_result(plan_id=plan["plan_id"], apply_id="apply:" + "c" * 32,
                                ok=True, now="2026-01-01T00:00:02Z", applied_operations=3,
                                notes=[], complete=True)
    for entity_id in enlaces:
        almacen.approve_entity_link(workspace=WS, job_id=JOB, entity_id=entity_id,
                                    approved_by="panel:rev", approved_at="2026-01-01T00:00:03Z")
    servicio = object.__new__(va.ReviewApplyService)
    monkeypatch.setattr(va.ReviewApplyService, "store", property(lambda self: almacen))
    monkeypatch.setattr(servicio, "_habilitado", lambda workspace: True)
    aprobadas = [
        _propuesta(pid, "entity:a", "entity:b", "LEADS", {}) | {"proposal_id": pid}
        for pid in activas
    ]
    monkeypatch.setattr(servicio, "_aprobadas",
                        lambda workspace, job_id, autores=None: (aprobadas, dict(activas), 0, []))
    return servicio


_INSUMOS = {"decisiones": ["d1"], "altas": [], "enlaces": []}


def test_301_aplicado_sin_novedades_no_ofrece_preparar(tmp_path, monkeypatch):
    estado = _servicio_aplicado(tmp_path, monkeypatch, _INSUMOS, {"p1": "d1"}).estado(
        workspace=WS, job_id=JOB)
    assert estado.estado == "applied"
    assert estado.ampliable is False and estado.sellable is False, (
        "RC2-05B AMPLIABLE: sin nada nuevo se ofrece preparar otra vez lo mismo"
    )


def test_301_aplicado_con_una_decision_nueva_vuelve_a_ofrecer_preparar(tmp_path, monkeypatch):
    """N1: tras aplicar, aprobar otra relacion de la MISMA ingesta tiene camino."""
    estado = _servicio_aplicado(
        tmp_path, monkeypatch, _INSUMOS, {"p1": "d1", "p2": "d2"}).estado(
        workspace=WS, job_id=JOB)
    assert estado.ampliable is True and estado.sellable is True, (
        "RC2-05B AMPLIABLE: tras aplicar, una decision nueva no tiene como prepararse"
    )


def test_301_aplicado_con_un_enlace_nuevo_vuelve_a_ofrecer_preparar(tmp_path, monkeypatch):
    estado = _servicio_aplicado(
        tmp_path, monkeypatch, _INSUMOS, {"p1": "d1"}, enlaces=["entity:a"]).estado(
        workspace=WS, job_id=JOB)
    assert estado.ampliable is True and estado.sellable is True, (
        "RC2-05B AMPLIABLE: tras aprobar usar una entidad existente no se puede preparar"
    )


def test_301_un_plan_aplicado_anterior_a_este_corte_no_se_amplia_a_ciegas(tmp_path, monkeypatch):
    estado = _servicio_aplicado(
        tmp_path, monkeypatch, None, {"p1": "d1", "p2": "d2"}).estado(workspace=WS, job_id=JOB)
    assert estado.ampliable is False and estado.sellable is False


def test_301_tras_aplicar_lo_nuevo_se_ofrece_en_la_pantalla(operador, corrida, almacenes):
    """La pantalla: aplicado y sin novedades no ofrece preparar; en cuanto se
    aprueba otra propuesta de la misma ingesta, SI, y dice por que."""
    job_id = corrida["job_id"]
    primera = _aplicable(corrida["propuestas"], job_id)
    assert primera is not None
    _decidir(primera, "APPROVE")
    _aviso_de(_sellar(operador, job_id))
    almacen = SQLiteReviewStore(almacenes["base"])
    fila = _sellada(almacenes["base"])
    almacen.claim_for_apply(plan_id=fila["plan_id"], now="2026-01-01T00:00:01Z")
    almacen.record_apply_result(plan_id=fila["plan_id"], apply_id="apply:" + "d" * 32, ok=True,
                                now="2026-01-01T00:00:02Z", applied_operations=1, notes=[],
                                complete=True)
    antes = _bloque_plan(_panel(operador, job_id))
    assert antes["atributos"].get("estado") == "applied"
    assert not antes["form_sellado"] and "data-plan-ampliable" not in antes["texto"]
    otra = next(p for p in corrida["propuestas"]
                if job_id in (p.get("package_runs") or ())
                and p["proposal_id"] != primera["proposal_id"])
    _decidir(otra, "APPROVE")
    despues = _bloque_plan(_panel(operador, job_id))
    assert despues["form_sellado"] and 'data-plan-ampliable="1"' in despues["texto"], (
        "RC2-05B AMPLIABLE: tras aplicar, la pantalla no ofrece preparar lo nuevo"
    )


def test_301_los_textos_nuevos_nombran_acciones_que_existen():
    """Cada frase que manda a «Usar la entidad que ya existe» habla de un boton
    que la pantalla pinta, dentro del formulario de la capacidad montada."""
    from app.chassis import capabilities_for_slot
    from app.routers import chassis_operations as co

    plantilla = (Path(co.__file__).resolve().parents[1] / "templates" / "chassis"
                 / "operations_altas.html").read_text(encoding="utf-8")
    boton = re.search(
        r'<form[^>]*data-role="form-enlace"[^>]*action="\{\{ url_for\(\'chassis_operations_enlace\'\) \}\}".*?'
        r"<button[^>]*>([^<]+)</button>", plantilla, re.S)
    assert boton, "RC2-05B TEXTO: no hay boton de enlace en la pantalla de entidades nuevas"
    etiqueta = boton.group(1).strip()
    assert any(c.name == "enlace_con_entidad_existente" for c in capabilities_for_slot("B"))
    for frase in (co.ACUSES_DE_EXITO["PLAN_SEALED_SIN_ENLACE"],
                  co.ACUSES_DE_EXITO["PLAN_SEALED_SIN_PROYECCION_ALTA"],
                  va.MOTIVOS_DE_ALTA_OMITIDA["ALTA_ALREADY_IN_GRAPH"]):
        assert f"«{etiqueta}»" in frase.replace("\n", " "), (
            f"RC2-05B TEXTO: la frase manda a una accion que no es la del boton: {frase!r}"
        )
    for codigo in ("PLAN_SEALED_SIN_ENLACE", "PLAN_APPLIED_SIN_ALTAS", "PLAN_APPLIED_INCOMPLETO"):
        assert co._aviso(codigo, None, None)["tipo"] == "aviso", (
            f"RC2-05B TEXTO: {codigo} se pinta como exito pleno"
        )
    for codigo in ("SEAL_GRAPH_UNAVAILABLE", "ENLACE_NO_SELECCIONADO", "ENLACE_DESCONOCIDO",
                   "APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE",
                   "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE"):
        assert codigo in va.CODIGOS and panel_errors.CATALOGO.get(codigo)
    assert "PROJECTION_EXISTING_NOT_CONFIRMED" in va.MOTIVOS_DE_PROYECCION_OMITIDA
    # Un alta que choco con algo que preparar SI ve: el remedio es PREPARAR DE NUEVO.
    for codigo in ("PLAN_SUPERSEDED_YA_EXISTE", "APPLY_REJECTED_YA_EXISTE"):
        frase = panel_errors.CATALOGO[codigo]
        assert "Vuelve a preparar" in frase and "no se ofrece" not in frase, (
            f"RC2-05B TEXTO: {codigo} no manda a preparar de nuevo: {frase!r}"
        )
    # Con algo que preparar NO ve: preparar de nuevo daria lo mismo; el remedio
    # es rechazar las propuestas que nombran la entidad.
    for codigo in ("PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE",
                   "APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE"):
        frase = panel_errors.CATALOGO[codigo]
        assert "rechaza en la revision" in frase and "Vuelve a preparar lo aprobado" not in frase, (
            f"RC2-05B BUCLE: {codigo} promete un remedio que no funciona: {frase!r}"
        )
    # Ninguna frase afirma QUIEN puso un nodo que no consta: «otra ingesta» solo
    # como ejemplo.
    for frase in (co.ACUSES_DE_EXITO["PLAN_SEALED_SIN_ENLACE"],
                  va.MOTIVOS_DE_ALTA_OMITIDA["ALTA_ALREADY_IN_GRAPH"],
                  va.MOTIVOS_DE_PROYECCION_OMITIDA["PROJECTION_EXISTING_NOT_CONFIRMED"]):
        assert "la añadió otra ingesta" not in frase and "la anadio otra ingesta" not in frase, (
            f"RC2-05B TEXTO: se afirma un origen que no consta: {frase!r}"
        )
    # El consentimiento no tiene vuelta atras, y se dice ANTES de pulsar.
    formulario = re.search(r'<form[^>]*data-role="form-enlace".*?</form>', plantilla, re.S)
    assert formulario and 'data-role="enlace-irreversible"' in formulario.group(0) and (
        "No se puede deshacer" in formulario.group(0)), (
        "RC2-05B TEXTO: el formulario de enlace no avisa de que no se puede deshacer"
    )


# ---------------------------------------------------------------------------
# #301 (ronda 2) -- el bucle, el limite de tiempo y el ambito de los enlaces
# ---------------------------------------------------------------------------
def test_301_un_alta_que_choca_con_algo_que_preparar_no_ve_bloquea_y_dice_el_remedio(
    tmp_path, monkeypatch
):
    """Si preparar de nuevo NO veria la entidad, «vuelve a preparar» es un bucle:
    no se ofrece, el servidor no sella aunque se le pida, y el bloqueo se levanta
    en cuanto cambia una decision del plan (el remedio dicho)."""
    notas = [va.NOTA_CONFLICTO_DE_ENTIDAD_NO_VISIBLE, va.PREFIJO_PROPUESTA_EN_CONFLICTO + "p2"]
    servicio = _servicio_con_plan_superseded(
        tmp_path, monkeypatch, notas, {"p1": "d1", "p2": "d2"})
    estado = servicio.estado(workspace=WS, job_id=JOB)
    assert estado.causa_superseded == "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE"
    assert estado.sellable is False, (
        "RC2-05B BUCLE: se ofrece preparar de nuevo un alta que choca con algo que no se ve"
    )
    assert estado.conflicto and estado.conflicto["predicado"] == "LEADS"
    codigo = None
    try:
        servicio.sellar(workspace=WS, job_id=JOB)
    except va.ApplyError as exc:
        codigo = exc.code
    assert codigo == "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE", (
        f"RC2-05B BUCLE: el servidor vuelve a sellar lo que aborta igual ({codigo!r})"
    )
    # El revisor sigue el remedio: rechaza p2. El bloqueo se levanta.
    monkeypatch.setattr(servicio, "_aprobadas", lambda workspace, job_id, autores=None: (
        [_propuesta("p1", "entity:a", "entity:b", "LEADS", {}) | {"proposal_id": "p1"}],
        {"p1": "d1"}, 0, []))
    despues = servicio.estado(workspace=WS, job_id=JOB)
    assert despues.sellable is True and despues.causa_superseded == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO"


def test_301_tras_el_aborto_se_mira_si_preparar_veria_la_entidad(monkeypatch, _grafo_de_mentira):
    """La comprobacion que decide entre «vuelve a preparar» y el bloqueo: la
    MISMA lectura del sellado, con el ambito del plan."""
    import grafo_doble  # noqa: PLC0415

    servicio = object.__new__(va.ReviewApplyService)
    motor = va._motor()
    _grafo_de_mentira.filas.append({
        "entity_id": "entity:visible", "version": 1, "state_hash": grafo_doble.HASH_FALSO,
        "partida_id": None})
    _grafo_de_mentira.extra_sellado.append({
        "entity_id": "entity:en-otra-partida", "version": 1, "state_hash": grafo_doble.HASH_FALSO,
        "written_by_plan_hash": None, "workspace": WS, "partida_id": "partida:ajena"})
    assert servicio._visible_al_preparar(motor, WS, None, "entity:visible") is True
    assert servicio._visible_al_preparar(motor, WS, None, "entity:en-otra-partida") is False, (
        "RC2-05B BUCLE: una entidad que preparar no ve se da por visible"
    )
    assert servicio._visible_al_preparar(motor, WS, None, "entity:inexistente") is False
    monkeypatch.setattr(va, "_driver_de_lectura", lambda: _DriverQueNoContesta())
    assert servicio._visible_al_preparar(motor, WS, None, "entity:visible") is False, (
        "RC2-05B BUCLE: sin poder mirar el grafo se promete que preparar lo resuelve"
    )


class _AmbitoQueOculta:
    """Un ambito que no deja ver UNA propuesta concreta. Mismo contrato que
    `VisibilityScope` en lo que usan `altas` y `existentes`."""

    def __init__(self, oculta: str):
        self.oculta = oculta

    def partida_only(self):
        return self

    def allows(self, registro) -> bool:
        return registro.get("proposal_id") != self.oculta


def _servicio_con_existentes(tmp_path, monkeypatch):
    """Un plan que vio en el grafo `entity:a` y `entity:b` (de otro origen) y
    `entity:c` (de esta corrida); `p1` nombra a y c, `p2` nombra b."""
    from types import SimpleNamespace

    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    _plan_en(almacen, "plan:vio", None, existing_entities_json=json.dumps([
        {"entity_id": "entity:a", "origin": "ELSEWHERE", "linked": False, "version": 1},
        {"entity_id": "entity:b", "origin": "ELSEWHERE", "linked": False, "version": 1},
        {"entity_id": "entity:c", "origin": "THIS_RUN", "linked": False, "version": 0},
    ]))
    propuestas = [
        _propuesta("p1", "entity:a", "entity:c", "LEADS", {}) | {
            "proposal_id": "p1", "workspace": WS, "package_runs": (JOB,)},
        _propuesta("p2", "entity:b", "entity:c", "LEADS", {}) | {
            "proposal_id": "p2", "workspace": WS, "package_runs": (JOB,)},
    ]
    servicio = object.__new__(va.ReviewApplyService)
    servicio.review = SimpleNamespace(proposals_dir=tmp_path)
    monkeypatch.setattr(va.ReviewApplyService, "store", property(lambda self: almacen))
    monkeypatch.setattr(va, "load_proposals", lambda directorio, **_: propuestas)
    monkeypatch.setattr(servicio, "_habilitado", lambda workspace: True)
    monkeypatch.setattr(servicio, "_aprobadas",
                        lambda workspace, job_id, autores=None: (propuestas, {"p1": "d1", "p2": "d2"}, 0, []))
    return servicio, almacen


def test_301_las_entidades_existentes_se_acotan_por_ambito(tmp_path, monkeypatch):
    servicio, _almacen = _servicio_con_existentes(tmp_path, monkeypatch)
    todas = {e["entity_id"] for e in servicio.existentes(workspace=WS, job_id=JOB)}
    assert todas == {"entity:a", "entity:b", "entity:c"}
    oculto = _AmbitoQueOculta("p2")
    visibles = {e["entity_id"] for e in servicio.existentes(
        workspace=WS, job_id=JOB, scope=oculto)}
    assert visibles == {"entity:a", "entity:c"}, (
        f"RC2-05B AMBITO: se ofrece una entidad nombrada solo por una propuesta oculta: {visibles}"
    )
    # El recuento de la consola, acotado igual.
    assert servicio.estado(workspace=WS, job_id=JOB).pendientes_de_enlace == 2
    assert servicio.estado(workspace=WS, job_id=JOB, scope=oculto).pendientes_de_enlace == 1, (
        "RC2-05B AMBITO: la consola cuenta entidades que la pantalla no ensena"
    )


def test_301_solo_se_enlaza_lo_de_otro_origen_y_al_alcance(tmp_path, monkeypatch):
    servicio, almacen = _servicio_con_existentes(tmp_path, monkeypatch)
    oculto = _AmbitoQueOculta("p2")

    def enlazar(entity_id):
        try:
            return servicio.aprobar_enlace(workspace=WS, job_id=JOB, entity_id=entity_id,
                                           quien="panel:rev", scope=oculto)["nuevo"]
        except va.ApplyError as exc:
            return exc.code

    assert enlazar("entity:b") == "ENLACE_DESCONOCIDO", (
        "RC2-05B AMBITO: se aprueba un enlace con una entidad fuera del alcance de quien aprueba"
    )
    assert enlazar("entity:c") == "ENLACE_DESCONOCIDO", (
        "RC2-05B ENLACE: se aprueba «usar la existente» sobre lo que creo esta misma ingesta"
    )
    assert enlazar("entity:a") is True
    assert [f["entity_id"] for f in almacen.entity_enlaces_aprobados(
        workspace=WS, job_id=JOB)] == ["entity:a"]


def test_301_si_la_lectura_vence_su_limite_no_se_sella(operador, corrida, almacenes, monkeypatch):
    """El limite vence: el driver levanta (como hace `neo4j` con la consulta
    cortada por el servidor) y el sellado falla cerrado."""

    class _SesionQueVence:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def run(self, consulta, params=None):
            assert getattr(consulta, "timeout", None), "la consulta llega sin limite"
            raise TimeoutError("la transaccion supero su limite (simulado)")

    class _DriverQueVence:
        def session(self, **_kw):
            return _SesionQueVence()

        def close(self):
            return None

    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    monkeypatch.setattr(va, "_driver_de_lectura", lambda: _DriverQueVence())
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "SEAL_GRAPH_UNAVAILABLE", (
        f"RC2-05B LIMITE: una lectura que vence su limite no impide sellar: {aviso!r}"
    )
    assert _filas_de_plan(almacenes["base"]) == []


# ---------------------------------------------------------------------------
# #301 con VARIOS JUEGOS (M-1). El recorrido con dos juegos en un Neo4j real
# esta en `test_panel_apply_desde_la_ui.py` (`test_rc2_05b_varios_juegos_*`);
# aqui, los testigos sin grafo que el calibrador puede correr.
# ---------------------------------------------------------------------------
def test_301_varios_juegos_el_sellado_lee_solo_el_juego_de_la_corrida(
    tmp_path, monkeypatch, _grafo_de_mentira
):
    """Lo aprobado declara OTRO juego que la corrida: no se lee el grafo de ese
    juego ni se sella (`SEAL_OTRO_JUEGO`). El juego de la lectura es el de la
    corrida que se sella, no el que traiga el contexto de lo aprobado."""
    from types import SimpleNamespace

    almacen = SQLiteReviewStore(tmp_path / "revision.sqlite")
    propuesta = _propuesta("p1", "entity:a", "entity:b", "LEADS", {"entity:a": "A"}) | {
        "workspace": WS, "package_runs": (JOB,)}
    propuesta["plan_context_by_run"][JOB].update(
        {"snapshot_id": "snap:301-varios-juegos", "workspace": "ws-otro-juego"})
    servicio = object.__new__(va.ReviewApplyService)
    servicio.review = SimpleNamespace(proposals_dir=tmp_path)
    monkeypatch.setattr(va.ReviewApplyService, "store", property(lambda self: almacen))
    monkeypatch.setattr(servicio, "_aprobadas",
                        lambda workspace, job_id, autores=None: ([propuesta], {"p1": "d1"}, 0, []))
    antes = len(_grafo_de_mentira.consultas)
    try:
        servicio.sellar(workspace=WS, job_id=JOB)
        codigo = "SELLADO"
    except Exception as exc:  # noqa: BLE001 - el codigo es lo que se mide
        codigo = getattr(exc, "code", type(exc).__name__)
    assert codigo == "SEAL_OTRO_JUEGO", (
        f"RC2-05B VARIOS JUEGOS: se sella leyendo el juego que dice lo aprobado y no el "
        f"de la corrida: {codigo!r}"
    )
    assert _grafo_de_mentira.consultas[antes:] == [], (
        "RC2-05B VARIOS JUEGOS: el sellado leyo el grafo de otro juego: "
        f"{_grafo_de_mentira.consultas[antes:]}"
    )
    assert almacen.last_plan(workspace=WS, job_id=JOB) is None

    motor = va._motor()
    try:
        servicio._observar(motor, {"workspace": "ws-otro-juego", "partida_id": None,
                                   "entity_ids": ["entity:a"]}, juego=WS)
        codigo = "LEIDO"
    except va.ApplyError as exc:
        codigo = exc.code
    assert codigo == "SEAL_OTRO_JUEGO", (
        f"RC2-05B VARIOS JUEGOS: la lectura del sellado acepta otro juego: {codigo!r}"
    )
    # CONTROL: con el juego de la corrida, UNA lectura y con ESE juego.
    servicio._observar(motor, {"workspace": WS, "partida_id": None,
                               "entity_ids": ["entity:a"]}, juego=WS)
    assert [p.get("ws") for _, p in _grafo_de_mentira.consultas[antes:]] == [WS]


def test_301_varios_juegos_un_gestor_fuera_de_su_juego_recibe_403(
    real_app, operador, corrida, almacenes, auth_on, monkeypatch, tmp_path, _grafo_de_mentira
):
    """Las acciones del panel --y la de «Usar la entidad que ya existe» la
    primera-- respetan el ALCANCE DEL GESTOR: quien no es administrador y no
    tiene el juego de la ingesta recibe 403, aunque la guarda del hueco le
    dejara pasar. Control: con el juego concedido y elegido, deja de serlo."""
    from app.auth.dependencies import require_admin

    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    assert propuesta["workspace"] == JUEGO_A
    _como_si_otra_ingesta_la_hubiera_creado(_grafo_de_mentira, altas)
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED_SIN_ENLACE"
    _boveda_de_dos_juegos(tmp_path, monkeypatch)

    cliente, gestor = _gestor_de(real_app, auth_on, "gestor_301", (JUEGO_B,))
    real_app.dependency_overrides[require_admin] = lambda: gestor
    try:
        for ruta, extra in (("/panel/operations/enlaces", {"entidad": altas[0]}),
                            ("/panel/operations/planes", {}),
                            ("/panel/operations/aplicaciones", {})):
            r = cliente.post(ruta, data={"trabajo": job_id, "csrf_token": _csrf(cliente),
                                         **extra})
            assert r.status_code == 403, (
                f"RC2-05B VARIOS JUEGOS: un gestor sin el juego de la ingesta actua en "
                f"{ruta}: HTTP {r.status_code} {r.headers.get('location')}"
            )
        assert SQLiteReviewStore(almacenes["base"]).entity_enlaces_aprobados(
            workspace=JUEGO_A, job_id=job_id) == [], (
            "RC2-05B VARIOS JUEGOS: el 403 dejo un enlace aprobado"
        )
        _conceder_y_elegir(cliente, auth_on, gestor, JUEGO_A)
        r = cliente.post("/panel/operations/enlaces",
                         data={"trabajo": job_id, "entidad": altas[0],
                               "csrf_token": _csrf(cliente)})
        assert r.status_code == 303, (
            "RC2-05B VARIOS JUEGOS: con el juego concedido y elegido el gestor sigue "
            f"recibiendo HTTP {r.status_code}: el 403 no era por el juego"
        )
    finally:
        real_app.dependency_overrides.pop(require_admin, None)


def test_301_varios_juegos_el_enlace_pasa_por_la_regla_n4(
    operador, corrida, almacenes, monkeypatch, tmp_path, _grafo_de_mentira
):
    """«Usar la entidad que ya existe» en un juego que dos carpetas declaran a
    la vez (N-4) no aprueba nada: `JUEGO_NO_DISPONIBLE`, como sellar o aplicar."""
    from app.config import get_settings

    job_id, propuesta, altas = _hasta_aprobar_con_alta(operador, corrida)
    _como_si_otra_ingesta_la_hubiera_creado(_grafo_de_mentira, altas)
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED_SIN_ENLACE"
    raiz = tmp_path / "bovedas-n4"
    for carpeta in ("cofradia", "cofradia-copia"):
        (raiz / carpeta).mkdir(parents=True)
        (raiz / carpeta / "perfil-operador.json").write_text(
            json.dumps({"workspace": propuesta["workspace"]}), encoding="utf-8")
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")
    get_settings.cache_clear()
    aviso = _aviso_de(_enlazar(operador, job_id, altas[0]))
    assert aviso == "JUEGO_NO_DISPONIBLE", (
        f"RC2-05B VARIOS JUEGOS: se usa una entidad existente en un juego que no es del "
        f"despliegue: {aviso!r}"
    )
    assert SQLiteReviewStore(almacenes["base"]).entity_enlaces_aprobados(
        workspace=propuesta["workspace"], job_id=job_id) == []
