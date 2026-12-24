"""Formularios escaneados: casillas dibujadas, unión etiqueta-valor y la herramienta de medición sintética (su
generador y su puntuación). Sin Tesseract ni pdftoppm: imágenes dibujadas con numpy y TSV escrito a mano."""
from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import numpy as np
from pypdf import PdfReader

from s9k_integracion.ocr import LineaOcr, casillas_dibujadas, leer_pgm, lineas_de_tsv, unir_etiqueta_valor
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


def _tsv(palabras, ancho=1400, alto=500):
    cab = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    filas = [f"1\t1\t0\t0\t0\t0\t0\t0\t{ancho}\t{alto}\t-1\t"]
    for (linea, x, y, w, h, conf, texto) in palabras:
        filas.append(f"5\t1\t1\t1\t{linea}\t1\t{x}\t{y}\t{w}\t{h}\t{conf}\t{texto}")
    return "\n".join([cab, *filas])


def test_la_lectura_del_recuadro_se_sustituye_por_la_casilla():
    cs = casillas_dibujadas(_formulario(), DPI)
    # Tesseract lee los recuadros como «D» y «X» junto a sus etiquetas; una tercera línea solo tiene la casilla.
    tsv = _tsv([(1, 102, 202, 38, 38, 60, "D"), (1, 160, 205, 120, 32, 92, "Soltero"),
                (1, 402, 202, 38, 38, 55, "X"), (1, 460, 205, 120, 32, 93, "Casado")])
    lineas, *_ = lineas_de_tsv(tsv, casillas=cs)
    assert [x.texto for x in lineas] == ["[ ] Soltero [X] Casado"]
    # Sin texto en su fila, las casillas forman su propia línea (y «[ ]» no se descarta por no tener letras).
    lineas, *_ = lineas_de_tsv(_tsv([(1, 160, 405, 120, 32, 92, "Otra")]), casillas=cs)
    assert [x.texto for x in lineas] == ["Otra", "[ ] [X]"]
    # Una casilla dudosa no se escribe.
    dudosa = [fs_c for fs_c in cs]
    dudosa[1] = type(cs[1])(cs[1].caja, None, 0.07)
    lineas, *_ = lineas_de_tsv(tsv, casillas=dudosa)
    assert [x.texto for x in lineas] == ["[ ] Soltero Casado"]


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


def test_generador_verdad_y_puntuacion():
    todos = fs.casos(7)
    assert len(todos) == len(fs.DISPOSICIONES) * len(fs.DEGRADACIONES) + 2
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

    cas_v = [{"x": 0.2, "y": 0.5, "marcada": False}, {"x": 0.4, "y": 0.5, "marcada": True},
             {"x": 0.2, "y": 0.7, "marcada": True}]
    linea = {"x": 0.1, "y": 0.49, "w": 0.5, "h": 0.02}
    cas_l = [{"tipo": "casilla", "marcada": False, "caja": linea}, {"tipo": "casilla", "marcada": False, "caja": linea},
             {"tipo": "casilla", "marcada": True, "caja": {"x": 0.1, "y": 0.9, "w": 0.1, "h": 0.02}}]
    assert fs.puntuar_casillas(cas_v, cas_l)["cuenta"] == {"acierto": 1, "estado_erroneo": 1, "omision": 1,
                                                           "invencion": 1, "n": 3}
    t = fs.puntuar_tabla([["Concepto", "Cantidad"], ["Seguro", "3"]], "Concepto\nCantidad\nSeguro\n\n4 3")
    assert t == {"filas": 2, "filas_en_orden": 1, "celdas": 4, "celdas_leidas": 4}
