"""Medición del OCR con documentos reales (no forma parte de la suite).

Un documento por invocación (el RSS de los hijos es acumulado por proceso):

    python integration/herramientas/medir_ocr.py --documento RUTA [--procesos 2] [--idiomas spa]
        [--cer] [--sin-relectura | --relectura-paginas-max 3 --relectura-plazo-total-s 600] [--salida informe.json]

Carga pesada (Tesseract): se lanza con reserva del coordinador, p. ej.
`python -m s9k_integracion.recursos ejecutar --tipo ocr -- python integration/herramientas/medir_ocr.py …`.
Con relectura, el informe añade por página lo intentado (dpi, píxeles, segundos) y la lectura elegida.

Lee el documento con `leer_fuente` (clasificación por página + OCR), lo fragmenta
y valida los `SourceChunk`, y mide: tiempo total y por página OCR, RSS máximo
propio y de los hijos (Tesseract, pdftoppm), confianza media (ponderada por
palabras) y, con `--cer`, una tasa de error de caracteres aproximada en las
páginas de TEXTO NATIVO: se dibujan y se pasan por OCR igualmente y se comparan
con su texto nativo (referencia). Además del CER (sensible al orden de lectura
en páginas a varias columnas) se da el recall de palabras (independiente del
orden). Nada del documento se escribe en el informe salvo cifras.
"""
from __future__ import annotations

import argparse
import json
import re
import resource
import sys
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "integration"), str(RAIZ / "contracts")]

from s9k_contrato.ids import config_id, derive_id  # noqa: E402

from s9k_integracion.documentos import _abrir_pdf_ruta, _tamano_visible, join_wrapped_lines, leer_fuente  # noqa: E402
from s9k_integracion.fragmentacion import fragmentar  # noqa: E402
from s9k_integracion.ocr import ConfigOcr, MotorOcr, TopesRelectura, texto_de_lineas  # noqa: E402
from s9k_integracion.paginas_pdf import PAGINA_ENTERA  # noqa: E402


def normalizar(t: str) -> str:
    t = unicodedata.normalize("NFC", t)
    t = re.sub(r"(\w)[-\u00ad]\s+(\w)", r"\1\2", t)
    return " ".join(t.split())


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previa = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        actual = [i]
        for j, cb in enumerate(b, 1):
            actual.append(min(previa[j] + 1, actual[j - 1] + 1, previa[j - 1] + (ca != cb)))
        previa = actual
    return previa[-1]


def recall_palabras(ref: str, hip: str) -> float:
    r = Counter(w.lower() for w in re.findall(r"\w+", ref))
    h = Counter(w.lower() for w in re.findall(r"\w+", hip))
    total = sum(r.values())
    return round(sum(min(n, h[w]) for w, n in r.items()) / total, 4) if total else 0.0


