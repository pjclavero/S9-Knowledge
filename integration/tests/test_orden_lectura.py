"""Ronda 4: orden de lectura por columnas (texto nativo y OCR por igual), cabeceras y pies.

Las cajas sintéticas reproducen las disposiciones medidas en el corpus no reservado
(3 columnas con títulos que cruzan y viñetas al borde, secciones apiladas, tablas de
celdas cortas). La prueba de extremo a extremo escribe un PDF a dos columnas cuyo flujo
de contenido va FILA A FILA (izquierda, derecha, izquierda…): leído en el orden del flujo
mezcla las columnas; leído por cajas, no.
"""
from __future__ import annotations

import shutil

import pytest

from s9k_integracion import orden_lectura as ol
from s9k_integracion.documentos import leer_pdf
from s9k_integracion.ocr import LineaOcr
from s9k_integracion.paginas_pdf import Caja

H = 0.014  # altura de línea típica (fracción de página)


def L(texto: str, x0: float, x1: float, y: float, h: float = H) -> ol.Elemento:
    return ol.Elemento(Caja(x0, y, x1 - x0, h), texto)


def columna(prefijo: str, x0: float, x1: float, y0: float, n: int, paso: float = 0.015) -> list[ol.Elemento]:
    return [L(f"{prefijo}{i}", x0, x1, y0 + i * paso) for i in range(n)]


def textos(o: ol.PaginaOrdenada) -> list[str]:
    return [e.texto for e in o.lineas]


def test_dos_columnas_con_titulo_que_cruza_y_pie_de_pagina():
    titulo = L("TITULO A TODO EL ANCHO", 0.10, 0.90, 0.10, 0.03)
    izq, der = columna("a", 0.10, 0.48, 0.15, 12), columna("b", 0.52, 0.90, 0.15, 12)
    pie = L("17", 0.48, 0.52, 0.95)
    filas = [x for par in zip(izq, der) for x in par]          # el flujo los da fila a fila
    o = ol.ordenar_pagina([pie, *reversed(filas), titulo], pagina=17)
    assert textos(o) == ["TITULO A TODO EL ANCHO", *[e.texto for e in izq], *[e.texto for e in der]]
    assert [e.texto for e in o.cabeceras_pies] == ["17"] and o.columnas_max == 2 and o.tablas == 0
    # Un número suelto que no es el de su página (un total, una cifra de una tabla) no se retira.
    assert "17" in textos(ol.ordenar_pagina([pie, *reversed(filas), titulo], pagina=3))


def test_tres_columnas_con_lineas_que_cruzan_el_hueco_y_vinetas_al_borde():
    # Dos líneas de entrada centradas, más anchas que una columna, tapan los huecos (pocas: no los anulan).
    entrada = [L("Entrada larga centrada uno", 0.25, 0.75, 0.10), L("Entrada larga centrada dos", 0.24, 0.76, 0.115)]
    # Columna central: lista sangrada (texto desde 0,383) con viñetas en el borde (0,367-0,374),
    # como en el corpus: el tramo poco cubierto llega hasta el texto, pero el separador es el blanco.
    cols = [columna("a", 0.091, 0.348, 0.135, 10), columna("b", 0.383, 0.624, 0.135, 10),
            columna("c", 0.643, 0.900, 0.135, 10)]
    vinetas = [L("✦", 0.367, 0.374, 0.135 + i * 0.015 + 0.004, 0.007) for i in (2, 5, 8)]
    o = ol.ordenar_pagina([*entrada, *[e for c in cols for e in c], *vinetas])
    t = textos(o)
    assert t[:2] == ["Entrada larga centrada uno", "Entrada larga centrada dos"]
    cuerpo = [x for x in t[2:] if x != "✦"]
    assert cuerpo == [e.texto for c in cols for e in c]           # columna a columna
    assert all(t.index(f"b{i}") - t.index("✦", t.index(f"b{i - 1}")) == 1 for i in (2, 5, 8))
    assert o.columnas_max == 3 and o.tablas == 0


