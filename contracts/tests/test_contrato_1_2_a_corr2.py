"""Segunda revisión del contrato 1.2.0 (parte de A): N1, N2 y N7.

Avisos separados de violaciones: `pendientes_del_escritor` señala lo que el lote no permite
comprobar sin invalidarlo. Nombres inventados.
"""
from __future__ import annotations

import pytest

from s9k_contrato import KnowledgeBatch
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id

from test_contrato_1_2_a import P1, RAIZ_AMB, V, _dos_fragmentos, _fragmento, cargar, codigos, lote
from test_contrato_1_2_a_corr import _lote_p1_con_contexto, pendientes


# =============================================================== N1
def test_n1a_previo_de_otro_lote_no_invalida_y_queda_pendiente():
    pid = derive_id("chk", V, "procesado-en-otro-lote")
    d, chs = _lote_p1_con_contexto(_fragmento(cargar("source_chunk_texto"), RAIZ_AMB, N.general, chunk_id=pid))
    del chs[pid]
    assert codigos(d, chs) == set()
    assert pendientes(d, chs) == [C.CONTEXTO_NO_COMPROBABLE]


def test_n1a_previo_sin_ambito_o_nivel_declarados_queda_pendiente():
    pid = derive_id("chk", V, "previo")
    sin_ambito = _fragmento(cargar("source_chunk_texto"), None, N.general, chunk_id=pid)
    d, chs = _lote_p1_con_contexto(sin_ambito)
    assert codigos(d, chs) == set() and pendientes(d, chs) == [C.CONTEXTO_NO_COMPROBABLE]
    sin_nivel = _fragmento(cargar("source_chunk_texto"), RAIZ_AMB, None, chunk_id=pid)
    d, chs = _lote_p1_con_contexto(sin_nivel)
    assert codigos(d, chs) == set() and pendientes(d, chs) == [C.CONTEXTO_NO_COMPROBABLE]


def test_n1b_cada_previo_se_compara_con_su_fragmento():
    """Lote mixto: un fragmento general y otro secreto cuyo previo es secreto."""
    d = lote()
    d["ambito"] = P1.model_dump(mode="json")
    base = cargar("source_chunk_texto")
    pid, sid = derive_id("chk", V, "previo-secreto"), derive_id("chk", V, "segundo")
    previo = _fragmento(base, P1, N.secreto, chunk_id=pid)
    general = _fragmento(base, P1, N.general)
    secreto = _fragmento(base, P1, N.secreto, chunk_id=sid, prior_context={"previous_chunk_ids": [pid]})
    d["chunk_ids_processed"].append(sid)
    d["metrics"].update(chunks_received=2, chunks_processed=2)
    chs = {general.chunk_id: general, secreto.chunk_id: secreto, pid: previo}
    assert codigos(d, chs) == set() and pendientes(d, chs) == []
    # El mismo previo secreto en el fragmento general sí amplía la visibilidad.
    general = _fragmento(base, P1, N.general, prior_context={"previous_chunk_ids": [pid]})
    chs[general.chunk_id] = general
    assert C.VISIBILIDAD_AMPLIADA in codigos(d, chs)


# =============================================================== N2
def _fusion_con_publicada(nivel_apoyo: N) -> tuple[dict, dict]:
    d, chs = _dos_fragmentos(N.general, nivel_apoyo)
    publicada = derive_id("ent", V, "ya-publicada")
    d["referenced_entity_ids"] = [*d.get("referenced_entity_ids", []), publicada]
    op = d["identity_operations"][0]
    op["entity_ids"] = [op["entity_ids"][0], publicada]
    return d, chs


def test_n2_fusion_general_con_entidad_publicada_es_valida_y_sin_pendientes():
    d, chs = _fusion_con_publicada(N.general)
    assert codigos(d, chs) == set()
    assert pendientes(d, chs) == []


def test_n2_fusion_restringida_con_entidad_publicada_no_invalida_pero_queda_pendiente():
    d, chs = _fusion_con_publicada(N.partida)
    assert C.EQUIVALENCIA_NO_COMPROBABLE not in codigos(d, chs)
    p = [x for x in pendientes(d, chs)]
    assert p == [C.EQUIVALENCIA_NO_COMPROBABLE]


# =============================================================== N7
@pytest.mark.parametrize("start,original,ingesta", [
    ("2026-12-19", "19 December 2026", False),
    ("2026-12-19", "19/12/26", False),
    ("2026-12-19", "19.12.2026", False),
    ("2026-12-19", "2026-12-19", False),
    ("2026-12-19", "le 19 décembre 2026", False),
    ("2026-12-19", "19/12/25", True),               # otro año
    ("2026-12-19", "hace 12 días", True),
    ("2026-12-19", "19 de noviembre de 2026", True),  # otro mes
])
def test_n7_fechas_literales_correctas(start, original, ingesta):
    d = lote()
    d["claims"][0]["valid_time"] = {"precision": "exacta", "start": start, "original_text": original}
    assert (C.TIEMPO_DE_INGESTA in codigos(d)) is ingesta


def test_n7_lote_1_1_0_con_campos_1_2_recibe_las_reglas_nuevas():
    d = lote()
    d["schema_version"] = "1.1.0"
    d["claims"][0]["valid_time"] = {"precision": "exacta", "start": "1643"}
    assert codigos(d) == set()                                   # 1.1.0 auténtico
    d["claims"][2]["vigencia"] = {"precision": "desconocida"}   # usa un campo 1.2.0
    assert C.TIEMPO_SIN_EXPRESION_ORIGINAL in codigos(d)
    d["claims"][2].pop("vigencia")
    d["ambito"] = RAIZ_AMB.model_dump(mode="json")
    assert C.TIEMPO_SIN_EXPRESION_ORIGINAL in codigos(d)
