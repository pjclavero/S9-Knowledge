"""Calibración del umbral del reanclaje OCR (Equipo B). Sin modelos ni servicios.

Mide, sobre variantes de OCR de los documentos del gold OCR (otras resoluciones,
otro motor, otro modo de segmentación), dos distribuciones:

- **Positivos**: cada cita y cada mención del gold se localiza con
  `reanclaje.localizar`, y su posición se compara con la **verdad** obtenida por
  otro método independiente: alineamiento global de la página de referencia
  completa con la página OCR (`difflib.SequenceMatcher` sobre el texto
  normalizado). Un anclaje es correcto si solapa la verdad (IoU ≥ 0,5).
- **Negativos**: la mejor similitud de cada patrón en páginas OCR donde no está
  (otras páginas del mismo libro y otros documentos). Es la similitud que un
  falso anclaje podría alcanzar.

El umbral se elige por longitud del patrón para que ningún negativo lo
alcance y se pierda el menor número de positivos. Uso:

    python -m s9k_evaluacion.calibracion_reanclaje --config calib.json --salida informe.json

`calib.json`: {"documentos": [{"gold": ruta, "variantes": {nombre: {"<página>": ruta, ...}},
"negativos": [ruta de texto OCR donde el documento no está, ...],
"negativos_mismo_documento": [las de esas rutas que son otras páginas del mismo documento]}]}. Todo fuera del repositorio (DT-08).
"""
from __future__ import annotations

import argparse
import difflib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import reanclaje as R

TRAMOS_LONGITUD = ((0, 12), (12, 24), (24, 10**9))


_ALINEACIONES: dict[tuple, tuple[list[int], list[int], dict[int, int]]] = {}


def _alineacion(ref: str, ref_pag: tuple[int, int], prod: str, prod_pag: tuple[int, int]):
    clave = (hash(ref), ref_pag, hash(prod), prod_pag)
    if clave not in _ALINEACIONES:
        rn, rpos = R.normalizar(ref, *ref_pag)
        pn, ppos = R.normalizar(prod, *prod_pag)
        sm = difflib.SequenceMatcher(None, rn, pn, autojunk=False)
        mapa: dict[int, int] = {}
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                mapa[blk.a + k] = blk.b + k
        _ALINEACIONES[clave] = (rpos, ppos, mapa)
    return _ALINEACIONES[clave]


def _verdad(ref: str, a: int, b: int, ref_pag: tuple[int, int], prod: str, prod_pag: tuple[int, int]) -> tuple[int, int] | None:
    rpos, ppos, mapa = _alineacion(ref, ref_pag, prod, prod_pag)
    idx = [i for i, p in enumerate(rpos) if a <= p < b]
    dentro = [mapa[i] for i in idx if i in mapa]
    if not idx or len(dentro) < 0.5 * len(idx):
        return None
    return ppos[min(dentro)], ppos[max(dentro)] + 1


def _iou(x: tuple[int, int], y: tuple[int, int]) -> float:
    inter = max(0, min(x[1], y[1]) - max(x[0], y[0]))
    union = max(x[1], y[1]) - min(x[0], y[0])
    return inter / union if union else 0.0


def _tramo(n: int) -> str:
    for lo, hi in TRAMOS_LONGITUD:
        if lo <= n < hi:
            return f"{lo}-{hi if hi < 10**9 else 'inf'}"
    return "?"


def _patrones(doc: dict) -> list[tuple[str, int, int, int | None, bool]]:
    """(tipo, inicio, fin, página, es_rotulo) de todo lo anclable del documento."""
    ocr = doc["ocr"]
    def rot(pos: int) -> bool:
        bq = R._bloque(ocr, pos)
        return bq is not None and bq.get("clase") == "rotulos"
    out = []
    for e in doc["entidades"]:
        for m in e.get("menciones") or []:
            out.append(("mencion", m["inicio"], m["fin"], m.get("pagina"), rot(m["inicio"])))
    for col in ("entidades", "relaciones", "atributos", "eventos", "cronologia", "negativos"):
        for x in doc.get(col) or []:
            ev = x.get("evidencia") or {}
            if ev.get("cita") is not None and ev.get("inicio") is not None:
                out.append(("cita", ev["inicio"], ev["fin"], ev.get("pagina"), rot(ev["inicio"])))
    return out


