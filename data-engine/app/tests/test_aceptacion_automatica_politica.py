# -*- coding: utf-8 -*-
"""ACEPTACION AUTOMATICA -- la politica, sin grafo y sin almacen.

Lo que se mide aqui es la CLASIFICACION (`knowledge_v3.aceptacion`) y la marca
que deja en el plan sellado (`review_plan.seal_review_plan(policy_approved=)`).
El recorrido entero --ingesta, decisiones de sistema, sellado, APPLY contra
Neo4j real y vuelta atras-- vive en `viewer/tests/test_panel_apply_desde_la_ui.py`.

FALLA CERRADO, Y ESO ES LO QUE SE PRUEBA: lo reservado, lo incierto, lo que no
tiene procedencia y el duplicado dudoso NUNCA salen `ACEPTAR_AUTO`.

Cada afirmacion que falla lo hace con un PREFIJO fijo `ACEPTACION <CAUSA>:`. El
calibrador `scripts/calibracion/mutaciones_aceptacion_automatica.py` exige que
cada mutante muera por el suyo.
"""
from __future__ import annotations

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3 import aceptacion as A  # noqa: E402
from knowledge_v3 import review_plan  # noqa: E402

import test_rc2_05_relaciones_primera_ingesta as R  # noqa: E402

JOB = "job-acept-1"
SUJETO = "entity:new:sela-marrec"
OBJETO = "entity:new:cofradia-de-ambar"
FRAGMENTO = "frag-acept-1"


def _alta(nombre: str, **cambios) -> dict:
    alta = {
        "name": nombre,
        "entity_type": "Character",
        "resolution_action": "CREATE_NEW",
        "confidence": 0.95,
        "reason_codes": ["AUSENTE_DEL_GRAFO"],
        "aliases": [],
    }
    alta.update(cambios)
    return alta


def _propuesta(
    pid: str = "review:acept-1",
    *,
    decision: str = "REVIEW",
    codigos=("ENTITY_RESOLUTION_DEFERRED", "EVIDENCE_LITERAL_VERIFIED", "REVIEW_ENTITY"),
    visibilidad="player",
    sujeto: str = SUJETO,
    objeto: str = OBJETO,
    altas=None,
    anclas=None,
    epistemico: str = "ASSERTED",
    confianza: float = 0.9,
    fragmentos=(FRAGMENTO,),
    procedencia: bool = True,
    literal: str = "Sela Marrec es miembro de la Cofradia de Ambar.",
    predicado: str = "MEMBER_OF",
    direccion: str = "SUBJECT_TO_OBJECT",
    negado: bool = False,
) -> dict:
    if altas is None:
        altas = {SUJETO: _alta("Sela Marrec"), OBJETO: _alta("Cofradia de Ambar")}
    bloque = {
        "snapshot_id": "snapshot:acept",
        review_plan.ALTAS_KEY: altas,
        review_plan.ANCHORS_KEY: anclas or {},
        "decisions": {
            pid: {
                "decision_id": f"dec-{pid}",
                "claim_id": f"claim-{pid}",
                "decision": decision,
                "predicate": predicado,
                "direction": direccion,
                "epistemic_status": epistemico,
                "confidence": confianza,
                "evidence_fragment_ids": list(fragmentos),
                "reason_codes": list(codigos),
            }
        },
    }
    if visibilidad is not None:
        bloque[review_plan.VISIBILIDAD_KEY] = visibilidad
    if procedencia:
        bloque[review_plan.PROVENANCE_KEY] = {
            "source_asset": {"source_asset_id": "src-acept"},
            "fragments": [{"fragment_id": FRAGMENTO}],
        }
    return {
        "proposal_id": pid,
        "workspace": "ws-acept",
        "package_runs": [JOB],
        "plan_context_by_run": {JOB: bloque},
        "engine_decision": {"decision": decision, "reason_codes": list(codigos)},
        "evidence": {"literal_text": literal},
        "proposal": {
            "subject": sujeto, "object": objeto, "predicate": predicado,
            "direction": direccion, "negated": negado,
        },
        "resolution": {"subject": sujeto, "object": objeto},
    }


_COMO_LA_RUTA = object()


def _ruta_de(propuesta: dict):
    """La visibilidad que la tabla de la ruta daria: la misma que el sobre."""
    return propuesta["plan_context_by_run"].get(JOB, {}).get(review_plan.VISIBILIDAD_KEY)


