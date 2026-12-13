"""F-1 / F-2 · imagenes y region de la evidencia en el VISOR.

QUÉ DEFIENDE ESTA SUITE
-----------------------
La mitad del visor del paquete F-1 (la del motor, con OCR real, está en
`data-engine/app/tests/test_f1_ocr_imagenes.py`):

* el catálogo OFRECE las imágenes (`.png .jpg .jpeg .webp .tif .tiff`) y los
  dibujos (`.svg`) con su ámbito, como cualquier fuente, y el panel las encola
  por el mismo camino que un PDF;
* la REGIÓN de la evidencia (bbox del OCR) llega a la ficha de revisión y a la
  ficha de procedencia del resultado; una evidencia sin región no pinta nada;
* los códigos nuevos tienen frase en el panel, y la salud dice si falta el OCR.

El catálogo no abre las imágenes, así que aquí bastan unos bytes con la firma
del formato. La región se pinta sobre un marco con la proporción real de la
imagen; el RECORTE que deja la ingesta y su autorización los mide
`test_f2_recorte_de_la_evidencia.py`.

Cada aserción lleva el prefijo de su causa (`F1 <CAUSA>:`), que exige
`scripts/calibracion/mutaciones_f1_ocr_imagenes.py`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

from app import jobs_client, panel_errors, sources_catalog
from app.health import checks as salud
from app.health import runner as salud_runner
from app.health.models import HealthStatus
from app.providers import provenance_reader as lector
from app.services import result_provenance as servicio
from app.services.review_console_v2 import row_view
from test_panel_operations_alta_fuente import (  # noqa: F401 - fixtures
    SLOT,
    _csrf_del_formulario,
    _entorno_limpio,
    _fila_de_ambito,
    _grafo_de_mentira,
    _handle_de,
    _salud_aislada,
    auth_on,
    cola,
    operador,
    panel_on,
    real_app,
)
from test_resultado_procedencia import APPLY, WS, LectorFalso, ProveedorEspia

REPO = Path(__file__).resolve().parents[2]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
PLANTILLAS = REPO / "viewer" / "app" / "templates"

#: Firma de PNG: el catálogo no abre la imagen, solo la ofrece.
PNG_SINTETICO = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

IMAGENES = {
    "compartido/cronicas/cronica-escaneada.png": ("player", "Imagen"),
    "reservado/lore/carta-del-director.jpg": ("narrator", "Imagen"),
    "compartido/mapas/mapa-del-valle.svg": ("player", "Dibujo (SVG)"),
}

#: Una caja de OCR tal como la deja el exportador (`review_export`).
CAJA = {"x": 0.1, "y": 0.25, "width": 0.5, "height": 0.125}


@pytest.fixture
def boveda_imagenes(tmp_path: Path) -> Path:
    raiz = tmp_path / "bovedas"
    base = raiz / "l5r"
    base.mkdir(parents=True)
    perfil = json.loads((EJEMPLOS / sources_catalog.NOMBRE_PERFIL).read_text(encoding="utf-8"))
    perfil["workspace"] = "leyenda"
    perfil["source_asset_id"] = "profile:leyenda"
    (base / sources_catalog.NOMBRE_PERFIL).write_text(
        json.dumps(perfil, ensure_ascii=False), encoding="utf-8")
    for relativa in IMAGENES:
        destino = base / relativa
        destino.parent.mkdir(parents=True, exist_ok=True)
        if destino.suffix == ".svg":
            destino.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
        else:
            destino.write_bytes(PNG_SINTETICO)
    return raiz


# ===========================================================================
# 1. Catálogo y panel
# ===========================================================================
def test_el_catalogo_ofrece_imagenes_y_dibujos_con_su_ambito(boveda_imagenes):
    entorno = {sources_catalog.ENV_RAIZ_BOVEDAS: str(boveda_imagenes),
               sources_catalog.ENV_EXIGIR_MONTAJE: "0"}
    fuentes, rechazos = sources_catalog.listar_fuentes_boveda(entorno)
    por_nombre = {f.ruta.name: f for f in fuentes}
    for relativa, (visibilidad, formato) in IMAGENES.items():
        nombre = Path(relativa).name
        assert nombre in por_nombre, f"F1 CATALOGO: {relativa} no se ofrece: {rechazos}"
        fuente = por_nombre[nombre]
        assert fuente.formato == formato, f"F1 CATALOGO: {relativa}: {fuente.formato}"
        assert fuente.ambito.visibility == visibilidad, f"F1 CATALOGO: {relativa}: {fuente.ambito}"
        assert fuente.ambito.workspace == "leyenda"
    for extension in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"):
        assert sources_catalog.EXTENSIONES_SOPORTADAS.get(extension) == "Imagen", (
            f"F1 CATALOGO: {extension} no se ofrece como imagen")


def test_el_panel_encola_una_imagen_por_el_mismo_camino_que_un_pdf(
        real_app, panel_on, cola, operador, boveda_imagenes, monkeypatch):
    monkeypatch.setenv(sources_catalog.ENV_RAIZ_BOVEDAS, str(boveda_imagenes))
    monkeypatch.setenv(sources_catalog.ENV_EXIGIR_MONTAJE, "0")

    html = operador.get(SLOT.prefix).text
    handle = _handle_de(html, "cronica escaneada")
    fila = _fila_de_ambito(html, handle)
    assert fila["visibilidad"] == "Jugadores", f"F1 CATALOGO: {fila}"

    envio = operador.post(
        "/panel/operations/ingestas",
        data={"fuente": handle, "csrf_token": _csrf_del_formulario(html)},
    )
    assert envio.status_code == 303, envio.text[:300]
    store = jobs_client._load_job_store()
    jobs = store.list_jobs(status="pending", db_path=str(cola))
    assert len(jobs) == 1, jobs
    payload = json.loads(jobs[0]["payload_json"])
    assert payload["source_path"].endswith("cronica-escaneada.png"), f"F1 CATALOGO: {payload}"
    assert payload["visibility"] == "player", f"F1 CATALOGO: {payload}"


# ===========================================================================
# 2. La región llega a la revisión y al resultado (F-2)
# ===========================================================================
def _parcial(row: dict) -> str:
    entorno = Environment(loader=FileSystemLoader(str(PLANTILLAS)), autoescape=True)
    return entorno.get_template("chassis/_region_de_la_evidencia.html").render(row=row)


def _item(evidencia: dict) -> dict:
    return {"proposal_id": "p1", "workspace": WS, "source_id": "cronica.png",
            "episode_text": "Sela Marrec es miembro de la Cofradia de Ambar.",
            "evidence": evidencia, "proposal": {}, "engine_decision": {}}


def test_la_region_del_ocr_llega_a_la_ficha_de_revision():
    fila = row_view(_item({"start": 0, "end": 11, "literal_text": "Sela Marrec",
                           "page": 1, "bbox": dict(CAJA), "media_type": "OCR_TEXT"}))
    assert fila["evidence_region"] == {"x": 10.0, "y": 25.0, "width": 50.0, "height": 12.5}, (
        f"F1 REGION NO LLEGA A LA REVISION: {fila.get('evidence_region')}")
    assert fila["evidence_page"] == 1

    html = _parcial(fila)
    assert html.find('data-role="region-de-la-evidencia"') >= 0, (
        f"F1 REGION NO LLEGA A LA REVISION: la ficha no pinta la region: {html!r}")
    assert html.find('data-width="50.0"') >= 0, f"F1 REGION NO LLEGA A LA REVISION: {html!r}"

    # EL MARCO: con el ancho y alto de la imagen leida, la caja se pinta sobre
    # un rectangulo con SU proporcion, no sobre un cuadrado fijo.
    con_marco = row_view(_item({"start": 0, "end": 11, "literal_text": "Sela Marrec",
                                "page": 1, "bbox": dict(CAJA), "media_type": "OCR_TEXT",
                                "frame": {"width": 1900, "height": 270}}))
    assert con_marco["evidence_region"].get("marco") == {"ancho": 1900, "alto": 270}, (
        f"F1 MARCO: {con_marco['evidence_region']}")
    html_marco = _parcial(con_marco)
    assert html_marco.find("aspect-ratio: 1900 / 270") >= 0, (
        f"F1 MARCO: la region no se pinta con la proporcion real: {html_marco!r}")
    assert html.find("aspect-ratio") < 0, "F1 MARCO: sin marco se inventa una proporcion"

    tarjeta = (PLANTILLAS / "chassis" / "review_item.html").read_text(encoding="utf-8")
    consola = (PLANTILLAS / "v3_review.html").read_text(encoding="utf-8")
    parcial = "_region_de_la_evidencia.html"
    assert parcial in tarjeta and parcial in consola, (
        "F1 REGION NO LLEGA A LA REVISION: una de las dos fichas no incluye la region")


def test_una_evidencia_sin_region_no_pinta_region_ninguna():
    fila = row_view(_item({"start": 0, "end": 11, "literal_text": "Sela Marrec"}))
    assert fila["evidence_region"] is None, "F1 REGION INVENTADA: un texto gana una region"
    assert _parcial(fila).strip() == "", "F1 REGION INVENTADA: se pinta una region vacia"
    # Una caja que se sale de la imagen es AUSENCIA, no una caja recortada.
    fuera = row_view(_item({"start": 0, "end": 1, "literal_text": "S",
                            "bbox": {"x": 0.8, "y": 0.0, "width": 0.5, "height": 0.1}}))
    assert fuera["evidence_region"] is None, "F1 REGION INVENTADA: caja fuera de la imagen"


def test_la_region_llega_a_la_ficha_de_procedencia_del_resultado():
    nombres = ("bbox_x", "bbox_y", "bbox_width", "bbox_height")
    faltan = [c for c in nombres if c not in lector.CAMPOS_FRAGMENTO]
    assert not faltan, f"F1 REGION NO LLEGA AL RESULTADO: el lector no pide {faltan}"

    lec = LectorFalso(
        aserciones=[{"assertion_id": "assertion:1", "subject_entity_id": "entity:a",
                     "object_entity_id": None, "predicate": "MEMBER_OF",
                     "idempotency_key": "k1"}],
        fragmentos=[{c: None for c in lector.CAMPOS_FRAGMENTO} | {
            "fragment_id": "f1", "literal_text": "Sela Marrec", "page": 1,
            "media_type": "OCR_TEXT", "bbox_x": 0.1, "bbox_y": 0.25,
            "bbox_width": 0.5, "bbox_height": 0.125,
            "bbox_frame_width": 1900, "bbox_frame_height": 270}],
    )
    for campo in ("bbox_frame_width", "bbox_frame_height"):
        assert campo in lector.CAMPOS_FRAGMENTO, f"F1 MARCO: el lector no pide {campo}"
    detalle = servicio.detalle_de_asercion(
        provider=ProveedorEspia(visibles=["entity:a"]), reader=lec, workspace=WS,
        apply_id=APPLY, assertion_id="assertion:1")
    assert detalle is not None and detalle.evidencias.filas, "sin evidencia"
    region = detalle.evidencias.filas[0].get("region")
    assert region == {"x": 10.0, "y": 25.0, "width": 50.0, "height": 12.5,
                      "marco": {"ancho": 1900, "alto": 270}}, (
        f"F1 REGION NO LLEGA AL RESULTADO: {region}")
    plantilla = (PLANTILLAS / "resultado" / "evidencia.html").read_text(encoding="utf-8")
    assert plantilla.find("ev.region") >= 0, (
        "F1 REGION NO LLEGA AL RESULTADO: la ficha de procedencia no la pinta")


# ===========================================================================
# 3. Frases del panel y salud
# ===========================================================================
def test_los_codigos_y_carencias_del_ocr_tienen_frase_propia():
    from jobs.handlers.ingest_v3 import CODIGOS

    for codigo in ("OCR_NO_DISPONIBLE", "IMAGEN_SIN_TEXTO", "IMAGEN_ILEGIBLE",
                   "IMAGEN_DEMASIADO_GRANDE", "OCR_FALLIDO",
                   "INTERPRETACION_VISUAL_NO_CONFIGURADA",
                   "PROVEEDOR_EXTERNO_NO_PERMITIDO"):
        assert codigo in CODIGOS and codigo in panel_errors.CATALOGO, f"F1 CODIGO: {codigo}"
    dibujo = panel_errors.CATALOGO["INTERPRETACION_VISUAL_NO_CONFIGURADA"]
    assert dibujo.find("interpretacion visual, que no esta configurada") >= 0, dibujo
    for carencia in ("PDF_PAGINAS_SIN_OCR", "PDF_PAGINAS_OCR_FALLIDO",
                     "PDF_PAGINAS_OCR_FUERA_DE_TOPE", "IMAGEN_PAGINAS_SIN_TEXTO",
                     "IMAGEN_PAGINAS_OCR_FALLIDO", "IMAGEN_PAGINAS_FUERA_DE_TOPE",
                     "IMAGEN_SIN_INTERPRETACION_VISUAL", "IMAGEN_SOLO_TEXTO_IMPRESO",
                     "PDF_PAGINAS_TRATADAS_COMO_ILUSTRACION", "RECORTES_FUERA_DE_TOPE"):
        frase = panel_errors.carencia(carencia)
        assert frase.find(carencia) < 0, f"F1 CODIGO: carencia sin frase: {carencia}"
    # La frase neutra NO afirma que la imagen tenga un dibujo.
    neutra = panel_errors.carencia("IMAGEN_SOLO_TEXTO_IMPRESO")
    assert neutra.find("dibujo") < 0 and neutra.find("mapa") < 0, (
        f"F1 INTERPRETACION VISUAL: la frase neutra afirma contenido visual: {neutra}")


def _ejecutable(ruta: Path, guion: str) -> Path:
    ruta.write_text("#!/bin/sh\n" + guion, encoding="utf-8")
    ruta.chmod(0o755)
    return ruta


def test_la_salud_mira_el_entorno_del_worker_y_dice_si_le_falta_el_ocr(tmp_path):
    componente = "ocr"
    assert componente in salud_runner.COMPONENT_NAMES, "F1 SALUD: la salud no mira el OCR"
    assert salud_runner.build_default_config()["ocr"] == {
        "unidad": "s9-knowledge-worker.service"}, "F1 SALUD: la salud no mira al worker"
    vacio = tmp_path / "bin-vacio"
    vacio.mkdir()
    r = salud.check_ocr(entorno_worker={
        "PATH": str(vacio),
        "S9K_TESSERACT_CMD": str(tmp_path / "no-hay-tesseract"),
        "S9K_PDFTOPPM_CMD": str(tmp_path / "no-hay-pdftoppm")})
    assert r.status == HealthStatus.DEGRADED, f"F1 SALUD: {r.status}"
    assert r.message.find("tesseract-ocr") >= 0, f"F1 SALUD: {r.message}"
    assert r.message.find("poppler-utils") >= 0, f"F1 SALUD: {r.message}"
    assert r.details["tesseract"] is False and r.details["pdftoppm"] is False


def test_la_salud_resuelve_como_el_worker_binarios_de_su_path_y_es_es_spa(tmp_path):
    binarios = tmp_path / "bin-del-worker"
    binarios.mkdir()
    _ejecutable(binarios / "tesseract",
                'echo "List of available languages in \\"/x\\" (2):"\necho eng\necho spa\n')
    _ejecutable(binarios / "pdftoppm", "exit 0\n")
    r = salud.check_ocr(entorno_worker={"PATH": str(binarios), "S9K_OCR_IDIOMA": "es"})
    assert r.status == HealthStatus.HEALTHY, f"F1 SALUD: {r.status}: {r.message}"
    assert r.details["idiomas_pedidos"] == ["spa"], (
        f"F1 SALUD: `es` no es `spa` para la salud: {r.details}")
    # El MISMO pedido sin el idioma instalado: la salud lo dice, como el worker.
    r = salud.check_ocr(entorno_worker={"PATH": str(binarios), "S9K_OCR_IDIOMA": "fr"})
    assert r.status == HealthStatus.DEGRADED, f"F1 SALUD: {r.status}"
    assert r.message.find("tesseract-ocr-fra") >= 0, f"F1 SALUD: {r.message}"


def test_si_no_puede_leer_el_entorno_del_worker_la_salud_dice_no_verificable(monkeypatch):
    monkeypatch.setattr(salud, "_entorno_de_unidad", lambda *a, **k: None)
    r = salud.check_ocr()
    assert r.status == HealthStatus.UNKNOWN, (
        f"F1 SALUD: sin el entorno del worker la salud da {r.status}, no «no verificable»")
    assert r.message.find("no verificable") >= 0, f"F1 SALUD: {r.message}"


# ===========================================================================
# 4. Ronda 3 · P3: el entorno del worker se FILTRA al leerlo; el TMPDIR existe
# ===========================================================================
#: Un secreto que el worker tiene en su entorno y el visor no debe tocar nunca.
SECRETO = "ValorSecretoDelWorker-no-debe-salir"


def test_el_entorno_del_worker_se_filtra_al_leerlo_y_el_secreto_no_sale(
        tmp_path, monkeypatch, caplog):
    import logging
    import subprocess as sp

    binarios = tmp_path / "bin-del-worker"
    binarios.mkdir()
    _ejecutable(binarios / "tesseract",
                'echo "List of available languages in \\"/x\\" (1):"\necho spa\n')
    _ejecutable(binarios / "pdftoppm", "exit 0\n")
    # Un `/proc` de mentira con el environ de un worker: el secreto en MEDIO.
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    (proc / "4242" / "environ").write_bytes(b"\0".join([
        b"PATH=" + str(binarios).encode(),
        b"S9K_NEO4J_PASSWORD=" + SECRETO.encode(),
        b"S9K_OCR_IDIOMA=es",
        b"OTRA_CLAVE=" + SECRETO.encode(),
        b"S9K_PDF_MAX_PAGINAS_SONDEADAS=300",
        b"",
    ]))

    class _Hecho:
        stdout = "4242\n"

    which_real, run_real = salud.shutil.which, sp.run
    monkeypatch.setattr(salud.shutil, "which",
                        lambda nombre, *a, **k: "/usr/bin/systemctl" if nombre == "systemctl"
                        else which_real(nombre, *a, **k))
    monkeypatch.setattr(salud.subprocess, "run",
                        lambda argv, **k: _Hecho() if argv[0] == "systemctl"
                        else run_real(argv, **k))
    caplog.set_level(logging.DEBUG)
    entorno = salud._entorno_de_unidad("s9-knowledge-worker.service", proc=proc)

    assert entorno == {"PATH": str(binarios), "S9K_OCR_IDIOMA": "es",
                       "S9K_PDF_MAX_PAGINAS_SONDEADAS": "300"}, (
        f"F1 SALUD SECRETO: el visor se queda con variables del worker que no son del OCR: "
        f"{sorted(entorno or {})}")
    monkeypatch.setattr(salud, "_entorno_de_unidad", lambda *a, **k: entorno)
    r = salud.check_ocr()
    assert r.status == HealthStatus.HEALTHY, f"F1 SALUD: {r.status}: {r.message}"
    volcado = json.dumps({"mensaje": r.message, "detalles": r.details}, default=str)
    assert volcado.find(SECRETO) < 0 and caplog.text.find(SECRETO) < 0, (
        "F1 SALUD SECRETO: el secreto del worker aparece en la salud o en el log")


def test_un_tmpdir_del_ocr_que_no_existe_lo_dice_la_salud_con_su_codigo(tmp_path):
    binarios = tmp_path / "bin-del-worker"
    binarios.mkdir()
    _ejecutable(binarios / "tesseract",
                'echo "List of available languages in \\"/x\\" (1):"\necho spa\n')
    _ejecutable(binarios / "pdftoppm", "exit 0\n")
    bien = salud.check_ocr(entorno_worker={"PATH": str(binarios),
                                           "S9K_OCR_TMPDIR": str(tmp_path)})
    assert bien.status == HealthStatus.HEALTHY, f"F1 SALUD: {bien.status}: {bien.message}"
    r = salud.check_ocr(entorno_worker={"PATH": str(binarios),
                                        "S9K_OCR_TMPDIR": str(tmp_path / "no-existe")})
    assert r.status == HealthStatus.DEGRADED, (
        f"F1 SALUD: un S9K_OCR_TMPDIR que no existe da {r.status}")
    assert r.message.find("OCR_TEMPORAL_NO_DISPONIBLE") >= 0, (
        f"F1 SALUD: el directorio temporal ausente no tiene su codigo: {r.message}")
    assert r.message.find("OCR_FALLIDO") < 0, f"F1 SALUD: {r.message}"
    assert "OCR_TEMPORAL_NO_DISPONIBLE" in panel_errors.CATALOGO, (
        "F1 CODIGO: OCR_TEMPORAL_NO_DISPONIBLE sin frase en el panel")


def test_el_preflight_comprueba_el_tmpdir_del_ocr():
    guion = (REPO / "deploy" / "scripts" / "preflight.sh").read_text(encoding="utf-8")
    assert guion.find('[ -d "${S9K_OCR_TMPDIR}" ]') >= 0 and guion.find(
        '[ -w "${S9K_OCR_TMPDIR}" ]') >= 0, (
        "F1 SALUD: el preflight no comprueba que S9K_OCR_TMPDIR exista y se pueda escribir")
    assert guion.find("OCR_TEMPORAL_NO_DISPONIBLE") >= 0, "F1 SALUD: preflight sin codigo"
