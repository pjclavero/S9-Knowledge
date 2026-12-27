"""Audiencias en la identidad (24-12-2026, B02.4). Regla del propietario: para cualquier audiencia (cualquier conjunto
de niveles y destinatarios), las entidades que ve deben ser las mismas que saldrían usando solo la evidencia que ve;
o más separadas, y entonces con una equivalencia que esa audiencia sí ve; o pendientes.

La prueba principal es la propiedad: escenarios generados (varias fuentes por nombre, siete o más grupos del mismo
nombre, partida + referencia + secreto + dos personajes, fragmentos sin clasificar, uno o dos lotes, varios órdenes)
comparados, para cada audiencia, con procesar solo su evidencia con el mismo verificador determinista. Se cuenta
cuántas veces cae en «más separado» y en «pendiente», para que no pueda pasar separándolo todo. Después, un caso por
hallazgo de la revisión y la regresión de los lotes de un solo nivel. Nombres inventados."""
from __future__ import annotations

import dataclasses
import functools
import os
import random
from collections import Counter

import pytest

from s9k_contrato.comun import AmbitoRef, Etiqueta, NivelVisibilidad, comparar_restriccion
from s9k_contrato.conocimiento import Alias, AliasKind, Evidence, IdentityOp
from s9k_contrato.ids import ambito_raiz, derive_id, sha256_de
from s9k_contrato.motor import EntityCandidate

from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, VAULT, contexto, documento_stanza, fragmento
from s9k_engine import MotorIntegrado
from test_ronda5 import sin_violaciones

P1 = AmbitoRef(ambito_id=derive_id("amb", VAULT, "p1"), nivel="partida", cadena=[ambito_raiz(VAULT)])
PERSONAS = {"T1": ("Aldo Ferro", "Zorro Gris"), "T2": ("Bruno Lasa", "Halcón Rojo"), "T3": ("Aldo Ferro", None),
            "T4": ("Ciro Vela", "Lobo Pardo")}
#: Lugares con iniciales distintas entre sí y de las personas: ninguna variante gráfica entre ellos.
LUGARES = ["Duna Blanca", "Ermita Vieja", "Fuente Mora", "Golfo Azul", "Isla Plata", "Jara Verde", "Kiosco Real",
           "Mina Seca", "Nava Larga", "Ojos Negros", "Pozo Hondo", "Quinta Sola", "Río Manso", "Sierra Fría",
           "Torre Alta", "Umbría Baja", "Villa Roca", "Yeguada Nueva"]
NIVELES = ["general", "referencia", "partida", "secreto", "personaje", None]
NOMBRES = {n for p in PERSONAS.values() for n in p if n}


def _e():
    out = [("entidad", lugar, {"tipo_es": "ciudad"}) for lugar in LUGARES]
    for nombre, apodo in {p for p in PERSONAS.values()}:
        out.append(("entidad", nombre, {"tipo_es": "persona"}))
        if apodo:
            out.append(("entidad", f"el {apodo}", {"tipo_es": "persona"}))
            out.append(("alias", f"{nombre}, a quien llaman el {apodo}",
                        {"nombre": nombre, "alias": f"el {apodo}", "tipo_alias": "apodo"}))
    return out


E = _e()


def frase(forma, nombre, apodo, lugar) -> tuple[str, list, set]:
    if forma == "apodo":
        return f"Ayer el {apodo} atacó {lugar}.", [(apodo, "PER"), (lugar, "LOC")], {"atacó"}
    if forma == "dicho":
        return (f"{nombre}, a quien llaman el {apodo}, defendió {lugar}.",
                [(nombre, "PER"), (apodo, "PER"), (lugar, "LOC")], {"defendió", "llaman"})
    return f"{nombre} llegó a {lugar}.", [(nombre, "PER"), (lugar, "LOC")], {"llegó"}


def fuente(texto, nivel, clave=None, **extra):
    """Cada fragmento es su propio documento; los ids salen del texto (no del orden)."""
    clave = clave or texto
    base = fragmento(texto).model_dump()
    return type(fragmento(texto)).model_validate({
        **base, "visibilidad_documental": nivel, "document_id": derive_id("doc", VAULT, clave),
        "chunk_id": derive_id("chk", VAULT, clave, "0"), "source_hash": sha256_de(clave.encode()),
        "ambito": P1.model_dump(), **extra})


def publicada(nombre, cita, nivel="general", alias=()):
    eid = derive_id("ent", VAULT, "publicada", nombre, cita)
    ev = Evidence(evidence_id=derive_id("evd", VAULT, cita), document_id=derive_id("doc", VAULT, "otro", cita),
                  source_hash="sha256:" + "1" * 64, chunk_id=derive_id("chk", VAULT, "otro", cita), quote=cita,
                  char_start=0, char_end=len(cita), anchor_verified=True)
    return EntityCandidate(entity_id=eid, preferred_label=nombre, entity_type=Etiqueta(code="persona", label_es="persona"),
                           aliases=list(alias), evidences=[ev], retrieved_by=["nombre_exacto"], similarity=0.99,
                           nivel_visibilidad=nivel, ambito_id=ambito_raiz(VAULT))


#: Como B (`escritor/candidatas.py`): máximo de evidencias de una candidata (límite declarado: las demás no llegan).
MAX_EVIDENCIAS = 20


class Busqueda:
    """Candidatas publicadas por nombre o alias, con el alcance aplicado como B (`busqueda.en_alcance`): nivel de la
    candidata menor o igual que el del alcance; sin alcance o sin clasificar, solo `general`. Como B
    (`find_contextual_detallado`), busca el nombre del perfil y sus alias. Registra cada consulta."""

    def __init__(self, candidatas=(), niveles_ev=None, privacidad=None, citas_nombre=None, semanticas=()):
        self.candidatas = list(candidatas)
        self.niveles_ev = niveles_ev or {}
        self.privacidad = privacidad or {}          # cita o entidad -> clase de privacidad (sin dato, `publico`)
        self.citas_nombre = citas_nombre or {}      # entidad -> citas que prueban su nombre preferido (sin dato: todas)
        self.semanticas = set(semanticas)           # entidades que solo devuelve la vía semántica
        self.consultas = []

    def find(self, vault_id, names, limit=10, *, alcance=None):
        return []

    def get(self, vault_id, entity_ids, *, alcance=None):
        """Como B: lo fuera del alcance no se devuelve, y de lo demás solo las citas y alias que el alcance ve; la
        privacidad, siempre como `publico` (la consulta contextual, con la del perfil)."""
        return [x for x in (self._filtrar(c, alcance, "publico") for c in self.candidatas if c.entity_id in entity_ids)
                if x]

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        nivel = None if alcance is None else alcance.nivel_lote
        self.consultas.append((profile.name, tuple(profile.context), tuple(profile.aliases),
                               None if nivel is None else str(nivel)))
        buscadas = {_sin_articulo(n) for n in [profile.name, *profile.aliases]}
        palabras = {w for n in buscadas for w in n.split()}
        out = []
        for c in self.candidatas:
            semantica = c.entity_id in self.semanticas
            c = self._filtrar(c, alcance, str(getattr(profile.privacy, "value", profile.privacy) or "publico"))
            if c is None:
                continue
            suyos = {_sin_articulo(c.preferred_label)} | {_sin_articulo(a.text) for a in c.aliases}
            if semantica:
                # Vía semántica: algo parecido en los nombres que ve el alcance (aquí, una palabra en común).
                if palabras & {w for n in suyos for w in n.split()}:
                    out.append(c.model_copy(update={"retrieved_by": ["semantica"], "similarity": 0.8}))
            elif suyos & buscadas:
                out.append(c)
        return out[:limit]

    def _filtrar(self, c, alcance, privacidad="publico"):
        nivel = None if alcance is None else alcance.nivel_lote
        rango = {"publico": 0, "privado": 1, "reservado": 2}
        # Como B (`busqueda._filtrar`): de lo que admite la privacidad pedida, las citas, y los alias con todas sus
        # citas admitidas.
        c = c.model_copy(update={
            "evidences": [e for e in c.evidences
                          if rango[self.privacidad.get(e.evidence_id, "publico")] <= rango[privacidad]],
            "aliases": [a for a in c.aliases
                        if all(rango[self.privacidad.get(x, "publico")] <= rango[privacidad] for x in a.evidence_ids)]})

        def cabe(c):
            """Exactamente `busqueda.en_alcance` de B (equipo-b/integracion, `s9k_integracion/busqueda.py`)."""
            n = c.nivel_visibilidad
            if n is None or str(n) == "pendiente_clasificacion":
                return False
            if alcance is None:
                return c.ambito_id == ambito_raiz(VAULT) and str(n) == "general"
            if c.ambito_id not in {alcance.ambito_id, *alcance.cadena}:
                return False
            if nivel is None or str(nivel) == "pendiente_clasificacion":
                return str(n) == "general"
            return comparar_restriccion(n, nivel) in ("menor", "igual")
        def ve_cita(x):
            n = self.niveles_ev.get(x, "general")
            if nivel is None or str(nivel) == "pendiente_clasificacion":
                return n == "general"
            return n != "pendiente_clasificacion" and comparar_restriccion(n, nivel) in ("menor", "igual")
        if not cabe(c):
            return None
        if rango[self.privacidad.get(c.entity_id, "publico")] > rango[privacidad]:
            # Como B: la entidad que la privacidad no admite sale vacía (sin citas, alias ni descripción).
            return c.model_copy(update={"aliases": [], "evidences": [], "description_es": None})
        # Como B (`escritor/candidatas.py`): un alias, si tiene alguna cita visible; el nombre preferido, si alguna
        # cita que no es solo de alias es visible (si no, el primer alias visible pasa a nombre; sin ningún nombre
        # visible no se ofrece); primero las citas que prueban nombre y alias y, como mucho, `MAX_EVIDENCIAS`.
        evs = [e for e in c.evidences if ve_cita(e.evidence_id)]
        alias = [a for a in c.aliases if any(ve_cita(x) for x in a.evidence_ids)]
        de_alias = {x for a in c.aliases for x in a.evidence_ids}
        nombre = c.preferred_label
        if c.entity_id in self.citas_nombre:
            ve_nombre = bool(set(self.citas_nombre[c.entity_id]) & {e.evidence_id for e in evs})
        else:
            ve_nombre = any(e.evidence_id not in de_alias for e in evs)
        if not ve_nombre:
            if not alias:
                return None
            nombre, alias = alias[0].text, alias[1:]
        if not evs:
            return None
        prueba = {x for a in alias for x in a.evidence_ids}
        evs = sorted(evs, key=lambda e: e.evidence_id not in prueba)[:MAX_EVIDENCIAS]
        return c.model_copy(update={"evidences": evs, "aliases": alias, "preferred_label": nombre})


def _sin_articulo(texto: str) -> str:
    """La vía textual de B: sin mayúsculas ni el artículo inicial («el Zorro Gris» ~ «Zorro Gris»)."""
    t = texto.casefold().split()
    return " ".join(t[1:] if t[:1] in (["el"], ["la"]) else t)


def juez(verdad: dict, dudosa=lambda citas: False):
    """Verificador determinista: cada cita (frase) designa a la persona `verdad[frase]`. «misma» si todas las citas
    designan a la misma; en un par (con lado b), «distinta» si no; en una conjunta, «insuficiente» (se pregunta par a
    par). `dudosa(citas)`: «insuficiente» para esas citas."""
    def identidad(el):
        a, b = list(el["citas"]), list(el.get("citas_candidata", []))
        ids = {verdad.get(c) for c in a + b}
        if None in ids or dudosa(set(a + b)):
            return "insuficiente"
        if len(ids) == 1:
            return "misma"
        return "distinta" if b else "insuficiente"
    return VerificadorFalso(identidad=identidad)


