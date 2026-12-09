"""P2 · el PDF en el panel de Operaciones.

QUÉ DEFIENDE ESTA SUITE
-----------------------
La mitad del VISOR del paquete P2 (la del motor está en
`data-engine/app/tests/test_knowledge_v3_pdf_libros_largos.py`):

* un PDF de la bóveda se OFRECE en el catálogo jerárquico como cualquier `.md`,
  con su ámbito derivado de la carpeta (capa juego o partida, visibilidad);
* el panel lo pinta en el selector y en la tabla de ámbito;
* el catálogo del visor y el núcleo de ingesta declaran las MISMAS extensiones
  (si divergen, el panel ofrecería algo que el worker no sabe leer o al revés);
* un trabajo que termina con `PDF_SIN_TEXTO_EXTRAIBLE` se explica en el panel
  y en `/jobs/{id}` con la frase que dice que hace falta OCR.

El catálogo no abre los PDF (no los necesita para ofrecerlos), así que aquí
basta con ficheros que empiecen por `%PDF-`. La lectura real con `pypdf` se
prueba en la suite del motor, que corre en el job que tiene `pypdf`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import jobs_client, panel_errors, sources_catalog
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

REPO = Path(__file__).resolve().parents[2]
EJEMPLOS = REPO / "examples" / "ingesta-v3"

#: Un «PDF» que el catálogo acepta: el catálogo no lo abre, solo lo ofrece.
PDF_SINTETICO = b"%PDF-1.4\n% fichero sintetico de prueba\n%%EOF\n"

PDFS = {
    "compartido/manuales/manual-basico.pdf": ("player", None),
    "reservado/lore/secretos-del-director.pdf": ("narrator", None),
    "partidas/campana-grulla/secretos/el-impostor.pdf": ("secret", "campana-grulla"),
}


@pytest.fixture
def boveda_pdf(tmp_path: Path) -> Path:
    raiz = tmp_path / "bovedas"
    base = raiz / "l5r"
    base.mkdir(parents=True)
    perfil = json.loads((EJEMPLOS / sources_catalog.NOMBRE_PERFIL).read_text(encoding="utf-8"))
    perfil["workspace"] = "leyenda"
    perfil["source_asset_id"] = "profile:leyenda"
    (base / sources_catalog.NOMBRE_PERFIL).write_text(
        json.dumps(perfil, ensure_ascii=False), encoding="utf-8")
    for relativa in PDFS:
        destino = base / relativa
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(PDF_SINTETICO)
    texto = base / "compartido" / "lore" / "clanes.md"
    texto.parent.mkdir(parents=True, exist_ok=True)
    texto.write_text((EJEMPLOS / "nota-cofradia-de-ambar.md").read_text(encoding="utf-8"),
                     encoding="utf-8")
    return raiz


@pytest.fixture
def entorno_pdf(boveda_pdf: Path) -> dict:
    return {
        sources_catalog.ENV_RAIZ_BOVEDAS: str(boveda_pdf),
        sources_catalog.ENV_EXIGIR_MONTAJE: "0",
    }


def test_el_catalogo_de_la_boveda_ofrece_los_pdf_con_su_ambito(entorno_pdf):
    fuentes, rechazos = sources_catalog.listar_fuentes_boveda(entorno_pdf)
    por_nombre = {f.ruta.name: f for f in fuentes}

    for relativa, (visibilidad, partida) in PDFS.items():
        nombre = Path(relativa).name
        assert nombre in por_nombre, (
            f"{relativa} no se ofrece. Rechazos: "
            f"{[r for r in rechazos if r['ruta'].endswith('.pdf')]}"
        )
        fuente = por_nombre[nombre]
        assert fuente.formato == "PDF"
        assert fuente.ambito.workspace == "leyenda"
        assert fuente.ambito.visibility == visibilidad, (relativa, fuente.ambito)
        assert fuente.ambito.partida_id == partida, (relativa, fuente.ambito)
        assert fuente.para_pantalla()["formato"] == "PDF"

    assert not [r for r in rechazos if r["ruta"].endswith(".pdf")], rechazos
    # Y el texto sigue entrando igual que antes.
    assert por_nombre["clanes.md"].formato == "Markdown"


def test_el_catalogo_plano_tambien_ofrece_el_pdf(tmp_path):
    raiz = tmp_path / "fuentes"
    raiz.mkdir()
    (raiz / sources_catalog.NOMBRE_PERFIL).write_text(
        (EJEMPLOS / sources_catalog.NOMBRE_PERFIL).read_text(encoding="utf-8"),
        encoding="utf-8")
    (raiz / "manual.pdf").write_bytes(PDF_SINTETICO)
    (raiz / "nota.md").write_text("# Nota\n\nTexto.\n", encoding="utf-8")

    fuentes = sources_catalog.listar_fuentes({sources_catalog.ENV_DIRECTORIO_DE_FUENTES: str(raiz)})
    formatos = {f.ruta.name: f.formato for f in fuentes}
    assert formatos == {"manual.pdf": "PDF", "nota.md": "Markdown"}


def test_el_visor_y_el_nucleo_declaran_las_mismas_extensiones():
    from knowledge_v3.pipeline import ingest_cli

    assert set(sources_catalog.EXTENSIONES_SOPORTADAS) == set(ingest_cli.KIND_BY_EXTENSION)
    assert ingest_cli.KIND_BY_EXTENSION[".pdf"] == "PDF"


def test_el_panel_pinta_el_pdf_en_el_selector_y_su_ambito(real_app, panel_on, cola,
                                                           operador, boveda_pdf,
                                                           monkeypatch):
    monkeypatch.setenv(sources_catalog.ENV_RAIZ_BOVEDAS, str(boveda_pdf))
    monkeypatch.setenv(sources_catalog.ENV_EXIGIR_MONTAJE, "0")

    html = operador.get(SLOT.prefix).text
    handle = _handle_de(html, "manual basico")
    assert "(PDF," in html, "el selector no dice que la fuente es un PDF"
    fila = _fila_de_ambito(html, handle)
    assert fila["juego"] == "leyenda", fila
    assert fila["partida"] == "todo el juego", fila
    assert fila["visibilidad"] == "player", fila

    impostor = _fila_de_ambito(html, _handle_de(html, "el impostor"))
    assert impostor["visibilidad"] == "secret", impostor
    assert impostor["partida"] == "campana-grulla", impostor

    # Y se puede SOLICITAR: el trabajo lleva la fuente y su ámbito, igual que
    # el de un `.md`.
    envio = operador.post(
        "/panel/operations/ingestas",
        data={"fuente": handle, "csrf_token": _csrf_del_formulario(html)},
    )
    assert envio.status_code == 303, envio.text[:300]
    store = jobs_client._load_job_store()
    jobs = store.list_jobs(status="pending", db_path=str(cola))
    assert len(jobs) == 1, jobs
    payload = json.loads(jobs[0]["payload_json"])
    assert payload["source_path"].endswith("manual-basico.pdf")
    assert payload["workspace"] == "leyenda"
    assert payload["visibility"] == "player"
    assert payload["partida_id"] is None


def test_un_pdf_sin_texto_se_explica_en_el_panel_y_en_el_detalle_del_trabajo(
        real_app, panel_on, cola, operador):
    """Lo que el worker escribe para un PDF escaneado, leído por el visor.

    El worker y el handler se prueban en la suite del motor (con `pypdf`). Aquí
    se deja el trabajo EXACTAMENTE como lo deja el worker —`str()` y
    `error_code` de la excepción del handler, sin reintento— y se mira la
    pantalla.
    """
    from jobs.handlers.ingest_v3 import CODIGOS, IngestV3Error

    assert "PDF_SIN_TEXTO_EXTRAIBLE" in panel_errors.CATALOGO
    assert "PDF_ILEGIBLE" in panel_errors.CATALOGO
    assert set(CODIGOS) <= set(panel_errors.CATALOGO)

    store = jobs_client._load_job_store()
    job_id = store.create_job("leyenda", job_type="ingest_v3", db_path=str(cola),
                              payload={"source_title": "Manual escaneado"})
    error = IngestV3Error("PDF_SIN_TEXTO_EXTRAIBLE")
    assert error.retryable is False
    assert store.mark_failed(job_id, error_message=str(error), retry=error.retryable,
                             db_path=str(cola), error_code=error.error_code)

    panel = operador.get(f"{SLOT.prefix}?solicitado={job_id}")
    assert panel.status_code == 200
    assert 'data-resultado-estado="error"' in panel.text
    assert 'data-resultado-code="PDF_SIN_TEXTO_EXTRAIBLE"' in panel.text
    assert "necesita OCR" in panel.text

    detalle = operador.get(f"/jobs/{job_id}")
    assert detalle.status_code == 200
    assert "PDF_SIN_TEXTO_EXTRAIBLE" in detalle.text
    assert "necesita OCR" in detalle.text


def test_las_paginas_sin_leer_de_un_pdf_tienen_frase_propia():
    frase = panel_errors.carencia("PDF_PAGINAS_SIN_TEXTO")
    assert "OCR" in frase
    assert "PDF_PAGINAS_SIN_TEXTO" not in frase, (
        "la carencia se pinta con su codigo pelado: el panel no sabe explicarla"
    )
