"""Export immutable pipeline results for the decoupled V3 review viewer.

Direction is deliberately one way::

    PipelineResult -> immutable review package -> proposals/ -> viewer

The viewer never imports the engine and this module never imports the viewer.
Policy: REVIEW is always exported. ABSTAIN and REJECT_INVALID are exported to
the same package (and remain filterable) so that no engine outcome disappears
silently. ACCEPT is not a human-review claim: it never enters `items`. When
the package is tied to a run, it travels apart in `accepted_items` so that the
automatic acceptance policy (`knowledge_v3.aceptacion`) can apply it through
the canonical seal/APPLY route.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .contracts.base import canonical_json, sha256_hash
from .review_decisions import resolved_proposal_ids
from .review_plan import PLAN_CONTEXT_KEY, plan_context_from_run


EXPORTED_DECISIONS = frozenset({"REVIEW", "ABSTAIN", "REJECT_INVALID"})


def _dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    for method in ("to_contract_dict", "to_dict"):
        fn = getattr(value, method, None)
        if fn:
            return fn()
    return dict(vars(value))


def _relation_label_of(claim: Mapping[str, Any], predicate: Any) -> Optional[str]:
    """Etiqueta propia de una relacion GENERICA, o `None`."""
    from .generic_ontology import GENERIC_RELATION  # noqa: PLC0415

    if predicate != GENERIC_RELATION:
        return None
    meta = claim.get("metadata") if isinstance(claim, Mapping) else None
    valor = (meta or {}).get("relation_label") if isinstance(meta, Mapping) else None
    valor = " ".join(str(valor or "").split())[:64]
    return valor or None


#: Campos de la vigencia resuelta por el motor que viajan con la propuesta.
_TEMPORAL_FIELDS = ("valid_from", "valid_to", "event_time", "state", "calendar_id")


def _temporal_of(decision_value: Any) -> Optional[dict[str, Any]]:
    """Vigencia que el motor RESOLVIO para la decision, o `None` si no hay.

    Se lee del objeto `ClaimDecision` (su `temporal`), que la forma de
    contrato `to_contract_dict` no transporta. Solo valores presentes: nada se
    rellena con un valor plausible.
    """
    temporal = getattr(decision_value, "temporal", None)
    if temporal is None and isinstance(decision_value, Mapping):
        temporal = decision_value.get("temporal")
    if temporal is None:
        return None
    out: dict[str, Any] = {}
    for campo in _TEMPORAL_FIELDS:
        valor = (
            temporal.get(campo) if isinstance(temporal, Mapping) else getattr(temporal, campo, None)
        )
        if isinstance(valor, str) and valor and valor != "UNKNOWN":
            out[campo] = valor
    return out or None


def _semantic_hash(document: dict[str, Any]) -> str:
    body = {k: v for k, v in document.items() if k not in {"proposal_id", "proposal_hash"}}
    result = sha256_hash(body)
    return result["value"] if isinstance(result, dict) else str(result)


def _stable_proposal_id(document: dict[str, Any], claim_id: Any) -> str:
    identity = {
        "workspace": document["workspace"],
        "source_id": document["source_id"],
        "episode_id": document["episode_id"],
        "claim_id": str(claim_id or "not_available"),
    }
    digest = sha256_hash(identity)
    value = digest["value"] if isinstance(digest, dict) else str(digest)
    return f"review:{value}"


def _lookup(items: list[Any], key: str, value: Any) -> dict[str, Any]:
    for item in items:
        raw = _dict(item)
        if raw.get(key) == value:
            return raw
    return {}


class _Index:
    """`_lookup` sin recorrer la lista en cada consulta. MISMA respuesta.

    `_lookup` devuelve el PRIMER elemento cuyo `key` casa, y convierte cada
    elemento a dict en cada consulta. Con una nota de dos parrafos da igual;
    con un manual en PDF (decenas de miles de fragmentos y cientos de
    propuestas) era una exportacion cuadratica que llamaba a `to_dict()`
    millones de veces. Aqui cada elemento se convierte UNA vez y se indexa por
    su primera aparicion, que es exactamente lo que `_lookup` devolvia.
    """

    def __init__(self, items: list[Any], key: str) -> None:
        self._raws = [_dict(item) for item in items]
        self._key = key
        self._first: dict[Any, dict[str, Any]] = {}
        for raw in self._raws:
            try:
                self._first.setdefault(raw.get(key), raw)
            except TypeError:  # valor no indexable: solo `_lookup` lo encuentra
                continue

    def get(self, value: Any) -> dict[str, Any]:
        try:
            return self._first.get(value, {})
        except TypeError:
            return _lookup(self._raws, self._key, value)


def _resolutions_by_mention(resolutions: list[Any]) -> dict[Any, dict[str, Any]]:
    """`mention_id` -> la PRIMERA resolucion que la nombra (mismo orden que antes)."""
    first: dict[Any, dict[str, Any]] = {}
    for resolution_value in resolutions:
        resolution = _dict(resolution_value)
        for mention_id in resolution.get("mention_ids") or []:
            try:
                first.setdefault(mention_id, resolution)
            except TypeError:
                continue
    return first


def _mention_and_resolution(
    mention_ids: Any,
    mentions: "list[Any] | _Index",
    resolutions: "list[Any] | dict[Any, dict[str, Any]]",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve the first claim mention using the real plural contracts.

    Admite las listas de siempre o los indices de `review_documents` (`_Index`
    y `_resolutions_by_mention`); con los dos da la misma respuesta.
    """
    mention_id = next(iter(mention_ids or []), None)
    if isinstance(mentions, _Index):
        mention = mentions.get(mention_id)
    else:
        mention = _lookup(mentions, "mention_id", mention_id)
    if isinstance(resolutions, dict):
        if mention_id is None:
            return mention, {}
        try:
            return mention, resolutions.get(mention_id, {})
        except TypeError:
            return mention, {}
    for resolution_value in resolutions:
        resolution = _dict(resolution_value)
        if mention_id is not None and mention_id in (resolution.get("mention_ids") or []):
            return mention, resolution
    return mention, {}


