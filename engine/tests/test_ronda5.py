"""B02.4, ronda 5: defectos de la comprobación real del 20-12 (sin modelos).

Cada caso reproduce con Stanza sin modelo (Document construido con su API) la
forma del defecto que B observó con Qwen real, y comprueba la corrección:
fragmentos de nombre y partículas, pronombres y nombres comunes no son
entidades; un extremo escrito como parte del nombre se resuelve al nombre
entero; tratamientos («don X» / «X») se verifican como el mismo nombre; la
etiqueta de un evento no es la frase; la negación y el discurso referido de
la sintaxis se contrastan con lo que declara el modelo; la verificación no
puede omitir elementos; los candidatos solo semánticos incompatibles no se
verifican.
"""
from __future__ import annotations

import json

from s9k_contrato.comun import Etiqueta
from s9k_contrato.conocimiento import ClaimStatus, Polarity, es_publicable
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityCandidate
from s9k_contrato.validacion import validar_lote

from fabricas import (VAULT, BusquedaFalsa, GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento)

F = {"f": "+ hecho narrador"}


def sin_violaciones(lote, *chunks):
    v = validar_lote(lote, {c.chunk_id: c for c in chunks})
    assert v == [], [f"{x.code}@{x.path}: {x.message_es}" for x in v]


def entidades(*pares):
    return [("entidad", n, {"tipo": t}) for n, t in pares]


def etiquetas(lote):
    return sorted(e.preferred_label for e in lote.entities if not e.is_event)