def _corrida(propuestas: list, ruta=_COMO_LA_RUTA) -> A.ResultadoCorrida:
    if ruta is _COMO_LA_RUTA:
        ruta = _ruta_de(propuestas[0])
    return A.clasificar_corrida(propuestas, JOB, visibilidad_de_la_ruta=ruta)


def _veredicto(propuesta: dict, ruta=_COMO_LA_RUTA) -> A.Clasificacion:
    return _corrida([propuesta], ruta).clasificaciones[0]


# ---------------------------------------------------------------------------
# El camino feliz: lo que cumple se incorpora, sin una persona
# ---------------------------------------------------------------------------

def test_primera_carga_con_altas_limpias_se_acepta_sola():
    resultado = _corrida([_propuesta()])
    c = resultado.clasificaciones[0]
    assert c.veredicto == A.ACEPTAR_AUTO, (
        f"ACEPTACION FELIZ: una primera carga limpia no se acepta sola: {c}")
    assert resultado.altas_aprobadas == {SUJETO: "Character", OBJETO: "Character"}


def test_accept_del_motor_con_extremos_observados_se_acepta():
    anclas = {
        "entity:a": {"observed": True, "pending_creation": False},
        "entity:b": {"observed": True, "pending_creation": False},
    }
    c = _veredicto(_propuesta(
        decision="ACCEPT", codigos=("EVIDENCE_LITERAL_VERIFIED", "LOCAL_APPROVED"),
        sujeto="entity:a", objeto="entity:b", altas={}, anclas=anclas))
    assert c.veredicto == A.ACEPTAR_AUTO, c


# ---------------------------------------------------------------------------
# C4 -- la visibilidad es la de la tabla de la ruta, tal cual; lo secreto,
# lo no declarado y lo que no coincide con la ruta NUNCA se publica solo
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("visibilidad", ["secret", None, "", "raro"])
@pytest.mark.parametrize("decision", ["ACCEPT", "REVIEW"])
def test_lo_secreto_o_sin_declarar_va_a_revision(visibilidad, decision):
    c = _veredicto(_propuesta(decision=decision, visibilidad=visibilidad))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_RESERVADO, (
        f"ACEPTACION RESERVADO: la visibilidad {visibilidad!r} no fue a revision: {c}")


def test_lo_de_reservado_se_incorpora_como_narrator():
    c = _veredicto(_propuesta(visibilidad="narrator"), ruta="narrator")
    assert c.veredicto == A.ACEPTAR_AUTO, (
        f"ACEPTACION FELIZ: lo de `reservado/` con la visibilidad de su ruta no entra: {c}")


@pytest.mark.parametrize("visibilidad", ["player", "reference"])
def test_lo_de_reservado_con_visibilidad_mas_abierta_va_a_revision(visibilidad):
    c = _veredicto(_propuesta(visibilidad=visibilidad), ruta="narrator")
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_RESERVADO, (
        f"ACEPTACION RESERVADO: material de `reservado/` se iba a escribir como "
        f"{visibilidad!r}: {c}")


@pytest.mark.parametrize("ruta", [None, "secret"])
def test_sin_verificar_contra_la_ruta_va_a_revision(ruta):
    c = _veredicto(_propuesta(visibilidad="player"), ruta=ruta)
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_RESERVADO, (
        f"ACEPTACION RESERVADO: con la ruta {ruta!r} se acepto material `player`: {c}")


def test_lo_secreto_no_aprueba_sus_altas():
    resultado = _corrida([_propuesta(visibilidad="secret")])
    assert resultado.altas_aprobadas == {}, (
        "ACEPTACION RESERVADO: se aprobaron altas de una propuesta secreta")


# ---------------------------------------------------------------------------
# C5 -- sin procedencia no se publica nada
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cambio", [
    {"procedencia": False},
    {"fragmentos": ()},
    {"fragmentos": ("frag-que-no-esta",)},
    {"literal": "   "},
])
def test_sin_procedencia_completa_va_a_revision(cambio):
    c = _veredicto(_propuesta(**cambio))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_SIN_PROCEDENCIA, (
        f"ACEPTACION PROCEDENCIA: {cambio} no fue a revision: {c}")