def _evidence_block(
    episode: dict[str, Any],
    fragment: dict[str, Any],
    episode_text: str,
    start: int,
    end: int,
) -> dict[str, Any]:
    """La cita que ve el revisor, y su PAGINA cuando la fuente la tiene (P2).

    En un libro de cuatrocientas paginas la cita sin pagina obliga a buscarla
    a mano. La pagina sale del fragmento citado (o, si no la trae, de su
    episodio), que es donde la puso el adaptador PDF.

    Solo se anade cuando EXISTE: una fuente sin paginas (Markdown, TXT) no gana
    una clave `page: null`, y su propuesta --y su `proposal_hash`-- quedan
    byte a byte como antes.
    """
    block: dict[str, Any] = {
        "start": start,
        "end": end,
        "literal_text": episode_text[start:end],
    }
    page = fragment.get("page")
    if page is None:
        page = episode.get("page")
    if isinstance(page, int) and not isinstance(page, bool):
        block["page"] = page
    # F-2. LA REGION, cuando el fragmento la tiene (OCR de una imagen o de una
    # pagina escaneada): caja normalizada [0,1] sobre la imagen o la pagina,
    # tal como la midio el proveedor. Mismo criterio que la pagina: solo si
    # EXISTE, asi que una fuente de texto queda byte a byte como antes. El
    # RECORTE de la region no va en el paquete: lo escribe la ingesta aparte
    # (`knowledge_v3.recortes`), nombrado por el fragmento, y el visor lo sirve
    # con la misma autorizacion que esta propuesta.
    region = _region_de(fragment.get("bbox"))
    if region is not None:
        block["bbox"] = region
        fragment_id = fragment.get("fragment_id")
        if isinstance(fragment_id, str) and fragment_id:
            block["fragment_id"] = fragment_id
        media_type = fragment.get("media_type")
        if isinstance(media_type, str) and media_type:
            block["media_type"] = media_type
        # El MARCO: ancho y alto en pixeles de la imagen o la pagina leida,
        # para pintar la caja con la proporcion real (no sobre un cuadrado).
        marco = marco_de(fragment.get("metadata"))
        if marco is not None:
            block["frame"] = marco
    return block


def marco_de(metadata: Any) -> Optional[dict[str, int]]:
    """`{width, height}` en pixeles desde `frame_width`/`frame_height`; si no, `None`."""
    if not isinstance(metadata, dict):
        return None
    ancho, alto = metadata.get("frame_width"), metadata.get("frame_height")
    for valor in (ancho, alto):
        if isinstance(valor, bool) or not isinstance(valor, int) or valor <= 0:
            return None
    return {"width": ancho, "height": alto}


#: Las cuatro medidas de una caja de evidencia (`_common-v3#/$defs/bbox`).
CAMPOS_BBOX = ("x", "y", "width", "height")


def _region_de(bbox: Any) -> Optional[dict[str, float]]:
    """`{x, y, width, height}` en [0,1] si `bbox` es una caja valida; si no, `None`."""
    if not isinstance(bbox, dict):
        return None
    region: dict[str, float] = {}
    for campo in CAMPOS_BBOX:
        valor = bbox.get(campo)
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            return None
        if not 0.0 <= float(valor) <= 1.0:
            return None
        region[campo] = float(valor)
    return region


def _resolved_entity_id(resolution: dict[str, Any]) -> Any:
    return (
        resolution.get("selected_entity_id")
        or resolution.get("assigned_entity_id")
        or "not_available"
    )


