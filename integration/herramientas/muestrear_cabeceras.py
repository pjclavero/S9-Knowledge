"""Muestreo de lo que el filtro de cabeceras y pies retira (orden del propietario, §7: comprobar que no
elimina información útil). Lee páginas con texto nativo (sin OCR), cuenta las líneas retiradas, las
agrupa por firma y señala las sospechosas: muchas palabras en minúscula (prosa) o sin cifras ni repetición.

    python integration/herramientas/muestrear_cabeceras.py <pdf> [--paginas N] [--semilla S]

Imprime cifras y las líneas retiradas: no lo versiones si el documento no es público.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path


def paginas_del_pdf(pdf: Path) -> int:
    info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, check=True).stdout
    return int(re.search(r"Pages:\s+(\d+)", info).group(1))


def sospechosa(texto: str) -> bool:
    palabras = re.findall(r"[^\W\d_]+", texto)
    minus = [p for p in palabras if p.islower()]
    return len(minus) >= 6


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--paginas", type=int, default=30)
    ap.add_argument("--semilla", type=int, default=20)
    a = ap.parse_args()
    from s9k_integracion.documentos import leer_pdf

    total = paginas_del_pdf(a.pdf)
    muestra = sorted(random.Random(a.semilla).sample(range(1, total + 1), min(a.paginas, total)))
    doc = leer_pdf(a.pdf, nombre=a.pdf.name, ocr=None)      # documento entero: la repetición entre páginas cuenta
    por_pagina = {p: doc.informe_paginas.get(p, {}).get("cabeceras_pies_texto", []) for p in muestra}
    todas = [t for f in doc.informe_paginas.values() for t in f.get("cabeceras_pies_texto", [])]
    retiradas: Counter[str] = Counter(" ".join(re.sub(r"\d+", "#", t).split()) for t in todas)
    titulos = {p: doc.informe_paginas.get(p, {}).get("titulos", []) for p in muestra}
    out = {"documento": a.pdf.name, "paginas_totales": total, "muestra": muestra, "extractor": doc.extractor,
           "lineas_retiradas_documento": len(todas),
           "sospechosas_documento": [t for t in todas if sospechosa(t)], "titulos_muestra": titulos,
           "paginas_con_retiradas": sum(1 for v in por_pagina.values() if v),
           "lineas_retiradas_muestra": sum(len(v) for v in por_pagina.values()),
           "por_firma": retiradas.most_common(25), "sospechosas": [t for v in por_pagina.values() for t in v if sospechosa(t)],
           "por_pagina": por_pagina}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
