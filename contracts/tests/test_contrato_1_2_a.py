"""Pruebas de la parte de A del contrato 1.2.0 (conocimiento.py, motor.py, validacion.py).

docs/PROPUESTA_CONTRATO_1_2.md §3.1, §5.2-§5.5 y §6.1 (ID-07..09, ID-12..14 en lo que
depende de `Claim`). Cada prueba protege una regla y se pone roja con la mutación de
esa regla (registro en el informe del commit). Material sintético y neutral.

Los campos de `SourceChunk` 1.2.0 (`ambito`, `visibilidad_documental`) son de B
(fuente.py). Mientras no estén, `_fragmento` los superpone sin tocar el DTO; cuando
B los materialice, se usan los del propio DTO.
"""
from __future__ import annotations

import copy
import inspect
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from s9k_contrato import KnowledgeBatch, SourceChunk, validar_lote
from s9k_contrato.comun import AmbitoRef, ElementoRef, NivelVisibilidad as N, PrivacyClass
from s9k_contrato.conocimiento import Attribution, IdentityOperation, RestriccionPropuesta, RevelacionPropuesta
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.errores import ContratoInvalido
from s9k_contrato.ids import ambito_raiz, derive_id, propuesta_revelacion_id, sesion_id
from s9k_contrato.motor import AlcanceConsulta, EngineContext, EntityCandidate, comprobar_entrada
from s9k_contrato.validacion import cargar_lote, proposal_id_de

RAIZ = Path(__file__).resolve().parents[1]
V = "boveda-ejemplo"
RAIZ_AMB = AmbitoRef(ambito_id=ambito_raiz(V), nivel="boveda")
P1 = AmbitoRef(ambito_id=derive_id("amb", V, "p1"), nivel="partida", cadena=[ambito_raiz(V)])
P2 = AmbitoRef(ambito_id=derive_id("amb", V, "p2"), nivel="partida", cadena=[ambito_raiz(V)])


def cargar(nombre: str) -> dict:
    return json.loads((RAIZ / "ejemplos" / "v1" / f"{nombre}.json").read_text(encoding="utf-8"))


def lote() -> dict:
    return copy.deepcopy(cargar("knowledge_batch_basico"))


class _Superpuesto:
    """Fragmento con los campos 1.2.0 de B superpuestos (solo mientras fuente.py no los tenga)."""

    def __init__(self, ch, **extra):
        self._ch, self._extra = ch, extra

    def __getattr__(self, k):
        return self._extra[k] if k in self._extra else getattr(self._ch, k)


def _fragmento(datos: dict, ambito: AmbitoRef | None = None, nivel: N | None = None, **cambios):
    ch = SourceChunk.model_validate({**datos, **cambios})
    extra = {"ambito": ambito, "visibilidad_documental": nivel}
    if all(k in SourceChunk.model_fields for k in extra):
        return ch.model_copy(update=extra)
    return _Superpuesto(ch, **extra)


def fragmentos(ambito=None, nivel=None) -> dict:
    ch = _fragmento(cargar("source_chunk_texto"), ambito, nivel)
    return {ch.chunk_id: ch}


def codigos(d: dict, chunks=None) -> set[C]:
    return {x.code for x in validar_lote(KnowledgeBatch.model_validate(d), chunks if chunks is not None else fragmentos())}


def codigo_de_carga(d: dict) -> set[C]:
    with pytest.raises(ContratoInvalido) as e:
        cargar_lote(d)
    return {x.code for x in e.value.violaciones}


def restriccion(nivel="secreto", origen="indicada_en_texto", evidence_ids=None) -> dict:
    return {"nivel": nivel, "origen": origen, "reason_code": "texto_lo_dice", "reason_es": "El texto lo declara secreto.",
            "evidence_ids": evidence_ids or []}


# =============================================================== clasificación propuesta
def test_el_motor_no_propone_denegado_ni_una_restriccion_del_modelo_sin_evidencias():
    d = lote()
    d["claims"][0]["restriccion_propuesta"] = restriccion("denegado")
    assert codigo_de_carga(d) == {C.CLASIFICACION_INVALIDA}
    d["claims"][0]["restriccion_propuesta"] = restriccion("secreto", origen="modelo")
    assert codigo_de_carga(d) == {C.CLASIFICACION_INVALIDA}
    d["claims"][0]["restriccion_propuesta"] = restriccion("secreto", origen="modelo",
                                                          evidence_ids=d["claims"][0]["evidence_ids"])
    cargar_lote(d)


