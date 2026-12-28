"""CA-09 por documento (decisión del propietario 20-12-2026 §6): caracteres de texto fuente de
documentos procesados correctamente por hora, sobre el mismo conjunto para los dos motores."""
from __future__ import annotations

import pytest
from s9k_contrato.conocimiento import KnowledgeBatch

from s9k_evaluacion import comparar, indexar
from s9k_evaluacion.rendimiento import (Medida, ca09_documentos, comparar_ca09, completos_desde_lotes,
                                        conjunto_desde_textos, conocimiento_desde_informe, desde_lotes)
from sintetico import TEXTO_A, TEXTO_B, Lote, gold_a, lote_correcto, sha

A, B = Lote(), Lote(texto=TEXTO_B, nombre="doc-b.txt")
CONJ = conjunto_desde_textos({sha(TEXTO_A): TEXTO_A, sha(TEXTO_B): TEXTO_B})


def _lote(L, wall=1800, frio=60, outcome="completo"):
    d = L.datos(outcome=outcome)
    d["metrics"].update({"wall_seconds": wall, "usage_generation": {"calls": 1, "prompt_tokens": 1000,
                         "completion_tokens": 300, "inference_seconds": 600, "cold_load_seconds": frio}})
    return KnowledgeBatch.model_validate(d)


def _medir(lotes, chunks):
    (m,) = desde_lotes(lotes).values()
    return ca09_documentos(m, CONJ, completos_desde_lotes(lotes, chunks))


def test_conjunto_cuenta_caracteres_y_palabras():
    assert CONJ[sha(TEXTO_B)].caracteres == len(TEXTO_B) and CONJ[sha(TEXTO_B)].palabras == 10


def test_documentos_completos_cuentan_todos_sus_caracteres():
    r = _medir([_lote(A, frio=60), _lote(B, frio=0)], [A.chunk(), B.chunk()])
    assert r["documentos_correctos"] == 2
    assert r["caracteres_correctos_por_hora"] == pytest.approx((len(TEXTO_A) + len(TEXTO_B)) / 3540 * 3600)
    assert r["caracteres_correctos_por_hora_con_carga"] == pytest.approx((len(TEXTO_A) + len(TEXTO_B)) / 3600 * 3600)
    assert r["segundos_por_documento"] == 1800 and r["tokens_entrada"] == 2000 and r["carga_en_frio_s"] == 60


def test_documento_fallido_o_incompleto_cuenta_cero():
    r = _medir([_lote(A), _lote(B, outcome="fallido")], [A.chunk(), B.chunk()])
    assert r["documentos_correctos"] == 1 and r["documentos_incompletos_o_fallidos"] == [sha(TEXTO_B)]
    assert r["caracteres_correctos"] == len(TEXTO_A)
    # Un fragmento del documento A que ningún lote procesó: A tampoco cuenta.
    extra = A.chunk().model_copy(update={"chunk_id": A.chunk().chunk_id + "x"})
    r = _medir([_lote(A), _lote(B)], [A.chunk(), extra, B.chunk()])
    assert r["caracteres_correctos"] == len(TEXTO_B)


def test_conocimiento_correcto_y_aceptado():
    tx = {sha(TEXTO_A): TEXTO_A}
    bien = conocimiento_desde_informe(comparar([indexar(gold_a())], [lote_correcto().lote()], textos=tx, minimo=1))
    L = lote_correcto(); L.afirmacion("falso", "marta", "vive_en", "vive en", o="villaverde", cita="Villaverde")
    mal = conocimiento_desde_informe(comparar([indexar(gold_a())], [L.lote()], textos=tx, minimo=1))
    assert bien["correcto"] > 0 and bien["aceptado"] == bien["correcto"]
    assert mal["aceptado"] > mal["correcto"] and mal["correcto"] <= bien["correcto"]   # lo falso se acepta pero no es correcto


def test_ca09_decide_por_caracteres_correctos_y_exige_el_mismo_conjunto():
    nuevo = _medir([_lote(A), _lote(B)], [A.chunk(), B.chunk()])
    base = _medir([_lote(A, wall=3600), _lote(B, wall=3600)], [A.chunk(), B.chunk()])
    assert comparar_ca09(nuevo, base)["estado"] == "conforme"
    assert comparar_ca09(base, nuevo)["estado"] == "no conforme"
    assert comparar_ca09(nuevo, None)["estado"] == "no evaluable"
    assert comparar_ca09(nuevo, {**base, "conjunto": base["conjunto"][:1]})["estado"] == "no evaluable"
    # Más fragmentos por hora no salva a un motor que deja un documento a medias.
    roto = _medir([_lote(A, outcome="fallido"), _lote(B)], [A.chunk(), B.chunk()])
    roto_frag = {**roto, "fragmentos_por_hora": 10 ** 6}
    r = comparar_ca09(roto_frag, base)
    assert r["estado"] == "no conforme" and r["informativas"]["fragmentos_por_hora"]["no_peor"] is True