class Agotado(RuntimeError):
    codigo, retryable = "presupuesto_agotado", True


def juez_sin_presupuesto(verdad):
    """El mismo juez, pero la segunda petición de identidad se queda sin presupuesto (la primera es la de siempre;
    la segunda, en un lote mezclado, la pregunta por audiencia)."""
    base = juez(verdad)

    class Ver(VerificadorFalso):
        def generate(self, req):
            if "verificador de identidad" in (req.system or ""):
                self.n = getattr(self, "n", 0) + 1
                if self.n == 2:
                    raise Agotado("presupuesto de inferencia agotado")
            return super().generate(req)
    return Ver(identidad=base.identidad)


def correr(chunks, docs, ver, candidatas=(), motor=None, niveles_ev=None, privacidad=None, **busqueda):
    motor = motor or MotorIntegrado(analizador=AnalizadorFalso(docs))
    b = Busqueda(candidatas, niveles_ev, privacidad, **busqueda)
    ctx = dataclasses.replace(contexto(GeneradorFalso(E, []), ver, b), ambito=P1)
    lote = motor.process(list(chunks), ctx)
    sin_violaciones(lote, *chunks)
    return lote, b, motor


# ---------------------------------------------------------------- lectores (la decisión del contrato, como el motor)
_CON_DOC = {"personaje", "grupo", "usuario"}


def nivel_ch(ch) -> str | None:
    return ch.visibilidad_documental.value if ch.visibilidad_documental is not None else None


#: Átomo de un nivel suelto (el de una restricción propuesta): lo ve quien ve ese nivel.
NIVEL = "nivel:"


def lectores(chunks, niveles=()) -> list[frozenset]:
    """Fragmentos que ve cada lector real: `decidir_visibilidad` del contrato con los contextos sintéticos de
    `s9k_engine.lectores` (los mismos que usa el motor; los resultados escritos a mano de los escenarios dirigidos
    fijan además qué lectores salen). `niveles`: los de las restricciones propuestas del lote; cada lector lleva
    además `NIVEL + nivel` de los que ve."""
    from s9k_engine.lectores import vistas_de_lectores
    atomos = {c.chunk_id: (nivel_ch(c), c.document_id if nivel_ch(c) in _CON_DOC else "", P1.ambito_id)
              for c in chunks}
    # Una restricción de personaje o grupo no dice de qué documento: la ve quien tenga una concesión sobre ella (ningún
    # lector sintético) y quien dirige (DO-17); se modela como lo que ve quien dirige.
    atomos.update({NIVEL + n: ("director" if n in _CON_DOC else n, "", P1.ambito_id) for n in niveles})
    return vistas_de_lectores(VAULT, P1, atomos)


def restricciones(lotes) -> list[str]:
    return sorted({o.restriccion_propuesta.nivel.value for lo in lotes for o in lo.identity_operations
                   if o.restriccion_propuesta is not None})


def eq_visible(op, chunk_ev, visibles) -> bool:
    """Una equivalencia la ve quien ve todas sus citas y, si la tiene, el nivel de su restricción propuesta."""
    r = op.restriccion_propuesta
    return all(chunk_ev.get(x) in visibles for x in op.evidence_ids) and (
        r is None or NIVEL + r.nivel.value in visibles)


def como_un_nivel(ch):
    """El mismo fragmento como si todo fuera de un solo nivel: la ejecución de referencia de un lector no sabe de
    audiencias (es la de su evidencia sola, por el camino de un nivel)."""
    return type(ch).model_validate({**ch.model_dump(), "visibilidad_documental": "general"})


# ---------------------------------------------------------------- escenarios
def escenario(semilla: int):
    """(fragmentos, documentos de Stanza, verdad, primer lote o None, sin presupuesto)."""
    rng = random.Random(semilla)
    muchos = semilla % 4 == 3
    n = rng.randint(8, 10) if muchos else rng.randint(6, 9)
    lugares = rng.sample(LUGARES, n)
    filas = []
    aldos = 0
    for i in range(n):
        if muchos and i < 8:                       # siete o más grupos del mismo nombre (una sola persona)
            t, forma = "T1", "nombre"
        else:
            # Hasta cinco «Aldo Ferro» fuera de `muchos`: con más, las tandas de la pregunta conjunta dejan pares sin
            # preguntar y la ejecución propia los deja pendientes por su cuenta (no es una cuestión de audiencias).
            t = rng.choice(["T2", "T4"] if muchos or aldos >= 5 else ["T1", "T1", "T2", "T3", "T4"])
            forma = rng.choice(["nombre", "apodo", "dicho"]) if PERSONAS[t][1] else "nombre"
            aldos += forma != "apodo" and PERSONAS[t][0] == "Aldo Ferro"
        filas.append((t, forma, rng.choice(NIVELES), lugares[i]))
    if semilla % 4 == 0:                           # partida + referencia + secreto + dos personajes
        for k, nivel in enumerate(["partida", "referencia", "secreto", "personaje", "personaje"]):
            t, forma, _, lugar = filas[k]
            filas[k] = (t, forma, nivel, lugar)
    # Dos lotes en las semillas impares: el primero, los de índice par (niveles mezclados, fijo para cada orden).
    primer = tuple(range(0, n, 2)) if semilla % 2 == 1 else None
    # Revisión de b0524464 (1): en las impares, los fragmentos de personaje son de UN diario con varios fragmentos (en
    # los dos lotes: el segundo encuentra citas suyas ya publicadas); en las demás, cada uno su documento.
    diarios = {i: "diario-de-la-semilla" for i, f in enumerate(filas) if f[2] == "personaje"} if semilla % 2 else None
    return (*_construir(filas, diarios), primer, False)


#: Escenarios dirigidos (fijos): (filas, primer lote o None, sin presupuesto). Su resultado está escrito a mano en
#: `ESPERADO`, además de pasar por el comparador.
DIRIGIDOS = {
    # Un nombre y un apodo generales que solo une una fuente secreta.
    "solo_lo_secreto_une_nombre_y_apodo": ([("T1", "nombre", "general", "Duna Blanca"),
                                            ("T1", "apodo", "general", "Ermita Vieja"),
                                            ("T1", "dicho", "secreto", "Fuente Mora")], None, False),
    # Lo mismo con un personaje (E1: lo concedido de su documento) sobre fuentes de partida.
    "un_personaje_une_nombre_y_apodo": ([("T1", "nombre", "partida", "Golfo Azul"),
                                         ("T1", "apodo", "partida", "Isla Plata"),
                                         ("T1", "dicho", "personaje", "Jara Verde")], None, False),
    # La cita que enlaza está en medio y es más restringida que las dos de los extremos (general y partida).
    "cita_restringida_en_medio": ([("T1", "nombre", "general", "Kiosco Real"),
                                   ("T1", "dicho", "secreto", "Mina Seca"),
                                   ("T1", "apodo", "partida", "Nava Larga")], None, False),
    # Dos lotes: el primero publica a Aldo y al Zorro por separado; en el segundo, una fuente secreta confirma las dos.
    "publicada_confirmada_que_otra_ve_separada": ([("T1", "nombre", "general", "Ojos Negros"),
                                                   ("T1", "apodo", "general", "Pozo Hondo"),
                                                   ("T1", "dicho", "secreto", "Quinta Sola")], (0, 1), False),
    # Primer lote mezclado: Aldo general y el apodo dicho en secreto se unen; en el segundo, el Zorro general no
    # recibe esa candidata con su alcance (su alias solo tiene cita secreta), pero quien ve lo secreto sí: la propone
    # como equivalencia restringida a secreto (decisión del organizador: el orden de ingesta no cambia el resultado).
    "primer_lote_mezclado_alias_secreto": ([("T1", "nombre", "general", "Río Manso"),
                                            ("T1", "dicho", "secreto", "Sierra Fría"),
                                            ("T1", "apodo", "general", "Torre Alta")], (0, 1), False),
    # Lo mismo al revés: primero el Zorro general, después Aldo y el apodo dicho en secreto. Cada lector, lo mismo.
    "primer_lote_general_alias_secreto_despues": ([("T1", "nombre", "general", "Río Manso"),
                                                   ("T1", "dicho", "secreto", "Sierra Fría"),
                                                   ("T1", "apodo", "general", "Torre Alta")], (2,), False),
    # Sin presupuesto para la pregunta de quien dirige: sus fragmentos quedan pendientes.
    "sin_presupuesto_para_la_pregunta_por_audiencia": ([("T1", "nombre", "general", "Umbría Baja"),
                                                        ("T1", "nombre", "general", "Villa Roca"),
                                                        ("T1", "dicho", "secreto", "Yeguada Nueva")], None, True),
}


def dirigido(clave: str):
    filas, primer, agotado = DIRIGIDOS[clave]
    return (*_construir(filas), primer, agotado)


def _construir(filas, diarios=None):
    """`diarios[i]`: clave del documento del fragmento i (varios fragmentos seguidos del mismo documento)."""
    chunks, docs, verdad = [], {}, {}
    pos: dict = {}
    for i, (t, forma, nivel, lugar) in enumerate(filas):
        nombre, apodo = PERSONAS[t]
        texto, ner, verbos = frase(forma, nombre, apodo, lugar)
        if diarios and i in diarios:
            d = diarios[i]
            ini, k = pos.get(d, (0, 0))
            pos[d] = (ini + len(texto) + 1, k + 1)
            ch = fuente(texto, nivel, document_id=derive_id("doc", VAULT, d), sequence=k, char_start=ini,
                        char_end=ini + len(texto))
        else:
            ch = fuente(texto, nivel)
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=ner, verbos=verbos)
        verdad[texto] = t
    return chunks, docs, verdad


def de_persona(m) -> bool:
    return any(n in m.text for n in NOMBRES)


def _minimo(niveles):
    """El nivel que todos los demás contienen (el menos restrictivo), o `general` si son incomparables."""
    for n in niveles:
        if all(comparar_restriccion(n, x) in ("menor", "igual") for x in niveles):
            return n
    return "general"


def publicadas_de(lote, por_id) -> tuple[list[EntityCandidate], dict]:
    """Lo que el escritor publicaría del primer lote, como candidatas del segundo: con el nivel menos restrictivo de
    sus citas y, aparte, el nivel de cada cita (la búsqueda simulada filtra citas y alias como B)."""
    evs = {e.evidence_id: e for e in lote.evidences}
    niveles_ev = {e.evidence_id: nivel_ch(por_id[e.chunk_id]) or "pendiente_clasificacion"
                  for e in lote.evidences if e.chunk_id in por_id}
    cands = []
    for e in lote.entities:
        if e.is_event or e.decision.status.value != "sustentado" or e.entity_type.code != "persona":
            continue
        ns = [niveles_ev.get(x, "general") for x in e.evidence_ids]
        cands.append(EntityCandidate(entity_id=e.entity_id, preferred_label=e.preferred_label,
                                     entity_type=e.entity_type, aliases=e.aliases,
                                     evidences=[evs[x] for x in e.evidence_ids][:20], retrieved_by=["nombre_exacto"],
                                     similarity=0.99, nivel_visibilidad=_minimo(ns), ambito_id=ambito_raiz(VAULT)))
    return cands, niveles_ev


def global_(chunks, docs, verdad, primer, orden, agotado=False):
    """El lote (o los dos lotes, con `primer` los índices del primero) en un orden dado. `agotado`: el verificador
    del lote mezclado se queda sin presupuesto en su segunda pregunta de identidad."""
    nuevo = (lambda: juez_sin_presupuesto(verdad)) if agotado else (lambda: juez(verdad))
    if primer is None:
        return [correr([chunks[i] for i in orden], docs, nuevo())[0]]
    uno = [chunks[i] for i in orden if i in primer]
    dos = [chunks[i] for i in orden if i not in primer]
    lote1 = correr(uno, docs, juez(verdad))[0]
    cands, niveles_ev = publicadas_de(lote1, {c.chunk_id: c for c in chunks})
    return [lote1, correr(dos, docs, nuevo(), cands, niveles_ev=niveles_ev)[0]]