def test_restriccion_propuesta_solo_restringe_su_fuente():
    d = lote()
    d["claims"][0]["restriccion_propuesta"] = restriccion("general")
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, fragmentos(nivel=N.secreto))       # amplía
    d["claims"][0]["restriccion_propuesta"] = restriccion("secreto")
    assert C.VISIBILIDAD_AMPLIADA not in codigos(d, fragmentos(nivel=N.secreto))   # igual
    assert C.VISIBILIDAD_AMPLIADA not in codigos(d, fragmentos(nivel=N.partida))   # restringe
    d["claims"][0]["restriccion_propuesta"] = restriccion("usuario")
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, fragmentos(nivel=N.director))      # incomparable
    # Sin clasificación de la fuente (pendiente) nada por debajo de pendiente es admisible.
    d["claims"][0]["restriccion_propuesta"] = restriccion("secreto")
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, fragmentos(nivel=None))


# =============================================================== equivalencia
def _op(op: str, ids: list[str], evs: list[str], result=None) -> dict:
    return {"op_id": derive_id("idn", V, op, *ids), "op": op, "entity_ids": ids, "result_entity_ids": result or [],
            "evidence_ids": evs, "reason_es": "Prueba.",
            "decision": {"status": "candidato", "reason_code": "prueba", "reason_es": "Prueba.", "decided_by": "motor",
                         "auto_accepted": False, "support": {"method": "no_comprobado", "verdict": "no_comprobado"}}}


def test_equivalencia_entre_exactamente_dos_entidades_que_siguen_separadas():
    d = lote()
    a, b, c = (e["entity_id"] for e in d["entities"][:3])
    ev = d["evidences"][0]["evidence_id"]
    IdentityOperation.model_validate(_op("equivalencia", [a, b], [ev]))
    for mala in (_op("equivalencia", [a, b, c], [ev]), _op("equivalencia", [a, a], [ev]),
                 _op("equivalencia", [a, b], [ev], result=[a])):
        with pytest.raises(ValidationError, match="equivalencia"):
            IdentityOperation.model_validate(mala)


def test_equivalencia_y_fusion_del_mismo_par_no_coexisten():
    d = lote()
    a, b = d["entities"][0]["entity_id"], d["entities"][3]["entity_id"]
    ev = d["evidences"][2]["evidence_id"]
    d["identity_operations"] = [_op("equivalencia", [a, b], [ev])]
    assert C.EQUIVALENCIA_EXPUESTA not in codigos(d)
    d["identity_operations"].append(_op("fusionar", [a, b], [ev], result=[a]))
    assert C.EQUIVALENCIA_EXPUESTA in codigos(d)


def _dos_fragmentos(nivel_entidades: N, nivel_apoyo: N) -> tuple[dict, dict]:
    """Lote con un segundo fragmento (mismo texto) que solo sustenta una fusión."""
    d = lote()
    base = cargar("source_chunk_texto")
    otro_id = derive_id("chk", V, "segundo")
    ch1 = _fragmento(base, nivel=nivel_entidades)
    ch2 = _fragmento(base, nivel=nivel_apoyo, chunk_id=otro_id)
    ev = copy.deepcopy(d["evidences"][2])
    ev.update(evidence_id=derive_id("evd", V, "apoyo-fusion"), chunk_id=otro_id)
    d["evidences"].append(ev)
    d["chunk_ids_processed"].append(otro_id)
    d["metrics"].update(chunks_received=2, chunks_processed=2)
    a, b = d["entities"][0]["entity_id"], d["entities"][3]["entity_id"]
    d["identity_operations"] = [_op("fusionar", [a, b], [ev["evidence_id"]], result=[a])]
    return d, {ch1.chunk_id: ch1, ch2.chunk_id: ch2}


def test_fusion_sustentada_solo_por_algo_mas_restrictivo_debe_ser_equivalencia():
    d, chs = _dos_fragmentos(N.general, N.secreto)
    assert C.EQUIVALENCIA_EXPUESTA in codigos(d, chs)
    d, chs = _dos_fragmentos(N.general, N.general)
    assert C.EQUIVALENCIA_EXPUESTA not in codigos(d, chs)


# =============================================================== revelaciones propuestas
def _propuesta(d: dict, **cambios) -> dict:
    ses = sesion_id(V, P1.ambito_id, 3)
    claim = d["claims"][0]
    p = {"proposal_id": propuesta_revelacion_id(V, ses, ["clave-logica-de-la-afirmacion"], "personaje:tomas"),
         "elementos": [{"tipo": "afirmacion", "id": claim["claim_id"]}],
         "destinatario": {"tipo": "personaje", "entity_id": d["entities"][3]["entity_id"], "texto": "Tomás",
                          "resolution": "resuelta"},
         "session_id": ses, "session_order": 3, "comunicacion": "ambigua", "evidence_ids": claim["evidence_ids"],
         "decision": {"status": "candidato", "reason_code": "propuesta", "reason_es": "Propuesta del motor.",
                      "decided_by": "motor", "auto_accepted": False,
                      "support": {"method": "no_comprobado", "verdict": "no_comprobado"}}}
    p.update(cambios)
    if "proposal_id" not in cambios:          # id derivado como lo exige validar_lote (§5.3.1)
        try:
            esperado = proposal_id_de(KnowledgeBatch.model_validate(d), RevelacionPropuesta.model_validate(p))
        except ValidationError:
            esperado = None                    # la propuesta es inválida: la prueba lo comprueba
        p["proposal_id"] = esperado or p["proposal_id"]
    return p