# ---------------------------------------------------------------------------
# Incertidumbre -- lo incierto no se publica solo
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cambio", [
    {"epistemico": "REPORTED"},
    {"epistemico": "HYPOTHETICAL"},
    {"confianza": 0.3},
    {"codigos": ("ENTITY_RESOLUTION_DEFERRED", "REVIEW_ENTITY")},
    {"codigos": ("ENTITY_RESOLUTION_DEFERRED", "EVIDENCE_LITERAL_VERIFIED",
                 "EPISTEMIC_NOT_ASSERTED", "REVIEW_EVIDENCE")},
    {"codigos": ("EVIDENCE_LITERAL_VERIFIED", "CLAIM_LOW_CONFIDENCE", "REVIEW_EVIDENCE")},
])
def test_lo_incierto_va_a_revision(cambio):
    c = _veredicto(_propuesta(**cambio))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_INCERTIDUMBRE, (
        f"ACEPTACION INCIERTO: {cambio} no fue a revision por incertidumbre: {c}")


def test_predicado_desconocido_va_a_revision():
    c = _veredicto(_propuesta(predicado="UNKNOWN"))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_PREDICADO, c


# ---------------------------------------------------------------------------
# C6 -- duplicados
# ---------------------------------------------------------------------------

def test_duplicado_dudoso_por_nombre_va_a_revision():
    altas = {SUJETO: _alta("Sela Marrec"), OBJETO: _alta("Sela  MARREC")}
    c = _veredicto(_propuesta(altas=altas))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_DUPLICADO_DUDOSO, (
        f"ACEPTACION DUPLICADO: dos altas con el mismo nombre no fueron a revision: {c}")


def test_duplicado_dudoso_por_alias_va_a_revision():
    altas = {SUJETO: _alta("Sela Marrec"),
             OBJETO: _alta("Cofradia de Ambar", aliases=["Sela Marrec"])}
    c = _veredicto(_propuesta(altas=altas))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_DUPLICADO_DUDOSO, (
        f"ACEPTACION DUPLICADO: un alias compartido no fue a revision: {c}")


@pytest.mark.parametrize("motivo", ["ALTA_CON_ID_YA_EXISTENTE", "ENLACE_SIN_RESPALDO_EN_GRAFO"])
def test_alta_con_identidad_sucia_va_a_revision(motivo):
    altas = {SUJETO: _alta("Sela Marrec", reason_codes=[motivo]),
             OBJETO: _alta("Cofradia de Ambar")}
    c = _veredicto(_propuesta(altas=altas))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_DUPLICADO_DUDOSO, (
        f"ACEPTACION DUPLICADO: {motivo} no fue a revision: {c}")


def test_dos_propuestas_identicas_entra_una_y_la_otra_se_descarta():
    resultado = _corrida(
        [_propuesta("review:acept-1"), _propuesta("review:acept-2")])
    veredictos = sorted(c.veredicto for c in resultado.clasificaciones)
    assert veredictos == [A.ACEPTAR_AUTO, A.DESCARTAR], resultado.clasificaciones
    descartada = resultado.por_veredicto(A.DESCARTAR)[0]
    assert descartada.motivos == (A.DESCARTE_DUPLICADO_EN_LOTE,)


def test_lo_ya_afirmado_se_descarta():
    c = _veredicto(_propuesta(codigos=(
        "ENTITY_RESOLUTION_DEFERRED", "EVIDENCE_LITERAL_VERIFIED", "ALREADY_ASSERTED",
        "REVIEW_ENTITY")))
    assert c.veredicto == A.DESCARTAR and A.DESCARTE_YA_EN_EL_GRAFO in c.motivos, c


# ---------------------------------------------------------------------------
# Identidad, conflicto, tiempo y lo desconocido
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cambio", [
    {"resolution_action": "CREATE_PROVISIONAL"},
    {"resolution_action": "REVIEW"},
    {"confidence": 0.5},
    {"entity_type": None},
])
def test_alta_no_asentada_va_a_revision(cambio):
    altas = {SUJETO: _alta("Sela Marrec", **cambio), OBJETO: _alta("Cofradia de Ambar")}
    c = _veredicto(_propuesta(altas=altas))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_IDENTIDAD, (cambio, c)


def test_extremo_declarado_pero_no_observado_va_a_revision():
    anclas = {"entity:a": {"observed": False, "pending_creation": False},
              "entity:b": {"observed": True, "pending_creation": False}}
    c = _veredicto(_propuesta(sujeto="entity:a", objeto="entity:b", altas={}, anclas=anclas))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_IDENTIDAD, c