def canonico(lotes):
    menciones = sorted((m.mention_id, m.entity_id) for lo in lotes for m in lo.mentions)
    entidades = sorted((e.entity_id, e.preferred_label, e.decision.status.value, tuple(sorted(e.evidence_ids)))
                       for lo in lotes for e in lo.entities)
    eq = sorted((tuple(sorted(o.entity_ids)), tuple(sorted(o.evidence_ids))) for lo in lotes
                for o in lo.identity_operations if o.op == IdentityOp.equivalencia)
    return menciones, entidades, eq


def _sust(e) -> bool:
    return e is not None and e.decision.status.value == "sustentado"


def comparar(lotes, ref, visibles, menores, nivel_de, cuenta: Counter, fallos: list, etiqueta: str, rehacer=None):
    """Para un lector: el lote, filtrado a lo que ve, es el de su propia ejecución (`ref`, su evidencia sola por el
    camino de un nivel). Diferencias admitidas, cada una contada aparte:
    - `mas_separado`: partes unidas por equivalencias aceptadas cuya prueba ve;
    - `pendiente`: fragmentos que el lote deja pendientes (presupuesto), fuera de la comparación;
    - `por_lector_menor`: lo que su ejecución deja pendiente lo publica un lector que ve menos y lo ve entero.
    Separado entre lotes ya no se admite (decisión del organizador: el orden de ingesta no cambia el resultado).
    En lo igual, para entidades de un solo nivel y un solo lote: nombre, tipo, alias y motivo idénticos. Ninguna
    mención lleva una candidata que este lector no ve, y nada que su ejecución separa acaba unido."""
    pend = {c for lo in lotes for c in lo.chunk_ids_pending}
    cuenta["pendiente"] += len(visibles & pend)
    vis = visibles - pend
    ent_o = {e.entity_id: e for lo in lotes for e in lo.entities}
    ent_r = {e.entity_id: e for e in ref.entities}
    lote_de = {e.entity_id: k for k, lo in enumerate(lotes) for e in lo.entities}
    chunk_ev = {e.evidence_id: e.chunk_id for lo in lotes for e in lo.evidences}
    menciones_o = [m for lo in lotes for m in lo.mentions if de_persona(m)]
    o = {m.mention_id: m for m in menciones_o if m.chunk_id in vis}
    r = {m.mention_id: m for m in ref.mentions if m.chunk_id in vis and de_persona(m)}
    if set(o) != set(r):
        fallos.append((etiqueta, "menciones distintas", sorted(set(o) ^ set(r))))
        return
    ve_ent = {e.entity_id for lo in lotes for e in lo.entities if any(chunk_ev.get(x) in visibles for x in e.evidence_ids)}
    for m in o.values():
        fuera = [c for c in m.candidate_entity_ids if c not in ve_ent]
        if fuera:
            fallos.append((etiqueta, "candidata que este lector no ve", m.text, fuera))
    padre: dict = {}

    def raiz(x):
        padre.setdefault(x, x)
        while padre[x] != x:
            x = padre[x]
        return x
    # Revisión de b0524464 (5): el escritor guarda UNA equivalencia por par (`escritor/lote.py`, `_equivalencias`: las
    # publicables del mismo par se consolidan en un nodo, con la unión de sus citas). Se agrupan por par como él: el par
    # vale para este lector solo si las ve todas, y los pares con más de una se cuentan aparte.
    por_par: dict = {}
    for lo in lotes:
        for op in lo.identity_operations:
            if op.op == IdentityOp.equivalencia and op.decision.auto_accepted:
                por_par.setdefault(frozenset(op.entity_ids), []).append(op)
    cuenta["equivalencias_del_mismo_par"] += sum(1 for ops in por_par.values() if len(ops) > 1)
    # Documentos de personaje o grupo de las evidencias de cada entidad (los del enlace en que se apoya su equivalencia).
    ev_de = {e.entity_id: [*e.evidence_ids, *(x for a in e.aliases for x in a.evidence_ids)]
             for lo in lotes for e in lo.entities}
    doc_de = {c: d for c, (n, d) in nivel_de.items() if n in _CON_DOC}

    def docs_de(op) -> set:
        return {doc_de[chunk_ev[x]] for y in op.entity_ids for x in ev_de.get(y, []) if chunk_ev.get(x) in doc_de}
    ve_docs = {doc_de[c] for c in visibles if c in doc_de}
    padre_doc: dict = {}

    def raiz_doc(x):
        padre_doc.setdefault(x, x)
        while padre_doc[x] != x:
            x = padre_doc[x]
        return x
    for par_, ops in por_par.items():
        a, b = sorted(par_)
        if all(eq_visible(o, chunk_ev, visibles) for o in ops):
            padre[raiz(a)] = raiz(b)
            padre_doc[raiz_doc(a)] = raiz_doc(b)
        # Restringida a un documento de personaje o grupo (`RestriccionPropuesta` no tiene destinatario: solo la ven
        # quien dirige y quien tenga una concesión). Para el lector de ESE documento (ve una cita de la entidad en él)
        # se cuenta aparte, con su motivo (revisión, 3: si no ve el documento del enlace, es fallo).
        elif all(o.restriccion_propuesta is not None
                 and o.restriccion_propuesta.nivel.value in _CON_DOC
                 and all(chunk_ev.get(x) in visibles for x in o.evidence_ids) and docs_de(o) & ve_docs for o in ops):
            padre_doc[raiz_doc(a)] = raiz_doc(b)

    def chunks_de(eid):
        return {m.chunk_id for m in menciones_o if m.entity_id == eid}

    def por_menor(eid) -> bool:
        cs = chunks_de(eid)
        for vis2, ref2 in menores:
            if cs <= vis2:
                ids = {m.entity_id for m in ref2.mentions if de_persona(m) and m.chunk_id in cs}
                e2 = {e.entity_id: e for e in ref2.entities}
                if len(ids) == 1 and _sust(e2.get(next(iter(ids)))):
                    return True
        return False
    unidas: dict = {}
    for er in sorted({m.entity_id for m in r.values() if m.entity_id}):
        ks = [k for k in r if r[k].entity_id == er]
        partes = {o[k].entity_id for k in ks}
        for x in partes - {None}:
            unidas.setdefault(x, set()).add(er)
        if None in partes:
            fallos.append((etiqueta, "mención sin entidad que su ejecución resuelve", er))
            continue
        sr = _sust(ent_r.get(er))
        if len(partes) == 1:
            eo = ent_o.get(next(iter(partes)))
            if _sust(eo) == sr:
                cuenta["igual"] += 1
                cs = chunks_de(eo.entity_id) if eo is not None else set()
                if eo is not None and cs <= vis and len({nivel_de[c] for c in cs}) == 1 and len(lotes) == 1:
                    x, y = eo, ent_r[er]
                    a = (x.preferred_label, x.entity_type.code, sorted(al.text for al in x.aliases),
                         x.decision.reason_code)
                    b = (y.preferred_label, y.entity_type.code, sorted(al.text for al in y.aliases),
                         y.decision.reason_code)
                    if a != b:
                        fallos.append((etiqueta, "entidad distinta de la de su ejecución", a, b))
            elif _sust(eo) and por_menor(eo.entity_id):
                cuenta["por_lector_menor"] += 1
            else:
                fallos.append((etiqueta, "estado distinto del de su ejecución", er, _sust(eo), sr))
        elif len({raiz(x) for x in partes}) == 1:
            cuenta["mas_separado"] += 1
        elif not sr and all(not _sust(ent_o.get(x)) or por_menor(x) for x in partes):
            cuenta["por_lector_menor"] += 1
        elif len({raiz_doc(x) for x in partes}) == 1:
            cuenta["restringida_a_documento_sin_concesion"] += 1
        else:
            fallos.append((etiqueta, "más separado sin equivalencia aceptada y visible", er, sorted(map(str, partes)),
                           diagnostico(lotes, partes, ks, r, vis, nivel_de, lote_de, chunk_ev, visibles, rehacer)))
    for x, ers in sorted(unidas.items()):
        if len(ers) > 1 and not por_menor(x):
            fallos.append((etiqueta, "unido lo que su ejecución separa", x, sorted(ers)))


def diagnostico(lotes, partes, ks, r, vis, nivel_de, lote_de, chunk_ev, visibles, rehacer) -> dict:
    """Para entender un «más separado» sin equivalencia: niveles del lector, de qué lote y niveles es cada parte, las
    equivalencias entre las partes (aceptada, restricción, niveles de sus citas, visible) y si la ejecución del lector
    sin sus documentos de personaje, grupo o usuario también las une (si no, depende de ellos: decisión B)."""
    def niv(c):
        return str(nivel_de[c][0])
    chunks_p = {x: sorted({niv(m.chunk_id) for lo in lotes for m in lo.mentions if m.entity_id == x
                           and m.chunk_id in nivel_de}) for x in partes}
    eqs = [(o.decision.auto_accepted, o.restriccion_propuesta and o.restriccion_propuesta.nivel.value,
            sorted(niv(chunk_ev[x]) for x in o.evidence_ids if chunk_ev.get(x) in nivel_de),
            eq_visible(o, chunk_ev, visibles))
           for lo in lotes for o in lo.identity_operations
           if o.op == IdentityOp.equivalencia and set(o.entity_ids) <= partes]
    # `vis` lleva también las marcas `NIVEL` de las restricciones que ve (no son fragmentos): se dicen aparte.
    frag = {c for c in vis if c in nivel_de}
    info = {"lector": sorted({niv(c) for c in frag}), "restricciones_que_ve": sorted(c for c in vis if c not in nivel_de),
            "partes": {str(x)[-6:]: (lote_de.get(x), chunks_p[x])
                                                                 for x in partes}, "equivalencias": eqs}
    if rehacer is not None:
        sin_doc = {c for c in frag if niv(c) not in _CON_DOC}
        if sin_doc != frag and not all(r[k].chunk_id in sin_doc for k in ks):
            info["sin_documentos_restringidos"] = "alguna mención es de un documento restringido"
        elif sin_doc != frag:
            ref2 = rehacer(sin_doc)
            ids = {m.entity_id for m in ref2.mentions if m.mention_id in set(ks)}
            info["sin_documentos_restringidos"] = "las une" if len(ids) == 1 else "no las une: depende de ellos"
    return info


SEMILLAS = range(8)
CASOS = [*SEMILLAS, *DIRIGIDOS]


@functools.lru_cache(maxsize=None)
def resultado(semilla):
    """`semilla`: un entero (escenario aleatorio) o el nombre de un escenario dirigido. Todos los lectores."""
    chunks, docs, verdad, primer, agotado = escenario(semilla) if isinstance(semilla, int) else dirigido(semilla)
    rng = random.Random(1000 + semilla if isinstance(semilla, int) else f"orden-{semilla}")
    ordenes = [list(range(len(chunks))), list(reversed(range(len(chunks)))), rng.sample(range(len(chunks)), len(chunks))]
    corridas = [global_(chunks, docs, verdad, primer, o, agotado) for o in ordenes]
    cuenta, fallos = Counter(), []
    for i, c in enumerate(corridas[1:], start=1):
        if canonico(c) != canonico(corridas[0]):
            fallos.append((f"semilla {semilla}", f"el orden {i} cambia el resultado"))
    lotes = corridas[0]
    nivel_de = {c.chunk_id: (nivel_ch(c), c.document_id) for c in chunks}
    refs = []
    for L in lectores(chunks, restricciones(lotes)):
        propios = [como_un_nivel(c) for c in chunks if c.chunk_id in L]
        if propios:
            refs.append((frozenset(L), correr(propios, docs, juez(verdad))[0]))
    def rehacer(ids):
        return correr([como_un_nivel(c) for c in chunks if c.chunk_id in ids], docs, juez(verdad))[0]
    for L, ref in refs:
        menores = [(L2, r2) for L2, r2 in refs if L2 < L]
        comparar(lotes, ref, set(L), menores, nivel_de, cuenta, fallos, f"semilla {semilla}, lector {len(L)} fragmentos",
                 rehacer)
    return cuenta, fallos