def test_mismo_orden_con_cajas_de_fuente_y_de_tinta():
    """`pdftotext` da cajas de la altura de la fuente y Tesseract de la tinta (más bajas): con el
    mismo paso de línea, el mismo blanco entre párrafos no puede partir una y no la otra."""
    def pagina(h: float) -> list[ol.Elemento]:
        ys = [0.10 + i * 0.015 for i in range(6)] + [0.10 + 5 * 0.015 + 0.030 + i * 0.015 for i in range(6)]
        return [L(f"{lado} renglón {i:02d} de texto corrido", x0, x0 + 0.38, y, h)
                for lado, x0 in (("izquierda", 0.1), ("derecha", 0.52)) for i, y in enumerate(ys)]
    fuente, tinta = textos(ol.ordenar_pagina(pagina(0.014))), textos(ol.ordenar_pagina(pagina(0.009)))
    assert fuente == tinta
    assert fuente == [f"{lado} renglón {i:02d} de texto corrido" for lado in ("izquierda", "derecha") for i in range(12)]


def test_secciones_apiladas_se_leen_de_arriba_abajo():
    s1 = columna("s1a", 0.1, 0.48, 0.10, 6) + columna("s1b", 0.52, 0.9, 0.10, 6)
    s2 = columna("s2a", 0.1, 0.48, 0.25, 6) + columna("s2b", 0.52, 0.9, 0.25, 6)   # blanco de ~3 líneas entre ambas
    o = ol.ordenar_pagina(s2 + s1)
    esperado = [f"{p}{i}" for p in ("s1a", "s1b", "s2a", "s2b") for i in range(6)]
    assert textos(o) == esperado


def test_columnas_de_texto_con_medianil_ancho_no_son_una_tabla():
    """Renglones alineados entre columnas y mucho blanco entre ellas, pero renglones largos: texto."""
    izq = [L(f"izquierda {i:02d} con un renglón largo de texto corrido", 0.08, 0.36, 0.2 + i * 0.015) for i in range(10)]
    der = [L(f"derecha {i:02d} con un renglón largo de texto corrido", 0.64, 0.92, 0.2 + i * 0.015) for i in range(10)]
    o = ol.ordenar_pagina([x for par in zip(izq, der) for x in par])
    assert textos(o) == [e.texto for e in izq + der] and o.tablas == 0


def test_tabla_interna_de_una_columna_no_trocea_las_demas():
    """Columna central con un título y una tabla Coste/Mejora: el hueco interno de la tabla (que
    el título cruza) no es un medianil de la página; los medianiles limpios mandan."""
    izq = columna("a", 0.09, 0.348, 0.50, 14)
    der = columna("c", 0.643, 0.90, 0.10, 40)
    centro = [L("MEJORAS DEL CONJURO", 0.367, 0.596, 0.50)]
    for i in range(6):
        centro += [L(str(i + 1), 0.373, 0.380, 0.52 + i * 0.03), L(f"mejora numero {i} del conjuro", 0.423, 0.62, 0.52 + i * 0.03)]
    o = ol.ordenar_pagina(der + centro + izq)
    t = textos(o)
    assert t[:14] == [e.texto for e in izq] and t[-40:] == [e.texto for e in der]
    assert t[14] == "MEJORAS DEL CONJURO"


def test_columnas_sobre_una_tabla_ancha_que_ocupa_el_medianil():
    """Dos columnas de texto y, debajo y casi pegada, una tabla a todo el ancho con celdas en el
    medianil: se parte por el blanco y las columnas se leen enteras."""
    izq = columna("renglón de la columna izquierda ", 0.1, 0.48, 0.10, 20)
    der = columna("renglón de la columna derecha ", 0.52, 0.9, 0.10, 20)
    tabla = [L(c, x, x + 0.03, 0.42 + i * 0.018) for i in range(8) for c, x in ((f"f{i}c1", 0.12), (f"f{i}c2", 0.49), (f"f{i}c3", 0.8))]
    o = ol.ordenar_pagina(tabla + der + izq)
    t = textos(o)
    assert t[:40] == [e.texto for e in izq + der]
    assert t[40:] == [e.texto for e in tabla]


def test_tabla_de_celdas_cortas_se_lee_por_filas():
    filas = [("Nombre", "Fuerza", "Coste"), ("Espada", "+2", "10"), ("Hacha", "+3", "12"),
             ("Lanza", "+1", "8"), ("Arco", "+2", "15")]
    els = [L(c, x, x + 0.06 + 0.01 * len(c) / 3, 0.2 + i * 0.02)
           for i, f in enumerate(filas) for c, x in zip(f, (0.1, 0.45, 0.8))]
    o = ol.ordenar_pagina(list(reversed(els)))
    assert textos(o) == [c for f in filas for c in f]
    assert o.tablas == 1


