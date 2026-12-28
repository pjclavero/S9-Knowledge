"""Comprueba, sobre los resultados de una comprobación B5, que las evidencias y menciones que
produjo el motor sobre fragmentos OCR son literales del texto OCR y se localizan en su página y
en la caja (bbox) de la línea leída, a través del `offset_map` del `SourceChunk`.

Ronda 5: compara además la ubicación visual que pone el MOTOR (`Evidence.region_id`/`bbox`,
`Mention.region_id`) con la que se deduce, de forma independiente, de los SourceChunk reales:
la región es la línea OCR donde empieza la cita y su página es la de la evidencia; la caja
contiene todas las líneas de la cita en esa página y no es mayor que la que las engloba
(tolerancia 1e-6). Recorre todas las fases (`lote_fase*.json`).

    python integration/herramientas/verificar_anclaje_ocr.py <directorio de resultados B5>

Solo imprime cifras (y un ejemplo de página y caja); no imprime texto del documento.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def localizar(chunk: dict, a: int, z: int) -> tuple[set[int], list[dict]]:
    """Páginas y cajas de región de los tramos del `offset_map` que cubren [a, z) del fragmento."""
    regiones = {r["region_id"]: r for r in chunk["visual_regions"]}
    paginas: set[int] = set()
    cajas: list[dict] = []
    for s in chunk["offset_map"]:
        if s["chunk_start"] < z and s["chunk_end"] > a:
            if s["page"]:
                paginas.add(s["page"])
            if s["region_id"]:
                cajas.append(regiones[s["region_id"]]["bbox"])
    return paginas, cajas


TOL = 1e-6


def _tramos(chunk: dict, a: int, z: int) -> list[dict]:
    regiones = {r["region_id"]: r for r in chunk["visual_regions"] if r.get("origin", "ocr") == "ocr"}
    vistos, out = set(), []
    for s in sorted(chunk["offset_map"], key=lambda s: s["chunk_start"]):
        if s["chunk_start"] < z and s["chunk_end"] > a and s.get("region_id") in regiones and s["region_id"] not in vistos:
            vistos.add(s["region_id"])
            out.append(regiones[s["region_id"]])
    return out


def _contiene(g: dict, c: dict) -> bool:
    return (g["x"] <= c["x"] + TOL and g["y"] <= c["y"] + TOL and c["x"] + c["w"] <= g["x"] + g["w"] + TOL
            and c["y"] + c["h"] <= g["y"] + g["h"] + TOL)


def ubicacion_esperada(chunk: dict, a: int, z: int) -> tuple[str | None, dict | None, list[dict]]:
    """(región de inicio, caja que engloba las líneas de la cita en su página, cajas de esas líneas)."""
    regs = _tramos(chunk, a, z)
    if not regs:
        return None, None, []
    pag = regs[0]["page"]
    cajas = [r["bbox"] for r in regs if r["page"] == pag and r.get("bbox")]
    if not cajas:
        return regs[0]["region_id"], None, []
    x0, y0 = min(c["x"] for c in cajas), min(c["y"] for c in cajas)
    x1, y1 = max(c["x"] + c["w"] for c in cajas), max(c["y"] + c["h"] for c in cajas)
    return regs[0]["region_id"], {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}, cajas


def comprobar_ubicacion(chunks: dict, evidencias: list[dict], menciones: list[dict]) -> dict:
    """Ubicación visual del motor frente a la deducida de los SourceChunk (independiente del motor)."""
    regiones = {r["region_id"]: r for c in chunks.values() for r in c["visual_regions"]}
    r = {"evidencias": 0, "region_id_correcta": 0, "region_en_la_pagina_de_la_evidencia": 0, "bbox_presente": 0,
         "bbox_contiene_todas_las_lineas": 0, "bbox_ajustada": 0, "menciones": 0, "mencion_region_id_correcta": 0,
         "fallos": []}
    for e in evidencias:
        c = chunks[e["chunk_id"]]
        a, z = e["char_start"] - c["char_start"], e["char_end"] - c["char_start"]
        rid, caja, lineas = ubicacion_esperada(c, a, z)
        if rid is None:
            continue
        r["evidencias"] += 1
        ok_r = e.get("region_id") == rid
        r["region_id_correcta"] += ok_r
        reg = regiones.get(e.get("region_id"))
        r["region_en_la_pagina_de_la_evidencia"] += bool(reg) and reg["page"] == e.get("page")
        b = e.get("bbox")
        r["bbox_presente"] += b is not None
        cont = b is not None and all(_contiene(b, l) for l in lineas)
        ajust = b is not None and caja is not None and _contiene(caja, b)
        r["bbox_contiene_todas_las_lineas"] += cont
        r["bbox_ajustada"] += ajust
        if not (ok_r and cont and ajust) and len(r["fallos"]) < 5:
            r["fallos"].append({"evidence_id": e.get("evidence_id"), "region_ok": ok_r, "bbox_contiene": cont,
                                "bbox_ajustada": ajust, "lineas": len(lineas)})
    for m in menciones:
        c = chunks[m["chunk_id"]]
        rid, _, _ = ubicacion_esperada(c, m["char_start"] - c["char_start"], m["char_end"] - c["char_start"])
        if rid is None:
            continue
        r["menciones"] += 1
        r["mencion_region_id_correcta"] += m.get("region_id") == rid
    return r


def _unir_lotes(directorio: Path) -> dict:
    lotes = [json.loads(f.read_text("utf-8")) for f in sorted(directorio.glob("lote_fase*.json"))]
    return {"evidences": [e for l in lotes for e in l["evidences"]], "mentions": [m for l in lotes for m in l["mentions"]],
            "issues": [i for l in lotes for i in l["issues"]], "outcome": [l["outcome"] for l in lotes]}


def main(directorio: Path) -> int:
    lote = _unir_lotes(directorio)
    chunks = {c["chunk_id"]: c for c in map(json.loads, (directorio / "01_fragmentos.jsonl").read_text("utf-8").splitlines())}
    ocr = {k for k, c in chunks.items() if c["source_kind"] == "ocr"}
    fallos = 0
    ev = [e for e in lote["evidences"] if e["chunk_id"] in ocr]
    literales = pagina_ok = con_caja = 0
    ejemplo = None
    for e in ev:
        c = chunks[e["chunk_id"]]
        a, z = e["char_start"] - c["char_start"], e["char_end"] - c["char_start"]
        if not (0 <= a < z <= len(c["text"]) and c["text"][a:z] == e["quote"]):
            fallos += 1
            continue
        literales += 1
        paginas, cajas = localizar(c, a, z)
        pagina_ok += e.get("page") in paginas
        con_caja += bool(cajas)
        if ejemplo is None and cajas:
            ejemplo = {"page": e.get("page"), "lineas": len(cajas), "primera_caja": cajas[0]}
    men = [m for m in lote["mentions"] if m["chunk_id"] in ocr]
    men_lit = sum(1 for m in men if chunks[m["chunk_id"]]["text"][m["char_start"] - chunks[m["chunk_id"]]["char_start"]:
                                                                    m["char_end"] - chunks[m["chunk_id"]]["char_start"]] == m["text"])
    men_caja = sum(1 for m in men if localizar(chunks[m["chunk_id"]], m["char_start"] - chunks[m["chunk_id"]]["char_start"],
                                               m["char_end"] - chunks[m["chunk_id"]]["char_start"])[1])
    resultado = {
        "fragmentos_ocr": len(ocr),
        "evidencias_en_fragmentos_ocr": len(ev), "literales": literales,
        "pagina_del_motor_coherente_con_offset_map": pagina_ok, "localizadas_en_caja_de_linea": con_caja,
        "menciones_en_fragmentos_ocr": len(men), "menciones_literales": men_lit, "menciones_localizadas_en_caja": men_caja,
        "menciones_con_region_id_del_motor": sum(1 for m in men if m.get("region_id")),
        "evidencias_con_region_del_motor": sum(1 for e in ev if e.get("region_id") or e.get("bbox")),
        "ejemplo": ejemplo,
        "ubicacion_del_motor": (ub := comprobar_ubicacion(chunks, ev, men)),
        "outcome": lote["outcome"], "incidencias": sorted({i["code"] for i in lote["issues"]}),
    }
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    ok = (fallos == 0 and ev and literales == pagina_ok == con_caja == len(ev) and men_lit == len(men)
          and ub["evidencias"] == ub["region_id_correcta"] == ub["bbox_contiene_todas_las_lineas"] == ub["bbox_ajustada"]
          == ub["region_en_la_pagina_de_la_evidencia"] and ub["menciones"] == ub["mencion_region_id_correcta"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
