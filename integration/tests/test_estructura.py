"""Formularios PDF (valores de los campos) y calidad de una página OCR, sin ejecutar OCR."""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from s9k_integracion.documentos import leer_pdf
from s9k_integracion.estructura import MARCADA, SIN_MARCAR, calidad_ocr, lineas_de_formulario


def _formulario() -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, TextStringObject

    w = PdfWriter()
    page = w.add_blank_page(width=600, height=800)

    def rect(*v):
        return ArrayObject([FloatObject(x) for x in v])

    def widget(**campos):
        d = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget")})
        for k, v in campos.items():
            d[NameObject("/" + k)] = v
        return w._add_object(d)

    padre = w._add_object(DictionaryObject({NameObject("/FT"): NameObject("/Tx"), NameObject("/T"): TextStringObject("ciudad"),
                                            NameObject("/V"): TextStringObject("Madrid")}))
    anots = ArrayObject([
        widget(FT=NameObject("/Tx"), T=TextStringObject("nombre"), V=TextStringObject("Juan  Pérez"), Rect=rect(100, 700, 300, 720)),
        widget(FT=NameObject("/Btn"), T=TextStringObject("acepta"), V=NameObject("/Si"), AS=NameObject("/Si"),
               Rect=rect(100, 650, 115, 665)),
        widget(FT=NameObject("/Btn"), T=TextStringObject("rechaza"), AS=NameObject("/Off"), Rect=rect(200, 650, 215, 665)),
        widget(FT=NameObject("/Tx"), T=TextStringObject("vacio"), V=TextStringObject("  "), Rect=rect(100, 600, 300, 620)),
        widget(Parent=padre, Rect=rect(100, 550, 300, 570)),          # hereda tipo y valor del campo padre
    ])
    page[NameObject("/Annots")] = anots
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_valores_de_formulario_con_su_posicion():
    from pypdf import PdfReader
    lineas = lineas_de_formulario(PdfReader(io.BytesIO(_formulario())).pages[0])
    assert [t for t, _ in lineas] == ["Juan Pérez", MARCADA, SIN_MARCAR, "Madrid"]
    caja = lineas[0][1]
    assert (round(caja.x, 4), round(caja.y, 4), round(caja.w, 4), round(caja.h, 4)) == (0.1667, 0.1, 0.3333, 0.025)


def test_los_valores_del_formulario_llegan_al_texto_del_documento():
    doc = leer_pdf(_formulario(), nombre="f.pdf", ocr=None)
    assert "Juan Pérez" in doc.texto and "Madrid" in doc.texto and MARCADA in doc.texto and SIN_MARCAR in doc.texto
    assert doc.informe_paginas[1]["campos_formulario"] == 4


def _l(conf, palabras=5):
    return SimpleNamespace(confianza=conf, palabras=palabras)


@pytest.mark.parametrize("lineas,dpi,descartadas,decision", [
    ([_l(0.92), _l(0.88)], 300, 0, "aceptar"),
    ([_l(0.70), _l(0.72)], 300, 0, "releer_mayor_resolucion"),
    ([_l(0.70), _l(0.72)], 400, 0, "aceptar"),                     # ya a 400 ppp: no se propone releer
    ([_l(0.55), _l(0.58)], 300, 0, "revision_humana"),
    ([_l(0.95, 40), _l(0.3, 1), _l(0.4, 1)], 300, 2, "revision_humana"),   # media alta, pero 4 de 5 líneas dudosas
    ([], 300, 3, "revision_humana"),
])
def test_calidad_de_una_pagina_ocr(lineas, dpi, descartadas, decision):
    r = calidad_ocr(lineas, dpi, descartadas)
    assert r["decision"] == decision


def test_cada_etiqueta_tras_una_raya_abre_su_campo_sin_horas_rutas_ni_prosa():
    """Dos pares en un renglón separados por «|» (una raya vertical leída por el OCR): el primero no se traga al
    segundo. Horas, rutas, direcciones web y prosa con dos puntos no abren campo."""
    from s9k_integracion.estructura import campos_de_linea

    assert campos_de_linea("Apellidos: Ferrer Navarro | Nombre: Víctor") == [("Apellidos", "Ferrer Navarro"),
                                                                           ("Nombre", "Víctor")]
    assert campos_de_linea("Apellidos: | Ferrer Navarro | Nombre: | Víctor") == [("Apellidos", "Ferrer Navarro"),
                                                                               ("Nombre", "Víctor")]
    assert campos_de_linea("| Ferrer Navarro | Nombre: | Víctor") == [("Nombre", "Víctor")]
    assert campos_de_linea("Nota: a | b | Nombre: Ana") == [("Nota", "a | b"), ("Nombre", "Ana")]    # «b» no se pierde
    assert campos_de_linea("Hora: 10:30 | Carpeta: C:/socios/12") == [("Hora", "10:30"), ("Carpeta", "C:/socios/12")]
    assert campos_de_linea("Web: http://ejemplo.es | Fax:") == [("Web", "http://ejemplo.es"), ("Fax", None)]
    # Sin otra etiqueta tras la raya, la regla de siempre: una línea, un campo (o ninguno).
    assert campos_de_linea("Entrada 10:30 | Salida 12:00") == []
    assert campos_de_linea("Nota: dijo lo siguiente: que no | y él respondió: vale") == [
        ("Nota", "dijo lo siguiente: que no | y él respondió: vale")]
    assert campos_de_linea("Nombre: Lucía") == [("Nombre", "Lucía")] and campos_de_linea("a las 10:30") == []


