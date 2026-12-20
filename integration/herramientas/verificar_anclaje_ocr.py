"""Comprueba, sobre los resultados de una comprobación B5, que las evidencias y menciones que
produjo el motor sobre fragmentos OCR son literales del texto OCR y se localizan en su página y
en la caja (bbox) de la línea leída, a través del `offset_map` del `SourceChunk`.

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


def main(directorio: Path) -> int:
    lote = json.loads((directorio / "lote_fase1.json").read_text("utf-8"))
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
        "outcome": lote["outcome"], "incidencias": sorted({i["code"] for i in lote["issues"]}),
    }
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    ok = (fallos == 0 and ev and literales == pagina_ok == con_caja == len(ev) and men_lit == len(men))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