def run_plan_material(result: Any) -> tuple[Any, dict[str, Any]]:
    """El plan de la corrida y sus decisiones de motor, INDEXADAS por claim.

    Es lo que `knowledge_v3.review_plan` necesita y una propuesta no contiene:
    el ancla de estado (`snapshot_id`), la procedencia de la fuente
    (`source_hash`, `source_asset_id`) y las versiones. Hasta este corte la
    corrida lo calculaba y lo TIRABA -- vive en `run.plan`/`run.review_plan`,
    que mueren con el proceso -- y por eso no existia ningun plan aprobado
    durable que aplicar.

    Se prefiere `review_plan` a `plan` porque es el de las reclamaciones que
    van a revision, que son justamente las que el operador puede aprobar; el
    de escritura sirve de respaldo cuando aquel no existe. Los dos comparten
    contexto: el `PlanContext` de la corrida es uno solo.

    Las decisiones se toman de `run.decisions` --TODAS-- y no de las del plan:
    el paquete tambien exporta `ABSTAIN` y `REJECT_INVALID`, y si esas se
    quedasen sin decision, aprobarlas mas tarde no produciria nada.
    """
    for run in getattr(result, "runs", ()):
        plan = getattr(run, "review_plan", None) or getattr(run, "plan", None)
        if plan is None:
            continue
        decisiones = {}
        for decision_value in getattr(run, "decisions", ()):
            bruto = _dict(decision_value)
            claim_id = bruto.get("claim_id")
            if claim_id:
                decisiones[str(claim_id)] = bruto
        return plan.to_dict(), decisiones
    return None, {}


#: Lo que el motor da por bueno. NO va a la cola de revision (`items`): viaja
#: aparte, en `accepted_items`, para que la politica de aceptacion automatica
#: (`knowledge_v3.aceptacion`, C1) pueda incorporarlo por la ruta canonica.
ACCEPTED_DECISIONS = frozenset({"ACCEPT"})

#: Clave del SOBRE donde viajan las propuestas que el motor acepto.
ACCEPTED_ITEMS_KEY = "accepted_items"


