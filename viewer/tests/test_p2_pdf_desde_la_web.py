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
  y en `/jobs/{id}` con la frase que dice que ni el OCR lee nada (F-3).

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
    assert fila["visibilidad"] == "Jugadores", fila  # P4: se pinta la etiqueta, no el codigo

    impostor = _fila_de_ambito(html, _handle_de(html, "el impostor"))
    assert impostor["visibilidad"] == "Secreto", impostor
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
    assert "OCR tampoco" in panel.text

    detalle = operador.get(f"/jobs/{job_id}")
    assert detalle.status_code == 200
    assert "PDF_SIN_TEXTO_EXTRAIBLE" in detalle.text
    assert "OCR tampoco" in detalle.text


def test_las_paginas_sin_leer_de_un_pdf_tienen_frase_propia():
    frase = panel_errors.carencia("PDF_PAGINAS_SIN_TEXTO")
    assert "OCR" in frase
    assert "PDF_PAGINAS_SIN_TEXTO" not in frase, (
        "la carencia se pinta con su codigo pelado: el panel no sabe explicarla"
    )


# ===========================================================================
# SEGUNDA RONDA (P2-1, P2-4, P3-1, P3-3)
# ===========================================================================

def test_las_paginas_ilegibles_y_los_limites_tienen_frase_propia():
    frase = panel_errors.carencia("PDF_PAGINAS_ILEGIBLES")
    assert frase.find("PDF_PAGINAS_ILEGIBLES") < 0, "carencia sin frase en el panel"
    for codigo in ("PDF_CON_CONTRASENA", "PDF_CIFRADO_NO_SOPORTADO",
                   "PDF_TEXTO_SOLO_EN_ANOTACIONES",
                   "FUENTE_DEMASIADO_GRANDE", "INGEST_TIEMPO_AGOTADO",
                   "INGEST_RECURSOS_AGOTADOS"):
        assert codigo in panel_errors.CATALOGO, codigo
    # Lo que agota el servidor NO se presenta como un defecto del documento, y
    # un PDF con texto solo en anotaciones NO se llama «escaneado».
    assert panel_errors.CATALOGO["INGEST_RECURSOS_AGOTADOS"].find(
        "No es un defecto demostrado del documento") >= 0
    assert panel_errors.CATALOGO["PDF_TEXTO_SOLO_EN_ANOTACIONES"].find("escaneado") < 0


def test_el_catalogo_declara_y_no_ofrece_una_fuente_por_encima_del_tope(boveda_pdf):
    enorme = boveda_pdf / "l5r" / "compartido" / "manuales" / "enorme.pdf"
    enorme.write_bytes(PDF_SINTETICO + b"0" * (2 * 1024 * 1024))
    entorno = {
        sources_catalog.ENV_RAIZ_BOVEDAS: str(boveda_pdf),
        sources_catalog.ENV_EXIGIR_MONTAJE: "0",
        sources_catalog.ENV_MAX_FICHERO_MB: "1",
    }
    fuentes, rechazos = sources_catalog.listar_fuentes_boveda(entorno)
    nombres = {f.ruta.name for f in fuentes}
    assert "enorme.pdf" not in nombres
    rechazo = [r for r in rechazos if r["ruta"].endswith("enorme.pdf")]
    assert rechazo and rechazo[0]["motivo"] == "FUENTE_DEMASIADO_GRANDE", rechazos
    assert rechazo[0]["detalle"].find("es 1 MB") >= 0, rechazo
    # Los demas, pequenos, se siguen ofreciendo.
    assert "manual-basico.pdf" in nombres
    # Un valor invalido no apaga el tope: rige el defecto.
    assert sources_catalog.max_fichero_mb({sources_catalog.ENV_MAX_FICHERO_MB: "0"}) == \
        sources_catalog.DEFECTO_MAX_FICHERO_MB


def test_el_visor_y_el_worker_tienen_el_mismo_tope_de_tamano_por_defecto():
    from jobs.handlers import ingest_v3

    assert ingest_v3.ENV_MAX_FICHERO_MB == sources_catalog.ENV_MAX_FICHERO_MB
    assert ingest_v3.DEFECTO_MAX_FICHERO_MB == sources_catalog.DEFECTO_MAX_FICHERO_MB


