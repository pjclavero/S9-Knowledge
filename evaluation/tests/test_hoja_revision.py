"""Recuento frente al mínimo de H1 y orden de la hoja de revisión humana (s9k_evaluacion.hoja_revision)."""
from __future__ import annotations

import copy
import csv

import pytest

from s9k_evaluacion.hoja_revision import escribir, recuento
from sintetico import gold_a


def test_fragmento_repetido_cuenta_una_vez_y_faltantes_por_ambito():
    a = gold_a()
    obra = copy.deepcopy(a)
    obra["vault_id"] = "boveda-por-obra"            # la variante «por obra» repite el mismo fragmento
    obra["documentos"][0]["pasaje"] = "chk:boveda-por-obra:otro"   # con otro identificador de fragmento
    solo = recuento([("a", a)], minimo=15)
    r = recuento([("a", a), ("obra", obra)], minimo=15)
    assert r["total"] == solo["total"] and r["fragmentos"] == solo["fragmentos"]
    assert r["duplicados_excluidos"][0]["anotacion_identica"] is True
    obra["documentos"][0]["entidades"].pop()
    assert recuento([("a", a), ("obra", obra)])["duplicados_excluidos"][0]["anotacion_identica"] is False
    amb = a["ambito"]
    assert r["faltan_por_ambito"][amb]["relaciones"] == 15 - solo["por_ambito"][amb]["relaciones"]


def test_hoja_ordenada_por_peso_y_fuera_del_repo(tmp_path):
    a = gold_a()
    escribir(tmp_path / "h", [("a", a)], {}, minimo=15)
    filas = list(csv.DictReader(open(tmp_path / "h" / "hoja.csv", encoding="utf-8")))
    bandas = [f["banda"][:2] for f in filas]
    assert bandas == sorted(bandas) and bandas[0] == "P0"
    p1 = [f for f in filas if f["banda"].startswith("P1")]
    assert [float(f["peso"]) for f in p1] == sorted((float(f["peso"]) for f in p1), reverse=True)
    assert all(f["decision"] == "" for f in filas)
    assert float(filas[-1]["minutos_acumulados"]) >= float(filas[0]["minutos_acumulados"]) > 0
    with pytest.raises(SystemExit, match="fuera del repositorio"):
        escribir(__import__("pathlib").Path(__file__).parent / "hoja-no-permitida", [("a", a)], {})


def test_duplicado_con_otra_anotacion_se_revisa_aparte(tmp_path):
    a = gold_a()
    obra = copy.deepcopy(a)
    obra["vault_id"] = "boveda-por-obra"
    obra["documentos"][0]["entidades"].pop()
    escribir(tmp_path / "h", [("a", a), ("obra", obra)], {}, minimo=15)
    filas = list(csv.DictReader(open(tmp_path / "h" / "hoja.csv", encoding="utf-8")))
    assert {f["boveda"] for f in filas if f["categoria"] == "exhaustividad"} == {a["vault_id"], "boveda-por-obra"}
    obra = copy.deepcopy(a)
    obra["vault_id"] = "boveda-por-obra"
    escribir(tmp_path / "i", [("a", a), ("obra", obra)], {}, minimo=15)
    filas = list(csv.DictReader(open(tmp_path / "i" / "hoja.csv", encoding="utf-8")))
    assert {f["boveda"] for f in filas} == {a["vault_id"]}
