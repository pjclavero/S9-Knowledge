"""Formularios escaneados: casillas dibujadas, unión etiqueta-valor y la herramienta de medición sintética (su
generador y su puntuación). Sin Tesseract ni pdftoppm: imágenes dibujadas con numpy y TSV escrito a mano."""
from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import numpy as np
from pypdf import PdfReader

from s9k_integracion.ocr import (LineaOcr, casillas_dibujadas, conciliar_casillas, leer_pgm, lineas_de_tsv,
                                 unir_etiqueta_valor)
from s9k_integracion.paginas_pdf import Caja

RAIZ = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("formularios_sinteticos",
                                               RAIZ / "integration" / "herramientas" / "formularios_sinteticos.py")
fs = importlib.util.module_from_spec(_spec)
sys.modules["formularios_sinteticos"] = fs
_spec.loader.exec_module(fs)

DPI = 300
LADO = 42                     # 10 pt a 300 ppp: una casilla de formulario


def _recuadro(img, x, y, lado=LADO, grosor=3):
    img[y:y + grosor, x:x + lado] = 0
    img[y + lado - grosor:y + lado, x:x + lado] = 0
    img[y:y + lado, x:x + grosor] = 0
    img[y:y + lado, x + lado - grosor:x + lado] = 0


def _aspa(img, x, y, lado=LADO):
    for k in range(8, lado - 8):
        img[y + k, x + k - 1:x + k + 2] = 0
        img[y + k, x + lado - k - 2:x + lado - k + 1] = 0


def _formulario():
    img = np.full((500, 1400), 255, np.uint8)
    _recuadro(img, 100, 200)                       # vacía
    _recuadro(img, 400, 200)                       # marcada con un aspa
    _aspa(img, 400, 200)
    yy, xx = np.mgrid[0:500, 0:1400]               # una «O» de letra grande: sin lados rectos
    anillo = np.abs(np.hypot(xx - 720, yy - 221) - 20) < 2
    img[anillo] = 0
    img[100:103, 100:1300] = 0                     # línea de tabla (más larga que una casilla)
    img[300:302, 800:1000] = 0                     # subrayado de un campo
    img[400:420, 100:120] = 0                      # cuadradito relleno demasiado pequeño
    _recuadro(img, 1100, 300, lado=150)            # recuadro grande (foto, sello): no es una casilla
    return img


def test_casillas_dibujadas_vacia_marcada_y_nada_mas():
    for giro in (0.0, 1.6):                        # un escaneo algo torcido también
        img = fs.girar(_formulario(), giro)
        cs = casillas_dibujadas(img, DPI)
        assert [c.marcada for c in cs] == [False, True], (giro, cs)
        assert abs(cs[0].caja.x * 1400 - 100) < 6 and abs(cs[1].caja.x * 1400 - 400) < 6
    # Una casilla con una mancha leve (ni vacía ni marcada) queda dudosa: no se interpreta.
    img = np.full((300, 300), 255, np.uint8)
    _recuadro(img, 100, 100)
    img[116:124, 116:124] = 0
    assert [c.marcada for c in casillas_dibujadas(img, DPI)] == [None]
    assert casillas_dibujadas(img, None) == []


def test_leer_pgm(tmp_path):
    img = _formulario()
    (tmp_path / "f.pgm").write_bytes(b"P5\n# comentario\n1400 500\n255\n" + img.tobytes())
    assert (leer_pgm(tmp_path / "f.pgm") == img).all()
    (tmp_path / "x.pgm").write_bytes(b"P6\n1 1\n255\n\x00\x00\x00")
    assert leer_pgm(tmp_path / "x.pgm") is None


def _px(v):
    """Una posición hallada por el detector, a la decena de píxeles (reduce y vuelve a la original: ±1-2 px)."""
    return int(round(v, -1))


def _tsv(palabras, ancho=1400, alto=500):
    cab = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    filas = [f"1\t1\t0\t0\t0\t0\t0\t0\t{ancho}\t{alto}\t-1\t"]
    for (linea, x, y, w, h, conf, texto) in palabras:
        filas.append(f"5\t1\t1\t1\t{linea}\t1\t{x}\t{y}\t{w}\t{h}\t{conf}\t{texto}")
    return "\n".join([cab, *filas])


def test_la_casilla_se_anade_y_lo_leido_por_tesseract_se_queda():
    cs = casillas_dibujadas(_formulario(), DPI)
    # Tesseract lee los recuadros como «D» y «X» junto a sus etiquetas: nada de lo leído se borra.
    tsv = _tsv([(1, 102, 202, 38, 38, 60, "D"), (1, 160, 205, 120, 32, 92, "Soltero"),
                (1, 402, 202, 38, 38, 55, "X"), (1, 460, 205, 120, 32, 93, "Casado")])
    lineas, *_ = lineas_de_tsv(tsv, casillas=cs)
    assert [x.texto for x in lineas] == ["[ ] D Soltero [X] X Casado"]
    # La casilla no es una palabra de Tesseract: ni cuenta ni cambia la confianza de la línea.
    assert lineas[0].palabras == 4 and abs(lineas[0].confianza - (0.60 + 0.92 + 0.55 + 0.93) / 4) < 1e-3
    # Sin texto en su fila, las casillas forman su propia línea (y «[ ]» no se descarta por no tener letras).
    lineas, *_ = lineas_de_tsv(_tsv([(1, 160, 405, 120, 32, 92, "Otra")]), casillas=cs, confianza_minima=0.5)
    assert [x.texto for x in lineas] == ["Otra", "[ ] [X]"]
    assert (lineas[1].palabras, lineas[1].confianza) == (0, 0.0)            # sin confianza inventada
    # Una casilla dudosa no se escribe.
    dudosa = [fs_c for fs_c in cs]
    dudosa[1] = type(cs[1])(cs[1].caja, None, 0.07)
    lineas, *_ = lineas_de_tsv(tsv, casillas=dudosa)
    assert [x.texto for x in lineas] == ["[ ] D Soltero X Casado"]


def test_ni_peines_ni_vinetas_son_casillas_y_un_digito_dentro_la_deja_dudosa():
    img = np.full((400, 1400), 255, np.uint8)
    for k in range(4):                             # código postal en recuadros: un peine, no casillas
        _recuadro(img, 100 + k * (LADO + 10), 100)
    img[250:250 + LADO, 100:100 + LADO] = 0        # viñeta «■»
    _recuadro(img, 600, 250)                       # la única casilla (vacía)
    cs = casillas_dibujadas(img, DPI)
    assert [c.marcada for c in cs] == [False] and abs(cs[0].caja.x * 1400 - 600) < 6
    # Lo quitado no se pierde en silencio: cuenta como dudosa, con su motivo.
    assert cs.descartadas.get("peine") == 4 and cs.descartadas.get("rellena", 0) >= 1
    # Un dígito leído dentro de una casilla «marcada»: queda dudosa (no se escribe) y el dígito se queda.
    cs = casillas_dibujadas(_formulario(), DPI)
    tsv = _tsv([(1, 102, 202, 38, 38, 60, "D"), (1, 160, 205, 120, 32, 92, "Soltero"),
                (1, 405, 205, 30, 32, 80, "7"), (1, 460, 205, 120, 32, 93, "Casado")])
    cc = conciliar_casillas(tsv, cs)
    assert [c.marcada for c in cc] == [False, None]
    lineas, *_ = lineas_de_tsv(tsv, casillas=cc)
    assert [x.texto for x in lineas] == ["[ ] D Soltero 7 Casado"]


def test_dos_recuadros_con_digitos_no_son_casillas_y_la_palabra_que_toca_la_deja_dudosa():
    """Día y mes de una fecha, un dígito por recuadro (pareja pegada con tinta que Tesseract no lee como casilla):
    peine, no se escribe [X] y se avisa. Una pareja «Sí/No» con el aspa leída como glifo se queda. Una palabra que
    cubre parte del recuadro (sin llegar a la mitad de la palabra) la deja dudosa."""
    from s9k_integracion.ocr import casillas_contadas

    img = np.full((400, 1400), 255, np.uint8)
    for k in range(2):                             # «0 7» en dos recuadros pegados
        _recuadro(img, 100 + k * (LADO + 8), 100)
        img[112:130, 112 + k * (LADO + 8):128 + k * (LADO + 8)] = 0
    _recuadro(img, 600, 100)                       # «Sí [X] No [ ]» pegadas
    _aspa(img, 600, 100)
    _recuadro(img, 600 + LADO + 8, 100)
    cs = casillas_dibujadas(img, DPI)
    # Los dígitos (manchas) no tienen forma de marca: su estado no sale de la tinta (ver la prueba de la forma).
    assert len(cs) == 4 and [c.marcada for c in cs][2:] == [True, False] and cs[0].marcada is not True
    assert len({c.pareja for c in cs}) == 2 and all(c.pareja for c in cs)
    tsv = _tsv([(1, 112, 108, 16, 26, 80, "0"), (1, 162, 108, 16, 26, 80, "7"), (1, 603, 103, 36, 36, 50, "X")],
               ancho=1400, alto=400)
    cc = conciliar_casillas(tsv, cs)
    assert [round(c.caja.x * 1400) for c in cc] == [600, 650] and [c.marcada for c in cc] == [True, False]
    assert cc.descartadas == {"peine": 2} and casillas_contadas(cc)["casillas_dudosas"] == 2
    assert len(cc.quitadas) == 2                   # y quedan vistas, para avisar si su contenido no se leyó
    lineas, *_ = lineas_de_tsv(tsv, casillas=cc)
    assert "0" in lineas[0].texto and "7" in lineas[0].texto and lineas[0].texto.count("[X]") == 1
    # «0» y «1» leídos como «O» y «|» no son marcas de pareja: peine, no «[X] [X]». Y una pareja con las dos
    # marcadas tampoco se escribe, aunque se lea una X en cada una.
    for a, b in (("O", "|"), ("X", "X")):
        tsv2 = _tsv([(1, 112, 108, 16, 26, 80, a), (1, 162, 108, 16, 26, 80, b), (1, 603, 103, 36, 36, 50, "X")],
                    ancho=1400, alto=400)
        cc2 = conciliar_casillas(tsv2, cs)
        assert [round(c.caja.x * 1400) for c in cc2] == [600, 650] and cc2.descartadas == {"peine": 2}, (a, b)
    # Casilla suelta con tinta y solo «O» o «|» leído dentro (un 0 o un 1 en «N.º de hijos [0]»): dudosa, con
    # aviso; con una X leída, marcada.
    suelta = casillas_dibujadas(_formulario(), DPI)
    for leido, marcada in (("O", None), ("|", None), ("X", True)):
        tsv3 = _tsv([(1, 410, 205, 22, 30, 70, leido)])
        assert [c.marcada for c in conciliar_casillas(tsv3, suelta)] == [False, marcada], leido
    # El aspa de la «Sí/No» leída como «O»: no es marca de pareja, tampoco se escribe.
    tsv2 = _tsv([(1, 603, 103, 36, 36, 50, "O")], ancho=1400, alto=400)
    cc2 = conciliar_casillas(tsv2, cs)
    assert list(cc2) == [] and cc2.descartadas == {"peine": 4}
    # Sin nada leído dentro, la tinta basta para no tomar la pareja (también la «Sí/No»: se pierde con aviso).
    assert conciliar_casillas(_tsv([], ancho=1400, alto=400), cs).descartadas == {"peine": 4}
    # Una palabra larga que empieza dentro del recuadro marcado: cubre el 20 % del recuadro, no la mitad de ella.
    cs = casillas_dibujadas(_formulario(), DPI)
    tsv = _tsv([(1, 432, 205, 200, 32, 90, "Casado")])
    assert [c.marcada for c in conciliar_casillas(tsv, cs)] == [False, None]


def test_un_recuadro_da_una_casilla_con_su_etiqueta_por_posicion():
    """ocr7: «Soltero Casado Viudo» (3 recuadros) salía con 8 casillas y «Correo Teléfono» (2) con 5: contornos del
    mismo recuadro desplazados unos píxeles y el glifo que lee Tesseract (entero o en trozos), cada uno su casilla.
    Un recuadro físico da UNA casilla, juntando por solape de cajas; un glifo que contradice la tinta la deja
    dudosa (nunca [X]); y cada casilla lleva SU etiqueta por posición, también en la medición: un error no desplaza
    a las demás."""
    from s9k_integracion.estructura import casillas_y_campos
    from s9k_integracion.ocr import CasillaDibujada

    def caja(x, y, lado=LADO):
        return Caja(x / 1400, y / 500, lado / 1400, lado / 500)

    def recuadro(x, y, marcada, desplazamientos):        # el mismo recuadro visto con varios contornos
        return [CasillaDibujada(caja(x, y + d, LADO - (d > 0)), marcada, 0.45 if marcada else 0.0, 0,
                                "tinta_marcada" if marcada else "sin_tinta") for d in desplazamientos]

    # En píxeles: el detector junta dos contornos desplazados 4 px del mismo recuadro.
    img = np.full((400, 600), 255, np.uint8)
    _recuadro(img, 100, 100)
    _recuadro(img, 100, 104, lado=LADO - 1)
    assert [c.marcada for c in casillas_dibujadas(img, DPI)] == [False]
    estado = recuadro(300, 200, False, (0, 5)) + recuadro(500, 200, True, (0, 5)) + recuadro(700, 200, False, (0, 5))
    avisos = recuadro(300, 300, True, (0, 5)) + recuadro(500, 300, True, (0, 4, 9))
    palabras = [(1, 100, 205, 80, 32, 95, "Estado"), (1, 185, 205, 70, 32, 95, "civil:"),
                (1, 360, 205, 110, 32, 95, "Soltero"), (1, 505, 205, 32, 32, 60, "[X]"),
                (1, 560, 205, 100, 32, 95, "Casado"), (1, 705, 205, 32, 32, 60, "☐"),
                (1, 760, 205, 90, 32, 95, "Viudo"),
                (2, 100, 305, 110, 32, 95, "Avisos:"), (2, 360, 305, 100, 32, 95, "Correo"),
                (2, 503, 305, 8, 32, 50, "["), (2, 515, 305, 20, 32, 50, "X]"),
                (2, 560, 305, 130, 32, 95, "Teléfono")]
    cc = conciliar_casillas(_tsv(palabras), estado + avisos)
    assert [c.marcada for c in cc] == [False, True, False, True, True]          # 3 + 2, no 8 + 5
    lineas, *_ = lineas_de_tsv(_tsv(palabras), casillas=cc)
    assert [x.texto for x in lineas] == ["Estado civil: [ ] Soltero [X] Casado [ ] Viudo",
                                         "Avisos: [X] Correo [X] Teléfono"]
    _, campos = casillas_y_campos(lineas, 1)
    assert [(c["etiqueta"], c["marcada"], c["grupo"]) for c in campos] == [
        ("Soltero", False, "Estado civil"), ("Casado", True, "Estado civil"), ("Viudo", False, "Estado civil"),
        ("Correo", True, "Avisos"), ("Teléfono", True, "Avisos")]
    verdad = [{"etiqueta": e, "marcada": m, "x": (x + LADO / 2) / 1400, "y": (y + LADO / 2) / 500}
              for e, m, x, y in (("Soltero", False, 300, 200), ("Casado", True, 500, 200), ("Viudo", False, 700, 200),
                                 ("Correo", True, 300, 300), ("Teléfono", True, 500, 300))]
    k = fs.puntuar_casillas(verdad, campos)["cuenta"]
    assert (k["acierto"], k["invencion"], k["estado_erroneo"], k["omision"]) == (5, 0, 0, 0)
    # Un ☒ leído en el recuadro vacío de «Viudo» contradice la tinta: dudosa, sin [X], y «Viudo» no pasa a otra.
    contra = [p if p[6] != "☐" else (*p[:6], "☒") for p in palabras]
    cc = conciliar_casillas(_tsv(contra), estado)
    assert [(c.marcada, c.regla) for c in cc] == [(False, "sin_tinta"), (True, "tinta_marcada"),
                                                  (None, "glifo_contradice")]
    lineas, *_ = lineas_de_tsv(_tsv(contra), casillas=cc)
    assert lineas[0].texto == "Estado civil: [ ] Soltero [X] Casado Viudo"
    _, campos = casillas_y_campos(lineas[:1], 1)
    assert [(c["etiqueta"], c["marcada"]) for c in campos] == [("Soltero", False), ("Casado", True)]
    k = fs.puntuar_casillas(verdad[:3], campos)["cuenta"]
    assert (k["acierto"], k["omision"], k["invencion"], k["estado_erroneo"]) == (2, 1, 0, 0)
    # Etiqueta delante de su casilla («Avisos: Sí [X] No [ ]»): el título no es etiqueta y «No» va a la casilla más
    # cercana (la de su derecha), no a la de su izquierda.
    from s9k_integracion.ocr import casillas_por_posicion

    def t(texto, x, w):
        return (texto, 0.9, Caja(x / 1400, 400 / 500, w / 1400, 32 / 500), True, "t")
    grupo = [t("Avisos:", 100, 100), t("Sí", 260, 40), ("[X]", 0.0, caja(306, 395), False, "c"), t("No", 400, 40),
             ("[ ]", 0.0, caja(446, 395), False, "c")]
    assert [e[0] for e in casillas_por_posicion(grupo)] == ["Sí", "No"]
    # Contornos del mismo recuadro que dicen estados distintos: dudosa, nunca [X].
    cc = conciliar_casillas(_tsv([]), recuadro(300, 200, True, (0,)) + recuadro(300, 200, False, (5,)))
    assert [(c.marcada, c.regla) for c in cc] == [(None, "contornos_contradicen")]
    # La medición por posición: una casilla leída de más entre dos no desplaza a la siguiente.
    linea = {"x": 0.05, "y": 0.4, "w": 0.6, "h": 0.084}
    leidas = [{"tipo": "casilla", "marcada": m, "etiqueta": None, "caja": linea,
               "caja_casilla": {"x": x / 1400, "y": 0.4, "w": LADO / 1400, "h": LADO / 500}}
              for x, m in ((300, False), (400, True), (500, True), (700, False))]
    k = fs.puntuar_casillas(verdad[:3], leidas)["cuenta"]
    assert (k["acierto"], k["invencion_marcada"], k["estado_erroneo"], k["omision"]) == (3, 1, 0, 0)


