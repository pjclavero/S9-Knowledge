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

from s9k_contrato.comun import AmbitoRef, Etiqueta, comparar_restriccion
from s9k_contrato.conocimiento import Evidence, IdentityOp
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


class Busqueda:
    """Candidatas publicadas por nombre o alias, con el alcance aplicado como B (`busqueda.en_alcance`): nivel de la
    candidata menor o igual que el del alcance; sin alcance o sin clasificar, solo `general`. Como B
    (`find_contextual_detallado`), busca el nombre del perfil y sus alias. Registra cada consulta."""

    def __init__(self, candidatas=()):
        self.candidatas = list(candidatas)
        self.consultas = []

    def find(self, vault_id, names, limit=10, *, alcance=None):
        return []

    def get(self, vault_id, entity_ids, *, alcance=None):
        return [c for c in self.candidatas if c.entity_id in entity_ids]

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        nivel = None if alcance is None else alcance.nivel_lote
        self.consultas.append((profile.name, tuple(profile.context), tuple(profile.aliases),
                               None if nivel is None else str(nivel)))

        def cabe(c):
            if nivel is None or str(nivel) == "pendiente_clasificacion":
                return str(c.nivel_visibilidad) == "general"
            return comparar_restriccion(c.nivel_visibilidad, nivel) in ("menor", "igual")
        buscadas = {_sin_articulo(n) for n in [profile.name, *profile.aliases]}
        return [c for c in self.candidatas if cabe(c) and ({_sin_articulo(c.preferred_label)} | {
            _sin_articulo(a.text) for a in c.aliases}) & buscadas][:limit]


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


def correr(chunks, docs, ver, candidatas=(), motor=None):
    motor = motor or MotorIntegrado(analizador=AnalizadorFalso(docs))
    b = Busqueda(candidatas)
    ctx = dataclasses.replace(contexto(GeneradorFalso(E, []), ver, b), ambito=P1)
    lote = motor.process(list(chunks), ctx)
    sin_violaciones(lote, *chunks)
    return lote, b, motor


# ---------------------------------------------------------------- audiencias de la prueba (del contrato, no del motor)
def aud(ch) -> tuple[str, str]:
    n = ch.visibilidad_documental.value if ch.visibilidad_documental is not None else "pendiente_clasificacion"
    return n, ch.document_id if n in ("personaje", "grupo", "usuario") else ""


def ve(vista, a) -> bool:
    return any((not a[1] or a[1] == q[1]) and comparar_restriccion(a[0], q[0]) in ("menor", "igual") for q in vista)


# ---------------------------------------------------------------- escenarios
def escenario(semilla: int):
    """(fragmentos, documentos de Stanza, verdad, dos_lotes)."""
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
    return (*_construir(filas), semilla % 2 == 1, False)


#: Escenarios dirigidos (fijos): obligan a cada rama de la propiedad. (filas, dos lotes, sin presupuesto, clase que
#: deben producir al menos una vez). Las semillas aleatorias casi nunca juntan un apodo dicho en un nivel con el nombre
#: y el apodo sueltos en otro menos restringido, que es lo que separa con equivalencia.
DIRIGIDOS = {
    # Un nombre y un apodo generales que solo une una fuente secreta.
    "solo_lo_secreto_une_nombre_y_apodo": ([("T1", "nombre", "general", "Duna Blanca"),
                                            ("T1", "apodo", "general", "Ermita Vieja"),
                                            ("T1", "dicho", "secreto", "Fuente Mora")], False, False, "mas_separado"),
    # Lo mismo con un personaje (E1: su documento es su audiencia) sobre fuentes de partida.
    "un_personaje_une_nombre_y_apodo": ([("T1", "nombre", "partida", "Golfo Azul"),
                                         ("T1", "apodo", "partida", "Isla Plata"),
                                         ("T1", "dicho", "personaje", "Jara Verde")], False, False, "mas_separado"),
    # La cita que enlaza está en medio y es más restringida que las dos de los extremos (general y partida).
    "cita_restringida_en_medio": ([("T1", "nombre", "general", "Kiosco Real"),
                                   ("T1", "dicho", "secreto", "Mina Seca"),
                                   ("T1", "apodo", "partida", "Nava Larga")], False, False, "mas_separado"),
    # Dos lotes: el general publica a Aldo y al Zorro por separado; en el segundo, una fuente secreta confirma las dos
    # publicadas, que lo general ve separadas.
    "publicada_confirmada_que_otra_ve_separada": ([("T1", "nombre", "general", "Ojos Negros"),
                                                   ("T1", "apodo", "general", "Pozo Hondo"),
                                                   ("T1", "dicho", "secreto", "Quinta Sola")], True, False,
                                                  "mas_separado"),
    # Sin presupuesto para la pregunta por audiencia: lo general que su propia ejecución une queda pendiente.
    "sin_presupuesto_para_la_pregunta_por_audiencia": ([("T1", "nombre", "general", "Río Manso"),
                                                        ("T1", "nombre", "general", "Sierra Fría"),
                                                        ("T1", "dicho", "secreto", "Torre Alta")], False, True,
                                                       "pendiente"),
}


