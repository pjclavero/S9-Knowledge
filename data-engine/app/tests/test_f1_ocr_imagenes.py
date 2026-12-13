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
3. Una imagen sin texto se DECLARA sin texto (`IMAGEN_SIN_TEXTO`): nunca un
   «terminado» con cero propuestas, y no deja paquete de revision.
4. Sin Tesseract (o sin el idioma espanol): `OCR_NO_DISPONIBLE`, con frase.
5. N-1: una imagen de una carpeta privada no llega NUNCA a un proveedor
   externo; ni la ingesta ni el adaptador PDF le mandan un byte.
6. Los fragmentos OCR cumplen el contrato de evidencia (OCR_TEXT => bbox) y su
   region llega al grafo como escalares consultables.
7. Un dibujo (`.svg`) dice que necesita interpretacion visual.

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
import sys
from pathlib import Path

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
def test_una_imagen_sin_texto_se_declara_sin_texto_y_no_deja_paquete(
        tmp_path, grafo_vacio):
    _tesseract()
    imagen = tmp_path / "pared-en-blanco.png"
    imagen.write_bytes(_png([]))

    exc = _error_del_handler("F1 IMAGEN SIN TEXTO:", imagen, "job-f1-sin-texto")

    assert exc.error_code == "IMAGEN_SIN_TEXTO", f"F1 CODIGO: {exc.error_code}: {exc}"
    assert exc.retryable is False, "F1 CODIGO: una imagen sin texto no cambia al reintentar"
    assert _paquetes_exportados() == [], (
        "F1 IMAGEN SIN TEXTO: una imagen sin texto ha dejado un paquete de revision")


def test_run_ingest_dice_imagen_sin_texto_por_su_codigo(tmp_path):
    _tesseract()
    imagen = tmp_path / "pared-en-blanco.png"
    imagen.write_bytes(_png([]))
    try:
        report = ingest_cli.run_ingest(imagen, profile_path=PERFIL,
                                       catalog_path=CATALOGO, now=AHORA)
    except PipelineError as exc:
        assert exc.code == ingest_cli.IMAGEN_SIN_TEXTO, f"F1 CODIGO: {exc.code}"
        return
    pytest.fail(f"F1 IMAGEN SIN TEXTO: la corrida termino con cero: {report.get('summary')}")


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
# 5. N-1: nada de una carpeta privada a un proveedor externo
# ===========================================================================
class _ProveedorExterno:
    """Un proveedor REMOTO de mentira. Si recibe algo, deja una marca en disco
    (la ingesta corre en un proceso hijo: un contador en memoria no se veria)."""

    provider_kind = "external"
    name = "externo-de-mentira"
    version = "0"

    def __init__(self, marca: Path):
        self.marca = marca

    def recognize(self, request):
        with self.marca.open("a", encoding="utf-8") as f:
            f.write("recibido\n")
        raise AssertionError("F1 PROVEEDOR EXTERNO: ha recibido material")


def test_una_imagen_de_carpeta_privada_no_va_a_un_proveedor_externo(
        tmp_path, grafo_vacio, monkeypatch):
    marca = tmp_path / "el-externo-recibio-algo"
    externo = _ProveedorExterno(marca)
    privada = tmp_path / "reservado" / "lore"
    privada.mkdir(parents=True)
    imagen = privada / "secreto-del-director.png"
    imagen.write_bytes(_png(LINEAS))

    # La ingesta directa, con el externo inyectado.
    try:
        ingest_cli.run_ingest(imagen, profile_path=PERFIL, catalog_path=CATALOGO,
                              now=AHORA, visual_provider=externo)
    except PipelineError as exc:
        assert exc.code == ingest_cli.PROVEEDOR_EXTERNO_NO_PERMITIDO, (
            f"F1 PROVEEDOR EXTERNO: {exc.code}")
    else:
        pytest.fail("F1 PROVEEDOR EXTERNO: la ingesta ha terminado con un proveedor externo")
    assert not marca.exists(), "F1 PROVEEDOR EXTERNO: la imagen privada llego al externo"

    # Y por la cola: aunque el despliegue resolviera un externo, no sale nada.
    monkeypatch.setattr(ingest_cli, "proveedor_ocr_local", lambda: externo)
    exc = _error_del_handler("F1 PROVEEDOR EXTERNO:", imagen, "job-f1-externo")
    assert exc.error_code == "PROVEEDOR_EXTERNO_NO_PERMITIDO", (
        f"F1 CODIGO: {exc.error_code}: {exc}")
    assert not marca.exists(), "F1 PROVEEDOR EXTERNO: la imagen privada llego al externo"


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
            registry=default_registry(visual_provider=_ProveedorExterno(marca),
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

    texto = dict(fragmento.to_dict())
    texto.pop("bbox")
    props_texto, _ = escritor_procedencia.flatten_document(texto)
    assert not [k for k in props_texto if k.startswith("bbox_")], (
        "F1 REGION EN EL GRAFO: un fragmento sin region gana una region inventada")


# ===========================================================================
# 7. Dibujos, mapas y diagramas: necesitan interpretacion visual (F-5)
# ===========================================================================
def test_un_dibujo_svg_dice_que_necesita_interpretacion_visual(tmp_path, grafo_vacio):
    dibujo = tmp_path / "mapa-del-valle.svg"
    dibujo.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        '<rect width="10" height="10"/></svg>', encoding="utf-8")

    exc = _error_del_handler("F1 DIBUJO:", dibujo, "job-f1-svg")

    assert exc.error_code == "INTERPRETACION_VISUAL_NO_CONFIGURADA", (
        f"F1 CODIGO: {exc.error_code}: {exc}")
    assert str(exc).find("interpretacion visual") >= 0, f"F1 DIBUJO: {exc}"
    assert _paquetes_exportados() == [], "F1 DIBUJO: un dibujo ha dejado un paquete"
