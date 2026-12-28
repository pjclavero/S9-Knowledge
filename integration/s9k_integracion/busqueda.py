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

Privacidad (ronda 2): cada candidata y cada evidencia se registran con su
clase (sin clase = `reservado`). Si hay proveedores externos activos
(`filtrar_privacidad=True`), lo que se devuelve para un perfil de clase P no
lleva evidencias, alias ni descripción de una clase más restrictiva que P: el
contexto recuperado, las evidencias y los alias siguen la misma política que el
texto. El nombre preferente se conserva para que el motor no cree un duplicado,
pero sin evidencias el motor no puede confirmar la identidad por esa vía.
Las vías de recuperación y la puntuación van en `retrieved_by` y `similarity`
(contrato 1.1.0): ordenan, no prueban identidad.

Ámbito y visibilidad (contrato 1.2.0, `AlcanceConsulta`): toda consulta lleva
`alcance` (palabra clave). Se devuelven solo candidatas nacidas en el ámbito del
lote o en su cadena de ancestros (nunca en una partida hermana) y cuyo nivel no es
más restrictivo que el del lote; el filtro se aplica ANTES de buscar (también en la
vía semántica: el corpus se acota). Sin alcance, solo la raíz y `general`. Un lote
sin clasificar (o en cuarentena) solo recibe contexto `general`. Cada candidata
devuelve `ambito_id`, `nivel_visibilidad` y `privacy`.

