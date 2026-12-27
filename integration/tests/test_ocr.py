"""Ronda 3 (OCR): clasificación de páginas, página y caja conservadas, no duplicación ni mezcla.

Las pruebas de lógica usan un motor OCR doble (sin Tesseract) sobre PDF reales
escritos a mano (con texto nativo y con una imagen XObject de verdad, que pypdf
mide). Las marcadas `requiere_tesseract` (`ocr_real`) usan Tesseract y pdftoppm reales y
solo corren con `S9K_PRUEBAS_OCR_REAL=1` (el CI la fija e instala las herramientas).
"""
from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from s9k_contrato.fuente import SourceChunk, SourceKind
from s9k_contrato.ids import config_id, derive_id, sha256_de

from s9k_integracion.documentos import leer_imagen, leer_pdf
from s9k_integracion.fragmentacion import fragmentar
from s9k_integracion.ocr import ConfigOcr, LineaOcr, PaginaOcr, lineas_de_tsv
from s9k_integracion.paginas_pdf import (PAGINA_ENTERA, Caja, MedidaPagina, TipoPagina, clasificar_pagina,
                                         ocr_nuevo)

V = "boveda-ocr"
RUN = derive_id("run", V, "r")
JOB = derive_id("job", V, "j")
CFG = config_id("prueba-ocr")
#: OCR real: solo con S9K_PRUEBAS_OCR_REAL=1 (conftest); con la variable y sin las herramientas, falla.
requiere_tesseract = pytest.mark.ocr_real
NATIVO = "Rodrigo de Vivar partio de Burgos con sesenta lanzas hacia el destierro."