def test_sin_etiqueta_o_en_lectura_dudosa_no_se_afirma_y_solo_cuenta_la_palabra_que_entra():
    """Un recuadro sin etiqueta propia (suelto, icono, contorno fantasma) no se escribe; en una lectura dudosa no se
    afirma ningún estado. La palabra que toca solo el borde (la etiqueta pegada) no deja dudosa la casilla; la que
    entra en el interior sí, salvo en un recuadro sin tinta si la palabra lleva el borde leído («E]», «[Casado»: es
    el recuadro, [ ]). Una palabra sin borde leído sobre un «recuadro» sin tinta puede ser una letra con panza
    («SOLICITUD» sobre su «O»): dudosa. Mejor omitir que inventar: con tinta y una palabra dentro, dudosa."""
    from s9k_integracion.ocr import CasillaDibujada, casillas_en_lineas

    def caja(x, y):
        return Caja(x / 1400, y / 500, LADO / 1400, LADO / 500)

    def cas(x, y, marcada):
        return CasillaDibujada(caja(x, y), marcada, 0.45 if marcada else 0.0, 0,
                               "tinta_marcada" if marcada else "sin_tinta")
    suelta, con_etiqueta = cas(900, 100, True), cas(300, 300, False)    # no alineadas
    for conf, esperado, texto in ((95, [(None, "sin_etiqueta"), (False, "sin_tinta")], ["[ ] Correo"]),
                                  (50, [(None, "sin_etiqueta"), (None, "pagina_dudosa")], ["Correo"])):
        cc, (lineas, *_) = casillas_en_lineas(_tsv([(2, 360, 305, 100, 32, conf, "Correo")]), [suelta, con_etiqueta])
        assert [(c.marcada, c.regla) for c in cc] == esperado, conf
        assert [x.texto for x in lineas] == texto, conf
    # Palabra que toca: solo el borde / pegada con el borde leído a un vacío / pegada a uno con tinta / un dígito
    # dentro / una letra con panza tomada por recuadro (sin borde leído) / el recuadro leído «E]».
    cs = [cas(300, 200, False), cas(500, 200, True), cas(700, 200, False), cas(900, 200, False),
          cas(1100, 200, False), cas(1300, 200, False)]
    tsv = _tsv([(1, 334, 205, 110, 32, 95, "Soltero"), (1, 502, 205, 118, 32, 95, "XViudo"),
                (1, 702, 205, 118, 32, 95, "[Casado"), (1, 905, 205, 30, 32, 95, "7"),
                (1, 1060, 202, 160, 40, 95, "SOLICITUD"), (1, 1302, 203, 40, 36, 95, "E]")])
    cc = conciliar_casillas(tsv, cs)
    assert [(c.marcada, c.regla) for c in cc] == [(False, "sin_tinta"), (None, "palabra_toca"), (False, "sin_tinta"),
                                                  (None, "palabra_toca"), (None, "palabra_toca"), (False, "sin_tinta")]
    assert cc[0].toca == "Soltero" and cc[2].toca == "[Casado" and cc[5].toca == "E]"
    # Lo leído del recuadro vacío («E]») no queda en el texto; lo de la casilla dudosa sí.
    texto = " ".join(x.texto for x in lineas_de_tsv(tsv, casillas=cc)[0])
    assert "E]" not in texto and "SOLICITUD" in texto and "7" in texto


def test_la_duda_de_una_casilla_con_tinta_alcanza_a_su_grupo():
    """Pasada final de `casillas_en_lineas`: una casilla con tinta, o que era [X], que acaba dudosa deja dudoso su
    grupo (fila y columna), y una [X] que cae así, el suyo, hasta que no cambie nada: ningún grupo sale con «[ ]» y
    la elegida callada. Las dudosas solo por su grupo no se leen aparte como recuadros con contenido."""
    from dataclasses import replace

    from s9k_integracion import ocr
    from s9k_integracion.ocr import CasillaDibujada, casillas_en_lineas

    def cas(x, y, marcada, tinta, regla):
        return CasillaDibujada(Caja(x / 1400, y / 500, LADO / 1400, LADO / 500), marcada, tinta, 0, regla)

    def mira(cs, sin_texto=()):
        filas = sorted({round(c.caja.y * 500) for c in cs})
        tsv = _tsv([(k + 1, round(c.caja.x * 1400) + 60, y + 5, 80, 32, 95, f"Op{k}{j}")
                    for k, y in enumerate(filas)
                    for j, c in enumerate(c for c in cs if round(c.caja.y * 500) == y) if c not in sin_texto])
        cc, (lineas, *_) = casillas_en_lineas(tsv, cs)
        return ({(round(c.caja.x * 1400), round(c.caja.y * 500)): (c.marcada, c.regla) for c in cc},
                sum(x.texto.count("[ ]") for x in lineas))
    # Matriz: fila 1 columna 2 rellena (descartada; su fila y su columna, `grupo_con_rellena`) y fila 3 columna 2
    # marcada (dudosa por la columna): la fila 3 no sale «[ ]» con su [X] callada.
    vacia, rell = (False, 0.0, "sin_tinta"), (None, 0.0, "grupo_con_rellena")
    matriz = [cas(300, 60, *rell), cas(700, 60, *rell),
              cas(300, 160, *vacia), cas(500, 160, *rell), cas(700, 160, *vacia),
              cas(300, 260, *vacia), cas(500, 260, None, 0.45, "grupo_con_rellena"), cas(700, 260, *vacia)]
    estados, en_blanco = mira(matriz)
    assert [estados[(x, 260)] for x in (300, 700)] == [(None, "grupo_dudoso")] * 2
    assert [estados[(x, 160)] for x in (300, 700)] == [(False, "sin_tinta")] * 2 and en_blanco == 2
    # Una [X] vetada por la letra leída (sin tinta: marcada por una marca leída) deja dudosa su fila; la [X] de su
    # fila cae, y con ella su columna (en cascada).
    cascada = [cas(300, 100, None, 0.0, "letra_dudosa"), cas(500, 100, True, 0.45, "tinta_marcada"),
               cas(500, 200, *vacia)]
    estados, en_blanco = mira(cascada)
    assert [estados[k] for k in ((300, 100), (500, 100), (500, 200))] == \
        [(None, "letra_dudosa")] + [(None, "grupo_dudoso")] * 2 and en_blanco == 0
    # Sin freno: dos listas verticales en paralelo; la elegida de la izquierda queda dudosa y una mancha de la misma
    # lista se lee [X]: su «fila» con la otra lista parece completa, pero la [X] cae (y, con ella, su fila).
    paralelas = [cas(300, 100, None, 0.0, "letra_dudosa"), cas(500, 100, *vacia),
                 cas(300, 200, True, 0.45, "tinta_marcada"), cas(500, 200, *vacia)]
    estados, en_blanco = mira(paralelas)
    assert [estados[k] for k in ((500, 100), (300, 200), (500, 200))] == [(None, "grupo_dudoso")] * 3 \
        and en_blanco == 0
    # Lista de cinco con la tercera [X] sin texto leído (queda `sin_etiqueta`): las otras cuatro no salen «[ ]».
    lista = [cas(300, 40 + 60 * k, *((True, 0.45, "tinta_marcada") if k == 2 else vacia)) for k in range(5)]
    estados, en_blanco = mira(lista, sin_texto=[lista[2]])
    assert estados[(300, 160)] == (None, "sin_etiqueta") and en_blanco == 0
    assert [estados[(300, 40 + 60 * k)] for k in (0, 1, 3, 4)] == [(None, "grupo_dudoso")] * 4
    # Cruzada sin tinta, o con un glifo de marca leído que contradice su tinta: lo que pudo ser la marca.
    pudo = [cas(300, 100, None, 0.0, "cruzado_sin_tinta"), cas(500, 100, *vacia),
            cas(900, 300, None, 0.0, "glifo_contradice"), cas(1100, 300, *vacia)]
    estados, en_blanco = mira(pudo)
    assert [estados[(500, 100)], estados[(1100, 300)]] == [(None, "grupo_dudoso")] * 2 and en_blanco == 0
    # En la lectura aparte, una [X] o un [ ] dudosos solo por su grupo no son recuadros con contenido.
    m = object.__new__(ocr.MotorOcr)
    m.config = ocr.ConfigOcr(formularios=True)
    img = np.full((500, 1400), 255, np.uint8)
    for c in cascada:
        _recuadro(img, round(c.caja.x * 1400), round(c.caja.y * 500))
        _aspa(img, round(c.caja.x * 1400), round(c.caja.y * 500))
    m._tsv = lambda ruta, dpi, psm=None, **k: _tsv([(1, 10, 10, 30, 30, 95, "X")], ancho=200, alto=60)
    dudosas = [replace(c, marcada=None, regla="grupo_dudoso") for c in cascada]
    assert m._leer_recuadros(img, DPI, _tsv([]), dudosas, presupuesto=ocr.PresupuestoRecuadros())[2] == []


def test_sin_forma_de_marca_no_hay_x_y_un_marco_con_casillas_dentro_no_es_una_casilla():
    """[X] solo con una marca: aspa, visto o relleno, o una marca leída dentro; la tinta de un dígito o una letra no
    basta (dudosa). Un marco que encierra dos o más recuadros menores no es una casilla: mandan los de dentro."""
    from s9k_integracion.ocr import _forma_de_marca

    # Cada caso dice cuál es y qué devuelve; los fallos se reúnen y se enseñan todos a la vez.
    fallos: list[str] = []

    def mira(caso, obtenido, esperado):
        if obtenido != esperado:
            fallos.append(f"{caso}: da {obtenido!r}, se esperaba {esperado!r}")

    aspa = np.zeros((26, 26), bool)
    for k in range(26):
        aspa[k, max(0, k - 1):k + 2] = True
        aspa[k, max(0, 24 - k):27 - k] = True
    uno = np.zeros((26, 26), bool)
    uno[2:24, 12:15] = True
    yy, xx = np.mgrid[0:26, 0:26]
    cero = np.abs(np.hypot((yy - 13) / 10, (xx - 13) / 6) - 1) < 0.15
    visto = np.zeros((26, 26), bool)
    for k in range(7):
        visto[15 + k, 3 + k:6 + k] = True
    for k in range(20):
        x = int(9 + k * 15 / 19)
        visto[21 - k, x:x + 3] = True
    for caso, m, esperado in (("aspa fina", aspa, "aspa"), ("visto", visto, "visto"),
                              ("relleno", np.ones((26, 26), bool), "relleno"), ("uno fino", uno, None),
                              ("cero fino", cero, None)):
        mira(caso, _forma_de_marca(m), esperado)
    # Un asterisco (aspa con una cruz encima, un icono): cubre las diagonales, pero mucha tinta fuera de ellas.
    asterisco = np.zeros((40, 40), bool)
    for k in range(40):
        asterisco[k, max(0, k - 1):k + 2] = True
        asterisco[k, max(0, 38 - k):41 - k] = True
    asterisco[18:22, :] = True
    asterisco[:, 18:22] = True
    mira("asterisco", _forma_de_marca(asterisco), None)

    # Dígitos de trazo grueso y manchas: cubren las diagonales, pero también los ejes entre ellas; un «1» en negrita
    # con casi la mitad de tinta deja vacíos los lados (no es un relleno). En el interior de un recuadro a 300 ppp
    # (26 px) y a 200 ppp (18 px, todo a escala 18/26).
    def gruesos(lado):
        e = lado / 26
        yy_, xx_ = np.mgrid[0:lado, 0:lado]

        def trazo(y0, x0, y1, x1, g=5):
            y0, x0, y1, x1, g = y0 * e, x0 * e, y1 * e, x1 * e, g * e
            d = np.abs((y1 - y0) * (xx_ - x0) - (x1 - x0) * (yy_ - y0)) / np.hypot(y1 - y0, x1 - x0)
            t = ((yy_ - y0) * (y1 - y0) + (xx_ - x0) * (x1 - x0)) / ((y1 - y0) ** 2 + (x1 - x0) ** 2)
            return (d <= g / 2) & (t >= 0) & (t <= 1)

        def anillo(cy, cx, ry, rx, g=0.35):
            return np.abs(np.hypot((yy_ - cy * e) / (ry * e), (xx_ - cx * e) / (rx * e)) - 1) < g
        out = {"0": anillo(13, 13, 10, 7), "1": trazo(2, 13, 24, 13) | trazo(2, 13, 7, 8),
               "4": trazo(2, 16, 24, 16) | trazo(17, 3, 17, 22) | trazo(2, 16, 17, 3),
               "7": trazo(3, 4, 3, 22) | trazo(3, 22, 24, 9),
               "8": anillo(7, 13, 5, 5, 0.4) | anillo(19, 13, 6, 6, 0.4)}
        q = lado + 1                                # las manchas, sobre un interior de 27 (18+1 a 200 ppp)
        out["mancha"] = np.zeros((q, q), bool)
        out["mancha"][round(4 * e):round(22 * e), round(4 * e):round(20 * e)] = True   # la de la fecha (tinta 0,44)
        out["barra"] = np.zeros((q, q), bool)
        out["barra"][:, round(7 * e):round(20 * e)] = True                            # un «1» en negrita
        return out
    for lado in (26, 18):
        for k, m in gruesos(lado).items():
            mira(f"«{k}» grueso en {lado} px (tinta {m.mean():.2f})", _forma_de_marca(m), None)
    # Un aspa con un marco dentro del recuadro (un icono): ejes vacíos, pero mucha tinta fuera de las diagonales.
    icono = np.zeros((40, 40), bool)
    for k in range(40):
        icono[k, max(0, k - 1):k + 2] = True
        icono[k, max(0, 38 - k):41 - k] = True
    for a_, b_ in ((10, 16), (25, 30)):            # trozos de marco lejos de las diagonales y de los ejes
        icono[0:3, a_:b_] = icono[37:40, a_:b_] = icono[a_:b_, 0:3] = icono[a_:b_, 37:40] = True
    mira("icono con marco", _forma_de_marca(icono), None)
    # Aspas impresas como las del generador (trazo de 1,3 pt en un recuadro de 10 pt, de esquina a esquina a 2 pt del
    # borde), a 300 ppp, con trazo más grueso y a 200 ppp (más pequeña en píxeles): marcadas (ocr11 las perdió). El
    # detector halla el lado de abajo por su primera fila y el de arriba una fila antes (filas engrosadas): la forma
    # se juzga en el interior del recuadro con sus lados reales (a 200 ppp, el otro dejaba fuera el pie del aspa).
    for dpi, lado, trazo_, borde in ((300, 42, 5.4, 4), (300, 42, 6.0, 4), (200, 28, 3.6, 3)):
        img = np.full((200, 300), 255, np.uint8)
        _recuadro(img, 100, 60, lado=lado, grosor=borde)
        m = 2 / 10 * lado
        yy2, xx2 = np.mgrid[0:lado, 0:lado]
        for (y0, x0, y1, x1) in ((m, m, lado - m, lado - m), (lado - m, m, m, lado - m)):
            d = np.abs((y1 - y0) * (xx2 - x0) - (x1 - x0) * (yy2 - y0)) / np.hypot(y1 - y0, x1 - x0)
            t = ((yy2 - y0) * (y1 - y0) + (xx2 - x0) * (x1 - x0)) / ((y1 - y0) ** 2 + (x1 - x0) ** 2)
            img[60:60 + lado, 100:100 + lado][(d <= trazo_ / 2) & (t >= 0) & (t <= 1)] = 0
        cs = casillas_dibujadas(img, dpi)
        mira(f"aspa del generador a {dpi} ppp, trazo {trazo_}", [(c.marcada, c.regla) for c in cs],
             [(True, "tinta_marcada")])
    # La regresión de ocr11: el recuadro detectado más ancho que alto (46×42 con borde de 4: interior 34×38) y el
    # aspa del generador (trazo de 6 px) pegada a un lado. Medidos sobre el interior (a 0,35 de su alto y su ancho
    # desde su centro, la regla de 5237baa1), el eje de arriba y el de abajo caen en sus brazos; sobre la caja de su
    # tinta, ninguno: es un aspa.
    descentrada = np.zeros((34, 38), bool)
    yy3, xx3 = np.mgrid[0:34, 0:38]
    for (y0, x0, y1, x1) in ((3, 8, 30, 35), (30, 8, 3, 35)):
        d = np.abs((y1 - y0) * (xx3 - x0) - (x1 - x0) * (yy3 - y0)) / np.hypot(y1 - y0, x1 - x0)
        t = ((yy3 - y0) * (y1 - y0) + (xx3 - x0) * (x1 - x0)) / ((y1 - y0) ** 2 + (x1 - x0) ** 2)
        descentrada |= (d <= 3) & (t >= 0) & (t <= 1)
    mira("aspa descentrada (interior 34×38)", _forma_de_marca(descentrada), "aspa")
    assert not fallos, "\n".join(fallos)
    # En la imagen: un «1» con tinta de sobra queda dudoso; con una X leída dentro con confianza, marcado por lo
    # leído (y luego comprobado aparte, en la prueba de los recuadros); sin confianza, no.
    img = np.full((400, 600), 255, np.uint8)
    _recuadro(img, 100, 100)
    img[110:133, 119:123] = 0
    cs = casillas_dibujadas(img, DPI)
    assert [(c.marcada, c.regla) for c in cs] == [(None, "tinta_sin_forma")]
    assert [(c.marcada, c.regla) for c in conciliar_casillas(_tsv([], ancho=600, alto=400), cs)] == [
        (None, "tinta_sin_forma")]
    for conf, esperado in ((60, (None, "tinta_sin_forma")), (95, (True, "marca_leida"))):
        leida = _tsv([(1, 110, 108, 22, 26, conf, "X")], ancho=600, alto=400)
        assert [(c.marcada, c.regla) for c in conciliar_casillas(leida, cs)] == [esperado], conf
    # Un marco de 8 mm con dos casillas dentro (una marcada): las dos casillas, no el marco.
    img = np.full((300, 400), 255, np.uint8)
    _recuadro(img, 100, 100, lado=94)
    _recuadro(img, 104, 130, lado=34)
    _aspa(img, 104, 130, lado=34)
    _recuadro(img, 156, 130, lado=34)
    cs = casillas_dibujadas(img, DPI)
    assert [(c.marcada, round(c.caja.x * 400)) for c in cs] == [(True, 104), (False, 156)]
    # Lo mismo sobre la lista (cajas ya halladas): el marco se quita.
    from s9k_integracion.ocr import CasillaDibujada
    marco = CasillaDibujada(Caja(100 / 400, 100 / 300, 94 / 400, 94 / 300), True, 0.2, 0, "tinta_marcada")
    assert [round(c.caja.x * 400) for c in conciliar_casillas(_tsv([], ancho=400, alto=300), [marco, *cs])] == \
        [104, 156]


