"""B02.4: ubicación visual de evidencias y menciones de un fragmento OCR (sin modelos).

El Equipo B entrega cada línea leída por OCR como `VisualRegion` (página y caja)
y el `offset_map` enlaza cada tramo del texto con su región. El motor rellena
`Evidence.region_id`/`bbox` y `Mention.region_id` a partir de ese enlace:
región = la línea donde empieza la cita; caja = la que engloba sus líneas en
esa página. Sin regiones (texto nativo), nada: no se inventa ubicación.
"""
from __future__ import annotations

from s9k_contrato.fuente import BBox, SourceChunk
from s9k_contrato.ids import derive_id
from s9k_contrato.validacion import validar_lote

from fabricas import VAULT, GeneradorFalso, VerificadorFalso, ejecutar, fragmento
from s9k_engine.anchoring import ubicacion_visual

F = {"f": "+ hecho narrador"}
L1, L2, L3 = "Irene Valdés llegó a", "Montefrío. Tomás Ruiz", "vive en Lugarna."
TEXTO = f"{L1}\n{L2}\n{L3}"
CAJAS = {1: BBox(x=0.10, y=0.10, w=0.50, h=0.03), 2: BBox(x=0.12, y=0.14, w=0.40, h=0.03),
         3: BBox(x=0.10, y=0.05, w=0.30, h=0.03)}
PAGINAS = {1: 2, 2: 2, 3: 3}           # la tercera línea está en la página siguiente


def rid(n: int) -> str:
    return derive_id("reg", VAULT, "documento", f"p{PAGINAS[n]}-l{n}")


def fragmento_ocr() -> SourceChunk:
    base = fragmento(TEXTO).model_dump()
    mapa, regiones, pos = [], [], 0
    for n, linea in enumerate((L1, L2, L3), start=1):
        mapa.append({"chunk_start": pos, "chunk_end": pos + len(linea), "page": PAGINAS[n], "region_id": rid(n)})
        regiones.append({"region_id": rid(n), "page": PAGINAS[n], "bbox": CAJAS[n].model_dump(),
                         "extracted_text": linea, "origin": "ocr"})
        pos += len(linea)
        if n < 3:                       # separador de línea: sin región
            mapa.append({"chunk_start": pos, "chunk_end": pos + 1, "page": PAGINAS[n], "region_id": None})
            pos += 1
    base.update(source_kind="ocr", ocr={"engine": "ocr-prueba", "languages": ["spa"]}, offset_map=mapa,
                visual_regions=regiones, source_ref={**base["source_ref"], "pages": [2, 3],
                                                     "mime_type": "application/pdf"})
    return SourceChunk.model_validate(base)


def _lote(ch):
    r = [("afirmacion", "llegó a", {"s": "Irene Valdés", "o": "Montefrío", **F}),
         ("afirmacion", "vive en", {"s": "Tomás Ruiz", "o": "Lugarna", **F})]
    e = [("entidad", n, {"tipo": t}) for n, t in
         [("Irene Valdés", "persona"), ("Tomás Ruiz", "persona"), ("Montefrío", "lugar"), ("Lugarna", "lugar")]]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(identidad=lambda _: "misma"))
    v = validar_lote(lote, {ch.chunk_id: ch})
    assert v == [], [f"{x.code}@{x.path}: {x.message_es}" for x in v]
    return lote


def test_evidencia_y_menciones_ocr_llevan_region_y_caja_de_sus_lineas():
    ch = fragmento_ocr()
    lote = _lote(ch)
    evs = {e.evidence_id: e for e in lote.evidences}
    llego = next(c for c in lote.claims if c.predicate_original == "llegó a")
    e1 = evs[llego.evidence_ids[0]]
    assert e1.quote == f"{L1}\nMontefrío." and e1.anchor_verified and e1.page == 2
    # Empieza en la línea 1 y cruza a la 2 (misma página): caja que engloba ambas.
    assert e1.region_id == rid(1)
    assert (e1.bbox.x, e1.bbox.y) == (0.10, 0.10)
    assert abs(e1.bbox.w - 0.50) < 1e-9 and abs(e1.bbox.h - 0.07) < 1e-9
    # Cruza de la página 2 a la 3: región y caja de la página donde empieza, no una caja entre páginas.
    vive = next(c for c in lote.claims if c.predicate_original == "vive en")
    e2 = evs[vive.evidence_ids[0]]
    assert e2.quote == f"Tomás Ruiz\n{L3}" and e2.region_id == rid(2) and e2.bbox == CAJAS[2]
    # Cada mención, la línea que la contiene.
    esperada = {"Irene Valdés": rid(1), "Montefrío": rid(2), "Tomás Ruiz": rid(2), "Lugarna": rid(3)}
    vistas = {m.text: m.region_id for m in lote.mentions if m.text in esperada}
    assert vistas == esperada


def test_sin_regiones_ocr_no_se_inventa_ubicacion():
    ch = fragmento(TEXTO)
    lote = _lote(ch)
    assert lote.evidences and all(e.region_id is None and e.bbox is None for e in lote.evidences)
    assert lote.mentions and all(m.region_id is None for m in lote.mentions)
    # Un tramo que solo cubre un separador sin región tampoco recibe ubicación.
    ocr = fragmento_ocr()
    assert ubicacion_visual(ocr, len(L1), len(L1) + 1) == (None, None)
