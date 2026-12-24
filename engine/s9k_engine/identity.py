"""Etapas 3 y 4 — identidad con evidencia (especificación §5.2 y §5.4).

B recupera candidatos (nombre/alias exacto y similitud con Sentence
Transformers) mediante `CandidateLookup`; aquí solo se decide. Reglas:

- nunca se fusiona por nombre ni por puntuación: la similitud ordena, no prueba;
- los únicos enlaces automáticos entre menciones son las cadenas de Stanza
  compatibles y los alias que el texto documenta (que luego se verifican con
  la entidad); el resto exige un veredicto «misma» del verificador con citas
  de ambos lados;
- varias identidades plausibles confirmadas = `ambigua`; sin evidencia
  verificable de la candidata publicada, no se confirma por esa vía;
- `blocked_merge_ids` prohíbe la unión; no hay transitividad: un componente
  con un par «distinta», tipos incompatibles o un bloqueo no se une.
"""
from __future__ import annotations

import difflib
import unicodedata
from dataclasses import dataclass, field

from s9k_contrato.comun import Etiqueta
from s9k_contrato.motor import EntityCandidate

from .stanza_adapter import MentionCandidate

ORIGENES_NOMINALES = frozenset({"ner", "le_entidad", "le_alias", "le_extremo"})


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKC", texto).casefold().strip()
    t = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
    return " ".join(t.split())


def sin_tratamiento(texto: str) -> str:
    """Quita las palabras iniciales en minúscula si queda un nombre en mayúscula."""
    partes = texto.split()
    i = 0
    while i < len(partes) - 1 and partes[i][:1].islower():
        i += 1
    return " ".join(partes[i:]) if partes[i:] and partes[i][:1].isupper() else texto


def es_nominal(m: MentionCandidate) -> bool:
    return not m.pronominal and not m.no_entidad and bool(m.origen & ORIGENES_NOMINALES)


@dataclass
class EnlaceAlias:
    nombre: tuple[str, int, int]
    alias: tuple[str, int, int]
    texto_alias: str
    tipo_alias: str
    evidencia: tuple[str, int, int]          # fragmento literal que documenta la equivalencia


@dataclass
class Grupo:
    """Hipótesis local de identidad: menciones unidas por evidencia, no por nombre."""

    clave: str
    menciones: list[MentionCandidate]
    alias: list[EnlaceAlias] = field(default_factory=list)

    @property
    def nominales(self) -> list[MentionCandidate]:
        return sorted((m for m in self.menciones if es_nominal(m)), key=lambda m: (m.chunk_id, m.inicio))

    @property
    def ancla(self) -> MentionCandidate | None:
        """Primera mención nominal (no la más larga): ancla estable del id."""
        n = self.nominales
        return n[0] if n else None

    @property
    def nombre(self) -> str | None:
        a = self.ancla
        if a is None:
            return None
        nombres = [m for m in self.nominales if "le_alias" not in m.origen or len(self.nominales) == 1]
        return (nombres[0] if nombres else a).texto

    def nombres(self) -> set[str]:
        """Nombres normalizados; también sin las palabras iniciales en minúscula
        (tratamientos: «don Gomez de Luna» ~ «Gomez de Luna»). Solo propone el par
        para verificar: nunca une por sí mismo."""
        out = set()
        for m in self.nominales:
            out.add(normalizar(m.texto))
            out.add(normalizar(sin_tratamiento(m.texto)))
        return out


class _Union:
    def __init__(self):
        self.p: dict = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def cadena_compatible(menciones: list[MentionCandidate], alias: list[EnlaceAlias]) -> bool:
    """Una cadena de Stanza se usa solo si no une nombres propios distintos sin
    alias documentado ni tipos NER distintos (Stanza puede fusionar mal)."""
    nombradas = [m for m in menciones if not m.pronominal and m.origen & {"ner", "le_entidad"}]
    tipos = {m.tipo_ner for m in nombradas if m.tipo_ner}
    if len(tipos) > 1:
        return False
    distintos = {normalizar(m.texto) for m in nombradas}
    if len(distintos) <= 1:
        return True
    pares = {frozenset((normalizar(a.texto_alias), normalizar(_texto(a, menciones)))) for a in alias}
    lista = sorted(distintos)
    return all(frozenset((lista[0], x)) in pares for x in lista[1:])