def test_recuadros_con_contenido_sin_leer_se_cuentan_y_se_avisa():
    """Dígitos en recuadros (un peine) que Tesseract no leyó: se cuentan y la página avisa; no se inventa nada. Lo
    leído dentro los da por leídos; una casilla escrita no cuenta (su contenido es su [X]) salvo sin formularios
    (`todas`), donde ninguna se escribe."""
    from s9k_integracion.documentos import _marcar_dudosas
    from s9k_integracion.ocr import recuadros_sin_leer

    img = np.full((400, 1400), 255, np.uint8)
    xs = [100 + k * (LADO + 10) for k in range(4)]
    for x in xs:                                   # un dígito (una mancha) en cada recuadro del peine
        _recuadro(img, x, 100)
        img[112:130, x + 14:x + 28] = 0
    _recuadro(img, 600, 250)                       # casilla vacía
    _recuadro(img, 900, 250)                       # casilla marcada
    _aspa(img, 900, 250)
    cs = casillas_dibujadas(img, DPI)
    assert [c.marcada for c in cs] == [False, True] and len(cs.quitadas) == 4
    vacio = _tsv([], ancho=1400, alto=400)
    assert recuadros_sin_leer(vacio, cs) == 4 and recuadros_sin_leer(vacio, cs, todas=True) == 5
    leidos = _tsv([(1, x + 12, 110, 20, 24, 80, "1") for x in xs[:2]], ancho=1400, alto=400)
    assert recuadros_sin_leer(leidos, cs) == 2
    _, _, avisos = _marcar_dudosas([], {1: {"recuadros_sin_leer": 2}, 2: {"recuadros_sin_leer": 0}})
    (aviso,) = [a for a in avisos if a["code"] == "recuadros_sin_leer"]
    assert aviso["pagina"] == 1 and "2 recuadros" in aviso["message_es"]


def test_un_recuadro_cruzado_por_la_marca_se_ve_y_si_falta_uno_en_la_fila_no_se_da_por_contestada():
    """Una marca a mano que se sale del recuadro alarga sus lados: el recuadro se sigue viendo y no se da por vacío.
    En una fila de recuadros a paso regular, si falta uno (sus lados de arriba y abajo y tinta dentro, sin lados
    verticales: no se vio), ninguno de la fila se escribe y se avisa."""
    img = np.full((200, 600), 255, np.uint8)
    _recuadro(img, 100, 60)
    _aspa(img, 100, 60)
    yy, xx = np.mgrid[0:200, 0:600]
    (y0, x0), (y1, x1) = (60 + 8, 100 + LADO - 16), (60 - 6, 100 + LADO + 20)   # sale por arriba a la derecha
    d = np.abs((y1 - y0) * (xx - x0) - (x1 - x0) * (yy - y0)) / np.hypot(y1 - y0, x1 - x0)
    t = ((yy - y0) * (y1 - y0) + (xx - x0) * (x1 - x0)) / ((y1 - y0) ** 2 + (x1 - x0) ** 2)
    img[(d <= 3) & (t >= 0) & (t <= 1)] = 0
    cs = casillas_dibujadas(img, DPI)
    assert len(cs) == 1 and cs[0].marcada is not False, [(c.caja, c.marcada, c.regla) for c in cs]
    assert abs(cs[0].caja.x * 600 - 100) <= 2 and abs(cs[0].caja.w * 600 - LADO) <= 3
    # Un trazo que solo cruza una esquina (nada dentro): hallado con holgura, no es «[ ]»: dudosa.
    img = np.full((200, 600), 255, np.uint8)
    _recuadro(img, 100, 60)
    (y0, x0), (y1, x1) = (52, 128), (68, 152)
    d = np.abs((y1 - y0) * (xx - x0) - (x1 - x0) * (yy - y0)) / np.hypot(y1 - y0, x1 - x0)
    t = ((yy - y0) * (y1 - y0) + (xx - x0) * (x1 - x0)) / ((y1 - y0) ** 2 + (x1 - x0) ** 2)
    img[(d <= 3) & (t >= 0) & (t <= 1)] = 0
    assert [(c.marcada, c.regla) for c in casillas_dibujadas(img, DPI)] == [(None, "cruzado_sin_tinta")]
    # Fila de cuatro a paso 100: la tercera sin lados verticales (no se ve) y con un aspa.
    img = np.full((200, 600), 255, np.uint8)
    for k in (0, 1, 3):
        _recuadro(img, 50 + 100 * k, 60)
    img[60:63, 250:250 + LADO] = 0
    img[60 + LADO - 3:60 + LADO, 250:250 + LADO] = 0
    _aspa(img, 250, 60)
    cs = casillas_dibujadas(img, DPI)
    assert [(_px(c.caja.x * 600), c.marcada, c.regla) for c in cs] == [
        (50, None, "fila_sin_recuadro"), (150, None, "fila_sin_recuadro"), (350, None, "fila_sin_recuadro")]
    assert cs.descartadas == {"falta_recuadro": 1}
    # Sin recuadro donde iría (papel, o una etiqueta sin lados): la fila es la que es.
    img[55:110, 245:300] = 255
    assert [c.regla for c in casillas_dibujadas(img, DPI)] == ["sin_tinta"] * 3
    img[70:90, 262:272] = 0
    r = casillas_dibujadas(img, DPI)
    assert [c.regla for c in r] == ["sin_tinta"] * 3 and not r.descartadas
    # Sin paso ni tres vistos («Sí [ ] No [aspa que no se vio]»): junto a la etiqueta «No», sin recuadro visto a su
    # lado, la imagen tiene lados de arriba y abajo con tinta dentro: falta uno, la fila no se da por contestada.
    from s9k_integracion.ocr import falta_recuadro_junto_a_etiqueta
    img = np.full((200, 600), 255, np.uint8)
    _recuadro(img, 100, 60)
    img[60:63, 260:260 + LADO] = 0
    img[60 + LADO - 3:60 + LADO, 260:260 + LADO] = 0
    _aspa(img, 260, 60)
    cs = casillas_dibujadas(img, DPI)
    assert [c.regla for c in cs] == ["sin_tinta"]
    tsv = _tsv([(1, 150, 70, 40, 25, 95, "Sí"), (1, 310, 70, 40, 25, 95, "No")], ancho=600, alto=200)
    r = falta_recuadro_junto_a_etiqueta(img, tsv, cs)
    assert [(c.marcada, c.regla) for c in r] == [(None, "fila_sin_recuadro")] and r.descartadas == {"falta_recuadro": 1}
    # La etiqueta lejos de todo recuadro (o sin nada con lados a su lado): la fila es la que es.
    lejos = _tsv([(1, 150, 70, 40, 25, 95, "Sí"), (1, 450, 70, 40, 25, 95, "No")], ancho=600, alto=200)
    assert [c.regla for c in falta_recuadro_junto_a_etiqueta(img, lejos, cs)] == ["sin_tinta"]
    # Con un lado vertical y la línea que acaba en él, aunque por el otro lado siga: falta.
    img_v = np.full((200, 600), 255, np.uint8)
    _recuadro(img_v, 100, 60)
    img_v[60:63, 260:340] = 0
    img_v[60 + LADO - 3:60 + LADO, 260:340] = 0
    img_v[60:60 + LADO, 260:263] = 0
    _aspa(img_v, 260, 60)
    cs_v = casillas_dibujadas(img_v, DPI)
    assert [c.regla for c in falta_recuadro_junto_a_etiqueta(img_v, tsv, cs_v)] == ["fila_sin_recuadro"]
    # Un renglón de tabla de altura parecida (líneas que siguen, sin lados que acaben) junto a una palabra no es
    # un recuadro que falta.
    tabla = np.full((200, 600), 255, np.uint8)
    _recuadro(tabla, 100, 60)
    tabla[60:63, 220:580] = 0
    tabla[60 + LADO - 3:60 + LADO, 220:580] = 0
    for xv in (220, 400, 577):
        tabla[60:60 + LADO, xv:xv + 3] = 0
    tabla[72:90, 240:300] = 0                       # «Lunes»
    tabla[72:90, 318:338] = 0                       # «12»
    cs_t = casillas_dibujadas(tabla, DPI)
    celda = _tsv([(1, 150, 70, 40, 25, 95, "Sí"), (1, 240, 70, 60, 25, 95, "Lunes"), (1, 318, 70, 20, 25, 95, "12")],
                 ancho=600, alto=200)
    assert [c.regla for c in falta_recuadro_junto_a_etiqueta(tabla, celda, cs_t)] == ["sin_tinta"]
    # Todo su renglón: una casilla lejos, en la misma fila y sin otra en medio, es del grupo.
    ancha = np.full((200, 900), 255, np.uint8)
    ancha[:, :600] = img
    _recuadro(ancha, 800, 60)
    cs_a = casillas_dibujadas(ancha, DPI)
    tsv_a = _tsv([(1, 150, 70, 40, 25, 95, "Sí"), (1, 310, 70, 40, 25, 95, "No"), (1, 850, 70, 30, 25, 95, "Tal")],
                 ancho=900, alto=200)
    assert [(_px(c.caja.x * 900), c.regla) for c in falta_recuadro_junto_a_etiqueta(ancha, tsv_a, cs_a)] == [
        (100, "fila_sin_recuadro"), (800, "fila_sin_recuadro")]
    # «Sí [ ] … No» con el del «No» tachado y no visto, a más de `GRUPO_PASO_MAX` lados: también falta. Con otra
    # casilla (de otro tamaño) en medio, el «No» ya no es de su renglón.
    lejos = np.full((200, 900), 255, np.uint8)
    _recuadro(lejos, 50, 60)
    lejos[60:63, 600:600 + LADO] = 0
    lejos[60 + LADO - 3:60 + LADO, 600:600 + LADO] = 0
    _aspa(lejos, 600, 60)
    tsv_l = _tsv([(1, 100, 70, 40, 25, 95, "Sí"), (1, 650, 70, 40, 25, 95, "No")], ancho=900, alto=200)
    r = falta_recuadro_junto_a_etiqueta(lejos, tsv_l, casillas_dibujadas(lejos, DPI))
    assert [(_px(c.caja.x * 900), c.regla) for c in r] == [(50, "fila_sin_recuadro")]
    _recuadro(lejos, 300, 50, lado=60)
    r = falta_recuadro_junto_a_etiqueta(lejos, tsv_l, casillas_dibujadas(lejos, DPI))
    assert {_px(c.caja.x * 900): c.regla for c in r}[50] == "sin_tinta"
    # El que falta a la IZQUIERDA del grupo («☒ No  [ ] Sí … [ ] Tal», sin otra casilla en medio): el renglón entero
    # es el grupo, también la casilla lejana, que por sí sola no llega al «No» (la de «Sí» le queda en medio).
    # Con una casilla de otro tamaño entre «Sí» y «Tal», solo el grupo de «Sí».
    izq = np.full((200, 900), 255, np.uint8)
    izq[60:63, 30:30 + LADO] = 0
    izq[60 + LADO - 3:60 + LADO, 30:30 + LADO] = 0
    _aspa(izq, 30, 60)
    _recuadro(izq, 200, 60)
    _recuadro(izq, 800, 60)
    tsv_i = _tsv([(1, 80, 70, 40, 25, 95, "No"), (1, 250, 70, 40, 25, 95, "Sí"), (1, 850, 70, 30, 25, 95, "Tal")],
                 ancho=900, alto=200)
    r = falta_recuadro_junto_a_etiqueta(izq, tsv_i, casillas_dibujadas(izq, DPI))
    assert {_px(c.caja.x * 900): c.regla for c in r} == {200: "fila_sin_recuadro", 800: "fila_sin_recuadro"}
    _recuadro(izq, 400, 50, lado=60)
    r = falta_recuadro_junto_a_etiqueta(izq, tsv_i, casillas_dibujadas(izq, DPI))
    assert {_px(c.caja.x * 900): c.regla for c in r} == {200: "fila_sin_recuadro", 400: "sin_tinta",
                                                         800: "sin_tinta"}
    # El relleno (la opción elegida rellena o con un aspa gruesa) se descarta, y su grupo alineado, en fila o en
    # columna, queda dudoso: las demás no salen «[ ]».
    for en_fila in (True, False):
        img = np.full((200, 400), 255, np.uint8)
        for k in range(3):
            x, y = (50 + 100 * k, 60) if en_fila else (100, 10 + 60 * k)
            _recuadro(img, x, y)
            if k == 1:
                img[y:y + LADO, x:x + LADO] = 0
        r = casillas_dibujadas(img, DPI)
        assert [(c.marcada, c.regla) for c in r] == [(None, "grupo_con_rellena")] * 2, en_fila
        assert r.descartadas == {"rellena": 1}
    # «Sí [ ] … No [relleno]» más separados que `GRUPO_PASO_MAX` lados, en su renglón y sin otra casilla en medio:
    # en la imagen no se distingue de una viñeta «■»; se avisa. Con palabras a la izquierda del relleno no es una
    # viñeta (que abre el renglón): el grupo de su renglón queda dudoso. Con otra casilla (de otro tamaño) en medio,
    # ni el aviso.
    img = np.full((200, 700), 255, np.uint8)
    _recuadro(img, 50, 60)
    _recuadro(img, 550, 60)
    img[60:60 + LADO, 550:550 + LADO] = 0
    r = casillas_dibujadas(img, DPI)
    assert [(_px(c.caja.x * 700), c.regla) for c in r] == [(50, "sin_tinta")]
    assert r.descartadas == {"rellena": 1, "relleno_en_su_renglon": 1}
    sino = _tsv([(1, 5, 70, 40, 25, 95, "Sí"), (1, 500, 70, 40, 25, 95, "No")], ancho=700, alto=200)
    r2 = falta_recuadro_junto_a_etiqueta(img, sino, r)
    assert [(c.marcada, c.regla) for c in r2] == [(None, "grupo_con_rellena")] and r2.descartadas == {"rellena": 1}
    # Con cifras («1 [ ] … 5 [■]») y con la etiqueta leída pegada al relleno en una pieza («No■»), también.
    for palabras in ([(1, 5, 70, 20, 25, 95, "1"), (1, 510, 70, 20, 25, 95, "5")],
                     [(1, 500, 70, 92, 25, 95, "No■")]):
        r2 = falta_recuadro_junto_a_etiqueta(img, _tsv(palabras, ancho=700, alto=200), r)
        assert [(c.marcada, c.regla) for c in r2] == [(None, "grupo_con_rellena")], palabras
    vineta = np.full((200, 700), 255, np.uint8)            # «■ Uno … Dos [ ]»: la viñeta abre el renglón
    vineta[60:60 + LADO, 50:50 + LADO] = 0
    _recuadro(vineta, 550, 60)
    rv = casillas_dibujadas(vineta, DPI)
    uno_dos = _tsv([(1, 100, 70, 40, 25, 95, "Uno"), (1, 500, 70, 40, 25, 95, "Dos")], ancho=700, alto=200)
    rv = falta_recuadro_junto_a_etiqueta(vineta, uno_dos, rv)
    assert [(c.marcada, c.regla) for c in rv] == [(False, "sin_tinta")]
    assert rv.descartadas == {"rellena": 1, "relleno_en_su_renglon": 1}
    # La misma cuenta que el aviso: un relleno con palabras a su izquierda cuyas casillas lejanas ya son del grupo
    # de OTRO relleno («No [■] … [ ][■]») no avisó, así que no descuenta el aviso de la viñeta de otra línea.
    dos = np.full((300, 700), 255, np.uint8)
    dos[60:60 + LADO, 50:50 + LADO] = 0
    _recuadro(dos, 550, 60)
    dos[60:60 + LADO, 650:650 + LADO] = 0
    dos[200:200 + LADO, 50:50 + LADO] = 0                   # «■ Uno … [ ]», otra línea
    _recuadro(dos, 550, 200)
    rd = casillas_dibujadas(dos, DPI)
    assert rd.descartadas == {"rellena": 3, "relleno_en_su_renglon": 1}
    lineas_d = _tsv([(1, 5, 70, 35, 25, 95, "No"), (2, 100, 210, 40, 25, 95, "Uno")], ancho=700, alto=300)
    rd = falta_recuadro_junto_a_etiqueta(dos, lineas_d, rd)
    assert sorted((_px(c.caja.y * 300), c.regla) for c in rd) == [(60, "grupo_con_rellena"), (200, "sin_tinta")]
    assert rd.descartadas == {"rellena": 3, "relleno_en_su_renglon": 1}
    _recuadro(img, 280, 50, lado=60)
    r = casillas_dibujadas(img, DPI)
    assert sorted((_px(c.caja.x * 700), c.regla) for c in r) == [(50, "sin_tinta"), (280, "sin_tinta")]
    assert r.descartadas == {"rellena": 1}
    # El que falta, el último de una fila o de una columna (a un paso): toda la fila o la columna, dudosa.
    for en_fila in (True, False):
        img = np.full((200, 500), 255, np.uint8)
        pos = [(50 + 100 * k, 60) for k in range(4)] if en_fila else [(100, 10 + 60 * k) for k in range(3)]
        for x, y in pos[:-1]:
            _recuadro(img, x, y)
        x, y = pos[-1]
        img[y:y + 3, x:x + LADO] = 0
        img[y + LADO - 3:y + LADO, x:x + LADO] = 0
        _aspa(img, x, y)
        r = casillas_dibujadas(img, DPI)
        assert [c.regla for c in r] == ["fila_sin_recuadro"] * (len(pos) - 1), en_fila
        assert r.descartadas == {"falta_recuadro": 1}, en_fila


