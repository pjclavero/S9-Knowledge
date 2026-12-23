"""Validación de integridad de un KnowledgeBatch (más allá del esquema).

Autoridad del contrato = DTO de `s9k_contrato` + `validar_lote`. Los JSON
Schema generados son solo estructurales: no expresan estas reglas.

`validar_lote` es la comprobación común: A la ejecuta antes de entregar y B
antes de publicar. Devuelve todas las violaciones; ninguna se silencia.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterable, Mapping

from pydantic import ValidationError

from .comun import NivelVisibilidad, TemporalValue, TipoElemento, combinar_restrictivo, comparar_restriccion
from .conocimiento import (
    BatchOutcome,
    ClaimStatus,
    DecidedBy,
    Decision,
    Entity,
    IdentityOp,
    KnowledgeBatch,
    RestriccionPropuesta,
    RevelacionPropuesta,
    SupportMethod,
    SupportVerdict,
    es_publicable,
)
from .errores import CodigoError as C
from .errores import ContratoInvalido, Violacion, violacion
from .fuente import RegionOrigin, SourceChunk
from .ids import propuesta_revelacion_id, vault_de
from .version import CONTRACT_MAJOR

#: Etiqueta visible con forma de código o identificador inglés («FOUNDED»,
#: «RELATED_TO», «worksAt»). Comprobación barata del defecto de la V3; el
#: idioma completo lo mide el evaluador (CA-01).
_ETIQUETA_CODIGO = re.compile(r"^[A-Z][A-Z0-9_]+$|^[a-z]+[A-Z]\w*$")
_PALABRAS_INGLES = frozenset({
    "of", "the", "and", "is", "has", "works", "founded", "member", "located", "related", "enemy",
    "friend", "leads", "serves", "owns", "belongs", "lives", "born", "died", "part", "in", "at",
    "to", "with", "for", "by", "from", "on", "into", "ally", "parent", "child", "spouse", "rules",
})


def _etiqueta_no_castellano(texto: str) -> bool:
    if _ETIQUETA_CODIGO.match(texto.strip()):
        return True
    palabras = re.findall(r"[a-záéíóúñü]+", texto.lower())
    return bool(palabras) and all(p in _PALABRAS_INGLES for p in palabras)


def comprobar_version(schema_version: str) -> list[Violacion]:
    if schema_version.split(".")[0] != CONTRACT_MAJOR:
        return [violacion(C.VERSION_INCOMPATIBLE, "schema_version", schema_version)]
    return []


#: Códigos 1.2.0 que un DTO declara en su mensaje y que la carga conserva (en vez de ESQUEMA_INVALIDO).
_CODIGOS_DE_DTO = (C.CLASIFICACION_INVALIDA, C.REVELACION_INDEBIDA)


def _codigo_de_error(msg: str) -> C:
    return next((c for c in _CODIGOS_DE_DTO if f"{c.value}:" in msg), C.ESQUEMA_INVALIDO)


def cargar_lote(datos: Any) -> KnowledgeBatch:
    """Valida versión y esquema; lanza ContratoInvalido con VERSION_INCOMPATIBLE, ESQUEMA_INVALIDO
    o, para las reglas 1.2.0 que viven en un DTO, CLASIFICACION_INVALIDA o REVELACION_INDEBIDA."""
    if isinstance(datos, dict) and isinstance(datos.get("schema_version"), str):
        v = comprobar_version(datos["schema_version"])
        if v:
            raise ContratoInvalido(v)
    try:
        return KnowledgeBatch.model_validate(datos)
    except ValidationError as e:
        raise ContratoInvalido([violacion(_codigo_de_error(err["msg"]), ".".join(map(str, err["loc"])) or "lote",
                                          err["msg"]) for err in e.errors()]) from e


def _tiempos(b: KnowledgeBatch) -> Iterable[tuple[str, TemporalValue]]:
    for i, c in enumerate(b.claims):
        if c.valid_time:
            yield f"claims[{i}].valid_time", c.valid_time
        if c.vigencia:
            yield f"claims[{i}].vigencia", c.vigencia
        if c.object_value and c.object_value.temporal:
            yield f"claims[{i}].object_value.temporal", c.object_value.temporal
        for j, q in enumerate(c.qualifiers):
            if q.value and q.value.temporal:
                yield f"claims[{i}].qualifiers[{j}].value.temporal", q.value.temporal
    for i, ev in enumerate(b.events):
        if ev.time:
            yield f"events[{i}].time", ev.time


def _ids_del_lote(b: KnowledgeBatch) -> list[tuple[str, str]]:
    pares: list[tuple[str, str]] = [("batch_id", b.batch_id), ("run_id", b.run_id), ("job_id", b.job_id)]
    pares += [(f"mentions[{i}]", m.mention_id) for i, m in enumerate(b.mentions)]
    pares += [(f"entities[{i}]", e.entity_id) for i, e in enumerate(b.entities)]
    pares += [(f"claims[{i}]", c.claim_id) for i, c in enumerate(b.claims)]
    pares += [(f"evidences[{i}]", e.evidence_id) for i, e in enumerate(b.evidences)]
    pares += [(f"identity_operations[{i}]", o.op_id) for i, o in enumerate(b.identity_operations)]
    pares += [(f"contradictions[{i}]", c.contradiction_id) for i, c in enumerate(b.contradictions)]
    pares += [(f"issues[{i}]", c.issue_id) for i, c in enumerate(b.issues)]
    pares += [(f"revelaciones_propuestas[{i}]", p.proposal_id) for i, p in enumerate(b.revelaciones_propuestas)]
    return pares


def _restricciones(b: KnowledgeBatch) -> Iterable[tuple[str, RestriccionPropuesta, list[str]]]:
    """(ruta, restricción propuesta, evidencias que sustentan el elemento)."""
    for i, e in enumerate(b.entities):
        if e.restriccion_propuesta:
            yield f"entities[{i}]", e.restriccion_propuesta, e.evidence_ids
        for j, a in enumerate(e.aliases):
            if a.restriccion_propuesta:
                yield f"entities[{i}].aliases[{j}]", a.restriccion_propuesta, a.evidence_ids
    for i, c in enumerate(b.claims):
        if c.restriccion_propuesta:
            yield f"claims[{i}]", c.restriccion_propuesta, c.evidence_ids
    for i, ev in enumerate(b.events):
        if ev.restriccion_propuesta:
            yield f"events[{i}]", ev.restriccion_propuesta, ev.evidence_ids
    for i, o in enumerate(b.identity_operations):
        if o.restriccion_propuesta:
            yield f"identity_operations[{i}]", o.restriccion_propuesta, o.evidence_ids


def _referencias(b: KnowledgeBatch) -> Iterable[tuple[str, str]]:
    """Todo id referenciado en el lote, para la comprobación de aislamiento."""
    for i, m in enumerate(b.mentions):
        for x in [m.chunk_id, m.entity_id, m.region_id, *m.candidate_entity_ids]:
            if x:
                yield f"mentions[{i}]", x
    if b.ambito is not None:
        for x in [b.ambito.ambito_id, *b.ambito.cadena]:
            yield "ambito", x
    for i, e in enumerate(b.entities):
        for x in e.mention_ids + e.evidence_ids + e.description_evidence_ids + [y for a in e.aliases for y in a.evidence_ids]:
            yield f"entities[{i}]", x
    for i, o in enumerate(b.identity_operations):
        for x in o.entity_ids + o.result_entity_ids + o.mention_ids + o.evidence_ids:
            yield f"identity_operations[{i}]", x
    for i, c in enumerate(b.claims):
        for x in [c.subject_id, c.object_entity_id, c.attribution.speaker_entity_id if c.attribution else None,
                  *c.evidence_ids, *c.contradicts, *[q.entity_id for q in c.qualifiers]]:
            if x:
                yield f"claims[{i}]", x
    for ruta, r, _ in _restricciones(b):
        for x in r.evidence_ids:
            yield f"{ruta}.restriccion_propuesta", x
    for i, p in enumerate(b.revelaciones_propuestas):
        for x in [*[e.id for e in p.elementos], p.destinatario.entity_id, p.destinatario.grupo_id, p.session_id,
                  *p.evidence_ids]:
            if x:
                yield f"revelaciones_propuestas[{i}]", x
    for i, ev in enumerate(b.events):
        for x in [ev.event_id, ev.place_entity_id, *ev.claim_ids, *ev.evidence_ids,
                  *[p.entity_id for p in ev.participants], *[p.claim_id for p in ev.participants]]:
            if x:
                yield f"events[{i}]", x
    for i, e in enumerate(b.evidences):
        for x in [e.chunk_id, e.document_id, e.region_id]:
            if x:
                yield f"evidences[{i}]", x
    for i, ct in enumerate(b.contradictions):
        for x in ct.claim_ids:
            yield f"contradictions[{i}]", x
    for i, s in enumerate(b.issues):
        for x in [s.chunk_id, s.document_id]:
            if x:
                yield f"issues[{i}]", x
    for ruta, t in _tiempos(b):
        for campo in ("relative_to_id", "period_entity_id", "session_id"):
            if getattr(t, campo):
                yield f"{ruta}.{campo}", getattr(t, campo)
    for lista in (b.chunk_ids_processed, b.chunk_ids_pending, b.chunk_ids_failed,
                  b.referenced_entity_ids, b.referenced_chunk_ids):
        for x in lista:
            yield "chunk_ids/referenced_*", x


def validar_lote(batch: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None = None) -> list[Violacion]:
    """Comprueba versión, aislamiento, referencias, anclaje, publicabilidad,
    extremos, etiquetas y coherencia de estados.

    Con `chunks` (chunk_id -> SourceChunk) comprueba además cada cita y cada
    mención contra el texto o la región del fragmento. Si se pasa `chunks`, un
    fragmento citado que falte en él es una violación, no se omite.
    """
    b = batch
    v: list[Violacion] = comprobar_version(b.schema_version)

    # 1. Aislamiento: todo id incrusta la bóveda del lote.
    for ruta, ident in list(_ids_del_lote(b)) + list(_referencias(b)):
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
    menciones = {m.mention_id: m for m in b.mentions}
    eventos = {ev.event_id for ev in b.events}
    procesados = set(b.chunk_ids_processed)
    fragmentos_mencion = procesados | set(b.chunk_ids_failed)
    fragmentos_evidencia = procesados | set(b.referenced_chunk_ids)  # nunca un fragmento fallido

    # 3. Referencias.
    def ref(ruta: str, ident: str | None, universo) -> None:
        if ident and ident not in universo:
            v.append(violacion(C.REFERENCIA_ROTA, ruta, ident))

    for i, m in enumerate(b.mentions):
        ref(f"mentions[{i}].chunk_id", m.chunk_id, fragmentos_mencion)
        ref(f"mentions[{i}].entity_id", m.entity_id, conocidas)
        for c in m.candidate_entity_ids:
            ref(f"mentions[{i}].candidate_entity_ids", c, conocidas)
    duenos: dict[str, list[str]] = {}
    for i, e in enumerate(b.entities):
        for mid in e.mention_ids:
            ref(f"entities[{i}].mention_ids", mid, menciones)
            duenos.setdefault(mid, []).append(e.entity_id)
            if mid in menciones and menciones[mid].entity_id != e.entity_id:
                v.append(violacion(C.RESOLUCION_INCOHERENTE, f"entities[{i}].mention_ids",
                                   f"{mid} no está resuelta a esta entidad"))
        for ev in e.evidence_ids + [x for a in e.aliases for x in a.evidence_ids]:
            ref(f"entities[{i}].evidence_ids", ev, evidencias)
        for ev in e.description_evidence_ids:
            ref(f"entities[{i}].description_evidence_ids", ev, set(e.evidence_ids))
    for mid, ents in duenos.items():
        if len(ents) > 1:
            v.append(violacion(C.RESOLUCION_INCOHERENTE, "entities.mention_ids", f"{mid} pertenece a varias entidades"))
    for i, o in enumerate(b.identity_operations):
        for x in o.entity_ids + o.result_entity_ids:
            ref(f"identity_operations[{i}].entity_ids", x, conocidas)
        for x in o.mention_ids:
            ref(f"identity_operations[{i}].mention_ids", x, menciones)
        for x in o.evidence_ids:
            ref(f"identity_operations[{i}].evidence_ids", x, evidencias)
    for i, c in enumerate(b.claims):
        ref(f"claims[{i}].subject_id", c.subject_id, conocidas)
        ref(f"claims[{i}].object_entity_id", c.object_entity_id, conocidas)
        if c.attribution:
            ref(f"claims[{i}].attribution.speaker_entity_id", c.attribution.speaker_entity_id, conocidas)
        for ev in c.evidence_ids:
            ref(f"claims[{i}].evidence_ids", ev, evidencias)
        for x in c.contradicts:
            ref(f"claims[{i}].contradicts", x, afirmaciones)
        for j, q in enumerate(c.qualifiers):
            ref(f"claims[{i}].qualifiers[{j}].entity_id", q.entity_id, conocidas)
    for ruta, r, _ in _restricciones(b):
        for x in r.evidence_ids:
            ref(f"{ruta}.restriccion_propuesta.evidence_ids", x, evidencias)
    for i, p in enumerate(b.revelaciones_propuestas):
        for x in p.evidence_ids:
            ref(f"revelaciones_propuestas[{i}].evidence_ids", x, evidencias)
        ref(f"revelaciones_propuestas[{i}].destinatario.entity_id", p.destinatario.entity_id, conocidas)
        for j, e in enumerate(p.elementos):
            if e.tipo in (TipoElemento.entidad, TipoElemento.nombre, TipoElemento.alias, TipoElemento.descripcion):
                ref(f"revelaciones_propuestas[{i}].elementos[{j}]", e.id, conocidas)
            elif e.tipo == TipoElemento.evidencia:
                ref(f"revelaciones_propuestas[{i}].elementos[{j}]", e.id, evidencias)
            elif e.tipo in _TIPOS_AFIRMACION:
                ref(f"revelaciones_propuestas[{i}].elementos[{j}]", e.id, afirmaciones)
            elif e.tipo == TipoElemento.evento:
                ref(f"revelaciones_propuestas[{i}].elementos[{j}]", e.id, eventos)
        esperado = proposal_id_de(b, p)
        if esperado is not None and p.proposal_id != esperado:
            v.append(violacion(C.REVELACION_INDEBIDA, f"revelaciones_propuestas[{i}].proposal_id",
                               "no se deriva de la sesión, la identidad lógica de los elementos y el destinatario"))
    for ruta, t in _tiempos(b):
        ref(f"{ruta}.relative_to_id", t.relative_to_id, set(afirmaciones) | eventos)
        ref(f"{ruta}.period_entity_id", t.period_entity_id, conocidas)
    for i, e in enumerate(b.evidences):
        ref(f"evidences[{i}].chunk_id", e.chunk_id, fragmentos_evidencia)
    for i, ev in enumerate(b.events):
        ent = entidades.get(ev.event_id)
        if ev.event_id not in conocidas:
            v.append(violacion(C.REFERENCIA_ROTA, f"events[{i}].event_id", ev.event_id))
        elif ent is not None and not ent.is_event:
            v.append(violacion(C.REFERENCIA_ROTA, f"events[{i}].event_id", "la entidad no está marcada is_event"))
        for p in ev.participants:
            ref(f"events[{i}].participants.entity_id", p.entity_id, conocidas)
            ref(f"events[{i}].participants.claim_id", p.claim_id, afirmaciones)
        ref(f"events[{i}].place_entity_id", ev.place_entity_id, conocidas)
        for x in ev.claim_ids:
            ref(f"events[{i}].claim_ids", x, afirmaciones)
        for x in ev.evidence_ids:
            ref(f"events[{i}].evidence_ids", x, evidencias)
    for i, ct in enumerate(b.contradictions):
        for x in ct.claim_ids:
            ref(f"contradictions[{i}].claim_ids", x, afirmaciones)

    # 4. Anclaje contra el fragmento (texto o región visual) y menciones.
    if chunks is not None:
        for i, e in enumerate(b.evidences):
            ch = chunks.get(e.chunk_id)
            if ch is None:
                v.append(violacion(C.ANCLAJE_INEXACTO, f"evidences[{i}]", "el fragmento citado no se ha proporcionado"))
                continue
            exacto = e.source_hash == ch.source_hash and e.document_id == ch.document_id
            if e.char_start is not None:
                ini, fin = e.char_start - ch.char_start, e.char_end - ch.char_start
                exacto = exacto and 0 <= ini and fin <= len(ch.text) and ch.text[ini:fin] == e.quote
            else:
                region = next((r for r in ch.visual_regions if r.region_id == e.region_id), None)
                if region is None:
                    exacto = False
                elif region.extracted_text and e.quote in region.extracted_text:
                    pass
                elif (region.origin == RegionOrigin.vision_model and region.description
                      and e.quote in region.description):
                    if e.bbox is None and region.bbox is None:
                        exacto = False  # lo descrito por visión debe ser localizable
                    _verificacion_independiente(b, e.evidence_id, region.model, v)
                else:
                    exacto = False
            if not exacto:
                v.append(violacion(C.ANCLAJE_INEXACTO, f"evidences[{i}]", e.evidence_id))
            if e.anchor_verified != exacto:
                v.append(violacion(C.ANCLAJE_INEXACTO, f"evidences[{i}].anchor_verified",
                                   "el valor declarado no coincide con la comprobación"))
        for i, m in enumerate(b.mentions):
            ch = chunks.get(m.chunk_id)
            if ch is None:
                v.append(violacion(C.ANCLAJE_INEXACTO, f"mentions[{i}]", "el fragmento no se ha proporcionado"))
            elif m.char_start is not None:
                ini, fin = m.char_start - ch.char_start, m.char_end - ch.char_start
                if not (0 <= ini and fin <= len(ch.text) and ch.text[ini:fin] == m.text):
                    v.append(violacion(C.ANCLAJE_INEXACTO, f"mentions[{i}]", m.mention_id))
            elif m.region_id not in {r.region_id for r in ch.visual_regions}:
                v.append(violacion(C.ANCLAJE_INEXACTO, f"mentions[{i}].region_id", m.mention_id))

    # 5. Publicabilidad: evidencia anclada y soporte comprobado.
    def publicable(ruta: str, d: Decision, evidence_ids: list[str]) -> None:
        if d.status != ClaimStatus.sustentado:
            if d.auto_accepted:
                v.append(violacion(C.ACEPTACION_INDEBIDA, ruta))
            return
        if not evidence_ids:
            v.append(violacion(C.EVIDENCIA_INSUFICIENTE, ruta))
        elif not all(x in evidencias and evidencias[x].anchor_verified for x in evidence_ids):
            v.append(violacion(C.EVIDENCIA_INSUFICIENTE, ruta, "alguna evidencia no está anclada"))
        if d.support.verdict != SupportVerdict.sustenta:
            v.append(violacion(C.SOPORTE_NO_COMPROBADO, ruta))
        if d.auto_accepted and d.decided_by != DecidedBy.motor:
            v.append(violacion(C.ACEPTACION_INDEBIDA, ruta, "auto_accepted solo lo marca el motor"))

    for i, c in enumerate(b.claims):
        publicable(f"claims[{i}]", c.decision, c.evidence_ids)
    for i, e in enumerate(b.entities):
        publicable(f"entities[{i}]", e.decision, e.evidence_ids)
        if e.decision.status == ClaimStatus.sustentado:
            for a in e.aliases:
                publicable(f"entities[{i}].aliases[{a.text!r}]", e.decision, a.evidence_ids)
    for i, ev in enumerate(b.events):
        publicable(f"events[{i}]", ev.decision, ev.evidence_ids)
    for i, o in enumerate(b.identity_operations):
        if o.decision.decided_by == DecidedBy.motor:
            publicable(f"identity_operations[{i}]", o.decision, o.evidence_ids)
    # 1.2.0: el motor identifica y propone revelaciones; nunca las concede.
    for i, p in enumerate(b.revelaciones_propuestas):
        if p.decision.auto_accepted or p.decision.decided_by == DecidedBy.humano:
            v.append(violacion(C.REVELACION_INDEBIDA, f"revelaciones_propuestas[{i}].decision",
                               "una propuesta del motor no está aceptada ni decidida por una persona"))

    # 6. Integridad de extremos: un hecho publicable solo apunta a entidades publicables o ya publicadas.
    def extremo_ok(eid: str | None) -> bool:
        if eid is None or eid in b.referenced_entity_ids:
            return True
        e = entidades.get(eid)
        return e is not None and es_publicable(e.decision)

    for i, c in enumerate(b.claims):
        if es_publicable(c.decision):
            for x in (c.subject_id, c.object_entity_id):
                if not extremo_ok(x):
                    v.append(violacion(C.EXTREMO_NO_PUBLICABLE, f"claims[{i}]", x))
    for i, ev in enumerate(b.events):
        if es_publicable(ev.decision):
            for x in [ev.event_id, ev.place_entity_id, *[p.entity_id for p in ev.participants]]:
                if not extremo_ok(x):
                    v.append(violacion(C.EXTREMO_NO_PUBLICABLE, f"events[{i}]", x))

    # 7. Etiquetas visibles en castellano.
    def etiqueta(ruta: str, texto: str) -> None:
        if _etiqueta_no_castellano(texto):
            v.append(violacion(C.ETIQUETA_NO_CASTELLANO, ruta, repr(texto)))

    for i, e in enumerate(b.entities):
        etiqueta(f"entities[{i}].entity_type.label_es", e.entity_type.label_es)
    for i, m in enumerate(b.mentions):
        if m.suggested_type:
            etiqueta(f"mentions[{i}].suggested_type.label_es", m.suggested_type.label_es)
    for i, c in enumerate(b.claims):
        etiqueta(f"claims[{i}].predicate.label_es", c.predicate.label_es)
    for i, ev in enumerate(b.events):
        for p in ev.participants:
            etiqueta(f"events[{i}].participants.role.label_es", p.role.label_es)

    # 8. Estado del lote honesto.
    pend, fall = set(b.chunk_ids_pending), set(b.chunk_ids_failed)
    if procesados & pend or procesados & fall or pend & fall:
        v.append(violacion(C.ESTADO_INCOHERENTE, "chunk_ids", "un fragmento no puede estar en dos estados"))
    hay_hechos = any(es_publicable(c.decision) for c in b.claims)
    m = b.metrics
    if b.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos):
        if pend or fall:
            v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "hay fragmentos pendientes o fallidos"))
        if m.chunks_received == 0:
            v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "un lote sin fragmentos no está completo"))
    if b.outcome == BatchOutcome.completo_sin_hechos and hay_hechos:
        v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "declara no tener hechos y los tiene"))
    if b.outcome == BatchOutcome.parcial and not (pend or fall):
        v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "parcial sin pendientes ni fallidos"))
    if b.outcome == BatchOutcome.fallido and not fall:
        v.append(violacion(C.ESTADO_INCOHERENTE, "outcome", "fallido sin fragmentos fallidos"))
    if (m.chunks_processed, m.chunks_pending, m.chunks_failed) != (len(procesados), len(pend), len(fall)):
        v.append(violacion(C.ESTADO_INCOHERENTE, "metrics", "los contadores no coinciden con las listas de fragmentos"))
    if m.chunks_received != m.chunks_processed + m.chunks_pending + m.chunks_failed:
        v.append(violacion(C.ESTADO_INCOHERENTE, "metrics", "fragmentos recibidos sin contabilizar"))

    # 9-12. Reglas 1.2.0: temporalidad, ámbito, visibilidad propuesta y equivalencias.
    if es_1_2(b):
        _temporalidad(b, chunks, v)
    _equivalencias(b, chunks, evidencias, entidades, v)
    if chunks is not None:
        _ambito(b, chunks, v)
        _visibilidad_propuesta(b, chunks, evidencias, v)
    return v


# ----------------------------------------------------------------- 1.2.0
_ISO = re.compile(r"^-?\d{4}(-\d{2}(-\d{2})?)?$")
_TIPOS_AFIRMACION = (TipoElemento.afirmacion, TipoElemento.atributo, TipoElemento.relacion)
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", ("septiembre", "setiembre"),
          "octubre", "noviembre", "diciembre")


def es_1_2(b: KnowledgeBatch) -> bool:
    """Las exigencias nuevas de 1.2.0 solo se aplican a un lote 1.2.0 o posterior: un lote 1.1.0
    que era válido sigue siéndolo. Las comprobaciones de aislamiento (ámbito y nivel de lo que se
    le da al motor) se aplican siempre: protegen de una entrada mezclada, no exigen campos nuevos."""
    try:
        return tuple(int(x) for x in b.schema_version.split(".")[:3]) >= (1, 2, 0)
    except ValueError:
        return True


def proposal_id_de(b: KnowledgeBatch, p: RevelacionPropuesta) -> str | None:
    """`proposal_id` que corresponde a una propuesta del lote (§5.3.1): sesión + identidad lógica de los
    elementos (clave lógica v2 de una afirmación con el ámbito del lote; tipo, id y subclave en los demás) +
    destinatario normalizado. None si alguna afirmación citada no está en el lote."""
    from .publicacion import clave_logica_afirmacion   # publicacion importa conocimiento: import diferido

    afirmaciones = {c.claim_id: c for c in b.claims}
    ambito_id = b.ambito.ambito_id if b.ambito is not None else None
    identidades = []
    for e in p.elementos:
        if e.tipo in _TIPOS_AFIRMACION:
            if e.id not in afirmaciones:
                return None
            identidades.append(clave_logica_afirmacion(afirmaciones[e.id], ambito_id))
        else:
            # el tipo y la subclave distinguen dos alias, o un nombre y su entidad
            identidades.append(":".join([e.tipo.value, e.id, *([e.subclave] if e.subclave else [])]))
    return propuesta_revelacion_id(b.vault_id, p.session_id, identidades, p.destinatario.clave())


def _nivel_de(ch: SourceChunk) -> NivelVisibilidad:
    """Clasificación de un fragmento; sin declarar = pendiente_clasificacion (§5.2)."""
    n = getattr(ch, "visibilidad_documental", None)   # SourceChunk (fuente.py, B, 1.2.0)
    return NivelVisibilidad.pendiente_clasificacion if n is None else NivelVisibilidad(n)


def _nivel_region(ch: SourceChunk, region_id: str | None) -> NivelVisibilidad:
    """Nivel de lo citado en una región: el más restrictivo entre el fragmento y la región (§5.2)."""
    r = next((r for r in ch.visual_regions if r.region_id == region_id), None) if region_id else None
    rv = getattr(r, "visibilidad", None) if r is not None else None
    return _nivel_de(ch) if rv is None else combinar_restrictivo(_nivel_de(ch), rv)


def _nivel_contexto(ch: SourceChunk) -> NivelVisibilidad:
    """Nivel de un fragmento usado como contexto: el más restrictivo entre él y todas sus regiones
    (el contexto puede incluir lo leído en cualquiera de ellas)."""
    return combinar_restrictivo(_nivel_de(ch), *[getattr(r, "visibilidad", None) or _nivel_de(ch)
                                                 for r in ch.visual_regions])


def _ambito_de(ch: SourceChunk) -> str | None:
    a = getattr(ch, "ambito", None)
    return a.ambito_id if a is not None else None


def _temporalidad(b: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None, v: list[Violacion]) -> None:
    """§3.1: expresión original obligatoria y ninguna fecha que sea la de ingesta sin estar en el texto."""
    ingesta = {b.created_at.date().isoformat()}
    if chunks is not None:
        ingesta |= {c.created_at.date().isoformat() for cid, c in chunks.items()
                    if cid in set(b.chunk_ids_processed) | set(b.chunk_ids_pending) | set(b.chunk_ids_failed)
                    and getattr(c, "created_at", None) is not None}
    for ruta, t in _tiempos(b):
        if t.precision.value != "desconocida" and not t.original_text:
            v.append(violacion(C.TIEMPO_SIN_EXPRESION_ORIGINAL, ruta))
        for campo in ("start", "end"):
            valor = (getattr(t, campo) or "").strip()
            if not _ISO.match(valor):
                continue
            n = len(valor.lstrip("-"))          # granularidad del valor: año, año-mes o fecha
            if any(f.startswith("-") is valor.startswith("-") and f[:n] == valor.lstrip("-")[:n] for f in ingesta) \
                    and not _fecha_en_expresion(valor, t.original_text or ""):
                v.append(violacion(C.TIEMPO_DE_INGESTA, f"{ruta}.{campo}", valor))


def _fecha_en_expresion(valor: str, texto: str) -> bool:
    """Cada componente de la fecha (año, mes, día) figura en la expresión original como número
    completo; el mes, también por su nombre. Un número suelto que coincide no basta."""
    numeros = {int(x) for x in re.findall(r"\d+", texto)}
    t = texto.casefold()
    for k, g in enumerate(valor.lstrip("-").split("-")):
        n = int(g)
        if n in numeros:
            continue
        if k == 1 and 1 <= n <= 12:
            nombres = _MESES[n - 1]
            if any(re.search(rf"\b{m}\b", t) for m in ((nombres,) if isinstance(nombres, str) else nombres)):
                continue
        return False
    return True


def _ambito(b: KnowledgeBatch, chunks: Mapping[str, SourceChunk], v: list[Violacion]) -> None:
    """§5.2-§5.3: un lote = un ámbito con la MISMA cadena que sus fragmentos; el contexto previo
    (fragmentos referenciados y `prior_context` de cada fragmento) solo de esa cadena y nunca más
    restrictivo que el lote."""
    amb = b.ambito
    propio = amb.ambito_id if amb is not None else None
    cadena = {propio, *(amb.cadena if amb is not None else [])}
    lote = [chunks[c] for c in [*b.chunk_ids_processed, *b.chunk_ids_pending, *b.chunk_ids_failed] if c in chunks]
    for ch in lote:
        suyo = getattr(ch, "ambito", None)
        if _ambito_de(ch) != propio:
            v.append(violacion(C.AISLAMIENTO_AMBITO, f"chunks[{ch.chunk_id}]", f"{_ambito_de(ch)} != {propio}"))
        elif suyo is not None and (list(suyo.cadena) != list(amb.cadena) or suyo.nivel != amb.nivel):
            v.append(violacion(C.AISLAMIENTO_AMBITO, "ambito.cadena",
                               f"la cadena del lote no es la de su fragmento {ch.chunk_id}"))
    niveles = [_nivel_de(ch) for ch in lote]
    contextos: list[tuple[str, str, bool]] = [(f"referenced_chunk_ids[{cid}]", cid, False)
                                             for cid in b.referenced_chunk_ids]
    for ch in lote:
        pc = ch.prior_context
        if pc is None:
            continue
        ruta = f"chunks[{ch.chunk_id}].prior_context"
        contextos += [(ruta, cid, True) for cid in pc.previous_chunk_ids]
        if es_1_2(b) and pc.text and not pc.previous_chunk_ids:
            v.append(violacion(C.AISLAMIENTO_AMBITO, ruta, "texto previo sin fragmentos de procedencia comprobables"))
    for ruta, cid, de_contexto in contextos:
        ch = chunks.get(cid)
        if ch is None:
            # Un fragmento citado que falta ya lo señala el anclaje; el contexto previo no se cita, así
            # que sin su fragmento no se puede comprobar ni su ámbito ni su nivel.
            if de_contexto and es_1_2(b):
                v.append(violacion(C.AISLAMIENTO_AMBITO, ruta, f"{cid} no se ha proporcionado"))
            continue
        if _ambito_de(ch) not in cadena:
            v.append(violacion(C.AISLAMIENTO_AMBITO, ruta, f"{cid}: {_ambito_de(ch)}"))
        previo = _nivel_contexto(ch)
        if any(comparar_restriccion(previo, n) not in ("menor", "igual") for n in niveles):
            v.append(violacion(C.VISIBILIDAD_AMPLIADA, ruta,
                               f"contexto {cid} {previo.value} más restrictivo o incomparable con el lote"))


def _niveles_de(ids: list[str], evidencias: Mapping, chunks: Mapping[str, SourceChunk]) -> list[NivelVisibilidad]:
    return [_nivel_region(chunks[evidencias[x].chunk_id], evidencias[x].region_id) for x in ids
            if x in evidencias and evidencias[x].chunk_id in chunks]


def fusion_revela_equivalencia(apoyo: Iterable[NivelVisibilidad], niveles_entidad: Iterable[NivelVisibilidad]) -> bool:
    """True si fusionar revelaría la identidad a alguien: alguna audiencia que ve la entidad (cualquiera
    de sus niveles; el más permisivo es el que cuenta) no ve ninguna evidencia que sustente la fusión.

    La usa `validar_lote` con los niveles de las evidencias de cada entidad, y el escritor con el nivel
    publicado de una entidad ya publicada (`niveles_entidad=[nivel_publicado]`), que el lote no conoce
    (`EQUIVALENCIA_NO_COMPROBABLE`).
    """
    apoyo, propios = list(apoyo), list(niveles_entidad)
    if not apoyo or not propios:
        raise ValueError("hacen falta los niveles del apoyo y los de la entidad")
    return any(not any(comparar_restriccion(a, p) in ("menor", "igual") for a in apoyo) for p in propios)


def _visibilidad_propuesta(b: KnowledgeBatch, chunks: Mapping[str, SourceChunk], evidencias: Mapping,
                           v: list[Violacion]) -> None:
    """§5.5: una restricción propuesta solo restringe. Basta con que restrinja alguna de las fuentes
    que sustentan el elemento (su audiencia queda dentro de la de esa fuente); menos restrictiva que
    todas, o incomparable, es VISIBILIDAD_AMPLIADA."""
    for ruta, r, evs in _restricciones(b):
        fuentes = _niveles_de(evs or r.evidence_ids, evidencias, chunks)
        if fuentes and not any(comparar_restriccion(r.nivel, f) in ("igual", "mayor") for f in fuentes):
            v.append(violacion(C.VISIBILIDAD_AMPLIADA, f"{ruta}.restriccion_propuesta",
                               f"{r.nivel.value} frente a {sorted({f.value for f in fuentes})}"))


def _equivalencias(b: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None, evidencias: Mapping,
                   entidades: Mapping[str, Entity], v: list[Violacion]) -> None:
    """§5.3: una equivalencia no coexiste con la fusión del mismo par, y una fusión cuyo apoyo no ve
    alguna audiencia de una entidad fusionada (comparando con su evidencia MÁS PERMISIVA, aunque la
    cita de la fusión figure también entre las de la entidad) se propone como equivalencia: fusionar
    revelaría la identidad oculta a quien ve esa entidad. Una entidad sin nivel conocido en el lote
    (solo referenciada) es EQUIVALENCIA_NO_COMPROBABLE: la comprueba el escritor."""
    pares_eq = {frozenset(o.entity_ids) for o in b.identity_operations if o.op == IdentityOp.equivalencia}
    for i, o in enumerate(b.identity_operations):
        if o.op != IdentityOp.fusionar:
            continue
        ids = set(o.entity_ids)
        if any(p <= ids for p in pares_eq):
            v.append(violacion(C.EQUIVALENCIA_EXPUESTA, f"identity_operations[{i}]",
                               "fusión y equivalencia del mismo par en el lote"))
        if chunks is None or o.decision.decided_by != DecidedBy.motor:
            continue
        apoyo = _niveles_de(o.evidence_ids, evidencias, chunks)
        if not apoyo:
            continue                            # sin el fragmento del apoyo lo señala el anclaje
        for eid in o.entity_ids:
            e = entidades.get(eid)
            propios = _niveles_de(e.evidence_ids, evidencias, chunks) if e is not None else []
            if not propios:
                if es_1_2(b):
                    v.append(violacion(C.EQUIVALENCIA_NO_COMPROBABLE, f"identity_operations[{i}]", eid))
            elif fusion_revela_equivalencia(apoyo, propios):
                v.append(violacion(C.EQUIVALENCIA_EXPUESTA, f"identity_operations[{i}]",
                                   f"el apoyo de la fusión es más restrictivo que alguna evidencia de {eid}"))


def _verificacion_independiente(b: KnowledgeBatch, evidence_id: str, modelo_vision: str | None,
                                v: list[Violacion]) -> None:
    """Un hecho apoyado en una descripción de visión lo verifica un método distinto del modelo que la generó."""
    for i, c in enumerate(b.claims):
        if evidence_id in c.evidence_ids and c.decision.status == ClaimStatus.sustentado:
            s = c.decision.support
            if s.method == SupportMethod.no_comprobado or (s.method == SupportMethod.modelo and s.model == modelo_vision):
                v.append(violacion(C.SOPORTE_NO_COMPROBADO, f"claims[{i}]",
                                   "la descripción de visión no puede verificarla el mismo modelo"))


def entidades_publicables(batch: KnowledgeBatch) -> list[Entity]:
    """Entidades que B publica como entidad (regla única `es_publicable`)."""
    return [e for e in batch.entities if es_publicable(e.decision)]
