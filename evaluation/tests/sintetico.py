"""Constructor de lotes y gold SINTÉTICOS para calibrar el comparador.

Textos inventados y neutros: no proceden del gold, del reservado ni de ninguna
obra. Los lotes se construyen con el contrato real (`s9k_contrato`), así que
todo lote de prueba es un `KnowledgeBatch` válido para el esquema.
"""
from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timezone

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import config_id, derive_id

AHORA = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

TEXTO_A = (
    "Marta Ruiz fundó la cooperativa Alameda en Villaverde en 1990. "
    "Luis Ruiz, hermano de Marta, trabaja en la cooperativa Alameda. "
    "En Villaverde vive otro Luis, el panadero, que no conoce a Marta Ruiz. "
    "La cooperativa Alameda tiene 40 socios. "
    "Tras la fundación, Luis Ruiz se incorporó a la cooperativa."
)
TEXTO_B = "Elena Soto dirige el museo de Robledo desde hace años."


def sha(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def pos(texto: str, cadena: str, n: int = 0) -> tuple[int, int]:
    """Posición de la n-ésima aparición de `cadena`."""
    i = -1
    for _ in range(n + 1):
        i = texto.index(cadena, i + 1)
    return i, i + len(cadena)


# --------------------------------------------------------------------------- gold
def _men(texto, cadena, n=0):
    i, f = pos(texto, cadena, n)
    return {"texto": cadena, "inicio": i, "fin": f}


def _evid(texto, cita):
    i, f = pos(texto, cita)
    return {"cita": cita, "pagina": None, "inicio": i, "fin": f}


def _ent(t, id_, nombre, tipo, menciones, alias=(), homonimos=()):
    return {"id": id_, "nombre": nombre, "tipo": tipo, "alias": list(alias),
            "menciones": [_men(t, c, n) for c, n in menciones], "homonimos_distintos": list(homonimos),
            "peso": "obligatorio", "evidencia": _evid(t, menciones[0][0]), "pendientes": []}


def _rel(t, s, p, o, cita, equivalentes=(), polaridad="afirmativa", simetrica=False):
    return {"sujeto": s, "predicado": p, "equivalentes": list(equivalentes), "objeto": o, "valor": None,
            "polaridad": polaridad, "modalidad": "afirmada", "atribucion": None, "tiempo": None,
            "simetrica": simetrica, "peso": "obligatorio", "evidencia": _evid(t, cita), "pendientes": []}


def gold_a() -> dict:
    t = TEXTO_A
    return {
        "formato": "s9k-gold/1", "vault_id": "boveda-prueba", "particion": "calibracion", "ambito": "novela",
        "idioma": "es", "version_gold": "sintetico-1",
        "procedencia": {"anotador": {"tipo": "humano", "id": "caso-sintetico"}, "revisiones": []},
        "documentos": [{
            "documento": "doc-a.txt", "sha256": sha(t), "modalidad": "texto",
            "fragmento": {"inicio": 0, "fin": len(t), "paginas": None, "exhaustivo": True, "muestreo": None},
            "entidades": [
                _ent(t, "marta", "Marta Ruiz", "Persona", [("Marta Ruiz", 0), ("Marta", 1), ("Marta Ruiz", 1)]),
                _ent(t, "luis_ruiz", "Luis Ruiz", "Persona", [("Luis Ruiz", 0), ("Luis Ruiz", 1)],
                     homonimos=["luis_panadero"]),
                _ent(t, "luis_panadero", "Luis", "Persona", [("Luis", 1), ("el panadero", 0)],
                     alias=["el panadero"], homonimos=["luis_ruiz"]),
                _ent(t, "alameda", "cooperativa Alameda", "Organización",
                     [("cooperativa Alameda", 0), ("cooperativa Alameda", 1), ("cooperativa Alameda", 2),
                      ("cooperativa", 3)]),
                _ent(t, "villaverde", "Villaverde", "Lugar", [("Villaverde", 0), ("Villaverde", 1)]),
            ],
            "relaciones": [
                _rel(t, "marta", "funda", "alameda", "Marta Ruiz fundó la cooperativa Alameda",
                     ["fundó", "es fundadora de", "fue fundada por (inversa)"]),
                _rel(t, "luis_ruiz", "trabaja en", "alameda", "trabaja en la cooperativa Alameda", ["es miembro de"]),
                _rel(t, "luis_ruiz", "es hermano de", "marta", "Luis Ruiz, hermano de Marta"),
                _rel(t, "luis_panadero", "vive en", "villaverde", "En Villaverde vive otro Luis", ["reside en"]),
                _rel(t, "luis_panadero", "conoce a", "marta", "no conoce a Marta Ruiz", polaridad="negativa"),
            ],
            "atributos": [
                {"sujeto": "alameda", "atributo": "número de socios", "valor": 40, "unidad": None,
                 "peso": "obligatorio", "evidencia": _evid(t, "tiene 40 socios"), "pendientes": []},
                {"sujeto": "luis_panadero", "atributo": "oficio", "valor": "panadero", "unidad": None,
                 "peso": "obligatorio", "evidencia": _evid(t, "el panadero"), "pendientes": []},
            ],
            "eventos": [
                {"id": "fundacion", "descripcion": "fundación de la cooperativa Alameda",
                 "participantes": ["marta", "alameda"], "lugar": "villaverde", "tiempo": "1990",
                 "tiempo_normalizado": "1990", "peso": "obligatorio",
                 "evidencia": _evid(t, "Marta Ruiz fundó la cooperativa Alameda en Villaverde en 1990"),
                 "pendientes": []},
                {"id": "incorporacion", "descripcion": "incorporación de Luis Ruiz a la cooperativa",
                 "participantes": ["luis_ruiz", "alameda"], "lugar": None, "tiempo": None,
                 "tiempo_normalizado": None, "peso": "obligatorio",
                 "evidencia": _evid(t, "Luis Ruiz se incorporó a la cooperativa"), "pendientes": []},
            ],
            "cronologia": [{"antes": "fundacion", "despues": "incorporacion", "base": "explícito",
                            "peso": "obligatorio", "evidencia": _evid(t, "Tras la fundación")}],
            "negativos": [
                {"tipo": "negacion", "descripcion": "el panadero no conoce a Marta",
                 "salida_erronea": ["luis_panadero", "conoce a", "marta"], "pendientes": []},
                {"tipo": "homonimo", "descripcion": "quien vive en Villaverde es el otro Luis",
                 "salida_erronea": ["luis_ruiz", "vive en", "villaverde"], "pendientes": []},
            ],
        }],
    }


def gold_b() -> dict:
    t = TEXTO_B
    return {
        "formato": "s9k-gold/1", "vault_id": "boveda-otra", "particion": "calibracion", "ambito": "mundo",
        "idioma": "es", "procedencia": {"anotador": {"tipo": "humano", "id": "caso-sintetico"}, "revisiones": []},
        "documentos": [{
            "documento": "doc-b.txt", "sha256": sha(t), "modalidad": "texto",
            "fragmento": {"inicio": 0, "fin": len(t), "paginas": None, "exhaustivo": True, "muestreo": None},
            "entidades": [_ent(t, "elena", "Elena Soto", "Persona", [("Elena Soto", 0)]),
                          _ent(t, "museo", "museo de Robledo", "Edificio", [("museo de Robledo", 0)])],
            "relaciones": [_rel(t, "elena", "dirige", "museo", "Elena Soto dirige el museo de Robledo")],
            "atributos": [], "eventos": [], "cronologia": [], "negativos": [],
        }],
    }


# --------------------------------------------------------------------------- lotes
def _decision(auto=True, status="sustentado"):
    if status == "sustentado":
        soporte = {"method": "regla", "verdict": "sustenta"}
    else:
        soporte = {"method": "no_comprobado", "verdict": "no_comprobado"}
    return {"status": status, "reason_code": "prueba", "reason_es": "caso sintético",
            "decided_by": "motor", "auto_accepted": auto and status == "sustentado", "support": soporte}


class Lote:
    """Construye un KnowledgeBatch sintético sobre un documento."""

    def __init__(self, vault: str = "boveda-prueba", texto: str = TEXTO_A, nombre: str = "doc-a.txt") -> None:
        self.vault, self.texto = vault, texto
        self.doc_id = derive_id("doc", vault, nombre)
        self.sha = "sha256:" + sha(texto)
        self.chunk_id = derive_id("chk", vault, self.doc_id, "0")
        self.d: dict = {"mentions": [], "entities": [], "claims": [], "events": [], "evidences": []}
        self.ids: dict[str, str] = {}

    def id(self, prefijo: str, clave: str) -> str:
        return self.ids.setdefault(f"{prefijo}:{clave}", derive_id(prefijo, self.vault, clave))

    def evidencia(self, cita: str, n: int = 0) -> str:
        i, f = pos(self.texto, cita, n)
        eid = self.id("evd", f"{cita}#{n}")
        if not any(e["evidence_id"] == eid for e in self.d["evidences"]):
            self.d["evidences"].append({"evidence_id": eid, "document_id": self.doc_id, "source_hash": self.sha,
                                        "chunk_id": self.chunk_id, "quote": cita, "char_start": i, "char_end": f,
                                        "anchor_verified": True})
        return eid

    def entidad(self, clave, etiqueta, tipo, menciones, auto=True, tipo_label=None, is_event=False):
        eid = self.id("ent", clave)
        mids = []
        for cadena, n in menciones:
            i, f = pos(self.texto, cadena, n)
            mid = self.id("men", f"{clave}:{cadena}#{n}")
            self.d["mentions"].append({"mention_id": mid, "chunk_id": self.chunk_id, "text": cadena,
                                       "char_start": i, "char_end": f, "kind": "nombre",
                                       "resolution": "resuelta", "entity_id": eid})
            mids.append(mid)
        ev = [self.evidencia(menciones[0][0], menciones[0][1])] if menciones else []
        self.d["entities"].append({"entity_id": eid, "preferred_label": etiqueta, "is_event": is_event,
                                   "entity_type": {"code": tipo, "label_es": tipo_label or tipo},
                                   "mention_ids": mids, "evidence_ids": ev, "identity_state": "provisional",
                                   "decision": _decision(auto)})
        return eid

    def afirmacion(self, clave, s, codigo, etiqueta, o=None, cita=None, valor=None, polaridad="afirmativa",
                   auto=True, status="sustentado", evidencias=None):
        cid = self.id("clm", clave)
        ev = evidencias if evidencias is not None else ([self.evidencia(cita)] if cita else [])
        c = {"claim_id": cid, "subject_id": self.id("ent", s),
             "predicate": {"code": codigo, "label_es": etiqueta}, "predicate_original": etiqueta,
             "polarity": polaridad, "evidence_ids": ev, "decision": _decision(auto, status)}
        if o is not None:
            c["object_entity_id"] = self.id("ent", o)
        else:
            c["object_value"] = valor
        self.d["claims"].append(c)
        return cid

    def evento(self, clave, etiqueta, participantes, cita, lugar=None, tiempo=None, auto=True):
        vid = self.entidad(clave, etiqueta, "suceso", [], auto=auto, is_event=True)
        ev = self.evidencia(cita)
        self.d["entities"][-1]["evidence_ids"] = [ev]
        parts = []
        for ent in participantes:
            cid = self.afirmacion(f"{clave}:{ent}", ent, "participa_en", "participa en", o=clave,
                                  cita=cita, auto=auto)
            parts.append({"entity_id": self.id("ent", ent),
                          "role": {"code": "participante", "label_es": "participante"}, "claim_id": cid})
        e = {"event_id": vid, "participants": parts, "evidence_ids": [ev], "decision": _decision(auto)}
        if lugar:
            e["place_entity_id"] = self.id("ent", lugar)
        if tiempo:
            e["time"] = tiempo
        self.d["events"].append(e)
        return vid

    def datos(self, outcome="completo") -> dict:
        d = copy.deepcopy(self.d)
        return {"schema_version": "1.0.0", "batch_id": derive_id("bat", self.vault, "b"),
                "vault_id": self.vault, "run_id": derive_id("run", self.vault, "r"),
                "job_id": derive_id("job", self.vault, "j"), "config_snapshot_id": config_id("prueba"),
                "engine": {"name": "motor-sintetico", "version": "0",
                           "models": [{"provider_id": "local", "capability": "generacion", "model": "modelo-motor:1"}]},
                "created_at": AHORA.isoformat(), "chunk_ids_processed": [self.chunk_id], **d,
                "metrics": {"chunks_received": 1, "chunks_processed": 1, "chunks_pending": 0, "chunks_failed": 0,
                            "wall_seconds": 1, "mentions": len(d["mentions"]), "entities_new": len(d["entities"]),
                            "entities_linked": 0},
                "outcome": outcome}

    def lote(self, **kw) -> KnowledgeBatch:
        return KnowledgeBatch.model_validate(self.datos(**kw))

    def chunk(self) -> SourceChunk:
        return SourceChunk.model_validate({
            "schema_version": "1.0.0", "vault_id": self.vault, "document_id": self.doc_id,
            "source_hash": self.sha, "document_revision": 1,
            "source_ref": {"vault_path": "documentos/doc.txt", "mime_type": "text/plain"}, "privacy": "publico",
            "chunk_id": self.chunk_id, "sequence": 0, "chunk_count": 1, "chunking_version": "prueba",
            "text": self.texto, "language": "es", "char_start": 0, "char_end": len(self.texto),
            "offset_map": [{"chunk_start": 0, "chunk_end": len(self.texto)}], "source_kind": "text",
            "run_id": derive_id("run", self.vault, "r"), "job_id": derive_id("job", self.vault, "j"),
            "config_snapshot_id": config_id("prueba"), "created_at": AHORA.isoformat()})


def lote_correcto(omitir: frozenset[str] = frozenset()) -> Lote:
    """Lote que reproduce exactamente gold_a(). `omitir` quita afirmaciones por clave."""
    L = Lote()
    L.entidad("marta", "Marta Ruiz", "persona", [("Marta Ruiz", 0), ("Marta", 1), ("Marta Ruiz", 1)])
    L.entidad("luis_ruiz", "Luis Ruiz", "persona", [("Luis Ruiz", 0), ("Luis Ruiz", 1)])
    L.entidad("luis_panadero", "Luis", "persona", [("Luis", 1), ("el panadero", 0)])
    L.entidad("alameda", "cooperativa Alameda", "organizacion",
              [("cooperativa Alameda", 0), ("cooperativa Alameda", 1), ("cooperativa Alameda", 2), ("cooperativa", 3)],
              tipo_label="organización")
    L.entidad("villaverde", "Villaverde", "lugar", [("Villaverde", 0), ("Villaverde", 1)])
    rel = {
        "r_funda": ("marta", "funda", "funda", "alameda", "Marta Ruiz fundó la cooperativa Alameda", "afirmativa"),
        "r_trabaja": ("luis_ruiz", "trabaja_en", "trabaja en", "alameda", "trabaja en la cooperativa Alameda", "afirmativa"),
        "r_hermano": ("luis_ruiz", "es_hermano_de", "es hermano de", "marta", "Luis Ruiz, hermano de Marta", "afirmativa"),
        "r_vive": ("luis_panadero", "vive_en", "vive en", "villaverde", "En Villaverde vive otro Luis", "afirmativa"),
        "r_conoce": ("luis_panadero", "conoce_a", "conoce a", "marta", "no conoce a Marta Ruiz", "negativa"),
    }
    for clave, (s, cod, et, o, cita, pol) in rel.items():
        if clave not in omitir:
            L.afirmacion(clave, s, cod, et, o=o, cita=cita, polaridad=pol)
    if "a_socios" not in omitir:
        L.afirmacion("a_socios", "alameda", "numero_de_socios", "número de socios", cita="tiene 40 socios",
                     valor={"kind": "numero", "original_text": "40", "number": 40})
    if "a_oficio" not in omitir:
        L.afirmacion("a_oficio", "luis_panadero", "oficio", "oficio", cita="el panadero",
                     valor={"kind": "texto", "original_text": "panadero"})
    fund = L.evento("fundacion", "fundación de la cooperativa Alameda", ["marta", "alameda"],
                    "Marta Ruiz fundó la cooperativa Alameda en Villaverde en 1990", lugar="villaverde",
                    tiempo={"precision": "exacta", "calendar": "gregoriano", "start": "1990", "original_text": "en 1990"})
    L.evento("incorporacion", "incorporación de Luis Ruiz a la cooperativa", ["luis_ruiz", "alameda"],
             "Luis Ruiz se incorporó a la cooperativa",
             tiempo={"precision": "relativa", "original_text": "Tras la fundación", "relative_to_id": fund,
                     "relation": "despues"})
    return L