# ------------------------------------------------------------------ defectos 2 y 7: partículas y fragmentos
def test_particulas_y_fragmentos_de_nombre_no_son_entidades_y_el_extremo_parcial_es_el_nombre():
    texto = "Roger von Blume llegó a Lugarna. La partícula von significa de."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Roger von Blume", "PER"), ("Lugarna", "LOC")],
                           upos={"von": "ADP", "de": "ADP", "La": "DET"}, verbos=("llegó", "significa"),
                           arbol={"von": ("Roger", "flat"), "Blume": ("Roger", "flat")})
    e = entidades(("Roger von Blume", "persona"), ("Blume", "persona"), ("Lugarna", "lugar"))
    e += [("entidad", "von", {"tipo": "otra entidad"}), ("entidad", "de", {"tipo": "otra entidad"})]
    r = [("afirmacion", "llegó a", {"s": "Blume", "o": "Lugarna", **F}),
         ("afirmacion", "significa", {"s": "von", "o": "de", **F})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert etiquetas(lote) == ["Lugarna", "Roger von Blume"]
    roger = next(x for x in lote.entities if x.preferred_label == "Roger von Blume")
    [llego] = lote.claims                                     # «von —significa→ de» no es un hecho
    assert llego.subject_id == roger.entity_id and es_publicable(llego.decision)
    d = lote.metrics.discarded_by_reason
    assert d.get("palabra_funcional", 0) >= 2 and d.get("nombre_parcial_anidado", 0) >= 1


# ------------------------------------------------------------------ defectos 3, 5 y 7: pronombres y nombres comunes
def test_pronombres_y_nombres_comunes_no_son_entidades_ni_extremos():
    texto = "El rey honró a Irene Valdés. El caballero guió a nuestros hombres. El honor conferían al rey."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER")],
                           upos={"El": "DET", "nuestros": "DET", "a": "ADP", "al": "ADP"},
                           verbos=("honró", "guió", "conferían"))
    e = entidades(("rey", "persona"), ("Irene Valdés", "persona"), ("caballero", "persona"),
                  ("nuestros", "persona"), ("honor", "concepto"))
    r = [("afirmacion", "honró a", {"s": "rey", "o": "Irene Valdés", **F}),
         ("afirmacion", "conferían", {"s": "honor", "o": "rey", **F})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert etiquetas(lote) == ["Irene Valdés"]
    assert not lote.claims                                    # ni «rey honró a…» ni «honor —conferían→ rey»
    for t in ("rey", "caballero", "nuestros", "honor"):
        assert all(m.entity_id is None for m in lote.mentions if m.text == t)


# ------------------------------------------------------------------ defecto 4: etiqueta del evento
def test_evento_con_etiqueta_corta_y_no_la_frase():
    texto = "Murió Ricardo en la batalla que Carlos de Anjou tuvo con Coradino junto a Benavento."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Ricardo", "PER"), ("Carlos de Anjou", "PER"), ("Coradino", "PER"),
                                             ("Benavento", "LOC")], upos={"de": "ADP", "Murió": "VERB"})
    r = [("evento", "Murió", {"tipo": "muerte", "part": ["Ricardo|fallecido"], "lugar": "Benavento", **F})]
    lote = ejecutar([ch], GeneradorFalso([], r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [ev] = [e for e in lote.entities if e.is_event]
    assert ev.preferred_label == "muerte (Ricardo)"
    assert all(c.predicate_original == "Murió" for c in lote.claims)


# ------------------------------------------------------------------ defecto 6: tratamientos
def test_tratamiento_inicial_se_verifica_como_el_mismo_nombre():
    texto = "Llegó don Gomez de Luna a Montefrío. Después Gomez de Luna partió."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Gomez de Luna", "PER", 1), ("Montefrío", "LOC")],
                           upos={"don": "NOUN", "de": "ADP", "Después": "ADV", "a": "ADP"},
                           verbos=("Llegó", "partió"))
    e = entidades(("don Gomez de Luna", "persona"), ("Montefrío", "lugar"))
    ver = VerificadorFalso(identidad=lambda el: "misma")
    lote = ejecutar([ch], GeneradorFalso(e, []), ver, documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    ids = {m.entity_id for m in lote.mentions if m.text in ("don Gomez de Luna", "Gomez de Luna")}
    assert len(ids) == 1 and None not in ids
    assert etiquetas(lote) == ["Montefrío", "don Gomez de Luna"]
    pedidas = [json.loads(p.prompt) for p in ver.peticiones if "identidad" in (p.system or "")]
    assert any("Gomez de Luna" in el["proposicion"] for c in pedidas for el in c["elementos"])


def test_tratamiento_sin_veredicto_misma_no_une():
    texto = "Llegó don Gomez de Luna a Montefrío. Después Gomez de Luna partió."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Gomez de Luna", "PER", 1), ("Montefrío", "LOC")],
                           upos={"don": "NOUN", "de": "ADP", "Después": "ADV", "a": "ADP"},
                           verbos=("Llegó", "partió"))
    lote = ejecutar([ch], GeneradorFalso(entidades(("don Gomez de Luna", "persona")), []),
                    VerificadorFalso(identidad=lambda el: "distinta"), documentos={ch.chunk_id: doc})
    ids = {m.entity_id for m in lote.mentions if m.text in ("don Gomez de Luna", "Gomez de Luna")}
    assert len(ids) == 2                                      # el nombre solo propone; nunca une


# ------------------------------------------------------------------ defectos 8 y 9: factualidad y sintaxis
def _hecho(texto, arbol, f, upos=None, feats=None, verbos=("visitó",)):
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC")], arbol=arbol,
                           upos=upos or {}, feats=feats or {}, verbos=verbos)
    r = [("afirmacion", "visitó", {"s": "Irene Valdés", "o": "Lugarna", "f": f})]
    ver = VerificadorFalso()
    lote = ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar")), r), ver,
                    documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [c] = lote.claims
    return c, ver


def test_negacion_sintactica_del_predicado_corrige_el_mas_del_modelo():
    arbol = {"Irene": ("visitó", "nsubj"), "Lugarna": ("visitó", "obj"), "no": ("visitó", "advmod")}
    c, ver = _hecho("Irene Valdés no visitó Lugarna.", arbol, "+ hecho narrador",
                    upos={"no": "ADV"}, feats={"no": "Polarity=Neg"})
    assert c.polarity == Polarity.negativa
    props = [el["proposicion"] for p in ver.peticiones for el in json.loads(p.prompt)["elementos"]]
    assert any("polaridad negativa" in x for x in props)      # el verificador juzga la negación
    # Sin negación en la sintaxis, el «+» del modelo se respeta.
    c2, _ = _hecho("Irene Valdés visitó Lugarna.", {"Irene": ("visitó", "nsubj"), "Lugarna": ("visitó", "obj")},
                   "+ hecho narrador")
    assert c2.polarity == Polarity.afirmativa


