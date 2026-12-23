"""Importación de las decisiones humanas de la hoja de revisión a una versión nueva del gold."""
from __future__ import annotations

import copy
import json

import pytest

from s9k_evaluacion.gold import revisado_por_humano
from s9k_evaluacion.hoja_revision import todos_los_casos
from s9k_evaluacion.importar_hoja import importar, main
from sintetico import gold_a


def _hoja(golds):
    return [dict(c, decision="", correccion="", nota="") for c in todos_los_casos(golds, 15)[0]]


def test_hoja_a_medias_correccion_legible_ilegible_y_rechazo():
    g = gold_a()
    original = copy.deepcopy(g)
    filas = _hoja([("a", g)])
    ent = next(f for f in filas if f["categoria"] == "entidad")
    rel = next(f for f in filas if f["categoria"] == "relacion")
    mala = [f for f in filas if f["categoria"] == "entidad"][1]
    ent.update(decision="C", correccion="tipo=organización")
    rel.update(decision="R")
    mala.update(decision="C", correccion="creo que es otra cosa")
    filas[0].update(decision="a")                                   # exhaustividad aceptada
    nuevos, inf = importar([("a", g)], filas, "propietario", "2026-12-23")
    n = dict(nuevos)["a"]
    assert g == original                                            # la versión anterior no se toca
    assert n["version_gold"].endswith("+revision-humana-2026-12-23")
    assert any(e["tipo"] == "organización" for d in n["documentos"] for e in d["entidades"])
    assert sum(len(d["relaciones"]) for d in n["documentos"]) == sum(len(d["relaciones"]) for d in g["documentos"]) - 1
    assert [s["id"] for s in inf["senaladas"]] == [mala["id"]] and "ilegible" in inf["senaladas"][0]["motivo"]
    assert inf["aplicadas"] == 3 and inf["sin_decision"] == len(filas) - 4
    assert not revisado_por_humano(n) and inf["por_gold"][g["vault_id"]]["faltan"] > 0
    assert inf["cifras_con_referencia_validada"] == {}


def test_hoja_completa_valida_tambien_el_duplicado_y_rechaza_otra_hoja():
    g = gold_a()
    obra = copy.deepcopy(g)
    obra["vault_id"] = "z-por-obra"
    golds = [("a", g), ("z", obra)]
    filas = _hoja(golds)
    for f in filas:
        if f["banda"] <= 2:
            f["decision"] = "A"
    falta_una = copy.deepcopy(filas)
    next(f for f in falta_una if f["banda"] in (1, 2))["decision"] = ""     # sin señalados, pero falta un obligatorio
    nuevos, inf = importar(golds, falta_una, "propietario", "2026-12-23")
    assert not inf["senaladas"] and not any(revisado_por_humano(x) for _, x in nuevos)
    nuevos, inf = importar(golds, filas, "propietario", "2026-12-23")
    assert all(revisado_por_humano(x) for _, x in nuevos) and not inf["senaladas"]
    assert inf["cifras_con_referencia_validada"][g["ambito"]]["relaciones"] > 0
    otra = copy.deepcopy(filas)
    otra[1]["propuesta"] += " (de otra versión)"
    _, inf = importar(golds, otra, "propietario", "2026-12-23")
    assert any("no corresponde" in s["motivo"] for s in inf["senaladas"])


def test_salida_nueva_y_fuera_del_repo(tmp_path):
    (tmp_path / "g").mkdir()
    (tmp_path / "g" / "a.gold.json").write_text(json.dumps(gold_a()), encoding="utf-8")
    (tmp_path / "h.csv").write_text("id,decision\n", encoding="utf-8")
    base = ["--gold-dir", str(tmp_path / "g"), "--hoja", str(tmp_path / "h.csv"), "--revisor", "p", "--fecha", "f"]
    with pytest.raises(SystemExit, match="directorio nuevo"):
        main(base + ["--salida", str(tmp_path / "g")])
    assert main(base + ["--salida", str(tmp_path / "s")]) == 0
    assert json.loads((tmp_path / "s" / "a.gold.json").read_text(encoding="utf-8")) == gold_a()
