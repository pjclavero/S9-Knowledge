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

import dataclasses
import difflib
import unicodedata
from dataclasses import dataclass, field

from s9k_contrato.comun import Etiqueta, comparar_restriccion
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
        propios = [m for m in nombres if not m.descrita]        # «Jaime» antes que «rey»
        return (propios or nombres or [a])[0].texto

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
    # «el rey … Jaime»: el nombre común no compite con el nombre propio de su misma cadena.
    if any(not m.descrita for m in nombradas):
        nombradas = [m for m in nombradas if not m.descrita]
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
                     alias: list[EnlaceAlias], apartables: dict[str, set[tuple]] | None = None,
                     aristas: list | None = None) -> tuple[list[Grupo], set[str]]:
    """Une menciones por cadenas compatibles y alias documentados. Devuelve los
    grupos y las claves de las cadenas descartadas por incompatibles.

    `apartables` (ronda 6g): por cadena, menciones de nombre corto («Roger» junto a «Roger de
    Flor») que pueden apartarse de ella. Si solo ellas la hacen incompatible, la cadena se usa
    sin ellas (pronombres y sujetos omitidos llegan al nombre completo) y los nombres cortos
    quedan aparte, unidos solo a los de su mismo texto: no se fusionan por regla con el nombre
    completo (siguen sin publicarse, `posible_duplicado`).

    `aristas` (24-12-2026, audiencias): si se da, recibe cada enlace usado como (mención, mención, tramo que lo
    documenta o None): `partir_por_audiencia` separa con ellos lo que solo une una fuente de otro nivel."""
    por_clave = {m.clave: m for m in menciones}
    anotar = aristas.append if aristas is not None else (lambda _x: None)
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
                k0 = por_texto.setdefault(normalizar(por_clave[k].texto), k)
                u.union(k0, k)
                if k0 != k:
                    anotar((k0, k, None))
            claves = resto
        for k in claves[1:]:
            u.union(claves[0], k)
            anotar((claves[0], k, None))
    for a in alias:
        if a.nombre in por_clave and a.alias in por_clave:
            u.union(a.nombre, a.alias)
            anotar((a.nombre, a.alias, a.evidencia))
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


def decidir(grupos: list[Grupo], tipos: dict[str, Etiqueta | None],
            candidatos: dict[str, list[EntityCandidate]],
            veredictos_pub: dict[tuple[str, str], str],
            veredictos_lote: dict[tuple[str, str], str],
            pares_lote: list[tuple[str, str]]) -> dict[str, Resolucion]:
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


# ---------------------------------------------------------------- audiencias (24-12-2026)
# Regla (propietario): para cualquier audiencia, las entidades que ve son las que saldrían usando solo la evidencia
# que ve, o más separadas con una equivalencia que esa audiencia sí ve, o pendientes. Los átomos son las piezas
# (menciones de un grupo con la misma audiencia) y las entidades publicadas; cada arista lleva las audiencias de
# todas sus citas y solo la usa quien las ve todas.
PUB = "pub:"                                         # prefijo de los átomos que son entidades ya publicadas
#: Enlace pieza→publicada que solo encuentra la consulta de otro lector (con un alcance más amplio que el de la
#: pieza): `LNK + clave|entity_id|nivel`. Lo ve quien ve ese nivel; no es una pieza ni una entidad.
LNK = "lnk:"

_CON_DESTINATARIO = frozenset({"personaje", "grupo", "usuario"})


@dataclass(frozen=True, order=True)
class Audiencia:
    """Quién ve una cita: su nivel y, en los niveles de un destinatario (personaje, grupo, usuario), el documento:
    cada documento de esos niveles es su propia audiencia (sin campo de destinatario en el contrato)."""

    nivel: str
    destinatario: str = ""


def audiencia(nivel, documento: str) -> Audiencia:
    n = str(getattr(nivel, "value", nivel) or "pendiente_clasificacion")
    return Audiencia(n, documento if n in _CON_DESTINATARIO else "")


def ve(quien: Audiencia, que: Audiencia) -> bool:
    """¿Ve `quien` una cita de la audiencia `que`? Lo menos o igual de restrictivo, y del mismo destinatario."""
    if que.nivel == "denegado" or (que.destinatario and que.destinatario != quien.destinatario):
        return False
    return comparar_restriccion(que.nivel, quien.nivel) in ("menor", "igual")


def ve_vista(vista: frozenset, que: Audiencia) -> bool:
    """Una vista es un conjunto de audiencias (quien ve varias): ve lo que ve alguna de ellas."""
    return any(ve(a, que) for a in vista)