def _texto(a: EnlaceAlias, menciones: list[MentionCandidate]) -> str:
    for m in menciones:
        if m.clave == a.nombre:
            return m.texto
    return ""


def construir_grupos(menciones: list[MentionCandidate], cadenas: dict[str, list[tuple[str, int, int]]],
                     alias: list[EnlaceAlias], apartables: dict[str, set[tuple]] | None = None
                     ) -> tuple[list[Grupo], set[str]]:
    """Une menciones por cadenas compatibles y alias documentados. Devuelve los
    grupos y las claves de las cadenas descartadas por incompatibles.

    `apartables` (ronda 6g): por cadena, menciones de nombre corto («Roger» junto a «Roger de
    Flor») que pueden apartarse de ella. Si solo ellas la hacen incompatible, la cadena se usa
    sin ellas (pronombres y sujetos omitidos llegan al nombre completo) y los nombres cortos
    quedan aparte, unidos solo a los de su mismo texto: no se fusionan por regla con el nombre
    completo (siguen sin publicarse, `posible_duplicado`)."""
    por_clave = {m.clave: m for m in menciones}
    u = _Union()
    for m in menciones:
        u.find(m.clave)
    descartadas: set[str] = set()
    for clave_cadena, claves in cadenas.items():
        claves = [k for k in claves if k in por_clave]          # menciones de fragmentos fallidos: fuera
        miembros = [por_clave[k] for k in claves]
        if not cadena_compatible(miembros, alias):
            aparte = (apartables or {}).get(clave_cadena, set()) & set(claves)
            resto = [k for k in claves if k not in aparte]
            if not aparte or not resto or not cadena_compatible([por_clave[k] for k in resto], alias):
                descartadas.add(clave_cadena)
                continue
            por_texto: dict[str, tuple] = {}
            for k in sorted(aparte):
                u.union(por_texto.setdefault(normalizar(por_clave[k].texto), k), k)
            claves = resto
        for k in claves[1:]:
            u.union(claves[0], k)
    for a in alias:
        if a.nombre in por_clave and a.alias in por_clave:
            u.union(a.nombre, a.alias)
    comp: dict = {}
    for m in menciones:
        comp.setdefault(u.find(m.clave), []).append(m)
    grupos = []
    for i, (raiz, ms) in enumerate(sorted(comp.items(), key=lambda kv: min((m.chunk_id, m.inicio) for m in kv[1]))):
        claves = {m.clave for m in ms}
        grupos.append(Grupo(f"g{i}", sorted(ms, key=lambda m: (m.chunk_id, m.inicio)),
                            [a for a in alias if a.nombre in claves]))
    return grupos, descartadas


# ---------------------------------------------------------------- decisión
class Veredicto:
    misma = "misma"
    distinta = "distinta"
    insuficiente = "insuficiente"


@dataclass
class Resolucion:
    """Resultado de identidad de un grupo nominal."""

    grupo: Grupo
    publicada: str | None = None                      # entity_id ya publicado al que se vincula
    candidatas: list[str] = field(default_factory=list)
    ambigua: bool = False
    pendiente: bool = False                           # hay candidata plausible sin verificar: no publicable
    union_con: list[str] = field(default_factory=list)  # claves de otros grupos del lote unidos a este
    #: «misma» del lote que no se une porque la unión expondría la identidad (`union_expone`): se propone como
    #: equivalencia entre las entidades, que siguen separadas.
    equivalentes: list[str] = field(default_factory=list)
    motivo: str = ""


#: A3 (revisión independiente): categorías cerradas del reconocimiento de entidades (las de `tipo_ner`). Solo dos
#: categorías distintas de este conjunto son incompatibles; un tipo abierto del modelo («caballero», «ciudad»)
#: no veta una identidad confirmada por el verificador.
CATEGORIAS_NER = frozenset({"persona", "lugar", "instalacion", "organizacion", "colectivo", "objeto", "acontecimiento",
                            "obra", "norma", "lengua"})


def tipos_compatibles(a: Etiqueta | None, b: Etiqueta | None) -> bool:
    if a is None or b is None or a.code == b.code:
        return True
    return not (a.code in CATEGORIAS_NER and b.code in CATEGORIAS_NER)