def calibrar(config: dict[str, Any]) -> dict[str, Any]:
    from .documentos import desde_paginas

    cache: dict[str, str] = {}
    def neg(paths: list[str]) -> list[str]:
        for p in paths:
            if p not in cache:
                cache[p] = R.normalizar(Path(p).read_text(encoding="utf-8"))[0]
        return [cache[p] for p in paths]
    positivos: list[dict] = []
    negativos: list[dict] = []
    for d in config["documentos"]:
        gold = json.loads(Path(d["gold"]).read_text(encoding="utf-8"))
        doc = gold["documentos"][0]
        ocr = doc["ocr"]
        ref = ocr["transcripcion"]["texto"]
        refpag = {p["pagina"]: (p["inicio"], p["fin"]) for p in ocr["transcripcion"]["paginas"]}
        pats = _patrones(doc)
        neg_norm = neg(d.get("negativos", config.get("negativos", [])))
        for nombre, paginas in d["variantes"].items():
            pags = sorted((int(k), Path(v).read_text(encoding="utf-8")) for k, v in paginas.items())
            t = desde_paginas(pags, doc["sha256"])
            tramos = list(t.paginas)
            prodpag = {p: (a, b) for a, b, p in tramos}
            for tipo, a, b, pag, rot in pats:
                pagina = pag or R._pagina_ref(ocr, a)
                bq = R._bloque(ocr, a)
                lim = (bq["inicio"], bq["fin"]) if bq else None
                anc = R.localizar(ref, a, b, t.texto, tramos, pagina, contexto_inicial=0 if rot else R.CONTEXTO,
                                  usar_contexto=not rot, limites=lim) if tipo == "mencion" else \
                    R.localizar(ref, a, b, t.texto, tramos, pagina, usar_contexto=not rot, limites=lim)
                verdad = _verdad(ref, a, b, refpag.get(pagina, (0, len(ref))), t.texto, prodpag.get(pagina, (0, len(t.texto))))
                pn, _ = R.normalizar(ref, a, b)
                correcto = None
                if anc.estado == "anclado" and verdad is not None:
                    correcto = _iou((anc.inicio, anc.fin), verdad) >= 0.5
                positivos.append({"documento": doc["documento"], "variante": nombre, "tipo": tipo, "rotulo": rot,
                                  "patron": ref[a:b], "anclado_en": t.texto[anc.inicio:anc.fin] if anc.inicio is not None else None,
                                  "verdad_texto": t.texto[verdad[0]:verdad[1]] if verdad else None,
                                  "longitud": len(pn), "estado": anc.estado, "similitud": anc.similitud,
                                  "contexto": anc.contexto, "verdad": verdad is not None, "correcto": correcto})
        # negativos: el patrón en páginas OCR donde no está (las de este documento fuera de su página y otros textos)
        # El patrón negativo es el que `localizar` busca de verdad: la cita, o la mención con su
        # contexto (salvo rótulos), ceñido a su bloque.
        for tipo, a, b, pag, rot in pats:
            bq = R._bloque(ocr, a)
            l0, l1 = (bq["inicio"], bq["fin"]) if bq else (0, len(ref))
            pn, _ = R.normalizar(ref, a, b)
            if not pn:
                continue
            if not rot and len(pn) < R.UMBRALES[0][0]:
                pn, _ = R.normalizar(ref, max(l0, a - R.CONTEXTO), min(l1, b + R.CONTEXTO))
            mejor, donde = 0.0, None
            for k, nn in enumerate(neg_norm):
                h = R.buscar(pn, nn)
                if h is not None and pn not in nn and h.similitud > mejor:
                    mejor, donde = h.similitud, (k, nn[h.inicio:h.fin])
            fuentes = d.get("negativos", config.get("negativos", []))
            mismo = donde is not None and fuentes[donde[0]] in set(d.get("negativos_mismo_documento", []))
            negativos.append({"documento": doc["documento"], "tipo": tipo, "rotulo": rot, "longitud": len(pn),
                              "similitud": mejor, "patron": pn, "negativo": donde[1] if donde else None,
                              "fuente_negativa": fuentes[donde[0]] if donde else None, "mismo_documento": mismo})
    return resumir(positivos, negativos)


def resumir(positivos: list[dict], negativos: list[dict]) -> dict[str, Any]:
    por = defaultdict(lambda: defaultdict(int))
    for p in positivos:
        k = (p["documento"], p["variante"])
        por[k]["total"] += 1
        por[k][p["estado"]] += 1
        if p["correcto"] is True:
            por[k]["anclado_correcto"] += 1
        elif p["correcto"] is False:
            por[k]["anclado_incorrecto"] += 1
        elif p["estado"] == "anclado":
            por[k]["anclado_sin_verdad"] += 1
    tramo_neg = defaultdict(list)
    tramo_neg_otro = defaultdict(list)
    for n in negativos:
        tramo_neg[_tramo(n["longitud"])].append(n["similitud"])
        if not n["mismo_documento"]:
            tramo_neg_otro[_tramo(n["longitud"])].append(n["similitud"])
    tramo_pos = defaultdict(list)
    for p in positivos:
        if p["correcto"] and p["similitud"] is not None and p["contexto"] == 0:
            tramo_pos[_tramo(p["longitud"])].append(p["similitud"])
    def q(xs: list[float]) -> dict:
        xs = sorted(xs)
        if not xs:
            return {"n": 0}
        return {"n": len(xs), "min": round(xs[0], 3), "p05": round(xs[int(0.05 * (len(xs) - 1))], 3),
                "mediana": round(xs[len(xs) // 2], 3), "max": round(xs[-1], 3)}
    falsos = sum(1 for p in positivos if p["correcto"] is False)
    superan = [n for n in negativos if n["similitud"] >= R.umbral_para(n["longitud"])]
    incorrectos = [p for p in positivos if p["correcto"] is False]
    return {"detalle_privado": {"negativos_que_superan": superan, "anclajes_incorrectos": incorrectos},
            "version_reanclaje": R.VERSION_REANCLAJE, "umbrales": R.UMBRALES, "margen": R.MARGEN_AMBIGUEDAD,
            "por_documento_y_variante": {f"{d} | {v}": dict(c) for (d, v), c in sorted(por.items())},
            "anclajes_incorrectos": falsos,
            "positivos_correctos_sin_contexto_por_longitud": {k: q(v) for k, v in sorted(tramo_pos.items())},
            "negativos_mejor_similitud_por_longitud": {k: q(v) for k, v in sorted(tramo_neg.items())},
            "negativos_de_otros_documentos_por_longitud": {k: q(v) for k, v in sorted(tramo_neg_otro.items())},
            "negativos_que_superan_de_otros_documentos": sum(1 for n in superan if not n["mismo_documento"]),
            "negativos_que_superan_su_umbral": len(superan)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", required=True)
    ap.add_argument("--salida", required=True)
    a = ap.parse_args(argv)
    inf = calibrar(json.loads(Path(a.config).read_text(encoding="utf-8")))
    Path(a.salida).write_text(json.dumps(inf, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in inf.items() if k not in ("por_documento_y_variante", "detalle_privado")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
