"""Informe completo (16 puntos) y comparación pareada con su regla fijada de antemano."""
from __future__ import annotations

import copy
import json

from s9k_evaluacion import comparacion_pareada as cp
from s9k_evaluacion.informe_completo import completar, wilson
from s9k_evaluacion.informe_medicion import medir
from sintetico import TEXTO_B, Lote, gold_a, lote_correcto


def _medir(tmp_path, L):
    r = tmp_path / "a.gold.json"
    r.write_text(json.dumps(gold_a(), ensure_ascii=False), encoding="utf-8")
    return medir([r], [L.lote()], [L.chunk()], [L.chunk()], {})


def test_dieciseis_puntos_intervalos_y_reanudacion(tmp_path):
    L = lote_correcto()
    lote = L.lote()
    previo = lote.model_copy(update={"claims": [lote.claims[0].model_copy(update={"claim_id": lote.claims[0].claim_id[:-4] + "0000"})]})
    r = completar(_medir(tmp_path, L), [lote], [previo], caracteres_h1=100000, rotulo="ENSAYO")
    assert all(p["presente"] for p in r["16_puntos"]) and len(r["16_puntos"]) == 16 and r["rotulo"] == "ENSAYO"
    rel = r["intervalos_95"]["E4"]["relaciones"]
    assert rel["n_gold"] == 5 and rel["ic95_recobrado"] == wilson(5, 5) and not rel["muestra_suficiente"]
    assert wilson(5, 5)[0] < 1 and wilson(0, 0) is None
    re = r["14_reanudacion"]
    assert re["seleccion_sin_procesar"] == 0
    otra = Lote(vault="boveda-sin-lote", texto=TEXTO_B, nombre="doc-b.txt").chunk()   # parada sin lote
    sin = medir([tmp_path / "a.gold.json"], [lote], [L.chunk()], [L.chunk(), otra], {})
    assert completar(sin, [lote])["14_reanudacion"]["seleccion_sin_procesar"] == 1
    assert re["fragmentos_rehechos"] == 1 and re["afirmaciones_duplicadas_entre_ejecuciones"] == [lote.claims[0].claim_id]
    assert {f["criterio"] for f in r["15_criterios_originales"]["umbrales"]} >= {"relaciones (E4)", "aceptado automáticamente (E3)"}


def test_comparacion_pareada_regla(tmp_path, monkeypatch):
    assert cp.mcnemar_exacta(0, 6) == 0.03125 and cp.mcnemar_exacta(3, 3) == 1.0
    assert cp.tamano_muestra(0.10, 0.20) == 155
    a = _medir(tmp_path, lote_correcto())
    b = _medir(tmp_path, lote_correcto(omitir=frozenset({"r_funda", "r_trabaja"})))
    assert cp.comparar_informes(a, b)["veredicto"] == "no evaluable"          # n = 5 < 15
    monkeypatch.setattr(cp, "MINIMO_H1", 1)
    r = cp.comparar_informes(a, b)
    assert (r["metrica_decisiva"]["solo_A"], r["metrica_decisiva"]["solo_B"], r["veredicto"]) == (2, 0, "B no peor")
    peor = copy.deepcopy(b)
    peor["6_precision_recobrado_f1"]["E4"]["relaciones"]["precision"] = 0.9   # baja más de 0,02: salvaguarda
    assert cp.comparar_informes(a, peor)["veredicto"] == "B peor"
    otro = copy.deepcopy(b)
    otro["1_documentos_y_fragmentos"]["fragmentos_gold"] = []
    assert cp.comparar_informes(a, otro)["veredicto"] == "no comparable"


def test_presupuesto_pareada_con_tiempos_reales(tmp_path):
    """El presupuesto de la pareja (er9 frente a er10) se recalcula con los tiempos medidos: relaciones que
    pide `tamano_muestra`, fragmentos con gold a la densidad medida y horas de las dos configuraciones."""
    base = _medir(tmp_path, lote_correcto())
    sin = completar(base, [lote_correcto().lote()])["16_estimacion_h1"]["presupuesto_pareada"]
    assert sin["estado"].startswith("no calculable") and sin["escenarios"] == []
    r = copy.deepcopy(base)
    r["12_tiempo_y_rendimiento"]["fuentes"] = [{"configuracion": "er9", "por_documento": [
        {"fragmentos_procesados": 1, "segundos_inferencia": 360, "llamadas_registradas": {"reproducidas": 0}}], "total": {"inferencia_s": 360, "pared_sin_espera_guarda_s": 720}}]
    p = completar(r, [lote_correcto().lote()])["16_estimacion_h1"]["presupuesto_pareada"]
    evaluados = p["fragmentos_con_gold_evaluados"]
    assert p["relaciones_gold_E4"] == 5 and "supuesto" in p
    e = next(x for x in p["escenarios"] if x["discordancia"] == 0.20)
    frag = -(-cp.tamano_muestra(0.10, 0.20) * evaluados // 5)
    assert e["relaciones_gold_necesarias"] == 155 and e["fragmentos_con_gold_necesarios"] == frag
    assert e["horas_inferencia_pareja"] == round(2 * 360 * frag / 3600, 2)        # dos configuraciones
    assert e["horas_pared_sin_guarda_pareja"] == round(2 * 720 * frag / 3600, 2)
    assert e["excede_presupuesto_autorizado"] and e["exceso_h"] == round(2 * 360 * frag / 3600 - 2.0, 2)
    assert e["faltan_fragmentos_con_gold"] == frag - p["fragmentos_con_gold_disponibles"]
