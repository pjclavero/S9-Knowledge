"""Fábricas de prueba sin modelos: `stanza.Document` construido con su API pública,
proveedor generativo y verificador simulados y búsqueda de candidatos en memoria.

Los textos son inventados y neutrales. Nada de esto mide calidad semántica:
solo protege invariantes (PLAN_DE_PRUEBAS §1).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from stanza.models.common.doc import Document
from stanza.models.coref.coref_chain import CorefChain, CorefMention

from s9k_contrato.comun import ModelRef, PrivacyClass, Usage
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import config_id, derive_id, sha256_de
from s9k_contrato.motor import EngineContext, EngineSettings
from s9k_contrato.proveedores import FinishReason, GenerationResult

from s9k_engine import MotorIntegrado
from s9k_engine.stanza_adapter import convertir_documento, convertir_ventana

VAULT = "boveda-prueba"
RUN = derive_id("run", VAULT, "r")
JOB = derive_id("job", VAULT, "j")
DOC = derive_id("doc", VAULT, "documento")


def fragmento(texto: str, *, seq: int = 0, inicio: int = 0, idioma: str = "es",
              privacidad: PrivacyClass = PrivacyClass.privado, vault: str = VAULT) -> SourceChunk:
    doc = derive_id("doc", vault, "documento")
    return SourceChunk(
        schema_version="1.0.0", vault_id=vault, document_id=doc, source_hash=sha256_de(b"documento"),
        document_revision=1, source_ref={"vault_path": "textos/documento.txt", "mime_type": "text/plain"},
        privacy=privacidad, chunk_id=derive_id("chk", vault, "documento", str(seq)), sequence=seq,
        chunking_version="prueba-1", text=texto, language=idioma, char_start=inicio,
        char_end=inicio + len(texto), offset_map=[{"chunk_start": 0, "chunk_end": len(texto), "page": None}],
        source_kind="text", run_id=derive_id("run", vault, "r"), job_id=derive_id("job", vault, "j"),
        config_snapshot_id=config_id("prueba"), created_at=datetime(2026, 12, 19, tzinfo=timezone.utc))


# ------------------------------------------------------------------ Stanza sin modelo
_TOKEN = re.compile(r"\w+|[^\w\s]")


def documento_stanza(texto: str, entidades=(), cadenas=(), pronombres=(), mwt: dict[str, tuple[str, str]] | None = None,
                     verbos=(), arbol: dict | None = None, upos: dict | None = None, posesivos=(),
                     feats: dict | None = None, lemas: dict | None = None):
    """Document de Stanza a partir de tokens del texto.

    - entidades: [(literal, tipo, n-ésima aparición)] -> etiquetas BIOES en los tokens;
    - cadenas: [[literal o (literal, n), ...]] -> CorefChain con índices de palabra;
    - pronombres: literales cuyo upos es PRON; verbos: literales cuyo upos es VERB;
    - mwt: token -> (palabra1, palabra2), sin posiciones de carácter propias;
    - arbol: {palabra o (palabra, n): (núcleo o (núcleo, n), deprel)}; si se da, el resto
      de palabras cuelga de la raíz (head 0). Sin árbol, las palabras no tienen head.
    """
    mwt = mwt or {}
    upos = upos or {}
    feats = feats or {}

    def pos(lit, n=0):
        i = -1
        for _ in range(n + 1):
            i = texto.index(lit, i + 1)
        return i, i + len(lit)

    spans = {pos(l, n): t for l, t, n in [(e[0], e[1], e[2] if len(e) > 2 else 0) for e in entidades]}
    frases, actual = [], []
    for m in _TOKEN.finditer(texto):
        actual.append((m.start(), m.end(), m.group()))
        if m.group() == ".":
            frases.append(actual)
            actual = []
    if actual:
        frases.append(actual)

    def etiqueta(s, e):
        for (a, b), t in spans.items():
            if a <= s and e <= b:
                toks = [x for x in _TOKEN.finditer(texto[a:b])]
                if len(toks) == 1:
                    return f"S-{t}"
                if s == a:
                    return f"B-{t}"
                if e == b:
                    return f"E-{t}"
                return f"I-{t}"
        return "O"

    oraciones, mapa_palabras = [], []
    for fr in frases:
        filas, wid, palabras = [], 1, []
        for s, e, t in fr:
            if t in mwt:
                w1, w2 = mwt[t]
                filas.append({"id": (wid, wid + 1), "text": t, "start_char": s, "end_char": e, "ner": etiqueta(s, e)})
                filas.append({"id": wid, "text": w1, "upos": "ADP"})
                filas.append({"id": wid + 1, "text": w2, "upos": "DET"})
                palabras += [(s, e), (s, e)]
                wid += 2
            else:
                filas.append({"id": wid, "text": t, "start_char": s, "end_char": e, "ner": etiqueta(s, e),
                              "upos": upos.get(t) or ("PRON" if t in pronombres else "VERB" if t in verbos
                                                      else "PROPN" if t[:1].isupper() else "NOUN")})
                if t in posesivos:
                    filas[-1]["upos"], filas[-1]["feats"] = "DET", "Number=Sing|Poss=Yes"
                if t in feats:
                    filas[-1]["feats"] = feats[t]
                if lemas and t in lemas:
                    filas[-1]["lemma"] = lemas[t]
                palabras.append((s, e))
                wid += 1
        oraciones.append(filas)
        mapa_palabras.append(palabras)
    if arbol is not None:
        visto: dict[str, int] = {}
        donde = {}
        for si, filas in enumerate(oraciones):
            for f in filas:
                if isinstance(f["id"], int):
                    n = visto.get(f["text"], 0)
                    visto[f["text"]] = n + 1
                    donde[(f["text"], n)] = (si, f)
                    f["head"], f["deprel"] = 0, "root"
        for dep, (nucleo, rel) in arbol.items():
            dep = dep if isinstance(dep, tuple) else (dep, 0)
            nucleo = nucleo if isinstance(nucleo, tuple) else (nucleo, 0)
            si, f = donde[dep]
            sj, g = donde[nucleo]
            assert si == sj, "núcleo en otra frase"
            f["head"], f["deprel"] = g["id"], rel
    doc = Document(oraciones, text=texto)

    def palabra_mencion(lit, n=0):
        a, b = pos(lit, n)
        for si, pal in enumerate(mapa_palabras):
            idx = [i for i, (s, e) in enumerate(pal) if a <= s and e <= b]
            if idx:
                return CorefMention(si, idx[0], idx[-1] + 1)
        raise ValueError(lit)

    chains = []
    for i, c in enumerate(cadenas):
        ms = [palabra_mencion(*(x if isinstance(x, tuple) else (x,))) for x in c]
        chains.append(CorefChain(i, ms, c[0] if isinstance(c[0], str) else c[0][0], 0))
    doc.coref = chains
    return doc


@dataclass
class AnalizadorFalso:
    """Sustituye a la carga del Pipeline: devuelve el Document preparado por fragmento."""

    documentos: dict[str, Document] = field(default_factory=dict)

    llamadas: int = 0

    def analizar(self, chunk):
        return self.analizar_ventana([chunk])[chunk.chunk_id]

    def analizar_ventana(self, chunks):
        """Como `AnalizadorStanza.analizar_ventana`: el Document de la ventana se busca
        por el primer fragmento (o se construye sobre el texto contiguo)."""
        self.llamadas += 1
        texto = "".join(c.text for c in chunks)
        doc = self.documentos.get(chunks[0].chunk_id) or documento_stanza(texto)
        tramos, off = [], 0
        for c in chunks:
            tramos.append((c, off))
            off += len(c.text)
        return convertir_ventana(doc, tramos)


# ------------------------------------------------------------------ proveedores simulados
def respuesta_le(extracciones: list[tuple[str, str, dict]]) -> str:
    """Salida en el formato que pide el motor a LangExtract: {"extractions": [{clase: texto, clase_: {...}}]}
    (sufijo de atributos corto de la ronda 4)."""
    filas = [{c: t, f"{c}_": a} for c, t, a in extracciones]
    return "```json\n" + json.dumps({"extractions": filas}, ensure_ascii=False) + "\n```"


def resultado(texto: str, fin: FinishReason = FinishReason.stop, parsed=None) -> GenerationResult:
    return GenerationResult(text=texto, parsed=parsed, finish_reason=fin,
                            model=ModelRef(provider_id="simulado", capability="generacion", model="simulado-1"),
                            usage=Usage(calls=1, prompt_tokens=10, completion_tokens=5))


class GeneradorFalso:
    """Respuesta de la llamada única de extracción (ER): `e` (entidades y alias) y `r` (hechos) en
    la misma respuesta, como las devolvería el modelo. Una respuesta preparada como función o como
    resultado (fallos, truncados) se toma tal cual, la primera que lo sea."""

    def __init__(self, e=None, r=None):
        self.e, self.r = e if e is not None else [], r if r is not None else []
        self.peticiones = []

    def generate(self, req):
        self.peticiones.append(req)
        for parte in (self.e, self.r):
            if callable(parte):
                return parte(req)
            if isinstance(parte, GenerationResult):
                return parte
        return resultado(respuesta_le(list(self.e) + list(self.r)))


class VerificadorFalso:
    """Responde por id. `decidir(elemento_json) -> veredicto o None (omitir)`."""

    def __init__(self, decidir=lambda e: "sustenta", identidad=lambda e: "insuficiente"):
        self.decidir, self.identidad = decidir, identidad
        self.peticiones = []

    def generate(self, req):
        self.peticiones.append(req)
        es_id = "verificador de identidad" in (req.system or "")
        carga = json.loads(req.prompt)
        citas = carga.get("citas", {})
        filas = {}
        for e in carga["elementos"]:
            # Las citas van por número (compartidas en la petición): se resuelven al texto.
            e = {**e, "citas": [citas.get(c, c) for c in e["citas"]],
                 **({"citas_candidata": [citas.get(c, c) for c in e["citas_candidata"]]} if "citas_candidata" in e else {})}
            v = (self.identidad if es_id else self.decidir)(e)
            if v is not None:
                filas[e["id"]] = v
        return GenerationResult(text=json.dumps(filas), finish_reason=FinishReason.stop,
                                model=ModelRef(provider_id="simulado", capability="verificacion", model="verif-1"),
                                usage=Usage(calls=1))


@dataclass
class Proveedores:
    generation: object
    verification: object = None
    embeddings: object = None
    vision: object = None
    reranker: object = None


class BusquedaFalsa:
    def __init__(self, candidatos=()):
        self.candidatos = list(candidatos)
        self.perfiles = []

    def find(self, vault_id, names, limit=10, *, alcance=None):
        return []

    def get(self, vault_id, entity_ids, *, alcance=None):
        return [c for c in self.candidatos if c.entity_id in entity_ids]

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        self.perfiles.append(profile)
        return [c for c in self.candidatos if c.preferred_label == profile.name
                or any(a.text == profile.name for a in c.aliases)][:limit]


def contexto(generador, verificador=None, busqueda=None, plazo=7200.0) -> EngineContext:
    return EngineContext(vault_id=VAULT, run_id=RUN, job_id=JOB, config_snapshot_id=config_id("prueba"),
                         deadline_seconds=plazo, providers=Proveedores(generador, verificador),
                         lookup=busqueda or BusquedaFalsa(), settings=EngineSettings())


def ejecutar(chunks, generador, verificador=None, busqueda=None, documentos=None, plazo=7200.0, motor=None):
    motor = motor or MotorIntegrado(analizador=AnalizadorFalso(documentos or {}))
    return motor.process(chunks, contexto(generador, verificador, busqueda, plazo))