def union_expone(miembros: list[str], pares_lote, veredictos_lote: dict, niveles: dict) -> bool:
    """EQUIVALENCIA_EXPUESTA dentro del lote (24-12-2026): la unión de los grupos `miembros` (componente de «misma»)
    expondría la identidad si alguna audiencia ve dos o más de ellos pero no los «misma» que los unen: p. ej. un
    nombre y un apodo que nombran a dos entidades en fuentes generales y solo una fuente secreta dice que son la
    misma. Para cada audiencia (cada nivel de un grupo) se toman los grupos que ve enteros (`niveles[g]`, el más
    restrictivo de sus menciones y alias) y los «misma» entre ellos: si no quedan conectados, la unión revelaría lo
    que no ve. Lo que sostiene algo que la audiencia ve (el mismo nombre en dos fuentes generales) no salta."""
    from s9k_contrato.comun import NivelVisibilidad, comparar_restriccion
    nv = {g: niveles.get(g) or NivelVisibilidad.pendiente_clasificacion for g in miembros}
    aristas = [(a, b) for a, b in pares_lote if a in nv and b in nv and veredictos_lote.get((a, b)) == Veredicto.misma]
    for audiencia in set(nv.values()):
        vis = [g for g in miembros if comparar_restriccion(nv[g], audiencia) in ("menor", "igual")]
        if len(vis) < 2:
            continue
        u = _Union()
        for g in vis:
            u.find(g)
        for a, b in aristas:
            if a in vis and b in vis:
                u.union(a, b)
        if len({u.find(g) for g in vis}) > 1:
            return True
    return False


def decidir(grupos: list[Grupo], tipos: dict[str, Etiqueta | None],
            candidatos: dict[str, list[EntityCandidate]],
            veredictos_pub: dict[tuple[str, str], str],
            veredictos_lote: dict[tuple[str, str], str],
            pares_lote: list[tuple[str, str]], niveles: dict | None = None) -> dict[str, Resolucion]:
    """Decide la identidad de cada grupo nominal.

    - `candidatos[g]`: candidatas publicadas recuperadas para g (ya en la bóveda).
    - `veredictos_pub[(g, entity_id)]` y `veredictos_lote[(g1, g2)]`: misma/distinta/insuficiente.
    - `pares_lote`: pares del lote con nombre o alias exacto común (candidatos textuales).
    """
    res = {g.clave: Resolucion(g) for g in grupos if g.ancla is not None}

    # 1. Uniones dentro del lote: componentes de «misma», rechazados si contienen
    #    un «distinta», tipos incompatibles o candidatas publicadas bloqueadas entre sí.
    u = _Union()
    for g in res:
        u.find(g)
    for a, b in pares_lote:
        if veredictos_lote.get((a, b)) == Veredicto.misma and a in res and b in res:
            u.union(a, b)
    comp: dict[str, list[str]] = {}
    for g in res:
        comp.setdefault(u.find(g), []).append(g)
    for miembros in comp.values():
        if len(miembros) < 2:
            continue
        conflicto = any(veredictos_lote.get((a, b)) == Veredicto.distinta or veredictos_lote.get((b, a)) == Veredicto.distinta
                        or not tipos_compatibles(tipos.get(a), tipos.get(b))
                        for a in miembros for b in miembros if a < b)
        if conflicto:
            for g in miembros:
                res[g].motivo = "union_incompatible"
                res[g].pendiente = True
            continue
        if niveles is not None and union_expone(miembros, pares_lote, veredictos_lote, niveles):
            # Sin motivo ni bloqueo: cada grupo sigue su camino como entidad propia (nada que delate la fuente
            # restringida); la identidad se propone como equivalencia, con las citas de ambos lados.
            for g in miembros:
                res[g].equivalentes = sorted(x for x in miembros if x != g and (
                    veredictos_lote.get((g, x)) == Veredicto.misma or veredictos_lote.get((x, g)) == Veredicto.misma)
                    and ((g, x) in pares_lote or (x, g) in pares_lote))
            continue
        for g in miembros:
            res[g].union_con = [x for x in miembros if x != g]

    # 2. Vinculación con entidades publicadas.
    for g, r in res.items():
        miembros = [g, *r.union_con]
        confirmadas: set[str] = set()
        plausibles: set[str] = set()
        propuestas: set[str] = set()
        bloqueos: set[frozenset] = set()
        for m in miembros:
            for c in candidatos.get(m, []):
                v = veredictos_pub.get((m, c.entity_id), Veredicto.insuficiente)
                for b in c.blocked_merge_ids:
                    bloqueos.add(frozenset((c.entity_id, b)))
                if v == Veredicto.misma:
                    confirmadas.add(c.entity_id)
                elif v == Veredicto.insuficiente and _plausible(c, res[m].grupo):
                    plausibles.add(c.entity_id)
                elif v == Veredicto.insuficiente:
                    propuestas.add(c.entity_id)          # semántica: se propone, no bloquea ni une
        if len(confirmadas) == 1:
            r.publicada = next(iter(confirmadas))
            r.candidatas = sorted((plausibles | propuestas) - confirmadas)
            r.motivo = "vinculada_con_evidencia"
        elif len(confirmadas) > 1:
            r.ambigua = True
            r.candidatas = sorted(confirmadas)
            r.motivo = "varias_identidades_confirmadas" if not any(
                frozenset((a, b)) in bloqueos for a in confirmadas for b in confirmadas if a != b) else "bloqueo_humano"
        elif plausibles:
            r.pendiente = True
            r.candidatas = sorted(plausibles | propuestas)
            r.motivo = r.motivo or "identidad_no_verificada"
        elif propuestas:
            r.candidatas = sorted(propuestas)
    # Pares del lote sin veredicto «misma» ni «distinta» con el mismo nombre: no publicables.
    for a, b in pares_lote:
        v = veredictos_lote.get((a, b))
        if v not in (Veredicto.misma, Veredicto.distinta) and a in res and b in res:
            for x in (a, b):
                if not res[x].publicada and not res[x].union_con:
                    res[x].pendiente = True
                    res[x].motivo = res[x].motivo or "homonimo_sin_resolver"
    return res


