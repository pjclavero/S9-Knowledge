"""Etapa 1 — Stanza: menciones, entidades NER y cadenas de correferencia (especificación §3).

Se usa la API pública de Stanza 1.15.1 (`stanza.Pipeline`, `Document`,
`CorefChain`, `CorefMention`). Lo propio es solo la conversión a coordenadas
del documento y la conservación de todas las menciones:

- toda entidad NER se conserva, participe o no en una cadena o relación;
- las cadenas son hipótesis locales: no son identidades ni probabilidades;
- los índices de `CorefMention` son de palabra, base cero y fin exclusivo,
  sobre `sentence.words`; los caracteres se toman de la palabra o, si es parte
  de un token multipalabra sin posiciones propias, del token real (sin
  fabricar caracteres; se marca `token_multipalabra`);
- la anáfora cero (índices en tupla) se guarda como inferencia interna, sin
  mención literal.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from s9k_contrato.comun import Etiqueta
from s9k_contrato.fuente import SourceChunk

#: Procesadores de la especificación §3.1. `mwt` solo donde el idioma lo usa.
PROCESADORES_BASE = ("tokenize", "pos", "lemma", "depparse", "ner", "coref")
IDIOMAS_CON_MWT = frozenset({"es", "fr", "en"})  # «mwt» figura en los paquetes por defecto de los tres (resources 1.15.0)
#: Paquete de correferencia de Stanza 1.15.1 (`optional_coref` en default_packages.py).
PAQUETE_COREF = "udcoref_xlm-roberta-lora"
IDIOMAS_VERIFICADOS = frozenset({"es", "fr", "en"})

#: Categorías NER de los modelos de Stanza -> etiqueta genérica castellana.
#: Es el mapeo de las etiquetas de la biblioteca, no una ontología de obra.
#: Las categorías numéricas o temporales no son entidades: se cuentan y se omiten.
_NER_A_TIPO: dict[str, tuple[str, str] | None] = {
    "PER": ("persona", "persona"), "PERSON": ("persona", "persona"),
    "LOC": ("lugar", "lugar"), "GPE": ("lugar", "lugar"), "FAC": ("instalacion", "instalación"),
    "ORG": ("organizacion", "organización"), "NORP": ("colectivo", "colectivo o grupo"),
    "MISC": ("otra_entidad", "otra entidad"), "PRODUCT": ("objeto", "objeto o producto"),
    "EVENT": ("acontecimiento", "acontecimiento"), "WORK_OF_ART": ("obra", "obra"),
    "LAW": ("norma", "norma"), "LANGUAGE": ("lengua", "lengua"),
    "DATE": None, "TIME": None, "MONEY": None, "PERCENT": None,
    "QUANTITY": None, "ORDINAL": None, "CARDINAL": None,
}

_PRONOMBRES_POS = frozenset({"PRON", "DET"})


def tipo_ner(etiqueta: str) -> Etiqueta | None:
    par = _NER_A_TIPO.get(etiqueta.upper())
    if par is None:
        if etiqueta.upper() in _NER_A_TIPO:
            return None
        return Etiqueta(code="otra_entidad", label_es="otra entidad")
    return Etiqueta(code=par[0], label_es=par[1])


def es_tipo_no_entidad(etiqueta: str) -> bool:
    return etiqueta.upper() in _NER_A_TIPO and _NER_A_TIPO[etiqueta.upper()] is None


@dataclass
class MentionCandidate:
    """Mención interna (no es DTO del contrato). Posiciones locales a chunk.text."""

    chunk_id: str
    inicio: int
    fin: int
    texto: str
    origen: set[str]                       # {"ner", "coref", "le_entidad", "le_alias", "le_extremo"}
    tipo_ner: str | None = None            # etiqueta de Stanza, si viene de NER
    tipo_le: str | None = None             # tipo castellano propuesto por LangExtract
    cadena: str | None = None              # clave local de la cadena de Stanza
    frase: int | None = None
    pronominal: bool = False
    token_multipalabra: bool = False

    @property
    def clave(self) -> tuple[str, int, int]:
        return (self.chunk_id, self.inicio, self.fin)


@dataclass
class CorefCandidate:
    clave: str                             # f"{chunk_id}#{index}" — local, nunca un id canónico
    menciones: list[tuple[str, int, int]]
    representativo: str
    ceros: list[tuple[int, Any]] = field(default_factory=list)  # (frase, id de nodo vacío)


@dataclass
class ResultadoStanza:
    menciones: list[MentionCandidate] = field(default_factory=list)
    cadenas: list[CorefCandidate] = field(default_factory=list)
    frases: list[tuple[int, int]] = field(default_factory=list)     # límites locales de frase
    degradaciones: list[str] = field(default_factory=list)
    omitidas_no_entidad: int = 0
    palabras: int = 0
    segundos: float = 0.0


def _limites_palabra(sentence, word) -> tuple[int | None, int | None, bool]:
    """Caracteres de una palabra; si es parte de un token multipalabra sin
    posiciones propias, los del token (marcando la imprecisión)."""
    if word.start_char is not None and word.end_char is not None:
        return word.start_char, word.end_char, False
    token = getattr(word, "parent", None)
    if token is not None and token.start_char is not None:
        return token.start_char, token.end_char, True
    return None, None, False


def convertir_documento(doc, chunk: SourceChunk) -> ResultadoStanza:
    """Convierte un `stanza.Document` analizado sobre `chunk.text` íntegro."""
    r = ResultadoStanza()
    texto = chunk.text
    por_clave: dict[tuple[str, int, int], MentionCandidate] = {}

    def registrar(ini: int, fin: int, origen: str, **kw) -> MentionCandidate | None:
        if not (0 <= ini < fin <= len(texto)):
            r.degradaciones.append("posicion_fuera_de_fragmento")
            return None
        clave = (chunk.chunk_id, ini, fin)
        m = por_clave.get(clave)
        if m is None:
            m = MentionCandidate(chunk.chunk_id, ini, fin, texto[ini:fin], {origen})
            por_clave[clave] = m
            r.menciones.append(m)
        else:
            m.origen.add(origen)
        for k, v in kw.items():
            if v is not None and v is not False:
                setattr(m, k, v)
        return m

    for i, s in enumerate(doc.sentences):
        if s.tokens and s.tokens[0].start_char is not None:
            r.frases.append((s.tokens[0].start_char, s.tokens[-1].end_char))
        r.palabras += len(s.words)

    for ent in doc.ents:
        if es_tipo_no_entidad(ent.type):
            r.omitidas_no_entidad += 1
            continue
        if ent.start_char is None or texto[ent.start_char:ent.end_char] != ent.text:
            r.degradaciones.append("entidad_ner_sin_anclaje")
            continue
        registrar(ent.start_char, ent.end_char, "ner", tipo_ner=ent.type)

    for chain in doc.coref or []:
        clave_cadena = f"{chunk.chunk_id}#{chain.index}"
        cand = CorefCandidate(clave_cadena, [], chain.representative_text)
        for men in chain.mentions:
            sent = doc.sentences[men.sentence]
            if isinstance(men.start_word, tuple):
                cand.ceros.append((men.sentence, men.start_word))   # anáfora cero: sin texto literal
                continue
            palabras = sent.words[men.start_word:men.end_word]
            if not palabras:
                r.degradaciones.append("mencion_coref_vacia")
                continue
            ini, _, mwt_i = _limites_palabra(sent, palabras[0])
            _, fin, mwt_f = _limites_palabra(sent, palabras[-1])
            if ini is None or fin is None:
                r.degradaciones.append("mencion_coref_sin_posiciones")
                continue
            pronominal = len(palabras) == 1 and (palabras[0].upos in _PRONOMBRES_POS)
            m = registrar(ini, fin, "coref", cadena=clave_cadena, frase=men.sentence,
                          pronominal=pronominal, token_multipalabra=mwt_i or mwt_f)
            if m is not None:
                cand.menciones.append(m.clave)
        if cand.menciones or cand.ceros:
            r.cadenas.append(cand)
    return r


def procesadores_para(idioma: str, correferencia: bool = True) -> dict[str, str]:
    """Procesadores por idioma. Paquetes por defecto de la versión fijada,
    salvo coref, que es opcional en Stanza y se pide explícitamente."""
    base = idioma.split("-")[0]
    procs = {p: "default" for p in PROCESADORES_BASE if p != "coref"}
    if correferencia:
        procs["coref"] = PAQUETE_COREF
    if base in IDIOMAS_CON_MWT:
        procs["mwt"] = "default"
    return procs


class AnalizadorStanza:
    """Carga una `stanza.Pipeline` por idioma, una sola vez, sin descargas.

    `download_method=None` hace que Stanza no descargue modelos ni
    `resources.json`, y que su caché de transformers use `local_files_only`.
    Además el proceso debe ejecutarse con `HF_HUB_OFFLINE=1`.

    Sin correferencia (no pedida, o su modelo no carga: p. ej. falta el modelo
    base del adaptador LoRA) se analiza con el resto de procesadores y cada
    fragmento registra la degradación `correferencia_no_disponible` (§3.3).
    """

    def __init__(self, dir_modelos: str | Path, hilos: int | None = None, correferencia: bool = True):
        self.dir_modelos = str(dir_modelos)
        self.hilos = hilos
        self.correferencia = correferencia
        self._pipelines: dict[str, Any] = {}
        self.sin_coref: dict[str, str] = {}        # idioma -> motivo
        self.carga_segundos: dict[str, float] = {}

    def _crear(self, base: str, coref: bool):
        import stanza  # import diferido: el CI no carga modelos
        # package=None: solo los procesadores pedidos (con "default" Stanza añade los del paquete completo)
        return stanza.Pipeline(lang=base, dir=self.dir_modelos, package=None, processors=procesadores_para(base, coref),
                               use_gpu=False, download_method=None, logging_level="WARN")

    def _pipeline(self, idioma: str):
        base = idioma.split("-")[0]
        if base not in self._pipelines:
            import torch
            if self.hilos:
                torch.set_num_threads(self.hilos)
            t = time.monotonic()
            if self.correferencia:
                try:
                    self._pipelines[base] = self._crear(base, True)
                except Exception as e:  # p. ej. modelo base no autorizado/ausente
                    self.sin_coref[base] = type(e).__name__
            else:
                self.sin_coref[base] = "no_solicitada"
            if base not in self._pipelines:
                self._pipelines[base] = self._crear(base, False)
            self.carga_segundos[base] = time.monotonic() - t
        return self._pipelines[base]

    def analizar(self, chunk: SourceChunk) -> ResultadoStanza:
        base = chunk.language.split("-")[0]
        t = time.monotonic()
        doc = self._pipeline(base)(chunk.text)
        r = convertir_documento(doc, chunk)
        if base in self.sin_coref:
            r.degradaciones.append(f"correferencia_no_disponible:{self.sin_coref[base]}")
        if base not in IDIOMAS_VERIFICADOS:
            r.degradaciones.append("idioma_no_verificado")
        r.segundos = time.monotonic() - t
        return r