def test_contradiccion_con_lo_vigente_va_a_revision():
    c = _veredicto(_propuesta(codigos=(
        "EVIDENCE_LITERAL_VERIFIED", "CONTRADICTS_VIGENTE_ASSERTION", "CONFLICT_WITH_EXISTING")))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_CONFLICTO, c


def test_cesacion_va_a_revision():
    c = _veredicto(_propuesta(decision="ACCEPT", codigos=(
        "EVIDENCE_LITERAL_VERIFIED", "CESSATION_CLOSES_ASSERTION", "LOCAL_APPROVED_WITH_WARNINGS")))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_TEMPORAL, c


def test_un_codigo_desconocido_nunca_se_acepta():
    c = _veredicto(_propuesta(codigos=(
        "ENTITY_RESOLUTION_DEFERRED", "EVIDENCE_LITERAL_VERIFIED", "CODIGO_QUE_NO_EXISTE")))
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_OTRAS, c


def test_sin_contexto_de_corrida_va_a_revision():
    propuesta = _propuesta()
    propuesta["plan_context_by_run"] = {}
    c = _veredicto(propuesta)
    assert c.veredicto == A.REVISAR and c.grupo == A.GRUPO_SIN_CONTEXTO, c


@pytest.mark.parametrize("decision", ["ABSTAIN", "REJECT_INVALID"])
def test_abstain_y_reject_se_descartan_con_su_motivo(decision):
    c = _veredicto(_propuesta(decision=decision, codigos=("PREDICATE_ABSENT",)))
    assert c.veredicto == A.DESCARTAR and decision in c.motivos, c


def test_las_altas_de_lo_que_va_a_revision_no_se_aprueban():
    revisar = _propuesta("review:acept-2", sujeto=SUJETO, objeto="entity:new:otra",
                         visibilidad="secret",
                         altas={SUJETO: _alta("Sela Marrec"),
                                "entity:new:otra": _alta("Vado Alto")})
    resultado = _corrida([revisar])
    assert resultado.altas_aprobadas == {}, resultado.altas_aprobadas


def test_cada_criterio_lleva_su_fuente():
    assert [c[0] for c in A.CRITERIOS] == ["C1", "C2", "C3", "C4", "C5", "C6"]
    assert all(c[2] for c in A.CRITERIOS)


def test_la_identidad_del_gate_es_admisible_y_distinta_de_la_de_revision():
    import re

    assert A.SISTEMA.startswith("sistema/politica@")
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", A.OPERADOR_SISTEMA)


# ---------------------------------------------------------------------------
# El plan sellado DICE quien aprobo
# ---------------------------------------------------------------------------

def _sellar(policy_approved=()):
    contexto = R._contexto(altas=R._altas(), anclas={R.ILARIA: R._ancla(7, "cd"),
                                                     R.CASA: R._ancla(3, "ef")})
    prop = R._propuesta(1, contexto, R.ILARIA, R.CASA)
    return prop["proposal_id"], review_plan.seal_review_plan(
        workspace=R.W.WORKSPACE, job_id=R.JOB, revision=1, approved=[prop],
        decision_ids={prop["proposal_id"]: "dec-rc205-1"}, now=R.AHORA,
        policy_approved=policy_approved,
    )


def test_el_plan_de_la_politica_lo_dice_en_la_cadena_y_en_la_decision():
    pid, build = _sellar(policy_approved=["review:rc205-1"])
    plan = build.plan_doc
    cadena = [v["validator"] for v in plan["local_approval"]["validator_chain"]]
    assert review_plan.VALIDATOR_POLICY in cadena, (
        f"ACEPTACION AUDITORIA: el plan de la politica no lleva su eslabon: {cadena}")
    assert "human_review" not in cadena, (
        f"ACEPTACION AUDITORIA: el plan de la politica se dice revisado por una persona: {cadena}")
    assert all(v["result"] == "PASS" for v in plan["local_approval"]["validator_chain"])
    for decision in plan["decisions"]:
        assert review_plan.REASON_POLICY_APPROVED in decision["reason_codes"], decision
        assert "HUMAN_APPROVED" not in decision["reason_codes"], decision


def test_sin_politica_el_plan_es_el_de_siempre():
    _pid, build = _sellar()
    assert build.plan_doc["plan_hash"]["value"] == R.HASH_PLAN_SIN_ALTAS
    cadena = [v["validator"] for v in build.plan_doc["local_approval"]["validator_chain"]]
    assert cadena == ["structural", "human_review"]