def test_negacion_de_otra_oracion_no_cambia_la_polaridad():
    arbol = {"Irene": ("visitó", "nsubj"), "Lugarna": ("visitó", "obj"), "dudó": ("Irene", "acl"),
             "que": ("dudó", "nsubj"), "no": ("dudó", "advmod")}
    c, _ = _hecho("Irene Valdés, que no dudó, visitó Lugarna.", arbol, "+ hecho narrador",
                  upos={"no": "ADV", "que": "PRON"}, feats={"no": "Polarity=Neg"}, verbos=("visitó", "dudó"))
    assert c.polarity == Polarity.afirmativa


def test_discurso_referido_no_es_del_narrador():
    arbol = {"visitó": ("dice", "ccomp"), "que": ("visitó", "mark"), "Se": ("dice", "expl"),
             "Irene": ("visitó", "nsubj"), "Lugarna": ("visitó", "obj")}
    up = {"Se": "PRON", "que": "SCONJ"}
    c, ver = _hecho("Se dice que Irene Valdés visitó Lugarna.", arbol, "+ hecho narrador", upos=up,
                    verbos=("dice", "visitó"))
    assert c.decision.reason_code == "atribucion_referida_no_narrador" and not es_publicable(c.decision)
    assert c.decision.status != ClaimStatus.sustentado
    # Atribuido por el modelo a una fuente: no se bloquea; lo juzga el verificador.
    c2, _ = _hecho("Se dice que Irene Valdés visitó Lugarna.", arbol, "+ hecho fuente", upos=up,
                   verbos=("dice", "visitó"))
    assert c2.decision.reason_code != "atribucion_referida_no_narrador"


# ------------------------------------------------------------------ identidad: candidatos solo semánticos
def _candidata(nombre, tipo, n):
    eid = derive_id("ent", VAULT, "publicada", nombre)
    ev = {"evidence_id": derive_id("evd", VAULT, "pub", nombre), "document_id": derive_id("doc", VAULT, "otro"),
          "source_hash": "sha256:" + "0" * 64, "chunk_id": derive_id("chk", VAULT, "otro", str(n)), "quote": f"{nombre} vivió allí.",
          "char_start": 0, "char_end": len(f"{nombre} vivió allí."), "anchor_verified": True}
    return EntityCandidate(entity_id=eid, preferred_label=nombre, entity_type=Etiqueta(code=tipo, label_es=tipo),
                           evidences=[ev], retrieved_by=["semantica"], similarity=0.88, nivel_visibilidad="general")


class BusquedaSemantica(BusquedaFalsa):
    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        self.perfiles.append(profile)
        return list(self.candidatos)


def test_candidatas_solo_semanticas_de_tipo_o_nombre_incompatible_no_se_verifican():
    texto = "Irene Valdés llegó a Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC")])
    cands = [_candidata("Puerto Ceniza", "lugar", 0),          # tipo incompatible con persona
             _candidata("Tomás Ruiz", "persona", 1),            # dos nombres completos sin palabra común
             _candidata("Irene Brun", "persona", 2)]            # comparte «Irene»: se verifica
    ver = VerificadorFalso(identidad=lambda el: "distinta")
    lote = ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar")), []), ver,
                    BusquedaSemantica(cands), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    props = [el["proposicion"] for p in ver.peticiones if "identidad" in (p.system or "")
             for el in json.loads(p.prompt)["elementos"]]
    irene = [x for x in props if x.startswith("«Irene Valdés»")]
    assert len(irene) == 1 and "Irene Brun" in irene[0]
    assert lote.metrics.discarded_by_reason.get("candidata_semantica_incompatible", 0) >= 2


def test_candidata_por_nombre_se_verifica_aunque_el_tipo_difiera():
    texto = "Irene Valdés llegó a Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC")])
    lexica = _candidata("Irene Valdés", "lugar", 3).model_copy(update={"retrieved_by": ["nombre"]})
    ver = VerificadorFalso(identidad=lambda el: "distinta")
    ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar")), []), ver,
             BusquedaSemantica([lexica]), documentos={ch.chunk_id: doc})
    props = [el["proposicion"] for p in ver.peticiones if "identidad" in (p.system or "")
             for el in json.loads(p.prompt)["elementos"]]
    assert any(x.startswith("«Irene Valdés»") for x in props)  # el tipo puede estar mal: se pregunta