def kib_a_mib(k: int) -> float:
    return round(k / 1024.0, 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--documento", required=True, type=Path)
    ap.add_argument("--etiqueta", default=None)
    ap.add_argument("--procesos", type=int, default=2)
    ap.add_argument("--idiomas", default="spa")
    ap.add_argument("--psm", type=int, default=3)
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--cer", action="store_true")
    ap.add_argument("--cer-max-paginas", type=int, default=6)
    ap.add_argument("--reanudacion", type=Path, default=None)
    ap.add_argument("--salida", type=Path, default=None)
    ap.add_argument("--sin-relectura", action="store_true")
    ap.add_argument("--relectura-dpi", type=int, default=400)
    ap.add_argument("--relectura-paginas-max", type=int, default=3)
    ap.add_argument("--relectura-plazo-total-s", type=float, default=600.0)
    a = ap.parse_args()
    topes = None if a.sin_relectura else TopesRelectura(dpi=a.relectura_dpi, paginas_max=a.relectura_paginas_max,
                                                        plazo_total_s=a.relectura_plazo_total_s)

    cfg = ConfigOcr(idiomas=tuple(a.idiomas.split("+")), psm=a.psm, dpi=a.dpi, procesos=a.procesos,
                    dir_reanudacion=a.reanudacion)
    motor = MotorOcr(cfg)
    t0 = time.monotonic()
    doc = leer_fuente(a.documento, nombre=a.documento.name, ocr=motor, relectura=topes)
    total_s = time.monotonic() - t0
    v = "medicion-ocr"
    chunks = fragmentar(doc, vault_id=v, vault_path=a.documento.name, source_hash="sha256:" + "0" * 64,
                        document_revision=1, run_id=derive_id("run", v, "m"), job_id=derive_id("job", v, "m"),
                        config_snapshot_id=config_id("medicion"), language="es", max_caracteres=2000)
    ocr_pags = {k: x for k, x in doc.informe_paginas.items() if x.get("segundos") is not None}
    palabras = sum(x.get("palabras") or 0 for x in ocr_pags.values())
    conf = (sum((x.get("confianza_media") or 0) * (x.get("palabras") or 0) for x in ocr_pags.values()) / palabras
            if palabras else None)
    tipos = Counter(x["tipo"] for x in doc.informe_paginas.values())
    informe = {
        "etiqueta": a.etiqueta or a.documento.name,
        "fecha": datetime.now(timezone.utc).isoformat(),
        "motor": doc.ocr or motor.descripcion, "procesos": a.procesos,
        "paginas": doc.paginas, "tipos_de_pagina": dict(tipos),
        "paginas_ocr": len(ocr_pags), "paginas_ocr_fallidas": doc.paginas_ocr_fallidas,
        "paginas_sin_texto": doc.paginas_sin_texto,
        "segundos_total": round(total_s, 2),
        "segundos_por_pagina_ocr": {"media": round(sum(x["segundos"] for x in ocr_pags.values()) / len(ocr_pags), 2)
                                    if ocr_pags else None,
                                    "max": max((x["segundos"] for x in ocr_pags.values()), default=None)},
        "confianza_media": round(conf, 4) if conf is not None else None,
        "palabras_ocr": palabras,
        "lineas_ocr_descartadas": sum(x.get("lineas_descartadas") or 0 for x in ocr_pags.values()),
        "lineas_ocr_repetidas_con_nativo": sum(x.get("lineas_repetidas_con_nativo") or 0 for x in ocr_pags.values()),
        "relectura": {"topes": None if topes is None else vars(topes),
                      "paginas": {k: {c: x["relectura"].get(c) for c in ("dpi_original", "dpi_relectura", "pixeles",
                                                                         "segundos", "omitida", "zonas")}
                                  for k, x in doc.informe_paginas.items() if x.get("relectura")}},
        "campos_ocr": sum(len(x.get("campos_ocr") or []) for x in doc.informe_paginas.values()),
        "fragmentos": len(chunks),
        "fragmentos_por_modalidad": dict(Counter(c.source_kind.value for c in chunks)),
        "regiones_ocr": sum(len(c.visual_regions) for c in chunks),
        "fragmentos_ocr_con_pagina_y_bbox": sum(1 for c in chunks if c.source_kind.value == "ocr"
                                                and all(r.page and r.bbox for r in c.visual_regions)),
    }
    if a.cer and a.documento.suffix.lower() == ".pdf":
        reader = _abrir_pdf_ruta(a.documento, a.documento.name)
        filas = []
        texto_pags = [k for k, x in doc.informe_paginas.items() if x["tipo"] == "texto" and x["caracteres_nativos"] > 300]
        for n in texto_pags[: a.cer_max_paginas]:
            page = reader.pages[n - 1]
            ref = normalizar(join_wrapped_lines(page.extract_text() or ""))
            r = motor.leer_pagina_pdf(a.documento, n, [PAGINA_ENTERA], *_tamano_visible(page))
            hip = normalizar(join_wrapped_lines(texto_de_lineas(r.lineas)[0]))
            filas.append({"pagina": n, "caracteres_ref": len(ref), "segundos_ocr": r.segundos,
                          "cer": round(levenshtein(ref, hip) / max(1, len(ref)), 4),
                          "recall_palabras": recall_palabras(ref, hip), "confianza_media": r.confianza_media})
        informe["cer_paginas_texto_rasterizadas"] = filas
        if filas:
            n = sum(f["caracteres_ref"] for f in filas)
            informe["cer_ponderado"] = round(sum(f["cer"] * f["caracteres_ref"] for f in filas) / n, 4)
            informe["recall_palabras_ponderado"] = round(
                sum(f["recall_palabras"] * f["caracteres_ref"] for f in filas) / n, 4)
    informe["rss_max_mib"] = {"propio": kib_a_mib(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
                              "hijo_mayor": kib_a_mib(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)}
    texto = json.dumps(informe, ensure_ascii=False, indent=2)
    if a.salida:
        a.salida.write_text(texto, encoding="utf-8")
    print(texto)
    return 0


if __name__ == "__main__":
    sys.exit(main())
