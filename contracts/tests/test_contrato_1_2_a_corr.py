"""Correcciones de la revisión independiente del contrato 1.2.0 (parte de A: validacion.py y conocimiento.py).

Una prueba por hallazgo (A2, M2, M3, M9, M10 y bajos) más el campo `Attribution.speaker_text`.
Los nombres son inventados; nada depende de una obra concreta.
"""
from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from s9k_contrato import KnowledgeBatch, validar_lote
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.conocimiento import Attribution, RevelacionPropuesta
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id
from s9k_contrato.validacion import pendientes_del_escritor


def pendientes(d: dict, chunks) -> list:
    return [x.code for x in pendientes_del_escritor(KnowledgeBatch.model_validate(d), chunks)]

from test_contrato_1_2_a import (P1, P2, RAIZ_AMB, V, _dos_fragmentos, _fragmento, _op, _propuesta, cargar,
                                 codigos, fragmentos, lote, restriccion)


# =============================================================== A2: fusión apoyada solo en una cita secreta
def test_a2_la_cita_secreta_en_las_dos_entidades_no_oculta_la_equivalencia():
    d, chs = _dos_fragmentos(N.general, N.secreto)
    secreta = d["identity_operations"][0]["evidence_ids"][0]
    for e in (d["entities"][0], d["entities"][3]):       # «A es B»: la cita sustenta también a cada entidad
        e["evidence_ids"].append(secreta)
    assert C.EQUIVALENCIA_EXPUESTA in codigos(d, chs)
    # Si TODA la evidencia de las dos entidades es la secreta, la fusión no revela nada nuevo.
    for e in (d["entities"][0], d["entities"][3]):
        e["evidence_ids"] = [secreta]
        e["description_evidence_ids"] = []
        for a in e.get("aliases", []):
            a["evidence_ids"] = [secreta]
    assert C.EQUIVALENCIA_EXPUESTA not in codigos(d, chs)


def test_a2_entidad_ya_publicada_sin_nivel_conocido_se_senala():
    d, chs = _dos_fragmentos(N.general, N.secreto)
    publicada = derive_id("ent", V, "ya-publicada")
    d["referenced_entity_ids"] = [*d.get("referenced_entity_ids", []), publicada]
    op = d["identity_operations"][0]
    op["entity_ids"] = [op["entity_ids"][0], publicada]
    # Segunda revisión (N2): no invalida el lote; es un pendiente del escritor.
    assert C.EQUIVALENCIA_NO_COMPROBABLE not in codigos(d, chs)
    assert C.EQUIVALENCIA_NO_COMPROBABLE in pendientes(d, chs)
    # Un lote 1.1.0 no recibe exigencias nuevas.
    d["schema_version"] = "1.1.0"
    assert C.EQUIVALENCIA_NO_COMPROBABLE not in pendientes(d, chs)


def test_a2_funcion_para_el_escritor_con_el_nivel_publicado():
    from s9k_contrato.validacion import fusion_revela_equivalencia as f
    assert f([N.secreto], [N.general]) is True
    assert f([N.general], [N.general]) is False
    assert f([N.secreto], [N.secreto]) is False
    assert f([N.secreto], [N.secreto, N.general]) is True      # cuenta el nivel más permisivo de la entidad
    assert f([N.secreto, N.general], [N.general]) is False      # basta un apoyo visible para esa audiencia
    assert f([N.usuario], [N.director]) is True                 # incomparable: alguna audiencia no lo ve
    with pytest.raises(ValueError):
        f([], [N.general])


# =============================================================== M2: contexto previo del fragmento
def _lote_p1_con_contexto(previo, **pc) -> tuple[dict, dict]:
    d = lote()
    d["ambito"] = P1.model_dump(mode="json")
    contexto = {"previous_chunk_ids": [previo.chunk_id] if previo is not None else [], "text": "Texto previo."}
    contexto.update(pc)
    ch = _fragmento(cargar("source_chunk_texto"), P1, N.partida, prior_context=contexto)
    chs = {ch.chunk_id: ch}
    if previo is not None:
        chs[previo.chunk_id] = previo
    return d, chs


