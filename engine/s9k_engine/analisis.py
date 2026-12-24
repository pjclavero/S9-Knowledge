"""Análisis lingüístico serializable (fase 1) separado de la fase generativa (fase 2).

Orden del propietario del 20-12-2026 y petición de B aprobada por el organizador:
Stanza con correferencia (~4,9 GB) y el modelo generativo no caben a la vez en
la máquina. El análisis de Stanza se hace en un proceso (`MotorIntegrado.analizar`),
se guarda como JSON versionado y otro proceso lo usa en
`process(..., analisis_precalculado=...)` sin cargar Stanza.

Garantías:
- mismas ventanas que `process` (mismo orden y `agrupar_ventanas`);
- el análisis de un fragmento solo se usa si coincide su identidad completa
  (bóveda, documento, revisión, hash, fragmentación, posiciones, idioma y
  SHA-256 del texto) y la configuración lingüística (correferencia, ventana) y
  la versión de conversión; si falta o no coincide, el fragmento queda
  pendiente con `stanza_no_disponible` (nunca un éxito fingido);
- el esquema es estricto: claves desconocidas, tipos erróneos o una versión
  de esquema distinta hacen que el análisis se rechace entero.

El esquema JSON versionado está en `esquemas/analisis_linguistico-1.0.0.schema.json`.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from s9k_contrato.comun import ModelRef
from s9k_contrato.fuente import SourceChunk

from .stanza_adapter import (CeroAnafora, CorefCandidate, MentionCandidate, Palabra, ResultadoStanza,
                             VERSION_CONVERSION)

ESQUEMA = "s9k-analisis-linguistico"
VERSION_ESQUEMA = "1.0.0"
RUTA_ESQUEMA = Path(__file__).parent / "esquemas" / f"analisis_linguistico-{VERSION_ESQUEMA}.schema.json"


class AnalisisInvalido(ValueError):
    """El documento de análisis no cumple el esquema: se rechaza entero."""


def sha256_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def huella_codigo() -> str:
    """SHA-256 de las fuentes del motor (trazabilidad; no decide compatibilidad)."""
    h = hashlib.sha256()
    for p in sorted(Path(__file__).parent.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


_ID = {"vault_id", "document_id", "document_revision", "source_hash", "chunking_version", "char_start", "char_end",
       "language", "texto_sha256"}


def identidad_fragmento(ch: SourceChunk) -> dict:
    return {"vault_id": ch.vault_id, "document_id": ch.document_id, "document_revision": ch.document_revision,
            "source_hash": ch.source_hash, "chunking_version": ch.chunking_version, "char_start": ch.char_start,
            "char_end": ch.char_end, "language": ch.language, "texto_sha256": sha256_texto(ch.text)}


# ------------------------------------------------------------------ (de)serialización
def _par(x) -> list | None:
    return None if x is None else [int(x[0]), int(x[1])]


def _tupla(x) -> tuple | None:
    if x is None:
        return None
    if not (isinstance(x, list) and len(x) == 2 and all(isinstance(v, int) for v in x)):
        raise AnalisisInvalido(f"par de posiciones inválido: {x!r}")
    return (x[0], x[1])


def _claves(d: Any, obligatorias: set[str], opcionales: set[str], donde: str) -> dict:
    if not isinstance(d, dict):
        raise AnalisisInvalido(f"{donde}: se esperaba un objeto")
    faltan, sobran = obligatorias - set(d), set(d) - obligatorias - opcionales
    if faltan or sobran:
        raise AnalisisInvalido(f"{donde}: faltan {sorted(faltan)}, sobran {sorted(sobran)}")
    return d


def _tipo(v, tipos, donde: str, nulo: bool = False):
    if v is None and nulo:
        return v
    if isinstance(v, bool) and bool not in (tipos if isinstance(tipos, tuple) else (tipos,)):
        raise AnalisisInvalido(f"{donde}: tipo inválido")
    if not isinstance(v, tipos):
        raise AnalisisInvalido(f"{donde}: tipo inválido")
    return v


_M = {"chunk_id", "inicio", "fin", "texto", "origen", "tipo_ner", "tipo_le", "cadena", "frase", "pronominal",
      "token_multipalabra", "nucleo", "no_entidad", "aposiciones"}


def _mencion_a(m: MentionCandidate) -> dict:
    return {"chunk_id": m.chunk_id, "inicio": m.inicio, "fin": m.fin, "texto": m.texto, "origen": sorted(m.origen),
            "tipo_ner": m.tipo_ner, "tipo_le": m.tipo_le, "cadena": m.cadena, "frase": m.frase,
            "pronominal": m.pronominal, "token_multipalabra": m.token_multipalabra, "nucleo": _par(m.nucleo),
            "no_entidad": m.no_entidad, "aposiciones": [_par(a) for a in m.aposiciones]}


def _mencion_de(d: dict) -> MentionCandidate:
    _claves(d, _M, set(), "mencion")
    return MentionCandidate(
        chunk_id=_tipo(d["chunk_id"], str, "chunk_id"), inicio=_tipo(d["inicio"], int, "inicio"),
        fin=_tipo(d["fin"], int, "fin"), texto=_tipo(d["texto"], str, "texto"),
        origen={_tipo(o, str, "origen") for o in _tipo(d["origen"], list, "origen")},
        tipo_ner=_tipo(d["tipo_ner"], str, "tipo_ner", True), tipo_le=_tipo(d["tipo_le"], str, "tipo_le", True),
        cadena=_tipo(d["cadena"], str, "cadena", True), frase=_tipo(d["frase"], int, "frase", True),
        pronominal=_tipo(d["pronominal"], bool, "pronominal"),
        token_multipalabra=_tipo(d["token_multipalabra"], bool, "token_multipalabra"),
        nucleo=_tupla(d["nucleo"]), no_entidad=_tipo(d["no_entidad"], str, "no_entidad", True),
        aposiciones=[_tupla(a) for a in _tipo(d["aposiciones"], list, "aposiciones")])


_C = {"chunk_id", "cadena", "frase", "verbo_inicio", "verbo_fin", "origen"}


def _cero_a(c: CeroAnafora) -> dict:
    return {"chunk_id": c.chunk_id, "cadena": c.cadena, "frase": c.frase, "verbo_inicio": c.verbo_inicio,
            "verbo_fin": c.verbo_fin, "origen": c.origen}


def _cero_de(d: dict) -> CeroAnafora:
    _claves(d, _C, set(), "cero")
    return CeroAnafora(_tipo(d["chunk_id"], str, "chunk_id"), _tipo(d["cadena"], str, "cadena"),
                       _tipo(d["frase"], int, "frase"), _tipo(d["verbo_inicio"], int, "verbo_inicio", True),
                       _tipo(d["verbo_fin"], int, "verbo_fin", True), _tipo(d["origen"], str, "origen"))


def _cadena_a(c: CorefCandidate) -> dict:
    return {"clave": c.clave, "menciones": [[k[0], int(k[1]), int(k[2])] for k in c.menciones],
            "representativo": c.representativo, "ceros": [_cero_a(z) for z in c.ceros]}


def _cadena_de(d: dict) -> CorefCandidate:
    _claves(d, {"clave", "menciones", "representativo", "ceros"}, set(), "cadena")
    menciones = []
    for k in _tipo(d["menciones"], list, "menciones"):
        if not (isinstance(k, list) and len(k) == 3 and isinstance(k[0], str)
                and all(isinstance(x, int) and not isinstance(x, bool) for x in k[1:])):
            raise AnalisisInvalido(f"clave de mención inválida: {k!r}")
        menciones.append((k[0], k[1], k[2]))
    return CorefCandidate(_tipo(d["clave"], str, "clave"), menciones, _tipo(d["representativo"], str, "representativo"),
                          [_cero_de(z) for z in _tipo(d["ceros"], list, "ceros")])


_P = {"inicio", "fin", "upos", "posesivo", "deprel", "copula", "nucleo", "feats", "lemma"}


def _palabra_a(p: Palabra) -> dict:
    return {"inicio": p.inicio, "fin": p.fin, "upos": p.upos, "posesivo": p.posesivo, "deprel": p.deprel,
            "copula": p.copula, "nucleo": _par(p.nucleo), "feats": p.feats, "lemma": p.lemma}


def _palabra_de(d: dict) -> Palabra:
    _claves(d, _P, set(), "palabra")
    return Palabra(_tipo(d["inicio"], int, "inicio"), _tipo(d["fin"], int, "fin"), _tipo(d["upos"], str, "upos", True),
                   _tipo(d["posesivo"], bool, "posesivo"), _tipo(d["deprel"], str, "deprel", True),
                   _tipo(d["copula"], bool, "copula"), _tupla(d["nucleo"]), _tipo(d["feats"], str, "feats", True),
                   _tipo(d["lemma"], str, "lemma", True))


_R = {"menciones", "cadenas", "ceros", "frases", "degradaciones", "descartes", "omitidas_no_entidad", "palabras",
      "segundos", "ventana", "palabras_pos"}


def resultado_a_json(r: ResultadoStanza) -> dict:
    return {"menciones": [_mencion_a(m) for m in r.menciones], "cadenas": [_cadena_a(c) for c in r.cadenas],
            "ceros": [_cero_a(c) for c in r.ceros], "frases": [_par(f) for f in r.frases],
            "degradaciones": list(r.degradaciones), "descartes": {str(k): int(v) for k, v in r.descartes.items()},
            "omitidas_no_entidad": r.omitidas_no_entidad, "palabras": r.palabras, "segundos": float(r.segundos),
            "ventana": list(r.ventana), "palabras_pos": [_palabra_a(p) for p in r.palabras_pos]}


def resultado_de_json(d: dict) -> ResultadoStanza:
    _claves(d, _R, set(), "resultado")
    desc = _tipo(d["descartes"], dict, "descartes")
    if not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in desc.items()):
        raise AnalisisInvalido("descartes inválidos")
    return ResultadoStanza(
        menciones=[_mencion_de(m) for m in _tipo(d["menciones"], list, "menciones")],
        cadenas=[_cadena_de(c) for c in _tipo(d["cadenas"], list, "cadenas")],
        ceros=[_cero_de(c) for c in _tipo(d["ceros"], list, "ceros")],
        frases=[_tupla(f) for f in _tipo(d["frases"], list, "frases")],
        degradaciones=[_tipo(x, str, "degradacion") for x in _tipo(d["degradaciones"], list, "degradaciones")],
        descartes=Counter(desc), omitidas_no_entidad=_tipo(d["omitidas_no_entidad"], int, "omitidas_no_entidad"),
        palabras=_tipo(d["palabras"], int, "palabras"), segundos=float(_tipo(d["segundos"], (int, float), "segundos")),
        ventana=tuple(_tipo(x, str, "ventana") for x in _tipo(d["ventana"], list, "ventana")),
        palabras_pos=[_palabra_de(p) for p in _tipo(d["palabras_pos"], list, "palabras_pos")])


# ------------------------------------------------------------------ documento completo
@dataclass
class AnalisisPrecalculado:
    """Documento de análisis ya validado. `resultado(ch)` devuelve el análisis del
    fragmento o el motivo por el que no se puede usar."""

    vault_id: str
    configuracion: dict
    stanza: dict
    motor: dict
    fragmentos: dict[str, dict] = field(default_factory=dict)
    ventanas: list[list[str]] = field(default_factory=list)

    def modelos(self) -> list[ModelRef]:
        return [ModelRef.model_validate(m) for m in self.stanza.get("modelos", [])]

    def compatible(self, correferencia: bool, max_caracteres_ventana: int) -> str | None:
        if self.motor.get("version_conversion") != VERSION_CONVERSION:
            return "version_conversion"
        if self.configuracion != {"correferencia": correferencia, "max_caracteres_ventana": max_caracteres_ventana}:
            return "configuracion_linguistica"
        return None

    def resultado(self, ch: SourceChunk) -> tuple[ResultadoStanza | None, str]:
        f = self.fragmentos.get(ch.chunk_id)
        if f is None:
            return None, "analisis_ausente"
        if f["identidad"] != identidad_fragmento(ch):
            return None, "analisis_de_otro_fragmento"
        return resultado_de_json(f["resultado"]), ""


def documento(chunks_por_ventana: list[tuple[list[SourceChunk], dict[str, ResultadoStanza]]], *, vault_id: str,
              correferencia: bool, max_caracteres_ventana: int, motor_nombre: str, motor_version: str,
              stanza_version: str, modelos: list[ModelRef]) -> dict:
    modelos_json = [m.model_dump(mode="json") for m in modelos]
    frag = {}
    for ventana, res in chunks_por_ventana:
        for ch in ventana:
            if ch.chunk_id in res:
                frag[ch.chunk_id] = {"identidad": identidad_fragmento(ch), "resultado": resultado_a_json(res[ch.chunk_id])}
    return {
        "esquema": ESQUEMA, "version_esquema": VERSION_ESQUEMA, "vault_id": vault_id,
        "motor": {"nombre": motor_nombre, "version": motor_version, "version_conversion": VERSION_CONVERSION,
                  "codigo_sha256": huella_codigo(), "commit": os.environ.get("S9K_MOTOR_COMMIT") or None},
        "stanza": {"version": stanza_version, "modelos": modelos_json,
                   "modelos_sha256": sha256_texto(json.dumps(modelos_json, sort_keys=True, ensure_ascii=False))},
        "configuracion": {"correferencia": correferencia, "max_caracteres_ventana": max_caracteres_ventana},
        "ventanas": [[c.chunk_id for c in v] for v, _ in chunks_por_ventana],
        "fragmentos": frag,
    }


def cargar(datos: dict | str | bytes) -> AnalisisPrecalculado:
    """Valida el documento entero (esquema estricto) antes de usar nada de él."""
    if isinstance(datos, (str, bytes)):
        try:
            datos = json.loads(datos)
        except json.JSONDecodeError as e:
            raise AnalisisInvalido(f"JSON inválido: {e}") from None
    _claves(datos, {"esquema", "version_esquema", "vault_id", "motor", "stanza", "configuracion", "ventanas",
                    "fragmentos"}, set(), "analisis")
    if datos["esquema"] != ESQUEMA or datos["version_esquema"] != VERSION_ESQUEMA:
        raise AnalisisInvalido(f"esquema no soportado: {datos['esquema']} {datos['version_esquema']}")
    motor = _claves(datos["motor"], {"nombre", "version", "version_conversion", "codigo_sha256", "commit"}, set(), "motor")
    stanza = _claves(datos["stanza"], {"version", "modelos", "modelos_sha256"}, set(), "stanza")
    modelos = _tipo(stanza["modelos"], list, "modelos")
    for m in modelos:
        try:
            ModelRef.model_validate(m)
        except Exception as e:
            raise AnalisisInvalido(f"modelo inválido: {e}") from None
    if stanza["modelos_sha256"] != sha256_texto(json.dumps(modelos, sort_keys=True, ensure_ascii=False)):
        raise AnalisisInvalido("modelos_sha256 no coincide con el manifiesto de modelos")
    conf = _claves(datos["configuracion"], {"correferencia", "max_caracteres_ventana"}, set(), "configuracion")
    _tipo(conf["correferencia"], bool, "correferencia")
    _tipo(conf["max_caracteres_ventana"], int, "max_caracteres_ventana")
    frag = _tipo(datos["fragmentos"], dict, "fragmentos")
    for cid, f in frag.items():
        _claves(f, {"identidad", "resultado"}, set(), f"fragmentos[{cid}]")
        _claves(f["identidad"], _ID, set(), f"fragmentos[{cid}].identidad")
        if f["identidad"]["vault_id"] != datos["vault_id"]:
            raise AnalisisInvalido(f"AISLAMIENTO_BOVEDA: fragmento {cid} de otra bóveda")
        resultado_de_json(f["resultado"])        # valida la estructura completa ya
    ventanas = [[_tipo(c, str, "ventana") for c in _tipo(v, list, "ventana")]
                for v in _tipo(datos["ventanas"], list, "ventanas")]
    return AnalisisPrecalculado(vault_id=_tipo(datos["vault_id"], str, "vault_id"), configuracion=dict(conf),
                                stanza=dict(stanza), motor=dict(motor), fragmentos=frag, ventanas=ventanas)
