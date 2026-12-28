"""Lotes 1.2.0 válidos y neutrales para las pruebas del escritor. Una frase = un fragmento = una cita."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from s9k_contrato.comun import AmbitoRef, ElementoRef, subclave_texto
from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, config_id, derive_id, sesion_id, sha256_de
from s9k_contrato.publicacion import Destinatario, Grupo, Membresia, Revelacion, Sesion, grupo_id, membresia_id, revelacion_id
from s9k_contrato.validacion import proposal_id_de, validar_lote

V = "boveda-prueba"
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
R = ambito_raiz(V)
RAIZ = AmbitoRef(ambito_id=R, nivel="boveda")
CAMPANA = AmbitoRef(ambito_id=derive_id("amb", V, "campana"), nivel="campana", cadena=[R])
P1 = AmbitoRef(ambito_id=derive_id("amb", V, "p1"), nivel="partida", cadena=[R, CAMPANA.ambito_id])
P2 = AmbitoRef(ambito_id=derive_id("amb", V, "p2"), nivel="partida", cadena=[R, CAMPANA.ambito_id])


class Reloj:
    """Cada orden ocurre un minuto después: el instante nunca debe influir en la identidad."""

    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        self.t += timedelta(minutes=1)
        return self.t


def ent(nombre: str) -> str:
    return derive_id("ent", V, nombre)


def decision(auto=True, status="sustentado", por="motor") -> dict:
    return {"status": status, "reason_code": "prueba", "reason_es": "prueba", "decided_by": por, "auto_accepted": auto,
            "support": {"method": "regla", "verdict": "sustenta" if status == "sustentado" else "no_sustenta"}}


class Lote:
    def __init__(self, nombre="l1", ambito=RAIZ, nivel="general", sesion=None, doc="d1", revision=1, version="1.2.0", contenido=None):
        self.nombre, self.ambito, self.nivel, self.sesion = nombre, ambito, nivel, sesion
        self.doc, self.revision, self.version = derive_id("doc", V, doc), revision, version
        self.contenido = contenido                                # el mismo en dos revisiones: el documento vuelve a él
        self.frases: list[dict] = []
        self.ents, self.claims, self.evs, self.eventos, self.ops, self.props, self.contras = {}, [], {}, [], [], [], []
        self.referidas: list[str] = []
        self.pos = 0
        self.regiones: dict[str, tuple[str, str]] = {}       # cita -> (región visual, texto leído en ella)
        self.tramos: dict[str, tuple[int, int]] = {}         # cita -> su parte de la frase, si no es entera

    # ------------------------------------------------- fuente
    def frase(self, texto, nivel=None, previo=None, citada=True) -> str:
        n = len(self.frases)
        cid = derive_id("chk", V, self.doc, str(self.revision), str(n))
        self.frases.append(dict(id=cid, texto=texto, nivel=nivel or self.nivel, ini=self.pos, previo=previo))
        self.pos += len(texto) + 1
        evid = derive_id("evd", V, cid)
        if citada:
            self.evs[evid] = n
        return evid

    def cita(self, texto) -> str:
        """Una cita de solo una parte de la última frase."""
        n = len(self.frases) - 1
        ini = self.frases[n]["texto"].index(texto)
        evid = derive_id("evd", V, self.frases[n]["id"], str(ini))
        self.evs[evid], self.tramos[evid] = n, (ini, ini + len(texto))
        return evid

    def region(self, texto, nivel) -> str:
        """Una región visual de la última frase, con su nivel, y la cita de todo su texto."""
        n = len(self.frases) - 1
        rid = derive_id("reg", V, self.frases[n]["id"], texto)
        self.frases[n].setdefault("regiones", []).append({"region_id": rid, "extracted_text": texto, "origin": "ocr", "visibilidad": nivel})
        evid = derive_id("evd", V, rid)
        self.evs[evid], self.regiones[evid] = n, (rid, texto)
        return evid

    # ------------------------------------------------- conocimiento
    def entidad(self, nombre, *evs, alias=(), clave=None, estado="provisional", **kw) -> str:
        eid = ent(clave or nombre)
        self.ents[eid] = {"entity_id": eid, "preferred_label": nombre, "entity_type": {"code": "persona", "label_es": "persona"},
                          "aliases": [{"text": t, "kind": "alias", "evidence_ids": list(e)} for t, e in alias],
                          "evidence_ids": list(evs), "identity_state": estado, "decision": decision(), **kw}
        return eid

    def referir(self, eid) -> str:
        self.referidas.append(eid)
        return eid

    def afirma(self, sujeto, pred, objeto, *evs, clave=None, auto=True, **kw) -> str:
        cid = derive_id("clm", V, clave or f"{self.nombre}-{len(self.claims)}")
        obj = {"object_entity_id": objeto} if str(objeto).startswith("ent:") else \
            {"object_value": {"kind": "texto", "original_text": objeto}}
        self.claims.append({"claim_id": cid, "subject_id": sujeto, "predicate": {"code": pred, "label_es": pred.replace("_", " ")},
                            "predicate_original": pred, **obj, "evidence_ids": list(evs), "decision": decision(auto), **kw})
        return cid

    def opera(self, op, entidades, *evs, resultado=None, por="motor") -> str:
        oid = derive_id("idn", V, self.nombre, str(len(self.ops)))
        self.ops.append({"op_id": oid, "op": op, "entity_ids": list(entidades), "evidence_ids": list(evs),
                         "result_entity_ids": [resultado] if resultado else [], "reason_es": "prueba",
                         "decision": decision(por == "motor", por=por)})
        return oid

    def propone(self, elementos, destinatario, *evs, comunicacion="inequivoca", sesion=None) -> None:
        s = self.sesion if sesion is None else sesion
        self.props.append({"proposal_id": derive_id("rvp", V, "provisional"), "elementos": elementos, "destinatario": destinatario,
                           "session_id": sesion_id(V, self.ambito.ambito_id, s) if s is not None else None, "session_order": s,
                           "comunicacion": comunicacion, "evidence_ids": list(evs), "decision": decision(False)})

    # ------------------------------------------------- resultado
    def lote(self, validar=True) -> tuple[KnowledgeBatch, dict[str, SourceChunk]]:
        run, job, cfg = derive_id("run", V, self.nombre), derive_id("job", V, self.nombre), config_id("prueba")
        fuente = sha256_de((self.contenido or f"{self.doc}{self.revision}").encode())
        amb = self.ambito.model_dump(mode="json") if self.ambito else None
        chunks = {}
        for n, f in enumerate(self.frases):
            chunks[f["id"]] = SourceChunk.model_validate({
                "schema_version": self.version, "vault_id": V, "document_id": self.doc, "source_hash": fuente,
                "document_revision": self.revision, "source_ref": {"vault_path": "notas/uno.txt", "mime_type": "text/plain"},
                "chunk_id": f["id"], "sequence": n, "chunk_count": len(self.frases), "chunking_version": "1", "text": f["texto"],
                "language": "es", "char_start": f["ini"], "char_end": f["ini"] + len(f["texto"]),
                "offset_map": [{"chunk_start": 0, "chunk_end": len(f["texto"])}] if f["texto"] else [], "source_kind": "text", "run_id": run,
                "job_id": job, "config_snapshot_id": cfg, "created_at": T0, "ambito": amb, "visibilidad_documental": f["nivel"],
                "session_id": sesion_id(V, self.ambito.ambito_id, self.sesion) if self.sesion is not None else None,
                "session_order": self.sesion, "visual_regions": f.get("regiones", []),
                "prior_context": {"previous_chunk_ids": f["previo"]} if f["previo"] else None})
        tramos = {e: self.tramos.get(e, (0, len(self.frases[n]["texto"]))) for e, n in self.evs.items() if e not in self.regiones}
        evidencias = [{"evidence_id": e, "document_id": self.doc, "source_hash": fuente, "chunk_id": self.frases[n]["id"],
                       "quote": self.frases[n]["texto"][slice(*tramos[e])], "char_start": self.frases[n]["ini"] + tramos[e][0],
                       "char_end": self.frases[n]["ini"] + tramos[e][1], "anchor_verified": True}
                      for e, n in self.evs.items() if e in tramos]
        evidencias += [{"evidence_id": e, "document_id": self.doc, "source_hash": fuente, "chunk_id": self.frases[self.evs[e]]["id"],
                        "quote": texto, "region_id": rid, "anchor_verified": True} for e, (rid, texto) in self.regiones.items()]
        k = len(self.frases)
        datos = {"schema_version": self.version, "batch_id": derive_id("bat", V, self.nombre), "vault_id": V, "run_id": run,
                 "job_id": job, "config_snapshot_id": cfg, "ambito": amb,
                 "engine": {"name": "motor", "version": "1", **({"instructions_version": "inst-1"} if self.version != "1.1.0" else {})},
                 "created_at": T0, "chunk_ids_processed": [f["id"] for f in self.frases], "referenced_entity_ids": self.referidas,
                 "entities": list(self.ents.values()), "identity_operations": self.ops, "claims": self.claims,
                 "events": self.eventos, "evidences": evidencias, "contradictions": self.contras,
                 "revelaciones_propuestas": self.props, "outcome": "completo",
                 "metrics": {"chunks_received": k, "chunks_processed": k, "chunks_pending": 0, "chunks_failed": 0,
                             "wall_seconds": 1, "mentions": 0, "entities_new": len(self.ents), "entities_linked": 0}}
        b = KnowledgeBatch.model_validate(datos)
        for p in b.revelaciones_propuestas:
            p.proposal_id = proposal_id_de(b, p) or p.proposal_id
        if validar:
            assert validar_lote(b, chunks) == [], validar_lote(b, chunks)
        return b, chunks


# ----------------------------------------------------------------- catálogo y revelaciones
def sesion(ambito: AmbitoRef, orden: int, participantes=(), compartida=False) -> Sesion:
    return Sesion(session_id=sesion_id(V, ambito.ambito_id, orden), vault_id=V, ambito_id=ambito.ambito_id, orden=orden,
                  titulo=f"Sesión {orden}", compartida=compartida, participantes_autorizados=list(participantes),
                  registrada_por="direccion", registrada_en=T0)


def grupo(ambito: AmbitoRef, nombre="Compañía") -> Grupo:
    return Grupo(grupo_id=grupo_id(V, ambito.ambito_id, nombre), vault_id=V, ambito_id=ambito.ambito_id, nombre=nombre,
                 registrado_por="direccion", registrado_en=T0)


def membresia(g: Grupo, personaje: str, desde: int, hasta=None) -> Membresia:
    return Membresia(membresia_id=membresia_id(V, g.grupo_id, personaje, desde), vault_id=V, ambito_id=g.ambito_id,
                     grupo_id=g.grupo_id, personaje_id=personaje, desde_sesion_orden=desde, hasta_sesion_orden=hasta,
                     registrada_por="direccion", registrada_en=T0)


def elemento(tipo: str, ident: str, texto: str | None = None) -> ElementoRef:
    return ElementoRef(tipo=tipo, id=ident, subclave=subclave_texto(texto) if texto else None)


def revelacion(ambito: AmbitoRef, elementos, destinatario: Destinatario, orden: int | None, **kw) -> Revelacion:
    sid = sesion_id(V, ambito.ambito_id, orden) if orden is not None else None
    identidad = {k: kw[k] for k in ("corrige_a", "revoca_a", "generacion") if k in kw}
    return Revelacion(**{**dict(
        schema_version="1.2.0", vault_id=V, ambito_id=ambito.ambito_id, elementos=elementos, destinatario=destinatario,
        session_id=sid, session_order=orden, concedida_por="direccion", fuente={"nota_es": "lo cuenta la dirección"},
        procedencia="manual", registrada_en=T0, revelacion_id=revelacion_id(V, ambito.ambito_id, elementos, destinatario, sid,
                                                                            **identidad)), **kw})
