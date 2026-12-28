"""Acuerdo entre dos anotaciones independientes del gold, medido CON EL COMPARADOR.

La segunda anotación (s9k-gold/1) se convierte en un `KnowledgeBatch` válido para
el contrato (todo `sustentado` y aceptado, sin modelo del motor) y se compara con
la primera exactamente como se compararía un lote del motor: mismas reglas de
coincidencia, mismas categorías. Así el acuerdo es reproducible y no depende de
un emparejamiento ad hoc. Lado precisión = hechos de la 2.ª que están en la 1.ª;
lado recobrado = hechos de la 1.ª que están en la 2.ª.

Juez: solo `JuezEquivalentesDeclarados`, determinista. Acepta un predicado o un
nombre de atributo si figura entre los equivalentes que declaró el propio
segundo anotador (los de la primera ya los aplica la regla). Lo demás queda
pendiente: es una discrepancia para clasificar, no un acuerdo.

La cronología se compara aparte con la misma regla que el comparador (clausura
transitiva), porque el contrato solo admite una referencia temporal por evento.
"""
from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timezone

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.ids import config_id, derive_id

from .comparador import _Boveda, _clausura, _Prediccion
from .gold import indexar
from .juez import ConsultaJuez, RegistroJuez, VeredictoJuez
from .normalizacion import INVERSA, norm, numero

AHORA = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
CATEGORIAS = ("entidades", "relaciones", "atributos", "eventos", "negativos")
#: Etapa E1 (todo lo anotado): una anotación no es un lote del motor y no debe quedar fuera
#: entera porque `validar_lote` rechace un elemento suyo (p. ej. una etiqueta corta).
ETAPA = "E1"


# --------------------------------------------------------------------------- recorte a la muestra
def recortar(gold: dict, ventanas: dict[int, tuple[int, int]]) -> dict:
    """Copia del gold restringida a ventanas {índice de documento: (inicio, fin)}.

    Entra una entidad con al menos una mención en la ventana (solo esas menciones);
    un hecho, si su evidencia empieza dentro; un par de cronología, si sus dos
    eventos entran. El fragmento pasa a ser la ventana (exhaustiva). Los
    documentos sin ventana se quitan."""
    g = copy.deepcopy(gold)
    docs = []
    for i, d in enumerate(g["documentos"]):
        if i not in ventanas:
            continue
        a, b = ventanas[i]
        dentro = lambda x: (x.get("evidencia") or {}).get("inicio") is not None and a <= x["evidencia"]["inicio"] < b
        ents = []
        for e in d["entidades"]:
            ms = [m for m in (e.get("menciones") or []) if a <= m["inicio"] < b]
            if ms:
                e["menciones"] = ms
                ents.append(e)
        d["entidades"] = ents
        ids = {e["id"] for e in ents}
        d["relaciones"] = [r for r in d["relaciones"] if dentro(r) and r["sujeto"] in ids
                           and (r.get("objeto") in ids or r.get("objeto") is None or r.get("valor") is not None)]
        d["atributos"] = [x for x in d["atributos"] if dentro(x) and x["sujeto"] in ids]
        d["eventos"] = [x for x in d["eventos"] if dentro(x)]
        evs = {x["id"] for x in d["eventos"]}
        d["cronologia"] = [c for c in d["cronologia"] if c["antes"] in evs and c["despues"] in evs]
        d["negativos"] = [x for x in d["negativos"] if dentro(x)]
        d["fragmento"] = {"inicio": a, "fin": b, "paginas": d["fragmento"].get("paginas"),
                          "exhaustivo": True, "muestreo": None}
        docs.append(d)
    g["documentos"] = docs
    g["identidades_entre_documentos"] = []
    g["cronologia_entre_documentos"] = []
    return g


# --------------------------------------------------------------------------- gold -> KnowledgeBatch
def _codigo(texto: str) -> str:
    """Código interno opaco: el comparador empareja por la etiqueta, y un código
    derivado del texto podría chocar con las reglas de nombres del contrato."""
    return "c_" + hashlib.sha256(norm(texto).encode()).hexdigest()[:16]


def _decision() -> dict:
    return {"status": "sustentado", "reason_code": "anotacion", "reason_es": "segunda anotación independiente",
            "decided_by": "motor", "auto_accepted": True, "support": {"method": "regla", "verdict": "sustenta"}}


def _modalidad(m: str | None) -> tuple[str, dict | None]:
    if m == "atribuida":
        return "hecho", {"kind": "personaje"}
    return {"afirmada": "hecho", "hipotetica": "hipotetico", "intencion": "deseo",
            "imaginada": "posible"}.get(m or "afirmada", "hecho"), None


def _valor(v, unidad) -> dict:
    n = numero(v)
    if n is not None:
        return {"kind": "numero", "original_text": str(v), "number": n, "unit": unidad}
    return {"kind": "texto", "original_text": str(v) or "-", "unit": unidad}