def test_m2_contexto_previo_de_una_partida_hermana_o_mas_restrictivo():
    pid = derive_id("chk", V, "previo")
    raiz = _fragmento(cargar("source_chunk_texto"), RAIZ_AMB, N.general, chunk_id=pid)
    assert codigos(*_lote_p1_con_contexto(raiz)) == set()
    hermana = _fragmento(cargar("source_chunk_texto"), P2, N.general, chunk_id=pid)
    assert C.AISLAMIENTO_AMBITO in codigos(*_lote_p1_con_contexto(hermana))
    secreto = _fragmento(cargar("source_chunk_texto"), RAIZ_AMB, N.secreto, chunk_id=pid)
    assert C.VISIBILIDAD_AMPLIADA in codigos(*_lote_p1_con_contexto(secreto))


def test_m2_contexto_previo_sin_procedencia_comprobable():
    # Segunda revisión (N1a): no invalida el lote, pero no se calla (pendiente del escritor).
    d, chs = _lote_p1_con_contexto(None)                           # texto sin fragmentos de origen
    assert codigos(d, chs) == set() and pendientes(d, chs) == [C.CONTEXTO_NO_COMPROBABLE]
    pid = derive_id("chk", V, "previo")
    d, chs = _lote_p1_con_contexto(_fragmento(cargar("source_chunk_texto"), RAIZ_AMB, N.general, chunk_id=pid))
    del chs[pid]                                                   # el fragmento previo no se proporciona
    assert codigos(d, chs) == set() and pendientes(d, chs) == [C.CONTEXTO_NO_COMPROBABLE]


# =============================================================== M3: cadena del lote frente a la de sus fragmentos
def test_m3_la_cadena_del_lote_no_puede_incluir_a_una_hermana():
    d = lote()
    d["ambito"] = {**P1.model_dump(mode="json"), "cadena": [RAIZ_AMB.ambito_id, P2.ambito_id]}
    hermana = _fragmento(cargar("source_chunk_texto"), P2, N.general, chunk_id=derive_id("chk", V, "previo"))
    d["referenced_chunk_ids"] = [hermana.chunk_id]
    chs = {**fragmentos(P1, N.partida), hermana.chunk_id: hermana}
    assert C.AISLAMIENTO_AMBITO in codigos(d, chs)
    d["ambito"] = P1.model_dump(mode="json")
    d["referenced_chunk_ids"] = []
    assert codigos(d, fragmentos(P1, N.partida)) == set()


# =============================================================== M9: compatibilidad 1.1.0
def test_m9_un_lote_1_1_0_valido_sigue_siendolo():
    d = lote()
    d["claims"][0]["valid_time"] = {"precision": "exacta", "start": "1643"}
    assert C.TIEMPO_SIN_EXPRESION_ORIGINAL in codigos(d)
    d["schema_version"] = "1.1.0"
    assert codigos(d) == set()
    d["claims"][0]["valid_time"] = {"precision": "exacta", "start": "2026-12-19", "original_text": "ayer"}
    assert codigos(d) == set()


# =============================================================== M10: nivel de la región visual
def test_m10_cuenta_el_nivel_mas_restrictivo_entre_fragmento_y_region():
    d = copy.deepcopy(cargar("knowledge_batch_diagrama"))
    base = cargar("source_chunk_diagrama")
    d["entities"][0]["restriccion_propuesta"] = restriccion("partida")
    llano = _fragmento(base, nivel=N.general)
    assert C.VISIBILIDAD_AMPLIADA not in codigos(d, {llano.chunk_id: llano})
    regiones = [{**r, "visibilidad": "secreto"} for r in base["visual_regions"]]
    con_region = _fragmento(base, nivel=N.general, visual_regions=regiones)
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, {con_region.chunk_id: con_region})


def test_m10_contexto_con_una_region_mas_restrictiva():
    d = lote()
    d["ambito"] = P1.model_dump(mode="json")
    base = cargar("source_chunk_diagrama")
    pid = derive_id("chk", V, "previo")
    d["referenced_chunk_ids"] = [pid]
    llano = _fragmento(base, RAIZ_AMB, N.general, chunk_id=pid)
    assert C.VISIBILIDAD_AMPLIADA not in codigos(d, {**fragmentos(P1, N.partida), pid: llano})
    regiones = [{**r, "visibilidad": "secreto"} for r in base["visual_regions"]]
    con_region = _fragmento(base, RAIZ_AMB, N.general, chunk_id=pid, visual_regions=regiones)
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, {**fragmentos(P1, N.partida), pid: con_region})


