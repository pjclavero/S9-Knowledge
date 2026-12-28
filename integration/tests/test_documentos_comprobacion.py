"""T01 (parte B): SourceChunk válidos con offsets exactos; bóvedas; ruta B5 con un motor doble."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from s9k_contrato.conocimiento import BatchMetrics, BatchOutcome, EngineInfo, KnowledgeBatch
from s9k_contrato.ids import config_id, derive_id, sha256_de
from s9k_contrato.motor import EngineContext
from s9k_contrato.version import CONTRACT_VERSION

from s9k_integracion.bovedas import detectar_bovedas, documentos_de
from s9k_integracion.busqueda import BusquedaCandidatos
from s9k_integracion.comprobacion import cargar_motor, ejecutar
from s9k_integracion.documentos import FuenteIlegible, leer_fuente, leer_pdf, leer_texto
from s9k_integracion.errores import MotorNoDisponible
from s9k_integracion.fragmentacion import fragmentar

V = "boveda-a"
RUN = derive_id("run", V, "r")
JOB = derive_id("job", V, "j")
CFG = config_id("prueba")
TEXTO = ("Felipe, rey de Castilla, envió al capitán Rodrigo a Toledo.\r\n\r\n"
         "Allí vivía otro Felipe, criado de un mercader. " * 3 + "\r\n\r\nRodrigo no conocía al criado.")


def _chunks(datos: bytes, nombre="a/doc.txt", max_c=120):
    doc = leer_fuente(datos, nombre=nombre)
    return doc, fragmentar(doc, vault_id=V, vault_path=nombre, source_hash=sha256_de(datos), document_revision=1,
                           run_id=RUN, job_id=JOB, config_snapshot_id=CFG, language="es", max_caracteres=max_c,
                           created_at=datetime(2026, 12, 19, tzinfo=timezone.utc))


def test_fragmentos_validos_y_offsets_exactos():
    datos = TEXTO.encode("utf-8")
    doc, chunks = _chunks(datos)
    assert len(chunks) >= 3 and not doc.posiciones_originales  # CRLF normalizado
    for c in chunks:
        assert doc.texto[c.char_start:c.char_end] == c.text and len(c.text) <= 120
        assert c.chunk_count == len(chunks)
    assert "Castilla" in chunks[0].text and chunks[-1].text.endswith("criado.")
    _, otra = _chunks(datos)
    assert [c.chunk_id for c in otra] == [c.chunk_id for c in chunks]  # deterministas
    with pytest.raises(FuenteIlegible):
        leer_texto(b"\xff\xfe no utf8")


def _pdf(paginas: list[str]) -> bytes:
    """PDF mínimo escrito a mano (una fuente Helvetica, una línea por página)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for t in paginas:
        flujo = f"BT /F1 12 Tf 72 720 Td ({t}) Tj ET" if t else ""
        objs.append(f"<< /Length {len(flujo)} >>\nstream\n{flujo}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_pdf_paginas_y_pendientes_de_ocr():
    pytest.importorskip("pypdf")
    datos = _pdf(["Rodrigo regreso de Toledo con el rey.", "", "El criado Felipe aseguro algo."])
    doc = leer_pdf(datos, nombre="b.pdf")
    assert doc.paginas == 3 and doc.paginas_sin_texto == [2]
    _, chunks = _chunks(datos, nombre="b.pdf", max_c=4000)
    assert len(chunks) == 1 and chunks[0].source_ref.pages == [1, 3]
    assert [s.page for s in chunks[0].offset_map] == [1, None, 3]


def test_bovedas(tmp_path):
    for d in ("boveda-a", "_plantilla", ".oculta", "Con Espacios"):
        (tmp_path / d).mkdir()
    (tmp_path / "boveda-a" / "sub").mkdir()
    (tmp_path / "boveda-a" / "sub" / "x.md").write_text("hola")
    (tmp_path / "boveda-a" / "y.bin").write_bytes(b"\0")
    (tmp_path / "enlace").symlink_to(tmp_path / "boveda-a")
    validas, descartadas = detectar_bovedas(tmp_path)
    assert [b.vault_id for b in validas] == ["boveda-a"]
    assert {(d.nombre, d.motivo) for d in descartadas} == {("Con Espacios", "nombre_no_valido_como_vault_id"),
                                                          ("enlace", "enlace_simbolico")}
    assert documentos_de(validas[0]) == ["sub/x.md"]


class MotorDoble:
    """Doble del motor de A: solo contabiliza fragmentos. No extrae nada."""

    name, version = "doble", "0"

    def __init__(self, perder_uno=False):
        self.perder_uno = perder_uno

    def process(self, chunks, context):
        ids = [c.chunk_id for c in chunks][: -1 if self.perder_uno else None]
        return KnowledgeBatch(schema_version=CONTRACT_VERSION, batch_id=derive_id("bat", V, "x"), vault_id=V,
                              run_id=RUN, job_id=JOB, config_snapshot_id=CFG, engine=EngineInfo(name="doble", version="0"),
                              created_at=datetime(2026, 12, 19, tzinfo=timezone.utc), chunk_ids_processed=ids,
                              ambito=context.ambito,
                              metrics=BatchMetrics(chunks_received=len(chunks), chunks_processed=len(ids), chunks_pending=0,
                                                   chunks_failed=0, wall_seconds=0, mentions=0, entities_new=0,
                                                   entities_linked=0),
                              outcome=BatchOutcome.completo_sin_hechos)


def test_ruta_b5_valida_y_detecta_falso_completo():
    _, chunks = _chunks(TEXTO.encode())
    ctx = EngineContext(vault_id=V, run_id=RUN, job_id=JOB, config_snapshot_id=CFG, deadline_seconds=60,
                        providers=None, lookup=BusquedaCandidatos(), ambito=chunks[0].ambito)
    ok = ejecutar(MotorDoble(), chunks, ctx)
    assert ok.valido, (ok.violaciones, ok.contabilidad)
    malo = ejecutar(MotorDoble(perder_uno=True), chunks, ctx)
    assert not malo.valido and malo.contabilidad
    with pytest.raises(MotorNoDisponible):
        cargar_motor("modulo_que_no_existe_s9k:crear_motor")


def _con_contexto(chunk, previos):
    """El fragmento cita como contexto previo los fragmentos dados (otro lote del mismo documento)."""
    from s9k_contrato.fuente import SourceChunk
    return SourceChunk.model_validate({**chunk.model_dump(), "prior_context": {
        "previous_chunk_ids": [p.chunk_id for p in previos], "text": " ".join(p.text for p in previos)}})


def test_documento_partido_y_reanudacion_validan_con_el_contexto_previo():
    """1.2.0 (A): los fragmentos de prior_context.previous_chunk_ids se pasan a validar_lote. Un documento
    partido en dos lotes, y la reanudación que solo reprocesa el último fragmento, tienen el contexto en el
    lote anterior: sin pasarlo, cada fragmento queda pendiente del escritor (no publicable) y el
    pendiente viaja con el resultado; con él, no queda ninguno."""
    _, chunks = _chunks(TEXTO.encode())
    primero, resto = chunks[:1], [_con_contexto(c, chunks[:1]) for c in chunks[1:]]
    por_id = {c.chunk_id: c for c in [*primero, *resto]}
    ctx = EngineContext(vault_id=V, run_id=RUN, job_id=JOB, config_snapshot_id=CFG, deadline_seconds=60,
                        providers=None, lookup=BusquedaCandidatos(), ambito=chunks[0].ambito)
    assert ejecutar(MotorDoble(), primero, ctx).valido
    sin = ejecutar(MotorDoble(), resto, ctx)
    assert {x.code for x in sin.pendientes} == {"CONTEXTO_NO_COMPROBABLE"} and len(sin.pendientes) == len(resto)
    assert sin.pendientes_json()[0]["code"] == "CONTEXTO_NO_COMPROBABLE"
    for r in (ejecutar(MotorDoble(), resto, ctx, contexto_previo=por_id),
              ejecutar(MotorDoble(), resto[-1:], ctx, contexto_previo=por_id)):            # y la reanudación
        assert r.valido and r.pendientes == []


def test_un_lote_no_junta_fragmentos_con_cadenas_de_ambito_distintas():
    from s9k_contrato.comun import AmbitoRef
    from s9k_contrato.fuente import SourceChunk
    from s9k_contrato.ids import ambito_raiz
    from s9k_integracion.comprobacion import contexto_de_ambito
    from s9k_integracion.errores import ConfiguracionInvalida
    _, chunks = _chunks(TEXTO.encode())
    p = derive_id("amb", V, "p")
    a = AmbitoRef(ambito_id=p, nivel="partida", cadena=[ambito_raiz(V), derive_id("amb", V, "c1")])
    b = AmbitoRef(ambito_id=p, nivel="partida", cadena=[ambito_raiz(V), derive_id("amb", V, "c2")])
    con = lambda c, amb: SourceChunk.model_validate({**c.model_dump(), "ambito": amb and amb.model_dump()})
    assert contexto_de_ambito([con(chunks[0], a), con(chunks[1], a)])[0] == a
    for otro in (b, None):
        with pytest.raises(ConfiguracionInvalida, match="cadena"):
            contexto_de_ambito([con(chunks[0], a), con(chunks[1], otro)])
