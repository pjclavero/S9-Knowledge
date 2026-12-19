"""Validación de integridad de un KnowledgeBatch (más allá del esquema).

`validar_lote` es la comprobación común: A la ejecuta antes de entregar y B
antes de publicar. Devuelve todas las violaciones; ninguna se silencia.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Iterable, Mapping

from .conocimiento import BatchOutcome, ClaimStatus, Entity, KnowledgeBatch, SupportVerdict
from .errores import CodigoError as C
from .errores import Violacion, violacion
from .fuente import SourceChunk
from .ids import vault_de

#: Una etiqueta visible con forma de código inglés (p. ej. «FOUNDED», «RELATED_TO»)
#: no está en castellano. Comprobación barata del defecto de la V3; el idioma
#: completo lo mide el evaluador (CA-01).
_ETIQUETA_CODIGO = re.compile(r"^[A-Z][A-Z0-9_]+$")
_PALABRAS_INGLES = frozenset({
    "of", "the", "and", "is", "has", "works", "founded", "member", "located", "related", "enemy",
    "friend", "leads", "serves", "owns", "belongs", "lives", "born", "died", "located_in", "part",
})


def _etiqueta_no_castellano(texto: str) -> bool:
    if _ETIQUETA_CODIGO.match(texto):
        return True
    palabras = re.findall(r"[a-záéíóúñü]+", texto.lower())
    return bool(palabras) and all(p in _PALABRAS_INGLES for p in palabras)


def _ids_del_lote(b: KnowledgeBatch) -> list[tuple[str, str]]:
    pares: list[tuple[str, str]] = [("batch_id", b.batch_id), ("run_id", b.run_id), ("job_id", b.job_id)]
    pares += [(f"mentions[{i}]", m.mention_id) for i, m in enumerate(b.mentions)]
    pares += [(f"entities[{i}]", e.entity_id) for i, e in enumerate(b.entities)]
    pares += [(f"claims[{i}]", c.claim_id) for i, c in enumerate(b.claims)]
    pares += [(f"evidences[{i}]", e.evidence_id) for i, e in enumerate(b.evidences)]
    pares += [(f"identity_operations[{i}]", o.op_id) for i, o in enumerate(b.identity_operations)]
    pares += [(f"contradictions[{i}]", c.contradiction_id) for i, c in enumerate(b.contradictions)]
    pares += [(f"issues[{i}]", c.issue_id) for i, c in enumerate(b.issues)]
    return pares


def _todas_las_referencias(b: KnowledgeBatch) -> Iterable[tuple[str, str]]:
    for i, m in enumerate(b.mentions):
        yield f"mentions[{i}].chunk_id", m.chunk_id
        if m.entity_id:
            yield f"mentions[{i}].entity_id", m.entity_id
        for c in m.candidate_entity_ids:
            yield f"mentions[{i}].candidate_entity_ids", c
    for i, c in enumerate(b.claims):
        yield f"claims[{i}].subject_id", c.subject_id
        if c.object_entity_id:
            yield f"claims[{i}].object_entity_id", c.object_entity_id
    for i, e in enumerate(b.evidences):
        yield f"evidences[{i}].chunk_id", e.chunk_id
        yield f"evidences[{i}].document_id", e.document_id
    for lista in (b.chunk_ids_processed, b.chunk_ids_pending, b.chunk_ids_failed, b.referenced_entity_ids):
        for x in lista:
            yield "chunk_ids/referenced_entity_ids", x


def validar_lote(batch: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None = None) -> list[Violacion]:
    """Comprueba aislamiento, referencias, evidencia, estados, etiquetas y coherencia.

    Con `chunks` (chunk_id -> SourceChunk) comprueba además que cada cita está
    exactamente en el texto del fragmento (anclaje).
    """
    v: list[Violacion] = []
    b = batch

    # 1. Aislamiento: todo id incrusta la bóveda del lote.
    for ruta, ident in list(_ids_del_lote(b)) + list(_todas_las_referencias(b)):
        if vault_de(ident) != b.vault_id:
            v.append(violacion(C.AISLAMIENTO_BOVEDA, ruta, ident))

    # 2. Ids únicos.
    for ident, n in Counter(i for _, i in _ids_del_lote(b)).items():
        if n > 1:
            v.append(violacion(C.ID_DUPLICADO, "lote", ident))

    entidades = {e.entity_id: e for e in b.entities}
    conocidas = set(entidades) | set(b.referenced_entity_ids)
    evidencias = {e.evidence_id: e for e in b.evidences}
    afirmaciones = {c.claim_id: c for c in b.claims}
    menciones = {m.mention_id for m in b.mentions}
    fragmentos = set(b.chunk_ids_processed) | set(b.chunk_ids_failed)

    # 3. Referencias.
    def ref(ruta: str, ident: str | None, universo: set[str]) -> None:
        if ident and ident not in universo:
            v.append(violacion(C.REFERENCIA_ROTA, ruta, ident))

    for i, m in enumerate(b.mentions):
        ref(f"mentions[{i}].chunk_id", m.chunk_id, fragmentos)
        ref(f"mentions[{i}].entity_id", m.entity_id, conocidas)
        for c in m.candidate_entity_ids:
            ref(f"mentions[{i}].candidate_entity_ids", c, conocidas)
    for i, e in enumerate(b.entities):
        for m in e.mention_ids:
            ref(f"entities[{i}].mention_ids", m, menciones)
        for ev in e.evidence_ids + [x for a in e.aliases for x in a.evidence_ids]:
            ref(f"entities[{i}].evidence_ids", ev, set(evidencias))
    for i, c in enumerate(b.claims):
        ref(f"claims[{i}].subject_id", c.subject_id, conocidas)
        ref(f"claims[{i}].object_entity_id", c.object_entity_id, conocidas)
        for ev in c.evidence_ids:
            ref(f"claims[{i}].evidence_ids", ev, set(evidencias))
        for x in c.contradicts:
            ref(f"claims[{i}].contradicts", x, set(afirmaciones))
    for i, e in enumerate(b.evidences):
        ref(f"evidences[{i}].chunk_id", e.chunk_id, fragmentos)
    for i, ev in enumerate(b.events):
        ent = entidades.get(ev.event_id)
        if ev.event_id not in conocidas:
            v.append(violacion(C.REFERENCIA_ROTA, f"events[{i}].event_id", ev.event_id))
        elif ent is not None and not ent.is_event:
            v.append(violacion(C.REFERENCIA_ROTA, f"events[{i}].event_id", "la entidad no está marcada is_event"))
        for p in ev.participants:
            ref(f"events[{i}].participants.entity_id", p.entity_id, conocidas)
            ref(f"events[{i}].participants.claim_id", p.claim_id, set(afirmaciones))
        ref(f"events[{i}].place_entity_id", ev.place_entity_id, conocidas)
        for x in ev.claim_ids:
            ref(f"events[{i}].claim_ids", x, set(afirmaciones))
    for i, ct in enumerate(b.contradictions):
        for x in ct.claim_ids:
            ref(f"contradictions[{i}].claim_ids", x, set(afirmaciones))
    for i, op in enumerate(b.identity_operations):
        for x in op.entity_ids + op.result_entity_ids:
            ref(f"identity_operations[{i}].entity_ids", x, conocidas)

    # 4. Anclaje de evidencias (con los fragmentos a mano).
    for i, e in enumerate(b.evidences):
        exacto: bool | None = None
        if chunks is not None and e.chunk_id in chunks:
            ch = chunks[e.chunk_id]
            ini, fin = e.char_start - ch.char_start, e.char_end - ch.char_start
            exacto = 0 <= ini and fin <= len(ch.text) and ch.text[ini:fin] == e.quote and e.source_hash == ch.source_hash
            if not exacto:
                v.append(violacion(C.ANCLAJE_INEXACTO, f"evidences[{i}]", e.evidence_id))
        if exacto is not None and e.anchor_verified != exacto:
            v.append(violacion(C.ANCLAJE_INEXACTO, f"evidences[{i}].anchor_verified", "el valor declarado no coincide con la comprobación"))

    # 5. Hechos publicables: evidencia anclada y soporte comprobado.
    def publicable(ruta: str, decision, evidence_ids: list[str]) -> None:
        if decision.status != ClaimStatus.sustentado:
            if decision.auto_accepted:
                v.append(violacion(C.ACEPTACION_INDEBIDA, ruta))
            return
        if not evidence_ids:
            v.append(violacion(C.EVIDENCIA_INSUFICIENTE, ruta))
        elif not all(evidencias.get(x) is not None and evidencias[x].anchor_verified for x in evidence_ids):
            v.append(violacion(C.EVIDENCIA_INSUFICIENTE, ruta, "alguna evidencia no está anclada"))
        if decision.support.verdict != SupportVerdict.sustenta:
            v.append(violacion(C.SOPORTE_NO_COMPROBADO, ruta))
        if decision.auto_accepted and decision.decided_by.value != "motor":
            v.append(violacion(C.ACEPTACION_INDEBIDA, ruta, "auto_accepted solo lo marca el motor"))

    for i, c in enumerate(b.claims):
        publicable(f"claims[{i}]", c.decision, c.evidence_ids)
    for i, e in enumerate(b.entities):
        publicable(f"entities[{i}]", e.decision, e.evidence_ids)
    for i, ev in enumerate(b.events):
        publicable(f"events[{i}]", ev.decision, ev.evidence_ids)

    # 6. Etiquetas visibles en castellano.
    def etiqueta(ruta: str, texto: str) -> None:
        if _etiqueta_no_castellano(texto):
            v.append(violacion(C.ETIQUETA_NO_CASTELLANO, ruta, repr(texto)))

    for i, e in enumerate(b.entities):
        etiqueta(f"entities[{i}].entity_type.label_es", e.entity_type.label_es)
    for i, c in enumerate(b.claims):
        etiqueta(f"claims[{i}].predicate.label_es", c.predicate.label_es)
    for i, ev in enumerate(b.events):
        for p in ev.participants:
            etiqueta(f"events[{i}].participants.role.label_es", p.role.label_es)

    # 7. Estado del lote honesto.
    procesados = set(b.chunk_ids_processed)
    if procesados & set(b.chunk_ids_pending) or procesados & set(b.chunk_ids_failed):
        v.append(violacion(C.ESTADO_INCOHERENTE, "chunk_ids", "un fragmento no puede estar en dos estados"))
    hay_hechos = any(c.decision.status == ClaimStatus.sustentado for c in b.claims)
    if b.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos):
        if b.chunk_ids_pending or b.chunk_ids_failed:
            v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "hay fragmentos pendientes o fallidos"))
    if b.outcome == BatchOutcome.completo_sin_hechos and hay_hechos:
        v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "declara no tener hechos y los tiene"))
    if b.outcome == BatchOutcome.parcial and not (b.chunk_ids_pending or b.chunk_ids_failed):
        v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "parcial sin pendientes ni fallidos"))
    m = b.metrics
    if (m.chunks_processed, m.chunks_pending, m.chunks_failed) != (len(b.chunk_ids_processed), len(b.chunk_ids_pending), len(b.chunk_ids_failed)):
        v.append(violacion(C.ESTADO_INCOHERENTE, "metrics", "los contadores no coinciden con las listas de fragmentos"))
    if m.chunks_received != m.chunks_processed + m.chunks_pending + m.chunks_failed:
        v.append(violacion(C.ESTADO_INCOHERENTE, "metrics", "fragmentos recibidos sin contabilizar"))
    return v


def entidades_publicables(batch: KnowledgeBatch) -> list[Entity]:
    """Entidades sustentadas: lo único que B publica como entidad."""
    return [e for e in batch.entities if e.decision.status == ClaimStatus.sustentado]
