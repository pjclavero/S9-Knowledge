"""Orden del propietario 20-12-2026 §5: un gold sin revisión humana que lo confirme se usa como
referencia provisional y el informe no permite declarar H1 con él."""
from __future__ import annotations

import copy

from s9k_evaluacion import comparar, indexar
from sintetico import TEXTO_A, gold_a, lote_correcto, sha


def _con(*decisiones):
    g = copy.deepcopy(gold_a())
    g["procedencia"]["revisiones"] = [{"revisor": {"tipo": "humano", "id": "revisor"}, "fecha": "2026-12-20",
                                       "decision": d} for d in decisiones]
    return g


def _informe(g):
    return comparar([indexar(g)], [lote_correcto().lote()], textos={sha(TEXTO_A): TEXTO_A}, minimo=1)


def test_gold_sin_revision_humana_es_provisional_y_no_declara_h1():
    r = _informe(gold_a())
    (g,) = r["gold"].values()
    assert g["referencia"].startswith("provisional") and r["apto_para_declarar_h1"] is False


def test_solo_una_revision_que_confirma_sin_discrepancias_lo_valida():
    assert _informe(_con("confirmado"))["apto_para_declarar_h1"] is True
    assert _informe(_con("corregido"))["apto_para_declarar_h1"] is True
    assert _informe(_con("confirmado", "discrepancia_pendiente"))["apto_para_declarar_h1"] is False
    assert _informe(_con("rechazado"))["apto_para_declarar_h1"] is False
