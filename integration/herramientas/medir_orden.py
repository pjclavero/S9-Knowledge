"""Medición del ORDEN DE LECTURA (ronda 4; no forma parte de la suite).

    python integration/herramientas/medir_orden.py --documento RUTA --paginas 12,21 \
        [--psm 3,1,4,6] [--sin-ocr] [--salida informe.json] [--etiqueta 2col]

Por página compara, contra una REFERENCIA independiente de este código, el texto que
daba el lector antes y el que da ahora:

- referencia: `pdftotext` sin `-layout` (análisis de orden de lectura de poppler), sin
  las líneas que el lector reconoce como cabecera o pie (también se quitan de las demás
  salidas, para no medir eso dos veces: se informa aparte);
- nativo antes: `pypdf.extract_text` (orden del flujo de contenido), lo que usaba `leer_pdf`;
- nativo después: líneas de `pdftotext -bbox-layout` ordenadas por `orden_lectura`;
- OCR antes: la página dibujada a 300 ppp y leída por Tesseract (`--psm N`), en el orden
  de bloques/párrafos/líneas de Tesseract (lo que hacía la ronda 3);
- OCR después: las mismas líneas OCR ordenadas por `orden_lectura`.

Medidas: CER (Levenshtein sobre el texto normalizado), recall de palabras (no depende del
orden) y tau de Kendall sobre las palabras que aparecen UNA vez en la referencia y una en
la salida (solo orden). Además, sin referencia: `guiones`, la fracción de líneas acabadas
en guion de corte cuya línea siguiente empieza en minúscula (una palabra partida debe
continuar en la línea siguiente si el orden es bueno). Y la medida de la ronda 3: CER del
OCR contra el texto nativo del mismo lector, antes (Tesseract contra pypdf) y después.
Solo cifras en el informe.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "integration"), str(RAIZ / "contracts"), str(Path(__file__).resolve().parent)]

from medir_ocr import levenshtein, normalizar, recall_palabras  # noqa: E402

from s9k_integracion import orden_lectura as ol  # noqa: E402
from s9k_integracion.lineas_pdf import lineas_nativas  # noqa: E402
from s9k_integracion.ocr import lineas_de_tsv  # noqa: E402
from s9k_integracion.recursos import carga_pesada  # noqa: E402

_PALABRA = re.compile(r"\w+")


def tau_palabras(ref: str, hip: str) -> tuple[float | None, int]:
    r = [w.lower() for w in _PALABRA.findall(normalizar(ref))]
    h = [w.lower() for w in _PALABRA.findall(normalizar(hip))]
    unicas = {w for w in set(r) if r.count(w) == 1 and h.count(w) == 1}
    pr = {w: i for i, w in enumerate(r) if w in unicas}
    orden_h = [w for w in h if w in unicas]
    return ol.kendall_tau(list(range(len(orden_h))), [pr[w] for w in orden_h]), len(orden_h)


def guiones(lineas: list[str]) -> float | None:
    casos = buenos = 0
    for a, b in zip(lineas, lineas[1:]):
        if re.search(r"\w-$", a.strip()):
            casos += 1
            buenos += bool(b.strip()[:1].islower())
    return round(buenos / casos, 4) if casos else None


def medidas(ref: str, hip_lineas: list[str]) -> dict:
    hip = "\n".join(hip_lineas)
    a, b = normalizar(ref), normalizar(hip)
    tau, n = tau_palabras(ref, hip)
    return {"cer": round(levenshtein(a, b) / max(1, len(a)), 4), "recall_palabras": recall_palabras(ref, hip),
            "tau_kendall": tau, "palabras_unicas": n, "guiones": guiones(hip_lineas), "lineas": len(hip_lineas)}


def quitar(texto_lineas: list[str], fuera: set[str]) -> list[str]:
    return [x for x in texto_lineas if " ".join(x.split()) not in fuera]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--documento", required=True)
    ap.add_argument("--paginas", required=True)
    ap.add_argument("--psm", default="3")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--idiomas", default="spa")
    ap.add_argument("--sin-ocr", action="store_true")
    ap.add_argument("--etiqueta", default="")
    ap.add_argument("--salida")
    a = ap.parse_args()
    from pypdf import PdfReader

    pdf = Path(a.documento)
    reader = PdfReader(str(pdf))
    total = len(reader.pages)
    paginas = [int(x) for x in a.paginas.split(",")]
    pdftotext = shutil.which("pdftotext")
    nat = lineas_nativas(pdftotext, pdf, total)
    repetidas = ol.firmas_repetidas([[ol.Elemento(c, t) for t, c in nat.get(i, [])] for i in range(1, total + 1)])
    filas = []
    for p in paginas:
        els = [ol.Elemento(c, t) for t, c in nat.get(p, [])]
        orden = ol.ordenar_pagina(els, repetidas)
        fuera = {" ".join(e.texto.split()) for e in orden.cabeceras_pies}
        ref_l = subprocess.run([pdftotext, "-f", str(p), "-l", str(p), str(pdf), "-"], capture_output=True,
                               check=True).stdout.decode("utf-8", "replace").splitlines()
        ref = "\n".join(quitar(ref_l, fuera))
        pypdf_l = (reader.pages[p - 1].extract_text() or "").splitlines()
        fila = {"pagina": p, "columnas": orden.columnas_max, "tablas": orden.tablas,
                "cabeceras_pies": len(orden.cabeceras_pies), "lineas_nativas": len(els),
                "nativo_antes": medidas(ref, quitar(pypdf_l, fuera)),
                "nativo_despues": medidas(ref, [e.texto for e in orden.lineas])}
        if not a.sin_ocr:
            caja = reader.pages[p - 1].mediabox
            with carga_pesada("ocr", "medición del orden de lectura (pdftoppm y Tesseract)"), \
                    tempfile.TemporaryDirectory(prefix="s9k-orden-") as d:
                png = Path(d) / "p"
                subprocess.run(["pdftoppm", "-png", "-gray", "-hide-annotations", "-r", str(a.dpi), "-f", str(p),
                                "-l", str(p), "-singlefile", str(pdf), str(png)], check=True, capture_output=True)
                for psm in a.psm.split(","):
                    t0 = time.monotonic()
                    tsv = subprocess.run(["tesseract", str(png) + ".png", "stdout", "-l", a.idiomas, "--psm", psm,
                                          "--dpi", str(a.dpi), "tsv"], capture_output=True, check=True,
                                         env={"OMP_THREAD_LIMIT": "1", "PATH": "/usr/bin:/bin"}).stdout.decode()
                    lineas, _, _, _ = lineas_de_tsv(tsv, confianza_minima=0.4)
                    o = ol.ordenar_pagina([ol.Elemento(x.caja, x.texto, x) for x in lineas], repetidas)
                    fuera_ocr = fuera | {" ".join(e.texto.split()) for e in o.cabeceras_pies}
                    fila[f"ocr_psm{psm}_antes"] = medidas(ref, quitar([x.texto for x in lineas], fuera_ocr))
                    fila[f"ocr_psm{psm}_despues"] = medidas(ref, [e.texto for e in o.lineas])
                    # La medida de la ronda 3 (el «39 %»): el OCR contra el texto nativo del mismo
                    # lector, antes (Tesseract contra pypdf) y después (los dos ordenados por cajas).
                    fila[f"ocr_psm{psm}_contra_nativo_antes"] = medidas(
                        "\n".join(quitar(pypdf_l, fuera)), quitar([x.texto for x in lineas], fuera_ocr))["cer"]
                    fila[f"ocr_psm{psm}_contra_nativo_despues"] = medidas(
                        "\n".join(e.texto for e in orden.lineas), [e.texto for e in o.lineas])["cer"]
                    fila[f"ocr_psm{psm}_despues"].update({"columnas": o.columnas_max, "tablas": o.tablas,
                                                          "segundos_tesseract": round(time.monotonic() - t0, 1)})
            del caja
        filas.append(fila)
        print(json.dumps(fila, ensure_ascii=False), flush=True)
    informe = {"documento": pdf.name, "etiqueta": a.etiqueta, "paginas": filas}
    if a.salida:
        Path(a.salida).write_text(json.dumps(informe, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