def test_revelacion_propuesta_valida_y_nunca_concedida_por_el_motor():
    d = lote()
    d["revelaciones_propuestas"] = [_propuesta(d)]
    assert codigos(d) == set()
    d["revelaciones_propuestas"][0]["decision"]["decided_by"] = "humano"
    assert C.REVELACION_INDEBIDA in codigos(d)
    d["revelaciones_propuestas"] = [_propuesta(d)]
    d["revelaciones_propuestas"][0]["decision"].update(status="sustentado", auto_accepted=True,
                                                        support={"method": "regla", "verdict": "sustenta"})
    assert C.REVELACION_INDEBIDA in codigos(d)


def test_destinatario_usuario_y_comunicacion_inequivoca_sin_sustento():
    d = lote()
    d["revelaciones_propuestas"] = [_propuesta(d, destinatario={"tipo": "usuario", "texto": "Ana", "resolution": "no_resuelta"})]
    assert codigo_de_carga(d) == {C.REVELACION_INDEBIDA}
    d["revelaciones_propuestas"] = [_propuesta(d, comunicacion="inequivoca")]
    with pytest.raises(ContratoInvalido, match="ESQUEMA_INVALIDO"):
        cargar_lote(d)


def test_propuesta_con_referencias_de_otra_boveda():
    d = lote()
    d["revelaciones_propuestas"] = [_propuesta(d, evidence_ids=[derive_id("evd", "otra-boveda", "x")])]
    assert C.AISLAMIENTO_BOVEDA in codigos(d)


# =============================================================== temporalidad
def test_tiempo_con_precision_conocida_exige_expresion_original():
    d = lote()
    d["claims"][2]["vigencia"] = {"precision": "intervalo", "start": "1643", "end": "1650"}
    assert C.TIEMPO_SIN_EXPRESION_ORIGINAL in codigos(d)
    d["claims"][2]["vigencia"] = {"precision": "desconocida"}
    assert C.TIEMPO_SIN_EXPRESION_ORIGINAL not in codigos(d)


@pytest.mark.parametrize("start,original,ingesta", [
    ("2026-12-19", "ayer", True),           # fecha = fecha de ingesta, sin cifras en el texto
    ("2026", "este año", True),             # a la granularidad del valor (año con año)
    ("2026-12", "este mes", True),
    ("2026", "en 2026", False),             # la cifra está en el texto: no es la fecha de ingesta
    ("2026-11", "noviembre", False),        # otro mes
    ("1643", "En 1643", False),
])
def test_fecha_del_mundo_igual_a_la_de_ingesta(start, original, ingesta):
    d = lote()
    d["claims"][0]["valid_time"] = {"precision": "exacta", "start": start, "original_text": original}
    assert (C.TIEMPO_DE_INGESTA in codigos(d)) is ingesta


# =============================================================== ámbitos
def test_un_lote_es_un_ambito():
    d = lote()
    d["ambito"] = RAIZ_AMB.model_dump(mode="json")
    assert C.AISLAMIENTO_AMBITO not in codigos(d, fragmentos(RAIZ_AMB, N.general))
    assert C.AISLAMIENTO_AMBITO in codigos(d, fragmentos(P1, N.general))
    assert C.AISLAMIENTO_AMBITO in codigos(d, fragmentos(None, N.general))
    d.pop("ambito")
    assert C.AISLAMIENTO_AMBITO not in codigos(d, fragmentos(None, N.general))     # 1.1.0: ninguno declara


def test_ambito_de_otra_boveda():
    d = lote()
    d["ambito"] = {"ambito_id": ambito_raiz("otra-boveda"), "nivel": "boveda"}
    assert C.AISLAMIENTO_BOVEDA in codigos(d)


def test_contexto_previo_solo_de_la_cadena_y_no_mas_restrictivo():
    d = lote()
    d["ambito"] = P1.model_dump(mode="json")
    previo = _fragmento(cargar("source_chunk_texto"), RAIZ_AMB, N.general, chunk_id=derive_id("chk", V, "previo"))
    d["referenced_chunk_ids"] = [previo.chunk_id]
    chs = {**fragmentos(P1, N.partida), previo.chunk_id: previo}
    assert codigos(d, chs) == set()
    hermano = _fragmento(cargar("source_chunk_texto"), P2, N.general, chunk_id=previo.chunk_id)
    assert C.AISLAMIENTO_AMBITO in codigos(d, {**fragmentos(P1, N.partida), previo.chunk_id: hermano})
    secreto = _fragmento(cargar("source_chunk_texto"), RAIZ_AMB, N.secreto, chunk_id=previo.chunk_id)
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, {**fragmentos(P1, N.partida), previo.chunk_id: secreto})


