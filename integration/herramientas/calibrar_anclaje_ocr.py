"""Calibra `verificar_anclaje_ocr.py`: sobre una copia de unos resultados B5 reales, altera la
ubicación visual de UNA evidencia o mención y exige que la verificación se ponga roja.

    python integration/herramientas/calibrar_anclaje_ocr.py <directorio de resultados B5 con OCR>

Control: la copia sin cambios debe dar 0. Mutaciones: región de la línea siguiente, caja a la mitad
de ancho, caja ampliada hacia arriba, caja ausente y mención en la línea siguiente.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

VERIFICADOR = Path(__file__).with_name("verificar_anclaje_ocr.py")


def _siguiente_region(src: Path, x: dict) -> None:
    chunks = [json.loads(l) for l in (src / "01_fragmentos.jsonl").read_text("utf-8").splitlines()]
    ids = [r["region_id"] for r in next(c for c in chunks if c["chunk_id"] == x["chunk_id"])["visual_regions"]]
    x["region_id"] = ids[(ids.index(x["region_id"]) + 1) % len(ids)]


def _ocr(src: Path, lote: dict, clave: str) -> dict:
    chunks = {c["chunk_id"]: c for c in (json.loads(l) for l in (src / "01_fragmentos.jsonl").read_text("utf-8").splitlines())}
    return next(x for x in lote[clave] if chunks[x["chunk_id"]]["source_kind"] == "ocr" and x.get("region_id"))


def main(src: Path) -> int:
    lote_f = sorted(src.glob("lote_fase*.json"))[0].name
    casos = {
        "control": None,
        "M1_otra_region": lambda l: _siguiente_region(src, _ocr(src, l, "evidences")),
        "M2_caja_menor": lambda l: _ocr(src, l, "evidences")["bbox"].update(w=_ocr(src, l, "evidences")["bbox"]["w"] / 2),
        "M3_caja_mayor": lambda l: (b := _ocr(src, l, "evidences")["bbox"]).update(y=max(0.0, b["y"] - 0.05), h=b["h"] + 0.05),
        "M4_sin_caja": lambda l: _ocr(src, l, "evidences").update(bbox=None),
        "M5_mencion_otra_region": lambda l: _siguiente_region(src, _ocr(src, l, "mentions")),
    }
    bien = True
    with tempfile.TemporaryDirectory() as td:
        for nombre, f in casos.items():
            d = Path(td) / nombre
            shutil.copytree(src, d)
            if f is not None:
                p = d / lote_f
                lote = json.loads(p.read_text("utf-8"))
                f(lote)
                p.write_text(json.dumps(lote), encoding="utf-8")
            rc = subprocess.run([sys.executable, str(VERIFICADOR), str(d)], capture_output=True).returncode
            esperado = 0 if f is None else 1
            bien &= rc == esperado
            print(f"{nombre}: rc={rc} {'OK' if rc == esperado else 'FALLA LA CALIBRACIÓN'}")
    return 0 if bien else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