def _propuesta_con_pagina(pagina: int) -> dict:
    """Un documento de revision de la CADENA REAL, con la pagina que el
    exportador anade a la evidencia de un PDF (eso lo mide la suite del motor,
    que tiene `pypdf`; este job no lo tiene)."""
    from test_veracidad_de_la_tarjeta_de_review import T_AFIRMATIVO, _cadena_real

    documento = _cadena_real("pagina-de-un-pdf", T_AFIRMATIVO)
    documento["evidence"]["page"] = pagina
    return documento


def test_la_pagina_se_pinta_en_v3_review(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.main  # noqa: F401  (instala `chassis_nav` en el entorno Jinja)
    from app.authz.dependencies import get_filtered_provider, get_visibility_scope
    from app.authz.scope import UNRESTRICTED
    from app.deps import get_provider
    from app.routers import v3_review as router_module
    from app.services.v3_review import ReviewService

    documento = _propuesta_con_pagina(7)
    propuestas = tmp_path / "proposals"
    propuestas.mkdir()
    (propuestas / "pdf.json").write_text(json.dumps(documento, ensure_ascii=False),
                                         encoding="utf-8")
    decisiones = tmp_path / "actas" / "decisiones.jsonl"
    decisiones.parent.mkdir()
    servicio = ReviewService(propuestas, decisiones)
    original = router_module._service
    router_module._service = lambda: servicio
    api = FastAPI()
    api.include_router(router_module.router)
    api.dependency_overrides[get_visibility_scope] = lambda: UNRESTRICTED
    api.dependency_overrides[get_filtered_provider] = lambda: get_provider()
    try:
        pantalla = TestClient(api).get(f"/v3/review?workspace={documento['workspace']}")
    finally:
        router_module._service = original
    assert pantalla.status_code == 200, pantalla.text[:300]
    assert pantalla.text.count(
        '<span data-role="pagina-de-la-evidencia">página 7</span>') == 1, (
        "la tarjeta de /v3/review no dice la pagina de la cita"
    )


def test_la_pagina_se_pinta_en_la_consola_del_chasis(tmp_path, monkeypatch,
                                                     lector_por_dependencia):
    import os

    from fastapi.testclient import TestClient

    from app.chassis import FEATURE_SLOTS, slot_flag_env
    from app.main import app as app_real
    from app.routers import chassis_review as panel
    from app.services.v3_review import ReviewService

    slot = next(s for s in FEATURE_SLOTS if s.key == "C")
    documento = _propuesta_con_pagina(7)
    propuestas = tmp_path / "proposals"
    propuestas.mkdir(parents=True)
    (propuestas / "package.json").write_text(
        json.dumps({"items": [documento]}, ensure_ascii=False), encoding="utf-8")
    servicio = ReviewService(propuestas, tmp_path / "actas" / "decisiones.jsonl")
    monkeypatch.setattr(panel, "_service", lambda: servicio)
    monkeypatch.setenv(slot_flag_env(slot), "true")
    lector_por_dependencia(app_real, workspace=documento["workspace"])
    try:
        cliente = TestClient(app_real)
        params = {"workspace": documento["workspace"]}
        ficha = cliente.get(f"{slot.prefix}/item/{documento['proposal_id']}", params=params)
        lista = cliente.get(slot.prefix, params=params)
    finally:
        app_real.dependency_overrides.clear()
        os.environ.pop(slot_flag_env(slot), None)
    assert ficha.status_code == 200, ficha.text[:300]
    assert ficha.text.count('<p data-role="pagina-de-la-evidencia">página 7</p>') == 1, (
        "la ficha de /panel/review no dice la pagina de la cita"
    )
    assert lista.status_code == 200, lista.text[:300]
    assert lista.text.count(
        '<span data-role="pagina-de-la-evidencia">(página 7)</span>') == 1, (
        "la lista de /panel/review no dice la pagina de la cita"
    )