FILAS_TABLA = [("Pieza", "Peso", "Precio"), ("Tuerca", "3", "10"), ("Arandela", None, "12"),
               ("Perno", "5", "8"), ("Clavo", "1", "2")]


def _tabla(extra: list[ol.Elemento] = ()) -> ol.PaginaOrdenada:
    els = [L(c, x, x + 0.06 + 0.01 * len(c) / 3, 0.2 + i * 0.02)
           for i, f in enumerate(FILAS_TABLA) for c, x in zip(f, (0.1, 0.45, 0.8)) if c]
    return ol.ordenar_pagina(list(reversed(els + list(extra))))


def _texto(o: ol.PaginaOrdenada) -> str:
    from s9k_integracion.documentos import _Ensamblador

    ens = _Ensamblador()
    ens.lineas(o, 1, ocr=False)
    return ens.texto


def test_tabla_fiable_cada_valor_con_su_cabecera_y_la_celda_vacia_vacia():
    """El motor recibe una fila por párrafo con las celdas en el orden de la cabecera; una celda vacía deja su
    hueco (dos separadores seguidos) y no se inventa nada."""
    o = _tabla()
    assert o.tablas == 1 and o.tablas_por_celdas == 1
    assert _texto(o) == ("Pieza | Peso | Precio\n\nTuerca | 3 | 10\n\nArandela |  | 12\n\n"
                         "Perno | 5 | 8\n\nClavo | 1 | 2")


def test_tabla_con_rejilla_dudosa_va_por_filas_sin_separadores():
    """Dos líneas en la misma celda (OCR que parte una celda): no se sabe qué va con qué; texto por filas."""
    o = _tabla([L("M6", 0.16, 0.19, 0.22)])            # sin hueco nuevo en la proyección
    assert o.tablas == 1 and o.tablas_por_celdas == 0
    assert textos(o)[3:6] == ["Tuerca", "M6", "3"]
    assert "|" not in _texto(o) and all(s is None for s in o.separadores)


def test_fila_partida_en_dos_renglones_no_es_una_fila_nueva():
    """«Tuerca larga … templado» partida en dos renglones con dos celdas: el segundo renglón, mucho más pegado que
    el paso de la tabla, no es otra fila («larga |  | templado»): rejilla dudosa, texto por filas."""
    o = _tabla([L("larga", 0.1, 0.16, 0.2295), L("templado", 0.8, 0.87, 0.2295)])
    assert o.tablas == 1 and o.tablas_por_celdas == 0
    assert "|" not in _texto(o) and "larga" in _texto(o) and "templado" in _texto(o)
    assert _tabla().tablas_por_celdas == 1          # la tabla con su celda vacía, al paso normal, sigue fiable



def _tabla_paso(paso: float, extra: list[ol.Elemento] = (), filas=FILAS_TABLA, ys=None) -> ol.PaginaOrdenada:
    ys = ys or [0.2 + i * paso for i in range(len(filas))]
    els = [L(c, x, x + 0.06 + 0.01 * len(c) / 3, ys[i])
           for i, f in enumerate(filas) for c, x in zip(f, (0.1, 0.45, 0.8)) if c]
    return ol.ordenar_pagina(list(reversed(els + list(extra))))


def test_fila_partida_al_70_por_ciento_del_paso_o_sin_primera_celda_es_dudosa():
    """Una tabla corriente (1 mm de relleno) deja la continuación a ≈0,70 del paso: dudosa. Una fila sin primera
    celda también. Las filas reales a paso 1, con su celda vacía, siguen fiables."""
    assert _tabla_paso(0.03).tablas_por_celdas == 1
    # Continuación al 0,70 tras «Perno» (fila completa) y «Clavo», completo, a un paso de ella: solo el 0,85 la ve.
    ys = [0.2, 0.23, 0.26, 0.29, 0.29 + 0.021 + 0.03]
    assert _tabla_paso(0.03, ys=ys).tablas_por_celdas == 1
    o = _tabla_paso(0.03, [L("larga", 0.1, 0.16, 0.29 + 0.021), L("templado", 0.8, 0.87, 0.29 + 0.021)], ys=ys)
    assert o.tablas == 1 and o.tablas_por_celdas == 0
    # Ninguna fila completa bajo la cabecera: el paso normal es la mediana de todos.
    huecos = [FILAS_TABLA[0], ("Tuerca", None, "10"), ("Arandela", "2", None), ("Perno", None, "8"),
              ("Clavo", "1", None)]
    assert _tabla_paso(0.03, filas=huecos).tablas_por_celdas == 1
    o = _tabla_paso(0.03, [L("larga", 0.1, 0.16, 0.26 + 0.021), L("templado", 0.8, 0.87, 0.26 + 0.021)],
                    filas=huecos)
    assert o.tablas == 1 and o.tablas_por_celdas == 0
    sin_primera = [*FILAS_TABLA[:3], (None, "7", "9"), *FILAS_TABLA[3:]]
    o = _tabla_paso(0.03, filas=sin_primera)
    assert o.tablas == 1 and o.tablas_por_celdas == 0