@pytest.mark.parametrize("semilla", CASOS)
def test_propiedad_cada_lector_ve_lo_de_su_evidencia(semilla):
    _, fallos = resultado(semilla)
    assert not fallos, fallos


def test_propiedad_no_pasa_separandolo_todo(capsys):
    total = Counter()
    for s in CASOS:
        total.update(resultado(s)[0])
    linea = (f"Propiedad por lectores: {total['igual']} iguales, {total['mas_separado']} más separadas con "
             f"equivalencia, {total['pendiente']} pendientes (fragmentos), {total['por_lector_menor']} publicadas por "
             f"un lector que ve menos, {total['restringida_a_documento_sin_concesion']} con equivalencia restringida a "
             f"un documento que solo ve quien dirige (límite del contrato: la restricción no tiene destinatario), "
             f"{total['equivalencias_del_mismo_par']} pares con más de una equivalencia (el escritor guarda una)")
    with capsys.disabled():
        print("\n" + linea)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    casos = sum(v for k, v in total.items() if k != "equivalencias_del_mismo_par")
    # Mínimos de las tres clases: ni pasa separándolo todo ni deja sin ejercer la separación o lo pendiente.
    assert casos and total["igual"] >= 0.6 * casos, linea
    assert total["mas_separado"] >= 4, linea
    assert total["pendiente"] >= 1, linea


# ---------------------------------------------------------------- resultados escritos a mano
def _esperado(clave):
    """Por escenario: entidades del lote (filas de sus menciones de persona), equivalencias aceptadas (pares de
    filas), fragmentos pendientes y, por lector (filas que ve), lo que ve de eso."""
    sep = {"entidades": [[0], [1], [2]], "pendientes": []}
    if clave in ("solo_lo_secreto_une_nombre_y_apodo", "un_personaje_une_nombre_y_apodo",
                 "publicada_confirmada_que_otra_ve_separada"):
        return {**sep, "equivalencias": [[0, 2], [1, 2]],
                "lectores": {(0, 1): ([[0], [1]], []), (0, 1, 2): ([[0], [1], [2]], [[0, 2], [1, 2]])}}
    if clave == "cita_restringida_en_medio":
        return {**sep, "equivalencias": [[0, 1], [1, 2]],
                "lectores": {(0, 2): ([[0], [2]], []), (0, 1, 2): ([[0], [1], [2]], [[0, 1], [1, 2]])}}
    if clave == "primer_lote_mezclado_alias_secreto":
        # El Zorro general (2) queda aparte; quien ve lo secreto ve la equivalencia con Aldo (0 y 1), restringida a
        # secreto aunque su cita sea la general: se apoya en el alias secreto de lo publicado.
        return {"entidades": [[0, 1], [2]], "pendientes": [], "equivalencias": [[0, 2]],
                "lectores": {(0, 2): ([[0], [2]], []), (0, 1, 2): ([[0, 1], [2]], [[0, 2]])}}
    if clave == "primer_lote_general_alias_secreto_despues":
        # Al revés: el Zorro (2) ya publicado; Aldo general (0) no puede unirse a él ni a lo secreto (1) sin
        # revelarlo: tres entidades, y lo secreto (1) equivale a las dos, con citas secretas.
        return {**sep, "equivalencias": [[0, 1], [1, 2]],
                "lectores": {(0, 2): ([[0], [2]], []), (0, 1, 2): ([[0], [1], [2]], [[0, 1], [1, 2]])}}
    # Sin presupuesto: la pregunta de quien dirige lleva las tres citas (una sola tanda); sin ejecutarla, los tres
    # fragmentos pasan a pendientes (nunca procesado con algo perdido) y no se publica nada de ellos.
    return {"entidades": [], "pendientes": [0, 1, 2], "equivalencias": [],
            "lectores": {(0, 1): ([], []), (0, 1, 2): ([], [])}}


@pytest.mark.parametrize("clave", list(DIRIGIDOS))
def test_escenario_dirigido_da_lo_escrito_a_mano(clave):
    """El resultado de cada escenario dirigido, escrito a mano: no depende solo del comparador."""
    chunks, docs, verdad, primer, agotado = dirigido(clave)
    lotes = global_(chunks, docs, verdad, primer, list(range(len(chunks))), agotado)
    esp = _esperado(clave)
    fila = {c.chunk_id: i for i, c in enumerate(chunks)}
    filas_de: dict = {}
    for lo in lotes:
        for m in lo.mentions:
            if de_persona(m) and m.chunk_id in fila and m.entity_id:
                filas_de.setdefault(m.entity_id, set()).add(fila[m.chunk_id])
    pendientes = sorted({fila[c] for lo in lotes for c in lo.chunk_ids_pending})
    eqs = [(o, sorted([min(filas_de.get(x, {-1})) for x in o.entity_ids]))
           for lo in lotes for o in lo.identity_operations if o.op == IdentityOp.equivalencia]
    assert sorted(sorted(v) for v in filas_de.values()) == esp["entidades"], filas_de
    assert pendientes == esp["pendientes"]
    assert sorted(p for o, p in eqs if o.decision.auto_accepted) == esp["equivalencias"], [(p, o.decision) for o, p in eqs]
    chunk_ev = {e.evidence_id: e.chunk_id for lo in lotes for e in lo.evidences}
    lect: dict = {}
    for L in lectores(chunks, restricciones(lotes)):
        lect.setdefault(tuple(sorted(fila[c] for c in L if c in fila)), []).append(L)
    assert set(lect) == set(esp["lectores"]), sorted(lect)
    for filas_l, (entidades, equivalencias) in esp["lectores"].items():
        ve_f = set(filas_l) - set(pendientes)
        assert sorted(sorted(v & ve_f) for v in filas_de.values() if v & ve_f) == entidades, filas_l
        for L in lect[filas_l]:
            visibles = [p for o, p in eqs if o.decision.auto_accepted and eq_visible(o, chunk_ev, L)]
            assert sorted(visibles) == equivalencias, (filas_l, sorted(L))


def _unidas_por_lector(clave):
    """Lo que ve cada lector (filas de fragmentos) con las equivalencias aceptadas que ve ya unidas."""
    chunks, docs, verdad, primer, agotado = dirigido(clave)
    lotes = global_(chunks, docs, verdad, primer, list(range(len(chunks))), agotado)
    fila = {c.chunk_id: i for i, c in enumerate(chunks)}
    chunk_ev = {e.evidence_id: e.chunk_id for lo in lotes for e in lo.evidences}
    filas_de: dict = {}
    for lo in lotes:
        for m in lo.mentions:
            if de_persona(m) and m.chunk_id in fila and m.entity_id:
                filas_de.setdefault(m.entity_id, set()).add(fila[m.chunk_id])
    out = {}
    for L in lectores(chunks, restricciones(lotes)):
        padre = {e: e for e in filas_de}

        def raiz(x):
            while padre[x] != x:
                x = padre[x]
            return x
        for lo in lotes:
            for o in lo.identity_operations:
                if o.op == IdentityOp.equivalencia and o.decision.auto_accepted and eq_visible(o, chunk_ev, L) \
                        and all(x in padre for x in o.entity_ids):
                    padre[raiz(o.entity_ids[0])] = raiz(o.entity_ids[1])
        ve_f = {fila[c] for c in L if c in fila}
        juntas: dict = {}
        for e, fs in filas_de.items():
            if fs & ve_f:
                juntas.setdefault(raiz(e), set()).update(fs & ve_f)
        filas_l = tuple(sorted(ve_f))
        out.setdefault(filas_l, set()).add(tuple(sorted(tuple(sorted(v)) for v in juntas.values())))
    return out


def test_el_orden_de_ingesta_no_cambia_lo_que_ve_cada_lector():
    """Decisión del organizador: publicada secreta primero y general después, o al revés; para cada lector, lo mismo
    (escrito a mano): quien no ve lo secreto, Aldo y el Zorro aparte; quien lo ve, una sola persona."""
    esperado = {(0, 2): {((0,), (2,))}, (0, 1, 2): {((0, 1, 2),)}}
    assert _unidas_por_lector("primer_lote_mezclado_alias_secreto") == esperado
    assert _unidas_por_lector("primer_lote_general_alias_secreto_despues") == esperado


def test_lo_de_otro_lector_no_deja_rastro_fuera_de_su_vista():
    """Lo que solo trae la consulta de otro lector (aquí, Aldo publicado con el alias secreto) no entra en ninguna
    petición al modelo con preguntas de una vista que no lo ve, ni en menciones, entidades, candidatas, descartes ni
    avisos del lote: el mismo lote que si la búsqueda no lo tuviera, salvo la equivalencia restringida (con su
    entidad referenciada) y el uso agregado del verificador."""
    import json
    chunks, docs, verdad, primer, _ = dirigido("primer_lote_mezclado_alias_secreto")
    lote1 = correr([chunks[i] for i in primer], docs, juez(verdad))[0]
    cands, niveles_ev = publicadas_de(lote1, {c.chunk_id: c for c in chunks})
    ver_con, ver_sin = juez(verdad), juez(verdad)
    con = correr([chunks[2]], docs, ver_con, cands, niveles_ev=niveles_ev)[0]
    sin = correr([chunks[2]], docs, ver_sin)[0]
    assert any(o.op == IdentityOp.equivalencia and o.restriccion_propuesta for o in con.identity_operations)
    fuera = {"created_at", "metrics", "identity_operations", "referenced_entity_ids", "evidences"}
    assert con.model_dump(exclude=fuera) == sin.model_dump(exclude=fuera)
    de_eq = {x for o in con.identity_operations if o.restriccion_propuesta for x in o.evidence_ids}
    assert {e.evidence_id for e in con.evidences} - {e.evidence_id for e in sin.evidences} <= de_eq
    assert con.metrics.discarded_by_reason == sin.metrics.discarded_by_reason
    # Revisión de b0524464 (2): TODAS las peticiones, no solo la del enlace secreto. Cada elemento lo ven los lectores
    # que ven todos los fragmentos de sus citas; en una misma petición, todos los elementos los ven los mismos.
    vistas = lectores(chunks)
    assert any(chunks[1].text in (r.prompt or "") for r in ver_con.peticiones)
    n = 0
    for r in ver_con.peticiones:
        if "verificador de identidad" not in (r.system or ""):
            continue
        carga = json.loads(r.prompt)
        quien = set()
        for e in carga["elementos"]:
            textos = [carga.get("citas", {}).get(y, y) for y in (*e.get("citas", []), *e.get("citas_candidata", []))]
            # Cada cita, en el fragmento que la contiene (una cita que está en varios no dice de cuál es: no cuenta).
            de_cita = [[c.chunk_id for c in chunks if t in c.text or c.text in t] for t in textos]
            frag = {cs[0] for cs in de_cita if len(cs) == 1}
            assert frag, e
            quien.add(frozenset(k for k, V in enumerate(vistas) if frag <= V))
        n += 1
        assert len(quien) <= 1, r.prompt
    assert n