# =============================================================== bajos
def test_bajo_proposal_id_derivado_y_elementos_existentes():
    d = lote()
    d["revelaciones_propuestas"] = [_propuesta(d)]
    assert codigos(d) == set()
    d["revelaciones_propuestas"][0]["proposal_id"] = derive_id("rvp", V, "cualquiera")
    assert C.REVELACION_INDEBIDA in codigos(d)
    # Afirmación inexistente.
    d["revelaciones_propuestas"] = [_propuesta(d, elementos=[{"tipo": "afirmacion", "id": derive_id("clm", V, "no")}])]
    assert C.REFERENCIA_ROTA in codigos(d)
    # Un id de entidad no es una afirmación.
    with pytest.raises(ValidationError, match="afirmacion"):
        RevelacionPropuesta.model_validate(_propuesta(d, elementos=[{"tipo": "afirmacion",
                                                                       "id": d["entities"][0]["entity_id"]}]))


def test_bajo_destinatario_normalizado():
    from s9k_contrato.conocimiento import DestinatarioPropuesto as D
    e1, e2 = derive_id("ent", V, "uno"), derive_id("ent", V, "dos")
    res = lambda e, t: D.model_validate({"tipo": "personaje", "entity_id": e, "texto": t, "resolution": "resuelta"})
    assert res(e1, "Tomás").clave() == res(e1, "el joven").clave() != res(e2, "Tomás").clave()
    libre = lambda t: D.model_validate({"tipo": "personaje", "texto": t, "resolution": "no_resuelta"})
    assert libre("Un  Guardia").clave() == libre("un guardia").clave() != libre("un mercader").clave()


@pytest.mark.parametrize("start,original,ingesta", [
    ("2026-12-19", "hace 12 días", True),       # un número suelto que coincide no es la fecha
    ("2026-12-19", "el 19", True),
    ("2026-12-19", "19 de diciembre de 2026", False),
    ("2026-12-19", "19/12/2026", False),
    ("2026", "en 2026", False),
])
def test_bajo_tiempo_de_ingesta_no_se_satisface_con_un_numero_suelto(start, original, ingesta):
    d = lote()
    d["claims"][0]["valid_time"] = {"precision": "exacta", "start": start, "original_text": original}
    assert (C.TIEMPO_DE_INGESTA in codigos(d)) is ingesta


# =============================================================== Attribution.speaker_text
def test_speaker_text_solo_en_personaje_o_fuente():
    a = Attribution.model_validate({"kind": "personaje", "speaker_text": "un guardia", "verb_es": "dice"})
    assert a.speaker_text == "un guardia"
    Attribution.model_validate({"kind": "fuente", "speaker_text": "un cronista"})
    Attribution.model_validate({"kind": "personaje", "speaker_entity_id": derive_id("ent", V, "x"),
                                "speaker_text": "el guardia"})
    for kind in ("narrador", "documento", "rumor"):
        with pytest.raises(ValidationError, match="speaker_text"):
            Attribution.model_validate({"kind": kind, "speaker_text": "un guardia"})
    with pytest.raises(ValidationError):
        Attribution.model_validate({"kind": "personaje", "speaker_text": "   "})


def test_dos_alias_de_la_misma_entidad_son_propuestas_distintas():
    from s9k_contrato.comun import subclave_texto
    from s9k_contrato.validacion import proposal_id_de

    d = lote()
    eid = d["entities"][0]["entity_id"]
    ids = set()
    for elem in ({"tipo": "entidad", "id": eid},
                 {"tipo": "alias", "id": eid, "subclave": subclave_texto("El Cuervo")},
                 {"tipo": "alias", "id": eid, "subclave": subclave_texto("Akira")}):
        p = RevelacionPropuesta.model_validate(_propuesta(d, elementos=[elem]))
        ids.add(proposal_id_de(KnowledgeBatch.model_validate(d), p))
    assert len(ids) == 3