def test_el_umbral_de_fila_pegada_decide_entre_el_70_y_el_90_por_ciento():
    """`rejilla` directa, con columnas dadas (sin la detección de tablas delante): la única regla que decide es la
    de la fila pegada. Continuación (con primera celda) al 70 % del paso: dudosa; al 90 %: fila de verdad."""
    bordes = [(0.05, 0.4), (0.4, 0.75), (0.75, 0.95)]

    def filas(prop: float) -> list[ol.Elemento]:
        cont = 0.26 + 0.03 * prop
        ys = [0.2, 0.23, 0.26, cont, cont + 0.03]
        datos = [("Pieza", "Peso", "Precio"), ("Tuerca", "3", "10"), ("Perno", "5", "8"), ("larga", None, "templado"),
                 ("Clavo", "1", "2")]
        return [L(c, x, x + 0.1, y) for (f, y) in zip(datos, ys) for c, x in zip(f, (0.1, 0.45, 0.8)) if c]
    assert ol.rejilla(filas(0.70), bordes) is None
    r = ol.rejilla(filas(0.90), bordes)
    assert r is not None and [len(f) for f in r] == [3, 3, 3, 2, 3]


def test_indice_a_tres_columnas_no_es_una_tabla():
    """Un índice: entradas cortas, renglones alineados entre columnas, pero listas largas."""
    cols = [[L(f"{p}entrada {i}, {i + 3}", x, x + 0.12 + 0.01 * (i % 5), 0.1 + i * 0.011, 0.01) for i in range(60)]
            for p, x in (("a", 0.09), ("b", 0.37), ("c", 0.65))]
    o = ol.ordenar_pagina([e for fila in zip(*cols) for e in fila])
    assert textos(o) == [e.texto for c in cols for e in c] and o.tablas == 0


def test_cabeceras_y_pies_repetidos_entre_paginas_salen_del_texto():
    def pagina(n: int, extra: str) -> list[ol.Elemento]:
        return [L("Capitulo 3. El personaje", 0.1, 0.4, 0.02), L(f"{n}", 0.5, 0.52, 0.96),
                L(extra, 0.1, 0.9, 0.03 if n == 2 else 0.5), *columna(f"p{n}-", 0.1, 0.9, 0.2, 4)]
    paginas = [pagina(n, f"linea suelta {n}") for n in (1, 2, 3, 4)]
    rep = ol.firmas_repetidas(paginas)
    o = ol.ordenar_pagina(paginas[1], rep, pagina=2)
    assert "Capitulo 3. El personaje" not in textos(o) and "2" not in textos(o)
    assert "linea suelta 2" in textos(o)          # en la franja, pero no repetida: se conserva
    assert len(o.cabeceras_pies) == 2


def test_kendall_tau():
    assert ol.kendall_tau([0, 1, 2, 3], [0, 1, 2, 3]) == 1.0
    assert ol.kendall_tau([0, 1, 2, 3], [3, 2, 1, 0]) == -1.0
    assert ol.kendall_tau([0, 1, 2, 3], [1, 0, 2, 3]) == round(4 / 6, 4)


