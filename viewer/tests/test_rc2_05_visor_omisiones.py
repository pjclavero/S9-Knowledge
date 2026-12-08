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
import sqlite3
from pathlib import Path

from app import panel_errors
from app.services import v3_apply as va
from app.services import v3_review_store as store_mod
from app.services.v3_review_store import SQLiteReviewStore
from markupsafe import escape

# El arnes del recorrido, reutilizado tal cual (no se duplica «como se ingiere»).
from test_panel_apply_desde_la_ui import (  # noqa: F401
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


def test_cada_conflicto_deja_su_causa_de_superseded_y_solo_el_alta_bloquea():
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
        bloquea = superseded == "PLAN_SUPERSEDED_YA_EXISTE"
        assert estado.sellable is (not bloquea), (
            f"RC2-05 N8 BLOQUEO: {superseded} sellable={estado.sellable}; solo el alta "
            "repetida bloquea el boton de preparar"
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
                        lambda workspace, job_id: (aprobadas, dict(activas), 0, []))
    return servicio


def test_el_bloqueo_por_alta_repetida_se_levanta_cuando_cambia_una_decision(
    tmp_path, monkeypatch
):
    """N8: sin cambios el boton no se ofrece; en cuanto una decision de las que
    sostenian el plan cambia, SI (preparar ya no repite lo mismo)."""
    notas = [va.NOTA_CONFLICTO_DE_ENTIDAD, va.PREFIJO_PROPUESTA_EN_CONFLICTO + "p2"]
    igual = _servicio_con_plan_superseded(
        tmp_path, monkeypatch, notas, {"p1": "d1", "p2": "d2"}).estado(
        workspace=WS, job_id=JOB)
    assert igual.causa_superseded == "PLAN_SUPERSEDED_YA_EXISTE" and igual.sellable is False
    assert igual.conflicto and igual.conflicto["sujeto"] == "Ilaria", (
        f"RC2-05 N8 CULPABLE: la pantalla no dice CUAL propuesta choco: {igual.conflicto}"
    )
    assert igual.conflicto["predicado"] == "LEADS" and igual.conflicto["objeto"] == "Casa"


def test_cambiar_una_decision_levanta_el_bloqueo(tmp_path, monkeypatch):
    notas = [va.NOTA_CONFLICTO_DE_ENTIDAD, va.PREFIJO_PROPUESTA_EN_CONFLICTO + "p2"]
    # El revisor rechazo p2: ya no esta entre las aprobadas.
    cambiado = _servicio_con_plan_superseded(
        tmp_path, monkeypatch, notas, {"p1": "d1"}).estado(workspace=WS, job_id=JOB)
    assert cambiado.sellable is True, (
        "RC2-05 N8 LEVANTA: tras cambiar una decision la corrida sigue sin boton de "
        "preparar para siempre"
    )
    assert cambiado.causa_superseded == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO"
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
                        lambda workspace, job_id: ([p1, p2], {"p1": "humana-1", "p2": "humana-2"}, 0, []))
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
    # N2: no se aconseja aprobar sin advertir del alta que ya existe, y la rama
    # «si ya lo tiene» (inalcanzable: una alta aprobada que no entra da otro
    # acuse) no esta.
    assert "ya entró en el conocimiento por otra ingesta" in bloque, (
        "RC2-05 ACUSE GENERICO: el acuse aconseja sin advertir del alta que ya existe"
    )
    assert "NO la apruebes" in bloque and "no se puede deshacer" in bloque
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
