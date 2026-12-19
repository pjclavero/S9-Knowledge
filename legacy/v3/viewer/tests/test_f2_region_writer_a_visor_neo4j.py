# -*- coding: utf-8 -*-
"""F-2 · LA REGION DE LA EVIDENCIA OCR, DEL WRITER REAL AL LECTOR DEL VISOR.

QUE SE MIDE
-----------
Una imagen pasa por la ruta del operador (`ingest_cli.run_ingest`: fichero ->
reconciliar -> altas aprobadas -> APPLY real, con procedencia) y se lee con el
lector REAL de procedencia del visor (`ProvenanceReader` sobre el driver):

* el fragmento que sostiene cada hecho trae su REGION (`bbox_x`, `bbox_y`,
  `bbox_width`, `bbox_height`), su PAGINA y el MARCO de la imagen leida
  (`bbox_frame_width`, `bbox_frame_height`), con los valores que dio el OCR;
* la ficha de procedencia del resultado (`detalle_de_asercion`) la entrega en
  porcentajes con su marco.

Las pruebas sin base (`test_f1_ocr_en_el_visor.py`) usan un lector FALSO con
las claves ya puestas: no pueden ver si el PRODUCTOR las escribe. Esta si.

El OCR es un doble LOCAL con cajas fijas: este job instala las dependencias del
visor y Pillow (para el RECORTE que guarda la ingesta), no Tesseract; lo que
se mide aqui es el viaje de la caja y del recorte, no la lectura (esa la mide
`data-engine/app/tests/test_f1_ocr_imagenes.py` con Tesseract real). La imagen
es una PNG minima hecha con la biblioteca estandar.

F-2 ronda 3: el RECORTE que la ingesta real dejo junto al paquete se entrega
por la politica del hecho (`recorte_de_asercion` sobre la ficha leida del
grafo): quien ve el hecho lo recibe; quien no lo ve, o lo pide desde otro
juego, no.

Va en la invocacion del paso «Authz integration» de `ci.yml`: usa la familia
`NEO4J_TEST_URI`, y fuera de esa linea saldria SKIPPED con rc=0.

NUNCA produccion: solo instancia efimera y local.
"""
from __future__ import annotations

import json
import os
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest

URI = os.environ.get("NEO4J_TEST_URI")
USER = os.environ.get("NEO4J_TEST_USER", "neo4j")
PASSWORD = os.environ.get("NEO4J_TEST_PASSWORD")

pytestmark = pytest.mark.skipif(
    not URI or not PASSWORD,
    reason="sin Neo4j efimero (define NEO4J_TEST_URI y NEO4J_TEST_PASSWORD)",
)

pytest.importorskip("jsonschema")
pytest.importorskip("neo4j")

ANFITRIONES_EFIMEROS = frozenset({"localhost", "127.0.0.1", "::1", "neo4j"})

RAIZ = Path(__file__).resolve().parents[2]
EJEMPLOS = RAIZ / "examples" / "ingesta-v3"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"

#: Workspace PROPIO, disjunto del de las demas suites que comparten instancia.
WS = "f2-region-ocr"
OPERADOR = "f2-region"
AHORA = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

#: Lo que «lee» el OCR de mentira: dos lineas, cada una con SU caja.
LINEAS = (
    ("Sela Marrec es miembro de la Cofradia de Ambar.",
     {"x": 0.03, "y": 0.2, "width": 0.62, "height": 0.19}),
    ("La Cofradia de Ambar es aliada de la Casa del Ciervo.",
     {"x": 0.03, "y": 0.5, "width": 0.7, "height": 0.19}),
)
MARCO = (1900, 270)


def _exigir_efimera(uri: str) -> None:
    host = (urlparse(uri).hostname or "").strip().lower()
    if host not in ANFITRIONES_EFIMEROS:
        raise RuntimeError(
            f"NEO4J_TEST_URI apunta a {host!r}, que no es una base efimera. "
            f"Anfitriones admitidos: {sorted(ANFITRIONES_EFIMEROS)}."
        )


def _png_minima() -> bytes:
    """PNG valida de 2x2 en gris, solo con la biblioteca estandar."""
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return (struct.pack(">I", len(datos)) + tipo + datos
                + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF))

    filas = b"".join(b"\x00" + b"\xff\xff" for _ in range(2))
    return (b"\x89PNG\r\n\x1a\n"
            + trozo(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(filas)) + trozo(b"IEND", b""))


class _OcrLocalConCajas:
    """OCR LOCAL de mentira: el texto de `LINEAS`, cada linea con su caja."""

    provider_kind = "local"
    name = "ocr-con-cajas"
    version = "0"

    def recognize(self, request):
        from knowledge_v3.multimodal.adapters.visual import (
            MODE_OCR, VisualResult, VisualTextSpan)

        if request.mode != MODE_OCR:
            return None
        texto, spans, cursor = "", [], 0
        for indice, (linea, caja) in enumerate(LINEAS):
            if indice:
                texto += "\n"
                cursor += 1
            spans.append(VisualTextSpan(text=linea, start=cursor, end=cursor + len(linea),
                                        bbox=dict(caja), confidence=0.95))
            texto += linea
            cursor += len(linea)
        return VisualResult(
            mode=MODE_OCR, region_id=request.region.region_id, confidence=0.95,
            text=texto, provider="local", name=self.name, version=self.version,
            spans=tuple(spans),
            metadata={"image_width": MARCO[0], "image_height": MARCO[1]})


