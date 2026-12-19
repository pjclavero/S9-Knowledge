"""Documento leído -> `SourceChunk` del contrato, con offsets y `offset_map` verificables.

Adaptación de la segmentación de
`legacy/v3/data-engine/app/knowledge_v3/multimodal/adapters/text.py@v3-archivada`
(párrafos por línea en blanco y troceado acotado de lo que no cabe) y de los ids
por SHA-256 de `multimodal/ids.py@v3-archivada`, ahora con `s9k_contrato.ids`.

Diferencias con la V3: en lugar de episodios de tamaño fijo, se agrupan párrafos
consecutivos hasta `max_caracteres` (estructura natural), y cada fragmento es una
subcadena EXACTA del texto normalizado del documento: `chunk.text ==
documento[char_start:char_end]`. El `offset_map` cubre el fragmento de forma
contigua y marca la página de cada tramo; los separadores entre páginas quedan en
un tramo sin página. `source_start/source_end` solo se rellenan cuando el texto
normalizado conserva las posiciones del original (texto sin CR ni BOM).
"""
from __future__ import annotations

from datetime import datetime, timezone

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.fuente import OffsetSpan, SourceChunk, SourceRef
from s9k_contrato.ids import derive_id
from s9k_contrato.version import CONTRACT_VERSION

from .documentos import DocumentoLeido, split_bounded, split_paragraphs

CHUNKING_VERSION = "b-parrafos-v1"


def id_documento(vault_id: str, vault_path: str) -> str:
    """Estable para el mismo documento a lo largo de sus versiones (no depende del hash)."""
    return derive_id("doc", vault_id, vault_path)


def tramos_de_fragmento(texto: str, max_caracteres: int) -> list[tuple[int, int]]:
    """Agrupa párrafos consecutivos hasta `max_caracteres`; trocea los que no caben."""
    unidades: list[tuple[int, int]] = []
    for s, e in split_paragraphs(texto):
        if e - s <= max_caracteres:
            unidades.append((s, e))
        else:
            unidades.extend(split_bounded(texto, s, e, max_caracteres))
    grupos: list[tuple[int, int]] = []
    for s, e in unidades:
        if grupos and e - grupos[-1][0] <= max_caracteres:
            grupos[-1] = (grupos[-1][0], e)
        else:
            grupos.append((s, e))
    return grupos


def _offset_map(doc: DocumentoLeido, ini: int, fin: int) -> list[OffsetSpan]:
    spans: list[OffsetSpan] = []
    cursor = ini

    def emitir(a: int, b: int, pagina: int | None) -> None:
        orig = doc.posiciones_originales
        spans.append(OffsetSpan(chunk_start=a - ini, chunk_end=b - ini, page=pagina,
                                source_start=a if orig else None, source_end=b if orig else None))

    for t in doc.tramos:
        a, b = max(ini, t.inicio), min(fin, t.fin)
        if a >= b:
            continue
        if a > cursor:
            emitir(cursor, a, None)
        emitir(a, b, t.pagina)
        cursor = b
    if cursor < fin:
        emitir(cursor, fin, None)
    return spans


def fragmentar(doc: DocumentoLeido, *, vault_id: str, vault_path: str, source_hash: str,
               document_revision: int, run_id: str, job_id: str, config_snapshot_id: str,
               language: str = "und", privacy: PrivacyClass = PrivacyClass.privado,
               max_caracteres: int = 4000, title: str | None = None,
               created_at: datetime | None = None) -> list[SourceChunk]:
    """Produce los `SourceChunk` de un documento. Validados por el propio DTO al construirse."""
    doc_id = id_documento(vault_id, vault_path)
    grupos = tramos_de_fragmento(doc.texto, max_caracteres)
    momento = created_at or datetime.now(timezone.utc)
    out: list[SourceChunk] = []
    for seq, (ini, fin) in enumerate(grupos):
        mapa = _offset_map(doc, ini, fin)
        paginas = sorted({s.page for s in mapa if s.page is not None}) or None
        out.append(SourceChunk(
            schema_version=CONTRACT_VERSION, vault_id=vault_id, document_id=doc_id,
            source_hash=source_hash, document_revision=document_revision,
            source_ref=SourceRef(vault_path=vault_path, mime_type=doc.mime_type, pages=paginas, title=title),
            privacy=privacy,
            chunk_id=derive_id("chk", vault_id, doc_id, source_hash, CHUNKING_VERSION, str(seq)),
            sequence=seq, chunk_count=len(grupos), chunking_version=CHUNKING_VERSION,
            text=doc.texto[ini:fin], language=language, char_start=ini, char_end=fin,
            offset_map=mapa, source_kind=doc.source_kind, run_id=run_id, job_id=job_id,
            config_snapshot_id=config_snapshot_id, created_at=momento,
        ))
    return out