def test_lo_que_se_deduce_de_lo_heredado_no_se_pregunta():
    """Coste (`--restringidos`): dos diarios de personaje con «Aldo Ferro» y uno general. Cada personaje pregunta una
    vez por el suyo; quien dirige ve los dos unidos a la misma pieza general (heredado) y no pregunta por el par."""
    tercera = frase("nombre", "Aldo Ferro", None, "Golfo Azul")
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ALDO2[:1], "personaje", *ALDO2[1:]),
             (*tercera[:1], "personaje", *tercera[1:])]
    lote, chunks, _, motor, _ = _lote(filas)
    assert motor.diagnostico["identidad_por_audiencia"]["preguntas"] == 2, motor.diagnostico["identidad_por_audiencia"]
    ids = {m.entity_id for m in lote.mentions if "Aldo" in m.text}
    assert len(ids) == 1, ids


def test_consulta_de_otros_lectores_acotada():
    """Cota: cada pieza consulta una vez con su alcance y una con cada nivel máximo de lector que su alcance no
    cubre (referencia, secreto, futuro y personaje, la de quien dirige); solo si aparece algo nuevo, los intermedios
    (director; partida solo si aparece en director). Lo de la consulta propia no se repite."""
    chunks, docs, verdad, primer, _ = dirigido("primer_lote_mezclado_alias_secreto")
    lote1 = correr([chunks[i] for i in primer], docs, juez(verdad))[0]
    cands, niveles_ev = publicadas_de(lote1, {c.chunk_id: c for c in chunks})
    _, b, _ = correr([chunks[2]], docs, juez(verdad), cands, niveles_ev=niveles_ev)
    por_nombre: dict = {}
    for nombre, _, _, nivel in b.consultas:
        por_nombre.setdefault(nombre, []).append(nivel)
    zorro = next(v for k, v in por_nombre.items() if "Zorro" in k)
    otros = [v for k, v in por_nombre.items() if "Zorro" not in k]
    assert zorro == ["general", "referencia", "secreto", "futuro", "personaje", "director"], por_nombre
    assert otros and all(v == ["general", "referencia", "secreto", "futuro", "personaje"] for v in otros), por_nombre


def test_diario_de_personaje_un_fragmento_por_lote_encuentra_lo_suyo():
    """El trabajador manda un fragmento por lote. El segundo fragmento de un diario de personaje se vincula a la
    entidad que publicó el primero (mismo documento). Su propia consulta (`partida`) no la encuentra; la encuentra la
    de quien dirige (`personaje`, DO-17), con un enlace de ese documento que solo ven quien dirige y su lector (CI de
    b8249f18: sin campo nuevo en el contrato)."""
    diario = derive_id("doc", VAULT, "diario-de-prueba")
    textos = [ALDO, ALDO2]
    # Dos fragmentos del mismo documento, uno detrás de otro (sin esto, los dos «Aldo Ferro» estarían en la posición
    # 0 del documento y su entidad, que sale del ancla, tendría el mismo id: el XPASS de d748262e).
    inicio = [0, len(ALDO[0]) + 1]
    chunks = [fuente(t[0], "personaje", document_id=diario, sequence=k, char_start=inicio[k],
                     char_end=inicio[k] + len(t[0])) for k, t in enumerate(textos)]
    docs = {c.chunk_id: documento_stanza(t[0], entidades=t[1], verbos=t[2]) for c, t in zip(chunks, textos)}
    verdad = {t[0]: "T1" for t in textos}
    lote1 = correr(chunks[:1], docs, juez(verdad))[0]
    cands, niveles_ev = publicadas_de(lote1, {c.chunk_id: c for c in chunks})
    lote2 = correr(chunks[1:], docs, juez(verdad), cands, niveles_ev=niveles_ev)[0]
    e1 = next(m.entity_id for m in lote1.mentions if "Aldo" in m.text)
    m2 = next(m for m in lote2.mentions if "Aldo" in m.text)
    assert m2.entity_id == e1 or any(o.op == IdentityOp.vincular_mencion and e1 in o.entity_ids
                                     for o in lote2.identity_operations)


def test_diario_ajeno_no_llega_a_otro_diario():
    """El contrario: el primer fragmento es del diario de OTRO personaje. Quien escribe el segundo diario no lo ve:
    su mención no lleva esa entidad ni como candidata, y no se vincula (la vería solo quien dirige, aparte)."""
    textos = [ALDO, ALDO2]
    chunks = [fuente(t[0], "personaje") for t in textos]           # cada uno su documento
    docs = {c.chunk_id: documento_stanza(t[0], entidades=t[1], verbos=t[2]) for c, t in zip(chunks, textos)}
    verdad = {t[0]: "T1" for t in textos}
    lote1 = correr(chunks[:1], docs, juez(verdad))[0]
    cands, niveles_ev = publicadas_de(lote1, {c.chunk_id: c for c in chunks})
    lote2 = correr(chunks[1:], docs, juez(verdad), cands, niveles_ev=niveles_ev)[0]
    e1 = next(m.entity_id for m in lote1.mentions if "Aldo" in m.text)
    m2 = next(m for m in lote2.mentions if "Aldo" in m.text)
    assert m2.entity_id != e1 and e1 not in m2.candidate_entity_ids, m2
    assert not any(o.op == IdentityOp.vincular_mencion and e1 in o.entity_ids for o in lote2.identity_operations)


# ---------------------------------------------------------------- revisión independiente de b0524464
def _cita(cita, doc):
    return Evidence(evidence_id=derive_id("evd", VAULT, cita), document_id=doc, source_hash="sha256:" + "2" * 64,
                    chunk_id=derive_id("chk", VAULT, "rev", cita), quote=cita, char_start=0, char_end=len(cita),
                    anchor_verified=True)


def _publicada_con(nombre, citas, alias, nivel="general"):
    """Una publicada (general salvo `nivel`) con citas de varios niveles. `citas`: [(cita, documento, nivel)]; `alias`:
    (texto, [citas]) con las citas en que se dice. Devuelve la candidata y el nivel de cada cita (como `publicadas_de`)."""
    evs = [_cita(t, d) for t, d, _ in citas]
    ids = {t: derive_id("evd", VAULT, t) for t, _, _ in citas}
    c = EntityCandidate(entity_id=derive_id("ent", VAULT, "rev", nombre), preferred_label=nombre,
                        entity_type=Etiqueta(code="persona", label_es="persona"),
                        aliases=[Alias(text=alias[0], kind=AliasKind.apodo, evidence_ids=[ids[t] for t in alias[1]])],
                        evidences=evs, retrieved_by=["nombre_exacto"], similarity=0.99, nivel_visibilidad=nivel,
                        ambito_id=ambito_raiz(VAULT))
    return c, {ids[t]: n for t, _, n in citas}


DIARIO_1, DIARIO_2 = derive_id("doc", VAULT, "diario-uno"), derive_id("doc", VAULT, "diario-dos")
B_GEN, B_D1, B_D2 = "Brann llegó al puerto.", "Brann entró en la sala.", "Brann, a quien llaman el Cuervo, calló."


def _cuervo_en_diario_1(dudosa, variante="alias"):
    """Brann publicada general; el diario 1 ya lo nombró («Brann entró»); el diario 2 dice que lo llaman el Cuervo.
    Llega otro fragmento del diario 1: «el Cuervo» (sin decir quién es). Variantes (revisión de 6794b5bc):
    - `alias`: «Cuervo» es un alias con cita solo en el diario 2;
    - `nombre`: «Cuervo» es el NOMBRE PREFERIDO, restringido a personaje (su cita, solo en el diario 2), y «Brann» un
      alias (A);
    - `semantica`: como `alias`, pero B solo la devuelve por la vía semántica (B)."""
    citas = [(B_GEN, derive_id("doc", VAULT, "cronica"), "general"), (B_D1, DIARIO_1, "personaje"),
             (B_D2, DIARIO_2, "personaje")]
    extra = {}
    if variante == "nombre":
        brann, niveles = _publicada_con("Cuervo", citas, ("Brann", [B_GEN, B_D1]))
        extra["citas_nombre"] = {brann.entity_id: [derive_id("evd", VAULT, B_D2)]}
    else:
        brann, niveles = _publicada_con("Brann", citas, ("Cuervo", [B_D2]))
        if variante == "semantica":
            extra["semanticas"] = {brann.entity_id}
    texto, ner, verbos = frase("apodo", None, "Cuervo", "Sala Baja")
    ch = fuente(texto, "personaje", document_id=DIARIO_1, sequence=1, char_start=40, char_end=40 + len(texto))
    verdad = {texto: "B", B_GEN: "B", B_D1: "B", B_D2: "B"}
    ver = juez(verdad, dudosa=dudosa)
    # La cita general es privada (revisión, 4): la consulta de la pieza la admite (su privacidad es la del fragmento).
    lote = correr([ch], {ch.chunk_id: documento_stanza(texto, entidades=ner, verbos=verbos)}, ver, [brann],
                  niveles_ev=niveles, privacidad={derive_id("evd", VAULT, B_GEN): "privado"}, **extra)[0]
    return lote, brann, ver


@pytest.mark.parametrize("variante", ["alias", "nombre", "semantica"])
@pytest.mark.parametrize("dudosa", [lambda citas: False, lambda citas: True], ids=["misma", "insuficiente"])
def test_el_enlace_de_un_diario_no_lleva_lo_de_otro_diario(dudosa, variante):
    """Revisión de b0524464 (1): el diario 1 no sabe que Brann es el Cuervo (lo dice el diario 2). Su mención queda
    aparte, sin Brann ni como candidata; solo quien dirige ve la equivalencia (con «misma»). Ninguna pregunta lleva la
    cita del diario 2 junto a la del diario 1 sin la mención (la versión del enlace del diario 1 no tiene «Cuervo»)."""
    lote, brann, ver = _cuervo_en_diario_1(dudosa, variante)
    m = next(m for m in lote.mentions if "Cuervo" in m.text)
    assert m.entity_id != brann.entity_id and brann.entity_id not in m.candidate_entity_ids, m
    assert not any(o.op == IdentityOp.vincular_mencion and brann.entity_id in o.entity_ids
                   for o in lote.identity_operations)
    eqs = [o for o in lote.identity_operations if o.op == IdentityOp.equivalencia and brann.entity_id in o.entity_ids]
    if dudosa(set()):
        assert not eqs
    else:
        assert len(eqs) == 1 and eqs[0].restriccion_propuesta is not None, eqs
        assert eqs[0].restriccion_propuesta.nivel.value in ("personaje", "director"), eqs
    preguntas = [r.prompt for r in ver.peticiones if B_D2 in (r.prompt or "")]
    assert preguntas and all(B_D1 not in p for p in preguntas), preguntas
    # Lo que ve `partida` (la cita general, privada) va en la pregunta del enlace: se pidió por la misma vía que la
    # consulta de la pieza, no tomada por restringida (revisión, 4).
    assert all(B_GEN in p for p in preguntas), preguntas


def _version(nombre, alias, citas, de_partida, d, *, vaciada=False):
    """`version_de_documento` del motor con una candidata de `personaje` (`nombre`, `alias` = [(texto, [citas])],
    `citas` = [(cita, documento)]) y la de `partida` (`de_partida` = (nombre, [citas]) o None) para el documento `d`."""
    from s9k_engine.engine import _Ejecucion
    ev = {t: _cita(t, doc) for t, doc in citas}
    tipo = Etiqueta(code="persona", label_es="persona")

    def cand(n, als, ts):
        return EntityCandidate(entity_id=derive_id("ent", VAULT, "rev", "v"), preferred_label=n, entity_type=tipo,
                               aliases=[Alias(text=a, kind=AliasKind.apodo,
                                              evidence_ids=[ev[t].evidence_id for t in xs]) for a, xs in als],
                               evidences=[ev[t] for t in ts], retrieved_by=["nombre_exacto"], similarity=0.99,
                               nivel_visibilidad="general", ambito_id=ambito_raiz(VAULT))
    pers = cand(nombre, alias, [t for t, _ in citas])
    cp = None if de_partida is None else cand(de_partida[0], [], [] if vaciada else de_partida[1])
    vis_p = {ev[t].evidence_id for t in (de_partida[1] if de_partida and not vaciada else [])}
    evs = [e for e in pers.evidences if e.evidence_id in vis_p or e.document_id == d]
    return _Ejecucion.version_de_documento(pers, cp, evs, d)