def variante_grafica(a: str, b: str) -> bool:
    """Dos nombres normalizados que difieren en pocas letras («Brindiz» / «Brindisi»).
    Solo sirve para proponer una candidata y retener la publicación hasta verificar:
    nunca une por sí mismo."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4 or a[0] != b[0]:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


_ENLACES_NOMBRE = frozenset({"de", "del", "la", "las", "los", "el", "y", "e", "da", "do", "dos", "das", "di",
                             "du", "des", "le", "van", "von", "der", "den", "of", "the"})


def _palabras_nombre(n: str) -> frozenset[str]:
    return frozenset(w for w in n.split() if w not in _ENLACES_NOMBRE)


def nombres_compatibles(c: EntityCandidate, g: Grupo) -> bool:
    """Ronda 6 (comprobación real con Qwen: «Alemán» = «Roger de Flor» y «Brindiz» = «Reino de
    Sicilia» confirmados como «misma»). Una candidata recuperada solo por similitud se une
    únicamente si algún nombre del grupo y alguno de la candidata (con alias, sin tratamientos)
    son variantes gráficas o las palabras de uno están contenidas en las del otro
    («Federico» / «Emperador Federico»). Es una condición necesaria, no suficiente: el
    veredicto «misma» sigue siendo obligatorio."""
    ajenos = {normalizar(x) for t in (c.preferred_label, *(a.text for a in c.aliases))
              for x in (t, sin_tratamiento(t))}
    for a in g.nombres():
        for b in ajenos:
            if variante_grafica(a, b):
                return True
            pa, pb = _palabras_nombre(a), _palabras_nombre(b)
            if pa and pb and (pa <= pb or pb <= pa):
                return True
    return False


def _plausible(c: EntityCandidate, g: Grupo) -> bool:
    """Una candidata con nombre o alias exacto común, o una variante gráfica, es
    plausible aunque no se pueda verificar: impide publicar un posible duplicado.
    Una candidata solo semántica sin verificar no bloquea la creación (la
    similitud no prueba nada), pero se propone como candidata."""
    nombres = {normalizar(c.preferred_label), *(normalizar(a.text) for a in c.aliases)}
    return any(variante_grafica(x, y) for x in nombres for y in g.nombres())