# ------------------------------------------------------------ PDF escrito a mano
def _pdf(paginas: list[dict]) -> bytes:
    """Cada página: {"texto": str|None, "imagen": (x, y, w, h) en puntos | None, "pixeles": (w, h, bytes) | None}."""
    objs: list[str | bytes | None] = ["<< /Type /Catalog /Pages 2 0 R >>", None,
                                      "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for p in paginas:
        recursos = "/Font << /F1 3 0 R >>"
        flujo = ""
        if p.get("imagen"):
            pw, ph, px = p.get("pixeles") or (1, 1, b"\x80")
            objs.append(f"<< /Type /XObject /Subtype /Image /Width {pw} /Height {ph} /ColorSpace /DeviceGray "
                        f"/BitsPerComponent 8 /Length {len(px)} >>\nstream\n".encode("latin-1") + px + b"\nendstream")
            recursos += f" /XObject << /Im1 {len(objs)} 0 R >>"
            x, y, w, h = p["imagen"]
            flujo += f"q {w} 0 0 {h} {x} {y} cm /Im1 Do Q "
        if p.get("texto"):
            flujo += f"BT /F1 12 Tf 72 720 Td ({p['texto']}) Tj ET"
        objs.append(f"<< /Length {len(flujo)} >>\nstream\n{flujo}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << {recursos} >> "
                    f"/Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        cuerpo = o if isinstance(o, bytes) else o.encode("latin-1")
        out += f"{i} 0 obj\n".encode() + cuerpo + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


class MotorDoble:
    """Motor OCR doble: devuelve líneas programadas por página. Registra lo que se le pide."""

    version = "doble-1"

    def __init__(self, por_pagina: dict[int, list[LineaOcr]], cajas_nativas: list[Caja] | None = None) -> None:
        self.config = ConfigOcr(procesos=1)
        self.por_pagina = por_pagina
        self._cajas = cajas_nativas or []
        self.pedidas: dict[int, tuple[Caja, ...]] = {}
        self.descripcion = {"motor": "doble", "version": self.version, "idiomas": ["spa"]}

    def leer_pagina_pdf(self, pdf, pagina, regiones, ancho_pt, alto_pt, *, confianza_minima=0.0):
        self.pedidas[pagina] = tuple(regiones)
        lineas = self.por_pagina.get(pagina, [])
        return PaginaOcr(pagina, list(lineas), None if lineas else "OCR_NO_TEXT_DETECTED", 0.01)

    def cajas_nativas(self, pdf, pagina):
        return list(self._cajas)


def _l(texto: str, caja: Caja, par: int = 1, conf: float = 0.9) -> LineaOcr:
    return LineaOcr(texto, conf, caja, len(texto.split()), (1, 1, par))


def _chunks(doc, nombre="d.pdf", max_c=4000) -> list[SourceChunk]:
    return fragmentar(doc, vault_id=V, vault_path=nombre, source_hash=sha256_de(b"x"), document_revision=1,
                      run_id=RUN, job_id=JOB, config_snapshot_id=CFG, language="es", max_caracteres=max_c,
                      created_at=datetime(2026, 12, 20, tzinfo=timezone.utc))


def _comprobar_anclaje(doc, chunks):
    """Offsets exactos, regiones con página y caja, y texto de región == texto del fragmento."""
    for c in chunks:
        assert doc.texto[c.char_start:c.char_end] == c.text
        regiones = {r.region_id: r for r in c.visual_regions}
        for s in c.offset_map:
            if s.region_id:
                r = regiones[s.region_id]
                assert r.page == s.page and r.bbox is not None
                assert r.extracted_text == c.text[s.chunk_start:s.chunk_end]


# --------------------------------------------------------- lógica pura (sin OCR)
def test_clasificacion_por_pagina_medible():
    assert clasificar_pagina(MedidaPagina(1, 0, 0.0)).tipo == TipoPagina.escaneada
    assert clasificar_pagina(MedidaPagina(1, 0, 0.0)).regiones == (PAGINA_ENTERA,)
    assert clasificar_pagina(MedidaPagina(1, 2500, 0.0)).tipo == TipoPagina.texto
    # Sello sobre un escaneo a página completa: escaneada.
    assert clasificar_pagina(MedidaPagina(1, 20, 0.95, (PAGINA_ENTERA,))).tipo == TipoPagina.escaneada
    # Texto abundante con una lámina del 20 %: mixta, y solo se lee la lámina.
    lamina = Caja(0.1, 0.5, 0.5, 0.4)
    c = clasificar_pagina(MedidaPagina(1, 2500, 0.2, (lamina,), False))
    assert c.tipo == TipoPagina.mixta and c.regiones == (lamina,)
    # Fondo a página completa bajo texto abundante, o viñeta diminuta: texto.
    assert clasificar_pagina(MedidaPagina(1, 2500, 1.0, (PAGINA_ENTERA,), False)).tipo == TipoPagina.texto
    assert clasificar_pagina(MedidaPagina(1, 2500, 0.01, (Caja(0, 0, 0.1, 0.1),), False)).tipo == TipoPagina.texto


def test_tsv_cajas_proyectadas_sobre_la_pagina_y_filtros():
    cab = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    filas = [
        "1\t1\t0\t0\t0\t0\t0\t0\t1000\t500\t-1\t",
        "5\t1\t1\t1\t1\t1\t100\t50\t200\t40\t95\tCastillo",
        "5\t1\t1\t1\t1\t2\t320\t50\t100\t40\t85\tviejo",
        "5\t1\t1\t1\t2\t1\t100\t200\t50\t40\t90\t|",          # sin alfanuméricos
        "5\t1\t2\t1\t1\t1\t100\t400\t300\t40\t30\tgarabato",   # confianza baja
    ]
    region = Caja(0.5, 0.5, 0.5, 0.5)  # cuadrante inferior derecho de la página
    lineas, descartadas, w, h = lineas_de_tsv(cab + "\n".join(filas), region=region, confianza_minima=0.6)
    assert (w, h) == (1000, 500) and descartadas == 2 and len(lineas) == 1
    l0 = lineas[0]
    assert l0.texto == "Castillo viejo" and l0.confianza == pytest.approx(0.9)
    assert l0.caja.x == pytest.approx(0.5 + 0.1 * 0.5) and l0.caja.y == pytest.approx(0.5 + 0.1 * 0.5)
    assert l0.caja.w == pytest.approx(0.32 * 0.5) and l0.caja.h == pytest.approx(0.08 * 0.5)


def test_ocr_nuevo_no_duplica_lo_nativo():
    nativa = Caja(0.1, 0.1, 0.8, 0.05)
    lineas = [_l("R0dr1go d3 V1v4r p4rt10", Caja(0.1, 0.1, 0.5, 0.04)),                 # sobre texto nativo, ilegible
              _l("sesenta lanzas hacia el destierr0", Caja(0.1, 0.8, 0.5, 0.04)),       # repetida con errata
              _l("Leyenda del grabado: Burgos 1081", Caja(0.1, 0.6, 0.5, 0.04))]        # nueva
    f = ocr_nuevo(lineas, "Rodrigo de Vivar partio de Burgos\nsesenta lanzas hacia el destierro", [nativa])
    assert [x.texto for x in f.conservadas] == ["Leyenda del grabado: Burgos 1081"] and f.repetidas == 2


def test_pdf_escaneado_y_texto_conserva_pagina_bbox_y_no_mezcla():
    datos = _pdf([{"texto": NATIVO}, {"texto": None, "imagen": (0, 0, 612, 792)}])
    caja = Caja(0.1, 0.2, 0.6, 0.03)
    motor = MotorDoble({2: [_l("El Cid entro en Valencia", caja), _l("en el anno 1094.", Caja(0.1, 0.24, 0.3, 0.03))]})
    doc = leer_pdf(datos, nombre="e.pdf", ocr=motor)
    assert doc.informe_paginas[1]["tipo"] == "texto" and doc.informe_paginas[2]["tipo"] == "escaneada"
    assert set(motor.pedidas) == {2} and motor.pedidas[2] == (PAGINA_ENTERA,)
    chunks = _chunks(doc)
    assert [c.source_kind for c in chunks] == [SourceKind.pdf_text, SourceKind.ocr]  # sin mezclar modalidades
    texto, ocr = chunks
    assert texto.ocr is None and not texto.visual_regions and texto.source_ref.pages == [1]
    assert ocr.source_ref.pages == [2] and ocr.ocr.engine == "doble" and ocr.ocr.mean_confidence == pytest.approx(0.9)
    assert "Valencia" in ocr.text and len(ocr.visual_regions) == 2
    r0 = ocr.visual_regions[0]
    assert r0.page == 2 and r0.bbox.x == pytest.approx(0.1) and r0.bbox.y == pytest.approx(0.2)
    assert r0.origin.value == "ocr"
    _comprobar_anclaje(doc, chunks)
    # Un tramo de evidencia dentro de «Valencia» se localiza en su página y su caja.
    i = ocr.text.index("Valencia")
    span = next(s for s in ocr.offset_map if s.chunk_start <= i < s.chunk_end)
    assert span.page == 2 and span.region_id == r0.region_id


def test_una_imagen_con_metadatos_largos_no_se_salta_el_tope_de_pixeles():
    """El tamaño de un JPEG va tras sus metadatos: si pasan de lo que se lee primero, se mira el fichero entero; y
    sin tamaño conocido la imagen no llega al OCR."""
    import struct

    from s9k_integracion.documentos import dimensiones_imagen
    from s9k_integracion.errores import FuenteIlegible

    def seg(marca, cuerpo):
        return b"\xff" + bytes([marca]) + struct.pack(">H", len(cuerpo) + 2) + cuerpo
    sof = bytes([8]) + struct.pack(">HH", 20_000, 20_000) + bytes([1, 1, 0x11, 0])
    jpeg = b"\xff\xd8" + seg(0xE1, bytes(40_000)) + seg(0xE2, bytes(40_000)) + seg(0xC0, sof) + b"\xff\xd9"
    assert dimensiones_imagen(jpeg[:1 << 16]) is None and dimensiones_imagen(jpeg) == (20_000, 20_000)
    for datos, codigo in ((jpeg, "imagen_demasiado_grande"),
                          (b"\xff\xd8" + seg(0xE1, bytes(100)), "imagen_sin_dimensiones")):
        with pytest.raises(FuenteIlegible) as e:
            leer_imagen(datos, nombre="foto.jpg", ocr=MotorDoble({}))
        assert e.value.codigo == codigo


def test_formularios_apagados_por_defecto_leen_como_siempre(tmp_path, monkeypatch):
    """Sin activar los formularios: el PNG y la clave de reanudación de siempre, ni casillas ni uniones (mismo texto,
    misma versión, mismos ids). Activados por configuración: PGM, y «Etiqueta:» se une con su valor."""
    import contextlib

    from s9k_integracion import ocr
    cab = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    filas = ["1\t1\t0\t0\t0\t0\t0\t0\t1000\t1000\t-1\t",
             "5\t1\t1\t1\t1\t1\t100\t100\t80\t20\t90\tNombre:", "5\t1\t1\t1\t2\t1\t500\t100\t120\t20\t90\tLucía",
             "5\t1\t1\t1\t3\t1\t100\t140\t100\t20\t90\tLocalidad:",
             "5\t1\t1\t1\t4\t1\t500\t140\t120\t20\t90\tRobledo"]
    tsv = cab + "\n".join(filas)
    pedidos = []

    def ejecutar(argv, **k):
        pedidos.append(list(argv))
        if argv[0] == "pdftoppm":
            Path(argv[-1] + (".png" if "-png" in argv else ".pgm")).write_bytes(b"P5\n4 4\n255\n" + bytes([255] * 16))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        return subprocess.CompletedProcess(argv, 0, tsv.encode(), b"")
    monkeypatch.setattr(ocr, "_ejecutar", ejecutar)
    monkeypatch.setattr(ocr, "carga_pesada", lambda *a, **k: contextlib.nullcontext())

    def motor(config):
        m = object.__new__(ocr.MotorOcr)
        m.config, m.tesseract, m.pdftoppm, m.pdftotext, m.version = config, "tesseract", "pdftoppm", None, "x"
        return m
    c = ocr.ConfigOcr()
    assert c.formularios is False
    assert c.clave("v") == "|".join(["v", "+".join(c.idiomas), str(c.psm), str(c.dpi), str(c.lado_maximo_px),
                                     str(c.confianza_minima_region), str(c.confianza_minima_linea)])
    r = motor(c).leer_pagina_pdf(tmp_path / "d.pdf", 1, (PAGINA_ENTERA,), 612, 792)
    assert "-png" in pedidos[0] and [x.texto for x in r.lineas] == ["Nombre:", "Lucía", "Localidad:", "Robledo"]
    assert (r.casillas, r.uniones_etiqueta_valor) == (0, 0)
    # Aparte, un dibujo en gris a RECUADROS_DPI solo para avisar de recuadros con contenido sin leer (mismo texto).
    gris = [x for x in pedidos if x[0] == "pdftoppm" and "-png" not in x]
    assert len(gris) == 1 and str(ocr.RECUADROS_DPI) in gris[0] and r.recuadros_sin_leer == 0
    pedidos.clear()
    r = motor(ocr.ConfigOcr(formularios=True)).leer_pagina_pdf(tmp_path / "d.pdf", 1, (PAGINA_ENTERA,), 612, 792)
    assert "-png" not in pedidos[0] and [x.texto for x in r.lineas] == ["Nombre: Lucía", "Localidad: Robledo"]
    assert ocr.ConfigOcr(formularios=True).clave("v") != c.clave("v")


def test_una_pagina_leida_con_el_detector_anterior_no_se_recupera(tmp_path):
    """El detector de casillas entra en la clave de reanudación: lo guardado con `casillas-v5` (que daba [ ] a la
    panza de una letra del título) no se recupera."""
    from s9k_integracion import ocr
    from s9k_integracion.ocr import ConfigOcr, PaginaOcr, Reanudacion

    c = ConfigOcr(formularios=True)
    actual = c.clave("5.3")
    anterior = actual.replace(ocr.DETECTOR_FORMULARIOS, "casillas-v5")
    assert ocr.DETECTOR_FORMULARIOS == "casillas-v12" and anterior != actual
    Reanudacion(tmp_path, "h" * 64, anterior).guardar(PaginaOcr(1, [], ocr.OCR_SIN_TEXTO, 0.1))
    assert Reanudacion(tmp_path, "h" * 64, anterior).cargar(1) is not None
    assert Reanudacion(tmp_path, "h" * 64, actual).cargar(1) is None


def test_tamano_de_webp_pnm_y_jpeg_con_relleno():
    """Formatos admitidos que no se pueden rechazar por no saber su tamaño."""
    import struct

    from s9k_integracion.documentos import MIME_IMAGEN, dimensiones_imagen

    def riff(trozo, datos):
        return b"RIFF" + struct.pack("<I", 4 + 8 + len(datos)) + b"WEBP" + trozo + struct.pack("<I", len(datos)) + datos
    assert dimensiones_imagen(riff(b"VP8 ", b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 640, 480))) == (640, 480)
    assert dimensiones_imagen(riff(b"VP8L", b"\x2f" + struct.pack("<I", 639 | (479 << 14)))) == (640, 480)
    assert dimensiones_imagen(riff(b"VP8X", bytes(4) + (639).to_bytes(3, "little") + (479).to_bytes(3, "little"))) \
        == (640, 480)
    assert dimensiones_imagen(b"P5\n# hecho a mano\n640 480\n255\n" + bytes(10)) == (640, 480)
    assert dimensiones_imagen(b"P1 3 2 1 0 1 0 1 0") == (3, 2)
    sof = bytes([8]) + struct.pack(">HH", 480, 640) + bytes([1, 1, 0x11, 0])
    app0 = b"JFIF\x00" + bytes(9)
    jpeg = (b"\xff\xd8\xff\xe0" + struct.pack(">H", len(app0) + 2) + app0 + b"\xff\xff\xff"      # relleno
            + b"\xff\xc0" + struct.pack(">H", len(sof) + 2) + sof + b"\xff\xd9")
    assert dimensiones_imagen(jpeg) == (640, 480)
    assert {".webp", ".pnm"} <= set(MIME_IMAGEN)


def test_pagina_de_confianza_baja_se_conserva_marcada_y_no_se_mezcla():
    """Texto OCR dudoso: no se descarta ni se da por bueno en silencio. Aviso con la página, tramos `dudoso` y
    fragmento propio, cuya confianza media es la de ese texto."""
    escaneo = {"texto": None, "imagen": (0, 0, 612, 792)}
    motor = MotorDoble({1: [_l("Acta de la reunion de vecinos", Caja(0.1, 0.2, 0.6, 0.03))],
                        2: [_l("Se acuerda pintar la fachada", Caja(0.1, 0.2, 0.6, 0.03), conf=0.3)]})
    doc = leer_pdf(_pdf([escaneo, escaneo]), nombre="b.pdf", ocr=motor, relectura=None)
    assert doc.paginas_confianza_baja == [2] and "Se acuerda pintar la fachada" in doc.texto
    (aviso,) = doc.avisos_paginas
    assert aviso["code"] == "pagina_confianza_baja" and aviso["pagina"] == 2 and "0.3" in aviso["message_es"]
    assert {t.pagina for t in doc.tramos if t.dudoso} == {2} and doc.informe_paginas[2]["texto_dudoso"]
    chunks = _chunks(doc)
    assert [c.source_ref.pages for c in chunks] == [[1], [2]]
    assert chunks[0].ocr.mean_confidence == pytest.approx(0.9) and chunks[1].ocr.mean_confidence == pytest.approx(0.3)
    assert all(c.chunking_version.endswith("+calidad-v2") for c in chunks)


def test_el_texto_cambiado_por_formularios_cambia_la_version_y_lo_demas_conserva_sus_ids():
    """Casillas escritas o etiqueta y valor unidos cambian el texto: cambia la versión y con ella el id del
    fragmento. Sin formularios, la versión y los ids de siempre."""
    lineas = {1: [_l("Acta de la reunion de vecinos", Caja(0.1, 0.2, 0.6, 0.03))]}

    class ConCasillas(MotorDoble):
        def leer_pagina_pdf(self, *a, **k):
            r = super().leer_pagina_pdf(*a, **k)
            r.casillas = 1
            return r
    datos = _pdf([{"texto": None, "imagen": (0, 0, 612, 792)}])
    sin = leer_pdf(datos, nombre="v.pdf", ocr=MotorDoble(lineas), relectura=None)
    con = leer_pdf(datos, nombre="v.pdf", ocr=ConCasillas(lineas), relectura=None)
    (a,), (b,) = _chunks(sin), _chunks(con)
    assert sin.versiones_texto == [] and con.versiones_texto[0] == "formularios-v1"
    assert [v[:7] for v in con.versiones_texto[1:]] == ["huella-"]
    assert "formularios" not in a.chunking_version and b.chunking_version.startswith(
        a.chunking_version + "+formularios-v1+huella-")
    assert a.chunk_id != b.chunk_id


def test_pdf_mixto_solo_lee_la_lamina_y_no_duplica():
    datos = _pdf([{"texto": NATIVO, "imagen": (72, 100, 300, 250)}])
    nativa = Caja(0.11, 0.08, 0.8, 0.03)
    motor = MotorDoble({1: [_l("Rodrigo de Vivar partio de Burgos con sesenta lanzas", Caja(0.11, 0.08, 0.7, 0.025)),
                            _l("Mapa: camino de Burgos a Valencia", Caja(0.2, 0.6, 0.5, 0.03))]}, [nativa])
    doc = leer_pdf(datos, nombre="m.pdf", ocr=motor)
    assert doc.informe_paginas[1]["tipo"] == "mixta"
    (reg,) = motor.pedidas[1]
    # La lámina medida: x=72/612, y desde arriba = (792-350)/792, 300x250 pt.
    assert reg.x == pytest.approx(72 / 612) and reg.y == pytest.approx(442 / 792)
    assert reg.w == pytest.approx(300 / 612) and reg.h == pytest.approx(250 / 792)
    assert doc.texto.count("Rodrigo de Vivar") == 1 and "Mapa: camino de Burgos a Valencia" in doc.texto
    assert doc.informe_paginas[1]["lineas_repetidas_con_nativo"] == 1
    chunks = _chunks(doc)
    assert [c.source_kind for c in chunks] == [SourceKind.pdf_text, SourceKind.ocr]
    assert all(c.source_ref.pages == [1] for c in chunks)
    _comprobar_anclaje(doc, chunks)


def test_sin_motor_las_paginas_escaneadas_quedan_pendientes():
    datos = _pdf([{"texto": NATIVO}, {"texto": None, "imagen": (0, 0, 612, 792)}])
    doc = leer_pdf(datos, nombre="p.pdf", ocr=None)
    assert doc.paginas_sin_texto == [2] and doc.informe_paginas[2]["ocr"] == "pendiente_sin_motor"
    assert all(not t.ocr for t in doc.tramos)


# ---------------------------- con Tesseract real (máquina de pruebas del Equipo B)
def _pgm(datos_pdf: bytes, tmp: Path, dpi: int = 150) -> tuple[int, int, bytes]:
    """Dibuja la página 1 de un PDF de texto en gris (PGM) con pdftoppm: el «escaneo»."""
    (tmp / "t.pdf").write_bytes(datos_pdf)
    subprocess.run(["pdftoppm", "-gray", "-r", str(dpi), "-singlefile", str(tmp / "t.pdf"), str(tmp / "t")],
                   check=True, capture_output=True)
    crudo = (tmp / "t.pgm").read_bytes()
    partes = crudo.split(maxsplit=4)  # P5 ancho alto max datos
    w, h = int(partes[1]), int(partes[2])
    return w, h, crudo[len(crudo) - w * h:]


@requiere_tesseract
def test_tesseract_real_pdf_escaneado_e_imagen(tmp_path):
    from s9k_integracion.ocr import MotorOcr

    w, h, px = _pgm(_pdf([{"texto": NATIVO}]), tmp_path)
    escaneado = _pdf([{"texto": None, "imagen": (0, 0, 612, 792), "pixeles": (w, h, px)}])
    motor = MotorOcr(ConfigOcr(idiomas=("spa",), dpi=150, procesos=1))
    doc = leer_pdf(escaneado, nombre="esc.pdf", ocr=motor)
    assert doc.informe_paginas[1]["tipo"] == "escaneada" and doc.ocr["version"]
    assert "Burgos" in doc.texto and "destierro" in doc.texto
    chunks = _chunks(doc)
    assert chunks and all(c.source_kind == SourceKind.ocr for c in chunks)
    _comprobar_anclaje(doc, chunks)
    burgos = next(r for c in chunks for r in c.visual_regions if "Burgos" in r.extracted_text)
    # La línea está a 72 pt del borde superior (y=720 de 792): arriba a la izquierda.
    assert burgos.page == 1 and burgos.bbox.y < 0.15 and burgos.bbox.x < 0.2
    # La misma página como imagen PNG con texto.
    subprocess.run(["pdftoppm", "-png", "-gray", "-r", "150", "-singlefile", str(tmp_path / "t.pdf"),
                    str(tmp_path / "img")], check=True, capture_output=True)
    img = leer_imagen(tmp_path / "img.png", nombre="img.png", ocr=motor)
    assert img.source_kind == SourceKind.ocr and "Burgos" in img.texto
    assert img.informe_paginas[1]["confianza_media"] > 0.5


@requiere_tesseract
def test_tesseract_real_reanudacion_por_pagina(tmp_path):
    from s9k_integracion.ocr import MotorOcr

    w, h, px = _pgm(_pdf([{"texto": NATIVO}]), tmp_path)
    pagina = {"texto": None, "imagen": (0, 0, 612, 792), "pixeles": (w, h, px)}
    datos = _pdf([pagina, pagina])
    motor = MotorOcr(ConfigOcr(idiomas=("spa",), dpi=150, procesos=2, dir_reanudacion=tmp_path / "rean"))
    primera = leer_pdf(datos, nombre="r.pdf", ocr=motor)
    segunda = leer_pdf(datos, nombre="r.pdf", ocr=motor)
    assert not any(v["reanudada"] for v in primera.informe_paginas.values())
    assert all(v["reanudada"] for v in segunda.informe_paginas.values())
    assert segunda.texto == primera.texto and [t.caja for t in segunda.tramos] == [t.caja for t in primera.tramos]



# ------------------------------------------------------------------ revisión de ad2066d9 (tanda 2, menores)
def test_reanudacion_devuelve_la_pagina_guardada_y_solo_la_definitiva(tmp_path):
    """Sin Tesseract: lo que se guardó de una página se recupera marcado como reanudado; un fallo no se guarda."""
    from s9k_integracion.ocr import Reanudacion
    r = Reanudacion(tmp_path, "h" * 64, "spa|150")
    r.guardar(PaginaOcr(pagina=3, segundos=1.5, dpi=150))
    r.guardar(PaginaOcr(pagina=4, diagnostico="tiempo_agotado"))
    p = r.cargar(3)
    assert p is not None and p.reanudada and (p.pagina, p.dpi) == (3, 150)
    assert r.cargar(4) is None and Reanudacion(None, "h" * 64, "spa|150").cargar(3) is None
    assert Reanudacion(tmp_path, "h" * 64, "eng|150").cargar(3) is None        # otra configuración, otra lectura
    # Guardada con un formato anterior (sin leer aparte los recuadros; sin mirarlos): se vuelve a leer, no se da por
    # mirada.
    import json
    f = r.dir / "p3.json"
    d = json.loads(f.read_text("utf-8"))
    for clave in ("recuadros_leidos", "recuadros_sin_leer"):
        f.write_text(json.dumps({k: v for k, v in d.items() if k != clave}), "utf-8")
        assert r.cargar(3) is None, clave


def test_regiones_por_encima_del_tope_se_cuentan_como_no_leidas():
    from s9k_integracion.paginas_pdf import MAX_REGIONES_POR_PAGINA
    rejilla = [Caja(0.25 * x, 0.3 * y, 0.24, 0.25) for y in range(3) for x in range(4)]
    cajas = tuple(rejilla[:MAX_REGIONES_POR_PAGINA + 3])            # cada una ≥ AREA_MINIMA_REGION, sin solapes
    c = clasificar_pagina(MedidaPagina(1, 2500, 0.3, cajas, False))
    assert c.tipo == TipoPagina.mixta and len(c.regiones) == MAX_REGIONES_POR_PAGINA and c.regiones_sin_leer == 3


def test_una_imagen_con_demasiados_pixeles_no_llega_al_ocr():
    import struct
    import zlib

    from s9k_integracion.documentos import MAX_PIXELES_IMAGEN, dimensiones_imagen
    from s9k_integracion.errores import FuenteIlegible

    def png(w, h):
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    assert dimensiones_imagen(png(640, 480)) == (640, 480)
    motor = MotorDoble({})
    with pytest.raises(FuenteIlegible) as e:
        leer_imagen(png(20_000, 20_000), nombre="grande.png", ocr=motor)
    assert e.value.codigo == "imagen_demasiado_grande" and 20_000 * 20_000 > MAX_PIXELES_IMAGEN