G_CUERVO = "Brann, el Cuervo, llegó al puerto."
CRONICA = derive_id("doc", VAULT, "cronica")


def test_nombre_restringido_a_personaje_con_cita_general_no_llega_a_otro_diario():
    """Revisión de 3047f27f (1): la cita general dice «Brann, el Cuervo», pero el nombre «Cuervo» está restringido a
    personaje (B lo guarda en el nombre, no en la cita): `partida` ofrece «Brann». La versión del diario 1 no lo
    conserva (lo respalda una cita general, no una suya); la del diario 2, sí (su propia cita lo dice)."""
    citas = [(G_CUERVO, CRONICA), (B_D1, DIARIO_1), (B_D2, DIARIO_2)]
    args = ("Cuervo", [("Brann", [G_CUERVO, B_D1])], citas, ("Brann", [G_CUERVO]))
    v1, v2 = _version(*args, DIARIO_1), _version(*args, DIARIO_2)
    assert v1.preferred_label == "Brann" and not v1.aliases, v1
    assert v2.preferred_label == "Cuervo", v2


def test_alias_restringido_a_personaje_con_cita_general_no_llega_a_otro_diario():
    """Revisión de 3047f27f (1): lo mismo con un alias: «Cuervo» tiene cita general y cita en el diario 2, pero
    `partida` no lo ofrece. Solo lo conserva la versión del diario 2."""
    citas = [(G_CUERVO, CRONICA), (B_D1, DIARIO_1), (B_D2, DIARIO_2)]
    args = ("Brann", [("Cuervo", [G_CUERVO, B_D2])], citas, ("Brann", [G_CUERVO]))
    v1, v2 = _version(*args, DIARIO_1), _version(*args, DIARIO_2)
    assert v1.preferred_label == "Brann" and not v1.aliases, v1
    assert [a.text for a in v2.aliases] == ["Cuervo"], v2


def test_nombre_por_palabra_completa_ana_no_sale_de_manana():
    """Revisión de 3047f27f (1): el nombre se respalda por palabra completa, como `_nombrar` de B: «Ana» no sale de
    «mañana». El contrario: «Ana» dicho en la propia cita del diario sí."""
    g, d1_mal, d1_bien = "Brann llegó al puerto.", "Mañana Brann entró en la sala.", "Ana entró en la sala."
    v = _version("Ana", [("Brann", [g])], [(g, CRONICA), (d1_mal, DIARIO_1)], ("Brann", [g]), DIARIO_1)
    assert v.preferred_label == "Brann", v
    v = _version("Ana", [("Brann", [g])], [(g, CRONICA), (d1_bien, DIARIO_1)], ("Brann", [g]), DIARIO_1)
    assert v.preferred_label == "Ana", v


def test_partida_vaciada_por_privacidad_no_ofrece_su_nombre():
    """Revisión de 3047f27f (2): B puede vaciar la candidata de `partida` (privacidad) y dejar su nombre; vacía, no
    ofrece nada. Aquí el diario 1 no nombra a Brann: sin lo de `partida`, no hay nombre y no hay enlace. El contrario:
    con su cita, `partida` lo ofrece."""
    g, d1 = "Brann llegó al puerto.", "Él entró en la sala."
    args = ("Brann", [], [(g, CRONICA), (d1, DIARIO_1)], ("Brann", [g]), DIARIO_1)
    assert _version(*args, vaciada=True) is None
    assert _version(*args).preferred_label == "Brann"


def test_candidata_vaciada_por_privacidad_no_se_consulta_con_su_nombre():
    """Revisión de 6794b5bc (C): B devuelve vacía (sin citas ni alias) la entidad que la privacidad de la consulta no
    admite. Su nombre no va en otra consulta (la de `partida` lo mandaría a los embeddings) y no hay enlace."""
    texto, ner, verbos = frase("nombre", "Brann", None, "Puerto Gris")
    brann, niveles = _publicada_con("Brann", [(B_D1, DIARIO_1, "personaje")], ("Brann el Viejo", [B_D1]),
                                    nivel="personaje")
    ch = fuente(texto, "general")
    lote, b, _ = correr([ch], {ch.chunk_id: documento_stanza(texto, entidades=ner, verbos=verbos)},
                        juez({texto: "B", B_D1: "B"}), [brann], niveles_ev=niveles,
                        privacidad={brann.entity_id: "reservado"})
    assert any(nivel == "personaje" for _, _, _, nivel in b.consultas), b.consultas      # sí la encontró
    assert not any("Brann" in a for _, _, alias, _ in b.consultas for a in alias), b.consultas
    m = next(m for m in lote.mentions if "Brann" in m.text)
    assert brann.entity_id not in m.candidate_entity_ids
    assert not any(brann.entity_id in o.entity_ids for o in lote.identity_operations)


def test_comparador_cuenta_aparte_solo_al_lector_del_documento():
    """Revisión de b0524464 (3), escrito a mano: Aldo en un diario (primer lote) y en una fuente general (segundo). La
    equivalencia queda restringida a personaje; de todos los lectores, solo el del diario (ve su documento y no la
    restricción) la cuenta aparte; ningún fallo."""
    filas = [("T1", "nombre", "personaje", "Nava Larga"), ("T1", "nombre", "general", "Pozo Hondo")]
    chunks, docs, verdad = _construir(filas)
    lotes = global_(chunks, docs, verdad, (0,), [0, 1])
    assert any(o.op == IdentityOp.equivalencia and o.restriccion_propuesta is not None
               and o.restriccion_propuesta.nivel.value == "personaje" for lo in lotes for o in lo.identity_operations)
    nivel_de = {c.chunk_id: (nivel_ch(c), c.document_id) for c in chunks}
    cuenta, fallos, por_lector = Counter(), [], []
    for L in lectores(chunks, restricciones(lotes)):
        if not any(c.chunk_id in L for c in chunks):
            continue
        antes = cuenta["restringida_a_documento_sin_concesion"]
        ref = correr([como_un_nivel(c) for c in chunks if c.chunk_id in L], docs, juez(verdad))[0]
        comparar(lotes, ref, set(L), [], nivel_de, cuenta, fallos, "a mano")
        if cuenta["restringida_a_documento_sin_concesion"] > antes:
            por_lector.append(frozenset(c for c in L if c in nivel_de))
    assert not fallos, fallos
    assert set(por_lector) == {frozenset({chunks[0].chunk_id, chunks[1].chunk_id})}, por_lector
    assert cuenta["equivalencias_del_mismo_par"] == 0
    # El contrario: si la entidad del diario no tuviera ninguna cita en un documento que ese lector ve (aquí, sus citas
    # cambiadas por la de la fuente general), la separación es un fallo, no una restringida a su documento.
    L = next(L for L in lectores(chunks, restricciones(lotes)) if set(por_lector[0]) <= L and not
             any(eq_visible(o, {e.evidence_id: e.chunk_id for lo in lotes for e in lo.evidences}, L)
                 for lo in lotes for o in lo.identity_operations if o.op == IdentityOp.equivalencia))
    e0 = next(m.entity_id for m in lotes[0].mentions if m.chunk_id == chunks[0].chunk_id and de_persona(m))
    ev1 = next(e.evidence_id for e in lotes[1].evidences if e.chunk_id == chunks[1].chunk_id)
    mal = [lotes[0].model_copy(update={"entities": [e.model_copy(update={"evidence_ids": [ev1]}) if e.entity_id == e0
                                                    else e for e in lotes[0].entities]}), lotes[1]]
    fallos = []
    ref = correr([como_un_nivel(c) for c in chunks if c.chunk_id in L], docs, juez(verdad))[0]
    comparar(mal, ref, set(L), [], nivel_de, Counter(), fallos, "contrario")
    assert [f[1] for f in fallos] == ["más separado sin equivalencia aceptada y visible"], fallos


def test_comparador_agrupa_las_equivalencias_por_par_como_el_escritor():
    """Revisión de b0524464 (5): el escritor guarda una equivalencia por par. Si del mismo par hay dos con citas o
    restricción distintas, el par vale para un lector solo si las ve las dos, y se cuenta aparte. Aquí, la de
    `test_comparador_cuenta_aparte_solo_al_lector_del_documento` duplicada con restricción secreta."""
    filas = [("T1", "nombre", "personaje", "Nava Larga"), ("T1", "nombre", "general", "Pozo Hondo")]
    chunks, docs, verdad = _construir(filas)
    lotes = global_(chunks, docs, verdad, (0,), [0, 1])
    chunk_ev = {e.evidence_id: e.chunk_id for lo in lotes for e in lo.evidences}
    k, eq = next((k, o) for k, lo in enumerate(lotes) for o in lo.identity_operations
                 if o.op == IdentityOp.equivalencia)
    todos = {c.chunk_id for c in chunks}
    L = next(L for L in lectores(chunks, restricciones(lotes)) if todos <= L and eq_visible(eq, chunk_ev, L))
    nivel_de = {c.chunk_id: (nivel_ch(c), c.document_id) for c in chunks}
    ref = correr([como_un_nivel(c) for c in chunks], docs, juez(verdad))[0]
    cuenta, fallos = Counter(), []
    comparar(lotes, ref, set(L), [], nivel_de, cuenta, fallos, "una")
    assert not fallos and cuenta["equivalencias_del_mismo_par"] == 0, fallos
    otra = eq.model_copy(update={"restriccion_propuesta": eq.restriccion_propuesta.model_copy(
        update={"nivel": NivelVisibilidad.secreto})})
    dos = [lo.model_copy(update={"identity_operations": [*lo.identity_operations, otra]}) if j == k else lo
           for j, lo in enumerate(lotes)]
    cuenta, fallos = Counter(), []
    comparar(dos, ref, set(L), [], nivel_de, cuenta, fallos, "dos")
    assert cuenta["equivalencias_del_mismo_par"] == 1
    assert [f[1] for f in fallos] == ["más separado sin equivalencia aceptada y visible"], fallos


def test_alias_en_referencia_y_en_un_diario_cada_enlace_con_lo_suyo():
    """Revisión de b0524464 (1): el alias «Cuervo» se dice en una referencia y en un diario. Cada enlace se pregunta
    con la versión de su nivel: ninguna petición junta la cita de la referencia con la del diario (lectores distintos)."""
    b_ref = "Brann, llamado el Cuervo en las crónicas viejas."
    brann, niveles = _publicada_con("Brann", [(B_GEN, derive_id("doc", VAULT, "cronica"), "general"),
                                              (b_ref, derive_id("doc", VAULT, "referencia"), "referencia"),
                                              (B_D2, DIARIO_2, "personaje")], ("Cuervo", [b_ref, B_D2]))
    texto, ner, verbos = frase("apodo", None, "Cuervo", "Torre Negra")
    ch = fuente(texto, "general")
    ver = juez({texto: "B", B_GEN: "B", b_ref: "B", B_D2: "B"})
    lote = correr([ch], {ch.chunk_id: documento_stanza(texto, entidades=ner, verbos=verbos)}, ver, [brann],
                  niveles_ev=niveles)[0]
    con_ref = [r.prompt for r in ver.peticiones if b_ref in (r.prompt or "")]
    con_diario = [r.prompt for r in ver.peticiones if B_D2 in (r.prompt or "")]
    assert con_ref and con_diario, [r.prompt for r in ver.peticiones]
    assert not any(B_D2 in p for p in con_ref), con_ref
    m = next(m for m in lote.mentions if "Cuervo" in m.text)
    assert brann.entity_id not in m.candidate_entity_ids          # el lector general no lo ve


