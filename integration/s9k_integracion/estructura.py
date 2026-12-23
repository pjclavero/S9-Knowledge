"""Estructura documental que no necesita ejecutar OCR: formularios PDF y calidad de una página OCR.

Formularios. Los valores de los campos de un formulario PDF (AcroForm) no están en el flujo de
contenido de la página: `extract_text` y `pdftotext` no los ven. Aquí se leen de las anotaciones
`/Widget` de cada página, con su caja (`/Rect`), y se devuelven como líneas posicionadas para que el
orden de lectura los coloque junto a su etiqueta (que sí es texto de la página). Una casilla se
escribe `[X]` (marcada) o `[ ]` (sin marcar). Solo se lee lo que el PDF declara; nada se infiere.

Calidad OCR. Con las confianzas por línea que ya da Tesseract se clasifica la página en `aceptar`,
`releer_mayor_resolucion` o `revision_humana`. La relectura NO se ejecuta aquí: queda indicada en el
informe de la página. Los umbrales son provisionales hasta medirlos con OCR real (ver `PENDIENTE_DE_MEDIR`).
"""
from __future__ import annotations

from typing import Any, Sequence

from .paginas_pdf import Caja, _caja_de_pagina, caja_de_ctm, giro_de

MARCADA, SIN_MARCAR = "[X]", "[ ]"
_APAGADO = ("/Off", "Off", "")


def _obj(x: Any) -> Any:
    return x.get_object() if hasattr(x, "get_object") else x


def _heredado(campo: Any, clave: str) -> Any:
    """Valor del campo o de sus padres (los widgets de un campo con varios hijos heredan /FT, /V)."""
    vistos = 0
    while campo is not None and vistos < 16:
        if clave in campo:
            return _obj(campo[clave])
        campo = _obj(campo.get("/Parent")) if "/Parent" in campo else None
        vistos += 1
    return None


def lineas_de_formulario(page: Any) -> list[tuple[str, Caja]]:
    """(texto, caja normalizada) de los campos de formulario con valor de una página."""
    anotaciones = _obj(page.get("/Annots")) if hasattr(page, "get") else None
    if not anotaciones:
        return []
    caja_pagina, giro = _caja_de_pagina(page), giro_de(page)
    out: list[tuple[str, Caja]] = []
    for a in anotaciones:
        w = _obj(a)
        if w is None or w.get("/Subtype") != "/Widget" or "/Rect" not in w:
            continue
        tipo, valor = _heredado(w, "/FT"), _heredado(w, "/V")
        if tipo == "/Btn":
            estado = w.get("/AS", valor)
            texto = SIN_MARCAR if estado is None or str(estado) in _APAGADO else MARCADA
        elif tipo in ("/Tx", "/Ch"):
            if valor is None:
                continue
            if isinstance(valor, (list, tuple)):
                valor = ", ".join(str(_obj(v)) for v in valor)
            texto = " ".join(str(valor).split())
            if not texto:
                continue
        else:
            continue
        x0, y0, x1, y1 = (float(v) for v in w["/Rect"])
        caja = caja_de_ctm([abs(x1 - x0), 0.0, 0.0, abs(y1 - y0), min(x0, x1), min(y0, y1)], caja_pagina, giro)
        caja = caja.recortada()
        if caja is not None:
            out.append((texto, caja))
    return out


# --------------------------------------------------------------------------- calidad de una página OCR
#: Provisionales (sin medir con OCR real): una línea por debajo de `LINEA_BAJA` es dudosa.
LINEA_BAJA = 0.6
#: Confianza media (ponderada por palabras) por debajo de la cual se propone releer a más resolución.
RELEER_SI_MEDIA_MENOR = 0.75
#: Por debajo de esto, o con más de `FRACCION_DUDOSA_MAX` de líneas dudosas, revisión humana.
REVISION_SI_MEDIA_MENOR = 0.6
FRACCION_DUDOSA_MAX = 0.5
DPI_RELECTURA = 400

PENDIENTE_DE_MEDIR = (
    "umbrales LINEA_BAJA, RELEER_SI_MEDIA_MENOR, REVISION_SI_MEDIA_MENOR y FRACCION_DUDOSA_MAX contra CER real",
    "si releer a 400 ppp mejora el CER en páginas de baja calidad y cuánto tiempo y memoria cuesta",
    "formularios escaneados: casillas leídas por Tesseract (glifos ☐/☒, X sueltas) frente a la verdad",
    "formularios: pares etiqueta-valor en la misma fila leídos como tabla por el orden de lectura",
    "varias columnas con OCR: orden (tau de Kendall) en páginas de baja calidad, no solo en limpias",
)


def calidad_ocr(lineas: Sequence[Any], dpi: int | None, descartadas: int = 0) -> dict[str, Any]:
    """Clasifica una página OCR por sus confianzas. `lineas`: objetos con `confianza` (0-1) y `palabras`."""
    palabras = sum(x.palabras for x in lineas)
    total = len(lineas) + descartadas
    if not palabras:
        return {"decision": "revision_humana", "motivo": "sin_palabras_legibles", "confianza_media": None,
                "fraccion_dudosa": 1.0 if total else None}
    media = sum(x.confianza * x.palabras for x in lineas) / palabras
    dudosas = sum(1 for x in lineas if x.confianza < LINEA_BAJA) + descartadas
    fraccion = dudosas / total
    if media < REVISION_SI_MEDIA_MENOR or fraccion > FRACCION_DUDOSA_MAX:
        decision, motivo = "revision_humana", "confianza_insuficiente"
    elif media < RELEER_SI_MEDIA_MENOR and (dpi or 0) < DPI_RELECTURA:
        decision, motivo = "releer_mayor_resolucion", f"confianza_media_baja: releer a {DPI_RELECTURA} ppp"
    else:
        decision, motivo = "aceptar", None
    return {"decision": decision, "motivo": motivo, "confianza_media": round(media, 4),
            "fraccion_dudosa": round(fraccion, 4), "provisional": True}