def gold_a_lote(gold: dict, anotador: str = "segundo-anotador") -> KnowledgeBatch:
    """KnowledgeBatch equivalente a una anotación s9k-gold/1 (para medir acuerdo)."""
    v = gold["vault_id"]
    d_out: dict = {"mentions": [], "entities": [], "claims": [], "events": [], "evidences": []}
    chunks: list[str] = []
    ent_id = lambda k: derive_id("ent", v, k)
    n_ev = 0

    def evidencia(sha: str, doc_id: str, chunk: str, ev: dict | None) -> list[str]:
        nonlocal n_ev
        if not ev or not ev.get("cita"):
            return []
        n_ev += 1
        eid = derive_id("evd", v, str(n_ev))
        d_out["evidences"].append({"evidence_id": eid, "document_id": doc_id, "source_hash": "sha256:" + sha,
                                   "chunk_id": chunk, "quote": ev["cita"], "char_start": ev.get("inicio"),
                                   "char_end": ev.get("fin"), "page": ev.get("pagina"), "anchor_verified": True})
        return [eid]

    vistas: set[str] = set()
    for di, d in enumerate(gold["documentos"]):
        sha = d["sha256"]
        doc_id = derive_id("doc", v, d["documento"])
        chunk = derive_id("chk", v, doc_id, str(di))
        chunks.append(chunk)
        for e in d["entidades"]:
            eid = ent_id(e["id"])
            nombres = {norm(e["nombre"]), *map(norm, e.get("alias") or [])}
            mids = []
            for mi, m in enumerate(e.get("menciones") or []):
                mid = derive_id("men", v, f"{di}:{e['id']}:{mi}")
                d_out["mentions"].append({"mention_id": mid, "chunk_id": chunk, "text": m["texto"],
                                          "char_start": m["inicio"], "char_end": m["fin"],
                                          "kind": "nombre" if norm(m["texto"]) in nombres else "descripcion",
                                          "resolution": "resuelta", "entity_id": eid})
                mids.append(mid)
            if eid in vistas:
                ent = next(x for x in d_out["entities"] if x["entity_id"] == eid)
                ent["mention_ids"] += mids
                continue
            vistas.add(eid)
            d_out["entities"].append({
                "entity_id": eid, "preferred_label": e["nombre"],
                "entity_type": {"code": _codigo(e.get("tipo") or "desconocido"), "label_es": e.get("tipo") or "desconocido"},
                "mention_ids": mids, "evidence_ids": evidencia(sha, doc_id, chunk, e.get("evidencia")),
                "identity_state": "provisional", "decision": _decision()})
        for ri, r in enumerate(d["relaciones"]):
            cid = derive_id("clm", v, f"{di}:r{ri}")
            mod, atr = _modalidad(r.get("modalidad"))
            c = {"claim_id": cid, "subject_id": ent_id(r["sujeto"]),
                 "predicate": {"code": _codigo(r["predicado"]), "label_es": r["predicado"]},
                 "predicate_original": r["predicado"], "polarity": r.get("polaridad") or "afirmativa",
                 "modality": mod, "symmetric": bool(r.get("simetrica")),
                 "evidence_ids": evidencia(sha, doc_id, chunk, r.get("evidencia")), "decision": _decision()}
            if atr:
                c["attribution"] = atr
            if r.get("objeto") is not None and r.get("valor") is None:
                c["object_entity_id"] = ent_id(r["objeto"])
            else:
                c["object_value"] = _valor(r.get("valor"), r.get("unidad"))
            d_out["claims"].append(c)
        for ai, a in enumerate(d["atributos"]):
            d_out["claims"].append({
                "claim_id": derive_id("clm", v, f"{di}:a{ai}"), "subject_id": ent_id(a["sujeto"]),
                "predicate": {"code": _codigo(a["atributo"]), "label_es": a["atributo"]},
                "predicate_original": a["atributo"], "object_value": _valor(a["valor"], a.get("unidad")),
                "evidence_ids": evidencia(sha, doc_id, chunk, a.get("evidencia")), "decision": _decision()})
        for ev in d["eventos"]:
            vid = derive_id("ent", v, "evento:" + ev["id"])
            evids = evidencia(sha, doc_id, chunk, ev.get("evidencia"))
            d_out["entities"].append({"entity_id": vid, "preferred_label": ev["descripcion"], "is_event": True,
                                      "entity_type": {"code": "suceso", "label_es": "suceso"},
                                      "evidence_ids": evids, "identity_state": "provisional",
                                      "decision": _decision()})
            parts = []
            for p in ev.get("participantes") or []:
                pc = derive_id("clm", v, f"{di}:p:{ev['id']}:{p}")
                d_out["claims"].append({"claim_id": pc, "subject_id": ent_id(p),
                                        "predicate": {"code": "participa_en", "label_es": "participa en"},
                                        "predicate_original": "participa en", "object_entity_id": vid,
                                        "evidence_ids": evids, "decision": _decision()})
                parts.append({"entity_id": ent_id(p), "role": {"code": "participante", "label_es": "participante"},
                              "claim_id": pc})
            e = {"event_id": vid, "participants": parts, "evidence_ids": evids, "decision": _decision()}
            if ev.get("lugar"):
                e["place_entity_id"] = ent_id(ev["lugar"])
            if ev.get("tiempo"):
                e["time"] = {"precision": "desconocida", "original_text": ev["tiempo"]}
            d_out["events"].append(e)
    datos = {"schema_version": "1.0.0", "batch_id": derive_id("bat", v, "anotacion"), "vault_id": v,
             "run_id": derive_id("run", v, "anotacion"), "job_id": derive_id("job", v, "anotacion"),
             "config_snapshot_id": config_id("acuerdo-anotadores"),
             "engine": {"name": "anotacion-independiente", "version": "1",
                        "models": [{"provider_id": "anotador", "capability": "generacion", "model": anotador}]},
             "created_at": AHORA.isoformat(), "chunk_ids_processed": chunks, **d_out,
             "metrics": {"chunks_received": len(chunks), "chunks_processed": len(chunks), "chunks_pending": 0,
                         "chunks_failed": 0, "wall_seconds": 0, "mentions": len(d_out["mentions"]),
                         "entities_new": len(d_out["entities"]), "entities_linked": 0},
             "outcome": "completo"}
    return KnowledgeBatch.model_validate(datos)