class _Sin:
    def find(self, *a, **k): return []
    def get(self, *a, **k): return []
    def find_contextual(self, *a, **k): return []


def _ctx(ambito):
    return EngineContext(vault_id=V, run_id=derive_id("run", V, "x"), job_id=derive_id("job", V, "x"),
                         config_snapshot_id="cfg:" + "0" * 32, deadline_seconds=10, providers=None, lookup=_Sin(),
                         ambito=ambito, nivel_lote=N.general)


def test_entrada_del_motor_rechaza_ambitos_mezclados_o_ajenos():
    base = cargar("source_chunk_texto")
    a = _fragmento(base, P1, N.general)
    b = _fragmento(base, P2, N.general, chunk_id=derive_id("chk", V, "otro"))
    comprobar_entrada([a], _ctx(P1))
    for chunks, ctx in (([a, b], _ctx(P1)), ([a], _ctx(P2)), ([a], _ctx(None))):
        with pytest.raises(ContratoInvalido) as e:
            comprobar_entrada(chunks, ctx)
        assert C.AISLAMIENTO_AMBITO in {x.code for x in e.value.violaciones}


def test_alcance_y_candidata_1_2():
    with pytest.raises(ValidationError, match="AISLAMIENTO_BOVEDA"):
        AlcanceConsulta(vault_id=V, ambito_id=P1.ambito_id, cadena=[ambito_raiz("otra-boveda")])
    al = AlcanceConsulta.de_ambito(P1, N.partida)
    assert al.cadena == [ambito_raiz(V)] and al.nivel_lote == N.partida
    d = lote()["entities"][0]
    cand = EntityCandidate(entity_id=d["entity_id"], preferred_label="Clara", entity_type=d["entity_type"])
    assert cand.privacy == PrivacyClass.reservado and cand.nivel_visibilidad is None
    # El protocolo acepta el alcance como argumento nombrado.
    from s9k_contrato.motor import CandidateLookup
    for m in ("find", "get", "find_contextual"):
        assert inspect.signature(getattr(CandidateLookup, m)).parameters["alcance"].kind == inspect.Parameter.KEYWORD_ONLY


def test_rumor_sin_hablante_y_postura():
    Attribution(kind="rumor", stance="rumorea")
    with pytest.raises(ValidationError, match="rumor"):
        Attribution(kind="rumor", speaker_entity_id=derive_id("ent", V, "x"))


# =============================================================== identidad (clave v2 de B)
def _clave_v2():
    from s9k_contrato import publicacion
    f = publicacion.clave_logica_afirmacion
    return f if "ambito_id" in inspect.signature(f).parameters else None


requiere_v2 = pytest.mark.skipif(_clave_v2() is None, reason="pendiente: clave_logica_afirmacion v2 (publicacion.py, B)")


def _afirmacion(**cambios):
    b = KnowledgeBatch.model_validate(lote())
    c = b.claims[0]
    return type(c).model_validate({**c.model_dump(), **cambios})


@requiere_v2
@pytest.mark.parametrize("cambio", [
    {"valid_time": {"precision": "exacta", "start": "1650", "original_text": "En 1650"}},   # ID-07
    {"polarity": "negativa"},                                                                  # ID-08
    {"modality": "posible"},                                                                   # ID-09
])
def test_id07_09_tiempo_negacion_y_modalidad_distinguen(cambio):
    k = _clave_v2()
    assert k(_afirmacion(), ambito_id=ambito_raiz(V)) != k(_afirmacion(**cambio), ambito_id=ambito_raiz(V))


@requiere_v2
def test_id12_13_reingesta_y_visibilidad_no_cambian_la_clave():
    k = _clave_v2()
    base = _afirmacion()
    otra = _afirmacion(claim_id=derive_id("clm", V, "reingesta"), evidence_ids=[],
                       predicate={**base.predicate.model_dump(), "label_es": "deja"}, predicate_original="dejó",
                       restriccion_propuesta=restriccion("secreto"))
    assert k(base, ambito_id=ambito_raiz(V)) == k(otra, ambito_id=ambito_raiz(V))


@requiere_v2
def test_id14_misma_proposicion_en_ambitos_distintos():
    k = _clave_v2()
    c = _afirmacion()
    assert len({k(c, ambito_id=a) for a in (ambito_raiz(V), P1.ambito_id, P2.ambito_id)}) == 3