# ---------------------------------------------------------------- un caso por hallazgo
def _lote(filas, candidatas=(), ver=None, verdad=None):
    """filas: [(texto, nivel, ner, verbos)]."""
    chunks, docs = [], {}
    for texto, nivel, ner, verbos in filas:
        ch = fuente(texto, nivel)
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=ner, verbos=verbos)
    ver = ver or (juez(verdad) if verdad else VerificadorFalso(identidad=lambda el: "misma"))
    lote, busqueda, motor = correr(chunks, docs, ver, candidatas)
    return lote, {c.chunk_id: c for c in chunks}, busqueda, motor, ver


def _nivel_ev(lote, chunks):
    return {e.evidence_id: str(chunks[e.chunk_id].visibilidad_documental) if e.chunk_id in chunks else "publicada"
            for e in lote.evidences}


def _entidad(lote, chunks, texto, nombre):
    cid = next(k for k, c in chunks.items() if c.text == texto)
    return next(m.entity_id for m in lote.mentions if m.chunk_id == cid and nombre in m.text)


ALDO, ALDO2 = frase("nombre", "Aldo Ferro", None, "Nava Larga"), frase("nombre", "Aldo Ferro", None, "Pozo Hondo")
ZORRO = frase("apodo", None, "Zorro Gris", "Torre Alta")
DICHO = frase("dicho", "Aldo Ferro", "Zorro Gris", "Villa Roca")


@pytest.mark.parametrize("orden", [1, -1])
def test_h1_las_publicadas_cuentan_como_un_grupo_mas(orden):
    """Hallazgo 1: entre lotes. «Aldo Ferro» ya publicada (general); en este lote, una fuente secreta dice que es el
    Zorro Gris y otra general nombra al Zorro Gris. Lo general no puede acabar en la entidad publicada de Aldo ni con
    lo secreto: el Zorro general sigue aparte y la identidad se propone como equivalencias con la cita secreta."""
    pub = publicada("Aldo Ferro", "Aldo Ferro gobernó Isla Plata.")
    filas = [(*DICHO[:1], "secreto", *DICHO[1:]), (*ZORRO[:1], "general", *ZORRO[1:])][::orden]
    lote, chunks, _, _, _ = _lote(filas, [pub])
    zorro, dicho = _entidad(lote, chunks, ZORRO[0], "Zorro Gris"), _entidad(lote, chunks, DICHO[0], "Aldo Ferro")
    assert zorro not in (pub.entity_id, dicho)
    gen = {m.mention_id for m in lote.mentions if chunks[m.chunk_id].visibilidad_documental.value == "general"}
    assert not any(set(o.mention_ids) & gen for o in lote.identity_operations if o.op == IdentityOp.vincular_mencion)
    nivel = _nivel_ev(lote, chunks)
    eq = [o for o in lote.identity_operations if o.op == IdentityOp.equivalencia]
    assert {frozenset(o.entity_ids) for o in eq} >= {frozenset((dicho, pub.entity_id)), frozenset((dicho, zorro))}, eq
    assert all("secreto" in {nivel[x] for x in o.evidence_ids} for o in eq), [(o.entity_ids, o.evidence_ids) for o in eq]


def test_h1_lo_secreto_sin_puente_se_vincula_a_la_publicada_general():
    """Hallazgo 1, caso contrario: una fuente secreta de «Aldo Ferro» que no puentea nada se vincula a la entidad
    publicada general (la ve y su evidencia lo dice); no queda aparte con una equivalencia."""
    pub = publicada("Aldo Ferro", "Aldo Ferro gobernó Isla Plata.")
    lote, chunks, _, _, _ = _lote([(*ALDO[:1], "secreto", *ALDO[1:])], [pub])
    assert any(o.op == IdentityOp.vincular_mencion and pub.entity_id in o.entity_ids
               for o in lote.identity_operations), lote.identity_operations
    assert not any(o.op == IdentityOp.equivalencia for o in lote.identity_operations)


def test_h2_lo_nuevo_que_no_puentea_se_une_sin_fragmentar():
    """Hallazgo 2: no es todo o nada. Lo secreto que puentea a Aldo y al Zorro generales queda aparte, pero las dos
    fuentes secretas de Aldo siguen juntas (una sola entidad para quien ve lo secreto, con sus equivalencias)."""
    aldo_s = frase("nombre", "Aldo Ferro", None, "Golfo Azul")
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ZORRO[:1], "general", *ZORRO[1:]),
             (*DICHO[:1], "secreto", *DICHO[1:]), (*aldo_s[:1], "secreto", *aldo_s[1:])]
    lote, chunks, _, _, _ = _lote(filas)
    a, z = _entidad(lote, chunks, ALDO[0], "Aldo Ferro"), _entidad(lote, chunks, ZORRO[0], "Zorro Gris")
    d, s = _entidad(lote, chunks, DICHO[0], "Aldo Ferro"), _entidad(lote, chunks, aldo_s[0], "Aldo Ferro")
    assert len({a, z, d}) == 3 and d == s
    eq = {frozenset(o.entity_ids) for o in lote.identity_operations if o.op == IdentityOp.equivalencia}
    assert frozenset((a, d)) in eq and frozenset((z, d)) in eq, eq


def test_h3_mas_de_seis_grupos_cada_audiencia_pregunta_con_los_suyos():
    """Hallazgo 3: con más de seis grupos del mismo nombre, las preguntas por tandas comparten el ancla; la de lo
    general no puede ser una cita secreta. Lo general se pregunta con lo general (y se une con ello)."""
    lugares = ["Duna Blanca", "Ermita Vieja", "Fuente Mora", "Golfo Azul", "Isla Plata", "Jara Verde", "Kiosco Real",
               "Mina Seca"]
    textos = [frase("nombre", "Aldo Ferro", None, lugar) for lugar in lugares]
    # El ancla de las tandas es la de menor fragmento: esa es la secreta.
    secreta = min(textos, key=lambda t: derive_id("chk", VAULT, t[0], "0"))
    filas = [(t[0], "secreto" if t is secreta else "general", *t[1:]) for t in textos]
    lote, chunks, _, _, ver = _lote(filas)
    gen = [m for m in lote.mentions if chunks[m.chunk_id].visibilidad_documental.value == "general"
           and "Aldo" in m.text]
    assert len(gen) == 7 and len({m.entity_id for m in gen}) == 1
    import json
    conjuntas = [e["citas"] for r in ver.peticiones if "verificador de identidad" in (r.system or "")
                 for e in (lambda c: [{**x, "citas": [c.get("citas", {}).get(y, y) for y in x["citas"]]}
                                      for x in c["elementos"]])(json.loads(r.prompt)) if "citas_candidata" not in e]
    solo_generales = [c for c in conjuntas if secreta[0] not in c]
    assert solo_generales and sum(len(c) for c in solo_generales) >= 7, conjuntas
    # Herencia (C): quien ve también lo secreto solo pregunta la tanda que tiene la pieza nueva; el resto lo hereda.
    _, _, _, motor, _ = _lote(filas)
    assert motor.diagnostico["identidad_por_audiencia"]["preguntas"] == 1, motor.diagnostico["identidad_por_audiencia"]


@pytest.mark.parametrize("niveles", [("referencia", "secreto"), ("personaje", "personaje")])
def test_h4_niveles_incomparables_y_destinatarios_quedan_separados_con_equivalencia(niveles):
    """Hallazgo 4 (y E1, E5): dos fuentes de niveles incomparables, o de dos personajes (cada documento es su propia
    audiencia), no se unen: ninguna audiencia común ve el nombre. La identidad queda como equivalencia."""
    filas = [(*ALDO[:1], niveles[0], *ALDO[1:]), (*ALDO2[:1], niveles[1], *ALDO2[1:])]
    lote, chunks, _, _, _ = _lote(filas)
    a, b = _entidad(lote, chunks, ALDO[0], "Aldo Ferro"), _entidad(lote, chunks, ALDO2[0], "Aldo Ferro")
    assert a != b
    eq = [o for o in lote.identity_operations if o.op == IdentityOp.equivalencia]
    assert [frozenset(o.entity_ids) for o in eq] == [frozenset((a, b))]
    assert eq[0].decision.auto_accepted, eq[0].decision        # revisión (4): se habría unido, se acepta sola
    assert {chunks[e.chunk_id].text for e in lote.evidences if e.evidence_id in eq[0].evidence_ids} == {ALDO[0], ALDO2[0]}


def test_h5_la_pregunta_mezclada_no_cuenta_como_publica():
    """Hallazgo 5: dos «Aldo Ferro» generales que lo general no distingue (insuficiente) y una fuente secreta que dice
    que son el mismo. Para lo general siguen separados y pendientes como en su propia ejecución; toda equivalencia
    lleva la cita secreta que la sostiene (también la que hay entre los dos generales)."""
    secreta = frase("nombre", "Aldo Ferro", None, "Golfo Azul")
    verdad = {ALDO[0]: "T1", ALDO2[0]: "T1", secreta[0]: "T1"}
    ver = juez(verdad, dudosa=lambda citas: secreta[0] not in citas)
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ALDO2[:1], "general", *ALDO2[1:]),
             (*secreta[:1], "secreto", *secreta[1:])]
    lote, chunks, _, _, _ = _lote(filas, ver=ver)
    a, b = _entidad(lote, chunks, ALDO[0], "Aldo Ferro"), _entidad(lote, chunks, ALDO2[0], "Aldo Ferro")
    assert a != b
    nivel = _nivel_ev(lote, chunks)
    eq = [o for o in lote.identity_operations if o.op == IdentityOp.equivalencia]
    assert eq and all("secreto" in {nivel[x] for x in o.evidence_ids} for o in eq), \
        [(o.entity_ids, [nivel[x] for x in o.evidence_ids]) for o in eq]


def test_h6_un_distinta_secreto_no_deja_pendiente_lo_general():
    """Hallazgo 6: lo general dice que los dos «Aldo Ferro» son el mismo; solo una fuente secreta lo contradice. Lo
    general no queda pendiente por lo que no ve: o la misma entidad, o separadas con una equivalencia general."""
    secreta = frase("nombre", "Aldo Ferro", None, "Golfo Azul")
    verdad = {ALDO[0]: "T1", ALDO2[0]: "T3", secreta[0]: "T1"}

    def identidad(el):
        citas = set(el["citas"]) | set(el.get("citas_candidata", []))
        if secreta[0] not in citas:
            return "misma"                               # lo general no ve la diferencia
        return juez(verdad).identidad(el)
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ALDO2[:1], "general", *ALDO2[1:]),
             (*secreta[:1], "secreto", *secreta[1:])]
    lote, chunks, _, _, _ = _lote(filas, ver=VerificadorFalso(identidad=identidad))
    a, b = _entidad(lote, chunks, ALDO[0], "Aldo Ferro"), _entidad(lote, chunks, ALDO2[0], "Aldo Ferro")
    por_id = {e.entity_id: e for e in lote.entities}
    assert all(por_id[x].decision.status.value == "sustentado" for x in (a, b)), [por_id[x].decision for x in (a, b)]
    nivel = _nivel_ev(lote, chunks)
    assert a == b or any(frozenset(o.entity_ids) == frozenset((a, b)) and {nivel[x] for x in o.evidence_ids} == {"general"}
                         for o in lote.identity_operations if o.op == IdentityOp.equivalencia)


