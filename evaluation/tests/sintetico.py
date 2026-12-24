"""Constructor de lotes y gold SINTÉTICOS para calibrar el comparador.

Textos inventados y neutros: no proceden del gold, del reservado ni de ninguna
obra. Los lotes se construyen con el contrato real (`s9k_contrato`), así que
todo lote de prueba es un `KnowledgeBatch` válido para el esquema.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, config_id, derive_id

AHORA = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

TEXTO_A = (
    "Marta Ruiz fundó la cooperativa Alameda en Villaverde en 1990. "
    "Luis Ruiz, hermano de Marta, trabaja en la cooperativa Alameda. "
    "En Villaverde vive otro Luis, el panadero, que no conoce a Marta Ruiz. "
    "La cooperativa Alameda tiene 40 socios. "
    "Tras la fundación, Luis Ruiz se incorporó a la cooperativa."
)
TEXTO_B = "Elena Soto dirige el museo de Robledo desde hace años."
# Contrato 1.2.0: vigencias, calificadores, postura y rumor (texto inventado y neutro).
TEXTO_C = (
    "Ana Gil fue alcaldesa de Robles de 1990 a 1995 y de 2001 a 2004. "
    "Ana Gil es tesorera interina de la cofradía en Robles y tesorera de la cofradía en Sauce. "
    "Pedro Vela cree que Ana Gil es hermana de Luz Gil, aunque no lo es. "
    "Se rumorea que Ana Gil es hermana de Luz Gil. "
    "Ana Gil trabaja en el molino y es socia del molino."
)
#: Lotes congelados del contrato 1.1.0 (regresión del comparador).
DATOS_1_1_0 = Path(__file__).resolve().parents[2] / "contracts" / "tests" / "datos" / "v1_1_0"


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


def _rel(t, s, p, o, cita, equivalentes=(), polaridad="afirmativa", simetrica=False, modalidad="afirmada",
         atribucion=None, **v12):
    """`v12`: campos opcionales del gold para el contrato 1.2.0 (vigencia, calificadores, postura)."""
    return {"sujeto": s, "predicado": p, "equivalentes": list(equivalentes), "objeto": o, "valor": None,
            "polaridad": polaridad, "modalidad": modalidad, "atribucion": atribucion, "tiempo": None,
            "simetrica": simetrica, "peso": "obligatorio", "evidencia": _evid(t, cita), "pendientes": [], **v12}


def vig(ini: str, fin: str) -> dict:
    """Vigencia explícita gregoriana «de <ini> a <fin>» (TemporalValue del contrato)."""
    return {"precision": "intervalo", "calendar": "gregoriano", "calendar_kind": "gregoriano",
            "start": ini, "end": fin, "original_text": f"de {ini} a {fin}"}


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


def gold_c() -> dict:
    """Gold 1.2.0 sobre TEXTO_C. El orden de las relaciones importa para la colisión de clave (socia antes
    que trabaja: un código de predicado compartido alinea con ambas)."""
    t = TEXTO_C
    cofr = "Ana Gil es tesorera interina de la cofradía en Robles y tesorera de la cofradía en Sauce"
    return {
        "formato": "s9k-gold/1", "vault_id": "boveda-prueba", "particion": "calibracion", "ambito": "novela",
        "idioma": "es", "version_gold": "sintetico-1.2",
        "procedencia": {"anotador": {"tipo": "humano", "id": "caso-sintetico"}, "revisiones": []},
        "documentos": [{
            "documento": "doc-c.txt", "sha256": sha(t), "modalidad": "texto",
            "fragmento": {"inicio": 0, "fin": len(t), "paginas": None, "exhaustivo": True, "muestreo": None},
            "entidades": [
                _ent(t, "ana", "Ana Gil", "Persona", [("Ana Gil", 0), ("Ana Gil", 1)]),
                _ent(t, "luz", "Luz Gil", "Persona", [("Luz Gil", 0)]),
                _ent(t, "pedro", "Pedro Vela", "Persona", [("Pedro Vela", 0)]),
                _ent(t, "robles", "Robles", "Lugar", [("Robles", 0)]),
                _ent(t, "sauce", "Sauce", "Lugar", [("Sauce", 0)]),
                _ent(t, "cofradia", "cofradía", "Organización", [("cofradía", 0)]),
                _ent(t, "molino", "molino", "Lugar", [("molino", 0)]),
            ],
            "relaciones": [
                _rel(t, "ana", "es alcaldesa de", "robles", "Ana Gil fue alcaldesa de Robles", ["fue alcaldesa de"],
                     vigencia=vig("1990", "1995")),
                _rel(t, "ana", "es alcaldesa de", "robles", "Ana Gil fue alcaldesa de Robles", ["fue alcaldesa de"],
                     vigencia=vig("2001", "2004")),
                _rel(t, "ana", "es tesorera de", "cofradia", cofr,
                     calificadores=[{"code": "lugar", "entity_id": "robles"}, {"code": "caracter", "valor": "interina"}]),
                _rel(t, "ana", "es tesorera de", "cofradia", cofr, calificadores=[{"code": "lugar", "entity_id": "sauce"}]),
                _rel(t, "ana", "es hermana de", "luz", "Pedro Vela cree que Ana Gil es hermana de Luz Gil",
                     modalidad="atribuida", atribucion={"tipo": "personaje", "hablante": "pedro"}, postura="cree"),
                _rel(t, "ana", "es hermana de", "luz", "Se rumorea que Ana Gil es hermana de Luz Gil",
                     modalidad="atribuida", atribucion={"tipo": "rumor"}, postura="rumorea"),
                _rel(t, "ana", "es socia de", "molino", "es socia del molino"),
                _rel(t, "ana", "trabaja en", "molino", "Ana Gil trabaja en el molino", ["está empleada en"]),
            ],
            "atributos": [], "eventos": [], "cronologia": [],
            "negativos": [{"tipo": "negacion", "descripcion": "Ana no es hermana de Luz",
                           "salida_erronea": ["ana", "es hermana de", "luz"], "pendientes": []}],
        }],
    }


def gold_ejemplo_1_1_0() -> dict:
    """Gold sintético para el lote congelado `knowledge_batch_basico.json` del contrato 1.1.0."""
    t = texto_ejemplo_1_1_0()
    return {
        "formato": "s9k-gold/1", "vault_id": "boveda-ejemplo", "particion": "calibracion", "ambito": "novela",
        "idioma": "es", "procedencia": {"anotador": {"tipo": "humano", "id": "caso-sintetico"}, "revisiones": []},
        "documentos": [{
            "documento": "ejemplo.txt", "sha256": sha(t), "modalidad": "texto",
            "fragmento": {"inicio": 0, "fin": len(t), "paginas": None, "exhaustivo": True, "muestreo": None},
            "entidades": [_ent(t, "clara", "Clara", "Persona", [("Clara", 0)]),
                          _ent(t, "consejo", "consejo", "Organización", [("consejo", 0)]),
                          _ent(t, "bruma", "Bruma", "Lugar", [("Bruma", 0)]),
                          _ent(t, "tomas", "Tomás", "Persona", [("Tomás", 0)])],
            "relaciones": [
                _rel(t, "clara", "abandona", "consejo", "Clara dejó el consejo", ["deja"]),
                _rel(t, "clara", "se traslada a", "bruma", "Clara dejó el consejo para instalarse en Bruma"),
                _rel(t, "clara", "es miembro de", "consejo", "ella nunca fue consejera.", polaridad="negativa",
                     modalidad="atribuida"),
                _rel(t, "tomas", "conoce a", "clara", "Según Tomás, ella"),
            ],
            "atributos": [{"sujeto": "clara", "atributo": "cargo", "valor": "consejera", "unidad": None,
                           "peso": "obligatorio", "evidencia": _evid(t, "consejera"), "pendientes": []}],
            "eventos": [{"id": "abandono", "descripcion": "abandono del consejo por Clara",
                         "participantes": ["clara", "consejo"], "lugar": None, "tiempo": "1643",
                         "tiempo_normalizado": "1643", "peso": "obligatorio",
                         "evidencia": _evid(t, "En 1643, Clara dejó el consejo"), "pendientes": []}],
            "cronologia": [],
            "negativos": [{"tipo": "negacion", "descripcion": "Clara no se traslada al consejo",
                           "salida_erronea": ["clara", "se traslada a", "consejo"], "pendientes": []}],
        }],
    }


def _json_1_1_0(nombre: str) -> dict:
    return json.loads((DATOS_1_1_0 / nombre).read_text(encoding="utf-8"))


def texto_ejemplo_1_1_0() -> str:
    return _json_1_1_0("source_chunk_texto.json")["text"]


def lote_ejemplo_1_1_0() -> KnowledgeBatch:
    return KnowledgeBatch.model_validate(_json_1_1_0("knowledge_batch_basico.json"))


def chunk_ejemplo_1_1_0() -> SourceChunk:
    return SourceChunk.model_validate(_json_1_1_0("source_chunk_texto.json"))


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
                   auto=True, status="sustentado", evidencias=None, **v12):
        """`v12`: campos 1.2.0 de la afirmación (vigencia, qualifiers, attribution) tal cual el contrato."""
        cid = self.id("clm", clave)
        ev = evidencias if evidencias is not None else ([self.evidencia(cita)] if cita else [])
        c = {"claim_id": cid, "subject_id": self.id("ent", s),
             "predicate": {"code": codigo, "label_es": etiqueta}, "predicate_original": etiqueta,
             "polarity": polaridad, "evidence_ids": ev, "decision": _decision(auto, status)}
        if o is not None:
            c["object_entity_id"] = self.id("ent", o)
        else:
            c["object_value"] = valor
        c.update(v12)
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

    def datos(self, outcome="completo", schema_version="1.0.0", ambito=None, lote="b") -> dict:
        """`ambito`: AmbitoRef del contrato 1.2.0 (dict) o None (raíz de la bóveda)."""
        d = copy.deepcopy(self.d)
        if ambito is not None:
            d["ambito"] = ambito
        return {"schema_version": schema_version, "batch_id": derive_id("bat", self.vault, lote),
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


def lote_correcto(omitir: frozenset[str] = frozenset(), vault: str = "boveda-prueba") -> Lote:
    """Lote que reproduce exactamente gold_a(). `omitir` quita afirmaciones por clave."""
    L = Lote(vault=vault)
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


def ambito_partida(vault: str = "boveda-prueba") -> dict:
    """AmbitoRef de una partida colgada de la raíz de la bóveda."""
    return {"ambito_id": derive_id("amb", vault, "partida-1"), "nivel": "partida", "cadena": [ambito_raiz(vault)]}


def lote_c(omitir: frozenset[str] = frozenset()) -> Lote:
    """Lote que reproduce exactamente gold_c(). `omitir` quita afirmaciones por clave."""
    t = TEXTO_C
    L = Lote(texto=t, nombre="doc-c.txt")
    L.entidad("ana", "Ana Gil", "persona", [("Ana Gil", 0), ("Ana Gil", 1)])
    for clave, et, tipo in (("luz", "Luz Gil", "persona"), ("pedro", "Pedro Vela", "persona"),
                            ("robles", "Robles", "lugar"), ("sauce", "Sauce", "lugar"),
                            ("molino", "molino", "lugar")):
        L.entidad(clave, et, tipo, [(et, 0)])
    L.entidad("cofradia", "cofradía", "organizacion", [("cofradía", 0)], tipo_label="organización")
    cofr = "Ana Gil es tesorera interina de la cofradía en Robles y tesorera de la cofradía en Sauce"
    afs = {
        "alc1": ("es_alcaldesa_de", "es alcaldesa de", "robles", "Ana Gil fue alcaldesa de Robles",
                 {"vigencia": vig("1990", "1995")}),
        "alc2": ("es_alcaldesa_de", "es alcaldesa de", "robles", "Ana Gil fue alcaldesa de Robles",
                 {"vigencia": vig("2001", "2004")}),
        "tes1": ("es_tesorera_de", "es tesorera de", "cofradia", cofr, {"qualifiers": [
            calificador("lugar", L.id("ent", "robles")), calificador("caracter", valor="interina")]}),
        "tes2": ("es_tesorera_de", "es tesorera de", "cofradia", cofr,
                 {"qualifiers": [calificador("lugar", L.id("ent", "sauce"))]}),
        "cree": ("es_hermana_de", "es hermana de", "luz", "Pedro Vela cree que Ana Gil es hermana de Luz Gil",
                 {"attribution": {"kind": "personaje", "speaker_entity_id": L.id("ent", "pedro"), "stance": "cree"}}),
        "rumor": ("es_hermana_de", "es hermana de", "luz", "Se rumorea que Ana Gil es hermana de Luz Gil",
                  {"attribution": {"kind": "rumor", "stance": "rumorea"}}),
        "socia": ("es_socia_de", "es socia de", "molino", "es socia del molino", {}),
        "trabaja": ("trabaja_en", "trabaja en", "molino", "Ana Gil trabaja en el molino", {}),
    }
    for clave, (cod, et, o, cita, extra) in afs.items():
        if clave not in omitir:
            L.afirmacion(clave, "ana", cod, et, o=o, cita=cita, **extra)
    return L


def calificador(code: str, entity_id: str | None = None, valor: str | None = None) -> dict:
    if entity_id is not None:
        return {"code": code, "label_es": code, "entity_id": entity_id}
    return {"code": code, "label_es": code, "value": {"kind": "texto", "original_text": valor}}