def dirigido(clave: str):
    filas, dos_lotes, agotado, _ = DIRIGIDOS[clave]
    return (*_construir(filas), dos_lotes, agotado)


def _construir(filas):
    chunks, docs, verdad = [], {}, {}
    for t, forma, nivel, lugar in filas:
        nombre, apodo = PERSONAS[t]
        texto, ner, verbos = frase(forma, nombre, apodo, lugar)
        ch = fuente(texto, nivel)
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=ner, verbos=verbos)
        verdad[texto] = t
    return chunks, docs, verdad


def de_persona(m) -> bool:
    return any(n in m.text for n in NOMBRES)


def publicadas_de(lote) -> list[EntityCandidate]:
    """Lo que el escritor publicaría del primer lote (todo `general`), como candidatas del segundo."""
    evs = {e.evidence_id: e for e in lote.evidences}
    return [EntityCandidate(entity_id=e.entity_id, preferred_label=e.preferred_label, entity_type=e.entity_type,
                            aliases=e.aliases, evidences=[evs[x] for x in e.evidence_ids][:20],
                            retrieved_by=["nombre_exacto"], similarity=0.99, nivel_visibilidad="general",
                            ambito_id=ambito_raiz(VAULT))
            for e in lote.entities if not e.is_event and e.decision.status.value == "sustentado"
            and e.entity_type.code == "persona"]


def global_(chunks, docs, verdad, dos_lotes, orden, agotado=False):
    """El lote (o los dos lotes: primero lo `general`, que el escritor publica) en un orden dado. `agotado`: el
    verificador del lote mezclado se queda sin presupuesto en su segunda pregunta de identidad."""
    chs = [chunks[i] for i in orden]
    nuevo = (lambda: juez_sin_presupuesto(verdad)) if agotado else (lambda: juez(verdad))
    if not dos_lotes:
        return [correr(chs, docs, nuevo())[0]]
    primero = [c for c in chs if c.visibilidad_documental is not None and c.visibilidad_documental.value == "general"]
    resto = [c for c in chs if c not in primero]
    lotes = [correr(primero, docs, juez(verdad))[0]] if primero else []
    if resto:
        lotes.append(correr(resto, docs, nuevo(), publicadas_de(lotes[0]) if lotes else ())[0])
    return lotes


def canonico(lotes):
    menciones = sorted((m.mention_id, m.entity_id) for lo in lotes for m in lo.mentions)
    entidades = sorted((e.entity_id, e.preferred_label, e.decision.status.value, tuple(sorted(e.evidence_ids)))
                       for lo in lotes for e in lo.entities)
    eq = sorted((tuple(sorted(o.entity_ids)), tuple(sorted(o.evidence_ids))) for lo in lotes
                for o in lo.identity_operations if o.op == IdentityOp.equivalencia)
    return menciones, entidades, eq


def comparar(lotes, propio, visibles, cuenta: Counter, fallos: list, etiqueta: str):
    """Para una vista: cada entidad de su propia ejecución sale igual, más separada con equivalencia que ve, o
    pendiente; y nunca se une lo que su propia ejecución separa."""
    pend_o = {e.entity_id: e.decision.status.value != "sustentado" for lo in lotes for e in lo.entities}
    pend_r = {e.entity_id: e.decision.status.value != "sustentado" for e in propio.entities}
    chunk_de = {e.evidence_id: e.chunk_id for lo in lotes for e in lo.evidences}
    o = {m.mention_id: m.entity_id for lo in lotes for m in lo.mentions if m.chunk_id in visibles and de_persona(m)}
    r = {m.mention_id: m.entity_id for m in propio.mentions if m.chunk_id in visibles and de_persona(m)}
    if set(o) != set(r):
        fallos.append((etiqueta, "menciones distintas", sorted(set(o) ^ set(r))))
        return
    padre: dict = {}

    def raiz(x):
        padre.setdefault(x, x)
        while padre[x] != x:
            x = padre[x]
        return x
    for lo in lotes:
        for op in lo.identity_operations:
            if op.op == IdentityOp.equivalencia and all(chunk_de.get(x) in visibles for x in op.evidence_ids):
                padre[raiz(op.entity_ids[0])] = raiz(op.entity_ids[1])
    for e in {x for x in o.values() if x}:            # nunca menos separado
        de_r = {r[m] for m in o if o[m] == e}
        if len(de_r) > 1 or None in de_r:
            fallos.append((etiqueta, "une lo que su evidencia separa", e, sorted(map(str, de_r))))
    for er in {x for x in r.values() if x}:
        partes = {o[m] for m in r if r[m] == er}
        if len(partes) == 1 and None not in partes:
            eo = next(iter(partes))
            if pend_o.get(eo) and not pend_r.get(er):
                cuenta["pendiente"] += 1
            elif not pend_o.get(eo) and pend_r.get(er):
                fallos.append((etiqueta, "publica lo que su evidencia deja pendiente", er))
            else:
                cuenta["igual"] += 1
        elif None not in partes and len({raiz(x) for x in partes}) == 1:
            cuenta["mas_separado"] += 1
        elif all(x is None or pend_o.get(x) for x in partes):
            cuenta["pendiente"] += 1
        else:
            fallos.append((etiqueta, "más separado sin equivalencia visible", er, sorted(map(str, partes))))