@pytest.fixture(scope="module")
def boveda(tmp_path_factory) -> dict:
    raiz = tmp_path_factory.mktemp("f2-region")
    perfil = json.loads(PERFIL.read_text(encoding="utf-8"))
    catalogo = json.loads(CATALOGO.read_text(encoding="utf-8"))
    (raiz / "perfil-operador.json").write_text(json.dumps(
        {**perfil, "workspace": WS, "source_asset_id": f"profile:{WS}"},
        ensure_ascii=False), encoding="utf-8")
    (raiz / "catalogo-workspace.json").write_text(json.dumps(
        {**catalogo, "workspace": WS}, ensure_ascii=False), encoding="utf-8")
    imagen = raiz / "compartido" / "cronica-escaneada.png"
    imagen.parent.mkdir(parents=True)
    imagen.write_bytes(_png_minima())
    return {"perfil": raiz / "perfil-operador.json",
            "catalogo": raiz / "catalogo-workspace.json", "imagen": imagen,
            # El almacen de propuestas (y de RECORTES) de ESTE modulo: el del
            # conftest es de cada caso, y el apply es de todo el modulo.
            "propuestas": raiz / "propuestas"}


@pytest.fixture(scope="module")
def driver():
    from neo4j import GraphDatabase

    _exigir_efimera(URI)
    drv = GraphDatabase.driver(URI, auth=(USER, PASSWORD))
    drv.verify_connectivity()
    with drv.session() as s:
        s.run("MATCH (n) WHERE n.workspace = $ws DETACH DELETE n", {"ws": WS})
    yield drv
    with drv.session() as s:
        s.run("MATCH (n) WHERE n.workspace = $ws DETACH DELETE n", {"ws": WS})
    drv.close()


@pytest.fixture(scope="module")
def apply_real(driver, boveda):
    """UN apply REAL de la imagen por la ruta del producto. Devuelve su `apply_id`."""
    from knowledge_v3.pipeline import entity_decisions, ingest_cli
    from knowledge_v3.writer import bootstrap_writer_schema

    bootstrap_writer_schema(driver)

    def ingesta(altas=(), apply=False, env=None):
        return ingest_cli.run_ingest(
            boveda["imagen"], profile_path=boveda["perfil"],
            catalog_path=boveda["catalogo"], workspace=WS, driver=driver,
            now=AHORA, ingested_at=AHORA, approved_altas=list(altas),
            apply=apply, operator_id=OPERADOR, writer_env=env,
            visual_provider=_OcrLocalConCajas(),
            review_proposals_dir=boveda["propuestas"],
        )

    primera = ingesta()
    ledger = entity_decisions.reconcile(
        resolutions=(primera["candidates"]["link_existing"]
                     + primera["candidates"]["create_entity"]),
        graph_entity_ids=[], workspace=WS, source_path=str(boveda["imagen"]),
        names_by_mention={}, catalog_by_entity={},
    )
    assert ledger.altas, "sin altas pendientes no hay nada que aplicar"
    aprobado = entity_decisions.approve(
        ledger, [d.entity_id for d in ledger.altas], reviewer=OPERADOR, at=AHORA)
    altas = entity_decisions.approved_snapshot_entities(aprobado)

    informe = ingesta(altas=altas, apply=True, env={
        "S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": WS})
    escritura = informe["write"]
    assert escritura["outcome"] != "ABORTED", (
        f"la escritura ABORTO ({escritura.get('codes')}): esta suite mediria el vacio")
    assert escritura["applied_operations"] > 0, f"cero operaciones aplicadas: {escritura}"
    apply_id = informe["apply_identity"]["apply_id"]
    assert apply_id, "el producto no declaro apply_id"
    return apply_id


def _aserciones(driver, apply_id) -> list:
    from app.providers.provenance_reader import ProvenanceReader

    lector = ProvenanceReader(driver)
    claves = [o["idempotency_key"] for o in lector.operations_of_apply(WS, apply_id)
              if o.get("idempotency_key")]
    return lector.assertions_for_keys(WS, claves) if claves else []