def test_un_recuadro_que_no_se_ve_deja_fuera_el_numero(monkeypatch):
    """Si el detector no ve un recuadro, el número quedaría incompleto: entre dos trozos de una fila donde cabe un
    recuadro sin separador leído, ninguno entra; un trozo con, a su paso, un recuadro con tinta que no se vio,
    tampoco."""
    from dataclasses import replace

    from s9k_integracion import ocr
    from s9k_integracion.ocr import CasillaDibujada

    def caja(x, w=LADO):
        return Caja(x / 600, 60 / 200, w / 600, LADO / 200)
    img = np.full((200, 600), 255, np.uint8)
    pagina = _tsv([], ancho=600, alto=200)
    # Dos trozos con hueco de un recuadro: sin separador leído, los dos fuera; con «/» leído, nada que decir.
    dos = [caja(100), caja(200)]
    assert ocr._junto_a_recuadro_sin_ver(img, pagina, None, dos, [[], []]) == {0, 1}
    barra = _tsv([(1, 155, 70, 20, 25, 90, "/")], ancho=600, alto=200)
    assert ocr._junto_a_recuadro_sin_ver(img, barra, None, dos, [[], []]) == set()
    # Una etiqueta leída en el hueco («Mes»): dos grupos, no un número roto; ni dos trozos lejanos.
    mes = _tsv([(1, 150, 70, 40, 25, 90, "Mes")], ancho=600, alto=200)
    assert ocr._junto_a_recuadro_sin_ver(img, mes, None, dos, [[], []]) == set()
    assert ocr._junto_a_recuadro_sin_ver(img, pagina, None, [caja(100), caja(400)], [[], []]) == set()
    # Un separador leído sin confianza no separa; y si en el hueco se ve un recuadro con tinta (lados de arriba y
    # abajo, «2 8 [5] 1 3» con el 5 sin ver), no entra ninguno aunque encima se lea «El» con confianza.
    flojo = _tsv([(1, 155, 70, 20, 25, 40, "/")], ancho=600, alto=200)
    assert ocr._junto_a_recuadro_sin_ver(img, flojo, None, dos, [[], []]) == {0, 1}
    con_cinco = img.copy()
    con_cinco[60:63, 150:192] = 0
    con_cinco[99:102, 150:192] = 0
    el = _tsv([(1, 152, 70, 36, 25, 95, "El")], ancho=600, alto=200)
    assert ocr._junto_a_recuadro_sin_ver(img, el, None, dos, [[], []]) == set()
    assert ocr._junto_a_recuadro_sin_ver(con_cinco, el, None, dos, [[], []]) == {0, 1}    # vacío: bastan sus lados
    con_cinco[72:90, 164:178] = 0
    assert ocr._junto_a_recuadro_sin_ver(con_cinco, el, None, dos, [[], []]) == {0, 1}
    # Un trozo de dos recuadros (paso 52) y, a su paso, un recuadro sin lados verticales con un dígito dentro.
    for x in (100, 152):
        _recuadro(img, x, 60)
        img[72:90, x + 14:x + 28] = 0
    recs = [CasillaDibujada(caja(x), None, 0.3) for x in (100, 152)]
    assert ocr._junto_a_recuadro_sin_ver(img, pagina, None, [caja(100, 94)], [recs]) == set()
    img[60:63, 204:204 + LADO] = 0
    img[60 + LADO - 3:60 + LADO, 204:204 + LADO] = 0
    img[72:90, 218:232] = 0
    assert ocr._junto_a_recuadro_sin_ver(img, pagina, None, [caja(100, 94)], [recs]) == {0}
    # En la lectura aparte: «28» leído con confianza no entra.
    m = object.__new__(ocr.MotorOcr)
    m.config = ocr.ConfigOcr(formularios=True)
    m._tsv = lambda ruta, dpi, psm=None, **k: _tsv([(1, 10, 10, 30, 30, 95, "28")], ancho=200, alto=60)
    cs = [replace(c, marcada=None) for c in casillas_dibujadas(img, DPI)]     # dudosas: pasan por la lectura
    assert len(cs) == 2
    _, leidos, tiras, _ = m._leer_recuadros(img, DPI, pagina, cs, presupuesto=ocr.PresupuestoRecuadros())
    assert (leidos, [(t.get("entra"), t["motivo"]) for t in tiras]) == (0, [(None, "recuadro_sin_ver")])


def test_recuadros_con_contenido_se_leen_aparte_y_solo_entra_lo_seguro(tmp_path, monkeypatch):
    """Los dígitos de un código o una fecha en recuadros, que Tesseract no lee (o lee como «|2|8|») en la página, se
    leen aparte: el interior de cada recuadro con tinta sin su borde, en una tira por grupo de recuadros seguidos,
    libre y con solo cifras. Solo entra lo seguro: tantos caracteres como recuadros, sin ambiguos en la libre o con
    la de cifras coincidente salvo letras que se leen por cifras (nunca una letra clara convertida en cifra), con
    confianza. Entra en la línea de su etiqueta, en su orden, con el separador leído entre tiras, en lugar de lo
    que Tesseract leyó encima; si no, el aviso se queda. Con y sin formularios; cada tira, con su diagnóstico."""
    import contextlib
    import subprocess
    from dataclasses import replace

    from s9k_integracion import ocr
    from s9k_integracion.ocr import aceptar_lectura_recuadros, filas_de_recuadros, tira_de_recuadros, tsv_con_recuadros
    from s9k_integracion.paginas_pdf import PAGINA_ENTERA

    def peine(vacio):
        dibujo = np.full((200, 600), 255, np.uint8)
        for k, x in enumerate(xs):
            _recuadro(dibujo, x, 60)
            if k != vacio:
                dibujo[72:90, x + 14:x + 28] = 0
        return dibujo
    xs = [100 + k * (LADO + 10) for k in range(4)]
    img = peine(3)                                 # «2 8 0 _»: un peine con el último recuadro vacío
    cs = casillas_dibujadas(img, DPI)
    assert len(cs.quitadas) == 4
    # La tira: los tres con tinta, sin borde (solo la tinta de los dígitos), el vacío fuera.
    tira, n = tira_de_recuadros(img, cs.quitadas)
    assert n == 3 and int((tira < 128).sum()) == 3 * 18 * 14
    # Tiras: recuadros seguidos; uno a un lado de distancia (otro grupo de una fecha) es otra.
    otro = replace(cs.quitadas[0], caja=replace(cs.quitadas[0].caja, x=(xs[3] + 2 * LADO) / 600))
    assert [len(f) for f in filas_de_recuadros([otro, *reversed(cs.quitadas)])] == [4, 1]
    # Trozos de una fila (día, mes, año): si uno no se acepta, o entre dos hay una tira vacía, no entra ninguno;
    # una vacía a un lado no cuenta, ni un trozo rechazado en otra fila.
    t1, t2, t3 = Caja(0.1, 0.3, 0.1, 0.05), Caja(0.25, 0.3, 0.1, 0.05), Caja(0.4, 0.3, 0.1, 0.05)
    abajo = Caja(0.1, 0.6, 0.1, 0.05)
    assert ocr._filas_incompletas([t1, t3, abajo], [True, True, False]) == [False, False, False]
    assert ocr._filas_incompletas([t1, t2, t3], [True, False, True]) == [True, True, True]
    assert ocr._filas_incompletas([t1, t3], [True, True], [t2]) == [True, True]
    assert ocr._filas_incompletas([t1, t2], [True, True], [t3, abajo]) == [False, False]

    def tsv_tira(*palabras):
        return _tsv([(1, 10 + 40 * i, 10, 30, 30, conf, t) for i, (t, conf) in enumerate(palabras)])
    casos = [((("280", 93),), None, 3, ("280", 0.93, None)),
             ((("28", 93), ("0", 90)), None, 3, ("280", 0.9, None)),
             ((("7", 95),), None, 1, ("7", 0.95, None)),
             ((("2O0", 93),), (("200", 92),), 3, ("200", 0.92, None)),        # O por 0: la de cifras coincide
             ((("O", 90),), (("0", 95),), 1, ("0", 0.95, None)),
             ((("2CO", 93),), (("200", 92),), 3, (None, 0.93, "letra")),       # una letra clara no se cambia
             ((("A", 95),), (("4", 95),), 1, (None, 0.95, "letra")),
             ((("12O4SSS", 95),), (("1204555", 95),), 7, (None, 0.95, "letra")),   # demasiadas: son letras
             ((("280", 70),), (("280", 72),), 3, (None, 0.72, "confianza")),
             ((("28", 93),), (("280", 93),), 3, (None, 0.93, "caracteres"))]
    for libre, cifras, k, esperado in casos:
        assert aceptar_lectura_recuadros(tsv_tira(*libre), tsv_tira(*cifras) if cifras else None, k) == esperado, \
            libre
    assert aceptar_lectura_recuadros(_tsv([]), None, 2) == (None, 0.0, "sin_lectura")
    # En el TSV: «Fecha» y lo que Tesseract leyó sobre día y mes («|1|2|/|0|3|») salen por «12», «/» y «03», en la
    # línea de la etiqueta y en su orden; lo de otra línea no se toca.
    fecha = _tsv([(1, 5, 68, 40, 25, 95, "Fecha"), (1, 100, 62, 200, 40, 40, "|1|2|/|0|3|"),
                  (2, 5, 150, 40, 25, 95, "Firma")], ancho=600, alto=200)
    dia, mes = Caja(100 / 600, 60 / 200, 94 / 600, 42 / 200), Caja(226 / 600, 60 / 200, 94 / 600, 42 / 200)
    nuevo, encima = tsv_con_recuadros(fecha, [(mes, "03", 0.95), (dia, "12", 0.94)])
    assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == ["Fecha 12 / 03", "Firma"]
    assert encima == ["|1|2|/|0|3|", "|1|2|/|0|3|"]
    # Una palabra que ya dice con confianza lo leído se queda y la lectura no entra («28013» no se vuelve «28 13»);
    # de una que mezcla etiqueta y recuadro («Nº|7|», «Planta:0») sale solo lo de los recuadros, sin duplicarlo.
    cp = _tsv([(1, 5, 68, 40, 25, 95, "CP"), (1, 100, 62, 220, 40, 95, "28013")], ancho=600, alto=200)
    nuevo, _ = tsv_con_recuadros(cp, [(dia, "28", 0.95), (mes, "13", 0.95)])
    assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == ["CP 28013"]
    uno = Caja(100 / 600, 60 / 200, 42 / 600, 42 / 200)
    for palabra, leida, esperado in (((1, 60, 68, 90, 25, 95, "Nº|7|"), "7", "Nº 7"),
                                     ((1, 5, 68, 137, 25, 95, "Planta:0"), "0", "Planta: 0")):
        nuevo, _ = tsv_con_recuadros(_tsv([palabra], ancho=600, alto=200), [(uno, leida, 0.95)])
        assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == [esperado], palabra
    # Lo que solo roza la tira no se toca: «Día» impreso debajo (su centro, fuera de la tira) y «Referencia», que
    # llega a la tira sin contener lo leído (no se recorta a ojo).
    roce = _tsv([(1, 5, 68, 100, 25, 95, "Referencia"), (2, 100, 100, 40, 20, 95, "Día")], ancho=600, alto=200)
    nuevo, _ = tsv_con_recuadros(roce, [(uno, "7", 0.95)])
    assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == ["Referencia 7", "Día"]
    # Una etiqueta pegada a la tira que Tesseract lee junto con ella sin lo leído («CP28O» con «280»): se queda la
    # etiqueta. Sin etiqueta que separar («Expediente» sobre media tira), la palabra se queda entera (ni
    # «Expedient») y la tira no entra (se dice). Sobresaliendo solo por la derecha y menos de la mitad encima,
    # entera.
    tres = Caja(100 / 600, 60 / 200, 126 / 600, 42 / 200)
    cp = _tsv([(1, 60, 68, 166, 25, 80, "CP28O")], ancho=600, alto=200)
    nuevo, _ = tsv_con_recuadros(cp, [(tres, "280", 0.95)])
    assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == ["CP 280"]
    medio = _tsv([(1, 30, 68, 100, 25, 95, "Expediente")], ancho=600, alto=200)
    sin_entrar: list[int] = []
    nuevo, _ = tsv_con_recuadros(medio, [(uno, "7", 0.95)], None, sin_entrar)
    assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == ["Expediente"] and sin_entrar == [0]
    # Una palabra que contiene lo leído y sobresale por la derecha («7kg»): sale lo de fuera, no la palabra entera
    # (sería «7» dos veces).
    assert ocr._parte_de_fuera("7kg", ["7"], 0.0, 0.58) == "kg"
    derecha = _tsv([(1, 125, 68, 100, 25, 95, "Conforme")], ancho=600, alto=200)
    nuevo, _ = tsv_con_recuadros(derecha, [(uno, "7", 0.95)])
    assert [x.texto for x in lineas_de_tsv(nuevo)[0]] == ["7 Conforme"]
    # Una lectura aceptada no se pierde porque la línea de su etiqueta sea ilegible (confianza media por debajo del
    # suelo): queda como tramo propio y señalado, con las palabras con letras de su línea (no se pierde texto); no
    # se une con ninguna «Etiqueta:».
    borrosa = _tsv([(1, 5, 68, 40, 25, 20, "Fcna"), (1, 100, 62, 94, 40, 15, "Ena"), (2, 5, 150, 40, 25, 95, "Firma")],
                   ancho=600, alto=200)
    assert [x.texto for x in lineas_de_tsv(borrosa, confianza_minima=0.6)[0]] == ["Firma"]
    nuevo, _ = tsv_con_recuadros(borrosa, [(dia, "12", 0.94)])
    lineas, descartadas, *_ = lineas_de_tsv(nuevo, confianza_minima=0.6)
    assert [(x.texto, x.sin_su_linea, x.palabras) for x in lineas] == [("Fcna 12", True, 2), ("Firma", False, 1)]
    # Las palabras sin letras de la línea descartada («~;») no vuelven.
    ruido = _tsv([(1, 5, 68, 40, 25, 20, "Fcna"), (1, 50, 68, 20, 25, 20, "~;"), (1, 100, 62, 94, 40, 15, "Ena"),
                  (2, 5, 150, 40, 25, 95, "Firma")], ancho=600, alto=200)
    nuevo_ruido, _ = tsv_con_recuadros(ruido, [(dia, "12", 0.94)])
    assert [x.texto for x in lineas_de_tsv(nuevo_ruido, confianza_minima=0.6)[0]] == ["Fcna 12", "Firma"]
    assert descartadas == 1
    assert ocr.PaginaOcr(1, lineas).recuadros_sin_su_linea == 1
    ficha = [_l("Nombre:", 0.1, 0.1, 0.1), _l("12", 0.45, 0.1), _l("Localidad:", 0.1, 0.13, 0.12),
             _l("Robledo", 0.45, 0.13)]
    assert unir_etiqueta_valor(ficha)[1] == 2
    ficha[1] = replace(ficha[1], sin_su_linea=True)
    out, n = unir_etiqueta_valor(ficha)
    assert n == 1 and [x.texto for x in out] == ["Nombre:", "12", "Localidad: Robledo"]

    # En la lectura de la página: etiqueta a la izquierda y otra línea debajo.
    etiqueta = [(1, 5, 68, 45, 25, 95, "Código"), (1, 52, 68, 40, 25, 95, "postal"), (2, 5, 150, 40, 25, 95, "Firma")]
    leido = {"pagina": _tsv(etiqueta, ancho=600, alto=200)}
    pedidos: list[list[str]] = []

    def ejecutar(argv, **k):
        pedidos.append(list(argv))
        if argv[0] == "pdftoppm":
            ocr._escribir_pgm(Path(argv[-1] + (".png" if "-png" in argv else ".pgm")), img)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        tira = argv[argv.index("--psm") + 1] in ("7", "10")
        clave = ("cifras" if "-c" in argv else "libre") if tira else "pagina"
        return subprocess.CompletedProcess(argv, 0, leido[clave].encode(), b"")
    monkeypatch.setattr(ocr, "_ejecutar", ejecutar)
    monkeypatch.setattr(ocr, "carga_pesada", lambda *a, **k: contextlib.nullcontext())
    # Sin formularios, los recuadros se buscan en un dibujo aparte (a `RECUADROS_DPI`, probado en otra prueba).
    monkeypatch.setattr(ocr.MotorOcr, "_recuadros_de_region", lambda self, *a: casillas_dibujadas(img, DPI))

    def leer(formularios, leer_recuadros=False):
        m = object.__new__(ocr.MotorOcr)
        m.config, m.tesseract, m.pdftoppm, m.pdftotext, m.version = (
            ocr.ConfigOcr(formularios=formularios, leer_recuadros=leer_recuadros), "tesseract", "pdftoppm", None, "x")
        pedidos.clear()
        return m.leer_pagina_pdf(tmp_path / "d.pdf", 1, (PAGINA_ENTERA,), 144, 48)
    # Apagada (de serie, sin formularios): el texto de siempre, una sola llamada a Tesseract (la página), el aviso
    # de los recuadros sin leer, nada leído ni versión nueva; y la clave de reanudación, la de siempre.
    leido.update(libre=tsv_tira(("280", 95)), cifras=tsv_tira(("280", 95)))
    r = leer(False)
    assert [x.texto for x in r.lineas] == ["Código postal", "Firma"]
    assert sum(1 for a in pedidos if a[0] == "tesseract") == 1
    assert (r.recuadros_sin_leer, r.recuadros_leidos, r.recuadros_tiras) == (3, 0, [])
    assert ocr.LECTURA_RECUADROS not in ocr.ConfigOcr().clave("v")
    assert ocr.LECTURA_RECUADROS in ocr.ConfigOcr(leer_recuadros=True).clave("v")
    assert ocr.LECTURA_RECUADROS in ocr.ConfigOcr(formularios=True).clave("v")
    from s9k_integracion.documentos import _versiones_texto
    assert _versiones_texto({1: {"recuadros_sin_leer": 3}}, "Código postal\nFirma") == []
    # Búsqueda de recuadros cortada (ruido, trabajo, reloj): se guarda por qué; por reloj y con la lectura encendida,
    # la página es provisional (no se reanuda como definitiva).
    for motivo, encendida, provisional in (("demasiado_ruido", True, False), ("plazo_agotado", False, False),
                                           ("plazo_agotado", True, True)):
        monkeypatch.setattr(ocr.MotorOcr, "_recuadros_de_region",
                            lambda self, *a, m=motivo: ocr.ResultadoCasillas.sin_buscar(m))
        r = leer(False, encendida)
        assert (r.recuadros_no_buscados, r.recuadros_sin_leer, ocr.lectura_provisional(r)) == (
            motivo, None, provisional), (motivo, encendida)
    monkeypatch.setattr(ocr.MotorOcr, "_recuadros_de_region", lambda self, *a: casillas_dibujadas(img, DPI))
    for formularios, leer_recuadros in ((True, False), (False, True)):
        leido.update(libre=tsv_tira(("280", 95)), cifras=tsv_tira(("280", 95)))
        r = leer(formularios, leer_recuadros)
        # Encendida: lo leído cambia el texto, y con él la versión (y la huella).
        informe = {1: {"recuadros_leidos": r.recuadros_leidos}}
        assert _versiones_texto(informe, "x")[0] == "recuadros-v1", formularios
        assert [x.texto for x in r.lineas] == ["Código postal 280", "Firma"], formularios
        assert (r.recuadros_sin_leer, r.recuadros_leidos) == (0, 3), formularios
        assert [(t["entra"], t["motivo"]) for t in r.recuadros_tiras] == [("280", None)], formularios
        # «2 8 _ 0»: un recuadro vacío entre dos con tinta; no se lee como «280» (ni se pide a Tesseract).
        img = peine(2)
        r = leer(formularios, leer_recuadros)
        img = peine(3)
        assert [x.texto for x in r.lineas] == ["Código postal", "Firma"], formularios
        assert [(t.get("entra"), t["motivo"]) for t in r.recuadros_tiras] == [(None, "hueco")], formularios
        assert sum(1 for a in pedidos if a[0] == "tesseract") == 1, formularios
        # Lectura dudosa: no entra nada, se avisa y se dice por qué.
        leido.update(libre=tsv_tira(("280", 60)), cifras=tsv_tira(("280", 60)))
        r = leer(formularios, leer_recuadros)
        assert [x.texto for x in r.lineas] == ["Código postal", "Firma"], formularios
        assert (r.recuadros_sin_leer, r.recuadros_leidos) == (3, 0), formularios
        assert [(t["libre"], t["motivo"]) for t in r.recuadros_tiras] == [("280", "confianza")], formularios
        assert r.recuadros_tiras[0]["palabras"] == {"libre": [["280", 0.6]], "cifras": [["280", 0.6]]}
    # Tiempo común de la página agotado (o el de la página ya pasado): la tira no se lee ni se pide a Tesseract, y
    # se dice por qué.
    import time
    assert ocr.PresupuestoRecuadros(time.monotonic() - 1).pedir() is None
    agotado = ocr.PresupuestoRecuadros()
    agotado.agotado = True
    m = object.__new__(ocr.MotorOcr)
    m.config, m.tesseract = ocr.ConfigOcr(formularios=True), "tesseract"
    pedidos.clear()
    _, n, tiras, _ = m._leer_recuadros(img, DPI, leido["pagina"], casillas_dibujadas(img, DPI), presupuesto=agotado)
    assert (n, [t["motivo"] for t in tiras], pedidos) == (0, ["tiempo_agotado"], [])
    # Lo que Tesseract leyó mal encima de los recuadros («|2|8|») se sustituye por lo leído aparte.
    leido.update(pagina=_tsv([*etiqueta, (1, 104, 66, 180, 30, 60, "|2|8|")], ancho=600, alto=200),
                 libre=tsv_tira(("280", 95)), cifras=tsv_tira(("280", 95)))
    r = leer(True)
    assert [x.texto for x in r.lineas] == ["Código postal 280", "Firma"]
    assert r.recuadros_tiras[0]["en_pagina"] == "|2|8|"
    # En la lectura de la página: una casilla con forma de aspa en la que se lee aparte una letra con confianza no
    # se escribe [X] (queda dudosa); con una «X» leída, sí.
    img = _dibujo_en_recuadro(_ASPA, 300, 42, 4, 5.4, alto=200, ancho=600)
    leido.update(pagina=_tsv([(1, 40, 68, 50, 25, 95, "Acepta")], ancho=600, alto=200))
    for lectura, con_x in ((("K", 95), False), (("X", 95), True)):
        leido.update(libre=tsv_tira(lectura), cifras=tsv_tira(lectura))
        r = leer(True)
        assert ("[X]" in " ".join(x.texto for x in r.lineas)) is con_x, (lectura, [x.texto for x in r.lineas])
        assert r.casillas_dudosas == (0 if con_x else 1), lectura
    # Una X leída en la página sobre tinta sin forma de marca (un «1») pasa por la misma lectura aparte: con una
    # letra dentro, dudosa; con una X, [X].
    img = np.full((200, 600), 255, np.uint8)
    _recuadro(img, 100, 60)
    img[70:93, 119:123] = 0
    leido.update(pagina=_tsv([(1, 40, 68, 50, 25, 95, "Acepta"), (1, 110, 68, 22, 26, 95, "X")], ancho=600, alto=200))
    for lectura, con_x in ((("K", 95), False), (("X", 95), True)):
        leido.update(libre=tsv_tira(lectura), cifras=tsv_tira(lectura))
        r = leer(True)
        assert ("[X]" in " ".join(x.texto for x in r.lineas)) is con_x, ("1", lectura, [x.texto for x in r.lineas])
        assert r.casillas_dudosas == (0 if con_x else 1), ("1", lectura)


