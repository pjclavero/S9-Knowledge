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

Ronda 3 (OCR): un fragmento NO mezcla texto nativo y texto OCR (se corta en el
cambio de modalidad). Un fragmento OCR declara `source_kind=ocr`, `ocr`
(motor, versión, idiomas y confianza media ponderada por caracteres) y una
`VisualRegion` (`origin=ocr`) por línea leída, con su página, su caja y el texto
exacto del fragmento; el `offset_map` enlaza cada línea con su `region_id`.
"""
from __future__ import annotations

from datetime import datetime, timezone

from s9k_contrato.comun import AmbitoRef, NivelAmbito, NivelVisibilidad, PrivacyClass
from s9k_contrato.fuente import BBox, OcrInfo, OffsetSpan, RegionOrigin, SourceChunk, SourceKind, SourceRef, VisualRegion
from s9k_contrato.ids import ambito_raiz, derive_id, sesion_id
from s9k_contrato.version import CONTRACT_VERSION

from .documentos import DocumentoLeido, split_bounded, split_paragraphs

CHUNKING_VERSION = "b-parrafos-v1"
#: Documentos con texto OCR: mismos párrafos, cortados además en el cambio de modalidad.
CHUNKING_VERSION_OCR = "b-parrafos-ocr-v1"


def id_documento(vault_id: str, vault_path: str) -> str:
    """Estable para el mismo documento a lo largo de sus versiones (no depende del hash)."""
    return derive_id("doc", vault_id, vault_path)


def tramos_de_fragmento(texto: str, max_caracteres: int, cortes: frozenset[int] = frozenset()) -> list[tuple[int, int]]:
    """Agrupa párrafos consecutivos hasta `max_caracteres`; trocea los que no caben.

    Un grupo nunca cruza una posición de `cortes` (cambio de modalidad nativo/OCR).
    """
    unidades: list[tuple[int, int]] = []
    for s, e in split_paragraphs(texto):
        if e - s <= max_caracteres:
            unidades.append((s, e))
        else:
            unidades.extend(split_bounded(texto, s, e, max_caracteres))
    grupos: list[tuple[int, int]] = []
    for s, e in unidades:
        cruza = any(grupos[-1][1] <= c <= s for c in cortes) if grupos else False
        if grupos and e - grupos[-1][0] <= max_caracteres and not cruza:
            grupos[-1] = (grupos[-1][0], e)
        else:
            grupos.append((s, e))
    return grupos


def cortes_de_modalidad(doc: DocumentoLeido) -> frozenset[int]:
    """Inicios de tramo donde cambia la modalidad (nativo <-> OCR) o la calidad del OCR (texto de una página de
    confianza baja <-> texto fiable): un fragmento con texto dudoso no lleva texto fiable, y su `ocr.mean_confidence`
    es la de ese texto."""
    out = set()
    previo = None
    for t in doc.tramos:
        clave = (t.ocr, getattr(t, "dudoso", False))
        if previo is not None and clave != previo:
            out.add(t.inicio)
        previo = clave
    return frozenset(out)


#: Sufijo de la versión de fragmentación de un documento con páginas de confianza baja (sus cortes cambian). v2: también
#: se cortan las páginas que se quedan en «releer» y las que siguen por debajo de `RELEER_SI_MEDIA_MENOR` a cualquier
#: resolución (con el mismo sufijo, un mismo `chunk_id` podría llevar otro texto y una reanudación mezclaría cortes).
SUFIJO_CALIDAD = "+calidad-v2"


def _offset_map(doc: DocumentoLeido, ini: int, fin: int,
                regiones: dict[str, str] | None = None) -> list[OffsetSpan]:
    spans: list[OffsetSpan] = []
    cursor = ini

    def emitir(a: int, b: int, pagina: int | None, region: str | None = None) -> None:
        orig = doc.posiciones_originales
        spans.append(OffsetSpan(chunk_start=a - ini, chunk_end=b - ini, page=pagina,
                                region_id=(regiones or {}).get(region) if region else None,
                                source_start=a if orig else None, source_end=b if orig else None))

    for t in doc.tramos:
        a, b = max(ini, t.inicio), min(fin, t.fin)
        if a >= b:
            continue
        if a > cursor:
            emitir(cursor, a, None)
        emitir(a, b, t.pagina, t.region)
        cursor = b
    if cursor < fin:
        emitir(cursor, fin, None)
    return spans


def _bbox(caja) -> BBox | None:
    if caja is None:
        return None
    x, y = min(max(caja.x, 0.0), 1.0), min(max(caja.y, 0.0), 1.0)
    w, h = min(caja.w, 1.0 - x), min(caja.h, 1.0 - y)
    if w <= 0 or h <= 0:
        return None
    return BBox(x=x, y=y, w=w, h=h)


def _parte_ocr(doc: DocumentoLeido, ini: int, fin: int, vault_id: str, doc_id: str, source_hash: str):
    """Regiones OCR del fragmento, mapa clave->region_id, OcrInfo y si el fragmento es OCR."""
    tramos = [t for t in doc.tramos if t.ocr and t.inicio < fin and t.fin > ini]
    if not tramos:
        return [], {}, None, False
    regiones: list[VisualRegion] = []
    ids: dict[str, str] = {}
    peso = suma = 0.0
    modelo = f"{(doc.ocr or {}).get('motor', 'ocr')} {(doc.ocr or {}).get('version', '')}".strip()
    for t in tramos:
        if t.region is None:
            continue
        a, b = max(ini, t.inicio), min(fin, t.fin)
        texto = doc.texto[a:b]
        if not texto.strip():
            continue
        rid = derive_id("reg", vault_id, doc_id, source_hash, t.region)
        ids[t.region] = rid
        regiones.append(VisualRegion(region_id=rid, page=t.pagina, bbox=_bbox(t.caja), extracted_text=texto,
                                     origin=RegionOrigin.ocr, model=modelo))
        if t.confianza is not None:
            peso += b - a
            suma += t.confianza * (b - a)
    info = OcrInfo(engine=(doc.ocr or {}).get("motor", "desconocido"), engine_version=(doc.ocr or {}).get("version"),
                   languages=list((doc.ocr or {}).get("idiomas") or ["und"]),
                   mean_confidence=round(suma / peso, 4) if peso else None)
    return regiones, ids, info, True


def _chunk_id(vault_id: str, doc_id: str, source_hash: str, version: str, seq: int, revision: int) -> str:
    """Id del fragmento. La revisión del documento forma parte de él (A→B→A: el A de la revisión 3 no es el de
    la 1, y el escritor no debe tomarlo por ya publicado). La revisión 1 conserva el id de siempre (sin la
    componente), para no cambiar los fragmentos ya medidos y publicados; desde la 2 se añade `r<n>`."""
    partes = [vault_id, doc_id, source_hash, version, str(seq)]
    if int(revision) > 1:
        partes.append(f"r{int(revision)}")
    return derive_id("chk", *partes)


def fragmentar(doc: DocumentoLeido, *, vault_id: str, vault_path: str, source_hash: str,
               document_revision: int, run_id: str, job_id: str, config_snapshot_id: str,
               language: str = "und", privacy: PrivacyClass = PrivacyClass.privado,
               max_caracteres: int = 4000, title: str | None = None,
               created_at: datetime | None = None, ambito: AmbitoRef | None = None,
               visibilidad_documental: NivelVisibilidad | None = None,
               session_order: int | None = None, document_id: str | None = None) -> list[SourceChunk]:
    """Produce los `SourceChunk` de un documento. Validados por el propio DTO al construirse.

    1.2.0: el ámbito se declara SIEMPRE (la raíz de la bóveda si no se indica otro); la clasificación
    documental la decide quien encarga el trabajo (None = pendiente_clasificacion, cuarentena). La
    sesión de origen solo existe en campaña o partida y su id es el determinista del contrato.
    `document_id`: el del inventario de bóvedas (estable al renombrar); sin él, se deriva de la ruta.
    """
    ambito = ambito or AmbitoRef(ambito_id=ambito_raiz(vault_id), nivel=NivelAmbito.boveda)
    ses = sesion_id(vault_id, ambito.ambito_id, session_order) if session_order is not None else None
    doc_id = document_id or id_documento(vault_id, vault_path)
    if not doc_id.startswith(f"doc:{vault_id}:"):
        raise ValueError("el document_id no es de esta bóveda")
    grupos = tramos_de_fragmento(doc.texto, max_caracteres, cortes_de_modalidad(doc))
    version = CHUNKING_VERSION_OCR if any(t.ocr for t in doc.tramos) else CHUNKING_VERSION
    if doc.extractor:   # procedencia: el texto lo ordenó el extractor por cajas (ronda 4)
        version = f"{version}+{doc.extractor}"
    for v in getattr(doc, "versiones_texto", None) or ():   # el texto cambió (formularios): otra versión, otro id
        version += f"+{v}"
    if any(getattr(t, "dudoso", False) for t in doc.tramos):
        version += SUFIJO_CALIDAD
    momento = created_at or datetime.now(timezone.utc)
    out: list[SourceChunk] = []
    for seq, (ini, fin) in enumerate(grupos):
        regiones, ids_reg, info_ocr, es_ocr = _parte_ocr(doc, ini, fin, vault_id, doc_id, source_hash)
        mapa = _offset_map(doc, ini, fin, ids_reg)
        paginas = sorted({s.page for s in mapa if s.page is not None}) or None
        out.append(SourceChunk(
            schema_version=CONTRACT_VERSION, vault_id=vault_id, document_id=doc_id,
            source_hash=source_hash, document_revision=document_revision,
            source_ref=SourceRef(vault_path=vault_path, mime_type=doc.mime_type, pages=paginas, title=title),
            privacy=privacy,
            chunk_id=_chunk_id(vault_id, doc_id, source_hash, version, seq, document_revision),
            sequence=seq, chunk_count=len(grupos), chunking_version=version,
            text=doc.texto[ini:fin], language=language, char_start=ini, char_end=fin,
            offset_map=mapa, source_kind=SourceKind.ocr if es_ocr else doc.source_kind, ocr=info_ocr,
            visual_regions=regiones, run_id=run_id, job_id=job_id,
            config_snapshot_id=config_snapshot_id, created_at=momento,
            ambito=ambito, session_id=ses, session_order=session_order,
            visibilidad_documental=visibilidad_documental,
        ))
    return out