SEMILLAS = range(8)
CASOS = [*SEMILLAS, *DIRIGIDOS]


@functools.lru_cache(maxsize=None)
def resultado(semilla):
    """`semilla`: un entero (escenario aleatorio) o el nombre de un escenario dirigido."""
    chunks, docs, verdad, dos_lotes, agotado = escenario(semilla) if isinstance(semilla, int) else dirigido(semilla)
    rng = random.Random(1000 + semilla if isinstance(semilla, int) else f"orden-{semilla}")
    ordenes = [list(range(len(chunks))), list(reversed(range(len(chunks)))), rng.sample(range(len(chunks)), len(chunks))]
    corridas = [global_(chunks, docs, verdad, dos_lotes, o, agotado) for o in ordenes]
    cuenta, fallos = Counter(), []
    for i, c in enumerate(corridas[1:], start=1):
        if canonico(c) != canonico(corridas[0]):
            fallos.append((f"semilla {semilla}", f"el orden {i} cambia el resultado"))
    lotes = corridas[0]
    auds = sorted({aud(c) for c in chunks})
    vistas = [frozenset({a}) for a in auds] + [frozenset(auds)]
    pares = [frozenset(p) for p in rng.sample([(a, b) for i, a in enumerate(auds) for b in auds[i + 1:]],
                                              min(3, len(auds) * (len(auds) - 1) // 2))]
    for V in dict.fromkeys(vistas + pares):
        propios = [c for c in chunks if ve(V, aud(c))]
        if not propios:
            continue
        propio, _, _ = correr(propios, docs, juez(verdad))
        comparar(lotes, propio, {c.chunk_id for c in propios}, cuenta, fallos, f"semilla {semilla}, vista {sorted(V)}")
    return cuenta, fallos


@pytest.mark.parametrize("semilla", CASOS)
def test_propiedad_cada_audiencia_ve_lo_de_su_evidencia(semilla):
    _, fallos = resultado(semilla)
    assert not fallos, fallos


@pytest.mark.parametrize("clave", list(DIRIGIDOS))
def test_cada_escenario_dirigido_llega_a_su_rama(clave):
    """Cada escenario dirigido produce su clase («más separado» con equivalencia visible, o «pendiente»): si no, esa
    parte de la propiedad no se está ejerciendo."""
    cuenta, _ = resultado(clave)
    assert cuenta[DIRIGIDOS[clave][3]] >= 1, (clave, dict(cuenta))


def test_propiedad_no_pasa_separandolo_todo(capsys):
    total = Counter()
    for s in CASOS:
        total.update(resultado(s)[0])
    linea = (f"Propiedad de audiencias: {total['igual']} iguales, {total['mas_separado']} más separadas con "
             f"equivalencia, {total['pendiente']} pendientes")
    with capsys.disabled():
        print("\n" + linea)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    casos = sum(total.values())
    # Mínimos de las tres clases: ni pasa separándolo todo ni deja sin ejercer la separación o lo pendiente.
    assert casos and total["igual"] >= 0.6 * casos, linea
    assert total["mas_separado"] >= 4, linea
    assert total["pendiente"] >= 1, linea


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
    niveles = {c[3] for c in busqueda.consultas if any(ALDO[0] in x for x in c[1])}
    assert niveles == {"general"}, busqueda.consultas
    assert {c[3] for c in busqueda.consultas if any(DICHO[0] in x for x in c[1])} == {"secreto"}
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


def _uniforme(nivel):
    chunks, docs = [], {}
    for texto, ner, verbos in UNIFORME:
        ch = fuente(texto, nivel)
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=ner, verbos=verbos)
    verdad = {ALDO[0]: "T1", ALDO2[0]: "T3", ZORRO[0]: "T1", DICHO[0]: "T1", UNIFORME[-1][0]: "T2"}
    gen, ver = GeneradorFalso(E, []), juez(verdad)
    motor = MotorIntegrado(analizador=AnalizadorFalso(docs))
    lote = motor.process(chunks, dataclasses.replace(contexto(gen, ver), ambito=P1))
    sin_violaciones(lote, *chunks)
    return lote, gen, ver, motor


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