def test_el_fragmento_que_sostiene_un_hecho_trae_su_region_y_su_marco(driver, apply_real):
    from app.providers.provenance_reader import ProvenanceReader

    aserciones = _aserciones(driver, apply_real)
    assert aserciones, "F2 REGION EN NEO4J: el apply no dejo hechos que mirar"
    lector = ProvenanceReader(driver)
    cajas = [caja for _, caja in LINEAS]
    vistos = 0
    for asercion in aserciones:
        for fragmento in lector.fragments_supporting(WS, asercion["assertion_id"]):
            if fragmento.get("media_type") != "OCR_TEXT":
                continue
            vistos += 1
            caja = {c: fragmento.get(f"bbox_{c}") for c in ("x", "y", "width", "height")}
            assert caja in cajas, (
                f"F2 REGION EN NEO4J: la caja leida del grafo no es la del OCR: {caja}")
            assert fragmento.get("page") == 1, f"F2 REGION EN NEO4J: pagina {fragmento}"
            assert (fragmento.get("bbox_frame_width"),
                    fragmento.get("bbox_frame_height")) == MARCO, (
                f"F2 MARCO EN NEO4J: el marco no llega al grafo: {fragmento}")
    assert vistos, "F2 REGION EN NEO4J: ningun hecho esta sostenido por un fragmento OCR"


def test_la_ficha_de_procedencia_entrega_la_region_leida_del_grafo(driver, apply_real):
    from app.providers.provenance_reader import ProvenanceReader
    from app.services import result_provenance as servicio
    from test_resultado_procedencia import ProveedorEspia

    asercion = _aserciones(driver, apply_real)[0]
    visibles = [e for e in (asercion.get("subject_entity_id"),
                            asercion.get("object_entity_id")) if e]
    detalle = servicio.detalle_de_asercion(
        provider=ProveedorEspia(visibles=visibles, workspaces=(WS,)),
        reader=ProvenanceReader(driver), workspace=WS, apply_id=apply_real,
        assertion_id=asercion["assertion_id"])
    assert detalle is not None and detalle.evidencias.filas, (
        "F2 REGION EN NEO4J: la ficha no trae evidencia")
    regiones = [f.get("region") for f in detalle.evidencias.filas if f.get("region")]
    assert regiones, "F2 REGION EN NEO4J: la ficha no trae la region"
    esperadas = [{"x": round(c["x"] * 100, 1), "y": round(c["y"] * 100, 1),
                  "width": round(c["width"] * 100, 1), "height": round(c["height"] * 100, 1),
                  "marco": {"ancho": MARCO[0], "alto": MARCO[1]}} for _, c in LINEAS]
    for region in regiones:
        assert region in esperadas, f"F2 REGION EN NEO4J: {region}"


def _detalle(driver, apply_id, asercion, *, visibles, workspace=WS):
    from app.providers.provenance_reader import ProvenanceReader
    from app.services import result_provenance as servicio
    from test_resultado_procedencia import ProveedorEspia

    return servicio.detalle_de_asercion(
        provider=ProveedorEspia(visibles=visibles, workspaces=(WS,)),
        reader=ProvenanceReader(driver), workspace=workspace, apply_id=apply_id,
        assertion_id=asercion["assertion_id"])


def test_el_recorte_de_la_ingesta_se_sirve_solo_a_quien_ve_el_hecho(
        driver, apply_real, boveda, monkeypatch):
    """F-2 ronda 3: el recorte que dejo la ingesta REAL, por la politica del hecho."""
    from app.services import result_provenance as servicio

    # El visor mira el MISMO almacen que el worker uso (invariante de despliegue).
    monkeypatch.setenv("S9K_V3_REVIEW_PROPOSALS_DIR", str(boveda["propuestas"]))
    asercion = _aserciones(driver, apply_real)[0]
    visibles = [e for e in (asercion.get("subject_entity_id"),
                            asercion.get("object_entity_id")) if e]

    detalle = _detalle(driver, apply_real, asercion, visibles=visibles)
    assert detalle is not None, "F2 RECORTE EN NEO4J: la ficha no se entrega"
    con_recorte = [f for f in detalle.evidencias.filas if f.get("recorte_url")]
    assert con_recorte, (
        "F1 RECORTE NO LLEGA A LA PANTALLA: ningun soporte OCR leido del grafo trae su "
        "recorte (¿la ingesta no lo guardo, o el fragmento del grafo no es el del paquete?)")
    fragment_id = con_recorte[0]["fragmento"]["fragment_id"]
    datos = servicio.recorte_de_asercion(detalle, fragment_id)
    assert datos and datos.startswith(b"\x89PNG"), (
        "F1 RECORTE NO SE SIRVE: el recorte del soporte no se lee")

    # Quien no ve el hecho (sujeto fuera de su ambito) no recibe el recorte.
    oculto = _detalle(driver, apply_real, asercion, visibles=[])
    assert servicio.recorte_de_asercion(oculto, fragment_id) is None, (
        "F1 RECORTE SIN AUTORIZACION: sin ver el hecho se entrega su recorte")
    # Otro juego: el mismo apply y el mismo hecho pedidos en otro workspace.
    ajeno = _detalle(driver, apply_real, asercion, visibles=visibles,
                     workspace="f2-otro-juego")
    assert servicio.recorte_de_asercion(ajeno, fragment_id) is None, (
        "F1 RECORTE SIN AUTORIZACION: el recorte se entrega desde otro juego")