#: Trazos de letras y del aspa del generador, en fracciones del lado del recuadro: (y0, x0, y1, x1).
_ASPA = ((0.2, 0.2, 0.8, 0.8), (0.8, 0.2, 0.2, 0.8))
_LETRAS = {
    "A": ((0.78, 0.25, 0.22, 0.5), (0.22, 0.5, 0.78, 0.75), (0.58, 0.33, 0.58, 0.67)),
    "K": ((0.22, 0.3, 0.78, 0.3), (0.22, 0.72, 0.5, 0.3), (0.45, 0.38, 0.78, 0.72)),
    "M": ((0.78, 0.25, 0.22, 0.25), (0.22, 0.25, 0.6, 0.5), (0.6, 0.5, 0.22, 0.75), (0.22, 0.75, 0.78, 0.75)),
    "N": ((0.78, 0.27, 0.22, 0.27), (0.22, 0.27, 0.78, 0.73), (0.78, 0.73, 0.22, 0.73)),
    "R": ((0.78, 0.3, 0.22, 0.3), (0.22, 0.3, 0.22, 0.6), (0.22, 0.6, 0.36, 0.7), (0.36, 0.7, 0.5, 0.6),
          (0.5, 0.6, 0.5, 0.3), (0.5, 0.45, 0.78, 0.72)),
    "V": ((0.22, 0.25, 0.78, 0.5), (0.78, 0.5, 0.22, 0.75)),
    "W": ((0.22, 0.22, 0.78, 0.35), (0.78, 0.35, 0.4, 0.5), (0.4, 0.5, 0.78, 0.65), (0.78, 0.65, 0.22, 0.78)),
    "Y": ((0.22, 0.27, 0.5, 0.5), (0.22, 0.73, 0.5, 0.5), (0.5, 0.5, 0.78, 0.5)),
    "Z": ((0.22, 0.27, 0.22, 0.73), (0.22, 0.73, 0.78, 0.27), (0.78, 0.27, 0.78, 0.73)),
}


#: Un visto del generador y lo que no lo es (un trazo sin vértice abajo, o no continuo), con su grosor (fracción
#: del lado): «/», «J», «1» con pie, dos manchas en esquinas opuestas, una mancha descentrada y manchas sueltas.
_VISTO = ((0.55, 0.2, 0.83, 0.42), (0.83, 0.42, 0.17, 0.83))
_NO_VISTOS = {
    "/": (((0.78, 0.3, 0.22, 0.7),), 0.12),
    "J": (((0.22, 0.68, 0.68, 0.68), (0.68, 0.68, 0.78, 0.55), (0.78, 0.55, 0.74, 0.38), (0.74, 0.38, 0.62, 0.32)),
          0.12),
    "1 con pie": (((0.22, 0.55, 0.78, 0.55), (0.34, 0.38, 0.22, 0.55), (0.78, 0.38, 0.78, 0.72)), 0.12),
    "dos manchas": (((0.26, 0.62, 0.38, 0.74), (0.62, 0.26, 0.74, 0.38)), 0.15),
    "mancha descentrada": (((0.55, 0.55, 0.7, 0.7),), 0.2),
    # Una «V» con el brazo izquierdo alto (de 0,4 a 0,83 del lado): un trazo continuo con el vértice abajo, el brazo
    # largo hasta arriba a la derecha y nada en la franja de arriba a la izquierda, así que pasa todas las
    # comprobaciones del trazo; solo la para el cuadrante de arriba a la izquierda, con tinta de sobra (en torno al
    # 18 % del cuadrante frente al 5 % de `VISTO_VACIO_MAX`). Lo recorre `test_una_letra_en_un_recuadro_no_es_una_x…`
    # (OC107 apunta ahí; antes apuntaba a otra prueba y por eso no caía).
    "V con el brazo izquierdo alto": (((0.4, 0.22, 0.83, 0.42), (0.83, 0.42, 0.17, 0.83)), 0.117),
    # Cuatro manchas donde iría un visto (no es un trazo continuo).
    "manchas en visto": (tuple((y, x - 0.06, y, x + 0.06) for y, x in ((0.55, 0.25), (0.72, 0.42), (0.47, 0.6),
                                                                      (0.3, 0.74))), 0.14),
}


def _dibujo_en_recuadro(trazos, dpi, lado, borde, grueso, desenfoque=0, alto=200, ancho=300):
    """Un recuadro de `lado` px en (100, 60) con estos trazos dentro (de `grueso` px), desenfocado como el
    generador (`fs.desenfocar`) si se pide."""
    img = np.full((alto, ancho), 255, np.uint8)
    _recuadro(img, 100, 60, lado=lado, grosor=borde)
    yy, xx = np.mgrid[0:lado, 0:lado]
    for (y0, x0, y1, x1) in trazos:
        y0, x0, y1, x1 = y0 * lado, x0 * lado, y1 * lado, x1 * lado
        d = np.abs((y1 - y0) * (xx - x0) - (x1 - x0) * (yy - y0)) / np.hypot(y1 - y0, x1 - x0)
        t = ((yy - y0) * (y1 - y0) + (xx - x0) * (x1 - x0)) / ((y1 - y0) ** 2 + (x1 - x0) ** 2)
        img[60:60 + lado, 100:100 + lado][(d <= grueso / 2) & (t >= 0) & (t <= 1)] = 0
    return fs.desenfocar(img, desenfoque) if desenfoque else img


def test_una_letra_en_un_recuadro_no_es_una_x_y_un_aspa_desenfocada_si():
    """Una mayúscula de trazos en diagonal (A, K, M, N, R, V, W, Y, Z), fina o gruesa, a 300 y 200 ppp, dentro de un
    recuadro no acaba en [X]: o su forma no es de marca, o la lectura aparte (la letra, con confianza) la deja dudosa
    (`MotorOcr._letras_en_marcadas`, con la lectura de Tesseract fingida). Un aspa del generador desenfocada sigue
    siendo [X], y una «X» (o nada, o una letra sin confianza) leída dentro no la cambia. Todos los fallos a la vez."""
    from s9k_integracion import ocr

    def motor(texto, conf):
        m = object.__new__(ocr.MotorOcr)
        m.config = ocr.ConfigOcr(formularios=True)
        m._tsv = lambda ruta, dpi, psm=None, **k: _tsv([(1, 2, 2, 20, 20, conf, texto)] if texto else [],
                                                       ancho=40, alto=40)
        return m

    def estados(cs):
        return [(c.marcada, c.regla) for c in cs]
    fallos: list[str] = []
    for letra, trazos in _LETRAS.items():
        for dpi, lado, borde in ((300, 42, 4), (200, 28, 3)):
            for nombre, grueso in (("fina", 0.09 * lado), ("gruesa", 0.15 * lado)):
                caso = f"«{letra}» {nombre} a {dpi} ppp"
                img = _dibujo_en_recuadro(trazos, dpi, lado, borde, grueso)
                cs = casillas_dibujadas(img, dpi)
                if len(cs) != 1 and not cs.descartadas:
                    fallos.append(f"{caso}: no se ve el recuadro ({estados(cs)})")
                    continue
                revisadas, _ = motor(letra, 95)._letras_en_marcadas(img, dpi, cs)
                if any(c.marcada is True for c in revisadas):
                    fallos.append(f"{caso}: [X] (forma: {estados(cs)}; tras leer «{letra}»: {estados(revisadas)})")
    # El aspa del generador: la lectura aparte solo la cambia con una letra o cifra leída con confianza.
    img = _dibujo_en_recuadro(_ASPA, 300, 42, 4, 5.4)
    cs = casillas_dibujadas(img, 300)
    for texto, conf, esperado in (("K", 95, None), ("4", 95, None), ("X", 95, True), ("Xx", 95, True),
                                  ("×", 95, True), ("K", 60, True), ("", 0, True)):
        obtenido = [c.marcada for c in motor(texto, conf)._letras_en_marcadas(img, 300, cs)[0]]
        if obtenido != [esperado]:
            fallos.append(f"aspa con «{texto}» leída ({conf}): {obtenido}, se esperaba [{esperado}]")
    # Una letra sin confianza solo deja marcada un aspa clara (la del generador lo es); otra aspa, dudosa. Sin
    # comprobar (Tesseract falla, o no queda tiempo y ni se le pide), dudosa.
    import subprocess
    from dataclasses import replace
    if [c.clara for c in cs] != [True]:
        fallos.append(f"el aspa del generador no es clara: {[c.clara for c in cs]}")
    no_clara = [replace(c, clara=False) for c in cs]
    if estados(motor("K", 60)._letras_en_marcadas(img, 300, no_clara)[0]) != [(None, "letra_dudosa")]:
        fallos.append("aspa no clara con «K» sin confianza: no queda dudosa")
    # Un visto (forma estricta) es marca clara: lo que se confunde con él («V», «v», «Y», «/») leído sin
    # confianza no lo veta; con confianza, sí; otra letra o una cifra sin confianza, también.
    for dpi, lado, borde in ((200, 28, 3), (300, 42, 4)):
        img_v = _dibujo_en_recuadro(_VISTO, dpi, lado, borde, 0.117 * lado)
        cs_v = casillas_dibujadas(img_v, dpi)
        for texto, conf, esperado in (("V", 60, [(True, "tinta_marcada")]), ("v", 60, [(True, "tinta_marcada")]),
                                      ("V", 95, [(None, "letra_leida")]), ("4", 60, [(None, "letra_dudosa")]),
                                      ("K", 60, [(None, "letra_dudosa")])):
            obtenido = estados(motor(texto, conf)._letras_en_marcadas(img_v, dpi, cs_v)[0])
            if obtenido != esperado:
                fallos.append(f"visto a {dpi} ppp con «{texto}» ({conf}): {obtenido}, se esperaba {esperado}")
    falla = motor("X", 95)

    def tsv_que_falla(*a, **k):
        llamadas.append(a)
        raise subprocess.CalledProcessError(1, "tesseract")
    llamadas: list = []
    falla._tsv = tsv_que_falla
    if estados(falla._letras_en_marcadas(img, 300, cs)[0]) != [(None, "letra_sin_comprobar")]:
        fallos.append("aspa con Tesseract fallando: no queda dudosa")
    agotado = ocr.PresupuestoRecuadros()
    agotado.agotado = True
    llamadas.clear()
    if estados(falla._letras_en_marcadas(img, 300, cs, presupuesto=agotado)[0]) != [(None, "letra_sin_comprobar")] \
            or llamadas:
        fallos.append(f"aspa sin tiempo: no queda dudosa o se llamó a Tesseract ({len(llamadas)})")
    # Un visto es un trazo continuo con el vértice abajo: «/», «J», «1» con pie y manchas no son [X]; el visto del
    # generador, sí. A 200, 300 y 400 ppp.
    for dpi, lado, borde in ((200, 28, 3), (300, 42, 4), (400, 56, 5)):
        img = _dibujo_en_recuadro(_VISTO, dpi, lado, borde, 0.117 * lado)
        if estados(casillas_dibujadas(img, dpi)) != [(True, "tinta_marcada")]:
            fallos.append(f"visto a {dpi} ppp: {estados(casillas_dibujadas(img, dpi))}")
        for nombre, (trazos, grueso) in _NO_VISTOS.items():
            cs = casillas_dibujadas(_dibujo_en_recuadro(trazos, dpi, lado, borde, grueso * lado), dpi)
            if (len(cs) != 1 and not cs.descartadas) or any(c.marcada is True for c in cs):
                fallos.append(f"«{nombre}» a {dpi} ppp: {estados(cs)}")
    # Aspas del generador desenfocadas (filtro de caja del generador): siguen siendo [X].
    for dpi, lado, borde, grueso, desenfoque in ((200, 28, 3, 3.6, 3), (300, 42, 4, 5.4, 3), (300, 42, 4, 5.4, 5)):
        img = _dibujo_en_recuadro(_ASPA, dpi, lado, borde, grueso, desenfoque)
        cs = casillas_dibujadas(img, dpi)
        revisadas, _ = motor("X", 95)._letras_en_marcadas(img, dpi, cs)
        if estados(revisadas) != [(True, "tinta_marcada")]:
            fallos.append(f"aspa desenfocada ({desenfoque}) a {dpi} ppp: {estados(cs)} → {estados(revisadas)}")
    assert not fallos, "\n".join(fallos)


def _l(texto, x, y, w=0.15, h=0.02, conf=0.9):
    return LineaOcr(texto, conf, Caja(x, y, w, h), len(texto.split()), (1, 1, 1))


def test_unir_etiqueta_y_valor_de_la_misma_fila():
    lineas = [_l("Nombre:", 0.1, 0.10, 0.1), _l("Lucía Ferrer Soto", 0.45, 0.101, 0.25, conf=0.8),
              _l("Localidad:", 0.1, 0.20, 0.12), _l("Robledo", 0.45, 0.25),        # otra fila: no
              _l("Observaciones", 0.1, 0.30), _l("ninguna", 0.45, 0.30)]           # sin «:»: no
    out, n = unir_etiqueta_valor(lineas)
    assert n == 1
    assert [x.texto for x in out] == ["Nombre: Lucía Ferrer Soto", "Localidad:", "Robledo", "Observaciones",
                                      "ninguna"]
    assert out[0].caja.x == 0.1 and abs(out[0].caja.x + out[0].caja.w - 0.70) < 1e-9
    assert out[0].palabras == 4 and abs(out[0].confianza - (0.9 + 0.8 * 3) / 4) < 1e-3