def minima(auds) -> Audiencia | None:
    """La audiencia que ven todas las demás (la más amplia), o None si no la hay (incomparables)."""
    auds = set(auds)
    for a in sorted(auds):
        if all(ve(b, a) for b in auds):
            return a
    return None


@dataclass(frozen=True)
class Arista:
    """Enlace entre dos átomos con su veredicto, las audiencias de TODAS sus citas y las citas (tramos
    (fragmento, inicio, fin) o claves de mención) que la motivaron: lo que la sostiene, nunca el ancla de otro."""

    a: str
    b: str
    veredicto: str
    auds: frozenset
    citas: tuple = ()
    #: Equivalencia: la vista que la propone habría publicado la unión (ni pendiente ni ambigua).
    aceptada: bool = True
    #: Niveles de los enlaces (`LNK`) en que se apoya: la equivalencia se propone restringida a quien los ve.
    restringe: frozenset = frozenset()


def partir_por_audiencia(grupos: list[Grupo], aud_mencion: dict, aud_tramo, aristas: list) -> tuple[list[Grupo], list[Arista]]:
    """Separa cada grupo en piezas de una sola audiencia. Dentro de una pieza solo quedan los enlaces (cadena, alias)
    cuyas menciones y cita son de su audiencia; los que cruzan audiencias pasan a aristas «misma» con las audiencias
    de lo que las sostiene. Un grupo de una sola audiencia sigue siendo el mismo objeto (lote de un nivel: igual que
    antes). Una pieza sin nombre (pronombres, descripciones) se une a una pieza con nombre que ve todo quien la ve a
    ella, por un enlace que también ve; si no la hay, queda sin resolver."""
    piezas: list[Grupo] = []
    internas: list[Arista] = []
    grupo_de = {m.clave: g.clave for g in grupos for m in g.menciones}
    por_grupo: dict[str, list] = {}
    for k1, k2, t in aristas:
        if grupo_de.get(k1) is not None and grupo_de.get(k1) == grupo_de.get(k2):
            por_grupo.setdefault(grupo_de[k1], []).append((k1, k2, t))
    for g in grupos:
        claves = {m.clave for m in g.menciones}
        propias = por_grupo.get(g.clave, [])
        auds_g = {aud_mencion[k] for k in claves} | {aud_tramo(t) for _, _, t in propias if t is not None}
        if len(auds_g) <= 1:
            piezas.append(g)
            continue
        u = _Union()
        for k in sorted(claves):
            u.find(k)

        def auds_de(k1, k2, t):
            return frozenset({aud_mencion[k1], aud_mencion[k2], *([aud_tramo(t)] if t is not None else [])})
        for k1, k2, t in propias:
            if len(auds_de(k1, k2, t)) == 1:
                u.union(k1, k2)
        comp: dict = {}
        for m in g.menciones:
            comp.setdefault(u.find(m.clave), []).append(m)
        trozos = sorted(comp.values(), key=lambda ms: min((m.chunk_id, m.inicio) for m in ms))
        nominal = [any(es_nominal(m) for m in ms) for ms in trozos]
        de = {m.clave: i for i, ms in enumerate(trozos) for m in ms}
        destino = {i: i for i in range(len(trozos))}
        for i, ms in enumerate(trozos):
            if nominal[i]:
                continue
            aq = aud_mencion[ms[0].clave]
            opciones = sorted({de[k2] if de[k1] == i else de[k1] for k1, k2, t in propias
                               if i in (de[k1], de[k2]) and de[k1] != de[k2]
                               and nominal[de[k2] if de[k1] == i else de[k1]]
                               and ve(aq, aud_mencion[trozos[de[k2] if de[k1] == i else de[k1]][0].clave])
                               and all(ve(aq, x) for x in auds_de(k1, k2, t))})
            if opciones:
                destino[i] = opciones[0]
        juntos: dict[int, list] = {}
        for i, ms in enumerate(trozos):
            juntos.setdefault(destino[i], []).extend(ms)
        nueva: dict[int, str] = {}
        for n, i in enumerate(sorted(juntos)):
            ms = sorted(juntos[i], key=lambda m: (m.chunk_id, m.inicio))
            cl = {m.clave for m in ms}
            nueva[i] = f"{g.clave}.{n}"
            piezas.append(Grupo(nueva[i], ms, [a for a in g.alias if a.nombre in cl]))
        pieza = {m.clave: nueva[destino[de[m.clave]]] for m in g.menciones}
        for k1, k2, t in propias:
            p1, p2 = pieza[k1], pieza[k2]
            if p1 != p2 and nominal[destino[de[k1]]] and nominal[destino[de[k2]]]:
                internas.append(Arista(p1, p2, Veredicto.misma, auds_de(k1, k2, t),
                                       tuple(x for x in (k1, k2, t) if x is not None)))
    return piezas, internas


