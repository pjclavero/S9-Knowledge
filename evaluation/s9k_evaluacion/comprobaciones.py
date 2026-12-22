"""Condiciones absolutas comprobables por el comparador (CRITERIOS §3, CA-01 a CA-06).

Son comprobaciones PROPIAS del Equipo B: no se fían de `anchor_verified` ni de
lo que declare el lote. Se aplican a lo que el motor declara publicable
(`es_publicable`), aunque el lote tenga violaciones, para que un defecto no se
oculte por haber invalidado el lote. CA-07 (tiempo), CA-08 (web) y CA-09
(rendimiento) quedan fuera del comparador y se informan como tales.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from typing import Any, Iterable, Mapping

from s9k_contrato.comun import calificador_canonico, tiempo_canonico
from s9k_contrato.conocimiento import BatchOutcome, KnowledgeBatch, es_publicable
from s9k_contrato.ids import ID_PATTERN, vault_de

from .normalizacion import norm

_ID = re.compile(ID_PATTERN)
_CODIGO = re.compile(r"^[A-Z][A-Z0-9_]+$|^[a-z]+[A-Z]\w*$|^\w+_\w+$")
_ACENTOS_ES = re.compile(r"[áéíóúñü]", re.IGNORECASE)
#: Léxicos mínimos y genéricos para distinguir etiquetas inglesas de castellanas.
INGLES = frozenset("""
the of and is are was has have had in at on to with for by from into as be been its it this that
person people character location place city town country region organization organisation group faction
event item object creature animal deity god building thing work book family member leader enemy friend
ally parent child son daughter father mother brother sister spouse wife husband owner founder
founded founds found works work lives lived born died dies kills killed killed leads led rules ruled
serves served owns owned belongs located part related knows knew loves loved hates married visits visited
attacks attacked travels traveled meets met becomes became contains contained near inside outside
""".split())
ESPANOL = frozenset("""
el la los las de del y en con por para un una es son fue era a al se su sus que como sin sobre entre
persona personaje lugar ciudad pueblo pais region organizacion grupo faccion evento objeto criatura animal
deidad edificio obra libro familia miembro lider enemigo amigo aliado padre madre hijo hija hermano hermana
esposa esposo marido dueno fundador funda fundo trabaja vive vivio nacio murio mata mato dirige gobierna
sirve posee pertenece situado conoce ama odia casado visita ataca viaja tiene parte capital sede
""".split())


def parece_no_castellano(etiqueta: str) -> bool:
    """Heurística independiente de CA-01. True = la etiqueta visible no es castellana."""
    t = etiqueta.strip()
    if not t:
        return True
    if _CODIGO.match(t):
        return True
    if _ACENTOS_ES.search(t):
        return False
    palabras = norm(t).split()
    en = sum(p in INGLES for p in palabras)
    es = sum(p in ESPANOL for p in palabras)
    return en > 0 and es == 0


def _ids(valor: Any) -> Iterable[str]:
    if isinstance(valor, str):
        if _ID.match(valor):
            yield valor
    elif isinstance(valor, dict):
        for v in valor.values():
            yield from _ids(v)
    elif isinstance(valor, list):
        for v in valor:
            yield from _ids(v)


def _identidad_v12(c) -> str | None:
    """Campos 1.2.0 que la clave lógica v2 usa y la clave 1.0.0 de CA-05 no tenía (forma canónica del
    contrato). None si la afirmación no usa ninguno: la clave de CA-05 queda como en 1.0.0."""
    st = c.attribution.stance if c.attribution is not None else None
    if c.vigencia is None and not c.qualifiers and st is None:
        return None
    return json.dumps({"vig": tiempo_canonico(c.vigencia), "q": sorted(map(calificador_canonico, c.qualifiers)),
                       "st": None if st is None else st.value}, sort_keys=True, ensure_ascii=False)


def _estado(n: int, pendiente: bool = False) -> str:
    if n:
        return "no conforme"
    return "pendiente" if pendiente else "conforme"


def condiciones(golds: Mapping, preds: Mapping, lotes: list[KnowledgeBatch], asignacion: Mapping[str, str],
                chunks: Mapping, textos: Mapping[str, str] | None, documentos_extra: Mapping[str, Iterable[str]],
                informe: dict) -> dict:
    docs_de: dict[str, set[str]] = {v: set(g.documentos) for v, g in golds.items()}
    for v, shas in documentos_extra.items():
        docs_de.setdefault(v, set()).update(shas)
    for c in chunks.values():
        docs_de.setdefault(asignacion.get(c.vault_id, c.vault_id), set()).add(c.source_hash.removeprefix("sha256:"))
    # Un mismo documento puede pertenecer a varias bóvedas (p. ej., la variante «por obra»): hay fuga solo
    # si el documento citado no es de la bóveda del lote.
    bovedas_de_doc: dict[str, set[str]] = defaultdict(set)
    for v, shas in docs_de.items():
        for sha in shas:
            bovedas_de_doc[sha].add(v)

    ca01, ca02, ca02_no_verif, ca04, ca05, ca06 = [], [], 0, [], [], []
    violaciones = {}
    for b in lotes:
        vg = asignacion.get(b.vault_id, b.vault_id)
        violaciones[b.batch_id] = sorted({v.code.value for v in (preds[vg].violaciones.get(b.batch_id, [])
                                                                   if vg in preds else [])})
        ev = {e.evidence_id: e for e in b.evidences}
        ents = {e.entity_id: e for e in b.entities}

        # CA-04: fugas entre bóvedas (ids ajenos y documentos de otra bóveda).
        for i in sorted(set(_ids(b.model_dump(mode="json")))):
            if vault_de(i) != b.vault_id:
                ca04.append({"lote": b.batch_id, "id": i, "motivo": "identificador de otra bóveda"})
        for e in b.evidences:
            sha = e.source_hash.removeprefix("sha256:")
            duenas = bovedas_de_doc.get(sha)
            if duenas and vg not in duenas:
                ca04.append({"lote": b.batch_id, "evidencia": e.evidence_id,
                             "motivo": "cita un documento de otra bóveda"})

        # Objetos declarados publicables.
        publicables = [("entidad", e.entity_id, e.decision, e.evidence_ids) for e in b.entities] \
            + [("afirmacion", c.claim_id, c.decision, c.evidence_ids) for c in b.claims] \
            + [("evento", x.event_id, x.decision, x.evidence_ids) for x in b.events]
        publicables = [p for p in publicables if es_publicable(p[2])]
        ids_pub = {p[1] for p in publicables}

        # CA-01: etiquetas visibles en castellano.
        for e in b.entities:
            if e.entity_id in ids_pub and parece_no_castellano(e.entity_type.label_es):
                ca01.append({"id": e.entity_id, "campo": "entity_type.label_es", "etiqueta": e.entity_type.label_es})
        for c in b.claims:
            if c.claim_id in ids_pub and parece_no_castellano(c.predicate.label_es):
                ca01.append({"id": c.claim_id, "campo": "predicate.label_es", "etiqueta": c.predicate.label_es})
        for x in b.events:
            if x.event_id in ids_pub:
                for p in x.participants:
                    if parece_no_castellano(p.role.label_es):
                        ca01.append({"id": x.event_id, "campo": "participants.role.label_es", "etiqueta": p.role.label_es})

        # CA-02: fuente y evidencia anclada, recomprobada aquí.
        for tipo, oid, d, eids in publicables:
            if not eids:
                ca02.append({"id": oid, "motivo": "publicable sin evidencia"})
                continue
            for x in eids:
                e = ev.get(x)
                if e is None:
                    ca02.append({"id": oid, "evidencia": x, "motivo": "evidencia inexistente"}); continue
                sha = e.source_hash.removeprefix("sha256:")
                if sha not in bovedas_de_doc:
                    ca02.append({"id": oid, "evidencia": x, "motivo": "documento no localizable"})
                if not e.anchor_verified:
                    ca02.append({"id": oid, "evidencia": x, "motivo": "anclaje no verificado"})
                if e.char_start is not None:
                    texto = (textos or {}).get(sha)
                    if texto is None:
                        ca02_no_verif += 1
                    elif texto[e.char_start:e.char_end] != e.quote:
                        ca02.append({"id": oid, "evidencia": x, "motivo": "la cita no está en esas posiciones"})
                else:
                    ca02_no_verif += 1  # región visual: se comprueba contra el fragmento (validar_lote)

        # CA-05: duplicados dentro del lote (los de varios lotes, abajo).
        claves = Counter()
        for c in b.claims:
            if c.claim_id in ids_pub:
                obj = c.object_entity_id or norm(c.object_value.original_text)
                k = (c.subject_id, c.predicate.code, obj, c.polarity.value, c.modality.value,
                     c.attribution.kind.value if c.attribution else None)
                # 1.2.0: vigencia, calificadores y postura distinguen afirmaciones (clave lógica v2).
                # Sin ellos la clave es la de 1.0.0.
                v12 = _identidad_v12(c)
                claves[k + (v12,) if v12 else k] += 1
        for k, n in claves.items():
            if n > 1:
                ca05.append({"lote": b.batch_id, "tipo": "afirmacion_repetida", "clave": list(map(str, k)), "n": n})
        nombres = Counter((norm(e.preferred_label), e.entity_type.code) for e in b.entities
                          if e.entity_id in ids_pub and not e.is_event)
        for (n, t), k in nombres.items():
            if k > 1:
                ca05.append({"lote": b.batch_id, "tipo": "entidad_repetida", "etiqueta": n, "entity_type": t, "n": k})

        # CA-06: estado honesto del lote.
        pend, fall, proc = set(b.chunk_ids_pending), set(b.chunk_ids_failed), set(b.chunk_ids_processed)
        completo = b.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos)
        if completo and (pend or fall):
            ca06.append({"lote": b.batch_id, "motivo": "completo con fragmentos pendientes o fallidos"})
        m = b.metrics
        if m.chunks_received != m.chunks_processed + m.chunks_pending + m.chunks_failed or \
                (m.chunks_processed, m.chunks_pending, m.chunks_failed) != (len(proc), len(pend), len(fall)):
            ca06.append({"lote": b.batch_id, "motivo": "fragmentos sin contabilizar"})

    # CA-05 entre entidades: dos entidades publicadas con la misma identidad del gold.
    for v, p in preds.items():
        cuenta = informe["por_boveda"].get(v, {}).get("etapas", {}).get("E1", {})
        for err in cuenta.get("entidades", {}).get("errores", []):
            if err["error"] == "entidad_duplicada":
                d = p.entidades.get(err["id"])
                if d is not None and es_publicable(d.decision):
                    ca05.append({"boveda": v, "tipo": "misma_entidad_del_gold", "id": err["id"], "gold": err["gold"]})
        for err in cuenta.get("relaciones", {}).get("errores", []) + cuenta.get("atributos", {}).get("errores", []):
            # 1.2.0: un defecto de canonización o un fallo de clave publican el mismo hecho dos veces.
            if err["error"] in ("relacion_duplicada", "atributo_duplicado", "defecto_canonizacion_motor", "fallo_clave"):
                d = p.claims.get(err["id"])
                if d is not None and es_publicable(d.decision):
                    ca05.append({"boveda": v, "tipo": "mismo_hecho_del_gold", "id": err["id"]})

    # CA-06 entre lotes: fragmentos entregados que ningún lote contabiliza, o completo sin cubrirlos.
    por_vault_chunks = defaultdict(set)
    for c in chunks.values():
        por_vault_chunks[c.vault_id].add(c.chunk_id)
    for vault, esperados in por_vault_chunks.items():
        bs = [b for b in lotes if b.vault_id == vault]
        if not bs:
            continue
        contados = set().union(*(set(b.chunk_ids_processed) | set(b.chunk_ids_pending) | set(b.chunk_ids_failed)
                                 for b in bs))
        faltan = esperados - contados
        if faltan:
            ca06.append({"boveda": vault, "motivo": "fragmentos sin contabilizar", "n": len(faltan)})
            if any(b.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos) for b in bs):
                ca06.append({"boveda": vault, "motivo": "lote completo que no cubre todos los fragmentos"})

    # CA-03: aceptadas (E3) sin pareja en el gold; las que contradicen un negativo son invención demostrada.
    negativos = [m for m in informe["marcas"] if m["tipo"] == "negativo_violado" and m.get("etapa") in ("E3", "E4")]
    candidatas = []
    for v, b in informe["por_boveda"].items():
        for cat in ("relaciones", "atributos", "eventos", "entidades"):
            for err in b["etapas"]["E3"][cat].get("errores", []):
                if err["error"].endswith("sin_pareja"):
                    candidatas.append({"boveda": v, "categoria": cat, **err})
    ca03_estado = "no conforme" if negativos else ("pendiente de adjudicación" if candidatas else "conforme")

    return {
        "CA-01": {"estado": _estado(len(ca01)), "n": len(ca01), "casos": ca01},
        "CA-02": {"estado": _estado(len(ca02), pendiente=ca02_no_verif > 0), "n": len(ca02), "casos": ca02,
                  "citas_no_recomprobadas": ca02_no_verif,
                  "soporte_completo": "pendiente de juez (DP-16): el comparador solo comprueba anclaje"},
        "CA-03": {"estado": ca03_estado, "negativos_violados": negativos,
                  "aceptadas_sin_pareja_gold": candidatas,
                  "nota": "una aceptada sin pareja es inventada o errónea; la adjudica una persona"},
        "CA-04": {"estado": _estado(len(ca04)), "n": len(ca04), "casos": ca04},
        "CA-05": {"estado": _estado(len(ca05)), "n": len(ca05), "casos": ca05},
        "CA-06": {"estado": _estado(len(ca06)), "n": len(ca06), "casos": ca06},
        "CA-07": {"estado": "fuera del comparador", "nota": "tiempo por trabajo: JobProgress / registro de la campaña"},
        "CA-08": {"estado": "fuera del comparador", "nota": "H2: web real"},
        "CA-09": {"estado": "fuera del comparador", "nota": "rendimiento: BASELINE.md §4"},
        "violaciones_validar_lote": violaciones,
    }
