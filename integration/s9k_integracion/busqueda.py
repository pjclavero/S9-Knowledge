"""`CandidateLookup` de evaluación: memoria del proceso, una partición por bóveda.

Desarrollo nuevo de B02.4 (IMPLEMENTACION_MOTOR_INTEGRADO §5.1-§5.4). Dos vías
complementarias, sin otro algoritmo de similitud que el de Sentence Transformers:

1. coincidencia textual exacta del nombre preferente o de un alias documentado
   (comparación NFC + `casefold`, sin quitar acentos ni fusionar variantes);
2. búsqueda semántica top-k con `sentence_transformers.util.semantic_search`
   sobre los vectores de **una sola bóveda**: el corpus se acota antes de buscar,
   nunca se busca globalmente para filtrar después.

Cada resultado se revalida contra la bóveda pedida. La puntuación ordena, no es
una probabilidad de identidad: ningún candidato se descarta por puntuación salvo
que la configuración fije un mínimo explícito, y la decisión de identidad es de A.

Durante H1 esta clase no toca Neo4j: B06 la adaptará al grafo canónico.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from s9k_contrato.comun import Etiqueta, PrivacyClass
from s9k_contrato.ids import vault_de
from s9k_contrato.motor import EntityCandidate

from .errores import AislamientoBoveda


def clave_textual(texto: str) -> str:
    return " ".join(unicodedata.normalize("NFC", texto).casefold().split())


@dataclass
class PerfilConsulta:
    """Perfil contextual mínimo (nombre, tipo, contexto, privacidad).

    Equivalente local de la propuesta `EntityProfile` (§7) mientras A no la fije
    en `motor.py`. `find_contextual` acepta este tipo o cualquier objeto con
    atributos de igual nombre (`name`, `entity_type`, `aliases`, `description`,
    `context`, `privacy`).
    """

    name: str
    entity_type: Etiqueta | str | None = None
    aliases: list[str] = field(default_factory=list)
    description: str | None = None
    context: list[str] = field(default_factory=list)
    privacy: PrivacyClass = PrivacyClass.privado


@dataclass(frozen=True)
class Acierto:
    candidato: EntityCandidate
    via: str                 # "textual" o "semantica"
    puntuacion: float | None # solo en la vía semántica; ordena, no prueba identidad


def _etiqueta(t: Any) -> str | None:
    if t is None:
        return None
    return getattr(t, "label_es", None) or str(t)


def _alias_textos(aliases: Iterable[Any]) -> list[str]:
    out = []
    for a in aliases or []:
        out.append(a if isinstance(a, str) else getattr(a, "name", None) or getattr(a, "text", None) or str(a))
    return [x for x in out if x]


def texto_de_candidato(c: EntityCandidate) -> str:
    partes = [f"nombre: {c.preferred_label}", f"tipo: {c.entity_type.label_es}"]
    alias = _alias_textos(c.aliases)
    if alias:
        partes.append("alias: " + ", ".join(alias))
    if c.description_es:
        partes.append(f"descripción: {c.description_es}")
    return "; ".join(partes)


def texto_de_perfil(p: Any) -> str:
    nombre = getattr(p, "name", None) or getattr(p, "preferred_label", None)
    if not nombre:
        raise ValueError("el perfil necesita un nombre")
    partes = [f"nombre: {nombre}"]
    tipo = _etiqueta(getattr(p, "entity_type", None))
    if tipo:
        partes.append(f"tipo: {tipo}")
    alias = _alias_textos(getattr(p, "aliases", None) or [])
    if alias:
        partes.append("alias: " + ", ".join(alias))
    desc = getattr(p, "description", None) or getattr(p, "description_es", None)
    if desc:
        partes.append(f"descripción: {desc}")
    ctx = getattr(p, "context", None) or []
    if isinstance(ctx, str):
        ctx = [ctx]
    if ctx:
        partes.append("contexto: " + " | ".join(ctx))
    return "; ".join(partes)


@dataclass
class _Particion:
    candidatos: dict[str, EntityCandidate] = field(default_factory=dict)
    textos: dict[str, str] = field(default_factory=dict)
    claves: dict[str, set[str]] = field(default_factory=dict)
    orden: list[str] = field(default_factory=list)
    vectores: Any = None  # tensor (n, d) normalizado, alineado con `orden`


class BusquedaCandidatos:
    """Implementación de `CandidateLookup` (+ `find_contextual`) para evaluación aislada."""

    def __init__(self, embeddings: Any | None = None, *, puntuacion_minima: float | None = None) -> None:
        self.embeddings = embeddings
        self.puntuacion_minima = puntuacion_minima
        self._bovedas: dict[str, _Particion] = {}

    # ------------------------------------------------------------- registro
    def registrar(self, vault_id: str, candidatos: Sequence[EntityCandidate]) -> None:
        """Añade o sustituye candidatos de UNA bóveda. Un id ajeno se rechaza entero."""
        ajenos = [c.entity_id for c in candidatos if vault_de(c.entity_id) != vault_id]
        ajenos += [b for c in candidatos for b in c.blocked_merge_ids if vault_de(b) != vault_id]
        if ajenos:
            raise AislamientoBoveda(f"ids de otra bóveda: {ajenos}")
        part = self._bovedas.setdefault(vault_id, _Particion())
        for c in candidatos:
            if c.entity_id not in part.candidatos:
                part.orden.append(c.entity_id)
            part.candidatos[c.entity_id] = c
            part.textos[c.entity_id] = texto_de_candidato(c)
            part.claves[c.entity_id] = {clave_textual(c.preferred_label)} | {clave_textual(a) for a in _alias_textos(c.aliases)}
        part.vectores = None

    def _vectores(self, part: _Particion):
        if part.vectores is None and part.orden:
            part.vectores = self.embeddings.vectores([part.textos[i] for i in part.orden])
        return part.vectores

    # -------------------------------------------------------------- consulta
    def _revalidar(self, vault_id: str, aciertos: list[Acierto]) -> list[Acierto]:
        for a in aciertos:
            if vault_de(a.candidato.entity_id) != vault_id:
                raise AislamientoBoveda(f"resultado de otra bóveda: {a.candidato.entity_id}")
        return aciertos

    def buscar(self, vault_id: str, nombres: Sequence[str], consulta_semantica: str | None,
               limit: int = 10) -> list[Acierto]:
        """Núcleo común: vía textual y luego semántica, sin duplicados y acotado a la bóveda."""
        if limit <= 0:
            return []
        part = self._bovedas.get(vault_id)
        if part is None or not part.orden:
            return []
        buscadas = {clave_textual(n) for n in nombres if n and n.strip()}
        out: list[Acierto] = []
        vistos: set[str] = set()
        for eid in part.orden:
            if part.claves[eid] & buscadas:
                out.append(Acierto(part.candidatos[eid], "textual", None))
                vistos.add(eid)
        if consulta_semantica and self.embeddings is not None and len(out) < limit:
            from sentence_transformers import util

            corpus = self._vectores(part)
            q = self.embeddings.vectores([consulta_semantica])
            hits = util.semantic_search(q, corpus, top_k=min(len(part.orden), limit + len(vistos)))[0]
            for h in hits:
                eid = part.orden[int(h["corpus_id"])]
                score = float(h["score"])
                if eid in vistos:
                    continue
                if self.puntuacion_minima is not None and score < self.puntuacion_minima:
                    continue
                out.append(Acierto(part.candidatos[eid], "semantica", score))
                vistos.add(eid)
        return self._revalidar(vault_id, out[:limit])

    def find(self, vault_id: str, names: Sequence[str], limit: int = 10) -> list[EntityCandidate]:
        nombres = [n for n in names if n and n.strip()]
        consulta = "; ".join(f"nombre: {n}" for n in nombres) if nombres else None
        return [a.candidato for a in self.buscar(vault_id, nombres, consulta, limit)]

    def find_contextual(self, vault_id: str, profile: Any, limit: int = 10) -> list[EntityCandidate]:
        nombres = [getattr(profile, "name", None) or getattr(profile, "preferred_label", "")]
        nombres += _alias_textos(getattr(profile, "aliases", None) or [])
        return [a.candidato for a in self.buscar(vault_id, nombres, texto_de_perfil(profile), limit)]

    def get(self, vault_id: str, entity_ids: Sequence[str]) -> list[EntityCandidate]:
        part = self._bovedas.get(vault_id)
        if part is None:
            return []
        return [part.candidatos[i] for i in entity_ids if vault_de(i) == vault_id and i in part.candidatos]
