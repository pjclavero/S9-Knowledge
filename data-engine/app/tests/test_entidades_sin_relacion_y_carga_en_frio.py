# -*- coding: utf-8 -*-
"""TRES PERDIDAS DE LA PRIMERA INGESTA REAL, cerradas de forma generica.

1. ENTIDADES SIN RELACION (C8). El extractor semantico ancla entidades con su
   cita literal, pero solo llegaban al grafo las que participaban en una
   relacion aceptada (14 propuestas, 2 escritas). Ahora el sobre publica TODAS
   las altas con su evidencia y su origen, la politica aprueba las limpias del
   modelo local con su nombre literal en la evidencia, y el sellado las
   escribe por el writer normal con su propia decision.
2. CARGA EN FRIO. Si `/api/ps` dice que el modelo no esta en memoria, el
   carril pide la carga y espera (dentro del presupuesto) antes de gastar la
   llamada; y si una llamada falla porque el modelo se estaba cargando, espera
   y la repite (`MODELO_EN_CARGA`). Un timeout con el modelo cargado sigue
   como siempre.
3. VOLVER A PROCESAR. «Procesar todo el juego» vuelve a encolar lo ya
   ingerido cuando cambia la version de procesado.

Cada afirmacion que falla lo hace con un PREFIJO fijo `PERDIDAS <CAUSA>:`.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("jsonschema")

from jobs import cola_de_juego, semantica  # noqa: E402
from knowledge_v3 import aceptacion as A  # noqa: E402
from knowledge_v3 import review_export, review_plan  # noqa: E402
from knowledge_v3.extraction import ollama_client as oc  # noqa: E402
from knowledge_v3.extraction import semantic  # noqa: E402
from knowledge_v3.extraction.ollama_client import (  # noqa: E402
    OllamaConfig,
    OllamaTimeout,
)
from knowledge_v3.extraction.uso import resumir_uso  # noqa: E402

import test_aceptacion_automatica_politica as P  # noqa: E402
import test_rc2_05_relaciones_primera_ingesta as R  # noqa: E402

SUELTA = "entity:new:vado-alto"
FRAG_SUELTA = "frag-suelta-1"
TEXTO_SUELTA = "Al norte queda Vado Alto, un puerto de pescadores."


# ===========================================================================
# 1. C8 -- la politica
# ===========================================================================

def _alta_suelta(**cambios) -> dict:
    alta = P._provisional("Vado Alto", entity_type="Location")
    alta.update({
        "evidence_fragment_ids": [FRAG_SUELTA],
        "produced_by": [semantic.SEMANTIC_STEP],
        "providers": ["ollama"],
        "sin_relacion": True,
    })
    alta.update(cambios)
    return alta


def _corrida_con_suelta(alta=None, *, visibilidad="player", texto=TEXTO_SUELTA,
                        en_procedencia=True, ruta=P._COMO_LA_RUTA):
    """Una corrida con una relacion que va a REVISION y un alta suelta."""
    altas = {P.SUJETO: P._alta("Sela Marrec"), P.OBJETO: P._alta("Cofradia de Ambar"),
             SUELTA: alta if alta is not None else _alta_suelta()}
    # La relacion va a revision (confianza baja): la suelta no entra de su mano.
    propuesta = P._propuesta(altas=altas, visibilidad=visibilidad, confianza=0.1)
    bloque = propuesta["plan_context_by_run"][P.JOB]
    if en_procedencia:
        bloque[review_plan.PROVENANCE_KEY]["fragments"].append(
            {"fragment_id": FRAG_SUELTA, "literal_text": texto})
    if ruta is P._COMO_LA_RUTA:
        ruta = visibilidad
    return A.clasificar_corrida([propuesta], P.JOB, visibilidad_de_la_ruta=ruta)


def test_el_paso_semantico_de_la_politica_es_el_del_extractor():
    assert A.PASO_SEMANTICO == semantic.SEMANTIC_STEP, (
        "PERDIDAS C8: la politica busca otro paso que el que el extractor estampa")


def test_una_entidad_anclada_sin_relacion_se_aprueba_sola():
    resultado = _corrida_con_suelta()
    assert resultado.clasificaciones[0].veredicto == A.REVISAR, resultado.clasificaciones
    assert resultado.altas_aprobadas == {SUELTA: "Location"}, (
        f"PERDIDAS C8: la entidad anclada sin relacion no se aprueba: {resultado.altas_aprobadas}")
    assert resultado.altas_sin_relacion == [SUELTA]
    assert resultado.resumen()["entidades_sin_relacion"] == 1


@pytest.mark.parametrize("caso", [
    "externo", "otro_paso", "sin_proveedor", "sin_tipo", "sin_fragmentos",
    "nombre_no_literal", "fragmento_fuera", "secreto", "ruta_distinta",
    "identidad_sucia",
])
def test_c8_falla_cerrado(caso):
    alta, kw = None, {}
    if caso == "externo":
        alta = _alta_suelta(providers=["ollama", "external"])
    elif caso == "otro_paso":
        alta = _alta_suelta(produced_by=["extract.local"])
    elif caso == "sin_proveedor":
        alta = _alta_suelta(providers=[])
    elif caso == "sin_tipo":
        alta = _alta_suelta(entity_type=None)
    elif caso == "sin_fragmentos":
        alta = _alta_suelta(evidence_fragment_ids=[])
    elif caso == "nombre_no_literal":
        kw["texto"] = "Al norte queda un puerto de pescadores."
    elif caso == "fragmento_fuera":
        kw["en_procedencia"] = False
    elif caso == "secreto":
        kw["visibilidad"] = "secret"
    elif caso == "ruta_distinta":
        kw["ruta"] = "narrator"
    elif caso == "identidad_sucia":
        alta = _alta_suelta(reason_codes=["NO_CANDIDATE", "AMBIGUOUS_CANDIDATES"])
    resultado = _corrida_con_suelta(alta, **kw)
    assert SUELTA not in resultado.altas_aprobadas, (
        f"PERDIDAS C8 ABIERTA: {caso} aprueba la entidad sin relacion")
    assert resultado.altas_sin_relacion == []


def test_c8_no_aprueba_un_nombre_compartido_con_otra_alta():
    altas = {P.SUJETO: P._alta("Sela Marrec"), P.OBJETO: P._alta("Cofradia de Ambar"),
             SUELTA: _alta_suelta(),
             "entity:new:vado-alto-2": _alta_suelta()}
    propuesta = P._propuesta(altas=altas, confianza=0.1)
    propuesta["plan_context_by_run"][P.JOB][review_plan.PROVENANCE_KEY]["fragments"].append(
        {"fragment_id": FRAG_SUELTA, "literal_text": TEXTO_SUELTA})
    resultado = A.clasificar_corrida([propuesta], P.JOB, visibilidad_de_la_ruta="player")
    assert resultado.altas_aprobadas == {}, (
        f"PERDIDAS C8 DUPLICADO: {resultado.altas_aprobadas}")


# ===========================================================================
# 1. C8 -- el sobre publica evidencia y origen de cada alta
# ===========================================================================

def test_cada_alta_lleva_su_evidencia_y_su_origen():
    menciones = [
        SimpleNamespace(evidence_fragment_ids=["f2", "f1"], produced_by_step="extract.semantic",
                        provider_trace=[{"provider": "ollama"}]),
        SimpleNamespace(evidence_fragment_ids=["f1"], produced_by_step="extract.local",
                        provider_trace=[{"provider": "local"}]),
    ]
    datos = review_export._evidencia_y_origen(menciones)
    assert datos == {"evidence_fragment_ids": ["f1", "f2"],
                     "produced_by": ["extract.local", "extract.semantic"],
                     "providers": ["local", "ollama"]}, f"PERDIDAS SOBRE: {datos}"
    assert review_export._evidencia_y_origen([]) == {}


# ===========================================================================
# 1. C8 -- el sellado escribe la entidad por el writer normal
# ===========================================================================

def _contexto_suelto(**alta_extra):
    alta = {"entity_type": "Location", "name": "Vado Alto", "aliases": [],
            "confidence": 0.5, "evidence_fragment_ids": [FRAG_SUELTA]}
    alta.update(alta_extra)
    return R._contexto(altas={SUELTA: alta}, anclas={})


def _sellar_suelta(contexto, **kw):
    return review_plan.seal_review_plan(
        workspace=R.W.WORKSPACE, job_id=R.JOB, revision=1, approved=[],
        decision_ids={}, now=R.AHORA,
        approved_entities=[{"entity_id": SUELTA, "entity_type": "Location"}],
        standalone_entities=[SUELTA], run_context=contexto, **kw)


def test_el_sellado_escribe_la_entidad_sin_relacion_con_su_decision():
    build = _sellar_suelta(_contexto_suelto())
    plan = build.plan_doc
    (op,) = plan["mutation_operations"]
    assert op["operation_type"] == "CREATE_ENTITY" and op["target_entity_id"] == SUELTA, (
        f"PERDIDAS SELLADO: {plan['mutation_operations']}")
    assert op["evidence_fragment_ids"] == [FRAG_SUELTA]
    (decision,) = plan["decisions"]
    assert decision["decision_id"] == op["decision_id"] == f"decision:alta:{SUELTA}"
    assert decision["decision"] == "ACCEPT" and decision["negated"] is False
    assert decision["subject_entity_id"] == decision["object_entity_id"] == SUELTA
    assert decision["predicate"] == review_plan.PREDICATE_ENTITY_ALTA
    assert review_plan.REASON_ENTITY_WITHOUT_RELATION in decision["reason_codes"]
    assert review_plan.REASON_POLICY_APPROVED in decision["reason_codes"]
    cadena = [v["validator"] for v in plan["local_approval"]["validator_chain"]]
    assert review_plan.VALIDATOR_POLICY in cadena and "human_review" not in cadena, cadena
    driver = R.GrafoVivo()
    resultado = R._aplicar(plan, driver)
    assert resultado.outcome == R.OUTCOME_APPLIED, f"PERDIDAS WRITER: {resultado}"
    assert SUELTA in R._entidades_creadas(driver), "PERDIDAS WRITER: no se creo la entidad"


def test_sin_evidencia_el_alta_suelta_no_entra():
    with pytest.raises(review_plan.ReviewPlanError) as exc:
        _sellar_suelta(_contexto_suelto(evidence_fragment_ids=[]))
    assert exc.value.code == "NO_APPLICABLE_PROPOSALS"


def test_sin_sueltas_ni_aprobadas_sigue_sin_haber_plan():
    with pytest.raises(review_plan.ReviewPlanError) as exc:
        review_plan.seal_review_plan(
            workspace=R.W.WORKSPACE, job_id=R.JOB, revision=1, approved=[],
            decision_ids={}, now=R.AHORA)
    assert exc.value.code == "NO_APPROVED_PROPOSALS"


def test_un_alta_de_una_persona_sin_relacion_sigue_sin_referencia():
    contexto = R._contexto(altas=R._altas(R.ILARIA, R.CASA, R.OTRA), anclas={})
    prop = R._propuesta(1, contexto, R.ILARIA, R.CASA)
    build = R._sellar([prop], [R.ILARIA, R.CASA, R.OTRA])
    omitidas = {o.entity_id: o.code for o in build.altas_omitted}
    assert omitidas.get(R.OTRA) == "ALTA_NOT_REFERENCED", (
        f"PERDIDAS PERSONA: un alta humana sin relacion entra sin decision: {omitidas}")


# ===========================================================================
# 2. Carga en frio
# ===========================================================================

class _Reloj:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _carril(transporte, cargado, reloj=None, **kw):
    return semantica.CarrilSemantico(
        OllamaConfig(url="http://ollama.example.invalid:11434", model="m", timeout=900,
                     retries=kw.pop("retries", 0)),
        presupuesto_s=kw.pop("presupuesto_s", 100_000), transporte=transporte,
        reloj=reloj or _Reloj(), techo_por_llamada_s=900,
        modelo_cargado=cargado, dormir=kw.pop("dormir", lambda s: None), **kw)


def test_con_el_modelo_sin_cargar_se_espera_a_la_carga_antes_de_llamar():
    reloj = _Reloj()
    estados = iter([False, True])
    vistos: list = []

    def transporte(url, payload, timeout):
        vistos.append("prompt" in payload)
        if "prompt" not in payload:
            reloj.t += 1500  # la carga en frio tarda 25 minutos
            return {"response": "", "done": True}
        return {"response": "{}", "model": "m"}

    carril = _carril(transporte, lambda: next(estados), reloj)
    respuesta = carril.cliente.generate("hola")
    assert vistos == [False, True], f"PERDIDAS CARGA: no se pidio la carga antes: {vistos}"
    assert respuesta.llamadas[0]["espera_de_carga_ms"] == 1_500_000, respuesta.llamadas
    assert carril.esperas_de_carga == 1 and carril.espera_de_carga_ms == 1_500_000
    uso = resumir_uso([SimpleNamespace(recortes={}, llamadas=list(respuesta.llamadas))])
    assert uso["esperas_de_carga"] == 1 and uso["espera_de_carga_ms"] == 1_500_000, uso


def test_un_fallo_mientras_el_modelo_se_carga_no_pierde_el_episodio():
    estados = iter([True, False, True])  # antes: cargado (cree); tras el fallo: no
    llamadas = {"n": 0}

    def transporte(url, payload, timeout):
        if "prompt" not in payload:
            return {"response": "", "done": True}
        llamadas["n"] += 1
        if llamadas["n"] == 1:
            raise TimeoutError("timed out")
        return {"response": "{}", "model": "m"}

    carril = _carril(transporte, lambda: next(estados, True))
    respuesta = carril.cliente.generate("hola")
    assert respuesta.text == "{}", "PERDIDAS CARGA: el episodio se perdio"
    assert respuesta.llamadas[0]["error"] == "MODELO_EN_CARGA", respuesta.llamadas
    assert carril.fallos_seguidos == 0 and carril.caido is None
    uso = resumir_uso([SimpleNamespace(recortes={}, llamadas=list(respuesta.llamadas))])
    assert uso["errores"] == {"MODELO_EN_CARGA": 1} and uso["esperas_de_carga"] == 1, uso


def test_un_timeout_con_el_modelo_cargado_sigue_como_siempre():
    vistos: list = []

    def transporte(url, payload, timeout):
        vistos.append("prompt" in payload)
        raise TimeoutError("timed out")

    carril = _carril(transporte, lambda: True)
    with pytest.raises(OllamaTimeout) as exc:
        carril.cliente.generate("hola")
    assert vistos == [True], f"PERDIDAS CARGA: con el modelo cargado se pidio carga: {vistos}"
    assert [c["error"] for c in exc.value.llamadas] == ["TIMEOUT"]
    assert carril.fallos_seguidos == 1 and carril.esperas_de_carga == 0


def test_sin_api_ps_no_se_espera_nada():
    vistos: list = []
    carril = _carril(lambda u, p, t: vistos.append("prompt" in p) or {"response": "{}"},
                     lambda: None)
    carril.cliente.generate("hola")
    assert vistos == [True] and carril.esperas_de_carga == 0


def test_la_espera_de_carga_esta_acotada():
    reloj = _Reloj()

    def dormir(s):
        reloj.t += max(s, 1.0)

    def transporte(url, payload, timeout):
        if "prompt" not in payload:
            raise oc.OllamaUnavailable("HTTP 500")  # Ollama aborta la carga
        return {"response": "{}", "model": "m"}

    carril = _carril(transporte, lambda: False, reloj, dormir=dormir,
                     espera_de_carga_max_s=100)
    carril.cliente.generate("hola")
    assert 100_000 <= carril.espera_de_carga_ms <= 115_000, carril.espera_de_carga_ms
    carril.cliente.generate("hola")
    assert carril.esperas_de_carga == 1, "PERDIDAS CARGA: la espera no tiene tope total"


# ===========================================================================
# 3. Volver a procesar si cambia la version de procesado
# ===========================================================================

def _trabajo(nombre, status="complete", version=None):
    payload = {"source_path": "/boveda/ws/%s.md" % nombre}
    if version is not None:
        payload[cola_de_juego.CLAVE_VERSION] = version
    return {"job_type": "ingest_v3", "status": status, "payload_json": json.dumps(payload)}


def test_lo_ingerido_con_otra_version_se_vuelve_a_procesar():
    actual = cola_de_juego.version_de_procesado()
    assert actual and f"politica={A.POLITICA_VERSION}" in actual, actual
    fuentes = [R_fuente(n) for n in ("antigua", "misma", "en-cola", "otra")]
    trabajos = [_trabajo("antigua"), _trabajo("misma", version=actual),
                _trabajo("en-cola", status="pending"), _trabajo("otra", version="v0")]
    plan = cola_de_juego.planificar(fuentes, trabajos, workspace="ws", plano_regla="plano")
    assert [t for t, _p in plan.encolar] == ["antigua", "otra"], (
        f"PERDIDAS REPROCESO: {plan.encolar} / {plan.omitidas}")
    assert dict(plan.omitidas) == {"misma": cola_de_juego.YA_INGERIDA,
                                   "en-cola": cola_de_juego.YA_INGERIDA}
    assert all(p[cola_de_juego.CLAVE_VERSION] == actual for _t, p in plan.encolar)


def R_fuente(nombre):
    return SimpleNamespace(
        titulo=nombre, ruta="/boveda/ws/%s.md" % nombre, perfil=None, catalogo=None,
        ambito=SimpleNamespace(workspace="ws", partida_id=None, regla="juego",
                               visibility="player"))