def test_una_linea_con_casillas_no_da_campos_y_el_valor_unido_sale_sin_ruido():
    """Encender no debe inventar campos: una línea con casillas vistas (escritas o dudosas) no da campos desde la
    primera casilla, ni el título del grupo; un campo con valor claramente antes de ellas se queda, y si no se sabe
    dónde acaba, se pierde. Apagada, como siempre. El valor unido a su etiqueta sale sin el ruido de sus extremos
    al sacar el campo; el texto de la línea, intacto."""
    from s9k_integracion import ocr
    from s9k_integracion.estructura import casillas_y_campos, sin_ruido_en_los_bordes
    from s9k_integracion.ocr import CasillaDibujada

    def cas(x, marcada):
        regla = "sin_tinta" if marcada is False else "tinta_marcada"
        return CasillaDibujada(Caja(x / 1400, 200 / 500, LADO / 1400, LADO / 500), marcada,
                               0.0 if marcada is False else 0.3, 0, regla)

    def campos(palabras, casillas):
        lineas, *_ = lineas_de_tsv(_tsv([(1, x, 205, w, 32, 95, t) for x, w, t in palabras]), casillas=casillas)
        return lineas, [(c["tipo"], c["etiqueta"], c.get("valor", c.get("marcada")))
                        for c in casillas_y_campos(lineas, 1)[1]]
    # Las casillas de «Estado civil» dudosas (no se escriben): la línea no es «Estado civil: Soltero Casado».
    grupo = [(100, 80, "Estado"), (185, 70, "civil:"), (360, 110, "Soltero"), (620, 100, "Casado")]
    dudosas = [cas(300, None), cas(560, None)]
    assert campos(grupo, dudosas)[1] == []
    # Apagada (sin casillas): la línea de siempre, con el campo de siempre.
    lineas, apagada = campos(grupo, [])
    assert all(x.antes_de_casillas is None for x in lineas) and apagada == [
        ("campo", "Estado civil", "Soltero Casado")]
    # Un título solo, lejos de las casillas («Avisos:   [?] Correo»): tampoco es un campo.
    assert campos([(100, 110, "Avisos:"), (460, 100, "Correo")], [cas(400, None)])[1] == []
    # «Fecha: 3 de mayo» lejos de «[ ] Urgente»: se queda; con «mayo» al lado de la casilla no se sabe: se pierde.
    fecha = [(100, 70, "Fecha:"), (180, 15, "3"), (200, 25, "de"), (230, 60, "mayo")]
    assert campos([*fecha, (960, 120, "Urgente")], [cas(900, False)])[1] == [
        ("campo", "Fecha", "3 de mayo"), ("casilla", "Urgente", False)]
    assert [c for c in campos([*fecha, (390, 120, "Urgente")], [cas(330, False)])[1] if c[0] == "campo"] == []
    # Con las etiquetas delante de sus casillas («… Urgente [ ]») lo de antes puede ser la primera: tampoco.
    assert [c for c in campos([*fecha, (640, 120, "Urgente")], [cas(900, False)])[1] if c[0] == "campo"] == []
    # «Piso: [3]»: la dudosa cuyo contenido entró por la lectura aparte de recuadros no es una casilla.
    tsv = _tsv([(1, 100, 205, 70, 32, 95, "Piso:"), (1, 650, 205, 20, 32, 95, "3")])
    tsv = tsv.replace("\t1\t1\t650\t", f"\t1\t{ocr.PALABRA_DE_RECUADRO}\t650\t")
    lineas, *_ = lineas_de_tsv(tsv, casillas=[cas(640, None)])
    assert lineas[0].antes_de_casillas is None
    assert [c["etiqueta"] for c in casillas_y_campos(lineas, 1)[1] if c["tipo"] == "campo"] == ["Piso"]
    # El ruido de los extremos del valor; un signo que es parte del valor, una cifra con su signo o una casilla
    # se quedan.
    quitar = sin_ruido_en_los_bordes
    assert [quitar(x) for x in ("+ | Camino Viejo 50", "266 759 889 *", "| . 7 .", "—")] == [
        "Camino Viejo 50", "266 759 889", "7", ""]
    assert [quitar(x) for x in ("+34 600 111 222", "50 %", "(s/n)", "-5", "[ ] Soltero")] == [
        "+34 600 111 222", "50 %", "(s/n)", "-5", "[ ] Soltero"]
    assert [quitar(x) for x in ("- 5 °C", "< 10", "+ 34 600 111 222", "( 91 ) 555")] == [
        "- 5 °C", "< 10", "+ 34 600 111 222", "( 91 ) 555"]
    # Unida: el texto intacto y el valor limpio solo en el campo; «Observaciones: —», sin valor y sin perder texto.
    out, _ = unir_etiqueta_valor([_l("Nombre:", 0.1, 0.10, 0.1), _l("+ | Lucía Ferrer Soto *", 0.45, 0.101, 0.25),
                                  _l("Localidad:", 0.1, 0.20, 0.12), _l("Robledo", 0.45, 0.25),
                                  _l("Observaciones:", 0.1, 0.30, 0.15), _l("—", 0.45, 0.301, 0.02)])
    assert [x.texto for x in out][0::2] == ["Nombre: + | Lucía Ferrer Soto *", "Robledo"] and out[0].valor_unido
    unidos = [(c["etiqueta"], c["valor"]) for c in casillas_y_campos(out, 1)[1]]
    assert ("Nombre", "Lucía Ferrer Soto") in unidos and ("Observaciones", None) in unidos
    assert "Observaciones: —" in [x.texto for x in out]
    # Apagada (sin unir) el valor no se limpia: «Observaciones: —» sigue igual.
    assert [(c["etiqueta"], c["valor"]) for c in casillas_y_campos([_l("Observaciones: —", 0.1, 0.30)], 1)[1]] == [
        ("Observaciones", "—")]
    # «Estado civil:» leído aparte y «[ ] Soltero [X] Casado» a su derecha: las dos casillas siguen intactas.
    out, _ = unir_etiqueta_valor([_l("Estado civil:", 0.1, 0.10, 0.15), _l("[ ] Soltero [X] Casado", 0.45, 0.101),
                                  _l("Localidad:", 0.1, 0.20, 0.12), _l("Robledo", 0.45, 0.25)])
    assert out[0].texto == "Estado civil: [ ] Soltero [X] Casado"
    assert [(c["etiqueta"], c["marcada"]) for c in casillas_y_campos(out, 1)[1] if c["tipo"] == "casilla"] == [
        ("Soltero", False), ("Casado", True)]


def test_la_busqueda_de_casillas_tiene_plazo_tope_y_reduce_sin_perder_posiciones(monkeypatch):
    from s9k_integracion import ocr
    from s9k_integracion.documentos import _marcar_dudosas

    # Plazo agotado o demasiado ruido: ninguna casilla y el motivo, que llega a los avisos de la página.
    r = casillas_dibujadas(_formulario(), DPI, plazo_s=1e-9)
    assert list(r) == [] and r.motivo == "plazo_agotado"
    monkeypatch.setattr(ocr, "CASILLAS_CANDIDATOS_MAX", 1)
    r = casillas_dibujadas(_formulario(), DPI)
    assert list(r) == [] and r.motivo == "demasiado_ruido"
    monkeypatch.undo()
    # Tope de trabajo (determinista): ninguna. Tope de casillas: las vistas, y se dice que quedan más.
    monkeypatch.setattr(ocr, "CASILLAS_TRABAJO_MAX", 1)
    assert casillas_dibujadas(_formulario(), DPI).motivo == "demasiado_trabajo"
    monkeypatch.undo()
    monkeypatch.setattr(ocr, "CASILLAS_MAX_POR_IMAGEN", 1)
    r = casillas_dibujadas(_formulario(), DPI)
    assert len(r) == 1 and r.descartadas == {"tope": 1}
    monkeypatch.undo()
    # A más resolución se reduce antes de buscar y las cajas siguen en su sitio de la imagen original.
    doble = _formulario().repeat(2, axis=0).repeat(2, axis=1)
    cs = casillas_dibujadas(doble, 2 * DPI)
    assert cs.motivo is None and [c.marcada for c in cs] == [False, True]
    assert abs(cs[0].caja.x * 1400 - 100) < 6 and abs(cs[1].caja.x * 1400 - 400) < 6
    # Lo que la reducción inventó y la original no confirma (el anillo de la «O») se avisa, no se calla.
    assert (cs.descartadas or {}).get("no_confirmada", 0) >= 1
    # Una casilla de trazo fino girada 2° a 400 ppp: se encuentra o se avisa; nunca desaparece sin más.
    img = np.full((600, 600), 255, np.uint8)
    lado, cx, cy, giro = 56, 300, 300, np.radians(2)
    for t in np.linspace(-lado / 2, lado / 2, 400):
        for u, v in ((t, -lado / 2), (t, lado / 2), (-lado / 2, t), (lado / 2, t)):
            x = cx + u * np.cos(giro) - v * np.sin(giro)
            y = cy + u * np.sin(giro) + v * np.cos(giro)
            img[int(round(y)), int(round(x))] = 0
    fina = casillas_dibujadas(img, 400)
    assert len(fina) == 1 or (fina.descartadas or {}).get("no_confirmada"), fina
    # Casillas dudosas y búsqueda cortada: aviso visible con la página.
    _, _, avisos = _marcar_dudosas([], {3: {"casillas_dudosas": 2, "casillas_no_buscadas": "plazo_agotado"}})
    assert sorted((a["code"], a["pagina"]) for a in avisos) == [("casillas_dudosas", 3), ("casillas_no_buscadas", 3)]
    # Una lectura de recuadros que no entra por pegada a su etiqueta se cuenta y se avisa con su página.
    from types import SimpleNamespace

    from s9k_integracion.documentos import _etiqueta_pegada
    assert _etiqueta_pegada(SimpleNamespace(recuadros_tiras=[{"motivo": "etiqueta_pegada"}, {"motivo": "error"}])) == 1
    _, _, avisos = _marcar_dudosas([], {2: {"recuadros_etiqueta_pegada": 1}})
    assert [(a["code"], a["pagina"]) for a in avisos] == [("recuadros_etiqueta_pegada", 2)]


def test_no_se_une_a_traves_de_un_medianil_ni_con_otra_etiqueta_ni_sin_formulario():
    # Prosa a dos columnas (con una «Nota:» en la de la derecha): «…y dijo:» no se une con la columna vecina.
    izq = [_l(t, 0.08, 0.10 + 0.025 * k, 0.38) for k, t in enumerate(
        ["La tarde caía sobre el puerto", "cuando el patrón se volvió", "hacia los marineros y dijo:",
         "que nadie saliera esa noche", "porque venía tormenta"])]
    der = [_l(t, 0.55, 0.10 + 0.025 * k, 0.38) for k, t in enumerate(
        ["Nota: en la otra orilla", "esperaban las barcas", "amarradas desde el mediodía", "sin luz en las ventanas",
         "ni humo en las chimeneas"])]
    out, n = unir_etiqueta_valor(izq + der)
    assert n == 0 and [x.texto for x in out] == [x.texto for x in izq + der]
    # «Nombre:» vacío junto a «Teléfono: 600…»: el valor es otra etiqueta.
    out, n = unir_etiqueta_valor([_l("Nombre:", 0.1, 0.1, 0.1), _l("Teléfono: 600 111 222", 0.45, 0.1, 0.3),
                                  _l("Localidad:", 0.1, 0.13, 0.12), _l("Robledo", 0.45, 0.13)])
    assert n == 1 and [x.texto for x in out] == ["Nombre:", "Teléfono: 600 111 222", "Localidad: Robledo"]
    # Ficha a la izquierda (todas etiquetas) junto a prosa ajena: «Equipo:» vacío no se une con el renglón vecino.
    ficha = [_l(t, 0.08, 0.10 + 0.025 * k, 0.2) for k, t in enumerate(
        ["Equipo:", "Turno: tarde", "Responsable: Marta", "Observaciones:"])]
    prosa = [_l(t, 0.55, 0.10 + 0.025 * k, 0.38) for k, t in enumerate(
        ["En la otra orilla esperaban", "las mujeres junto al muelle", "con faroles ya encendidos",
         "y nadie decía nada", "mientras subía la marea", "hasta las escaleras"])]
    out, n = unir_etiqueta_valor(ficha + prosa)
    assert n == 0
    # Un título a todo el ancho (otra banda: más arriba y separado) no cruza el medianil ni lo hace formulario.
    titulo = [_l("Lo que contaron aquella noche los vecinos de la villa:", 0.08, 0.04, 0.85, h=0.026)]
    assert unir_etiqueta_valor(titulo + izq + der[2:3])[1] == 0
    # Una sola «Etiqueta:» sin formulario alrededor: ante la duda, no se une.
    assert unir_etiqueta_valor([_l("Precio:", 0.1, 0.5, 0.1), _l("12 euros", 0.5, 0.5)])[1] == 0