# ------------------------------------------------------------------- de extremo a extremo
def _pdf_dos_columnas(paginas: int = 3) -> bytes:
    """PDF con flujo FILA A FILA (izquierda y derecha alternas), cabecera repetida y número de página."""
    objs: list[str | None] = ["<< /Type /Catalog /Pages 2 0 R >>", None,
                              "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for p in range(1, paginas + 1):
        ops = ["BT /F1 9 Tf 1 0 0 1 72 770 Tm (Manual de prueba de columnas) Tj ET",
               f"BT /F1 9 Tf 1 0 0 1 300 30 Tm ({p}) Tj ET"]
        for i in range(14):
            y = 700 - i * 14
            ops.append(f"BT /F1 10 Tf 1 0 0 1 72 {y} Tm (izquierda p{p} linea {i:02d} texto de relleno) Tj ET")
            ops.append(f"BT /F1 10 Tf 1 0 0 1 320 {y} Tm (derecha p{p} linea {i:02d} texto de relleno) Tj ET")
        flujo = "\n".join(ops)
        objs.append(f"<< /Length {len(flujo)} >>\nstream\n{flujo}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext (poppler-utils) no instalado (CI)")
def test_pdf_a_dos_columnas_se_lee_por_columnas_con_pagina_y_caja():
    doc = leer_pdf(_pdf_dos_columnas(), nombre="dos-columnas.pdf", ocr=None)
    t = doc.texto
    for p in (1, 2, 3):
        izq = [t.index(f"izquierda p{p} linea {i:02d}") for i in range(14)]
        der = [t.index(f"derecha p{p} linea {i:02d}") for i in range(14)]
        assert izq == sorted(izq) and der == sorted(der) and max(izq) < min(der)
        assert doc.informe_paginas[p]["columnas"] == 2 and doc.informe_paginas[p]["cabeceras_pies"] == 2
    assert "Manual de prueba de columnas" not in t
    # Cada línea conserva página y caja: la de la derecha está en la mitad derecha de su página.
    i = t.index("derecha p2 linea 05")
    tramo = next(x for x in doc.tramos if x.inicio <= i < x.fin)
    assert tramo.pagina == 2 and tramo.caja is not None and tramo.caja.x > 0.5 and not tramo.ocr
    assert t[tramo.inicio:tramo.fin].startswith("derecha p2 linea 05")
    # Sin orden por columnas (antes): el flujo mezcla las columnas.
    antes_doc = leer_pdf(_pdf_dos_columnas(), nombre="dos-columnas.pdf", ocr=None, orden_por_columnas=False)
    antes = antes_doc.texto
    assert antes.index("derecha p1 linea 00") < antes.index("izquierda p1 linea 01")
    # Procedencia: el extractor queda registrado en el documento y en cada SourceChunk.
    from s9k_contrato.ids import config_id, derive_id, sha256_de
    from s9k_integracion.fragmentacion import fragmentar
    assert doc.extractor == "orden-lectura-v3" and antes_doc.extractor is None
    kw = dict(vault_id="boveda-orden", vault_path="d.pdf", source_hash=sha256_de(b"x"), document_revision=1,
              run_id=derive_id("run", "boveda-orden", "r"), job_id=derive_id("job", "boveda-orden", "j"), config_snapshot_id=config_id("p"))
    assert {c.chunking_version for c in fragmentar(doc, **kw)} == {"b-parrafos-v1+orden-lectura-v3"}
    assert {c.chunking_version for c in fragmentar(antes_doc, **kw)} == {"b-parrafos-v1"}


def test_ocr_a_dos_columnas_tambien_se_ordena(monkeypatch):
    """Las líneas OCR (en el orden de bloques de Tesseract) pasan por el mismo orden por cajas."""
    from test_ocr import MotorDoble, _pdf

    filas = []
    for i in range(10):
        filas += [LineaOcr(f"izq {i:02d} escaneado", 0.9, Caja(0.1, 0.1 + i * 0.03, 0.35, 0.02), 2, (1, i, 0)),
                  LineaOcr(f"der {i:02d} escaneado", 0.9, Caja(0.55, 0.1 + i * 0.03, 0.35, 0.02), 2, (1, i, 1))]
    motor = MotorDoble({1: filas})
    doc = leer_pdf(_pdf([{"imagen": (0, 0, 612, 792)}]), nombre="escaneado.pdf", ocr=motor)
    t = doc.texto
    izq = [t.index(f"izq {i:02d}") for i in range(10)]
    der = [t.index(f"der {i:02d}") for i in range(10)]
    assert izq == sorted(izq) and der == sorted(der) and max(izq) < min(der)
    assert doc.informe_paginas[1]["columnas_ocr"] == 2
    i = t.index("der 03")
    tramo = next(x for x in doc.tramos if x.inicio <= i < x.fin)
    assert tramo.ocr and tramo.pagina == 1 and tramo.caja.x == 0.55 and tramo.confianza == 0.9


def test_titulillo_con_folio_solo_sale_con_repeticion_demostrada_y_titulo_interior_marcado():
    """Revisión de ad2066d9 (7): «DE D. JAIME. 24» en una página SUELTA se queda (sin repetición no hay prueba
    de que sea titulillo: «CAPÍTULO 3» o «LA BATALLA DE 1714» tienen la misma forma). En un documento donde se
    repite con el folio que sigue a la página, sale del cuerpo y queda registrado. Una línea corriente con un
    año al pie, o un título en mayúsculas que no es la línea extrema, se quedan."""
    cab = L("DE D. JAIME. 24", 0.44, 0.86, 0.084, 0.013)
    sub = L("LIBRO 2", 0.45, 0.55, 0.104, 0.013)                 # no es la línea extrema: se queda
    cuerpo = [L(f"linea de cuerpo {i} con texto corrido", 0.145, 0.862, 0.13 + i * 0.022, 0.017) for i in range(10)]
    capitulo = L("CAPITULO VII", 0.43, 0.58, 0.13 + 10 * 0.022 + 0.02, 0.018)
    resto = [L(f"sigue el cuerpo {i} del capitulo", 0.145, 0.862, 0.40 + i * 0.022, 0.017) for i in range(10)]
    final = L("murio en el año 1213", 0.145, 0.40, 0.93, 0.017)  # minúsculas: no es titulillo
    suelta = ol.ordenar_pagina([cab, sub, *cuerpo, capitulo, *resto, final], pagina=1)
    assert suelta.cabeceras_pies == [] and "DE D. JAIME. 24" in textos(suelta)
    paginas = [[L(f"DE D. JAIME. {23 + n}", 0.44, 0.86, 0.084, 0.013), *cuerpo] for n in (0, 2)]
    rep = ol.firmas_repetidas([paginas[0], [cab, sub, *cuerpo, capitulo, *resto, final], paginas[1]], [0, 1, 2])
    o = ol.ordenar_pagina([cab, sub, *cuerpo, capitulo, *resto, final], rep, pagina=1)
    assert [e.texto for e in o.cabeceras_pies] == ["DE D. JAIME. 24"]
    assert "LIBRO 2" in textos(o) and "murio en el año 1213" in textos(o) and "CAPITULO VII" in textos(o)
    assert [e.texto for e in o.titulos] == ["LIBRO 2", "CAPITULO VII"]
    i = textos(o).index("CAPITULO VII")
    assert o.parrafos[i] != o.parrafos[i - 1] and o.parrafos[i] != o.parrafos[i + 1]   # su propio párrafo


# ------------------------------------------------------------------- revisión de ad2066d9 (7, 8 y 18)
def test_nada_sale_del_texto_sin_repeticion_demostrada_y_el_folio_es_coherente():
    """(7) Un título en mayúsculas con un número, un titular con cifras distintas en cada página o un total al
    pie se quedan; un titulillo que se repite con el folio que sigue a la página sale, y queda registrado."""
    cuerpo = [L(f"linea {i} del cuerpo con texto corrido", 0.1, 0.9, 0.15 + i * 0.03) for i in range(12)]
    for titulo in ("CAPÍTULO 3", "ACTA DE LA SESIÓN 12", "ANEXO 2", "LA BATALLA DE 1714"):
        o = ol.ordenar_pagina([L(titulo, 0.3, 0.7, 0.05, 0.02), *cuerpo], ol.firmas_repetidas([[]]), pagina=1)
        assert titulo in textos(o) and o.cabeceras_pies == []
    paginas = [[L(f"Expediente {n}: titular distinto", 0.1, 0.6, 0.04), *cuerpo] for n in (101, 202, 303)]
    rep = ol.firmas_repetidas(paginas)
    assert all(f"Expediente {n}: titular distinto" in textos(ol.ordenar_pagina(p, rep, pagina=i))
               for i, (n, p) in enumerate(zip((101, 202, 303), paginas), 1))
    total = ol.ordenar_pagina([*cuerpo, L("1450", 0.48, 0.55, 0.95)], ol.firmas_repetidas([[]]), pagina=1)
    assert "1450" in textos(total)
    # Repetición demostrada: «HISTORIA DE ARAGÓN 41» en las páginas 1-3 con folio = página + 40, y una
    # cabecera fija; el número de página suelto, con el mismo desfase, también sale.
    pags = [[L(f"HISTORIA DE ARAGÓN {40 + n}", 0.3, 0.7, 0.04), L("Crónica de prueba", 0.1, 0.4, 0.02),
             *cuerpo, L(f"{40 + n}", 0.48, 0.52, 0.96)] for n in (1, 2, 3)]
    rep = ol.firmas_repetidas(pags)
    o = ol.ordenar_pagina(pags[1], rep, pagina=2)
    assert sorted(e.texto for e in o.cabeceras_pies) == ["42", "Crónica de prueba", "HISTORIA DE ARAGÓN 42"]
    assert textos(o) == [e.texto for e in cuerpo]
    # Solo la línea EXTREMA puede estar más allá de `FRANJA`: un subtítulo repetido debajo del titulillo se queda.
    sub = [[L(f"HISTORIA DE ARAGÓN {40 + n}", 0.3, 0.7, 0.04), L("LIBRO PRIMERO", 0.3, 0.7, 0.10), *cuerpo]
           for n in (1, 2, 3)]
    assert "LIBRO PRIMERO" in textos(ol.ordenar_pagina(sub[1], ol.firmas_repetidas(sub), pagina=2))
    # Dos cifras que cambian (expediente y folio): no hay una sola cifra que siga a la página; se queda.
    exp = [[L(f"EXPEDIENTE {100 * n + 7} HOJA {n}", 0.3, 0.7, 0.04), *cuerpo] for n in (1, 2, 3)]
    assert "EXPEDIENTE 207 HOJA 2" in textos(ol.ordenar_pagina(exp[1], ol.firmas_repetidas(exp), pagina=2))
    # Con un folio que NO sigue a la página (una errata, otra sección) se queda.
    raro = [L("HISTORIA DE ARAGÓN 99", 0.3, 0.7, 0.04), *cuerpo]
    assert "HISTORIA DE ARAGÓN 99" in textos(ol.ordenar_pagina(raro, rep, pagina=2))


def test_lo_retirado_se_conserva_entero_en_el_documento():
    """(7) Todo lo retirado queda en el documento por página (antes, el informe guardaba solo 8)."""
    from s9k_integracion.documentos import DocumentoLeido
    assert "cabeceras_pies" in DocumentoLeido.__dataclass_fields__


def test_lineas_con_coordenadas_negativas_se_recortan_y_no_se_pierden():
    """(8) Una línea que asoma por el borde (x o y negativas en `pdftotext -bbox-layout`) se conserva."""
    from s9k_integracion.lineas_pdf import lineas_de_bbox_layout
    x = ('<page width="600" height="800">'
         '<line xMin="-1.5" yMin="10" xMax="90" yMax="20"><word xMin="-1.5" yMin="10" xMax="90" yMax="20">MARGEN</word></line>'
         '<line xMin="100" yMin="-3.05" xMax="272" yMax="9.9"><word xMin="100" yMin="-3.05" xMax="272" yMax="9.9">ARRIBA</word></line>'
         '<line xMin="1" yMin="30" xMax="90" yMax="40"><word xMin="1" yMin="30" xMax="90" yMax="40">queda</word></line></page>')
    (pagina,) = lineas_de_bbox_layout(x)
    assert [t for t, _ in pagina] == ["MARGEN", "ARRIBA", "queda"]
    assert pagina[0][1].x == 0.0 and pagina[1][1].y == 0.0          # recortadas a la página


def test_union_de_guiones_en_tiempo_lineal():
    """(18) Una línea larga sin guion no puede costar tiempo cuadrático (antes: 40 000 caracteres, 17 s)."""
    import time

    from s9k_integracion.documentos import join_wrapped_lines
    assert join_wrapped_lines("conti-\nnuaba igual") == "  continuaba igual"
    assert join_wrapped_lines("Gran-\nBretaña") == "Gran- Bretaña"
    t0 = time.perf_counter()
    join_wrapped_lines("a" * 30_000 + "\n" + "b" * 30_000)       # cuadrática: más de 10 s; lineal: milisegundos
    assert time.perf_counter() - t0 < 1.0