Durante H1 esta clase no toca Neo4j: B06 la adaptará al grafo canónico.
"""
from __future__ import annotations

import logging
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from s9k_contrato.comun import Etiqueta, NivelVisibilidad, PrivacyClass, comparar_restriccion
from s9k_contrato.ids import ambito_raiz, prefijo_de, vault_de
from s9k_contrato.motor import AlcanceConsulta, EntityCandidate, RetrievalRoute

from .recursos import carga_pesada
from .errores import AislamientoBoveda, ErrorIntegracion
from .politica import admite

log = logging.getLogger(__name__)


_SIN_CLASIFICAR = frozenset({None, NivelVisibilidad.pendiente_clasificacion, NivelVisibilidad.denegado})


def en_alcance(c: EntityCandidate, vault_id: str, alcance: AlcanceConsulta | None) -> bool:
    """¿Puede verse esta candidata desde el alcance? Denegación por defecto."""
    nivel = c.nivel_visibilidad
    if nivel in _SIN_CLASIFICAR:
        return False
    if alcance is None:                                   # sin alcance: solo la raíz y general, nunca todo
        return c.ambito_id == ambito_raiz(vault_id) and nivel == NivelVisibilidad.general
    if alcance.vault_id != vault_id:
        raise AislamientoBoveda(f"alcance de otra bóveda: {alcance.vault_id}")
    if c.ambito_id not in {alcance.ambito_id, *alcance.cadena}:
        return False                                      # partida hermana u otro ámbito fuera de la cadena
    if alcance.nivel_lote in _SIN_CLASIFICAR:             # lote en cuarentena: solo contexto general
        return nivel == NivelVisibilidad.general
    return comparar_restriccion(nivel, alcance.nivel_lote) in ("menor", "igual")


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
    filtrado: bool = False   # se retiraron evidencias/alias por privacidad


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


def texto_breve(nombre: str, tipo: str | None = None) -> str:
    """Lo que identifica a una entidad cuando su texto completo no cabe en el modelo: nombre y tipo."""
    return f"nombre: {nombre}" + (f"; tipo: {tipo}" if tipo else "")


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
    privacidad: dict[str, PrivacyClass] = field(default_factory=dict)   # entidad o evidencia -> clase
    vectores: Any = None  # tensor (n, d) normalizado, alineado con `orden`
    sin_vector: set[str] = field(default_factory=set)


class BusquedaCandidatos:
    """Implementación de `CandidateLookup` (+ `find_contextual`) para evaluación aislada."""

    def __init__(self, embeddings: Any | None = None, *, puntuacion_minima: float | None = None,
                 filtrar_privacidad: bool = False) -> None:
        self.embeddings = embeddings
        self.puntuacion_minima = puntuacion_minima
        self.filtrar_privacidad = filtrar_privacidad
        self._bovedas: dict[str, _Particion] = {}

    # ------------------------------------------------------------- registro
    def registrar(self, vault_id: str, candidatos: Sequence[EntityCandidate],
                  privacidad: Mapping[str, PrivacyClass] | None = None) -> None:
        """Añade o sustituye candidatos de UNA bóveda. Un id ajeno se rechaza entero.

        `privacidad`: clase de cada candidata (`entity_id`) y de cada evidencia
        (`evidence_id`). Lo que no figure se trata como `reservado`."""
        ajenos = [c.entity_id for c in candidatos if vault_de(c.entity_id) != vault_id]
        ajenos += [c.ambito_id for c in candidatos if c.ambito_id and vault_de(c.ambito_id) != vault_id]
        ajenos += [b for c in candidatos for b in c.blocked_merge_ids if vault_de(b) != vault_id]
        if ajenos:
            raise AislamientoBoveda(f"ids de otra bóveda: {ajenos}")
        part = self._bovedas.setdefault(vault_id, _Particion())
        for k, v in (privacidad or {}).items():
            part.privacidad[k] = PrivacyClass(v)
        for c in candidatos:
            # 1.2.0: sin ámbito declarado, el de la raíz; la privacidad registrada viaja en la candidata.
            c = c.model_copy(update={"ambito_id": c.ambito_id or ambito_raiz(vault_id),
                                     "privacy": self._priv(part, c.entity_id)})
            if c.entity_id not in part.candidatos:
                part.orden.append(c.entity_id)
            part.candidatos[c.entity_id] = c
            part.textos[c.entity_id] = texto_de_candidato(c)
            part.claves[c.entity_id] = {clave_textual(c.preferred_label)} | {clave_textual(a) for a in _alias_textos(c.aliases)}
        part.vectores = None

    def _priv(self, part: _Particion, oid: str) -> PrivacyClass:
        return part.privacidad.get(oid, PrivacyClass.reservado)

    def _codificar(self, textos: list[str], privacidad: PrivacyClass):
        """Proveedor en proceso: `vectores`; cualquier otro `EmbeddingModel`: `embed` con su privacidad."""
        if hasattr(self.embeddings, "vectores"):
            return self.embeddings.vectores(textos)
        import torch

        return torch.tensor(self.embeddings.embed(textos, privacidad).vectors, dtype=torch.float32)

    def _que_quepa(self, texto: str, breve: str) -> str:
        """Un modelo en proceso rechaza lo que no le cabe. Una ficha o una cita largas no pueden dejar sin búsqueda
        a toda la bóveda: esa entidad se compara por su nombre y su tipo, y consta en el registro."""
        cabe = getattr(self.embeddings, "cabe", None)
        if cabe is None or cabe(texto):
            return texto
        log.warning("embeddings: un texto de %d caracteres no cabe en el modelo; se compara por nombre y tipo", len(texto))
        return breve

    def _vectores(self, part: _Particion):
        if part.vectores is None and part.orden:
            part.sin_vector = set()
            if hasattr(self.embeddings, "vectores"):        # en proceso: no sale nada; una sola codificación
                part.vectores = self.embeddings.vectores([
                    self._que_quepa(part.textos[i], texto_breve(part.candidatos[i].preferred_label,
                                                                part.candidatos[i].entity_type.label_es))
                    for i in part.orden])
                return part.vectores
            import torch

            filas: dict[str, Any] = {}
            for clase in PrivacyClass:                       # un envío por clase, con su privacidad
                ids = [i for i in part.orden if self._priv(part, i) == clase]
                if not ids:
                    continue
                try:
                    for i, v in zip(ids, self._codificar([part.textos[i] for i in ids], clase)):
                        filas[i] = v
                except ErrorIntegracion:     # p. ej. externo que no admite esa clase: solo vía textual
                    part.sin_vector.update(ids)
            dim = next((v.shape[-1] for v in filas.values()), 1)
            part.vectores = torch.stack([filas.get(i, torch.zeros(dim)) for i in part.orden])
        return part.vectores

    def _filtrar(self, part: _Particion, c: EntityCandidate, privacidad: PrivacyClass | None) -> tuple[EntityCandidate, bool]:
        if not self.filtrar_privacidad:
            return c, False
        p = privacidad or PrivacyClass.publico
        if not admite(p, self._priv(part, c.entity_id)):
            return c.model_copy(update={"aliases": [], "evidences": [], "description_es": None}), True
        evs = [e for e in c.evidences if admite(p, self._priv(part, e.evidence_id))]
        alias = [a for a in c.aliases if a.evidence_ids and all(admite(p, self._priv(part, x)) for x in a.evidence_ids)]
        filtrado = len(evs) != len(c.evidences) or len(alias) != len(c.aliases)
        return c.model_copy(update={"evidences": evs, "aliases": alias}), filtrado

    # -------------------------------------------------------------- consulta
    def _revalidar(self, vault_id: str, aciertos: list[Acierto]) -> list[Acierto]:
        for a in aciertos:
            if vault_de(a.candidato.entity_id) != vault_id:
                raise AislamientoBoveda(f"resultado de otra bóveda: {a.candidato.entity_id}")
        return aciertos

    def buscar(self, vault_id: str, nombres: Sequence[str], consulta_semantica: str | None,
               limit: int = 10, privacidad: PrivacyClass | None = None, *,
               alcance: AlcanceConsulta | None = None) -> list[Acierto]:
        """Núcleo común: vía textual y luego semántica, sin duplicados y acotado a la bóveda.

        `privacidad`: clase de la consulta (la del perfil); decide qué contenido
        de cada candidata puede volver si hay externos activos."""
        if limit <= 0:
            return []
        part = self._bovedas.get(vault_id)
        if part is None or not part.orden:
            return []
        permitidas = [i for i, eid in enumerate(part.orden) if en_alcance(part.candidatos[eid], vault_id, alcance)]
        if not permitidas:
            return []
        buscadas = {clave_textual(n) for n in nombres if n and n.strip()}
        out: list[Acierto] = []
        vistos: set[str] = set()

        def anadir(eid: str, via: str, rutas: list[RetrievalRoute], score: float | None) -> None:
            c, filtrado = self._filtrar(part, part.candidatos[eid], privacidad)
            c = c.model_copy(update={"retrieved_by": rutas, "similarity": score})
            out.append(Acierto(c, via, score, filtrado))
            vistos.add(eid)

        for eid in (part.orden[i] for i in permitidas):
            if part.claves[eid] & buscadas:
                nombre = clave_textual(part.candidatos[eid].preferred_label) in buscadas
                anadir(eid, "textual", [RetrievalRoute.nombre_exacto if nombre else RetrievalRoute.alias], None)
        if consulta_semantica and self.embeddings is not None and len(out) < limit:
            with carga_pesada("embeddings", "búsqueda semántica", vigente=True):
                from sentence_transformers import util          # importa torch: carga pesada

            corpus = self._vectores(part)[permitidas]          # el corpus se acota ANTES de buscar
            nombre = next((n for n in nombres if n and n.strip()), None)
            if nombre:
                consulta_semantica = self._que_quepa(consulta_semantica, texto_breve(nombre))
            q = self._codificar([consulta_semantica], privacidad or PrivacyClass.reservado)
            hits = util.semantic_search(q, corpus, top_k=min(len(permitidas), limit + len(vistos)))[0]
            for h in hits:
                eid = part.orden[permitidas[int(h["corpus_id"])]]
                score = float(h["score"])
                if eid in vistos or eid in part.sin_vector:
                    continue
                if self.puntuacion_minima is not None and score < self.puntuacion_minima:
                    continue
                anadir(eid, "semantica", [RetrievalRoute.semantica], score)
        return self._revalidar(vault_id, out[:limit])

    def find(self, vault_id: str, names: Sequence[str], limit: int = 10, *,
             alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        """Sin perfil no hay clase de la consulta: se filtra como `publico` si hay externos."""
        nombres = [n for n in names if n and n.strip()]
        consulta = "; ".join(f"nombre: {n}" for n in nombres) if nombres else None
        return [a.candidato for a in self.buscar(vault_id, nombres, consulta, limit, PrivacyClass.publico,
                                                 alcance=alcance)]

    def find_contextual_detallado(self, vault_id: str, profile: Any, limit: int = 10, *,
                                  alcance: AlcanceConsulta | None = None) -> list[Acierto]:
        nombres = [getattr(profile, "name", None) or getattr(profile, "preferred_label", "")]
        nombres += _alias_textos(getattr(profile, "aliases", None) or [])
        priv = getattr(profile, "privacy", None)
        return self.buscar(vault_id, nombres, texto_de_perfil(profile), limit,
                           PrivacyClass(priv) if priv is not None else PrivacyClass.publico, alcance=alcance)

    def find_contextual(self, vault_id: str, profile: Any, limit: int = 10, *,
                        alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        return [a.candidato for a in self.find_contextual_detallado(vault_id, profile, limit, alcance=alcance)]

    def get(self, vault_id: str, entity_ids: Sequence[str], *,
            alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        """Sin clase de consulta: con externos activos se devuelve filtrado como `publico`. Un id fuera
        del alcance se trata igual que uno inexistente (no se devuelve ni se distingue)."""
        part = self._bovedas.get(vault_id)
        if part is None:
            return []
        return [self._filtrar(part, part.candidatos[i], PrivacyClass.publico)[0]
                for i in entity_ids if vault_de(i) == vault_id and i in part.candidatos
                and en_alcance(part.candidatos[i], vault_id, alcance)]
