"""Informe de medición completo: los 16 puntos pedidos por el propietario (versión aparte del informe congelado).

Usa SIN CAMBIOS `informe_medicion.medir` (congelado en b55305e5) y añade lo que le falta:
- intervalos de confianza de Wilson al 95 % y tamaño de muestra en cada precisión y recobrado;
- 14, reanudación real: respuestas reproducidas, fragmentos pendientes o fallidos y, con la ejecución anterior
  (`--reanudacion-de`), fragmentos rehechos y afirmaciones duplicadas por clave lógica entre las dos ejecuciones;
- 15, comparación con los criterios originales (CRITERIOS §1 y §3) y con las referencias históricas, que no son
  comparables (CRITERIOS §4.3);
- 16, estimación para H1 a partir del rendimiento medido (lo que cabe en las 2 h de inferencia de H1).
Cada cifra lleva su referencia (provisional o validada). Con `--rotulo ENSAYO` todo el informe se rotula como ensayo.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.publicacion import clave_logica_afirmacion

from .comparador import CATEGORIAS, ETAPAS, MINIMO_H1, PRECISION_AUTOACEPTADO, UMBRALES
from .informe_medicion import _fuera_del_repo, leer_chunks, leer_resultados, markdown, medir

VERSION = "1.1.0"
PRESUPUESTO_H1_H = 2.0   # PLAN_DE_PRUEBAS §6: una campaña de 2 h de inferencia como máximo
REFERENCIAS_HISTORICAS = {"entidades": {"otras_pruebas_f1": 0.846, "ultima_validacion_real_f1": 0.632},
                          "relaciones": {"otras_pruebas_f1": 0.163, "ultima_validacion_real_f1": 0.073}}
PUNTOS = [
    ("documentos y fragmentos", "1_documentos_y_fragmentos"), ("entidades", "2_5_categorias.entidades"),
    ("relaciones", "2_5_categorias.relaciones"), ("identidades", "2_5_categorias.identidades"),
    ("atributos, acontecimientos y cronología", "2_5_categorias.atributos|eventos|cronologia"),
    ("precisión, recobrado y F1", "6_precision_recobrado_f1"), ("información inventada", "7_informacion_inventada"),
    ("información correcta descartada", "8_informacion_correcta_descartada"),
    ("pérdidas por anclaje", "9_perdidas_por_anclaje"), ("castellano", "10_castellano"),
    ("tiempo", "12_tiempo_y_rendimiento"), ("tokens", "12_tiempo_y_rendimiento"),
    ("rendimiento por documento y por hora", "12_tiempo_y_rendimiento"), ("reanudación real", "14_reanudacion"),
    ("comparación con los criterios originales", "15_criterios_originales"), ("estimación para H1", "16_estimacion_h1"),
]


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if not n:
        return None
    p = k / n
    c = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    m = (p + z * z / (2 * n)) / (1 + z * z / n)
    return [round(max(0.0, m - c), 4), round(min(1.0, m + c), 4)]


def intervalos(r: dict) -> dict:
    out = {}
    for e, cats in r["6_precision_recobrado_f1"].items():
        for cat, c in cats.items():
            pred = c["correctas"] + c["fp"]
            out.setdefault(e, {})[cat] = {
                "precision": c["precision"], "ic95_precision": wilson(c["correctas"], pred), "predicciones": pred,
                "recobrado": c["recobrado"], "ic95_recobrado": wilson(c["encontradas_del_gold"], c["n"]), "n_gold": c["n"],
                "muestra_suficiente": c["n"] >= r["minimo_por_categoria"], "referencia": c["referencia"]}
    return out


def _claves(lotes: list[KnowledgeBatch]) -> dict[str, str]:
    out = {}
    for b in lotes:
        amb = b.ambito.ambito_id if b.ambito is not None else None
        for cl in b.claims:
            out[clave_logica_afirmacion(cl, amb)] = cl.claim_id
    return out


def reanudacion(r: dict, lotes: list[KnowledgeBatch], previos: list[KnowledgeBatch] | None) -> dict:
    fuentes = r["12_tiempo_y_rendimiento"]["fuentes"]
    d = {"llamadas_reproducidas": sum(x["llamadas_registradas"]["reproducidas"] for f in fuentes for x in f["por_documento"]),
         "lotes_parciales": sorted(b.batch_id for b in lotes if b.outcome.value != "completo" and b.chunk_ids_pending),
         "fragmentos_pendientes": sum(len(b.chunk_ids_pending) for b in lotes),
         "fragmentos_fallidos": sum(len(b.chunk_ids_failed) for b in lotes),
         # Una bóveda sin lote (parada antes de escribirlo) no declara pendientes: se ve contra la selección.
         "seleccion_sin_procesar": len(r["1_documentos_y_fragmentos"]["identificadores"]["seleccion_sin_procesar"]),
         "con_ejecucion_anterior": previos is not None}
    if previos is not None:
        antes = {c for b in previos for c in b.chunk_ids_processed}
        ahora = {c for b in lotes for c in b.chunk_ids_processed}
        ka, kb = _claves(previos), _claves(lotes)
        d.update({"fragmentos_hechos_antes": len(antes), "fragmentos_hechos_al_reanudar": len(ahora - antes),
                  "fragmentos_rehechos": len(ahora & antes), "fragmentos_perdidos_al_reanudar": len(antes - ahora),
                  "afirmaciones_duplicadas_entre_ejecuciones": sorted(
                      kb[k] for k in kb.keys() & ka.keys() if kb[k] != ka[k]),
                  "nota": "rehecho = procesado en las dos ejecuciones; duplicada = misma clave lógica con otro id (CA-05)"})
    return d


def criterios(r: dict, ic: dict) -> dict:
    filas = []
    for cat in CATEGORIAS:
        c = r["6_precision_recobrado_f1"]["E4"][cat]
        pm, rm = UMBRALES[cat]
        filas.append({"criterio": f"{cat} (E4)", "precision_minima": pm, "recobrado_minimo": rm,
                      "precision": c["precision"], "ic95_precision": ic["E4"][cat]["ic95_precision"],
                      "recobrado": c["recobrado"], "ic95_recobrado": ic["E4"][cat]["ic95_recobrado"], "n": c["n"],
                      "estado": c["estado"], "referencia": c["referencia"],
                      "historico_no_comparable": REFERENCIAS_HISTORICAS.get(cat)})
    auto = r["11_umbrales_criterios"]["E4"]["aceptado_automaticamente"]
    filas.append({"criterio": "aceptado automáticamente (E3)", "precision_minima": PRECISION_AUTOACEPTADO,
                  "precision": auto["precision"], "n": auto["n"], "estado": auto["estado"],
                  "cobertura_final": auto["cobertura_final"], "referencia": auto["referencia"]})
    return {"umbrales": filas, "condiciones": r["11_umbrales_criterios"]["condiciones"],
            "fuente": "docs/CRITERIOS_DE_ACEPTACION.md §1 y §3, sin cambios; históricos de §4.3 solo como contexto"}


def estimacion_h1(r: dict, caracteres_h1: int | None, caracteres_medidos: int | None) -> dict:
    out = []
    for f in r["12_tiempo_y_rendimiento"]["fuentes"]:
        frag = sum(d["fragmentos_procesados"] for d in f["por_documento"])
        inf = f["total"]["inferencia_s"]
        sin_guarda = f["total"]["pared_sin_espera_guarda_s"]
        tasas = [d["fragmentos_procesados"] / d["segundos_inferencia"] for d in f["por_documento"]
                 if d.get("segundos_inferencia") and d["fragmentos_procesados"]]
        e = {"configuracion": f["configuracion"], "fragmentos_medidos": frag, "inferencia_s": inf,
             "s_por_fragmento_inferencia": None if not (inf and frag) else round(inf / frag, 2),
             "fragmentos_en_2h_inferencia": None if not (inf and frag) else int(PRESUPUESTO_H1_H * 3600 * frag / inf),
             "fragmentos_en_2h_pared_sin_guarda": None if not (sin_guarda and frag) else int(PRESUPUESTO_H1_H * 3600 * frag / sin_guarda),
             "rango_por_documento_fragmentos_en_2h": None if not tasas else
             [int(PRESUPUESTO_H1_H * 3600 * min(tasas)), int(PRESUPUESTO_H1_H * 3600 * max(tasas))]}
        e["caracteres_medidos"] = caracteres_medidos
        if caracteres_h1:
            e["horas_inferencia_para_caracteres_h1"] = None if not (inf and caracteres_medidos) else \
                round(caracteres_h1 * inf / caracteres_medidos / 3600, 2)
        out.append(e)
    return {"estimaciones": out, "presupuesto_h1_h": PRESUPUESTO_H1_H,
            "nota": "extrapolación lineal del rendimiento medido; la carga en frío se mide aparte (PLAN §6)"}


def presupuesto_pareada(r: dict, d: float = 0.10, discordancias: tuple[float, ...] = (0.10, 0.20, 0.30),
                        configuraciones: int = 2) -> dict:
    """Presupuesto de la comparación pareada (p. ej. er9 frente a er10) recalculado con los tiempos REALES
    medidos: relaciones gold que pide `tamano_muestra`, fragmentos con gold que hacen falta a la densidad
    medida de relaciones por fragmento y horas por configuración. Si solo se midió una configuración, la otra
    se supone igual de rápida (se declara). Lo que exceda `PRESUPUESTO_H1_H` lo decide el propietario."""
    from .comparacion_pareada import tamano_muestra
    cobert = r["1_documentos_y_fragmentos"]["fragmentos_gold"]
    evaluados = sum(1 for x in cobert if x["estado"] == "evaluado")
    n_rel = r["6_precision_recobrado_f1"]["E4"]["relaciones"]["n"]
    medidas = []
    for f in r["12_tiempo_y_rendimiento"]["fuentes"]:
        frag = sum(x["fragmentos_procesados"] for x in f["por_documento"])
        inf, pared = f["total"]["inferencia_s"], f["total"]["pared_sin_espera_guarda_s"]
        if frag and inf:
            medidas.append({"configuracion": f["configuracion"], "s_por_fragmento_inferencia": inf / frag,
                            "s_por_fragmento_pared_sin_guarda": (pared / frag) if pared else None})
    out = {"d": d, "presupuesto_autorizado_h": PRESUPUESTO_H1_H, "fragmentos_con_gold_evaluados": evaluados,
           "fragmentos_con_gold_disponibles": len(cobert), "relaciones_gold_E4": n_rel,
           "relaciones_por_fragmento": round(n_rel / evaluados, 3) if evaluados else None,
           "configuraciones_medidas": [m["configuracion"] for m in medidas], "escenarios": []}
    if not (medidas and evaluados and n_rel):
        out["estado"] = "no calculable: faltan tiempos reales o relaciones gold medidas"
        return out
    if len(medidas) < configuraciones:
        out["supuesto"] = "las configuraciones no medidas se suponen tan rápidas como la medida más lenta"
    lenta = max(medidas, key=lambda m: m["s_por_fragmento_inferencia"])
    tiempos = medidas + [lenta] * max(0, configuraciones - len(medidas))
    for disc in discordancias:
        n = tamano_muestra(d, disc)
        frag = math.ceil(n * evaluados / n_rel)
        h_inf = sum(t["s_por_fragmento_inferencia"] for t in tiempos[:configuraciones]) * frag / 3600
        paredes = [t["s_por_fragmento_pared_sin_guarda"] for t in tiempos[:configuraciones]]
        h_pared = None if None in paredes else sum(paredes) * frag / 3600
        out["escenarios"].append({
            "discordancia": disc, "relaciones_gold_necesarias": n, "fragmentos_con_gold_necesarios": frag,
            "faltan_fragmentos_con_gold": max(0, frag - len(cobert)),
            "horas_inferencia_pareja": round(h_inf, 2),
            "horas_pared_sin_guarda_pareja": None if h_pared is None else round(h_pared, 2),
            "excede_presupuesto_autorizado": h_inf > PRESUPUESTO_H1_H,
            "exceso_h": round(max(0.0, h_inf - PRESUPUESTO_H1_H), 2)})
    out["estado"] = "calculado con tiempos reales del informe"
    return out


def completar(r: dict, lotes: list[KnowledgeBatch], previos: list[KnowledgeBatch] | None = None,
              caracteres_h1: int | None = None, rotulo: str | None = None, caracteres_medidos: int | None = None) -> dict:
    r = dict(r)
    r["informe_completo"] = VERSION
    if rotulo:
        r["rotulo"] = rotulo
    r["intervalos_95"] = intervalos(r)
    r["14_reanudacion"] = reanudacion(r, lotes, previos)
    r["15_criterios_originales"] = criterios(r, r["intervalos_95"])
    r["16_estimacion_h1"] = estimacion_h1(r, caracteres_h1, caracteres_medidos)
    r["16_estimacion_h1"]["presupuesto_pareada"] = presupuesto_pareada(r)
    # Comparador 1.2.0: las dos cifras del código de calificador (decide la de equivalencia) y la
    # visibilidad, aparte del F1 de conocimiento.
    comp = r.get("comparador", {})
    if "calificador_codigo" in comp:
        cc = comp["calificador_codigo"]
        r["calificador_codigo"] = {"decide": cc["decide"], "consultas_al_juez": cc["consultas_al_juez"], **{
            fig: {cat: {k: cc[fig]["E4"][cat].get("conjunto", {}).get(k) for k in ("tp", "fp", "fn", "precision", "recobrado")}
                  for cat in ("relaciones", "atributos")} for fig in ("literal", "con_equivalencia")}}
    if "visibilidad" in comp:
        r["visibilidad"] = comp["visibilidad"]["E4"]

    def presente(ruta):
        base, _, sub = ruta.partition(".")
        return base in r and (not sub or all(s in r[base] for s in sub.split("|")))
    r["16_puntos"] = [{"punto": n, "clave": k, "presente": presente(k)} for n, k in PUNTOS]
    return r


def markdown_completo(r: dict) -> str:
    L = ([f"> **{r['rotulo']}**: cifras de ensayo, no de una medición.", ""] if r.get("rotulo") else [])
    L += [markdown(r), "", "## Intervalos de confianza (Wilson, 95 %)", "",
          "| Etapa | Categoría | P | IC P | R | IC R | n | Referencia |", "|---|---|---:|---|---:|---|---:|---|"]
    for e in ("E1", "E4"):
        for cat, c in r["intervalos_95"][e].items():
            L.append(f"| {e} | {cat} | {c['precision']} | {c['ic95_precision']} | {c['recobrado']} | "
                     f"{c['ic95_recobrado']} | {c['n_gold']} | {c['referencia']} |")
    L += ["", "## 14. Reanudación real", "", json.dumps(r["14_reanudacion"], ensure_ascii=False), "",
          "## 15. Comparación con los criterios originales", ""]
    L += [f"- {f['criterio']}: P {f['precision']} (mín. {f['precision_minima']}), R {f.get('recobrado')} "
          f"(mín. {f.get('recobrado_minimo')}), n {f['n']}, {f['estado']}, {f['referencia']}"
          + (f"; histórico no comparable {f['historico_no_comparable']}" if f.get("historico_no_comparable") else "")
          for f in r["15_criterios_originales"]["umbrales"]]
    if "visibilidad" in r:
        v = r["visibilidad"]
        L += ["", "## Visibilidad (aparte del F1)", "",
              f"> **Más abierta que el gold: {v['ALERTA_mas_abierta_que_el_gold']['n']}** de {v['n']} ({v['estado']})", "",
              f"- correcta {v['correcta']}, omitida {v['omitida']} (con gold restringido {v['omitida_con_gold_restringido']}), "
              f"más cerrada {v['mas_cerrada_que_el_gold']}, incomparable {v['incomparable']}"]
    if "calificador_codigo" in r:
        L += ["", "## Código de calificador (E4): literal y con equivalencia (decide la segunda)", "",
              json.dumps(r["calificador_codigo"], ensure_ascii=False)]
    L += ["", "## 16. Estimación para H1", "", json.dumps(r["16_estimacion_h1"], ensure_ascii=False), "",
          "## Los 16 puntos", ""] + [f"- {'✔' if p['presente'] else '✘'} {p['punto']} ({p['clave']})" for p in r["16_puntos"]]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_evaluacion.informe_completo")
    ap.add_argument("--gold-dir", type=Path, required=True)
    ap.add_argument("--resultados", type=Path, nargs="*", default=[])
    ap.add_argument("--fragmentos", type=Path, nargs="*", default=[])
    ap.add_argument("--configuracion", default=None)
    ap.add_argument("--reanudacion-de", type=Path, default=None, help="salida de la ejecución anterior (parada)")
    ap.add_argument("--caracteres-h1", type=int, default=None)
    ap.add_argument("--rotulo", default=None, help="p. ej. ENSAYO: rotula todo el informe")
    ap.add_argument("--minimo", type=int, default=MINIMO_H1)
    ap.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args(argv)
    _fuera_del_repo(a.salida)
    lotes, chunks, fuentes = leer_resultados(a.resultados, [], a.configuracion)
    if not lotes:
        raise SystemExit("no hay lotes: indique --resultados")
    previos = leer_resultados([a.reanudacion_de], [], a.configuracion)[0] if a.reanudacion_de else None
    r = medir(sorted(a.gold_dir.glob("*.gold.json")), lotes, chunks, leer_chunks(a.fragmentos), {}, a.minimo, fuentes)
    todos = {c.chunk_id: c for c in [*leer_chunks(a.fragmentos), *chunks]}
    medidos = sum(todos[c].char_end - todos[c].char_start for b in lotes for c in b.chunk_ids_processed if c in todos)
    r = completar(r, lotes, previos, a.caracteres_h1, a.rotulo, medidos)
    a.salida.mkdir(parents=True, exist_ok=True)
    (a.salida / "informe.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (a.salida / "informe.md").write_text(markdown_completo(r), encoding="utf-8")
    faltan = [p["punto"] for p in r["16_puntos"] if not p["presente"]]
    sys.stdout.write(f"informe completo: {a.salida / 'informe.md'} ({r['referencia']}; puntos que faltan: {faltan})\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
