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
- sujeto omitido (pro-drop): el modelo de correferencia de Stanza 1.15.1 para
  castellano marca el **verbo** como miembro de la cadena (medido con los
  recursos reales: «Fue», «procuraba», «formó»…), y en otros casos crea un
  nodo vacío (índices en tupla). Ninguno de los dos es una mención con texto:
  se guardan como `CeroAnafora`, una inferencia interna anclada a la palabra
  verbal real, que solo sirve como evidencia contextual;
- una mención de cadena que no es nominal (p. ej. un adverbio) se descarta y
  se cuenta: no se convierte en mención de entidad.

Ventana lingüística (§2.1): varios fragmentos contiguos del mismo documento,
revisión e idioma pueden analizarse juntos para conservar la correferencia,
con un mapa explícito de cada tramo a su fragmento (solo si son contiguos de
verdad: el texto de la ventana es el del documento, no una concatenación
artificial). Las menciones que cruzan un límite de fragmento se descartan.
El tamaño máximo de ventana se fija por medición (informe B02.4, ronda 2).
"""
from __future__ import annotations

import gc
import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from s9k_contrato.comun import Etiqueta, ModelRef
from s9k_contrato.fuente import SourceChunk

#: Versión de la conversión Document -> ResultadoStanza. Un análisis precalculado
#: (fase 1, `analisis.py`) solo se usa con la misma versión: si cambia la conversión,
#: se rehace el análisis.
VERSION_CONVERSION = "conv-1"

#: Procesadores de la especificación §3.1. `mwt` solo donde el idioma lo usa.
PROCESADORES_BASE = ("tokenize", "pos", "lemma", "depparse", "ner", "coref")
IDIOMAS_CON_MWT = frozenset({"es", "fr", "en"})  # «mwt» figura en los paquetes por defecto de los tres (resources 1.15.0)
#: Paquete de correferencia de Stanza 1.15.1 (`optional_coref` en default_packages.py).
PAQUETE_COREF = "udcoref_xlm-roberta-lora"
MODELO_BASE_COREF = "FacebookAI/xlm-roberta-large"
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
_NOMINALES_POS = frozenset({"NOUN", "PROPN", "PRON", "DET", "NUM", "X", "SYM"})
_VERBALES_POS = frozenset({"VERB", "AUX"})
#: Un tramo de cadena más largo que esto y con un verbo es una cláusula (medido en
#: calibración: «don Quijote de la Mancha, con que, a su parecer, declaraba…»).
MAX_PALABRAS_MENCION = 8
#: Dependientes del núcleo que nombran al mismo referente («la capitana Irene Valdés»).
#: `nmod` no: «el rey de Castilla» no es Castilla.
_DEP_APOSICION = frozenset({"appos", "flat", "flat:name", "compound"})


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
    nucleo: tuple[int, int] | None = None  # caracteres del núcleo sintáctico (solo menciones de cadena)
    no_entidad: str | None = None          # motivo por el que el tramo no puede anclar una entidad
    aposiciones: list[tuple[int, int]] = field(default_factory=list)  # palabras en aposición al núcleo
    descrita: bool = False                 # nombre común con artículo definido que hace de nombre («renard»)

    @property
    def clave(self) -> tuple[str, int, int]:
        return (self.chunk_id, self.inicio, self.fin)


@dataclass
class CeroAnafora:
    """Sujeto omitido o nodo vacío de una cadena: inferencia interna, nunca una mención.

    `verbo_*` son las posiciones locales de la palabra verbal real a la que se
    ata (None si Stanza no da una palabra localizable). No hay texto inventado.
    """

    chunk_id: str
    cadena: str
    frase: int
    verbo_inicio: int | None
    verbo_fin: int | None
    origen: str                            # "verbo_en_cadena" | "nodo_vacio"


@dataclass
class CorefCandidate:
    clave: str                             # f"{chunk_id}#{index}" — local, nunca un id canónico
    menciones: list[tuple[str, int, int]]
    representativo: str
    ceros: list[CeroAnafora] = field(default_factory=list)


@dataclass
class ResultadoStanza:
    menciones: list[MentionCandidate] = field(default_factory=list)
    cadenas: list[CorefCandidate] = field(default_factory=list)    # todas las de la ventana
    ceros: list[CeroAnafora] = field(default_factory=list)          # solo las de este fragmento
    frases: list[tuple[int, int]] = field(default_factory=list)     # límites locales de frase
    degradaciones: list[str] = field(default_factory=list)
    descartes: Counter = field(default_factory=Counter)
    omitidas_no_entidad: int = 0
    palabras: int = 0
    segundos: float = 0.0
    ventana: tuple[str, ...] = ()                                   # chunk_ids analizados juntos
    #: Palabras del fragmento (posiciones locales). Sirven para decidir si un tramo
    #: puede ser una entidad (cargo, gentilicio, atributo o descripción no lo son).
    palabras_pos: list[Palabra] = field(default_factory=list)


# ---------------------------------------------------------------- conversión
@dataclass(frozen=True)
class Palabra:
    inicio: int
    fin: int
    upos: str | None
    posesivo: bool = False
    deprel: str | None = None
    copula: bool = False                     # tiene un dependiente `cop`: es predicado nominal
    nucleo: tuple[int, int] | None = None    # caracteres de su núcleo sintáctico (mismo fragmento)
    #: Rasgos morfológicos UD tal como los da Stanza («Mood=Ind|Tense=Past…») y lema.
    #: Los usa la verificación por regla (`regla_sintactica`): negación, modo, tiempo.
    feats: str | None = None
    lemma: str | None = None

    def rasgo(self, nombre: str) -> str | None:
        for par in (self.feats or "").split("|"):
            k, _, v = par.partition("=")
            if k == nombre:
                return v
        return None


def _limites_palabra(word) -> tuple[int | None, int | None, bool]:
    """Caracteres de una palabra; si es parte de un token multipalabra sin
    posiciones propias, los del token (marcando la imprecisión)."""
    if word.start_char is not None and word.end_char is not None:
        return word.start_char, word.end_char, False
    token = getattr(word, "parent", None)
    if token is not None and token.start_char is not None:
        return token.start_char, token.end_char, True
    return None, None, False


def _nucleo(palabras) -> Any | None:
    """Palabra del tramo cuyo núcleo sintáctico queda fuera del tramo (None sin análisis)."""
    ids = {w.id for w in palabras}
    if any(getattr(w, "head", None) is None for w in palabras):
        return None
    for w in palabras:
        if w.head == 0 or w.head not in ids:
            return w
    return None


def _tiene_sujeto(sentence, verbo) -> bool | None:
    if getattr(verbo, "head", None) is None:
        return None
    return any(w.head == verbo.id and (w.deprel or "").split(":")[0] in ("nsubj", "csubj")
               for w in sentence.words)


class _Mapa:
    """Mapa explícito ventana -> (fragmento, posición local)."""

    def __init__(self, tramos: Sequence[tuple[SourceChunk, int]]):
        self.tramos = list(tramos)

    def local(self, ini: int, fin: int) -> tuple[SourceChunk, int, int] | None:
        for ch, off in self.tramos:
            if off <= ini and fin <= off + len(ch.text):
                return ch, ini - off, fin - off
        return None

    def recorte(self, ini: int, fin: int) -> list[tuple[SourceChunk, int, int]]:
        out = []
        for ch, off in self.tramos:
            a, b = max(ini, off), min(fin, off + len(ch.text))
            if a < b:
                out.append((ch, a - off, b - off))
        return out


def convertir_ventana(doc, tramos: Sequence[tuple[SourceChunk, int]]) -> dict[str, ResultadoStanza]:
    """Convierte un `stanza.Document` analizado sobre el texto de una ventana.

    `tramos`: (fragmento, desplazamiento del fragmento dentro de doc.text).
    Devuelve un `ResultadoStanza` por fragmento, con posiciones locales.
    """
    mapa = _Mapa(tramos)
    res = {ch.chunk_id: ResultadoStanza(ventana=tuple(c.chunk_id for c, _ in tramos)) for ch, _ in tramos}
    por_clave: dict[tuple[str, int, int], MentionCandidate] = {}
    primero = tramos[0][0].chunk_id

    def registrar(ini_v: int, fin_v: int, origen: str, **kw) -> MentionCandidate | None:
        loc = mapa.local(ini_v, fin_v)
        if loc is None:
            for r in res.values():
                r.descartes["mencion_cruza_fragmentos"] += 1
                break
            return None
        ch, ini, fin = loc
        r = res[ch.chunk_id]
        if ch.text[ini:fin] != doc.text[ini_v:fin_v]:
            r.degradaciones.append("posicion_no_coincide_con_fragmento")
            return None
        clave = (ch.chunk_id, ini, fin)
        m = por_clave.get(clave)
        if m is None:
            m = MentionCandidate(ch.chunk_id, ini, fin, ch.text[ini:fin], {origen})
            por_clave[clave] = m
            r.menciones.append(m)
        else:
            m.origen.add(origen)
        for k, v in kw.items():
            if v is not None and v is not False and v != []:
                if k in ("nucleo",):
                    v = (v[0] - (ini_v - ini), v[1] - (ini_v - ini))
                elif k == "aposiciones":
                    v = [(a - (ini_v - ini), b - (ini_v - ini)) for a, b in v]
                setattr(m, k, v)
        return m

    for s in doc.sentences:
        por_id = {w.id: w for w in s.words}
        con_cop = {w.head for w in s.words if (getattr(w, "deprel", None) or "") == "cop"}
        for w in s.words:
            a, b, _ = _limites_palabra(w)
            if a is None:
                continue
            loc = mapa.local(a, b)
            if not loc:
                continue
            h = por_id.get(getattr(w, "head", None) or 0)
            hl = None
            if h is not None:
                ha, hb, _ = _limites_palabra(h)
                hloc = mapa.local(ha, hb) if ha is not None else None
                hl = (hloc[1], hloc[2]) if hloc and hloc[0].chunk_id == loc[0].chunk_id else None
            res[loc[0].chunk_id].palabras_pos.append(Palabra(
                loc[1], loc[2], w.upos, "Poss=Yes" in (getattr(w, "feats", None) or ""),
                getattr(w, "deprel", None), w.id in con_cop, hl, getattr(w, "feats", None) or None,
                getattr(w, "lemma", None) or None))
        if s.tokens and s.tokens[0].start_char is not None:
            for ch, a, b in mapa.recorte(s.tokens[0].start_char, s.tokens[-1].end_char):
                res[ch.chunk_id].frases.append((a, b))
        if s.tokens and s.tokens[0].start_char is not None:
            loc = mapa.recorte(s.tokens[0].start_char, s.tokens[0].end_char)
            if loc:
                res[loc[0][0].chunk_id].palabras += len(s.words)

    for ent in doc.ents:
        if es_tipo_no_entidad(ent.type):
            loc = mapa.recorte(ent.start_char, ent.end_char)
            if loc:
                res[loc[0][0].chunk_id].omitidas_no_entidad += 1
            continue
        if ent.start_char is None or doc.text[ent.start_char:ent.end_char] != ent.text:
            res[primero].degradaciones.append("entidad_ner_sin_anclaje")
            continue
        registrar(ent.start_char, ent.end_char, "ner", tipo_ner=ent.type)

    for chain in doc.coref or []:
        clave_cadena = f"{primero}#{chain.index}"
        cand = CorefCandidate(clave_cadena, [], chain.representative_text)
        for men in chain.mentions:
            sent = doc.sentences[men.sentence]
            if isinstance(men.start_word, tuple):          # nodo vacío: se ata a la palabra siguiente, si existe
                i = men.start_word[0]
                verbo = sent.words[i] if 0 <= i < len(sent.words) else None
                cero = _cero(mapa, res, clave_cadena, men.sentence, verbo, "nodo_vacio")
                if cero:
                    cand.ceros.append(cero)
                continue
            palabras = sent.words[men.start_word:men.end_word]
            if not palabras:
                res[primero].degradaciones.append("mencion_coref_vacia")
                continue
            upos = [w.upos for w in palabras]
            if len(palabras) == 1 and upos[0] in _VERBALES_POS:
                con_sujeto = _tiene_sujeto(sent, palabras[0])
                if con_sujeto:
                    res[primero].descartes["verbo_con_sujeto_en_cadena"] += 1
                    continue
                cero = _cero(mapa, res, clave_cadena, men.sentence, palabras[0], "verbo_en_cadena")
                if cero:
                    cand.ceros.append(cero)
                continue
            if all(u is not None for u in upos) and not any(u in _NOMINALES_POS for u in upos):
                res[primero].descartes["mencion_coref_no_nominal"] += 1
                continue
            n = _nucleo(palabras) if len(palabras) > 1 else palabras[0]
            if n is not None and n.upos is not None and n.upos not in _NOMINALES_POS:
                res[primero].descartes["mencion_coref_no_nominal"] += 1   # p. ej. núcleo verbal o adverbial
                continue
            if len(palabras) > MAX_PALABRAS_MENCION and any(u in _VERBALES_POS for u in upos):
                res[primero].descartes["mencion_coref_clausula"] += 1     # cláusula entera, no una mención
                continue
            ini, _, mwt_i = _limites_palabra(palabras[0])
            _, fin, mwt_f = _limites_palabra(palabras[-1])
            if ini is None or fin is None:
                res[primero].degradaciones.append("mencion_coref_sin_posiciones")
                continue
            pronominal = all(u in _PRONOMBRES_POS for u in upos)
            nucleo, aposiciones = None, []
            if len(palabras) > 1:
                n = _nucleo(palabras)
                if n is not None:
                    ni, nf, _ = _limites_palabra(n)
                    if ni is not None:
                        nucleo = (ni, nf)
                        for w in palabras:
                            if w.head == n.id and (w.deprel or "") in _DEP_APOSICION:
                                a, b, _ = _limites_palabra(w)
                                if a is not None:
                                    aposiciones.append((a, b))
            m = registrar(ini, fin, "coref", cadena=clave_cadena, frase=men.sentence,
                          pronominal=pronominal, token_multipalabra=mwt_i or mwt_f,
                          nucleo=nucleo, aposiciones=aposiciones)
            if m is not None:
                cand.menciones.append(m.clave)
        if cand.menciones or cand.ceros:
            for r in res.values():
                r.cadenas.append(cand)
    for r in res.values():
        r.ceros = [c for cad in r.cadenas for c in cad.ceros if c.chunk_id in res and res[c.chunk_id] is r]
    return res


def _cero(mapa: _Mapa, res: dict[str, ResultadoStanza], cadena: str, frase: int, verbo, origen: str) -> CeroAnafora | None:
    if verbo is None:
        return None
    a, b, _ = _limites_palabra(verbo)
    if a is None:
        return None
    loc = mapa.local(a, b)
    if loc is None:
        return None
    ch, ini, fin = loc
    return CeroAnafora(ch.chunk_id, cadena, frase, ini, fin, origen)


def convertir_documento(doc, chunk: SourceChunk) -> ResultadoStanza:
    """Convierte un `stanza.Document` analizado sobre `chunk.text` íntegro."""
    return convertir_ventana(doc, [(chunk, 0)])[chunk.chunk_id]


# ---------------------------------------------------------------- ventanas
def contiguos(a: SourceChunk, b: SourceChunk) -> bool:
    """Dos fragmentos se pueden analizar juntos solo si el texto de la ventana
    es exactamente el del documento: mismo documento, revisión e idioma y sin hueco."""
    return (a.document_id == b.document_id and a.document_revision == b.document_revision
            and a.source_hash == b.source_hash and a.language == b.language
            and a.sequence + 1 == b.sequence and a.char_end == b.char_start)


def agrupar_ventanas(chunks: Sequence[SourceChunk], max_caracteres: int) -> list[list[SourceChunk]]:
    """Agrupa fragmentos textuales contiguos hasta `max_caracteres` (un fragmento
    mayor que el límite va solo: no se parte por detrás del motor)."""
    ventanas: list[list[SourceChunk]] = []
    for ch in chunks:
        if not ch.text:
            continue
        v = ventanas[-1] if ventanas else None
        if v and contiguos(v[-1], ch) and sum(len(c.text) for c in v) + len(ch.text) <= max_caracteres:
            v.append(ch)
        else:
            ventanas.append([ch])
    return ventanas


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


def rss_pico_mib() -> int | None:
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    except Exception:  # plataforma sin `resource`
        return None


def _devolver_memoria() -> None:
    """Tras liberar un Pipeline: recolector y, en Linux/glibc, devolver al sistema
    la memoria libre del montículo (no cambia resultados; reduce el residente)."""
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


class AnalizadorStanza:
    """Carga Pipelines de Stanza bajo demanda, sin descargas, y los reutiliza.

    - `download_method=None`: Stanza no descarga modelos ni `resources.json` y
      su caché de transformers usa `local_files_only`. El proceso debe correr
      además con `HF_HUB_OFFLINE=1`.
    - Un Pipeline por idioma, cargado la primera vez que se necesita y reutilizado
      en todos los fragmentos y lotes posteriores (nunca por párrafo).
    - Como mucho `max_idiomas_residentes` Pipelines a la vez (por defecto 1: con
      correferencia, uno ocupa ~4 GB medidos): al pedir otro idioma se libera el
      anterior. El motor agrupa los fragmentos por idioma para no alternar.
    - Sin correferencia (no pedida, o su modelo no carga) se analiza con el
      resto de procesadores y cada fragmento registra la degradación
      `correferencia_no_disponible` (§3.3).
    """

    def __init__(self, dir_modelos: str | Path, hilos: int | None = None, correferencia: bool = True,
                 max_idiomas_residentes: int = 1):
        self.dir_modelos = str(dir_modelos)
        self.hilos = hilos
        self.correferencia = correferencia
        self.max_idiomas_residentes = max(1, max_idiomas_residentes)
        self._pipelines: dict[str, Any] = {}
        self.sin_coref: dict[str, str] = {}        # idioma -> motivo
        self.carga_segundos: dict[str, float] = {}
        self.cargas: Counter = Counter()           # idioma -> veces cargado
        self.liberaciones: Counter = Counter()

    # -- ciclo de vida
    def _crear(self, base: str, coref: bool):
        import stanza  # import diferido: el CI no carga modelos
        # package=None: solo los procesadores pedidos (con "default" Stanza añade los del paquete completo)
        return stanza.Pipeline(lang=base, dir=self.dir_modelos, package=None, processors=procesadores_para(base, coref),
                               use_gpu=False, download_method=None, logging_level="WARN")

    def liberar(self, idioma: str | None = None) -> None:
        for base in ([idioma] if idioma else list(self._pipelines)):
            if self._pipelines.pop(base, None) is not None:
                self.liberaciones[base] += 1
        _devolver_memoria()

    def residentes(self) -> list[str]:
        return list(self._pipelines)

    def _pipeline(self, idioma: str):
        base = idioma.split("-")[0]
        if base not in self._pipelines:
            otros = [x for x in self._pipelines if x != base]
            while len(otros) >= self.max_idiomas_residentes:
                self.liberar(otros.pop(0))
            if self.hilos:
                import torch
                torch.set_num_threads(self.hilos)
            t = time.monotonic()
            self.sin_coref.pop(base, None)
            if self.correferencia:
                try:
                    self._pipelines[base] = self._crear(base, True)
                except Exception as e:  # p. ej. modelo base no autorizado/ausente
                    self.sin_coref[base] = type(e).__name__
                    _devolver_memoria()
            else:
                self.sin_coref[base] = "no_solicitada"
            if base not in self._pipelines:
                self._pipelines[base] = self._crear(base, False)
            self.carga_segundos[base] = time.monotonic() - t
            self.cargas[base] += 1
        return self._pipelines[base]

    # -- análisis
    def analizar_ventana(self, chunks: Sequence[SourceChunk]) -> dict[str, ResultadoStanza]:
        """Analiza fragmentos contiguos (ver `agrupar_ventanas`) en una sola llamada."""
        base = chunks[0].language.split("-")[0]
        tramos, off = [], 0
        for ch in chunks:
            tramos.append((ch, off))
            off += len(ch.text)
        texto = "".join(ch.text for ch in chunks)
        t = time.monotonic()
        doc = self._pipeline(base)(texto)
        res = convertir_ventana(doc, tramos)
        dt = time.monotonic() - t
        for r in res.values():
            if base in self.sin_coref:
                r.degradaciones.append(f"correferencia_no_disponible:{self.sin_coref[base]}")
            if base not in IDIOMAS_VERIFICADOS:
                r.degradaciones.append("idioma_no_verificado")
            r.segundos = dt
        return res

    def analizar(self, chunk: SourceChunk) -> ResultadoStanza:
        return self.analizar_ventana([chunk])[chunk.chunk_id]

    def modelos(self) -> list[ModelRef]:
        """Manifiesto de recursos usados (§14): paquetes por idioma y suma MD5 de
        `resources.json` cuando está disponible. Sin red."""
        try:
            recursos = json.loads((Path(self.dir_modelos) / "resources.json").read_text())
        except Exception:
            recursos = {}
        out = []
        for base in sorted(set(self.carga_segundos)):
            coref = base not in self.sin_coref
            procs = procesadores_para(base, coref)
            for proc, paquete in sorted(procs.items()):
                info = (recursos.get(base, {}).get(proc, {}) or {})
                if paquete == "default":
                    paquete = (recursos.get(base, {}).get("default_processors", {}) or {}).get(proc, paquete)
                md5 = (info.get(paquete, {}) or {}).get("md5") if isinstance(info, dict) else None
                out.append(ModelRef(provider_id="stanza-local", capability=f"analisis_{proc}",
                                    model=f"{base}/{proc}/{paquete}", digest=f"md5:{md5}" if md5 else None))
            if coref:
                out.append(ModelRef(provider_id="stanza-local", capability="analisis_coref_base",
                                    model=MODELO_BASE_COREF))
        return out
