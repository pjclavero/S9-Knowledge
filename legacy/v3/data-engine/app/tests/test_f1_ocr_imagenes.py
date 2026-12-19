# -*- coding: utf-8 -*-
"""F-1 / F-2 / F-3 · imagenes con texto impreso y PDF escaneados, con OCR LOCAL.

QUE DEFIENDE ESTA SUITE
-----------------------
1. Una imagen con texto impreso entra por el MISMO camino que el PDF (handler
   de la cola -> `run_ingest` -> adaptador -> propuestas) y sus propuestas
   dicen de que PAGINA y de que REGION (bbox) de la imagen sale la cita.
2. Un PDF escaneado ya no termina en `PDF_SIN_TEXTO_EXTRAIBLE`: pasa por el
   OCR y deja propuestas con pagina y region. En un PDF mixto, SOLO las
   paginas sin texto nativo pasan por el OCR.
3. Una imagen sin texto se DECLARA sin texto (`IMAGEN_SIN_TEXTO`, carencia
   desde el carril C, con `VISION_NO_CONFIGURADA` si no hay vision): nunca un
   «terminado» mudo, y no deja propuestas de OCR.
4. Sin Tesseract (o sin el idioma espanol): `OCR_NO_DISPONIBLE`, con frase.
5. N-1 es una LISTA DE PERMITIDOS: solo un proveedor `local` recibe material
   (vacio, `nvidia`, `remote`, `external` u `ollama` se rechazan antes de
   mandar un byte), y la comprobacion POSTERIOR rechaza un resultado que no
   es local aunque el proveedor se declarase local.
6. Los fragmentos OCR cumplen el contrato de evidencia (OCR_TEXT => bbox) y su
   region llega al grafo como escalares consultables.
7. Un dibujo (`.svg`) dice que necesita interpretacion visual (carencia
   `VISION_NO_CONFIGURADA`) y entra con su contexto, sin parar.
8-16. Segunda ronda: TIFF de varias paginas; topes de coste (paginas OCR,
   paginas sondeadas, un PDF escrito una vez y dibujado por rangos); bombas
   de descompresion e imagenes enormes; un FALLO del OCR no es «sin texto»;
   orientacion EXIF; la caja en su sitio; escaneo con pie nativo (F-3);
   Tesseract sin pdftoppm; «interpretacion visual» solo si hay algo que no es
   texto; binarios en el grupo del trabajo y temporales por ingesta.

EL OCR ES DE VERDAD. Las imagenes y los PDF se GENERAN aqui (PIL), no hay
ningun documento real en el repositorio. Estas pruebas NO se omiten si falta
Tesseract: FALLAN, con `F1 SIN OCR EN EL BANCO`. La CI lo instala
(`tesseract-ocr`, `tesseract-ocr-spa`, `poppler-utils`).

Cada aserción lleva el PREFIJO de su causa (`F1 <CAUSA>:`), que es lo que
`scripts/calibracion/mutaciones_f1_ocr_imagenes.py` exige al enrojecer.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import pytest
from PIL import Image, ImageDraw, ImageFont

_APP_DIR = Path(__file__).resolve().parents[1]
_TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(_APP_DIR), str(_TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from jobs.handlers import ingest_v3  # noqa: E402
from knowledge_v3.contracts import V3ContractError  # noqa: E402
from knowledge_v3.contracts.base import schema_validator  # noqa: E402
from knowledge_v3.multimodal import NormalizationError, normalize_bytes  # noqa: E402
from knowledge_v3.multimodal.providers.rasterizer import PdftoppmRasterizer  # noqa: E402
from knowledge_v3.multimodal.providers.tesseract import (  # noqa: E402
    TesseractNotAvailable,
    TesseractVisualProvider,
)
from knowledge_v3.multimodal.registry import default_registry  # noqa: E402
from knowledge_v3.pipeline import ingest_cli  # noqa: E402
from knowledge_v3.pipeline.errors import PipelineError  # noqa: E402
from knowledge_v3.writer import provenance as escritor_procedencia  # noqa: E402
from test_knowledge_v3_multimodal_fixtures import make_pdf, options  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"
AHORA = "2026-09-05T10:00:00Z"

#: Frases del material sintetico del propio repositorio (la nota de ejemplo),
#: con nombres que el glosario del catalogo de ejemplo conoce.
LINEAS = [
    "Sela Marrec es miembro de la Cofradia de Ambar.",
    "La Cofradia de Ambar es aliada de la Casa del Ciervo.",
]


# ---------------------------------------------------------------------------
# Material generado
# ---------------------------------------------------------------------------
def _imagen(lineas, *, ancho: int = 1900) -> Image.Image:
    alto = 110 + 80 * max(len(lineas), 1)
    imagen = Image.new("L", (ancho, alto), 255)
    dibujo = ImageDraw.Draw(imagen)
    try:
        fuente = ImageFont.truetype("DejaVuSans.ttf", 52)
    except OSError:
        fuente = ImageFont.load_default(size=52)
    y = 55
    for linea in lineas:
        dibujo.text((55, y), linea, font=fuente, fill=0)
        y += 80
    return imagen


def _png(lineas) -> bytes:
    salida = io.BytesIO()
    _imagen(lineas).save(salida, format="PNG")
    return salida.getvalue()


def _pdf_escaneado(lineas) -> bytes:
    """Un PDF que es SOLO una imagen: ni una letra de texto nativo."""
    salida = io.BytesIO()
    _imagen(lineas).save(salida, format="PDF", resolution=150.0)
    return salida.getvalue()


def _pdf_mixto() -> bytes:
    """Pagina 1 con texto nativo, pagina 2 escaneada (imagen con texto)."""
    from pypdf import PdfReader, PdfWriter

    escritor = PdfWriter()
    for datos in (make_pdf([["Bren Halloway lidera la Cofradia de Ambar."]]),
                  _pdf_escaneado(LINEAS)):
        for pagina in PdfReader(io.BytesIO(datos)).pages:
            escritor.add_page(pagina)
    salida = io.BytesIO()
    escritor.write(salida)
    return salida.getvalue()


def _tesseract() -> TesseractVisualProvider:
    """El OCR del banco. Si no esta, la prueba FALLA: nunca se omite."""
    try:
        return TesseractVisualProvider(default_language="spa")
    except TesseractNotAvailable as exc:
        pytest.fail(f"F1 SIN OCR EN EL BANCO: {exc}. Instala tesseract-ocr, "
                    "tesseract-ocr-spa y poppler-utils (la CI lo hace).")


# ---------------------------------------------------------------------------
# Un grafo VACIO que responde (la observacion del grafo no es el sujeto aqui)
# ---------------------------------------------------------------------------
class _Sesion:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, *args, **kwargs):
        return []


class _GrafoVacio:
    def session(self, **kwargs):
        return _Sesion()

    def verify_connectivity(self):
        return None

    def close(self):
        return None


@pytest.fixture
def grafo_vacio(monkeypatch):
    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", lambda: _GrafoVacio())


@pytest.fixture
def sin_ocr_instalado(tmp_path, monkeypatch):
    """Una maquina SIN Tesseract ni pdftoppm: PATH vacio y variables a nada."""
    vacio = tmp_path / "bin-vacio"
    vacio.mkdir()
    monkeypatch.setenv("PATH", str(vacio))
    monkeypatch.setenv("S9K_TESSERACT_CMD", str(vacio / "no-hay-tesseract"))
    monkeypatch.setenv("S9K_PDFTOPPM_CMD", str(vacio / "no-hay-pdftoppm"))


def _paquetes_exportados() -> list[dict]:
    raiz = Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"])
    if not raiz.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(raiz.glob("*.json"))]


def _items_exportados() -> list[dict]:
    items: list[dict] = []
    for paquete in _paquetes_exportados():
        items.extend(paquete.get("items") or [])
    return items


def _handler(fuente: Path, job_id: str) -> dict:
    return ingest_v3.handle_ingest_v3({
        "source_path": str(fuente),
        "profile_path": str(PERFIL),
        "catalog_path": str(CATALOGO),
    }, job_id=job_id)


def _ingerir_o_fallar(prefijo: str, fuente: Path, job_id: str) -> dict:
    try:
        return _handler(fuente, job_id)
    except ingest_v3.IngestV3Error as exc:
        pytest.fail(f"{prefijo} la ingesta termino en error {exc.error_code}: {exc}")


def _error_del_handler(prefijo: str, fuente: Path, job_id: str) -> ingest_v3.IngestV3Error:
    try:
        r = _handler(fuente, job_id)
    except ingest_v3.IngestV3Error as exc:
        return exc
    pytest.fail(f"{prefijo} la ingesta termino «bien» y tenia que pararse: {r}")


def _exigir_region_y_pagina(items: list[dict], pagina_esperada: int) -> None:
    assert items, "F1 SIN PROPUESTAS: la cola de revision esta vacia"
    for item in items:
        evidencia = item["evidence"]
        assert evidencia.get("page") == pagina_esperada, (
            f"F1 PAGINA PERDIDA: la evidencia no dice su pagina: {evidencia}")
        caja = evidencia.get("bbox")
        assert isinstance(caja, dict), (
            f"F1 REGION PERDIDA: la evidencia OCR no lleva su region: {evidencia}")
        assert sorted(caja) == ["height", "width", "x", "y"], (
            f"F1 REGION PERDIDA: la region no tiene sus cuatro medidas: {caja}")
        for campo, valor in caja.items():
            assert 0.0 <= valor <= 1.0, f"F1 REGION PERDIDA: {campo}={valor} fuera de [0,1]"
        assert caja["width"] < 1.0 or caja["height"] < 1.0, (
            f"F1 REGION PERDIDA: la region es la imagen entera, no la medida: {caja}")
        assert evidencia.get("media_type") == "OCR_TEXT", (
            f"F1 REGION PERDIDA: la evidencia no dice que es OCR: {evidencia}")
        marco = evidencia.get("frame")
        assert isinstance(marco, dict) and marco.get("width", 0) > 0 \
            and marco.get("height", 0) > 0, (
                f"F1 MARCO: la evidencia no trae el marco de la imagen leida: {evidencia}")
        literal = evidencia["literal_text"]
        assert literal and item["episode_text"].find(literal) >= 0, (
            f"F1 PROPUESTA SIN ANCLA: la cita {literal!r} no esta en su texto")


# ===========================================================================
# 1. La imagen entra por el handler y sus propuestas dicen pagina y region
# ===========================================================================
def test_una_imagen_con_texto_impreso_llega_a_propuestas_con_pagina_y_region(
        tmp_path, grafo_vacio):
    _tesseract()
    imagen = tmp_path / "cronica-escaneada.png"
    imagen.write_bytes(_png(LINEAS))

    r = _ingerir_o_fallar("F1 IMAGEN NO INGERIDA:", imagen, "job-f1-imagen")

    assert r["ok"] is True, f"F1 IMAGEN NO INGERIDA: {r}"
    resumen = r["resumen"]
    assert resumen["formato_detectado"] == "IMAGE", f"F1 IMAGEN NO INGERIDA: {resumen}"
    assert resumen["lectura_ocr"] is True, f"F1 IMAGEN NO INGERIDA: {resumen}"
    assert resumen["menciones"], f"F1 SIN PROPUESTAS: el OCR no alimento la extraccion: {resumen}"
    items = _items_exportados()
    _exigir_region_y_pagina(items, 1)
    for item in items:
        assert item["source_id"] == imagen.name


# ===========================================================================
# 2. El PDF escaneado pasa por el OCR (F-3)
# ===========================================================================
def test_un_pdf_escaneado_pasa_por_el_ocr_y_deja_propuestas_con_pagina_y_region(
        tmp_path, grafo_vacio):
    _tesseract()
    pdf = tmp_path / "manual-escaneado.pdf"
    pdf.write_bytes(_pdf_escaneado(LINEAS))

    r = _ingerir_o_fallar("F1 PDF SIN OCR:", pdf, "job-f1-pdf-escaneado")

    resumen = r["resumen"]
    assert resumen["paginas_del_pdf"] == 1, f"F1 PDF SIN OCR: {resumen}"
    assert resumen["paginas_con_texto"] == 0, f"F1 PDF SIN OCR: {resumen}"
    assert resumen["paginas_leidas_por_ocr"] == 1, (
        f"F1 PDF SIN OCR: la pagina escaneada no se ha leido con OCR: {resumen}")
    assert resumen["paginas_sin_texto_no_leidas"] == 0, f"F1 PDF SIN OCR: {resumen}"
    items = _items_exportados()
    assert items, f"F1 PDF SIN OCR: un PDF escaneado no ha dejado propuestas: {resumen}"
    _exigir_region_y_pagina(items, 1)


def test_en_un_pdf_mixto_solo_pasan_por_el_ocr_las_paginas_sin_texto(tmp_path):
    class _Grabadora:
        provider_kind = "local"

        def __init__(self, real):
            self.real = real
            self.paginas: list = []

        def recognize(self, request):
            self.paginas.append(request.region.page)
            return self.real.recognize(request)

    grabadora = _Grabadora(_tesseract())
    pdf = tmp_path / "mixto.pdf"
    pdf.write_bytes(_pdf_mixto())

    report = ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO,
                                   now=AHORA, visual_provider=grabadora)

    assert grabadora.paginas == [2], (
        f"F1 PDF MIXTO: el OCR se ha pedido para las paginas {grabadora.paginas}; "
        "solo la 2 no tiene texto nativo")
    norma = report["normalization_report"]
    assert norma["pdf_pages_ocr"] == [2], f"F1 PDF MIXTO: {norma}"
    assert norma["pdf_pages_with_native_text"] == 1, f"F1 PDF MIXTO: {norma}"
    assert norma["pdf_pages_pending_recognition"] == [], f"F1 PDF MIXTO: {norma}"
    assert report["ocr"] == {"disponible": True, "motivo": None}, f"F1 PDF MIXTO: {report}"


def test_un_pdf_mixto_sin_ocr_instalado_se_lee_y_dice_que_le_faltan_paginas(
        tmp_path, grafo_vacio, sin_ocr_instalado):
    pdf = tmp_path / "mixto.pdf"
    pdf.write_bytes(_pdf_mixto())

    r = _ingerir_o_fallar("F1 PDF MIXTO:", pdf, "job-f1-mixto-sin-ocr")

    assert r["resumen"]["paginas_sin_texto_no_leidas"] == 1, f"F1 PDF MIXTO: {r}"
    sin_ocr = "PDF_PAGINAS_SIN_OCR"
    assert sin_ocr in r["carencias"], (
        f"F1 PDF MIXTO: no se dice que faltan paginas porque no hay OCR: {r['carencias']}")


# ===========================================================================
# 3. Una imagen sin texto se dice sin texto
# ===========================================================================
#
# CARRIL C (2026-12): decision del operador. Sin modelo de vision, una imagen
# se procesa con OCR MAS el contexto del fichero y la corrida termina con la
# carencia declarada, SIN fallar. Una imagen sin texto ya no para con
# `IMAGEN_SIN_TEXTO`: lo DECLARA como carencia (con `VISION_NO_CONFIGURADA`),
# nunca como un «terminado» mudo.
def test_una_imagen_sin_texto_se_declara_sin_texto_y_no_deja_paquete(
        tmp_path, grafo_vacio):
    _tesseract()
    imagen = tmp_path / "pared-en-blanco.png"
    imagen.write_bytes(_png([]))

    r = _ingerir_o_fallar("F1 IMAGEN SIN TEXTO:", imagen, "job-f1-sin-texto")

    assert "IMAGEN_SIN_TEXTO" in r["carencias"], (
        f"F1 IMAGEN SIN TEXTO: no se declara que no tiene texto: {r['carencias']}")
    assert "VISION_NO_CONFIGURADA" in r["carencias"], (
        f"F1 IMAGEN SIN TEXTO: no se declara que falta la vision: {r['carencias']}")
    ocr = [i for i in _items_exportados()
           if (i.get("evidence") or {}).get("media_type") == "OCR_TEXT"]
    assert ocr == [], (
        "F1 IMAGEN SIN TEXTO: una imagen sin texto ha dejado propuestas de OCR")


def test_run_ingest_dice_imagen_sin_texto_por_su_codigo(tmp_path):
    from knowledge_v3.proveedores_ia import ConfiguracionIA

    _tesseract()
    imagen = tmp_path / "pared-en-blanco.png"
    imagen.write_bytes(_png([]))
    try:
        report = ingest_cli.run_ingest(imagen, profile_path=PERFIL,
                                       catalog_path=CATALOGO, now=AHORA,
                                       vision_config=ConfiguracionIA())
    except PipelineError as exc:
        pytest.fail(f"F1 IMAGEN SIN TEXTO: sin vision la corrida tenia que seguir: {exc.code}")
    codigos = [c["code"] for c in report["carencias"]]
    assert ingest_cli.IMAGEN_SIN_TEXTO in codigos, f"F1 IMAGEN SIN TEXTO: {codigos}"
    assert report["vision"]["motivo"] == ingest_cli.VISION_NO_CONFIGURADA, (
        f"F1 CODIGO: {report['vision']}")
    contexto = [e for e in report["procedencia_paquete"]["episodes"]
                if (e.get("metadata") or {}).get("lane") == "CONTEXTO_DE_FICHERO"]
    assert contexto and "pared en blanco" in contexto[0]["text"], (
        f"F1 IMAGEN SIN TEXTO: el contexto del fichero no entra: {contexto}")


# ===========================================================================
# 4. Sin Tesseract, o sin el idioma: error claro
# ===========================================================================
def test_sin_tesseract_una_imagen_termina_con_un_error_claro(
        tmp_path, grafo_vacio, sin_ocr_instalado):
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))

    exc = _error_del_handler("F1 SIN TESSERACT:", imagen, "job-f1-sin-tesseract")

    assert exc.error_code == "OCR_NO_DISPONIBLE", f"F1 CODIGO: {exc.error_code}: {exc}"
    mensaje = str(exc)
    assert mensaje.startswith("OCR_NO_DISPONIBLE: "), f"F1 SIN TESSERACT: {mensaje}"
    assert mensaje.find("Tesseract") >= 0, f"F1 SIN TESSERACT: la frase no dice que falta: {mensaje}"
    assert mensaje.find(str(tmp_path)) < 0, "F1 SIN TESSERACT: la frase lleva rutas"
    assert _paquetes_exportados() == [], "F1 SIN TESSERACT: ha dejado un paquete"


def test_sin_ocr_un_pdf_escaneado_termina_con_un_error_claro(tmp_path, sin_ocr_instalado):
    pdf = tmp_path / "escaneado.pdf"
    pdf.write_bytes(_pdf_escaneado(LINEAS))
    try:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    except PipelineError as exc:
        assert exc.code == ingest_cli.OCR_NO_DISPONIBLE, f"F1 SIN TESSERACT: {exc.code}"
        return
    pytest.fail("F1 SIN TESSERACT: un PDF escaneado se ha ingerido sin OCR")


def test_sin_el_idioma_pedido_tambien_es_ocr_no_disponible(tmp_path, monkeypatch):
    _tesseract()
    monkeypatch.setenv(ingest_cli.ENV_OCR_IDIOMA, "zzz")
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))
    try:
        ingest_cli.run_ingest(imagen, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    except PipelineError as exc:
        assert exc.code == ingest_cli.OCR_NO_DISPONIBLE, f"F1 SIN TESSERACT: {exc.code}"
        assert exc.message.find("tesseract-ocr-zzz") >= 0, f"F1 SIN TESSERACT: {exc.message}"
        return
    except Exception as exc:  # noqa: BLE001 - es justo el fallo que se mide
        pytest.fail(f"F1 SIN TESSERACT: sin el idioma salio {type(exc).__name__}, "
                    "no OCR_NO_DISPONIBLE")
    pytest.fail("F1 SIN TESSERACT: se ha leido con un idioma que no esta instalado")


# ===========================================================================
# 5. N-1: solo un proveedor LOCAL recibe material (lista de permitidos)
# ===========================================================================
#
# La politica NO depende de la carpeta en esta ingesta: `run_ingest` no
# enciende nunca el proveedor externo (`allow_external_providers=False` para
# TODA fuente), asi que la carpeta de la imagen no cambia nada y no se finge.
class _ProveedorNoLocal:
    """Un proveedor que NO es local. Si recibe algo, deja una marca en disco
    (la ingesta corre en un proceso hijo: un contador en memoria no se veria)."""

    name = "no-local-de-mentira"
    version = "0"

    def __init__(self, marca: Path, clase: str = "external"):
        self.marca = marca
        self.provider_kind = clase

    def recognize(self, request):
        with self.marca.open("a", encoding="utf-8") as f:
            f.write("recibido\n")
        raise AssertionError("F1 PROVEEDOR EXTERNO: ha recibido material")


#: Lo que NO es `local`: vacio, una clase que alguien invento, y los remotos.
CLASES_NO_LOCALES = ("", "nvidia", "remote", "external", "ollama")


@pytest.mark.parametrize("clase", CLASES_NO_LOCALES)
def test_la_puerta_n1_es_una_lista_de_permitidos(clase):
    from knowledge_v3.multimodal.adapters.visual import exigir_proveedor_permitido

    try:
        exigir_proveedor_permitido(clase, options())
    except NormalizationError as exc:
        assert exc.reason_code == "EXTERNAL_PROVIDER_NOT_ALLOWED", (
            f"F1 PROVEEDOR EXTERNO: {exc.reason_code}")
    else:
        pytest.fail(f"F1 PROVEEDOR EXTERNO: la clase {clase!r} pasa la puerta como si fuera local")
    exigir_proveedor_permitido("local", options())  # la unica que pasa


@pytest.mark.parametrize("clase", ["", "nvidia", "remote"])
def test_una_imagen_no_llega_a_un_proveedor_que_no_se_declara_local(
        tmp_path, grafo_vacio, monkeypatch, clase):
    marca = tmp_path / "el-externo-recibio-algo"
    no_local = _ProveedorNoLocal(marca, clase)
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))

    # La memoria del OCR deja ver la clase del proveedor que envuelve.
    envuelto = ingest_cli.OcrConMemoria(no_local)
    assert envuelto.provider_kind == clase, (
        f"F1 PROVEEDOR EXTERNO: la memoria esconde la clase: {envuelto.provider_kind!r}")

    # La ingesta directa, con el proveedor inyectado.
    try:
        ingest_cli.run_ingest(imagen, profile_path=PERFIL, catalog_path=CATALOGO,
                              now=AHORA, visual_provider=no_local)
    except PipelineError as exc:
        assert exc.code == ingest_cli.PROVEEDOR_EXTERNO_NO_PERMITIDO, (
            f"F1 PROVEEDOR EXTERNO: {exc.code}")
    else:
        pytest.fail(f"F1 PROVEEDOR EXTERNO: la ingesta ha terminado con {clase!r}")
    assert not marca.exists(), "F1 PROVEEDOR EXTERNO: la imagen llego a un proveedor no local"

    # Y por la cola: aunque el despliegue resolviera uno no local, no sale nada.
    monkeypatch.setattr(ingest_cli, "proveedor_ocr_local", lambda *a, **k: no_local)
    exc = _error_del_handler("F1 PROVEEDOR EXTERNO:", imagen, f"job-f1-no-local-{clase}")
    assert exc.error_code == "PROVEEDOR_EXTERNO_NO_PERMITIDO", (
        f"F1 CODIGO: {exc.error_code}: {exc}")
    assert not marca.exists(), "F1 PROVEEDOR EXTERNO: la imagen llego a un proveedor no local"


class _MentirosoLocal:
    """Se declara `local` por adelantado, pero su RESULTADO dice otra cosa."""

    provider_kind = "local"
    name = "mentiroso"
    version = "0"

    def __init__(self, texto: str = "Sela Marrec es miembro de la Cofradia de Ambar."):
        self.texto = texto

    def recognize(self, request):
        from knowledge_v3.multimodal.adapters.visual import MODE_OCR, VisualResult

        if request.mode != MODE_OCR:
            return None
        return VisualResult(mode=MODE_OCR, region_id=request.region.region_id,
                            confidence=0.9, text=self.texto, provider="nvidia",
                            name=self.name, version=self.version)


def test_la_comprobacion_posterior_rechaza_un_resultado_que_no_es_local(tmp_path):
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))
    try:
        ingest_cli.run_ingest(imagen, profile_path=PERFIL, catalog_path=CATALOGO,
                              now=AHORA, visual_provider=_MentirosoLocal())
    except PipelineError as exc:
        assert exc.code == ingest_cli.PROVEEDOR_EXTERNO_NO_PERMITIDO, (
            f"F1 COMPROBACION POSTERIOR: {exc.code}")
    except Exception as exc:  # noqa: BLE001 - es justo lo que se mide
        pytest.fail(f"F1 COMPROBACION POSTERIOR: la ingesta no lo dice con su codigo: "
                    f"{type(exc).__name__}")
    else:
        pytest.fail("F1 COMPROBACION POSTERIOR: se ha ingerido lo que leyo un proveedor no local")

    # Lo mismo en el adaptador PDF, pagina a pagina.
    from knowledge_v3.multimodal.adapters.pdf import PdfAdapter

    adaptador = PdfAdapter(ocr_provider=_MentirosoLocal(), rasterizer=_RasterizadorFalso())
    try:
        adaptador.extract(_fuente_pdf(make_pdf([[]])), options())
    except NormalizationError as exc:
        assert exc.reason_code == "EXTERNAL_PROVIDER_NOT_ALLOWED", (
            f"F1 COMPROBACION POSTERIOR: {exc.reason_code}")
    else:
        pytest.fail("F1 COMPROBACION POSTERIOR: el PDF acepta una pagina leida por un no local")


def test_la_traza_del_pdf_no_firma_local_lo_que_la_puerta_no_admite():
    from knowledge_v3.multimodal.adapters.pdf import PdfAdapter
    from knowledge_v3.multimodal.adapters.visual import MODE_OCR, VisualResult

    resultado = VisualResult(mode=MODE_OCR, region_id="p1", confidence=0.9,
                             text="x", provider="nvidia", name="n", version="0")
    paso = PdfAdapter._ocr_step([resultado])
    assert paso["provider"] == "external", (
        f"F1 TRAZA: la traza de un resultado no local dice {paso['provider']!r}")


def test_el_adaptador_pdf_tampoco_entrega_una_pagina_a_un_proveedor_externo(tmp_path):
    marca = tmp_path / "el-externo-recibio-algo"
    try:
        rasterizador = PdftoppmRasterizer()
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"F1 SIN OCR EN EL BANCO: {exc}")
    try:
        normalize_bytes(
            _pdf_escaneado(LINEAS), original_name="escaneado.pdf",
            original_location="fixture://escaneado.pdf", source_kind="PDF",
            mime_type="application/pdf", options=options(),
            registry=default_registry(visual_provider=_ProveedorNoLocal(marca),
                                      pdf_rasterizer=rasterizador),
        )
    except NormalizationError as exc:
        assert exc.reason_code == "EXTERNAL_PROVIDER_NOT_ALLOWED", (
            f"F1 PROVEEDOR EXTERNO: {exc.reason_code}")
    except AssertionError:
        pass  # el proveedor lo lanza al recibir: lo dice la marca de abajo
    else:
        pytest.fail("F1 PROVEEDOR EXTERNO: el PDF se normalizo con un proveedor externo")
    assert not marca.exists(), "F1 PROVEEDOR EXTERNO: una pagina llego al externo"


# ===========================================================================
# 6. Contrato de evidencia y region en el grafo
# ===========================================================================
def test_los_fragmentos_ocr_cumplen_el_contrato_de_evidencia_con_bbox():
    resultado = normalize_bytes(
        _png(LINEAS), original_name="cronica.png",
        original_location="fixture://cronica.png", source_kind="IMAGE",
        mime_type="image/png", options=options(),
        payload={"regions": [{"bbox": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                              "region_id": "full", "page": 1}]},
        registry=default_registry(visual_provider=_tesseract()),
    )
    ocr = [f for f in resultado.fragments if f.media_type == "OCR_TEXT"]
    assert len(ocr) == len(LINEAS), f"F1 CONTRATO: {len(ocr)} fragmentos OCR"
    for fragmento in ocr:
        fragmento.validate()
        assert fragmento.page == 1, f"F1 CONTRATO: pagina {fragmento.page}"
        assert isinstance(fragmento.bbox, dict), "F1 CONTRATO: fragmento OCR sin bbox"
    sin_caja = ocr[0].to_dict()
    sin_caja.pop("bbox")
    try:
        schema_validator.validate_document(sin_caja)
    except V3ContractError:
        return
    pytest.fail("F1 CONTRATO: un fragmento OCR sin bbox pasa el contrato")


def test_la_region_llega_al_grafo_como_escalares_consultables():
    resultado = normalize_bytes(
        _png(LINEAS[:1]), original_name="cronica.png",
        original_location="fixture://cronica.png", source_kind="IMAGE",
        mime_type="image/png", options=options(),
        registry=default_registry(visual_provider=_tesseract()),
    )
    fragmento = next(f for f in resultado.fragments if f.media_type == "OCR_TEXT")
    props, omitidos = escritor_procedencia.flatten_document(fragmento.to_dict())
    for campo in ("x", "y", "width", "height"):
        clave = f"bbox_{campo}"
        assert props.get(clave) == pytest.approx(fragmento.bbox[campo]), (
            f"F1 REGION EN EL GRAFO: {clave} no llega al grafo: {sorted(props)}")
    perdido = "bbox"
    assert perdido not in omitidos, f"F1 REGION EN EL GRAFO: se omite: {omitidos}"
    for campo in ("frame_width", "frame_height"):
        assert props.get(f"bbox_{campo}") == fragmento.metadata[campo], (
            f"F1 MARCO: {campo} no llega al grafo: {sorted(props)}")

    texto = dict(fragmento.to_dict())
    texto.pop("bbox")
    props_texto, _ = escritor_procedencia.flatten_document(texto)
    assert not [k for k in props_texto if k.startswith("bbox_")], (
        "F1 REGION EN EL GRAFO: un fragmento sin region gana una region inventada")


# ===========================================================================
# 7. Dibujos, mapas y diagramas: necesitan interpretacion visual (F-5)
# ===========================================================================
def test_un_dibujo_svg_dice_que_necesita_interpretacion_visual(tmp_path, grafo_vacio):
    # CARRIL C: ya no para. Entra con su contexto (nombre, carpeta y los
    # textos que el SVG declara) y la carencia de vision se DICE.
    dibujo = tmp_path / "mapa-del-valle.svg"
    dibujo.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        '<title>Sela Marrec en el valle</title>'
        '<rect width="10" height="10"/></svg>', encoding="utf-8")

    r = _ingerir_o_fallar("F1 DIBUJO:", dibujo, "job-f1-svg")

    assert "VISION_NO_CONFIGURADA" in r["carencias"], (
        f"F1 DIBUJO: no se declara que falta la interpretacion visual: {r['carencias']}")
    assert r["resumen"]["formato_detectado"] == "DIAGRAM", f"F1 DIBUJO: {r['resumen']}"


# ===========================================================================
# 8. Material y dobles de la segunda ronda
# ===========================================================================
def _fuente_pdf(datos: bytes, nombre: str = "doc.pdf"):
    from knowledge_v3.multimodal.base import SourceInput

    return SourceInput(data=datos, original_name=nombre,
                       original_location=f"fixture://{nombre}",
                       mime_type="application/pdf", source_kind="PDF")


class _RasterizadorFalso:
    """Dibuja cualquier pagina como un PNG minimo, sin pdftoppm. Anota cuales."""

    def __init__(self, fallan=()):
        self.paginas: list = []
        self.fallan = set(fallan)

    def rasterize(self, data, page):
        self.paginas.append(page)
        if page in self.fallan:
            raise RuntimeError("no se puede dibujar")
        salida = io.BytesIO()
        Image.new("L", (8, 8), 255).save(salida, format="PNG")
        return salida.getvalue()


class _OcrLocalPorPagina:
    """OCR local de mentira: devuelve el texto que se le da para cada pagina."""

    provider_kind = "local"
    name = "ocr-por-pagina"
    version = "0"

    def __init__(self, textos=None, defecto="Sela Marrec es miembro de la Cofradia de Ambar."):
        self.textos = dict(textos or {})
        self.defecto = defecto
        self.paginas: list = []

    def recognize(self, request):
        from knowledge_v3.multimodal.adapters.visual import MODE_OCR, VisualResult

        if request.mode != MODE_OCR:
            return None
        self.paginas.append(request.region.page)
        texto = self.textos.get(request.region.page, self.defecto)
        return VisualResult(
            mode=MODE_OCR, region_id=request.region.region_id,
            confidence=0.9 if texto else 0.0, text=texto, provider="local",
            name=self.name, version=self.version,
            metadata={} if texto else {"diagnostic": "OCR_NO_TEXT_DETECTED"})


def _pdf_de_imagenes(imagenes) -> bytes:
    """Un PDF escaneado de varias paginas: una imagen por pagina, sin texto nativo."""
    salida = io.BytesIO()
    imagenes = list(imagenes)
    imagenes[0].save(salida, format="PDF", resolution=150.0, save_all=True,
                     append_images=imagenes[1:])
    return salida.getvalue()


def _tiff(imagenes) -> bytes:
    salida = io.BytesIO()
    imagenes = list(imagenes)
    imagenes[0].save(salida, format="TIFF", save_all=True, append_images=imagenes[1:])
    return salida.getvalue()


def _png_bomba(lado: int = 30000) -> bytes:
    """Una PNG de pocos bytes que DECLARA `lado` x `lado` pixeles."""
    import struct
    import zlib

    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return (struct.pack(">I", len(datos)) + tipo + datos
                + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF))

    cabecera = struct.pack(">IIBBBBB", lado, lado, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", cabecera)
            + trozo(b"IDAT", zlib.compress(b"\x00" * 16)) + trozo(b"IEND", b""))


def _pdf_con_imagen(lineas, pie: str = "Escaneado con CamScanner", *,
                    cuerpo: Optional[str] = None, forma: bool = False,
                    paginas: int = 1, imagen: Optional[Image.Image] = None,
                    girada: bool = False) -> bytes:
    """`paginas` paginas, cada una una IMAGEN a pagina completa con texto nativo.

    * `pie`: texto nativo corto en la franja de abajo (un escaneo de movil);
    * `cuerpo`: texto nativo en MITAD de la pagina (una lamina ilustrada, o
      un sello en el centro de un escaneo);
    * `forma`: la imagen se dibuja DENTRO de un Form XObject (un escaneo
      envuelto, como lo dejan algunos programas de escaneo);
    * `girada`: escaneo APAISADO guardado en vertical con `/Rotate 90`: el pie
      se escribe girado junto al borde DERECHO del espacio de usuario, que es
      el de abajo en pantalla.
    La imagen es UN objeto compartido por todas las paginas.
    """
    import zlib

    imagen = imagen if imagen is not None else _imagen(lineas)
    ancho, alto = imagen.size
    ancho_pt, alto_pt = ancho * 72 / 150, alto * 72 / 150
    datos = zlib.compress(imagen.tobytes())
    dibujo = (f"q {ancho_pt:.2f} 0 0 {alto_pt:.2f} 0 0 cm /Im0 Do Q" if not forma
              else "q /Fm0 Do Q")
    if girada:
        texto = f"BT /F1 7 Tf 0 1 -1 0 {ancho_pt - 3:.2f} {alto_pt * 0.4:.2f} Tm ({pie}) Tj ET"
    else:
        texto = f"BT /F1 7 Tf {max(ancho_pt - 120, 5):.2f} 3 Td ({pie}) Tj ET"
    if cuerpo:
        texto += f"\nBT /F1 9 Tf 20 {alto_pt / 2:.2f} Td ({cuerpo}) Tj ET"
    contenido = f"{dibujo}\n{texto}".encode("latin-1")
    xobjetos = "/Fm0 7 0 R" if forma else "/Im0 6 0 R"
    primera = 8
    objetos = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: (f"<< /Type /Pages /Count {paginas} /Kids ["
            + " ".join(f"{primera + i} 0 R" for i in range(paginas)) + "] >>").encode(),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        5: f"<< /Length {len(contenido)} >>\nstream\n".encode() + contenido + b"\nendstream",
        6: (f"<< /Type /XObject /Subtype /Image /Width {ancho} /Height {alto} "
            "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode "
            f"/Length {len(datos)} >>\nstream\n").encode() + datos + b"\nendstream",
    }
    if forma:
        dentro = f"q {ancho_pt:.2f} 0 0 {alto_pt:.2f} 0 0 cm /Im0 Do Q".encode()
        objetos[7] = (f"<< /Type /XObject /Subtype /Form /BBox [0 0 {ancho_pt:.2f} "
                      f"{alto_pt:.2f}] /Resources << /XObject << /Im0 6 0 R >> >> "
                      f"/Length {len(dentro)} >>\nstream\n").encode() + dentro + b"\nendstream"
    for i in range(paginas):
        objetos[primera + i] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {ancho_pt:.2f} {alto_pt:.2f}] "
            + ("/Rotate 90 " if girada else "")
            + f"/Resources << /Font << /F1 3 0 R >> /XObject << {xobjetos} >> >> "
            "/Contents 5 0 R >>").encode()
    salida = bytearray(b"%PDF-1.4\n")
    posiciones = {}
    for numero in sorted(objetos):
        posiciones[numero] = len(salida)
        salida += f"{numero} 0 obj\n".encode() + objetos[numero] + b"\nendobj\n"
    xref = len(salida)
    total = max(objetos) + 1
    salida += f"xref\n0 {total}\n".encode() + b"0000000000 65535 f \n"
    for numero in range(1, total):
        if numero in posiciones:
            salida += f"{posiciones[numero]:010d} 00000 n \n".encode()
        else:
            salida += b"0000000000 65535 f \n"
    salida += (f"trailer\n<< /Size {total} /Root 1 0 R >>\n"
               f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(salida)


def _pdf_camscanner(lineas, pie: str = "Escaneado con CamScanner") -> bytes:
    """Una pagina que es una IMAGEN (el escaneo) con un pie de texto nativo corto."""
    return _pdf_con_imagen(lineas, pie)


def _normalizar_imagen(datos: bytes, nombre: str = "imagen.png", mime: str = "image/png",
                       proveedor=None):
    return normalize_bytes(
        datos, original_name=nombre, original_location=f"fixture://{nombre}",
        source_kind="IMAGE", mime_type=mime, options=options(),
        payload=ingest_cli._regiones_de_la_imagen(datos),
        registry=default_registry(visual_provider=proveedor or _tesseract()),
    )


# ===========================================================================
# 9. Imagenes de varias paginas (TIFF): cada pagina con su numero (P1)
# ===========================================================================
def test_un_tiff_de_tres_paginas_lee_la_2_y_la_3_y_declara_la_1(tmp_path, grafo_vacio):
    _tesseract()
    datos = _tiff([_imagen([]), _imagen(LINEAS[:1]), _imagen(LINEAS[1:])])

    resultado = _normalizar_imagen(datos, "cronica.tiff", "image/tiff")
    paginas = sorted({f.page for f in resultado.fragments if f.media_type == "OCR_TEXT"})
    assert paginas == [2, 3], f"F1 TIFF MULTIPAGINA: el OCR ha leido las paginas {paginas}"
    norma = resultado.report
    assert norma.get("visual_ocr_without_text") == [1], (
        f"F1 TIFF MULTIPAGINA: la pagina 1 en blanco no se declara: {norma}")

    tiff = tmp_path / "cronica.tiff"
    tiff.write_bytes(datos)
    r = _ingerir_o_fallar("F1 TIFF MULTIPAGINA:", tiff, "job-f1-tiff")
    assert r["resumen"].get("regiones_de_la_imagen") == 3, f"F1 TIFF MULTIPAGINA: {r['resumen']}"
    assert r["resumen"].get("paginas_de_la_imagen_sin_texto") == 1, (
        f"F1 TIFF MULTIPAGINA: {r['resumen']}")
    assert "IMAGEN_PAGINAS_SIN_TEXTO" in r["carencias"], f"F1 TIFF MULTIPAGINA: {r['carencias']}"
    for item in _items_exportados():
        assert item["evidence"].get("page") in (2, 3), (
            f"F1 TIFF MULTIPAGINA: evidencia sin su pagina: {item['evidence']}")


def test_un_fallo_de_una_pagina_del_tiff_se_declara_como_fallo_de_esa_pagina(tmp_path):
    from knowledge_v3.multimodal.adapters.visual import MODE_OCR
    from knowledge_v3.multimodal.providers import tesseract as modulo

    class _FallaEnLaPagina2(TesseractVisualProvider):
        def recognize(self, request):
            # El doble responde SOLO a lo que responde el proveedor real: una
            # peticion OCR. A una de descripcion el real dice `None`; contestarle
            # en modo OCR es romper el contrato, y el adaptador lo rechaza.
            if request.region.page == 2 and request.mode == MODE_OCR:
                return modulo._empty_result(request.region.region_id, self.version,
                                            modulo.OCR_FALLIDO)
            return super().recognize(request)

    proveedor = _FallaEnLaPagina2(default_language="spa")
    datos = _tiff([_imagen(LINEAS[:1]), _imagen(LINEAS[1:])])
    resultado = _normalizar_imagen(datos, "cronica.tiff", "image/tiff", proveedor)
    assert resultado.report.get("visual_ocr_failed") == {"2": "OCR_FALLIDO"}, (
        f"F1 FALLO NO ES SIN TEXTO: {resultado.report}")
    assert not resultado.report.get("visual_ocr_without_text"), (
        f"F1 FALLO NO ES SIN TEXTO: un fallo se cuenta como pagina sin texto: {resultado.report}")


# ===========================================================================
# 10. Coste acotado: tope de paginas OCR y de paginas sondeadas (P2)
# ===========================================================================
def test_el_pdf_lee_con_ocr_hasta_el_tope_y_declara_el_resto():
    from knowledge_v3.multimodal.adapters.pdf import OCR_FUERA_DE_TOPE, PdfAdapter

    ocr = _OcrLocalPorPagina()
    adaptador = PdfAdapter(ocr_provider=ocr, rasterizer=_RasterizadorFalso(), max_ocr_pages=2)
    salida = adaptador.extract(_fuente_pdf(make_pdf([[]] * 5)), options())

    assert ocr.paginas == [1, 2], f"F1 TOPE DE PAGINAS: el OCR ha leido {ocr.paginas}"
    assert salida.report.get("pdf_pages_ocr_over_limit") == [3, 4, 5], (
        f"F1 TOPE DE PAGINAS: {salida.report}")
    pendientes = [e for e in salida.episodes if e.text is None]
    assert [e.page for e in pendientes] == [3, 4, 5], f"F1 TOPE DE PAGINAS: {pendientes}"
    assert all(e.metadata.get("ocr_diagnostic") == OCR_FUERA_DE_TOPE for e in pendientes), (
        "F1 TOPE DE PAGINAS: las paginas sin leer no dicen que pasaron del tope")
    resumen = ingest_v3._paginas_del_pdf({"normalization_report": salida.report})
    assert resumen.get("paginas_ocr_fuera_de_tope") == 3, f"F1 TOPE DE PAGINAS: {resumen}"
    assert resumen.get("paginas_sin_texto_no_leidas") == 0, (
        f"F1 TOPE DE PAGINAS: las del tope se cuentan como «sin texto»: {resumen}")


def test_el_tope_de_paginas_ocr_sale_de_la_configuracion_del_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("S9K_OCR_MAX_PAGINAS", "1")
    pdf = tmp_path / "escaneado.pdf"
    pdf.write_bytes(make_pdf([[]] * 3))
    ocr = _OcrLocalPorPagina()
    report = ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA,
                                   visual_provider=ocr, pdf_rasterizer=_RasterizadorFalso())
    norma = report["normalization_report"]
    assert norma.get("pdf_pages_ocr") == [1], f"F1 TOPE DE PAGINAS: {norma}"
    assert norma.get("pdf_pages_ocr_over_limit") == [2, 3], f"F1 TOPE DE PAGINAS: {norma}"


def test_la_sonda_previa_tiene_tope_de_paginas():
    from knowledge_v3.multimodal.adapters.pdf import probe_native_text

    sonda = probe_native_text(make_pdf([[]] * 6), max_pages=2)
    assert sonda.first_page is None and sonda.pages == 6
    assert sonda.probed_pages == 2, (
        f"F1 TOPE DE PAGINAS: la sonda ha mirado {sonda.probed_pages} paginas de 2")


def test_el_pdf_se_escribe_una_vez_y_se_dibuja_por_rangos(monkeypatch):
    from knowledge_v3.multimodal.providers import rasterizer as modulo

    llamadas: list = []
    real = modulo._proceso.ejecutar

    def espia(argv, **kw):
        llamadas.append(list(argv))
        return real(argv, **kw)

    monkeypatch.setattr(modulo._proceso, "ejecutar", espia)
    try:
        rasterizador = PdftoppmRasterizer(lote=8)
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"F1 SIN OCR EN EL BANCO: {exc}")
    datos = _pdf_de_imagenes([_imagen(LINEAS[:1])] * 3)
    with rasterizador.sesion(datos) as sesion:
        dibujadas = list(sesion.paginas([1, 2, 3]))
    assert [(p, png is not None) for p, png, _ in dibujadas] == [(1, True), (2, True), (3, True)]
    assert len(llamadas) == 1, f"F1 COSTE: {len(llamadas)} llamadas a pdftoppm para 3 paginas"
    argv = llamadas[0]
    assert argv[argv.index("-f") + 1] == "1" and argv[argv.index("-l") + 1] == "3", argv


# ===========================================================================
# 11. Imagenes enormes, bombas y fallos que no son «sin texto» (P2)
# ===========================================================================
def test_una_bomba_de_descompresion_no_se_abre_y_tiene_su_codigo(tmp_path):
    proveedor = _tesseract()
    from knowledge_v3.multimodal.adapters.visual import (
        FULL_REGION_BBOX, MODE_OCR, VisualRegion, VisualRequest)

    resultado = proveedor.recognize(VisualRequest(
        mode=MODE_OCR, region=VisualRegion(bbox=dict(FULL_REGION_BBOX), region_id="full",
                                           page=1),
        data=_png_bomba(), mime_type="image/png"))
    assert resultado.metadata.get("diagnostic") == "OCR_IMAGEN_DEMASIADO_GRANDE", (
        f"F1 IMAGEN ENORME: {resultado.metadata}")

    bomba = tmp_path / "bomba.png"
    bomba.write_bytes(_png_bomba())
    try:
        ingest_cli.run_ingest(bomba, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    except PipelineError as exc:
        assert exc.code == ingest_cli.IMAGEN_DEMASIADO_GRANDE, f"F1 IMAGEN ENORME: {exc.code}"
    else:
        pytest.fail("F1 IMAGEN ENORME: una bomba de descompresion se ha ingerido")
    assert "IMAGEN_DEMASIADO_GRANDE" in ingest_v3.PERMANENTES, "F1 CODIGO: se reintentaria"


def _texto_en(ancho: int, alto: int, x: int, y: int, texto: str) -> bytes:
    imagen = Image.new("L", (ancho, alto), 255)
    try:
        fuente = ImageFont.truetype("DejaVuSans.ttf", 52)
    except OSError:
        fuente = ImageFont.load_default(size=52)
    ImageDraw.Draw(imagen).text((x, y), texto, font=fuente, fill=0)
    salida = io.BytesIO()
    imagen.save(salida, format="PNG")
    return salida.getvalue()


def test_una_imagen_grande_y_legitima_se_reduce_y_su_caja_sigue_en_su_sitio():
    # 6400 px de ancho: pasa del lado que se entrega a Tesseract y se REDUCE.
    # El texto empieza en la MITAD: si la reduccion descolocara la caja (cajas
    # medidas sobre la imagen reducida y proyectadas como si fuera la
    # original), caeria hacia la izquierda.
    resultado = _normalizar_imagen(_texto_en(6400, 300, 3200, 100, "Cofradia de Ambar"))
    ocr = [f for f in resultado.fragments if f.media_type == "OCR_TEXT"]
    assert ocr, "F1 IMAGEN ENORME: una imagen grande y legitima no se ha leido"
    caja = ocr[0].bbox
    assert abs(caja["x"] - 0.5) < 0.02, (
        f"F1 IMAGEN ENORME: la caja no esta donde esta el texto (x~0.50): {caja}")
    assert ocr[0].metadata.get("frame_width") == 6400, (
        f"F1 MARCO: el marco no es el de la imagen original: {ocr[0].metadata}")


def test_una_imagen_ilegible_dice_imagen_ilegible(tmp_path, grafo_vacio):
    _tesseract()
    rota = tmp_path / "rota.png"
    rota.write_bytes(b"esto no es una imagen, aunque se llame .png")
    exc = _error_del_handler("F1 IMAGEN ILEGIBLE:", rota, "job-f1-ilegible")
    assert exc.error_code == "IMAGEN_ILEGIBLE", f"F1 CODIGO: {exc.error_code}: {exc}"
    assert exc.retryable is False, "F1 CODIGO: una imagen rota no se arregla al reintentar"


def test_un_ocr_que_falla_no_se_llama_sin_texto(tmp_path):
    class _TesseractQueFalla(TesseractVisualProvider):
        def _run(self, argv):
            if "tsv" in argv:
                raise subprocess.CalledProcessError(1, argv)
            return super()._run(argv)

    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))
    try:
        ingest_cli.run_ingest(imagen, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA,
                              visual_provider=_TesseractQueFalla(default_language="spa"))
    except PipelineError as exc:
        assert exc.code == ingest_cli.OCR_FALLIDO, (
            f"F1 FALLO NO ES SIN TEXTO: un OCR roto se ha dicho {exc.code}")
    else:
        pytest.fail("F1 FALLO NO ES SIN TEXTO: se ha ingerido con un OCR que falla")
    assert "OCR_FALLIDO" in ingest_v3.CODIGOS, "F1 CODIGO: OCR_FALLIDO sin frase"


def test_si_la_pagina_1_agota_su_plazo_se_sigue_con_la_2(tmp_path, grafo_vacio, monkeypatch):
    from knowledge_v3.multimodal.providers import rasterizer as modulo

    real = modulo._proceso.ejecutar

    def plazo_agotado_en_la_1(argv, **kw):
        # `_proceso.ejecutar` lo comparten pdftoppm y Tesseract (mismo grupo de
        # procesos, por diseno): el doble solo agota el plazo del DIBUJO de la
        # pagina 1 (`pdftoppm -f 1`); `tesseract --version` y el OCR pasan.
        if "-f" in argv and argv[argv.index("-f") + 1] == "1":
            raise subprocess.TimeoutExpired(argv, kw.get("timeout", 0))
        return real(argv, **kw)

    monkeypatch.setattr(modulo._proceso, "ejecutar", plazo_agotado_en_la_1)
    try:
        rasterizador = PdftoppmRasterizer()
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"F1 SIN OCR EN EL BANCO: {exc}")
    datos = _pdf_de_imagenes([_imagen(LINEAS[:1]), _imagen(LINEAS[1:])])
    with rasterizador.sesion(datos) as sesion:
        dibujadas = list(sesion.paginas([1, 2]))
    assert dibujadas[0] == (1, None, "OCR_TIEMPO_AGOTADO"), f"F1 PLAZO: {dibujadas[0][::2]}"
    assert dibujadas[1][0] == 2 and dibujadas[1][1], "F1 PLAZO: la pagina 2 no se ha dibujado"

    # Por la cola: la comprobacion previa no se para en la 1, la corrida lee
    # la 2, y la 1 se declara como FALLO con su motivo (no como «sin texto»).
    _tesseract()
    monkeypatch.setattr(ingest_cli, "rasterizador_local", lambda *a, **k: rasterizador)
    pdf = tmp_path / "dos-paginas.pdf"
    pdf.write_bytes(datos)
    r = _ingerir_o_fallar("F1 PLAZO:", pdf, "job-f1-plazo")
    resumen = r["resumen"]
    assert resumen.get("paginas_con_fallo_de_ocr") == {"1": "OCR_TIEMPO_AGOTADO"}, (
        f"F1 FALLO NO ES SIN TEXTO: {resumen}")
    assert resumen.get("paginas_leidas_por_ocr") == 1, f"F1 PLAZO: {resumen}"
    assert resumen.get("paginas_sin_texto_no_leidas") == 0, (
        f"F1 FALLO NO ES SIN TEXTO: la pagina que fallo cuenta como sin texto: {resumen}")
    assert "PDF_PAGINAS_OCR_FALLIDO" in r["carencias"], f"F1 FALLO NO ES SIN TEXTO: {r}"


# ===========================================================================
# 12. Orientacion EXIF y caja en su sitio (P2, P3)
# ===========================================================================
def test_una_foto_con_orientacion_exif_6_se_lee_derecha():
    derecha = _imagen(LINEAS[:1])
    # Orientation=6: para verla bien hay que girarla 90 grados a la derecha;
    # luego lo que se guarda esta girado 90 grados a la izquierda.
    guardada = derecha.rotate(90, expand=True)
    exif = Image.Exif()
    exif[0x0112] = 6
    salida = io.BytesIO()
    guardada.convert("RGB").save(salida, format="JPEG", quality=95, exif=exif.tobytes())

    resultado = _normalizar_imagen(salida.getvalue(), "foto.jpg", "image/jpeg")
    texto = " ".join(f.literal_text for f in resultado.fragments if f.media_type == "OCR_TEXT")
    assert texto.find("Cofradia") >= 0, f"F1 EXIF: la foto girada no se ha leido: {texto!r}"
    marco = next(f.metadata for f in resultado.fragments if f.media_type == "OCR_TEXT")
    assert marco["frame_width"] > marco["frame_height"], (
        f"F1 EXIF: el marco no esta en coordenadas orientadas: {marco}")


def test_la_caja_coincide_con_la_posicion_real_del_texto():
    resultado = _normalizar_imagen(_texto_en(2000, 1000, 1000, 600, "Cofradia de Ambar"))
    ocr = [f for f in resultado.fragments if f.media_type == "OCR_TEXT"]
    assert ocr, "F1 CAJA: no se ha leido el texto"
    caja = ocr[0].bbox
    assert abs(caja["x"] - 0.5) < 0.03 and abs(caja["y"] - 0.6) < 0.04, (
        f"F1 CAJA: la caja no esta donde esta el texto (x~0.50, y~0.60): {caja}")


# ===========================================================================
# 13. F-3: un escaneo con pie de texto nativo (CamScanner) va al OCR
# ===========================================================================
def test_una_pagina_escaneada_con_pie_nativo_pasa_por_el_ocr():
    from knowledge_v3.multimodal.adapters.pdf import (
        IMAGEN_DOMINANTE, cobertura_de_imagen, motivo_de_ocr)
    from pypdf import PdfReader

    datos = _pdf_camscanner(LINEAS)
    pagina = PdfReader(io.BytesIO(datos)).pages[0]
    texto = pagina.extract_text() or ""
    assert texto.find("CamScanner") >= 0, f"material: el pie nativo no se extrae: {texto!r}"
    assert cobertura_de_imagen(pagina) > 0.9, "material: la imagen no cubre la pagina"
    assert motivo_de_ocr(pagina, texto) == IMAGEN_DOMINANTE, (
        "F1 ESCANEO CON PIE: una pagina que es una imagen se da por texto nativo por su pie")

    try:
        rasterizador = PdftoppmRasterizer()
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"F1 SIN OCR EN EL BANCO: {exc}")
    resultado = normalize_bytes(
        datos, original_name="camscanner.pdf", original_location="fixture://camscanner.pdf",
        source_kind="PDF", mime_type="application/pdf", options=options(),
        registry=default_registry(visual_provider=_tesseract(), pdf_rasterizer=rasterizador))
    assert resultado.report.get("pdf_pages_ocr") == [1], (
        f"F1 ESCANEO CON PIE: la pagina no ha pasado por el OCR: {resultado.report}")
    leido = " ".join(f.literal_text for f in resultado.fragments if f.media_type == "OCR_TEXT")
    assert leido.find("Cofradia") >= 0, f"F1 ESCANEO CON PIE: {leido!r}"


def test_una_pagina_de_texto_nativo_de_verdad_no_pasa_por_el_ocr():
    from knowledge_v3.multimodal.adapters.pdf import motivo_de_ocr
    from pypdf import PdfReader

    pagina = PdfReader(io.BytesIO(make_pdf([["Bren Halloway lidera la Cofradia de Ambar."]])))
    pagina = pagina.pages[0]
    assert motivo_de_ocr(pagina, pagina.extract_text() or "") is None, (
        "F1 ESCANEO CON PIE: una pagina de texto se manda al OCR")


# ===========================================================================
# 14. Sin pdftoppm (con Tesseract): las paginas escaneadas se declaran
# ===========================================================================
def test_con_tesseract_pero_sin_pdftoppm_las_paginas_escaneadas_se_declaran(
        tmp_path, grafo_vacio, monkeypatch):
    _tesseract()
    monkeypatch.setenv("S9K_PDFTOPPM_CMD", str(tmp_path / "no-hay-pdftoppm"))
    pdf = tmp_path / "mixto.pdf"
    pdf.write_bytes(_pdf_mixto())

    r = _ingerir_o_fallar("F1 SIN PDFTOPPM:", pdf, "job-f1-sin-pdftoppm")
    assert r["resumen"]["paginas_sin_texto_no_leidas"] == 1, f"F1 SIN PDFTOPPM: {r['resumen']}"
    assert "PDF_PAGINAS_SIN_OCR" in r["carencias"], (
        f"F1 SIN PDFTOPPM: no se dice que faltan paginas porque no hay OCR: {r['carencias']}")


# ===========================================================================
# 15. «Necesita interpretacion visual» solo cuando hay contenido que no es texto
# ===========================================================================
def test_la_interpretacion_visual_solo_se_reclama_si_hay_algo_que_no_es_texto(
        tmp_path, grafo_vacio):
    _tesseract()
    solo_texto = tmp_path / "solo-texto.png"
    solo_texto.write_bytes(_png(LINEAS))
    r = _ingerir_o_fallar("F1 INTERPRETACION VISUAL:", solo_texto, "job-f1-solo-texto")
    assert "IMAGEN_SIN_INTERPRETACION_VISUAL" not in r["carencias"], (
        f"F1 INTERPRETACION VISUAL: se afirma un dibujo en una imagen de solo texto: "
        f"{r['carencias']}")
    assert "IMAGEN_SOLO_TEXTO_IMPRESO" in r["carencias"], f"F1 INTERPRETACION VISUAL: {r}"

    imagen = _imagen(LINEAS)
    con_dibujo = Image.new("L", (imagen.width, imagen.height + 700), 255)
    con_dibujo.paste(imagen, (0, 0))
    ImageDraw.Draw(con_dibujo).ellipse(
        (300, imagen.height + 50, 1600, imagen.height + 650), outline=0, width=12)
    ImageDraw.Draw(con_dibujo).line(
        (300, imagen.height + 350, 1600, imagen.height + 350), fill=0, width=12)
    ImageDraw.Draw(con_dibujo).rectangle(
        (1680, imagen.height + 100, 1860, imagen.height + 600), fill=0)
    mapa = tmp_path / "mapa-con-leyenda.png"
    salida = io.BytesIO()
    con_dibujo.save(salida, format="PNG")
    mapa.write_bytes(salida.getvalue())
    r = _ingerir_o_fallar("F1 INTERPRETACION VISUAL:", mapa, "job-f1-con-dibujo")
    assert "IMAGEN_SIN_INTERPRETACION_VISUAL" in r["carencias"], (
        f"F1 INTERPRETACION VISUAL: el dibujo no se declara: {r['carencias']}")


# ===========================================================================
# 16. Procesos y temporales (P2): mismo grupo, plazo, directorio por ingesta
# ===========================================================================
def test_los_binarios_del_ocr_corren_en_el_grupo_del_trabajo_y_con_plazo():
    from knowledge_v3.multimodal.providers import _proceso

    hecho = _proceso.ejecutar(["sh", "-c", "ps -o pgid= -p $$"], timeout=10)
    assert int(hecho.stdout.decode().strip()) == os.getpgrp(), (
        "F1 PROCESOS: el binario sale del grupo del trabajo; el killpg de "
        "jobs/limites no lo alcanzaria")
    inicio = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        _proceso.ejecutar(["sleep", "30"], timeout=0.5)
    assert time.monotonic() - inicio < 10, "F1 PROCESOS: el plazo de la llamada no se cumple"


def test_los_temporales_del_ocr_van_al_directorio_de_la_ingesta_y_se_borran(
        tmp_path, monkeypatch):
    from knowledge_v3.pipeline import ocr_temporal

    _tesseract()
    base = tmp_path / "tmp-ocr"
    base.mkdir()
    monkeypatch.setenv("S9K_OCR_TMPDIR", str(base))
    vistos: list = []
    real = ocr_temporal.directorio

    def espia():
        ruta = real()
        vistos.append(ruta)
        return ruta

    monkeypatch.setattr(ocr_temporal, "directorio", espia)
    # Pedir el directorio no es USARLO: se mira donde vive el PNG que se le
    # entrega de verdad a Tesseract (`<carpeta>/region.png`, segundo argv).
    entradas: list = []
    run_real = TesseractVisualProvider._run

    def run_espia(self, argv):
        if "stdout" in argv:
            entradas.append(Path(argv[1]))
        return run_real(self, argv)

    monkeypatch.setattr(TesseractVisualProvider, "_run", run_espia)
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))
    ingest_cli.run_ingest(imagen, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)

    assert vistos and all(Path(v).parent == base for v in vistos), (
        f"F1 TEMPORALES: el OCR no ha usado el directorio de la ingesta: {vistos}")
    assert entradas, "F1 TEMPORALES: Tesseract no ha leido ninguna region"
    fuera = [str(e) for e in entradas
             if not any(e.parent.parent == Path(v) for v in vistos)]
    assert not fuera, (
        f"F1 TEMPORALES: Tesseract escribe fuera del directorio de la ingesta: {fuera}")
    assert list(base.iterdir()) == [], (
        f"F1 TEMPORALES: quedan temporales al terminar: {list(base.iterdir())}")


def test_el_temporal_de_una_ingesta_matada_se_borra_al_arrancar_la_siguiente(tmp_path):
    from knowledge_v3.pipeline import ocr_temporal

    base = tmp_path / "tmp-ocr"
    base.mkdir()
    codigo = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(_APP_DIR)!r})\n"
        "from knowledge_v3.pipeline import ocr_temporal\n"
        f"@ocr_temporal.con_directorio_del_trabajo(lambda: {str(base)!r})\n"
        "def ingesta():\n"
        "    ruta = ocr_temporal.directorio()\n"
        "    open(ruta + '/pagina.png', 'wb').write(b'x')\n"
        "    print(ruta, flush=True)\n"
        "    time.sleep(60)\n"
        "ingesta()\n"
    )
    hijo = subprocess.Popen([sys.executable, "-I", "-c", codigo], stdout=subprocess.PIPE,
                            text=True)
    try:
        ruta = Path(hijo.stdout.readline().strip())
        assert ruta.is_dir() and (ruta / "pagina.png").is_file(), f"material: {ruta}"
    finally:
        hijo.kill()  # SIGKILL: el finally del hijo no llega a correr
        hijo.wait(timeout=10)
    assert ruta.is_dir(), "material: el temporal ya no estaba antes de la limpieza"

    vivo = base / f"{ocr_temporal.PREFIJO}{os.getppid()}-de-otra-ingesta"
    vivo.mkdir()

    # La ingesta SIGUIENTE, al pedir su directorio, limpia los huerfanos.
    @ocr_temporal.con_directorio_del_trabajo(lambda: str(base))
    def siguiente():
        return ocr_temporal.directorio()

    propia = Path(siguiente())
    assert not ruta.exists(), (
        f"F1 TEMPORALES: el temporal de la ingesta matada sigue ahi: {ruta}")
    assert vivo.is_dir(), "F1 TEMPORALES: se ha borrado el temporal de un proceso vivo"
    assert not propia.exists(), "F1 TEMPORALES: la ingesta siguiente no ha borrado el suyo"


# ===========================================================================
# 17. Ronda 3 · P2: una lamina ILUSTRADA conserva su texto nativo
# ===========================================================================
#: Texto nativo de cuerpo, en MITAD de la pagina: no es un pie de escaneo.
CUERPO_DE_LAMINA = "Sela Marrec es miembro de la Cofradia de Ambar."


def test_una_lamina_ilustrada_conserva_su_texto_nativo_y_no_pasa_por_el_ocr():
    from knowledge_v3.multimodal.adapters.pdf import (
        IMAGEN_ILUSTRADA, cobertura_de_imagen, motivo_de_ocr)
    from pypdf import PdfReader

    datos = _pdf_con_imagen(LINEAS, "pag. 3", cuerpo=CUERPO_DE_LAMINA)
    pagina = PdfReader(io.BytesIO(datos)).pages[0]
    texto = pagina.extract_text() or ""
    assert texto.find("Cofradia de Ambar") >= 0, f"material: sin cuerpo nativo: {texto!r}"
    assert cobertura_de_imagen(pagina) > 0.9, "material: la imagen no cubre la pagina"
    assert motivo_de_ocr(pagina, texto) == IMAGEN_ILUSTRADA, (
        "F1 LAMINA ILUSTRADA: una lamina con texto de cuerpo se trata como escaneo")

    ocr, rasterizador = _OcrLocalPorPagina(), _RasterizadorFalso()
    resultado = normalize_bytes(
        datos, original_name="lamina.pdf", original_location="fixture://lamina.pdf",
        source_kind="PDF", mime_type="application/pdf", options=options(),
        registry=default_registry(visual_provider=ocr, pdf_rasterizer=rasterizador))
    assert ocr.paginas == [] and rasterizador.paginas == [], (
        f"F1 LAMINA ILUSTRADA: la lamina ha pasado por el OCR: {ocr.paginas}")
    leido = " ".join(f.literal_text for f in resultado.fragments)
    assert leido.find(CUERPO_DE_LAMINA) >= 0, (
        f"F1 LAMINA ILUSTRADA: el texto nativo de la lamina se ha perdido: {leido!r}")
    assert resultado.report.get("pdf_pages_illustrated") == [1], (
        f"F1 LAMINA ILUSTRADA: {resultado.report}")
    for clave in ("pdf_pages_ocr_over_limit", "pdf_pages_ocr_failed",
                  "pdf_pages_image_without_ocr"):
        assert clave not in resultado.report, (
            f"F1 CARENCIA FALSA: una lamina con texto declara {clave}: {resultado.report}")


def test_un_libro_de_mas_de_50_laminas_no_inventa_carencias(tmp_path, grafo_vacio,
                                                           monkeypatch):
    _tesseract()
    llamadas: list = []

    def _sin_ocr(self, request):
        llamadas.append(request.region.page)
        raise AssertionError("F1 LAMINA ILUSTRADA: una lamina con texto ha pasado por el OCR")

    monkeypatch.setattr(TesseractVisualProvider, "recognize", _sin_ocr)
    libro = tmp_path / "laminas.pdf"
    libro.write_bytes(_pdf_con_imagen(
        LINEAS, "Lamina", cuerpo=CUERPO_DE_LAMINA, paginas=51,
        imagen=Image.new("L", (300, 400), 200)))

    r = _ingerir_o_fallar("F1 LAMINAS:", libro, "job-f1-laminas")
    assert llamadas == [], f"F1 LAMINA ILUSTRADA: OCR en las paginas {llamadas}"
    for carencia in ("PDF_PAGINAS_OCR_FUERA_DE_TOPE", "PDF_PAGINAS_SIN_OCR",
                     "PDF_PAGINAS_OCR_FALLIDO"):
        assert carencia not in r["carencias"], (
            f"F1 CARENCIA FALSA: un libro de laminas con texto declara {carencia}: "
            f"{r['carencias']}")
    # Ronda 4: que se hayan tratado como ILUSTRACION tambien se dice.
    assert "PDF_PAGINAS_TRATADAS_COMO_ILUSTRACION" in r["carencias"], (
        f"F1 ILUSTRACION CALLADA: las laminas no se declaran: {r['carencias']}")
    assert r["resumen"].get("paginas_tratadas_como_ilustracion") == 51, (
        f"F1 ILUSTRACION CALLADA: {r['resumen']}")


def test_un_escaneo_con_pie_conserva_el_pie_y_el_ocr_solo_anade_lo_nuevo():
    pie = "Escaneado con CamScanner"
    datos = _pdf_camscanner(LINEAS, pie)

    # El OCR lee el escaneo (y el pie, porque pdftoppm dibuja la pagina entera).
    ocr = _OcrLocalPorPagina(defecto=f"{LINEAS[0]}\n{pie}")
    resultado = normalize_bytes(
        datos, original_name="scan.pdf", original_location="fixture://scan.pdf",
        source_kind="PDF", mime_type="application/pdf", options=options(),
        registry=default_registry(visual_provider=ocr, pdf_rasterizer=_RasterizadorFalso()))
    assert ocr.paginas == [1], f"F1 ESCANEO CON PIE: la pagina no ha pasado por el OCR: {ocr}"
    nativo = [f.literal_text for f in resultado.fragments if f.media_type != "OCR_TEXT"]
    leido = [f.literal_text for f in resultado.fragments if f.media_type == "OCR_TEXT"]
    assert any(t.find(pie) >= 0 for t in nativo), (
        f"F1 NATIVO SUSTITUIDO: el texto nativo del escaneo se ha perdido: {nativo}")
    assert " ".join(leido).find("Cofradia") >= 0, f"F1 ESCANEO CON PIE: {leido}"
    assert " ".join(leido).find(pie) < 0, (
        f"F1 NATIVO DUPLICADO: el OCR repite lo que el texto nativo ya tiene: {leido}")

    # Si el OCR no lee NADA nuevo, la pagina queda con su texto nativo y sin fallo.
    solo_pie = normalize_bytes(
        datos, original_name="scan.pdf", original_location="fixture://scan.pdf",
        source_kind="PDF", mime_type="application/pdf", options=options(),
        registry=default_registry(visual_provider=_OcrLocalPorPagina(defecto=pie),
                                  pdf_rasterizer=_RasterizadorFalso()))
    assert " ".join(f.literal_text for f in solo_pie.fragments).find(pie) >= 0, (
        f"F1 NATIVO SUSTITUIDO: {solo_pie.fragments}")
    assert "pdf_pages_ocr_failed" not in solo_pie.report, (
        f"F1 CARENCIA FALSA: leer solo el pie no es un fallo: {solo_pie.report}")


# ===========================================================================
# 18. Ronda 3 · P3: un escaneo envuelto en un Form XObject es imagen
# ===========================================================================
def test_un_escaneo_envuelto_en_un_form_cuenta_como_imagen():
    from knowledge_v3.multimodal.adapters.pdf import (
        IMAGEN_DOMINANTE, cobertura_de_imagen, motivo_de_ocr)
    from pypdf import PdfReader

    pagina = PdfReader(io.BytesIO(_pdf_con_imagen(LINEAS, forma=True))).pages[0]
    assert cobertura_de_imagen(pagina) > 0.9, (
        "F1 FORM: la imagen dentro de un Form XObject no cuenta como imagen")
    assert motivo_de_ocr(pagina, pagina.extract_text() or "") == IMAGEN_DOMINANTE, (
        "F1 FORM: un escaneo envuelto en un Form se da por texto nativo por su pie")


# ===========================================================================
# 19. Ronda 3 · P2: tope de pixeles DECODIFICADOS y memoria del trabajo
# ===========================================================================
def _jpeg_grande(ancho: int, alto: int, texto: str) -> bytes:
    imagen = Image.new("RGB", (ancho, alto), "white")
    try:
        fuente = ImageFont.truetype("DejaVuSans.ttf", 160)
    except OSError:
        fuente = ImageFont.load_default(size=160)
    ImageDraw.Draw(imagen).text((ancho // 4, alto // 2), texto, font=fuente, fill="black")
    salida = io.BytesIO()
    imagen.save(salida, format="JPEG", quality=90)
    del imagen
    return salida.getvalue()


def test_una_foto_de_mas_de_40_mp_se_lee_reducida_dentro_del_presupuesto(tmp_path):
    _tesseract()
    foto = tmp_path / "foto.jpg"
    foto.write_bytes(_jpeg_grande(8000, 6000, "Cofradia de Ambar"))  # 48 MP
    # El hijo se pone el MISMO presupuesto que `jobs/limites` da al trabajo
    # (1 GiB de memoria virtual por encima de lo que ya ocupa) y lee la foto.
    codigo = (
        "import json, resource, sys\n"
        f"sys.path.insert(0, {str(_APP_DIR)!r})\n"
        "from knowledge_v3.multimodal.adapters.visual import (\n"
        "    FULL_REGION_BBOX, MODE_OCR, VisualRegion, VisualRequest)\n"
        "from knowledge_v3.multimodal.providers.tesseract import TesseractVisualProvider\n"
        "proveedor = TesseractVisualProvider(default_language='spa')\n"
        "datos = open(sys.argv[1], 'rb').read()\n"
        "vm = next(int(l.split()[1]) for l in open('/proc/self/status')\n"
        "          if l.startswith('VmSize:')) * 1024\n"
        "tope = vm + 1024 * 1024 * 1024\n"
        "resource.setrlimit(resource.RLIMIT_AS, (tope, tope))\n"
        "r = proveedor.recognize(VisualRequest(mode=MODE_OCR, region=VisualRegion(\n"
        "    bbox=dict(FULL_REGION_BBOX), region_id='full', page=1),\n"
        "    data=datos, mime_type='image/jpeg'))\n"
        "print(json.dumps({'texto': r.text, 'diagnostico': r.metadata.get('diagnostic'),\n"
        "                  'ancho': r.metadata.get('image_width')}))\n"
    )
    hijo = subprocess.run([sys.executable, "-I", "-c", codigo, str(foto)],
                          capture_output=True, text=True, timeout=300)
    assert hijo.returncode == 0, (
        f"F1 MEMORIA: leer una foto de 48 MP no cabe en el presupuesto del trabajo: "
        f"{hijo.stderr[-2000:]}")
    salida = json.loads(hijo.stdout.strip().splitlines()[-1])
    assert salida["diagnostico"] != "OCR_IMAGEN_DEMASIADO_GRANDE", (
        f"F1 FOTO GRANDE: una JPEG de 48 MP se rechaza en vez de leerse reducida: {salida}")
    assert (salida["texto"] or "").find("Cofradia") >= 0, f"F1 FOTO GRANDE: {salida}"
    assert salida["ancho"] == 8000, (
        f"F1 MARCO: el marco no es el de la foto original: {salida}")


def test_una_png_de_mas_de_40_mp_tiene_su_codigo_de_documento():
    proveedor = _tesseract()
    from knowledge_v3.multimodal.adapters.visual import (
        FULL_REGION_BBOX, MODE_OCR, VisualRegion, VisualRequest)

    salida = io.BytesIO()
    Image.new("L", (7000, 6000), 255).save(salida, format="PNG")  # 42 MP
    resultado = proveedor.recognize(VisualRequest(
        mode=MODE_OCR, region=VisualRegion(bbox=dict(FULL_REGION_BBOX), region_id="full",
                                           page=1),
        data=salida.getvalue(), mime_type="image/png"))
    assert resultado.metadata.get("diagnostic") == "OCR_IMAGEN_DEMASIADO_GRANDE", (
        f"F1 IMAGEN ENORME: una PNG de 42 MP no tiene su codigo: {resultado.metadata}")


# ===========================================================================
# 20. Ronda 3 · P3: un S9K_OCR_TMPDIR que no existe tiene su codigo
# ===========================================================================
def test_un_directorio_temporal_ausente_dice_ocr_temporal_no_disponible(
        tmp_path, grafo_vacio, monkeypatch):
    _tesseract()
    monkeypatch.setenv("S9K_OCR_TMPDIR", str(tmp_path / "no-existe"))
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))
    exc = _error_del_handler("F1 TEMPORAL:", imagen, "job-f1-temporal")
    assert exc.error_code == "OCR_TEMPORAL_NO_DISPONIBLE", (
        f"F1 TEMPORAL: un directorio temporal ausente se ha dicho {exc.error_code}: {exc}")
    assert str(tmp_path) not in str(exc), "F1 TEMPORAL: el mensaje lleva la ruta"


# ===========================================================================
# 21. Ronda 3 · F-2: el RECORTE existe y corresponde a su caja
# ===========================================================================
def test_el_recorte_de_la_region_existe_y_corresponde_a_su_caja(tmp_path, grafo_vacio):
    from knowledge_v3.recortes import LADO_MAXIMO, MARGEN
    from knowledge_v3.review_paths import ruta_del_recorte

    _tesseract()
    ancho, alto = _imagen(LINEAS).size
    imagen = tmp_path / "cronica.png"
    imagen.write_bytes(_png(LINEAS))
    _ingerir_o_fallar("F1 RECORTE:", imagen, "job-f1-recorte")

    base = Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"])
    con_caja = [i for i in _items_exportados() if (i["evidence"] or {}).get("bbox")]
    assert con_caja, "F1 RECORTE: ninguna propuesta con region"
    for item in con_caja:
        evidencia = item["evidence"]
        assert evidencia.get("fragment_id"), (
            f"F1 RECORTE: la evidencia con region no dice su fragmento: {evidencia}")
        fichero = ruta_del_recorte(base, item["workspace"], evidencia["fragment_id"])
        assert fichero.is_file(), f"F1 RECORTE: no hay recorte para {evidencia['fragment_id']}"
        with Image.open(fichero) as recorte:
            recorte.load()
            assert recorte.format == "PNG" and max(recorte.size) <= LADO_MAXIMO, (
                f"F1 RECORTE: no es un PNG acotado: {recorte.format} {recorte.size}")
            caja = evidencia["bbox"]
            esperado = ((caja["width"] * (1 + 2 * MARGEN) * ancho)
                        / (caja["height"] * (1 + 2 * MARGEN) * alto))
            real = recorte.size[0] / recorte.size[1]
            assert abs(real - esperado) / esperado < 0.15, (
                f"F1 RECORTE NO ES SU CAJA: proporcion {real:.2f}, la caja {esperado:.2f}")
            assert recorte.convert("L").getextrema()[0] < 128, (
                "F1 RECORTE NO ES SU CAJA: el recorte no tiene la tinta del texto")
        assert fichero.stat().st_size < 256 * 1024, "F1 RECORTE: demasiado grande"


# ===========================================================================
# 22. Ronda 4 · P2: un ESCANEO no se toma por lamina (giro y sello)
# ===========================================================================
#: Pie de escaneo de mas de `TEXTO_DE_SELLO_MAX` caracteres: solo su POSICION
#: (con el giro de la pagina) dice que es un pie.
PIE_LARGO = "Escaneado con CamScanner - pagina 3 de 12"
#: Sello de archivo en el CENTRO de un escaneo: corto, pero no es un pie.
SELLO = "ARCHIVO HISTORICO MUNICIPAL"


def _normalizar_pdf(datos: bytes, ocr):
    return normalize_bytes(
        datos, original_name="scan.pdf", original_location="fixture://scan.pdf",
        source_kind="PDF", mime_type="application/pdf", options=options(),
        registry=default_registry(visual_provider=ocr, pdf_rasterizer=_RasterizadorFalso()))


def test_un_escaneo_apaisado_con_rotate_90_y_pie_nativo_pasa_por_el_ocr():
    from knowledge_v3.multimodal.adapters.pdf import (
        IMAGEN_DOMINANTE, TEXTO_DE_SELLO_MAX, cobertura_de_imagen, motivo_de_ocr)
    from pypdf import PdfReader

    datos = _pdf_con_imagen(LINEAS, PIE_LARGO, girada=True)
    pagina = PdfReader(io.BytesIO(datos)).pages[0]
    texto = pagina.extract_text() or ""
    assert texto.find("CamScanner") >= 0, f"material: sin pie nativo: {texto!r}"
    assert len("".join(texto.split())) > TEXTO_DE_SELLO_MAX, "material: el pie es un sello"
    assert cobertura_de_imagen(pagina) > 0.9, "material: la imagen no cubre la pagina"
    assert motivo_de_ocr(pagina, texto) == IMAGEN_DOMINANTE, (
        "F1 ESCANEO GIRADO: con /Rotate 90 el pie del escaneo se toma por texto de lamina")

    ocr = _OcrLocalPorPagina()
    resultado = _normalizar_pdf(datos, ocr)
    assert ocr.paginas == [1], (
        f"F1 ESCANEO GIRADO: el escaneo apaisado no ha pasado por el OCR: {ocr.paginas}")
    nativo = " ".join(f.literal_text for f in resultado.fragments if f.media_type != "OCR_TEXT")
    assert nativo.find("CamScanner") >= 0, (
        f"F1 NATIVO SUSTITUIDO: el pie nativo del escaneo girado se ha perdido: {nativo!r}")


def test_un_escaneo_con_un_sello_central_pasa_por_el_ocr():
    from knowledge_v3.multimodal.adapters.pdf import (
        IMAGEN_DOMINANTE, MIN_NATIVE_CHARS, motivo_de_ocr)
    from pypdf import PdfReader

    datos = _pdf_con_imagen(LINEAS, "", cuerpo=SELLO)
    pagina = PdfReader(io.BytesIO(datos)).pages[0]
    texto = pagina.extract_text() or ""
    assert len(texto.strip()) >= MIN_NATIVE_CHARS, f"material: el sello es corto: {texto!r}"
    assert motivo_de_ocr(pagina, texto) == IMAGEN_DOMINANTE, (
        "F1 SELLO: un sello en el centro de un escaneo lo convierte en lamina")

    ocr = _OcrLocalPorPagina()
    resultado = _normalizar_pdf(datos, ocr)
    assert ocr.paginas == [1], f"F1 SELLO: el escaneo con sello no pasa por el OCR: {ocr.paginas}"
    leido = " ".join(f.literal_text for f in resultado.fragments)
    assert leido.find("ARCHIVO HISTORICO") >= 0 and leido.find("Cofradia") >= 0, (
        f"F1 SELLO: se pierde el sello nativo o el texto del escaneo: {leido!r}")


# ===========================================================================
# 23. Ronda 4 · P3: `solo_lo_nuevo` compara lineas ENTERAS y tolera erratas
# ===========================================================================
PIE_CON_NUMERO = "Escaneado con CamScanner 12"


def _resultado_ocr(lineas: list, *, con_cajas: bool):
    from knowledge_v3.multimodal.adapters.visual import (
        MODE_OCR, VisualResult, VisualTextSpan)

    spans = []
    cursor = 0
    for i, linea in enumerate(lineas):
        spans.append(VisualTextSpan(
            text=linea, start=cursor, end=cursor + len(linea),
            bbox={"x": 0.1, "y": 0.1 * i, "width": 0.5, "height": 0.05}, confidence=0.9))
        cursor += len(linea) + 1
    return VisualResult(mode=MODE_OCR, region_id="p1", confidence=0.9,
                        text="\n".join(lineas), provider="local", name="t", version="0",
                        spans=tuple(spans) if con_cajas else ())


def test_solo_lo_nuevo_no_pierde_lineas_cortas_y_no_duplica_el_pie_con_errata():
    from knowledge_v3.multimodal.adapters.pdf import solo_lo_nuevo

    lineas = [LINEAS[0], "con", "12", "Escaneado con CamScaner 12"]
    for con_cajas in (True, False):
        quedan = solo_lo_nuevo(_resultado_ocr(lineas, con_cajas=con_cajas), PIE_CON_NUMERO)
        assert quedan is not None, "F1 LINEA PERDIDA: el OCR se ha quedado vacio"
        propias = [linea.strip() for linea in (quedan.text or "").splitlines()]
        for corta in ("con", "12"):
            assert corta in propias, (
                f"F1 LINEA PERDIDA: la linea «{corta}» del cuerpo se pierde porque esta "
                f"DENTRO del pie (cajas={con_cajas}): {propias}")
        assert LINEAS[0] in propias, f"F1 LINEA PERDIDA: {propias}"
        assert not any(p.find("CamScaner") >= 0 for p in propias), (
            f"F1 PIE DUPLICADO: el pie leido con una errata se anade otra vez "
            f"(cajas={con_cajas}): {propias}")
        for span in quedan.spans:
            assert quedan.text[span.start:span.end] == span.text, (
                f"F1 LINEA PERDIDA: offsets descolocados: {span}")


def test_un_escaneo_con_pie_y_errata_del_ocr_no_duplica_el_pie():
    datos = _pdf_camscanner(LINEAS, PIE_CON_NUMERO)
    ocr = _OcrLocalPorPagina(defecto=f"{LINEAS[0]}\nEscaneado con CamScaner 12")
    resultado = _normalizar_pdf(datos, ocr)
    assert ocr.paginas == [1], f"F1 ESCANEO CON PIE: {ocr.paginas}"
    leido = " ".join(f.literal_text for f in resultado.fragments if f.media_type == "OCR_TEXT")
    assert leido.find("Cofradia") >= 0, f"F1 ESCANEO CON PIE: {leido!r}"
    assert leido.find("CamScaner") < 0, (
        f"F1 PIE DUPLICADO: el pie con errata del OCR se suma al pie nativo: {leido!r}")


# ===========================================================================
# 24. Ronda 4 · P2: solo los recortes CITADOS, y ninguno huerfano
# ===========================================================================
CAJA = {"x": 0.02, "y": 0.1, "width": 0.6, "height": 0.3}


def test_un_fragmento_no_citado_no_deja_recorte(tmp_path):
    from knowledge_v3.recortes import guardar_recortes
    from knowledge_v3.review_paths import ruta_del_recorte

    fragmentos = [{"fragment_id": "f-citado", "bbox": dict(CAJA)},
                  {"fragment_id": "f-suelto", "bbox": dict(CAJA)}]
    hecho = guardar_recortes(fragmentos, tmp_path, "ws-a", citados=frozenset({"f-citado"}),
                             datos_de_la_fuente=_png(LINEAS), max_pixeles=40_000_000)
    assert ruta_del_recorte(tmp_path, "ws-a", "f-citado").is_file(), (
        "F1 RECORTE: el fragmento citado no tiene recorte")
    assert not ruta_del_recorte(tmp_path, "ws-a", "f-suelto").exists(), (
        "F1 RECORTE NO CITADO: un fragmento que ninguna propuesta cita deja recorte")
    assert hecho.guardados == 1 and hecho.fuera_de_tope == 0, f"F1 RECORTE: {hecho}"


def _paquete(base: Path, workspace: str, nombre: str, citados: list) -> Path:
    ruta = base / f"{workspace}--{nombre}.json"
    ruta.write_text(json.dumps({"workspace": workspace, "items": [
        {"evidence": {"bbox": dict(CAJA), "fragment_id": fid}} for fid in citados]}),
        encoding="utf-8")
    return ruta


def test_quitar_o_sustituir_el_paquete_borra_sus_recortes_y_solo_esos(tmp_path):
    from knowledge_v3.recortes import purgar_recortes_huerfanos
    from knowledge_v3.review_paths import ruta_del_recorte

    def recorte(ws, fid):
        ruta = ruta_del_recorte(tmp_path, ws, fid)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(b"\x89PNG\r\n\x1a\n")
        return ruta

    r1, r2, r3 = recorte("ws-a", "f1"), recorte("ws-a", "f2"), recorte("ws-a", "f3")
    otro = recorte("ws-b", "f3")
    _paquete(tmp_path, "ws-a", "1", ["f1"])
    segundo = _paquete(tmp_path, "ws-a", "2", ["f2"])
    _paquete(tmp_path, "ws-b", "1", ["f3"])
    # Y el de un juego cuyo NOMBRE empieza como el de ws-a: su fichero
    # (`ws-a--b--1.json`) pasa el filtro por prefijo `ws-a--`, asi que solo el
    # campo `workspace` del paquete impide que mantenga vivo el recorte de ws-a.
    _paquete(tmp_path, "ws-a--b", "1", ["f3"])
    # El paquete de OTRO juego que cita `f3` no mantiene vivo el recorte de ws-a.
    borrados = purgar_recortes_huerfanos(tmp_path, "ws-a")
    assert not r3.exists() and borrados == 1, (
        f"F1 RECORTE HUERFANO: un recorte que no cita ningun paquete de SU juego sigue "
        f"(borrados {borrados})")
    assert r1.exists() and r2.exists() and otro.exists(), (
        "F1 RECORTE BORRADO DE MAS: se borra un recorte que un paquete cita")
    # Sustituir (o quitar) el paquete que lo citaba: su recorte desaparece.
    segundo.unlink()
    _paquete(tmp_path, "ws-a", "3", ["f1"])
    purgar_recortes_huerfanos(tmp_path, "ws-a")
    assert not r2.exists(), "F1 RECORTE HUERFANO: el recorte del paquete quitado sigue"
    assert r1.exists(), f"F1 RECORTE BORRADO DE MAS: {r1}"
    # Un paquete ilegible: no se sabe lo que cita, no se borra NADA.
    (tmp_path / "ws-a--roto.json").write_text("{no es json", encoding="utf-8")
    r4 = recorte("ws-a", "f4")
    assert purgar_recortes_huerfanos(tmp_path, "ws-a") == 0 and r4.exists(), (
        "F1 PURGA A CIEGAS: con un paquete ilegible se borran recortes")


def test_retirar_la_fuente_del_almacen_borra_sus_recortes_en_la_siguiente_ingesta(
        tmp_path, grafo_vacio):
    from knowledge_v3.review_paths import ruta_del_recorte

    _tesseract()
    base = Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"])
    primera = tmp_path / "primera.png"
    primera.write_bytes(_png(LINEAS[:1] + ["Pagina de prueba sin nombres conocidos."]))
    _ingerir_o_fallar("F1 RECORTE:", primera, "job-f1-recorte-1")
    items = [i for i in _items_exportados() if (i["evidence"] or {}).get("bbox")]
    assert items, "F1 RECORTE: ninguna propuesta con region"
    workspace = items[0]["workspace"]
    carpeta = ruta_del_recorte(base, workspace, "-").parent
    citados = {ruta_del_recorte(base, workspace, i["evidence"]["fragment_id"]).name
               for i in items}
    antes = {f.name for f in carpeta.glob("*.png")}
    assert antes == citados, (
        f"F1 RECORTE NO CITADO: hay recortes que ninguna propuesta cita: "
        f"{sorted(antes - citados)}; faltan {sorted(citados - antes)}")

    # La fuente se retira del almacen (se quitan sus paquetes) y entra otra.
    for paquete in base.glob(f"{workspace}--*.json"):
        paquete.unlink()
    segunda = tmp_path / "segunda.png"
    segunda.write_bytes(_png(LINEAS[1:]))
    _ingerir_o_fallar("F1 RECORTE:", segunda, "job-f1-recorte-2")
    despues = {f.name for f in carpeta.glob("*.png")}
    assert not (antes & despues), (
        f"F1 RECORTE HUERFANO: los recortes de la fuente retirada siguen: "
        f"{sorted(antes & despues)}")
    assert despues, "F1 RECORTE: la segunda fuente no deja recortes"


def test_pasar_del_tope_de_recortes_tiene_su_carencia(tmp_path, grafo_vacio, monkeypatch):
    from knowledge_v3 import recortes

    monkeypatch.setattr(recortes, "MAX_RECORTES_POR_CORRIDA", 1)
    hecho = recortes.guardar_recortes(
        [{"fragment_id": f"f{i}", "bbox": dict(CAJA)} for i in range(3)], tmp_path, "ws-a",
        citados=frozenset({"f0", "f1", "f2"}), datos_de_la_fuente=_png(LINEAS),
        max_pixeles=40_000_000)
    assert hecho.guardados == 1 and hecho.fuera_de_tope == 2, (
        f"F1 TOPE DE RECORTES: lo que pasa del tope no se cuenta: {hecho}")

    _tesseract()
    monkeypatch.setattr(recortes, "MAX_RECORTES_POR_CORRIDA", 0)
    imagen = tmp_path / "tope.png"
    imagen.write_bytes(_png(LINEAS))
    r = _ingerir_o_fallar("F1 TOPE DE RECORTES:", imagen, "job-f1-recorte-tope")
    assert "RECORTES_FUERA_DE_TOPE" in r["carencias"], (
        f"F1 TOPE DE RECORTES: las regiones sin recorte por el tope no se dicen: "
        f"{r['carencias']}")
    assert (r["resumen"].get("regiones_sin_recorte_por_tope") or 0) >= 1, (
        f"F1 TOPE DE RECORTES: {r['resumen']}")