def test_generador_verdad_y_puntuacion():
    todos = fs.casos(7)
    ajuste = [c for c in todos if c.conjunto == "ajuste"]
    comprobacion = [c for c in todos if c.conjunto == "comprobacion"]
    assert len(ajuste) == (len(fs.DISPOSICIONES) * len(fs.DEGRADACIONES) + 2 + 2 + 2 + 2 + 3 + 4
                           + 2 * len(fs.NEGATIVOS_AJUSTE))
    # Marcas a mano (ajuste): una casilla marcada por pregunta, las demás vacías.
    manos = [c for c in ajuste if c.disposicion == "marcas_a_mano"]
    assert len(manos) == 2 and all(sum(x["marcada"] for x in c.verdad["casillas"]) == 4 for c in manos)
    vistos_aj = [c for c in ajuste if c.disposicion == "vistos"]
    assert len(vistos_aj) == 3 and all(sum(x["marcada"] for x in c.verdad["casillas"]) == 4 for c in vistos_aj)
    assert len(comprobacion) == len(fs.DEGRADACIONES) + 4 + 2 * (1 + len(fs.DEGRADACIONES_C)) + 2 * len(fs.NEGATIVOS) \
        == len(todos) - len(ajuste)
    # Comprobación independiente: otra plantilla (otra tabla) y negativos sin casillas ni campos que acertar.
    # Solo disposiciones declaradas: la rejilla y las sueltas de ajuste (cada una con su contraste en comprobación).
    assert {c.disposicion for c in ajuste} <= set(fs.DISPOSICIONES) | set(fs.DISPOSICIONES_SUELTAS)
    assert {c.disposicion for c in ajuste} - set(fs.DISPOSICIONES) == set(fs.DISPOSICIONES_SUELTAS)
    assert {c.disposicion for c in comprobacion} == {"plantilla_b", "plantilla_c", "negativo"}
    # Plantilla C: la comprobación de casillas, una página limpia y una por degradación propia (ninguna de A ni de B),
    # con dos semillas; las tres marcas en cada página; casillas que cuentan en comprobación, una marca por fila de
    # la matriz y al menos una en la lista; y la tabla con bordes junto a la lista.
    pc = [c for c in comprobacion if c.disposicion == "plantilla_c"]
    assert sorted(c.degradacion.nombre for c in pc) == sorted(2 * ["limpio", *(d.nombre for d in fs.DEGRADACIONES_C)])
    assert not {d.nombre for d in fs.DEGRADACIONES_C} & {d.nombre for d in fs.DEGRADACIONES}
    assert all(c.conjunto_casillas is None and len(c.verdad["casillas"]) == 5 + 4 * 4 + 1 for c in pc)
    assert all({x["marca"] for x in c.verdad["casillas"] if x["marcada"]} == set(fs.MARCAS_C) for c in pc)
    assert all(c.verdad["tabla"][0] == ["Día", "Plazas", "Sesión"] for c in pc)    # palabras junto a los recuadros
    assert {b: sum(x["bloque"] == b for x in pc[0].verdad["casillas"]) for b in fs.BLOQUES_C} == {
        "lista": 5, "matriz": 16, "suelta": 1}
    assert 0 < fs.LISTA_C_X - fs.COLS_TABLA_C[-1] < 72                 # la tabla, a menos de 72 pt de los recuadros
    # La medición entera tiene las 8 páginas de C y sus 176 casillas (lo que el criterio exige para cumplir).
    assert (len(pc), sum(len(c.verdad["casillas"]) for c in pc)) == (fs.C_PAGINAS, fs.C_CASILLAS) == (8, 176)
    assert len({tuple(x["marcada"] for x in c.verdad["casillas"]) for c in pc}) > 1      # semillas distintas
    for c in pc:
        matriz = [x for x in c.verdad["casillas"] if x["grupo"] in fs.FRASES_C]
        assert all(sum(x["marcada"] for x in matriz if x["grupo"] == f) == 1 for f in fs.FRASES_C)
        assert 1 <= sum(x["marcada"] for x in c.verdad["casillas"] if x["grupo"] == "Cómo nos conoció") <= 2
    assert {c.degradacion.nombre for c in comprobacion if c.disposicion == "plantilla_b"} \
        == {d.nombre for d in fs.DEGRADACIONES}
    # La tabla de la plantilla A, en los casos de la rejilla y los que la reutilizan; un caso suelto no lleva tabla.
    assert {tuple(c.verdad["tabla"][0]) for c in ajuste if c.disposicion in fs.DISPOSICIONES} \
        == {("Concepto", "Cantidad", "Importe")}
    assert all(not c.verdad["tabla"] for c in ajuste if c.disposicion in fs.DISPOSICIONES_SUELTAS)
    assert {tuple(c.verdad["tabla"][0]) for c in comprobacion if c.disposicion == "plantilla_b"} \
        == {("Fecha", "Actividad", "Horas", "Precio")}
    negativos = [c for c in comprobacion if c.disposicion == "negativo"]
    assert {c.nombre.split("-")[0] for c in negativos} == {f"neg_{n}" for n, _ in fs.NEGATIVOS}
    # Los negativos ya vistos están en ajuste, no en comprobación (ya no sirven de contraste).
    vistos = [c for c in ajuste if c.disposicion == "negativo"]
    assert {c.nombre.split("-")[0] for c in vistos} == {f"neg_{n}" for n, _ in fs.NEGATIVOS_AJUSTE}
    assert not {n for n, _ in fs.NEGATIVOS} & {n for n, _ in fs.NEGATIVOS_AJUSTE}
    assert all(not c.verdad["casillas"] and not c.verdad["campos"] and c.verdad["obligatorios"]
               for c in negativos + vistos)
    assert {c.formato for c in todos} == {"pdf", "png", "jpg"}
    # Un negativo se puntúa por lo inventado (unión falsa) y lo perdido.
    ficha = next(c for c in negativos if c.nombre == "neg_ficha_prosa-limpio")
    assert len(ficha.verdad["prohibidos"]) == 2
    assert all(x.split(": ", 1)[1] in ficha.verdad["obligatorios"] for x in ficha.verdad["prohibidos"])
    separados = next(c for c in vistos if c.nombre == "neg_recuadros_separados-limpio")
    assert not any(x.isdigit() for x in separados.verdad["obligatorios"])
    fecha = next(c for c in vistos if c.nombre == "neg_fecha-limpio")
    assert sorted(len(x) for x in fecha.verdad["obligatorios"]) == [2, 2, 2, 2, 4, 4]
    prosa = next(c for c in negativos if c.nombre == "neg_prosa-limpio")
    izq, der = prosa.verdad["obligatorios"]
    assert izq.endswith(":") and prosa.verdad["prohibidos"] == [f"{izq} {der}"]

    class Leido:
        texto = f"{der}\n{izq}"
        informe_paginas: dict = {}
    n = fs.puntuar_documento(prosa, Leido())["negativo"]
    assert (n["prohibidos_presentes"], n["obligatorios_ausentes"], n["casillas_inventadas"]) == (0, 0, 0)
    Leido.texto = f"{izq} {der}"
    assert fs.puntuar_documento(prosa, Leido())["negativo"]["prohibidos_presentes"] == 1
    Leido.texto = izq
    assert fs.puntuar_documento(prosa, Leido())["negativo"]["obligatorios_ausentes"] == 1
    # Tablas por celdas y dudosas: por caso y en los totales (el precio de exigir rejilla fiable).
    Leido.informe_paginas = {1: {"tablas_ocr": 2, "tablas_por_celdas_ocr": 1}, 2: {"tablas": 1, "tablas_por_celdas": 1}}
    p = fs.puntuar_documento(prosa, Leido())
    assert p["rejillas"] == {"tablas": 3, "por_celdas": 2, "dudosas": 1} and fs._rejillas(p["rejillas"]) == "2 / 1"
    fila = {"degradacion": "limpio", "conjunto": "comprobacion", "con_relectura": p,
            "ganancia_relectura": fs.ganancia(p, p)}
    assert fs.resumen([fila, fila])["conjunto:comprobacion"]["rejillas"] == {"tablas": 6, "por_celdas": 4,
                                                                            "dudosas": 2}
    # Lo que mira el criterio de encendido. Grupo engañoso: alguna marcada omitida (o dudosa) y alguna vacía escrita
    # «[ ]» (aunque otra esté mal); el más claro, la elegida omitida y todas las demás en «[ ]». Marcadas omitidas, en
    # grupo y sueltas por separado.
    grupo = [{"etiqueta": e, "marcada": e in ("B", "D"), "grupo": "G", "x": x, "y": 0.5, "bloque": "lista"}
             for e, x in (("A", 0.2), ("B", 0.4), ("C", 0.6), ("D", 0.8))]
    suelta = {"etiqueta": "S", "marcada": True, "grupo": None, "x": 0.5, "y": 0.8}

    def leida(x, m, y=0.5):
        return {"tipo": "casilla", "marcada": m, "etiqueta": None,
                "caja": {"x": 0.1, "y": y - 0.02, "w": 0.8, "h": 0.04},
                "caja_casilla": {"x": x - 0.01, "y": y - 0.01, "w": 0.02, "h": 0.02}}
    k = fs.puntuar_casillas([*grupo, suelta], [leida(0.2, False), leida(0.6, False)])["cuenta"]
    assert (k["marcadas_omitidas"], k["grupos_enganosos"], k["grupos_elegida_omitida"]) == (3, 1, 1)
    assert (k["marcadas_agrupadas"], k["marcadas_agrupadas_omitidas"], k["marcadas_sueltas"],
            k["marcadas_sueltas_omitidas"]) == (2, 2, 1, 1) and (k["n_lista"], k["omision_lista"]) == (4, 2)
    k = fs.puntuar_casillas(grupo, [leida(0.2, False), leida(0.6, True), leida(0.8, True)])["cuenta"]
    assert (k["grupos_enganosos"], k["grupos_elegida_omitida"], k["estado_erroneo"]) == (1, 0, 1)
    k = fs.puntuar_casillas(grupo, [leida(0.2, False), leida(0.4, True), leida(0.6, False), leida(0.8, True)])
    assert k["cuenta"]["grupos_enganosos"] == 0

    def informe(c_omision=4, grupos=0, errores=0, tiras=0, nuevos=(0, 0, 0, 0), solo=(), parte=None, completo=True,
                paginas_c=8, n_c=176, marcadas=(40, 16, 4, 1), semilla=7, dpi=300, idiomas="spa"):
        ag, ag_om, su, su_om = marcadas
        return {"completo": completo, "parte": parte, "parametros": {"solo": list(solo)}, "casos": [{}] * 3,
                "semilla": semilla, "dpi_ocr": dpi, "idiomas": idiomas,
                "totales": {"todas": {"errores": errores, "recuadros": {"falsas": tiras, "parciales": 0},
                                      "casillas": {"estado_erroneo": 0, "invencion": 0, "grupos_enganosos": grupos}},
                            "plantilla:plantilla_c": {"paginas": paginas_c, "casillas": {
                                "n": n_c, "omision": round(c_omision * n_c / 10), "marcadas_agrupadas": ag,
                                "marcadas_agrupadas_omitidas": ag_om, "marcadas_sueltas": su,
                                "marcadas_sueltas_omitidas": su_om}}},
                "sin_formularios": {"casos": 3, "nuevos_al_encender": {
                    "producto": {"errores": nuevos[0], "perdidas": nuevos[1]},
                    "misma_lectura": {"errores": nuevos[2], "perdidas": nuevos[3]}}}}
    cr = fs.criterio_encender(informe())
    assert cr["cumple"] is True and cr["fijado_por"].startswith("organizador") and "NO autoriza" in cr["aviso"]
    assert "nadie haya visto" in cr["aviso"] and "plantillas A y B" in cr["aviso"]
    assert "16 casillas" in cr["declaracion_previa_c"] and "no puede cumplir" in cr["declaracion_previa_c"]
    malos = [informe(c_omision=5), informe(grupos=1), informe(errores=1), informe(tiras=1),
             *(informe(nuevos=tuple(int(i == k) for i in range(4))) for k in range(4)),
             informe(semilla=8), informe(dpi=200), informe(idiomas="spa+eng"),
             informe(marcadas=(40, 17, 4, 1)), informe(marcadas=(40, 16, 4, 2)),
             informe(solo=["c-limpio-1"]), informe(parte="1/8"), informe(completo=False), informe(paginas_c=7),
             informe(n_c=154)]
    assert [fs.criterio_encender(x)["cumple"] for x in malos] == [False] * len(malos)
    # Lo nuevo al encender, por caso y campo: un campo arreglado no tapa otro estropeado; un inventado que ya estaba
    # no es nuevo; una fila de tabla rota y un texto obligatorio que desaparece son pérdidas.
    def lectura(resultados, inventados, filas, faltan):
        return {"campos": {"detalle": [{"etiqueta": f"E{k}", "resultado": r} for k, r in enumerate(resultados)],
                           "inventados": [{"etiqueta": e, "valor": "1"} for e in inventados]},
                "tabla_por_fila": filas, "obligatorios_faltan": faltan}
    # Al valor erróneo desde bien, desde omitido o sin valor (el del campo vecino) y de acierto a aproximado; un
    # erróneo que ya lo era no es nuevo.
    apagada = lectura(["acierto", "valor_erroneo", "acierto", "aproximado", "omision", "acierto", "valor_erroneo"],
                      ["Viejo"], [[True, True], [True, None]], ["Pie"])
    encendida = lectura(["valor_erroneo", "acierto", "omision", "aproximado", "valor_erroneo", "aproximado",
                         "valor_erroneo"], ["Viejo", "Nuevo"], [[True, False], [True, None]], ["Pie", "Título"])
    assert fs.nuevos_al_encender(apagada, encendida) == {
        "errores": 4, "campos_erroneos": 2, "campos_aproximados": 1, "campos_inventados": 1, "perdidas": 3,
        "campos_perdidos": 1, "filas_rotas": 1, "obligatorios_perdidos": 1}
    igual = fs.nuevos_al_encender(apagada, apagada)
    assert igual["errores"] == igual["perdidas"] == 0
    sin_comparar = {**informe(), "sin_formularios": None}
    a_medias = {**informe(), "casos": [{}] * 4}                  # comparada en 3 casos de 4
    assert [fs.criterio_encender(x)["cumple"] for x in (sin_comparar, a_medias)] == [False, False]
    t = fs.resumen([{**fila, "disposicion": "plantilla_c"}])
    assert t["plantilla:plantilla_c"]["paginas"] == 1 and "plantilla:plantilla_b" not in fs.resumen([fila])
    # Las casillas de la plantilla B cuentan en ajuste (con sus vistos se ajustó); lo demás, en comprobación.
    assert all(c.conjunto_casillas == "ajuste" for c in comprobacion if c.disposicion == "plantilla_b")
    p["casillas"]["cuenta"] = {"acierto": 3}
    b_fila = {**fila, "conjunto_casillas": "ajuste"}
    t = fs.resumen([b_fila])
    assert t["conjunto:ajuste"]["casillas"] == {"acierto": 3} and t["conjunto:comprobacion"]["casillas"] == {}
    assert t["conjunto:comprobacion"]["rejillas"]["tablas"] == 3
    # Lo leído aparte en los recuadros contra lo escrito BAJO cada tira (por posición): correcta (un tramo, o varios
    # seguidos del mismo renglón, una vez), parcial (un trozo: error) o falsa (otro texto, lo de otro renglón, dos
    # veces, dos renglones); y una correcta puede no llegar al texto de la página.
    digitos = next(c for c in vistos if c.nombre == "neg_digitos-combinada")
    a, b, c3 = digitos.verdad["obligatorios"]
    assert digitos.verdad["recuadros"] == [[a], [b], [c3]]
    pos = fs.verdad_en_pagina(digitos)["recuadros_pos"]

    def sobre(*tramos):                            # la caja de una tira sobre esos tramos (renglón, índice)
        cajas = [pos[r][i] for r, i in tramos]
        x0, y0 = min(c[0] - c[2] / 2 for c in cajas), min(c[1] - c[3] / 2 for c in cajas)
        return [x0, y0, max(c[0] + c[2] / 2 for c in cajas) - x0, max(c[1] + c[3] / 2 for c in cajas) - y0]
    otra = next(f"{k:05d}" for k in range(10 ** 5) if all(f"{k:05d}" not in x for x in (a, b, c3)))
    tiras = [{"entra": a, "caja": sobre((0, 0))}, {"entra": None, "motivo": "confianza", "caja": sobre((1, 0))},
             {"entra": c3[:2], "caja": sobre((2, 0))}, {"entra": otra, "caja": sobre((1, 0))},
             {"entra": a, "caja": sobre((0, 0))}, {"entra": a + b, "caja": sobre((0, 0), (1, 0))},
             {"entra": b, "caja": sobre((0, 0))}]       # lo escrito en otro renglón, leído aquí: falsa
    Leido.texto, Leido.informe_paginas = f"Código postal {a}", {1: {"recuadros_tiras": tiras}}
    assert fs.puntuar_documento(digitos, Leido())["recuadros"] == {
        "tramos": 3, "tiras": 6, "correctas": 1, "parciales": 1, "falsas": 4, "errores": 5, "de_una_cifra": 0,
        "correctas_de_una_cifra": 0, "sin_tira": 2, "fuera_del_texto": 0}
    Leido.texto = "Código postal"
    q = fs.puntuar_documento(digitos, Leido())
    assert q["recuadros"]["fuera_del_texto"] == 1
    fila_q = {"degradacion": "limpio", "conjunto": "ajuste", "con_relectura": q, "ganancia_relectura": {}}
    assert fs.resumen([fila_q, fila_q])["conjunto:ajuste"]["recuadros"]["errores"] == 10
    fecha = next(c for c in vistos if c.nombre == "neg_fecha-limpio")
    fecha_v, pos = fecha.verdad["recuadros"], fs.verdad_en_pagina(fecha)["recuadros_pos"]
    assert [len(r) for r in fecha_v] == [len(r) for r in pos] == [3, 3]
    dia_mes = [{"entra": fecha_v[0][0] + fecha_v[0][1], "caja": sobre((0, 0), (0, 1))}]
    assert fs.puntuar_recuadros(fecha_v, dia_mes, "", pos)["correctas"] == 1
    assert fs.puntuar_recuadros(fecha_v, dia_mes, "")["falsas"] == 1               # sin posiciones, nada debajo
    q = fs.puntuar_recuadros([], [{"entra": "1", "caja": [0.1, 0.1, 0.02, 0.02]}], "1")   # sin nada escrito
    assert (q["falsas"], q["de_una_cifra"], q["correctas_de_una_cifra"]) == (1, 1, 0)
    Leido.texto, Leido.informe_paginas = izq, {}
    dudosa = next(c for c in todos if c.nombre.startswith("tabla_dudosa"))
    assert dudosa.verdad["tabla_por_celdas"] is False and todos[0].verdad["tabla_por_celdas"] is True
    assert [c.nombre for c in todos] == [c.nombre for c in fs.casos(7)]              # determinista
    c = todos[0]
    assert len(PdfReader(io.BytesIO(c.vector)).pages) == 1
    assert len(c.verdad["campos"]) == 7 and len(c.verdad["casillas"]) == 6 and len(c.verdad["tabla"]) == 4
    assert sum(x["marcada"] for x in c.verdad["casillas"][:3]) == 1                  # estado civil: una sola
    # Escaneo: la imagen degradada entra en un PDF que pypdf lee con su tamaño.
    img = fs.degradar(np.full((200, 150), 255, np.uint8), fs.DEGRADACIONES[5], 3)
    assert img.shape == (200, 150) and (img < 255).any()
    pagina = PdfReader(io.BytesIO(fs.escanear(c, img))).pages[0]
    xo = pagina["/Resources"]["/XObject"]["/Im1"].get_object()
    assert (xo["/Width"], xo["/Height"]) == (150, 200)
    # El giro de la verdad sigue al de la imagen: un punto oscuro acaba donde dice `punto_girado`.
    base = np.full((400, 300), 255, np.uint8)
    base[100, 60] = 0
    y, x = np.argwhere(fs.girar(base, 4.0) == 0)[0]
    u, v = fs.punto_girado(60 / 300, 100 / 400, 4.0, 300, 400)
    assert abs(u * 300 - x) <= 1.5 and abs(v * 400 - y) <= 1.5

    verdad = [{"etiqueta": "Nombre", "valor": "Lucía Ferrer"}, {"etiqueta": "Localidad", "valor": "Robledo"},
              {"etiqueta": "Teléfono", "valor": "600 111 222"}, {"etiqueta": "Profesión", "valor": "maestro"}]
    leido = [{"tipo": "campo", "etiqueta": "Nombre", "valor": "lucía  ferrer"},
             {"tipo": "campo", "etiqueta": "Localidad", "valor": "Rob1edo"},
             {"tipo": "campo", "etiqueta": "Telefono", "valor": "999"},
             {"tipo": "campo", "etiqueta": "Firma", "valor": "x"}]
    r = fs.puntuar_campos(verdad, leido)["cuenta"]
    assert r == {"acierto": 1, "aproximado": 0, "valor_erroneo": 2, "sin_valor": 0, "omision": 1, "invencion": 1,
                 "n": 4}

    cas_v = [{"etiqueta": "Sí", "x": 0.2, "y": 0.5, "marcada": False},
             {"etiqueta": "No", "x": 0.4, "y": 0.5, "marcada": True},
             {"etiqueta": "Otra", "x": 0.2, "y": 0.7, "marcada": True}]
    linea = {"x": 0.1, "y": 0.49, "w": 0.5, "h": 0.02}
    cas_l = [{"tipo": "casilla", "marcada": False, "etiqueta": "Sí", "caja": linea},
             {"tipo": "casilla", "marcada": False, "etiqueta": "No", "caja": linea},
             {"tipo": "casilla", "marcada": True, "etiqueta": "Otra", "caja": {"x": 0.1, "y": 0.9, "w": 0.1, "h": 0.02}}]
    k = fs.puntuar_casillas(cas_v, cas_l)["cuenta"]
    assert {x: k[x] for x in ("acierto", "estado_erroneo", "omision", "invencion", "n")} == {
        "acierto": 1, "estado_erroneo": 1, "omision": 1, "invencion": 1, "n": 3}
    t = fs.puntuar_tabla([["Concepto", "Cantidad"], ["Seguro", "3"]], "Concepto\nCantidad\nSeguro\n\n4 3")
    assert t == {"filas": 2, "filas_en_orden": 1, "celdas": 4, "celdas_leidas": 4}
    # Por celdas: cada valor con su columna y la celda vacía vacía; con rejilla dudosa, ningún separador fingido.
    t = fs.puntuar_tabla([["Concepto", "Cantidad", "Importe"], ["Seguro", "", "12,00"]],
                         "Concepto | Cantidad | Importe\n\nSeguro |  | 12,00", True)
    assert (t["filas_en_orden"], t["filas_por_celdas"], t["celdas"], t["celdas_leidas"]) == (2, 2, 5, 5)
    assert fs.puntuar_tabla([["Seguro", "", "12,00"]], "Seguro | 12,00", True)["filas_por_celdas"] == 0
    assert fs.puntuar_tabla([["Seguro", "3"]], "Seguro | 3", False)["separador_en_rejilla_dudosa"] == 1


