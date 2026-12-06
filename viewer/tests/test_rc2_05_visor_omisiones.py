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
def test_el_rechazo_por_entidad_que_ya_existe_dice_su_causa():
    for codigo in ("EXEC_TARGET_ALREADY_EXISTS", "EXEC_ANCHOR_NOT_CREATED_HERE"):
        assert va._codigo_de_rechazo([codigo]) == "APPLY_REJECTED_YA_EXISTE", (
            f"RC2-05 N4 RECHAZO: {codigo} sale como un rechazo generico"
        )
    assert va._codigo_de_rechazo(["EXEC_ALGO_NUEVO"]) == "APPLY_REJECTED"


def test_un_plan_superseded_por_entidad_que_ya_existe_no_ofrece_reintento():
    conflicto = {"apply_notes_json": json.dumps([va.NOTA_CONFLICTO_DE_ENTIDAD])}
    assert va.causa_de_superseded(conflicto) == "PLAN_SUPERSEDED_YA_EXISTE", (
        "RC2-05 N4 SUPERSEDED: el plan queda superseded sin decir que lo que iba a "
        "crear ya existia"
    )
    generico = {"apply_notes_json": json.dumps(["APPLY_FAILED"])}
    assert va.causa_de_superseded(generico) == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO"
    estado = va.EstadoDelPlan(estado="superseded", aprobadas=1,
                              causa_superseded="PLAN_SUPERSEDED_YA_EXISTE")
    assert estado.sellable is False, (
        "RC2-05 N4 SUPERSEDED: la pantalla ofrece preparar de nuevo lo que va a "
        "abortar igual"
    )
    ordinario = va.EstadoDelPlan(estado="superseded", aprobadas=1,
                                 causa_superseded="PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO")
    assert ordinario.sellable is True


def test_los_catalogos_cubren_los_codigos_nuevos():
    for codigo in ("APPLY_REJECTED_YA_EXISTE", "PLAN_SUPERSEDED_YA_EXISTE"):
        assert codigo in va.CODIGOS
        frase = panel_errors.CATALOGO.get(codigo, "")
        assert frase and "EXEC_" not in frase, f"RC2-05 N4 RECHAZO: frase de {codigo}: {frase!r}"
    assert "ya existe" in panel_errors.CATALOGO["APPLY_REJECTED_YA_EXISTE"].lower() or (
        "ya esta" in panel_errors.CATALOGO["APPLY_REJECTED_YA_EXISTE"].lower()
    )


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
def test_ningun_camino_del_producto_revoca_un_alta():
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