@pytest.mark.parametrize("orden", [1, -1])
def test_h7_el_nombre_y_el_id_salen_de_lo_que_ven_todos(orden):
    """Hallazgo 7: la entidad de un «Aldo Ferro» general y otro secreto se nombra y se ancla en la cita general,
    aunque el documento secreto vaya antes en el orden de documentos, y sin depender del orden de proceso."""
    textos = [ALDO, frase("nombre", "Aldo Ferro", None, "Golfo Azul")]
    textos.sort(key=lambda t: derive_id("doc", VAULT, t[0]))
    secreta, general = textos                       # el documento secreto es el primero en el orden del ancla
    filas = [(*secreta[:1], "secreto", *secreta[1:]), (*general[:1], "general", *general[1:])][::orden]
    lote, chunks, _, _, _ = _lote(filas)
    eid = _entidad(lote, chunks, general[0], "Aldo Ferro")
    assert _entidad(lote, chunks, secreta[0], "Aldo Ferro") == eid
    e = next(x for x in lote.entities if x.entity_id == eid)
    evs = {x.evidence_id: x for x in lote.evidences}
    assert chunks[evs[e.evidence_ids[0]].chunk_id].text == general[0]
    assert e.entity_id == derive_id("ent", VAULT, "ancla", derive_id("doc", VAULT, general[0]), "0", "10")


def test_h8_una_region_secreta_no_vuelve_secreto_lo_general_del_grupo():
    """Hallazgo 8: un fragmento general con una línea en región secreta; una cadena une el «Aldo Ferro» de la línea
    general con el de la secreta (que dice el apodo). Lo general se une con lo general y su consulta a la búsqueda no
    lleva el apodo secreto ni la frase secreta."""
    l1, l2 = "Aldo Ferro llegó a Nava Larga.", "Aldo Ferro, a quien llaman el Zorro Gris, defendió Villa Roca."
    texto = f"{l1}\n{l2}"
    rid = [derive_id("reg", VAULT, "documento-ocr", f"l{n}") for n in (1, 2)]
    mapa = [{"chunk_start": 0, "chunk_end": len(l1), "page": 1, "region_id": rid[0]},
            {"chunk_start": len(l1), "chunk_end": len(l1) + 1, "page": 1, "region_id": None},
            {"chunk_start": len(l1) + 1, "chunk_end": len(texto), "page": 1, "region_id": rid[1]}]
    regiones = [{"region_id": rid[0], "page": 1, "extracted_text": l1, "origin": "ocr"},
                {"region_id": rid[1], "page": 1, "extracted_text": l2, "origin": "ocr", "visibilidad": "secreto"}]
    base = fragmento(texto).model_dump()
    ocr = fuente(texto, "general", source_kind="ocr", ocr={"engine": "ocr-prueba", "languages": ["spa"]},
                 offset_map=mapa, visual_regions=regiones,
                 source_ref={**base["source_ref"], "pages": [1], "mime_type": "application/pdf"})
    otra = fuente(ALDO2[0], "general")
    docs = {ocr.chunk_id: documento_stanza(texto, entidades=[("Aldo Ferro", "PER"), ("Aldo Ferro", "PER", 1),
                                                             ("Zorro Gris", "PER"), ("Nava Larga", "LOC"),
                                                             ("Villa Roca", "LOC")],
                                           cadenas=[[("Aldo Ferro", 0), ("Aldo Ferro", 1)]],
                                           verbos={"llegó", "defendió", "llaman"}),
            otra.chunk_id: documento_stanza(ALDO2[0], entidades=ALDO2[1], verbos=ALDO2[2])}
    lote, busqueda, _ = correr([ocr, otra], docs, VerificadorFalso(identidad=lambda el: "misma"))
    m1 = next(m for m in lote.mentions if m.chunk_id == ocr.chunk_id and m.text == "Aldo Ferro" and m.char_start == 0)
    m2 = next(m for m in lote.mentions if m.chunk_id == otra.chunk_id and "Aldo" in m.text)
    assert m1.entity_id and m1.entity_id == m2.entity_id
    for nombre, contexto_, alias, _ in busqueda.consultas:
        assert not (any(l1 in c for c in contexto_) and (any("Zorro" in a for a in alias) or
                                                         any(l2 in c for c in contexto_))), busqueda.consultas


@pytest.mark.parametrize("orden", [1, -1])
def test_r1_cada_pieza_conserva_su_estado_y_sus_candidatas(orden):
    """Revisión de 070490f4 (1 y 4): una «Aldo Ferro» publicada en secreto deja pendiente lo secreto (no se puede
    verificar). La mención general no lleva esa candidata ni su estado, y se publica como en su propia ejecución;
    la secreta, como en la suya. La equivalencia que propone lo secreto no se acepta sola: allí la unión quedaría
    pendiente."""
    pub = publicada("Aldo Ferro", "Aldo Ferro conspiró en Isla Plata.", nivel="secreto")
    ver = lambda: VerificadorFalso(identidad=lambda el: "insuficiente" if el.get("citas_candidata") else "misma")
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ALDO2[:1], "secreto", *ALDO2[1:])][::orden]
    lote, chunks, _, _, _ = _lote(filas, [pub], ver=ver())
    por_id = {e.entity_id: e for e in lote.entities}
    g = next(m for m in lote.mentions if chunks[m.chunk_id].text == ALDO[0] and "Aldo" in m.text)
    s_ = next(m for m in lote.mentions if chunks[m.chunk_id].text == ALDO2[0] and "Aldo" in m.text)
    assert pub.entity_id not in g.candidate_entity_ids and g.entity_id != pub.entity_id, g
    assert por_id[g.entity_id].decision.status.value == "sustentado", por_id[g.entity_id].decision
    # Lo secreto, como en su propia ejecución: quien ve lo secreto no puede verificar la candidata, y lo deja pendiente.
    assert por_id[s_.entity_id].decision.status.value != "sustentado", por_id[s_.entity_id].decision
    assert s_.entity_id != g.entity_id
    eq = [o for o in lote.identity_operations if o.op == IdentityOp.equivalencia]
    assert eq and not any(o.decision.auto_accepted for o in eq), [o.decision for o in eq]


# ---------------------------------------------------------------- E2, E4 y la regresión de un solo nivel
def test_e2_cada_grupo_consulta_con_el_alcance_de_su_audiencia():
    """E2: la consulta de cada grupo lleva el nivel de SU audiencia, nunca el del lote; y lo publicado en secreto no
    llega a lo general (ni como candidata)."""
    secreta_pub = publicada("Aldo Ferro", "Aldo Ferro conspiró en Isla Plata.", nivel="secreto")
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*DICHO[:1], "secreto", *DICHO[1:])]
    lote, chunks, busqueda, _, _ = _lote(filas, [secreta_pub])
    # La consulta propia de cada pieza (la primera) lleva su nivel; las demás son las de los otros lectores, cuyas
    # candidatas solo usa la vista que ve ese nivel.
    assert [c[3] for c in busqueda.consultas if any(ALDO[0] in x for x in c[1])][0] == "general", busqueda.consultas
    assert [c[3] for c in busqueda.consultas if any(DICHO[0] in x for x in c[1])][0] == "secreto"
    gen = [m for m in lote.mentions if chunks[m.chunk_id].visibilidad_documental.value == "general"]
    assert gen and all(secreta_pub.entity_id != m.entity_id and secreta_pub.entity_id not in m.candidate_entity_ids
                       for m in gen)


def test_e4_preguntas_por_audiencia_solo_si_se_mezclan_y_contadas_aparte():
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ALDO2[:1], "general", *ALDO2[1:]),
             (*DICHO[:1], "secreto", *DICHO[1:])]
    _, _, _, motor, _ = _lote(filas)
    d = motor.diagnostico.get("identidad_por_audiencia")
    assert d and d["preguntas"] >= 1 and d["calls"] >= 1, d
    _, _, _, motor, _ = _lote([(t, "secreto", *r) for t, _, *r in filas])
    assert "identidad_por_audiencia" not in motor.diagnostico


def test_e4_sin_presupuesto_para_la_pregunta_por_audiencia_queda_pendiente():
    """Sin presupuesto para la pregunta de lo general (la segunda de identidad), los dos «Aldo Ferro» generales no
    se unen por la pregunta que también cita lo secreto."""
    class Agotado(RuntimeError):
        codigo, retryable = "presupuesto_agotado", True

    class Ver(VerificadorFalso):
        def generate(self, req):
            if "verificador de identidad" in (req.system or ""):
                self.n = getattr(self, "n", 0) + 1
                if self.n == 2:
                    raise Agotado("presupuesto de inferencia agotado")
            return super().generate(req)
    filas = [(*ALDO[:1], "general", *ALDO[1:]), (*ALDO2[:1], "general", *ALDO2[1:]),
             (*DICHO[:1], "secreto", *DICHO[1:])]
    lote, chunks, _, _, _ = _lote(filas, ver=Ver(identidad=lambda el: "misma"))
    por_id = {e.entity_id: e for e in lote.entities}
    gen = [m.entity_id for m in lote.mentions if chunks[m.chunk_id].visibilidad_documental.value == "general"
           and "Aldo" in m.text]
    publicadas_juntas = [x for x in gen if x and gen.count(x) > 1 and por_id[x].decision.status.value == "sustentado"]
    assert not publicadas_juntas, gen


UNIFORME = [ALDO, ALDO2, ZORRO, DICHO, frase("nombre", "Bruno Lasa", None, "Golfo Azul")]


def _uniforme(nivel, candidatas=()):
    chunks, docs = [], {}
    for texto, ner, verbos in UNIFORME:
        ch = fuente(texto, nivel)
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=ner, verbos=verbos)
    verdad = {ALDO[0]: "T1", ALDO2[0]: "T3", ZORRO[0]: "T1", DICHO[0]: "T1", UNIFORME[-1][0]: "T2"}
    gen, ver = GeneradorFalso(E, []), juez(verdad)
    motor = MotorIntegrado(analizador=AnalizadorFalso(docs))
    lote = motor.process(chunks, dataclasses.replace(contexto(gen, ver, Busqueda(candidatas)), ambito=P1))
    sin_violaciones(lote, *chunks)
    return lote, gen, ver, motor


@pytest.mark.parametrize("nivel", ["secreto", None])
def test_regresion_un_solo_nivel_con_publicada_general(nivel):
    """CI de d748262e (`sin_clasificar_con_publicada_general` de la huella): un lote de un solo nivel con una
    publicada general la ve entera quien ve el lote (los demás solo ven la publicada). Decide un solo lector: las
    mismas peticiones al verificador que el lote general, sin pregunta por audiencia."""
    pub = publicada("Aldo Ferro", "Aldo Ferro gobernó Isla Plata.")
    base, _, ver0, _ = _uniforme("general", [pub])
    lote, _, ver, m = _uniforme(nivel, [pub])
    assert [(r.system, r.prompt) for r in ver.peticiones] == [(r.system, r.prompt) for r in ver0.peticiones]
    assert "identidad_por_audiencia" not in m.diagnostico


@pytest.mark.parametrize("nivel", ["secreto", "partida", None])
def test_regresion_un_solo_nivel_mismo_lote_y_mismas_peticiones(nivel):
    """Un lote de un solo nivel (o sin clasificar entero) no cambia por el nivel: el mismo lote entero y las mismas
    peticiones al modelo, ni una pregunta más (las respuestas grabadas siguen sirviendo). La huella frente a la versión
    anterior la da `herramientas/huella_lote.py`."""
    base, gen0, ver0, m0 = _uniforme("general")
    lote, gen, ver, m = _uniforme(nivel)
    assert [(r.system, r.prompt) for r in gen.peticiones] == [(r.system, r.prompt) for r in gen0.peticiones]
    assert [(r.system, r.prompt) for r in ver.peticiones] == [(r.system, r.prompt) for r in ver0.peticiones]
    fuera = {"created_at", "metrics"}
    assert lote.model_dump(exclude=fuera) == base.model_dump(exclude=fuera)
    assert "identidad_por_audiencia" not in m.diagnostico and "identidad_por_audiencia" not in m0.diagnostico
    assert not any(o.op == IdentityOp.equivalencia for o in lote.identity_operations)