def test_png_y_jpeg_se_envuelven_sin_decodificar_y_lo_demas_se_dice():
    """Imagen suelta: el PNG o el JPEG entra tal cual en un PDF que pdftoppm sabe dibujar (sin bibliotecas nuevas);
    lo que no se puede convertir se dice con su motivo y llega a los avisos de la página."""
    import struct
    import zlib

    from s9k_integracion.documentos import _marcar_dudosas
    from s9k_integracion.ocr import envolver_imagen

    def trozo(tipo, cuerpo):
        return struct.pack(">I", len(cuerpo)) + tipo + cuerpo + struct.pack(">I", zlib.crc32(tipo + cuerpo))

    idat = zlib.compress(b"".join(b"\x00" + bytes([255, 0, 255]) for _ in range(2)))

    def png(tipo_color, ppm=None, paleta=b""):
        ihdr = struct.pack(">IIBBBBB", 3, 2, 8, tipo_color, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", ihdr) + (trozo(b"PLTE", paleta) if paleta else b"")
                + (trozo(b"pHYs", struct.pack(">IIB", ppm, ppm, 1)) if ppm else b"")
                + trozo(b"IDAT", idat) + trozo(b"IEND", b""))

    pdf, dpi, supuesto = envolver_imagen(png(0, ppm=11811))                  # 11811 px/m = 300 ppp
    assert (dpi, supuesto) == (300, False) and idat in pdf
    pagina = PdfReader(io.BytesIO(pdf)).pages[0]
    assert [float(v) for v in pagina.mediabox] == [0, 0, 3, 2]               # un píxel por punto
    im = pagina["/Resources"]["/XObject"]["/Im"].get_object()
    assert im["/Filter"] == "/FlateDecode" and im["/DecodeParms"]["/Predictor"] == 15
    assert im["/DecodeParms"]["/Colors"] == 1 and im["/ColorSpace"] == "/DeviceGray"
    pdf, dpi, supuesto = envolver_imagen(png(3, paleta=bytes([0, 0, 0, 255, 255, 255])))
    im = PdfReader(io.BytesIO(pdf)).pages[0]["/Resources"]["/XObject"]["/Im"].get_object()
    assert im["/ColorSpace"][0] == "/Indexed" and (dpi, supuesto) == (300, True)

    app0 = b"JFIF\x00" + bytes([1, 1, 1]) + struct.pack(">HH", 200, 200) + b"\x00\x00"

    def jpeg(componentes):
        sof = bytes([8]) + struct.pack(">HH", 2, 3) + bytes([componentes]) + bytes([1, 0x11, 0]) * componentes
        return (b"\xff\xd8\xff\xe0" + struct.pack(">H", len(app0) + 2) + app0
                + b"\xff\xc0" + struct.pack(">H", len(sof) + 2) + sof + b"\xff\xd9")

    pdf, dpi, supuesto = envolver_imagen(jpeg(1))
    assert (dpi, supuesto) == (200, False) and jpeg(1) in pdf
    pagina = PdfReader(io.BytesIO(pdf)).pages[0]
    assert pagina["/Resources"]["/XObject"]["/Im"].get_object()["/Filter"] == "/DCTDecode"

    for datos, motivo in ((png(6), "png_con_transparencia"), (jpeg(4), "jpeg_cmyk_o_desconocido"),
                          (b"GIF89a" + bytes(20), "formato_sin_conversion")):
        try:
            envolver_imagen(datos)
        except ValueError as exc:
            assert str(exc) == motivo
        else:
            raise AssertionError(motivo)

    _, dudosas, avisos = _marcar_dudosas([], {1: {"casillas_no_buscadas": "png_con_transparencia"},
                                              2: {"casillas_no_buscadas": "resolucion_supuesta"}})
    assert dudosas == [] and [(a["code"], a["pagina"]) for a in avisos] == [("casillas_no_buscadas", 1)]
    assert "png_con_transparencia" in avisos[0]["message_es"]


def test_la_medicion_guarda_tras_cada_caso_reparte_corta_por_plazo_y_no_da_verde_con_errores(tmp_path, monkeypatch):
    """La medición no puede volver a cortarse sin dejar nada: plazo por caso, informe reescrito tras cada caso,
    partes para medir en paralelo que se juntan después, y código 1 si un caso falla o falta alguno."""
    import json
    import time

    class Leido:
        texto = ""
        informe_paginas: dict = {}
    medidos = []

    def medir(caso, motor, semilla):
        medidos.append(caso.nombre)
        if len(medidos) == 2:
            raise RuntimeError("falla")
        if len(medidos) == 3:                        # lo anterior ya está en disco
            parcial = json.loads((tmp_path / "p" / "formularios_sinteticos.parte-1-de-4.json").read_text())
            assert [r["caso"] for r in parcial["casos"]] == medidos[:2] and parcial["completo"] is False
        if len(medidos) == 4:
            time.sleep(5)                            # se corta por plazo
        p = fs.puntuar_documento(caso, Leido())
        return {"sin_relectura": p, "con_relectura": p, "ganancia_relectura": fs.ganancia(p, p)}
    monkeypatch.setattr(fs, "medir_caso", medir)
    monkeypatch.setattr(fs, "crear_motor", lambda *a: None)
    monkeypatch.setattr(fs, "version_tesseract", lambda: None)
    monkeypatch.setattr(fs, "admision_previa", lambda: None)
    todos = fs.casos(7)
    partes = [fs.reparto(todos, (i, 4)) for i in range(1, 5)]
    assert sorted(c.nombre for p in partes for c in p) == sorted(c.nombre for c in todos)
    assert fs.main(["--salida", str(tmp_path / "p"), "--parte", "1/4", "--plazo-caso", "0.5"]) == 1
    informe = json.loads((tmp_path / "p" / "formularios_sinteticos.parte-1-de-4.json").read_text())
    assert [r["caso"] for r in informe["casos"]] == [c.nombre for c in partes[0]] and informe["completo"]
    errores = [r["error"] for r in informe["casos"] if "error" in r]
    assert len(errores) == 2 and errores[0].startswith("RuntimeError") and errores[1].startswith("PlazoDelCaso")
    assert informe["totales"]["todas"]["errores"] == 2
    md = (tmp_path / "p" / "formularios_sinteticos.parte-1-de-4.md").read_text()
    assert "2 con error" in md and "Valor ✗" in md and "Estado ✗" in md
    # Sin errores: verde. Juntar partes: completo solo con todas.
    medidos.clear()
    medidos.extend(["x", "y", "z", "w"])            # que ningún caso más falle ni se duerma
    assert fs.main(["--salida", str(tmp_path / "q"), "--parte", "2/4"]) == 0
    sola = tmp_path / "q" / "formularios_sinteticos.parte-2-de-4.json"
    assert fs.main(["--salida", str(tmp_path / "u"), "--unir", str(sola)]) == 1             # faltan partes
    unido = json.loads((tmp_path / "u" / "formularios_sinteticos.json").read_text())
    assert unido["completo"] is False and len(unido["casos"]) == len(partes[1])
    assert sorted(unido["casos_faltantes"]) == sorted(c.nombre for i, p in enumerate(partes) if i != 1 for c in p)
    # La misma medición unida dos veces no es completa (cada caso, dos veces en los totales), aunque no falte ninguno.
    assert fs.main(["--salida", str(tmp_path / "s"), "--solo", "neg_prosa-limpio"]) == 0
    entera = tmp_path / "s" / "formularios_sinteticos.json"
    assert fs.main(["--salida", str(tmp_path / "t"), "--unir", str(entera), str(entera)]) == 1
    doble = json.loads((tmp_path / "t" / "formularios_sinteticos.json").read_text())
    assert doble["completo"] is False and doble["casos_faltantes"] == [] and len(doble["casos"]) == 2
    # No se unen partes de mediciones distintas; un --solo que no existe no da verde con 0 casos.
    assert fs.main(["--salida", str(tmp_path / "r"), "--parte", "1/4", "--semilla", "8"]) == 0
    otra = tmp_path / "r" / "formularios_sinteticos.parte-1-de-4.json"
    assert fs.main(["--salida", str(tmp_path / "v"), "--unir", str(sola), str(otra)]) == 1
    assert not (tmp_path / "v" / "formularios_sinteticos.json").exists()
    assert fs.main(["--salida", str(tmp_path / "w"), "--solo", "no_existe", "neg_prosa-limpio"]) == 1
    assert fs.main(["--salida", str(tmp_path / "w"), "--solo", "neg_prosa-limpio", "--parte", "2/2"]) == 1


def test_reparto_por_coste_determinista_para_cualquier_n_y_carpeta_de_reanudacion_por_caso(monkeypatch, tmp_path):
    """El reparto cubre todos los casos una vez, no depende del orden de entrada y equilibra el coste estimado (el
    caso más caro empieza la parte 1; ninguna parte supera a otra en más que el caso más caro). Al medir, la lectura
    con relectura usa la carpeta de reanudación de su caso y su configuración; las dos sin formularios (sin relectura
    y, solo como información, con relectura como el producto de hoy) comparten otra suya; y el tiempo de «con
    relectura» incluye la primera lectura completa."""
    todos = fs.casos(7)
    for n in (1, 3, 8):
        partes = [fs.reparto(todos, (i, n)) for i in range(1, n + 1)]
        assert sorted(c.nombre for p in partes for c in p) == sorted(c.nombre for c in todos)
        assert [c.nombre for c in fs.reparto(list(reversed(todos)), (1, n))] == \
            [c.nombre for c in reversed(partes[0])]
        cargas = [sum(fs.coste_estimado(c) for c in p) for p in partes]
        assert max(cargas) - min(cargas) <= max(fs.coste_estimado(c) for c in todos)
    caro = min(todos, key=lambda c: (-fs.coste_estimado(c), c.nombre))
    assert caro in fs.reparto(todos, (1, 8)) and fs.coste_estimado(caro) > min(fs.coste_estimado(c) for c in todos)

    from s9k_integracion.ocr import ConfigOcr
    usadas, revisiones = [], []

    class Doc:
        texto = ""
        informe_paginas: dict = {}

    def leer_pdf(datos, *, nombre, ocr, relectura):
        usadas.append((nombre, ocr.config.formularios, ocr.config.dir_reanudacion, relectura is None))
        revisiones.append(getattr(relectura, "releer_revision", None))
        return Doc()
    reloj = iter(range(0, 1000, 10))
    monkeypatch.setattr(fs, "dibujar", lambda *a: None)
    monkeypatch.setattr(fs, "recortar_region", lambda img, caso: img)
    monkeypatch.setattr(fs, "degradar", lambda img, *a: img)
    monkeypatch.setattr(fs, "escanear", lambda caso, img: b"%PDF")
    monkeypatch.setattr(fs.time, "monotonic", lambda: next(reloj))
    import s9k_integracion.documentos as documentos
    monkeypatch.setattr(documentos, "leer_pdf", leer_pdf)

    class Motor:
        def __init__(self, formularios):
            self.config = ConfigOcr(formularios=formularios)
    pdfs = [c for c in todos if c.formato == "pdf"][:2]
    filas = [fs.medir_caso(c, Motor(True), 7, Motor(False)) for c in pdfs]
    (a1, a2, a_rev, a3, a4), b1 = usadas[:5], usadas[5]
    assert a1[2] is not None and a1[2] == a2[2] == a_rev[2] and a1[1] and not a1[2] == b1[2]   # propia del caso
    assert (a1[3], a2[3], a_rev[3]) == (True, False, False)                     # sin, con y con revisión
    assert (a3[1], a3[3], a4[1], a4[3]) == (False, True, False, False)          # sin formularios: sin y con relectura
    assert a3[2] is not None and a3[2] == a4[2] != a1[2]
    seg = filas[0]["segundos"]
    assert (seg["sin_relectura"], seg["con_relectura"], seg["con_relectura_revision"], seg["sin_formularios"]) == \
        (10, 20, 20, 10)
    assert "ganancia_revision" in filas[0] and "con_relectura_revision" in filas[0]
    assert revisiones[:5] == [None, False, True, None, False]                    # solo la tercera relee revisión
    assert "sin_formularios" in filas[0] and "sin_formularios_producto" in filas[0]
    comp = fs.comparacion_sin_formularios([{"caso": c.nombre, "degradacion": "limpio", **f}
                                          for c, f in zip(pdfs, filas)])
    assert comp["casos"] == 2 and comp["sin_formularios"]["paginas"] == 2
    # La apagada como el producto, solo información: aparte, con lo que compara cada cifra.
    assert comp["informativo"]["casos"] == 2 and set(comp["nuevos_al_encender"]) == {"producto", "misma_lectura"}
    assert comp["informativo"]["nuevos_al_encender_frente_al_producto_apagado"]["errores"] == 0
    assert set(comp["lecturas_comparadas"]) == {"producto", "misma_lectura", "frente_al_producto_apagado"}


def test_la_medicion_no_gasta_su_tiempo_esperando_recursos(tmp_path, monkeypatch):
    """El plazo del caso distingue «esperando recursos» de un OCR lento; si la carga de OCR no se admite antes del
    primer caso, no se mide y se dice por qué; si los primeros casos fallan todos por lo mismo, se para; y un informe
    sin un solo caso medido no saca tablas de ceros."""
    import contextlib
    import json
    import time

    import pytest

    from s9k_integracion import recursos
    from s9k_integracion.recursos import Coordinador

    c = Coordinador(tmp_path / "cola", capacidad_mib=10 ** 5, memoria=lambda: 0, intervalo_s=0.02)
    t = c.solicitar("ocr")
    with pytest.raises(fs.PlazoDelCaso, match="esperando recursos"):
        with fs.plazo_caso(0.2):
            c.esperar(t)
    c.liberar(t)
    with pytest.raises(fs.PlazoDelCaso, match="plazo del caso agotado"):
        with fs.plazo_caso(0.2):
            time.sleep(2)

    @contextlib.contextmanager
    def sin_admitir(*a, **k):
        time.sleep(5)
        yield
    monkeypatch.setattr(recursos, "carga_pesada", sin_admitir)
    monkeypatch.setattr(fs, "bloqueos_actuales", lambda: ["sin_vigilancia: suspendida"])
    assert "sin_vigilancia: suspendida" in fs.admision_previa(0.2)
    monkeypatch.setattr(recursos, "carga_pesada", lambda *a, **k: contextlib.nullcontext())
    assert fs.admision_previa(0.2) is None

    medidos = []

    def medir(caso, motor, semilla):
        medidos.append(caso.nombre)
        raise RuntimeError(f"Tesseract murió en {len(medidos)} s")
    monkeypatch.setattr(fs, "medir_caso", medir)
    monkeypatch.setattr(fs, "crear_motor", lambda *a: None)
    monkeypatch.setattr(fs, "version_tesseract", lambda: None)
    monkeypatch.setattr(fs, "admision_previa", lambda: "la carga de OCR no se admite en 180 s: suspendida")
    assert fs.main(["--salida", str(tmp_path / "a")]) == 1 and medidos == []
    inf = json.loads((tmp_path / "a" / "formularios_sinteticos.json").read_text())
    assert "suspendida" in inf["parada"] and inf["casos"] == []
    md = (tmp_path / "a" / "formularios_sinteticos.md").read_text()
    assert "SIN RESULTADOS" in md and "## Por página" not in md and "| Grupo |" not in md
    monkeypatch.setattr(fs, "admision_previa", lambda: None)
    assert fs.main(["--salida", str(tmp_path / "b")]) == 1 and len(medidos) == fs.PARAR_TRAS_FALLOS_IGUALES
    inf = json.loads((tmp_path / "b" / "formularios_sinteticos.json").read_text())
    assert "primeros casos fallaron por lo mismo" in inf["parada"] and len(inf["casos"]) == 3
    assert "SIN RESULTADOS" in (tmp_path / "b" / "formularios_sinteticos.md").read_text()


def test_la_medicion_dice_que_casilla_se_invento_en_que_sentido_fallo_y_si_se_intento_releer():
    """Diagnóstico de la medición: [X] inventadas aparte de [ ] inventadas; estado erróneo por sentido; cada casilla
    leída con su resultado y cada línea con su secuencia (una casilla contada dos veces se ve); el producto da la
    regla que decidió cada casilla dibujada, con su caja en la página; y la relectura intentada que no ganó se dice."""
    from s9k_integracion.ocr import casillas_contadas

    verdad = [{"etiqueta": "Sí", "marcada": True, "x": 0.1, "y": 0.5}, {"etiqueta": "No", "marcada": False, "x": 0.3,
                                                                       "y": 0.5}]
    linea = {"x": 0.05, "y": 0.49, "w": 0.5, "h": 0.02}
    otra = {"x": 0.05, "y": 0.8, "w": 0.5, "h": 0.02}
    ext = ([{"tipo": "casilla", "marcada": m, "etiqueta": e, "caja": linea}
            for e, m in (("Sí", True), ("Sí", True), ("No", True), ("No", False))]
           + [{"tipo": "casilla", "marcada": True, "etiqueta": "Otra", "caja": otra}])
    r = fs.puntuar_casillas(verdad, ext)
    k = r["cuenta"]
    assert (k["acierto"], k["estado_erroneo"], k["vacia_leida_marcada"], k["marcada_leida_vacia"]) == (1, 1, 1, 0)
    assert (k["invencion"], k["invencion_marcada"], k["invencion_vacia"]) == (3, 2, 1)
    assert [x["estados"] for x in r["lineas"]] == ["[X] [X] [X] [ ]", "[X]"]
    assert [x["resultado"] for x in r["detalle"]].count("invencion") == 3
    assert fs._estado_erroneo(k) == "1 de 2 emparejadas (0 / 1)" and fs._invencion(k) == "3 ([X] 2 / [ ] 1)"
    assert fs._omision(k) == "0 de 2"
    # La regla que decidió cada casilla dibujada, con su caja proyectada sobre la página.
    cs = casillas_dibujadas(_formulario(), DPI)
    cc = conciliar_casillas(_tsv([(1, 432, 205, 200, 32, 90, "Casado")]), cs)
    det = casillas_contadas(cc, Caja(0.5, 0.0, 0.5, 1.0))["casillas_detalle"]
    assert [d["regla"] for d in det] == ["sin_tinta", "palabra_toca"] and [d["marcada"] for d in det] == [False, None]
    assert abs(det[0]["caja"][0] - (0.5 + cs[0].caja.x * 0.5)) < 1e-3
    # Relectura intentada que se quedó con la original: se dice, no sale «no relee».
    caso = fs.casos(7)[0]

    class Leido:
        texto = ""
        informe_paginas = {1: {"calidad_ocr": {"decision": "releer_mayor_resolucion"},
                               "relectura": {"dpi_relectura": 400, "zonas": [{"elegida": "original"}]}}}
    pag = fs.puntuar_documento(caso, Leido())["pagina"]
    assert pag["relectura_intentada"] and pag["zonas_elegidas"] == ["original"]
    assert fs._relectura(pag) == "intentada, original"
    assert fs._relectura({"calidad_ocr": "releer_mayor_resolucion"}) == "pedida, sin hacer"
