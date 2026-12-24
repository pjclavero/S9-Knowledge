"""Líneas del texto nativo de un PDF con su caja (`pdftotext -bbox-layout`, poppler-utils).

`pdftotext` ya está en la máquina (lo usa la no duplicación de la ronda 3). Con
`-bbox-layout` da, por página, bloques, líneas y palabras con coordenadas: cada línea
nativa llega con su caja normalizada (0-1, origen arriba-izquierda), igual que una
línea de Tesseract, y las dos se ordenan con el mismo algoritmo (`orden_lectura`).
Se lee por lotes de páginas (`-f`/`-l`): nunca el documento entero de una vez.
"""
from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path

from .paginas_pdf import Caja

LOTE = 16
_PAGINA = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', re.S)
#: Coordenadas con signo: una línea que asoma por el borde (x o y negativas) se recorta, no se pierde.
_NUM = r"(-?[\d.]+(?:[eE][-+]?\d+)?)"
_LINEA = re.compile(rf'<line xMin="{_NUM}" yMin="{_NUM}" xMax="{_NUM}" yMax="{_NUM}">(.*?)</line>', re.S)
_PALABRA = re.compile(r"<word [^>]*>(.*?)</word>", re.S)


def lineas_de_bbox_layout(xhtml: str) -> list[list[tuple[str, Caja]]]:
    """XHTML de `pdftotext -bbox-layout` -> por página (en orden), líneas `(texto, caja)`."""
    paginas = []
    for m in _PAGINA.finditer(xhtml):
        ancho, alto = float(m.group(1)), float(m.group(2))
        lineas = []
        if ancho > 0 and alto > 0:
            for ln in _LINEA.finditer(m.group(3)):
                x0, y0, x1, y1 = (float(v) for v in ln.groups()[:4])
                texto = " ".join(html.unescape(w).strip() for w in _PALABRA.findall(ln.group(5)) if w.strip())
                caja = Caja(x0 / ancho, y0 / alto, max(1e-6, (x1 - x0) / ancho), max(1e-6, (y1 - y0) / alto)).recortada()
                if texto and caja is not None:
                    lineas.append((texto, caja))
        paginas.append(lineas)
    return paginas


def lineas_nativas(pdftotext: str, pdf: Path, paginas: int, *, plazo_s: float = 120.0
                   ) -> dict[int, list[tuple[str, Caja]]]:
    """Líneas nativas de todas las páginas. Una página que no se puede leer queda sin entrada."""
    out: dict[int, list[tuple[str, Caja]]] = {}
    for primera in range(1, paginas + 1, LOTE):
        ultima = min(paginas, primera + LOTE - 1)
        try:
            r = subprocess.run([pdftotext, "-bbox-layout", "-f", str(primera), "-l", str(ultima), str(pdf), "-"],
                               stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=plazo_s)
        except (subprocess.SubprocessError, OSError):
            continue
        for i, lineas in enumerate(lineas_de_bbox_layout(r.stdout.decode("utf-8", "replace"))):
            out[primera + i] = lineas
    return out