def combinar_vistas(vistas: list[frozenset], atomos: list[str], decisiones: dict, aristas: dict
                    ) -> tuple[dict[str, Resolucion], list[Arista]]:
    """Une por capas lo que cada lector real decide con su propia evidencia.

    - `vistas`: los conjuntos de átomos que ve algún lector (`lectores.vistas_de_lectores`), de menos a más;
    - `atomos`: piezas y `PUB + entity_id` (entidades publicadas);
    - `decisiones[V]`: `decidir` sobre las piezas, candidatas y veredictos que V ve (lo que saldría con su evidencia);
    - `aristas[V]`: las aristas que V ve, con sus citas.

    Se recorre de la vista con menos átomos a la que más. Una clase de V se une entera si es admisible: ninguna vista
    ve separado algo de lo unido; algún átomo lo ven todos los lectores que ven alguno (de ahí salen el nombre y el
    id: lo común); una publicada solo recibe lo que ve todo quien la ve a ella; y la propia vista de cada pieza
    decide lo mismo de todas (pendiente o ambigua, o publicable). Si no, lo nuevo para V se une a sus vecinos solo si
    no puentea bloques que otra vista ve separados; si no, queda aparte. Toda arista de V que acaba entre bloques
    distintos es una equivalencia (V la ve, con las citas que la sostienen). Con una sola vista, la decisión es la de
    siempre. Devuelve las resoluciones de las piezas y las equivalencias."""
    if len(vistas) == 1:
        return decisiones[vistas[0]], []
    atomos = sorted(atomos)
    orden = sorted(vistas, key=lambda V: (len(V), sorted(V)))
    #: Vista propia de cada átomo: la del lector con menos evidencia que lo ve (la primera que lo contiene).
    propia = {x: next(V for V in orden if x in V) for x in atomos if any(x in V for V in orden)}
    parte: dict = {}
    for V in orden:
        u = _Union()
        for g, r in decisiones[V].items():
            u.find(g)
            for x in r.union_con:
                u.union(g, x)
            if r.publicada and not r.ambigua:
                u.union(g, PUB + r.publicada)
            elif r.ambigua and r.motivo == "varias_identidades_confirmadas":
                # Hallazgo 1: varias publicadas confirmadas son la misma para V; si otra vista las ve separadas,
                # la pieza queda aparte con una equivalencia a cada una (nunca une las publicadas).
                for c in r.candidatas:
                    u.union(g, PUB + c)
        parte[V] = {x: u.find(x) for x in atomos if x in u.p and x in V}

    def suya(x) -> Resolucion:
        return decisiones[propia[x]][x]

    def estado(x) -> tuple:
        """Lo que la vista propia de la pieza decide de ella: pendiente y ambigua (por sus candidatas)."""
        r = suya(x)
        return bool(r.pendiente), bool(r.ambigua and r.motivo != "varias_identidades_confirmadas")

    def comunes(M) -> set:
        """Átomos de M que ve todo lector que ve alguno de M."""
        lect = [V for V in orden if V & M]
        return {x for x in M if all(x in V for V in lect)}

    def admisible(M) -> bool:
        M = set(M)
        com = comunes(M)
        if not com:
            return False                  # hallazgo 4: ningún lector común (niveles incomparables, dos personajes)
        # Una entidad publicada solo recibe lo que ve todo quien la ve a ella (su nombre es el suyo).
        if any(x.startswith(PUB) and x not in com for x in M):
            return False
        # Revisión de 070490f4 (1): no se une lo que cada vista propia decide distinto.
        if len({estado(x) for x in M if not x.startswith(PUB)}) > 1:
            return False
        for V in orden:
            vis = [x for x in M if x in V]
            if len(vis) > 1 and len({parte[V].get(x, (x,)) for x in vis}) > 1:
                return False
        return True

    def de_v(V) -> list[Arista]:
        p = parte[V]
        return [e for e in aristas.get(V, []) if e.veredicto == Veredicto.misma and e.a in p and e.b in p
                and p[e.a] == p[e.b]]
    bloques: dict[str, set] = {x: {x} for x in atomos}
    raiz = {x: x for x in atomos}

    def fusionar(rs) -> None:
        rs = sorted({raiz[r] for r in rs})            # raíces de ahora (una fusión anterior pudo absorber alguna)
        for r in rs[1:]:
            for x in bloques.pop(r):
                raiz[x] = rs[0]
                bloques[rs[0]].add(x)

    def cubre(rs) -> set:
        return set().union(*(bloques[r] for r in rs)) if rs else set()
    vistos: set = set()
    for V in orden:
        E = de_v(V)
        clases: dict = {}
        for x in sorted(parte[V]):
            clases.setdefault(parte[V][x], []).append(x)
        for C in sorted(clases.values()):
            rs = {raiz[x] for x in C}
            if len(rs) < 2:
                continue
            if admisible(cubre(rs)):
                fusionar(rs)
                continue
            viejos = {r for r in rs if bloques[r] & vistos}
            nuevos = sorted(rs - viejos)
            un = _Union()
            for r in nuevos:
                un.find(r)
            for e in E:
                if raiz[e.a] in un.p and raiz[e.b] in un.p:
                    un.union(raiz[e.a], raiz[e.b])
            comps: dict = {}
            for r in nuevos:
                comps.setdefault(un.find(r), []).append(r)
            grupos_n = []
            for comp in sorted(comps.values()):
                grupos_n.extend([comp] if admisible(cubre(comp)) else [[r] for r in comp])
            propuestas = []
            for comp in grupos_n:
                cs = set(comp)
                vecinos = {raiz[y] for e in E for x, y in ((e.a, e.b), (e.b, e.a))
                           if raiz[x] in cs and raiz[y] in viejos}
                propuestas.append([cs, vecinos if admisible(cubre(cs | vecinos)) else set()])
            # Sin depender del orden: si dos propuestas comparten un vecino, su conjunto también debe ser admisible;
            # si no lo es, ninguna de ellas se une a sus vecinos.
            cambio = True
            while cambio:
                cambio = False
                for p in propuestas:
                    if not p[1]:
                        continue
                    juntas = [q for q in propuestas if q[1] & p[1]]
                    total = set().union(*(q[0] | q[1] for q in juntas))
                    if len(juntas) > 1 and not admisible(cubre(total)):
                        for q in juntas:
                            q[1] = set()
                        cambio = True
            for cs, vecinos in propuestas:
                if len(cs | vecinos) > 1:
                    fusionar(cs | vecinos)
        vistos |= V

    def publicable(V, x) -> bool:
        r = decisiones[V].get(x)
        return r is None or not (r.pendiente or (r.ambigua and r.motivo != "varias_identidades_confirmadas"))
    equivalencias: list[Arista] = []
    vistas_ya: set = set()
    for V in orden:
        for e in de_v(V):
            if raiz[e.a] != raiz[e.b] and (e.a, e.b, e.auds, e.citas) not in vistas_ya:
                vistas_ya.add((e.a, e.b, e.auds, e.citas))
                # Revisión (4): aceptada con el criterio con que V habría unido la pareja (su unión, publicable).
                equivalencias.append(dataclasses.replace(e, aceptada=publicable(V, e.a) and publicable(V, e.b)))
    res: dict[str, Resolucion] = {}
    for B in bloques.values():
        piezas = sorted(x for x in B if not x.startswith(PUB))
        pubs = sorted(x[len(PUB):] for x in B if x.startswith(PUB))
        # Revisión (1): cada pieza, su propio estado, motivo y candidatas (las de su vista propia).
        for g in piezas:
            if g not in propia:
                continue                                    # ningún lector la ve: la decide el motor aparte
            s = suya(g)
            r = Resolucion(s.grupo, union_con=[x for x in piezas if x != g],
                           candidatas=sorted(set(s.candidatas) - set(pubs)))
            if len(pubs) > 1:
                r.ambigua, r.candidatas, r.motivo = True, pubs, "varias_identidades_confirmadas"
            elif pubs:
                r.publicada, r.motivo = pubs[0], "vinculada_con_evidencia"
            elif s.ambigua and s.motivo != "varias_identidades_confirmadas":
                r.ambigua, r.candidatas, r.motivo = True, list(s.candidatas), s.motivo
            if s.pendiente and not r.ambigua:
                r.pendiente, r.motivo = True, s.motivo
            res[g] = r
    return res, equivalencias


def comunes_de(vistas: list[frozenset], M) -> set:
    """Átomos de M que ve todo lector que ve alguno de M (el nombre y el id de una entidad salen de ahí)."""
    M = set(M)
    lect = [V for V in vistas if V & M]
    return {x for x in M if all(x in V for V in lect)}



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
