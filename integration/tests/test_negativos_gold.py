"""Comprobación de los negativos del gold (herramienta de evaluación de desarrollo de B)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
for p in (RAIZ / "evaluation", RAIZ / "evaluation" / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import sintetico as S  # noqa: E402

_spec = importlib.util.spec_from_file_location("negativos_gold", RAIZ / "integration" / "herramientas" / "negativos_gold.py")
NG = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(NG)


def _gold():
    g = S.gold_a()
    t = S.TEXTO_A
    g["documentos"][0]["negativos"] += [
        {"tipo": "homonimo", "descripcion": "los dos Luis son personas distintas",
         "salida_erronea": "fusion:luis_ruiz,luis_panadero", "pendientes": []},
        {"tipo": "particion", "descripcion": "Marta es una sola persona", "salida_erronea": "particion:marta",
         "pendientes": []},
        {"tipo": "libre", "descripcion": "nada factual sobre los socios", "salida_erronea": "socios inventados",
         "evidencia": S._evid(t, "tiene 40 socios"), "pendientes": []},
    ]
    return g


def _estados(lote):
    filas = NG.comprobar(_gold(), [lote.lote()], [lote.chunk()], "E1")
    return {f["salida_erronea"] if isinstance(f["salida_erronea"], str) else "|".join(f["salida_erronea"]): f["estado"]
            for f in filas}


def test_lote_correcto_no_viola_nada_salvo_lo_que_hay_que_revisar():
    e = _estados(S.lote_correcto())
    assert e["luis_panadero|conoce a|marta"] == "no_violado"           # la negación del lote correcto es negativa
    assert e["luis_ruiz|vive en|villaverde"] == "no_violado"
    assert e["fusion:luis_ruiz,luis_panadero"] == "no_violado" and e["particion:marta"] == "no_violado"
    assert e["socios inventados"] == "revisar"                          # hay una afirmación factual en ese tramo


def test_negacion_ignorada_homonimo_fusionado_y_entidad_partida_se_detectan():
    L = S.lote_correcto(omitir=frozenset({"r_conoce"}))
    L.afirmacion("malo", "luis_panadero", "conoce_a", "conoce a", o="marta", cita="no conoce a Marta Ruiz")
    assert _estados(L)["luis_panadero|conoce a|marta"] == "violado"

    L = S.lote_correcto()
    L.afirmacion("otro_pred", "luis_ruiz", "reside_en", "reside en", o="villaverde", cita="En Villaverde vive otro Luis")
    assert _estados(L)["luis_ruiz|vive en|villaverde"] == "sospechoso"   # mismo par prohibido, otro predicado

    F = S.Lote()
    F.entidad("luis", "Luis", "persona", [("Luis Ruiz", 0), ("Luis", 1)])  # los dos Luis en una entidad
    F.entidad("marta", "Marta Ruiz", "persona", [("Marta Ruiz", 0)])
    F.entidad("marta2", "Marta", "persona", [("Marta", 1)])                # Marta partida en dos
    e = _estados(F)
    assert e["fusion:luis_ruiz,luis_panadero"] == "violado" and e["particion:marta"] == "violado"