def test_un_campo_exige_forma_de_etiqueta_y_no_sale_de_la_prosa():
    """Prosa con «:» no es un campo: la etiqueta es corta, no abre un diálogo ni una cita y empieza por mayúscula o
    cifra, y un párrafo de prosa no da campos. Ante la duda se pierde el campo, nunca el texto. Sin vocabulario."""
    from s9k_integracion.estructura import campos_de_linea, casillas_y_campos
    from s9k_integracion.ocr import LineaOcr
    from s9k_integracion.paginas_pdf import Caja

    fichas = {"Fecha de nacimiento: 3/5/1990": ("Fecha de nacimiento", "3/5/1990"),
              "Lugar y fecha de expedición: Soria, 2020": ("Lugar y fecha de expedición", "Soria, 2020"),
              "Número de la Seguridad Social: 28/1234": ("Número de la Seguridad Social", "28/1234"),
              "2º apellido: Gil": ("2º apellido", "Gil"), "DNI: 12345678Z": ("DNI", "12345678Z"),
              "¿Tiene hijos?: Sí": ("¿Tiene hijos?", "Sí"), "Ingredientes: harina, huevos": ("Ingredientes",
                                                                                         "harina, huevos")}
    assert {t: campos_de_linea(t) for t in fichas} == {t: [c] for t, c in fichas.items()}
    prosa = ["La tarde caía despacio en el puerto y dijo: ven",          # una frase: más de seis palabras
             "sin decir nada: a los demás", "y él respondió: vale",       # sigue una frase (minúscula)
             "tres cosas: pan, vino y sal",                               # enumeración dentro de una frase
             "—Ven aquí: dijo él", "«Mira: allí»", "“Calla: ya vienen”",  # diálogo o cita
             "dijo:", "a las 10:30", "Salió a las 10:30 en punto",        # «dijo:» suelto y horas
             "Apellidos: | sin decir nada: | Ana"]                        # una etiqueta sin forma tras la raya
    # La etiqueta sin forma no da campo (y «Ana» se queda sin campo, no sin texto).
    assert [campos_de_linea(t) for t in prosa] == [[]] * 10 + [[("Apellidos", None)]]

    def linea(texto, y, parrafo):
        return LineaOcr(texto, 0.9, Caja(0.1, y, 0.8, 0.02), len(texto.split()), parrafo)
    # Un párrafo de prosa (tres líneas, menos de la mitad con forma de campo): ningún campo, el texto se queda.
    relato = [linea("Juan dijo: ven", 0.1, (1, 1, 1)), linea("y luego se fue sin mirar atrás", 0.12, (1, 1, 1)),
              linea("nadie supo qué pasó aquella noche", 0.14, (1, 1, 1))]
    lineas, campos = casillas_y_campos(relato, 1)
    assert campos == [] and [x.texto for x in lineas] == [x.texto for x in relato]
    # Una ficha en un solo párrafo (con una línea sin forma) sigue dando sus campos; y la misma línea de prosa en
    # su propio párrafo, también (no hay párrafo de prosa).
    ficha = [linea("Nombre: Ana", 0.1, (1, 1, 2)), linea("Apellidos: Gil Soto", 0.12, (1, 1, 2)),
             linea("Domicilio: Calle Mayor 3", 0.14, (1, 1, 2)), linea("segundo piso", 0.16, (1, 1, 2))]
    assert [c["etiqueta"] for c in casillas_y_campos(ficha, 1)[1]] == ["Nombre", "Apellidos", "Domicilio"]
    assert [c["etiqueta"] for c in casillas_y_campos(relato[:1], 1)[1]] == ["Juan dijo"]
    # Una etiqueta unida con su valor (prueba geométrica) da su campo aunque esté en un párrafo de prosa; una
    # lectura de recuadros conservada sin su línea no da campos.
    from dataclasses import replace
    unida = replace(linea("Nota: dijo que vendría", 0.16, (1, 1, 1)), valor_unido=True)
    mas = [linea("y nadie volvió a verlo", 0.18, (1, 1, 1)), linea("en aquel pueblo del sur", 0.2, (1, 1, 1))]
    assert [c["etiqueta"] for c in casillas_y_campos([*relato, *mas, unida], 1)[1]] == ["Nota"]
    suelta = replace(linea("Piso: 3", 0.2, (1, 1, 3)), sin_su_linea=True)
    lineas, campos = casillas_y_campos([suelta], 1)
    assert campos == [] and lineas[0].texto == "Piso: 3"