def review_documents(
    result: Any,
    *,
    workspace: str,
    decisions: "frozenset[str] | set[str]" = EXPORTED_DECISIONS,
) -> list[dict[str, Any]]:
    """Adapt a real PipelineResult without inventing absent data.

    `decisions` elige que veredictos del motor se adaptan. Por omision, los de
    revision (`EXPORTED_DECISIONS`), exactamente como siempre.
    """
    documents: list[dict[str, Any]] = []
    config = getattr(result, "config_declared", {}) or {}
    for run in getattr(result, "runs", ()):
        # INDICES, no listas: ver `_Index`. Misma respuesta que `_lookup`.
        episodes = _Index(list(getattr(run, "episodes", ())), "episode_id")
        claims = _Index(list(getattr(run, "claims", ())), "claim_id")
        mentions = _Index(list(getattr(run, "mentions", ())), "mention_id")
        resolutions = _resolutions_by_mention(list(getattr(run, "resolutions", ())))
        fragments = _Index(list(getattr(run, "fragments", ())), "fragment_id")
        shadow_by_claim_id = {
            _dict(record).get("claim_id"): _dict(record)
            for record in getattr(run, "shadow_decisions", ())
        }
        for decision_value in getattr(run, "decisions", ()):
            decision = _dict(decision_value)
            outcome = str(decision.get("decision") or "UNKNOWN")
            if outcome not in decisions:
                continue
            claim_id = decision.get("claim_id")
            claim = claims.get(claim_id)
            episode_id = decision.get("episode_id") or claim.get("episode_id") or "not_available"
            episode = episodes.get(episode_id)
            episode_text = episode.get("text") or episode.get("content") or ""
            fragment_id = next(iter(claim.get("evidence_fragment_ids") or []), None)
            fragment = fragments.get(fragment_id)
            start = fragment.get("start_offset", fragment.get("start", 0))
            end = fragment.get("end_offset", fragment.get("end", start))
            try:
                start, end = int(start), int(end)
            except (TypeError, ValueError):
                start = end = 0
            if not (0 <= start <= end <= len(episode_text)):
                start = end = 0
            subject_mention, subject_resolution = _mention_and_resolution(
                claim.get("subject_mentions"), mentions, resolutions
            )
            object_mention, object_resolution = _mention_and_resolution(
                claim.get("object_mentions"), mentions, resolutions
            )
            subject_entity = _resolved_entity_id(subject_resolution)
            object_entity = _resolved_entity_id(object_resolution)
            proposal = {
                "subject": (
                    subject_entity
                    if subject_entity != "not_available"
                    else subject_mention.get("surface") or "not_available"
                ),
                "predicate": decision.get("predicate") or claim.get("predicate") or "UNKNOWN",
                "object": (
                    object_entity
                    if object_entity != "not_available"
                    else object_mention.get("surface") or "not_available"
                ),
                "direction": decision.get("direction") or claim.get("direction") or "UNKNOWN",
                "negated": claim.get("negated", False),
                "negation_kind": claim.get("negation_kind") or "UNKNOWN",
                "scope": claim.get("scope") or "not_available",
                "epistemic_status": claim.get("epistemic_status") or "UNKNOWN",
                "temporal_status": claim.get("temporal_status") or "UNKNOWN",
            }
            # RELACION DESCUBIERTA: la etiqueta propia de un `RELATED_TO` viaja
            # con la propuesta (y de ahi a la arista del grafo como
            # `relation_label`). Solo se publica cuando existe: el resto de
            # propuestas conserva su forma y su hash de siempre.
            etiqueta = _relation_label_of(claim, proposal["predicate"])
            if etiqueta:
                proposal["relation_label"] = etiqueta
            # VIGENCIA que el motor resolvio (desde/hasta/cuando). Sin esto el
            # sellado escribia `valid_from=None` aunque el texto la fechase.
            temporal = _temporal_of(decision_value)
            if temporal:
                proposal["temporal"] = temporal
            trace = claim.get("provider_trace") or []
            shadow = shadow_by_claim_id.get(claim_id)
            document: dict[str, Any] = {
                "workspace": workspace,
                "source_id": getattr(run, "source_id", None) or "not_available",
                "episode_id": episode_id,
                "episode_text": episode_text,
                "evidence": _evidence_block(episode, fragment, episode_text, start, end),
                "proposal": proposal,
                "engine_decision": {
                    "decision": outcome,
                    "reason_codes": decision.get("reason_codes") or [],
                    "confidence": decision.get("confidence"),
                    "effective_decision": outcome,
                    "shadow_decision": shadow.get("shadow_decision") if shadow else None,
                    "ignored_findings": shadow.get("ignored_findings", []) if shadow else [],
                    "effective_findings": (
                        shadow.get("effective_findings", [])
                        if shadow else decision.get("reason_codes") or []
                    ),
                    "shadow_findings": shadow.get("shadow_findings", []) if shadow else [],
                    "would_emit_operations": (
                        bool(shadow.get("would_emit_operations")) if shadow else False
                    ),
                    "operation_kinds": shadow.get("operation_kinds", []) if shadow else [],
                    "provider": shadow.get("provider") if shadow else None,
                    "model": shadow.get("model") if shadow else None,
                },
                "resolution": {
                    "subject": subject_entity,
                    "object": object_entity,
                },
                "alternatives": {
                    "predicates": claim.get("predicate_alternatives") or [],
                    "directions": claim.get("direction_alternatives") or [],
                },
                "provenance": {
                    "extractors": sorted({str(x.get("step") or "not_available") for x in trace}),
                    "providers": sorted({str(x.get("provider") or "not_available") for x in trace}),
                    "models": sorted({str(x.get("model") or "not_available") for x in trace}),
                    "independent_families": sorted({
                        str(x.get("independent_family") or "not_available") for x in trace
                    }),
                },
                "ontology_version": config.get("ontology_version"),
                "engine_version": config.get("engine_version") or "knowledge-v3",
                "prompt_version": config.get("prompt_version"),
                "profile_version": config.get("profile_version") or config.get("profile_id"),
            }
            document["claim_id"] = claim_id
            document["proposal_id"] = _stable_proposal_id(document, claim_id)
            document["proposal_hash"] = _semantic_hash(document)
            documents.append(document)
    return sorted(documents, key=lambda x: (x["source_id"], x["episode_id"], x["proposal_id"]))