# --------------------------------------------------------------------------- juez determinista
class JuezEquivalentesDeclarados:
    """Acepta una equivalencia solo si la declaró el segundo anotador para ESE hecho."""

    juez_id = "equivalentes-declarados-por-los-anotadores"
    modelo = None

    def __init__(self, gold2: dict) -> None:
        v = gold2["vault_id"]
        self._eq: dict[str, set[str]] = {}
        for di, d in enumerate(gold2["documentos"]):
            for ri, r in enumerate(d["relaciones"]):
                directos = {norm(q) for q in r.get("equivalentes") or [] if not q.endswith(INVERSA)}
                self._eq[derive_id("clm", v, f"{di}:r{ri}")] = directos | {norm(r["predicado"])}

    def decidir(self, c: ConsultaJuez) -> VeredictoJuez:
        if c.tipo == "predicado" and norm(c.gold) in self._eq.get(c.ref_prediccion, set()):
            return VeredictoJuez(True, self.juez_id, "el predicado del gold está entre los equivalentes del anotador 2")
        return VeredictoJuez(None, self.juez_id, "no declarado: discrepancia")


# --------------------------------------------------------------------------- medida
def _cronologia(bov: _Boveda, gold2: dict) -> dict:
    oro = {(a, b) for a, b, _ in bov.g.cronologia}
    mapa = {}
    for vid, g in bov.evento_gold.items():
        mapa[vid] = g
    v = gold2["vault_id"]
    pred = set()
    for d in gold2["documentos"]:
        for c in d["cronologia"]:
            # Un evento del anotador 2 sin pareja conserva su id con el prefijo «a2:».
            a = mapa.get(derive_id("ent", v, "evento:" + c["antes"])) or "a2:" + c["antes"]
            b = mapa.get(derive_id("ent", v, "evento:" + c["despues"])) or "a2:" + c["despues"]
            pred.add((a, b))
    alineado = lambda p: not (p[0].startswith("a2:") or p[1].startswith("a2:"))
    cierre_oro, cierre_pred = _clausura(oro), _clausura({p for p in pred if alineado(p)})
    tp_p = sum(1 for p in pred if alineado(p) and p in cierre_oro)
    tp_r = sum(1 for p in oro if p in cierre_pred)
    return {"tp": tp_r, "fn": len(oro) - tp_r, "tp_prediccion": tp_p, "fp": len(pred) - tp_p, "n_gold": len(oro),
            "precision": None if not pred else tp_p / len(pred), "recobrado": None if not oro else tp_r / len(oro),
            "solo_en_1": sorted(f"{a} < {b}" for a, b in oro - cierre_pred),
            "solo_en_2": sorted(f"{a} < {b}" for a, b in pred if not alineado((a, b)) or (a, b) not in cierre_oro)}


def medir(gold1: dict, gold2: dict) -> dict:
    """Acuerdo de la anotación 2 (como predicción) frente a la 1 (como gold), por categoría."""
    g = indexar(gold1)
    lote = gold_a_lote(gold2)
    registro = RegistroJuez(JuezEquivalentesDeclarados(gold2))
    pred = _Prediccion([lote], {})
    bov = _Boveda(g, pred, registro, 1)
    out = {"vault_id": g.vault_id, "ambito": g.ambito, "categorias": {}}
    for cat, cuenta in (("entidades", bov.contar_entidades(ETAPA)), ("identidades", bov.contar_identidades(ETAPA)),
                        ("relaciones", bov.contar_relaciones(ETAPA)), ("atributos", bov.contar_atributos(ETAPA)),
                        ("eventos", bov.contar_eventos(ETAPA)[0])):
        out["categorias"][cat] = cuenta.informe(1)
    out["categorias"]["cronologia"] = _cronologia(bov, gold2)
    out["marcas"] = bov.marcas
    out["juez"] = registro.veredictos
    out["alineacion_entidades"] = {k: v for k, v in bov.entidad_gold.items()}
    out["alineacion_eventos"] = {k: v for k, v in bov.evento_gold.items()}
    return out
