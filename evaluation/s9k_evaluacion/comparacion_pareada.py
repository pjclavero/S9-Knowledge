"""Comparación pareada de dos configuraciones del motor (p. ej., er9 frente a er10) sobre los MISMOS fragmentos.

Regla fijada ANTES de ver resultados (2026-12-23; COMPARADOR.md, «Comparación pareada»):
1. Validez: los dos informes usan el mismo gold (mismos ficheros y referencia), los mismos fragmentos evaluados y el
   mismo n por categoría. Si no, «no comparable» y no se decide nada.
2. Métrica que decide: el recobrado de RELACIONES en E4 (publicado), pareado por hecho gold: b = hechos que solo
   encuentra B y c = los que solo encuentra A. Prueba exacta de McNemar (binomial bilateral, α = 0,05).
3. Salvaguardas, todas obligatorias para adoptar B:
   - ninguna condición absoluta CA-01..CA-06 pasa de conforme a otro estado;
   - la precisión de relaciones en E4 de B no baja más de 0,02 respecto de A;
   - la precisión de lo aceptado automáticamente de B no queda por debajo de 0,98 si la de A lo estaba;
   - en atributos, el recobrado E4 de B no baja de forma significativa (McNemar, α = 0,05).
4. Veredicto: «B mejor» si se cumplen las salvaguardas, b > c y p < 0,05; «B no peor» si se cumplen las
   salvaguardas y no hay diferencia significativa; «B peor» si c > b con p < 0,05 o falla una salvaguarda.
   Con n por debajo del mínimo de H1 (15) el veredicto es «no evaluable». Las demás categorías son informativas.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from .comparador import MINIMO_H1
from .informe_medicion import FALTANTES, _faltantes

VERSION = "1.0.0"
METRICA = ("relaciones", "E4")
ALFA = 0.05
MARGEN_PRECISION = 0.02
PRECISION_AUTO = 0.98


def mcnemar_exacta(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def tamano_muestra(d: float, discordancia: float, alfa: float = ALFA, potencia: float = 0.8) -> int:
    """Hechos gold necesarios para detectar una diferencia de recobrado `d` con McNemar (aproximación normal),
    dada la proporción esperada de hechos discordantes."""
    za, zb = 1.959964, {0.8: 0.841621, 0.9: 1.281552}[potencia]
    return math.ceil((za * math.sqrt(discordancia) + zb * math.sqrt(discordancia - d * d)) ** 2 / (d * d))


def _par(a: dict, b: dict, cat: str, etapa: str) -> dict:
    fa, fb = _faltantes(a["comparador"], etapa, cat), _faltantes(b["comparador"], etapa, cat)
    n = a["6_precision_recobrado_f1"][etapa][cat]["n"]
    solo_b, solo_a = len(fa - fb), len(fb - fa)
    return {"n": n, "solo_B": solo_b, "solo_A": solo_a, "p_mcnemar": round(mcnemar_exacta(solo_b, solo_a), 4),
            "recobrado_A": a["6_precision_recobrado_f1"][etapa][cat]["recobrado"],
            "recobrado_B": b["6_precision_recobrado_f1"][etapa][cat]["recobrado"],
            "precision_A": a["6_precision_recobrado_f1"][etapa][cat]["precision"],
            "precision_B": b["6_precision_recobrado_f1"][etapa][cat]["precision"]}


def comparar_informes(a: dict, b: dict) -> dict:
    motivos = []
    if a["gold"]["ficheros"] != b["gold"]["ficheros"] or a["referencia"] != b["referencia"]:
        motivos.append("gold distinto")
    frag = lambda r: sorted((x["gold"], x["inicio"], x["fin"]) for x in r["1_documentos_y_fragmentos"]["fragmentos_gold"]
                            if x["estado"] == "evaluado")   # noqa: E731
    if frag(a) != frag(b):
        motivos.append("fragmentos evaluados distintos")
    for cat in FALTANTES:
        if a["6_precision_recobrado_f1"]["E4"][cat]["n"] != b["6_precision_recobrado_f1"]["E4"][cat]["n"]:
            motivos.append(f"n distinto en {cat}")
    if motivos:
        return {"comparador_pareado": VERSION, "veredicto": "no comparable", "motivos": motivos}
    pares = {cat: _par(a, b, cat, "E4") for cat in FALTANTES}
    cat, _ = METRICA
    m = pares[cat]
    salvaguardas = {}
    ca_a, ca_b = a["11_umbrales_criterios"]["condiciones"], b["11_umbrales_criterios"]["condiciones"]
    salvaguardas["condiciones_absolutas"] = not [k for k in ca_a if k in {f"CA-0{i}" for i in range(1, 7)}
                                                 and ca_a[k]["estado"] == "conforme" and ca_b[k]["estado"] != "conforme"]
    pa, pb = m["precision_A"], m["precision_B"]
    salvaguardas["precision_relaciones"] = pa is None or (pb is not None and pb >= pa - MARGEN_PRECISION)
    aa = a["11_umbrales_criterios"]["E4"]["aceptado_automaticamente"]["precision"]
    ab = b["11_umbrales_criterios"]["E4"]["aceptado_automaticamente"]["precision"]
    salvaguardas["precision_autoaceptado"] = not (aa is not None and aa >= PRECISION_AUTO and (ab is None or ab < PRECISION_AUTO))
    at = pares["atributos"]
    salvaguardas["recobrado_atributos"] = not (at["solo_A"] > at["solo_B"] and at["p_mcnemar"] < ALFA)
    if m["n"] < MINIMO_H1:
        veredicto = "no evaluable"
    elif not all(salvaguardas.values()) or (m["solo_A"] > m["solo_B"] and m["p_mcnemar"] < ALFA):
        veredicto = "B peor"
    elif m["solo_B"] > m["solo_A"] and m["p_mcnemar"] < ALFA:
        veredicto = "B mejor"
    else:
        veredicto = "B no peor"
    return {"comparador_pareado": VERSION, "metrica": "recobrado de relaciones en E4, pareado por hecho (McNemar exacta)",
            "veredicto": veredicto, "metrica_decisiva": m, "salvaguardas": salvaguardas, "informativo": pares,
            "referencia": a["referencia"], "regla": __doc__.split("Regla fijada", 1)[1].strip()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_evaluacion.comparacion_pareada")
    ap.add_argument("--informe-a", type=Path, required=True, help="informe.json de la configuración de referencia")
    ap.add_argument("--informe-b", type=Path, required=True, help="informe.json de la configuración candidata")
    ap.add_argument("--salida", type=Path, default=None)
    a = ap.parse_args(argv)
    r = comparar_informes(*(json.loads(p.read_text(encoding="utf-8")) for p in (a.informe_a, a.informe_b)))
    texto = json.dumps(r, ensure_ascii=False, indent=1)
    if a.salida:
        a.salida.write_text(texto, encoding="utf-8")
    sys.stdout.write(f"veredicto: {r['veredicto']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