def run_entity_anchors(
    result: Any, documents: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """El ancla de estado de cada entidad que las propuestas resuelven.

    DE DONDE SALE, Y POR QUE NO ES UNA SEGUNDA AUTORIDAD: del MISMO
    `GraphSnapshot` del que `engine/planner.py` copia `expected_version` y
    `expected_hash` (`context.snapshot.entity(...)`), que es tambien de donde
    sale el `snapshot_id` que este sobre ya publicaba. No se lee el grafo, no
    se deduce nada y no se inventa ninguna version: se copia la foto sobre la
    que se decidio.

    Se acota a las entidades que las propuestas EXPORTADAS nombran. Publicar
    el snapshot entero engordaria el paquete con estado que nadie va a usar,
    y el almacen de propuestas ya crece sin cota.
    """
    interesan = _entidades_citadas(documents)
    anclas: dict[str, dict[str, Any]] = {}
    if not interesan:
        return anclas
    for run in getattr(result, "runs", ()):
        snapshot = getattr(run, "snapshot", None)
        if snapshot is None:
            continue
        for entity_id in sorted(interesan):
            if entity_id in anclas:
                continue
            nodo = None
            try:
                nodo = snapshot.entity(entity_id)
            except Exception:  # noqa: BLE001 - un snapshot raro no rompe el export
                nodo = None
            if nodo is None:
                continue
            anclas[entity_id] = {
                "version": getattr(nodo, "version", None),
                "state_hash": dict(getattr(nodo, "state_hash", None) or {}),
                "pending_creation": bool(getattr(nodo, "pending_creation", False)),
                # OBSERVADA o DECLARADA. Se publica el dato, no una conclusion:
                # quien sella decide con el, y el sobre deja constancia de cual
                # de las dos cosas era.
                "observed": bool(getattr(nodo, "observed", False)),
            }
    return anclas


def run_entity_altas(
    result: Any, documents: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Las ALTAS DE ENTIDAD que esta corrida deja pendientes de una persona.

    POR QUE ESTA RANURA FALTABA, Y POR QUE NO LA CUBRE `entity_anchors`
    -------------------------------------------------------------------
    `run_entity_anchors` publica el ancla de las entidades que el snapshot
    CONOCE. Una entidad que hay que dar de alta no esta en el snapshot por el
    camino de la UI: `entity_decisions.reconcile` --el unico sitio del
    producto que decide "esto es un alta"-- lo invoca SOLO `ingest_cli`, asi
    que por la cola de trabajos la pregunta no se hacia nunca y el sobre no
    llevaba nada con lo que contestarla. Consecuencia medida: `_proyeccion`
    omitia por `PROJECTION_NO_ANCHOR` y el plan sellado no traia ni un
    `CREATE_ENTITY`, de modo que el apply escribia afirmaciones sin ninguna
    `:Entity` y el enlace al resultado acababa en 404.

    AQUI NO SE DECIDE NADA NUEVO. Se llama a `entity_decisions.reconcile`, que
    ya es la definicion canonica, con los MISMOS insumos que le pasa el CLI:
    las filas de resolucion (`ingest_report.resolution_rows`), lo OBSERVADO en
    el snapshot de la corrida, las superficies de las menciones y el catalogo
    de identidades que el snapshot conoce. Lo que se publica es su resultado
    `CREATE_ENTITY_REQUIRED`, ni mas ni menos.

    Y NO APRUEBA NADA. Cada entrada sale `PENDIENTE`: este bloque es la
    PREGUNTA que el sobre transporta hasta la pantalla, no la respuesta. La
    respuesta la da una persona, en el almacen de revision, y es lo unico que
    enciende un `CREATE_ENTITY` al sellar.

    `entity_type` puede salir `None` --en un grafo nuevo el resolutor no tiene
    contra que inferirlo-- y se publica ASI, como ausencia. No se rellena con
    un tipo plausible: quien aprueba lo declara, igual que en `--tipo-alta`.

    TODAS LAS ALTAS DE LA CORRIDA, no solo las que nombran las propuestas
    exportadas. Antes se acotaba a esas, y una entidad que el texto ancla pero
    que no participa en ninguna relacion no llegaba nunca al grafo: con un
    modelo que propone 14 entidades y 1 relacion, se escribian 2. Las que no
    nombra ninguna propuesta llevan `sin_relacion: true`; cada alta lleva
    ademas su evidencia (`evidence_fragment_ids`, los fragmentos donde el
    texto la nombra) y su origen (`produced_by`, `providers`), que es lo que la
    politica de aceptacion lee para incorporarla sola (C8).
    """
    from .pipeline.ingest_report import resolution_rows  # noqa: PLC0415
    from .pipeline import entity_decisions  # noqa: PLC0415

    interesan = _entidades_citadas(documents)
    resoluciones = resolution_rows(getattr(result, "resolutions", ()) or ())
    if not resoluciones:
        return {}
    # LO QUE EL SNAPSHOT CONOCE, consultado entidad a entidad: el protocolo
    # `GraphSnapshot` no ofrece enumeracion, y no se le anade una aqui solo
    # para esto. Los ids que hacen falta son los que las resoluciones nombran.
    candidatos: set[str] = set(interesan)
    for fila in resoluciones:
        for campo in ("selected_entity_id", "assigned_entity_id"):
            valor = fila.get(campo)
            if isinstance(valor, str) and valor and valor != "not_available":
                candidatos.add(valor)
    observadas: set[str] = set()
    catalogo: dict[str, dict[str, Any]] = {}
    for run in getattr(result, "runs", ()):
        snapshot = getattr(run, "snapshot", None)
        if snapshot is None:
            continue
        for entity_id in sorted(candidatos):
            if entity_id in observadas:
                continue
            try:
                nodo = snapshot.entity(entity_id)
            except Exception:  # noqa: BLE001 - un snapshot raro no rompe el export
                nodo = None
            if nodo is None or getattr(nodo, "pending_creation", False):
                continue
            observadas.add(entity_id)
            catalogo[entity_id] = {
                "name": getattr(nodo, "canonical_name", None),
                "aliases": list(getattr(nodo, "aliases", ()) or ()),
            }
    nombres = {
        str(getattr(m, "mention_id", "") or ""): str(getattr(m, "surface", "") or "")
        for m in (getattr(result, "mentions", ()) or ())
        if getattr(m, "mention_id", None) and getattr(m, "surface", None)
    }
    metadatos = {
        str(getattr(m, "mention_id", "") or ""): getattr(m, "metadata", None)
        for m in (getattr(result, "mentions", ()) or ())
        if getattr(m, "mention_id", None)
    }
    menciones = {
        str(getattr(m, "mention_id", "") or ""): m
        for m in (getattr(result, "mentions", ()) or ())
        if getattr(m, "mention_id", None)
    }
    ledger = entity_decisions.reconcile(
        resolutions=resoluciones,
        graph_entity_ids=sorted(observadas),
        workspace="",
        source_path="",
        names_by_mention=nombres,
        catalog_by_entity=catalogo,
    )
    # LA ACCION DEL RESOLUTOR, tal cual. Distingue un alta ASENTADA
    # (`CREATE_NEW`: tipo conocido, confianza >= 0.90, sin rival; docs/v3/04
    # §3) de una provisional o de un enlace degradado. Es lo que la politica de
    # aceptacion automatica lee; aqui no se interpreta.
    accion_por_resolucion = {
        str(fila.get("resolution_id") or ""): fila.get("action")
        for fila in resoluciones
    }
    altas: dict[str, dict[str, Any]] = {}
    # LAS DE CREACION PRIMERO: si una mencion posterior del mismo id llega como
    # enlace degradado, describe la MISMA entidad que ya se da de alta aqui; el
    # alta se cuenta por su creacion, que es la que trae su respaldo.
    for decision in sorted(
        ledger.altas,
        key=lambda d: "ENLACE_SIN_RESPALDO_EN_GRAFO" in d.reason_codes,
    ):
        entity_id = decision.entity_id
        if not entity_id or entity_id in altas:
            continue
        altas[entity_id] = {
            "entity_id": entity_id,
            "entity_type": decision.entity_type,
            "name": decision.name,
            "aliases": list(decision.aliases),
            "reason_codes": list(decision.reason_codes),
            "mention_ids": list(decision.mention_ids),
            "confidence": decision.confidence,
            "resolution_action": accion_por_resolucion.get(
                str(decision.resolution_id or "")),
        }
        # SUBTIPO Y ATRIBUTOS de las menciones que resolvieron esta alta. Se
        # anaden solo si existen (la forma de siempre no cambia sin ellos) y
        # viajan hasta el `CREATE_ENTITY` como `entity_subtype`/`attributes`.
        subtipo, atributos = _subtype_and_attributes(
            [metadatos.get(m) for m in decision.mention_ids]
        )
        if subtipo:
            altas[entity_id]["entity_subtype"] = subtipo
        if atributos:
            altas[entity_id]["attributes"] = atributos
        altas[entity_id].update(_evidencia_y_origen(
            [menciones[m] for m in decision.mention_ids if m in menciones]))
        if entity_id not in interesan:
            altas[entity_id]["sin_relacion"] = True
    return altas


#: Fragmentos de evidencia que se publican por alta, como mucho.
MAX_FRAGMENTOS_POR_ALTA = 8


def _evidencia_y_origen(mentions: Sequence[Any]) -> dict[str, Any]:
    """Donde nombra el texto a la entidad y quien lo propuso. Sin texto libre.

    `evidence_fragment_ids`: los fragmentos de sus menciones (las menciones se
    anclan por construccion a un fragmento real). `produced_by`: los pasos que
    las extrajeron. `providers`: las clases de proveedor de sus trazas
    (`local`, `ollama`, `external`). Una clave sin valor se omite.
    """
    fragmentos: list[str] = []
    pasos: set[str] = set()
    proveedores: set[str] = set()
    for mencion in mentions:
        for fid in getattr(mencion, "evidence_fragment_ids", None) or ():
            if fid and str(fid) not in fragmentos:
                fragmentos.append(str(fid))
        paso = getattr(mencion, "produced_by_step", None)
        if paso:
            pasos.add(str(paso))
        for entrada in getattr(mencion, "provider_trace", None) or ():
            proveedor = entrada.get("provider") if isinstance(entrada, Mapping) else None
            if proveedor:
                proveedores.add(str(getattr(proveedor, "value", proveedor)))
    salida: dict[str, Any] = {}
    if fragmentos:
        salida["evidence_fragment_ids"] = sorted(fragmentos)[:MAX_FRAGMENTOS_POR_ALTA]
    if pasos:
        salida["produced_by"] = sorted(pasos)
    if proveedores:
        salida["providers"] = sorted(proveedores)
    return salida


def _subtype_and_attributes(
    metadatas: Sequence[Optional[Mapping[str, Any]]],
) -> tuple[Optional[str], list[str]]:
    """Subtipo y atributos literales: `entity_decisions.subtype_and_attributes`.

    Un solo criterio para las dos rutas que crean entidades (esta exportacion
    y la reconciliacion de `ingest_cli --apply`).
    """
    from .pipeline.entity_decisions import subtype_and_attributes  # noqa: PLC0415

    return subtype_and_attributes(metadatas)


def _entidades_citadas(documents: Sequence[Mapping[str, Any]]) -> set[str]:
    """Los `entity_id` que las propuestas exportadas nombran como extremos."""
    citadas: set[str] = set()
    for documento in documents:
        for bloque in (documento.get("resolution") or {}, documento.get("proposal") or {}):
            for campo in ("subject", "object"):
                valor = bloque.get(campo)
                if isinstance(valor, str) and valor and valor != "not_available":
                    citadas.add(valor)
    return citadas


def run_provenance_material(
    result: Any,
    documents: Sequence[Mapping[str, Any]],
    decisions_by_claim: Mapping[str, Mapping[str, Any]],
    extra_fragment_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Los DOCUMENTOS de procedencia que las propuestas exportadas citan.

    Es el material que `apply_v3` necesita para persistir procedencia y que el
    plan NO puede contener: el plan CITA `evidence_fragment_ids`; los
    documentos que esos ids nombran viven en la corrida. Por la ruta del CLI
    se los pasa `pipeline.write` desde el `SourceRun` vivo; por la ruta de la
    UI la corrida ya ha muerto cuando el operador aprueba, asi que el material
    tiene que viajar.

    ACOTADO A LO CITADO, no a la corrida entera: solo los fragmentos que las
    propuestas exportadas nombran, los episodios de esos fragmentos y la
    fuente. Un paquete que arrastrase toda la corrida crecerria sin relacion
    con lo que hay que revisar.

    `extra_fragment_ids`: los fragmentos que citan las ALTAS de la corrida
    (`run_entity_altas`): una entidad sin relacion se escribe con su evidencia.
    """
    citados: set[str] = {str(f) for f in extra_fragment_ids if f}
    for documento in documents:
        decision = decisions_by_claim.get(str(documento.get("claim_id") or "")) or {}
        for fid in decision.get("evidence_fragment_ids") or ():
            if fid:
                citados.add(str(fid))
    material: dict[str, Any] = {"source_asset": None, "episodes": [], "fragments": []}
    if not citados:
        return material
    episodios_vistos: set[str] = set()
    for run in getattr(result, "runs", ()):
        fragmentos = [
            _dict(f) for f in getattr(run, "fragments", ())
            if str(_dict(f).get("fragment_id") or "") in citados
        ]
        if not fragmentos:
            continue
        if material["source_asset"] is None and getattr(run, "asset", None) is not None:
            material["source_asset"] = _dict(run.asset)
        material["fragments"].extend(fragmentos)
        necesarios = {str(f.get("episode_id") or "") for f in fragmentos}
        for episodio in getattr(run, "episodes", ()):
            doc = _dict(episodio)
            eid = str(doc.get("episode_id") or "")
            if eid in necesarios and eid not in episodios_vistos:
                episodios_vistos.add(eid)
                material["episodes"].append(doc)
    material["fragments"].sort(key=lambda f: str(f.get("fragment_id") or ""))
    material["episodes"].sort(key=lambda e: str(e.get("episode_id") or ""))
    return material


@dataclass(frozen=True)
class ReviewPackageExport:
    """Lo que UNA corrida dejó de verdad en el almacen de revision.

    Se devuelve en vez de la ruta a secas porque el resumen de la ingesta
    tiene que poder decir CUANTAS propuestas revisables produjo esta corrida y
    a que corrida pertenecen. Derivarlo mas tarde volviendo a leer la carpeta
    seria una segunda derivacion del mismo hecho, y dos derivaciones de un
    hecho son dos verdades.
    """

    path: Path
    workspace: str
    proposal_ids: tuple[str, ...]
    job_id: "str | None" = None

    @property
    def count(self) -> int:
        return len(self.proposal_ids)

    def __fspath__(self) -> str:
        # Compatibilidad: este valor se usaba como `Path`. Sigue sirviendo
        # como ruta para `open()` y para `os.path`.
        return str(self.path)


def export_review_package(
    result: Any,
    output_dir: Path,
    *,
    workspace: str,
    decisions_db: "Path | None" = None,
    run: "dict[str, Any] | None" = None,
    known_from_session: "int | None" = None,
    visibility: "str | None" = None,
) -> ReviewPackageExport:
    """Atomically write one content-addressed immutable package; reruns dedup.

    CIERRE DEL LAZO: antes de publicar, se leen las decisiones humanas ACTIVAS
    de su unica autoridad (la tabla ``human_decisions`` del visor) y toda
    propuesta ya resuelta por una persona (``APPROVE``/``REJECT``) DEJA de
    presentarse como reclamacion pendiente. Queda anotada en ``resolved`` con
    la decision que la resolvio, para que la resolucion se vea y no se
    adivine. Un ``undo`` la devuelve a pendiente, porque la autoridad dice que
    ya no hay decision activa.

    No se lee ``decisions.jsonl``: es exportacion de auditoria, no autoridad.
    """
    documents = review_documents(result, workspace=workspace)
    plan_doc, decisions_by_claim = run_plan_material(result)
    resolved = resolved_proposal_ids(decisions_db, workspace=workspace)
    pending = [doc for doc in documents if doc["proposal_id"] not in resolved]
    consumed = [
        resolved[doc["proposal_id"]].to_dict()
        for doc in documents
        if doc["proposal_id"] in resolved
    ]
    documents = pending
    # LO QUE EL MOTOR ACEPTO (C1 de `knowledge_v3.aceptacion`). Hasta este corte
    # se omitia y, como la ruta de la UI solo aplica lo aprobado, ningun
    # `ACCEPT` llegaba al grafo por el producto. Viaja APARTE de `items`: la
    # cola de revision no lo ve y el recuento de «propuestas para revisar» no
    # cambia. Solo con `run` (corrida identificada, unica que se puede sellar);
    # sin `run`, o sin aceptadas, el cuerpo es byte a byte el de antes.
    accepted: list[dict[str, Any]] = []
    if run:
        for doc in review_documents(result, workspace=workspace,
                                    decisions=ACCEPTED_DECISIONS):
            if doc["proposal_id"] in resolved:
                consumed.append(resolved[doc["proposal_id"]].to_dict())
            else:
                accepted.append(doc)
    package_body: dict[str, Any] = {
        "workspace": workspace, "items": documents, "resolved": consumed,
    }
    if accepted:
        package_body[ACCEPTED_ITEMS_KEY] = accepted
    # ATRIBUCION A LA CORRIDA (Slice 2 · Corte 4).
    #
    # Va en el SOBRE, no dentro de cada documento. La diferencia importa: el
    # `proposal_hash` es el hash SEMANTICO de la propuesta, y meterle el
    # `job_id` convertiria cada reejecucion en una "version distinta" de la
    # misma reclamacion, que es mentira — la reclamacion no ha cambiado, la ha
    # vuelto a producir otra corrida.
    #
    # En el sobre, en cambio, el digest del paquete SI cambia, asi que la
    # corrida B escribe su propio fichero; y al cargarlo, el visor pliega las
    # dos copias en UNA propuesta cuya lista de corridas es [A, B]. El
    # operador ve una sola reclamacion y las dos corridas que la produjeron.
    #
    # `run=None` (CLI, arneses, cualquier llamador que no venga de la cola) no
    # anade la clave: el cuerpo es byte a byte el de antes y el paquete
    # conserva su digest historico.
    if run:
        package_body["run"] = {k: v for k, v in sorted(run.items()) if v is not None}
        # EL RESTO DEL ARTEFACTO, que hasta ahora se tiraba (Slice 2 · Apply).
        #
        # Va junto a `run` y bajo la MISMA condicion, y eso no es casualidad:
        # el bloque solo tiene sentido atado a una corrida identificada, que es
        # la unidad sobre la que el operador sella y aplica. Sin `run` (CLI,
        # arneses) el cuerpo del paquete sigue siendo byte a byte el de antes y
        # conserva su digest historico.
        # El contexto cubre TAMBIEN lo aceptado: sin su decision, sus anclas y
        # su procedencia, una aceptada no se podria sellar.
        con_contexto = documents + accepted
        altas_de_la_corrida = run_entity_altas(result, con_contexto)
        contexto = plan_context_from_run(
            plan_doc,
            decisions_by_claim,
            con_contexto,
            entity_anchors=run_entity_anchors(result, con_contexto),
            entity_altas=altas_de_la_corrida,
            provenance=run_provenance_material(
                result, con_contexto, decisions_by_claim,
                extra_fragment_ids=[
                    f for alta in altas_de_la_corrida.values()
                    for f in alta.get("evidence_fragment_ids") or ()]),
            known_from_session=known_from_session,
            visibility=visibility,
        )
        if contexto is not None:
            package_body[PLAN_CONTEXT_KEY] = contexto
    package_hash = sha256_hash(package_body)
    digest = package_hash["value"] if isinstance(package_hash, dict) else str(package_hash)
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"{workspace}--{digest}.json"
    exported = ReviewPackageExport(
        path=target,
        workspace=workspace,
        proposal_ids=tuple(doc["proposal_id"] for doc in documents),
        job_id=(run or {}).get("job_id"),
    )
    if target.exists():
        return exported
    # El PID en el nombre dice de QUIEN es el temporal: si a este proceso lo
    # paran a mitad (J-1), quien lo paro retira SOLO los suyos, nunca el de otro
    # exportador que escribe en la misma carpeta (`jobs.limites`).
    fd, temporary = tempfile.mkstemp(prefix=f".review-{os.getpid()}-", suffix=".tmp",
                                     dir=output_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(canonical_json(package_body) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return exported


__all__ = [
    "EXPORTED_DECISIONS", "ACCEPTED_DECISIONS", "ACCEPTED_ITEMS_KEY",
    "ReviewPackageExport", "export_review_package",
    "review_documents", "run_plan_material", "run_entity_altas",
]
