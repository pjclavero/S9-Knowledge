"""B02.4, ronda 6: causas reales de «0 afirmaciones aceptadas» en la comprobación real.

Cada caso reproduce, con textos inventados y Stanza sin modelo, la forma de una
respuesta real de Qwen que se perdía en el embudo (ver INFORME_B02_4.md, ronda 6):
tramo con otra mayúscula, acontecimiento cuyo disparador no es literal
(paréntesis biográfico), clasificación con cópula y valor literal, alias en
lista, tiempo no literal, y los controles que faltaban: negación del modelo sin
marca sintáctica, alcance de la negación, dirección invertida, objeto que es
sujeto de otra oración y respuestas del verificador con ids que no se pidieron.
"""
from __future__ import annotations

import json

from s9k_contrato.conocimiento import ClaimStatus, Polarity, es_publicable

from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento
from test_ronda5 import _hecho, entidades, sin_violaciones

F = {"f": "+ hecho narrador"}

BIO = ("Irene Valdés (Lugarna, hacia 802-Montefrío; 840) fue una capitana mercenaria al servicio de la Liga "
       "Austral. Ejerció como una de las jefas de la Compañía Blanca y también fue conocida como Irene von Tal "
       "y Irina Tal.")


# Primera frase: «capitana» es predicado nominal con cópula «fue» (como lo analiza Stanza).
ARBOL_BIO = {"fue": ("capitana", "cop"), "Irene": ("capitana", "nsubj"), "Valdés": ("Irene", "flat"),
             "una": ("capitana", "det"), "mercenaria": ("capitana", "amod"), "servicio": ("capitana", "nmod"),
             "al": ("servicio", "case"), "Liga": ("servicio", "nmod"), ("de", 0): ("Liga", "case"),
             ("la", 0): ("Liga", "det"), "Austral": ("Liga", "flat")}


def _bio(r, ver=None):
    ch = fragmento(BIO)
    doc = documento_stanza(BIO, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Montefrío", "LOC"),
                                           ("Liga Austral", "ORG"), ("Compañía Blanca", "ORG"),
                                           ("Irene von Tal", "PER"), ("Irina Tal", "PER")],
                           cadenas=[["Irene Valdés", "Ejerció"]], verbos={"Ejerció", "fue"},
                           upos={"von": "ADP", "al": "ADP", "de": "ADP", "la": "DET", "una": "DET"},
                           arbol=ARBOL_BIO)
    e = entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar"), ("Montefrío", "lugar"),
                  ("Liga Austral", "organización"), ("Compañía Blanca", "organización"))
    ver = ver or VerificadorFalso()
    lote = ejecutar([ch], GeneradorFalso(e, r), ver, documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    return lote, ver


def _irene(lote):
    return next(x for x in lote.entities if x.preferred_label == "Irene Valdés")


def test_biografia_con_parentesis_copula_mayuscula_y_alias_en_lista():
    r = [("afirmacion", "fue", {"s": "Irene Valdés", "p": "era",
                                "v": "capitana mercenaria al servicio de la Liga Austral", **F}),
         ("evento", "nacida", {"tipo": "nacimiento", "part": ["Irene Valdés|nacida"], "lugar": "Lugarna",
                               "t": "hacia 802", **F}),
         ("evento", "muerta", {"tipo": "muerte", "part": ["Irene Valdés|muerta"], "lugar": "Montefrío",
                               "t": "840", **F}),
         ("afirmacion", "ejerció como", {"s": "Irene Valdés", "p": "jefa", "o": "Compañía Blanca", **F}),
         ("afirmacion", "también fue conocida como", {"s": "Irene Valdés", "p": "conocida como",
                                                      "o": ["Irene von Tal", "Irina Tal"], **F})]
    lote, _ = _bio(r)
    irene = _irene(lote)
    # Alias en lista: todos los nombres, no solo el primero.
    assert [a.text for a in irene.aliases] == ["Irene von Tal", "Irina Tal"]
    sobre = {c.predicate.code: c for c in lote.claims if c.subject_id == irene.entity_id}
    # Cópula con valor literal = clasificación «ser».
    ser = sobre["ser"]
    assert ser.object_value.original_text == "capitana mercenaria al servicio de la Liga Austral"
    # «ejerció como» frente a «Ejerció como»: mismo tramo con otra mayúscula.
    jefa = sobre["jefa"]
    assert jefa.object_entity_id == next(x.entity_id for x in lote.entities if x.preferred_label == "Compañía Blanca")
    evs = {x.evidence_id: x.quote for x in lote.evidences}
    assert evs[jefa.evidence_ids[0]].startswith("Ejerció como")
    # Nacimiento y muerte en el paréntesis: anclados por sus argumentos, dos acontecimientos distintos.
    eventos = {e.entity_type.code: e for e in lote.entities if e.is_event}
    assert set(eventos) == {"nacimiento", "muerte"}
    lugares = {ev.place_entity_id for ev in lote.events}
    assert len(lote.events) == 2 and len(lugares) == 2
    assert all(evs[e.evidence_ids[0]] == BIO.split(". ")[0] + "." for e in eventos.values())
    publicadas = [c for c in lote.claims if es_publicable(c.decision)]
    # Ronda 6: «nacida» y «muerta» no son palabras del texto: rol genérico, nunca el inventado.
    # B02.4 (DO-06): todos los argumentos declarados son literales y de la misma frase: la vía de antes.
    assert {c.predicate.code for c in publicadas} == {"ser", "jefa", "participa_como_participante"}
    assert lote.metrics.discarded_by_reason.get("rol_no_literal_generico") == 2


def test_copula_sin_analisis_de_copula_no_es_ser_y_ser_redundante_no_se_duplica():
    # «…constituyen nobleza» extraído como «es nobleza»: sin cópula en la sintaxis no hay «ser».
    r = [("afirmacion", "fue", {"s": "Irene Valdés", "p": "era", "v": "mercenaria", **F})]
    lote, _ = _bio(r)
    assert lote.claims == [] and lote.metrics.discarded_by_reason.get("predicado_copulativo") == 1
    r = [("afirmacion", "fue", {"s": "Irene Valdés", "p": "era",
                                "v": "capitana mercenaria al servicio de la Liga Austral", **F}),
         ("afirmacion", "fue", {"s": "Irene Valdés", "p": "cargo",
                                "v": "capitana mercenaria al servicio de la Liga Austral", **F})]
    lote, _ = _bio(r)
    assert [c.predicate.code for c in lote.claims] == ["cargo"]
    assert lote.metrics.discarded_by_reason.get("ser_redundante_con_atributo") == 1


def test_rol_de_participante_solo_si_el_texto_lo_dice():
    texto = "Irene Valdés fue la vencedora de la batalla de Lugarna contra Tomás Ruiz."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Tomás Ruiz", "PER")])
    r = [("evento", "batalla", {"tipo": "batalla", "part": ["Irene Valdés|vencedora", "Tomás Ruiz|atacante"],
                                "lugar": "Lugarna", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar"),
                                                   ("Tomás Ruiz", "persona")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    nombre = {e.entity_id: e.preferred_label for e in lote.entities}
    roles = sorted((nombre[c.subject_id], c.predicate.code) for c in lote.claims)
    assert roles == [("Irene Valdés", "participa_como_vencedora"), ("Tomás Ruiz", "participa_como_participante")]


def test_acontecimiento_sin_argumentos_literales_suficientes_no_se_ancla():
    # B02.4 (organizador, 23-12): basta un participante literal en una sola frase; el lugar no literal
    # («Valdeluz») no impide anclar. La evidencia es la frase literal y nunca se autoacepta.
    r = [("evento", "nacida", {"tipo": "nacimiento", "part": ["Irene Valdés|nacida"], **F}),
         ("evento", "fallecida", {"tipo": "muerte", "part": ["Irene Valdés|muerta"], "lugar": "Valdeluz", **F})]
    lote, _ = _bio(r)
    eventos = {e.entity_type.code: e for e in lote.entities if e.is_event}
    assert set(eventos) == {"nacimiento", "muerte"}
    # «nacida»: su único argumento declarado es literal → vía de antes. «fallecida»: «Valdeluz» no es literal →
    # nunca se autoacepta.
    assert eventos["nacimiento"].decision.auto_accepted is True
    assert eventos["muerte"].decision.auto_accepted is False
    evs = {x.evidence_id: x.quote for x in lote.evidences}
    assert all(evs[e.evidence_ids[0]] == BIO.split(". ")[0] + "." for e in eventos.values())
    # Sin ningún participante literal sí se pierde, y queda como incidencia visible.
    r = [("evento", "nacida", {"tipo": "nacimiento", "part": ["Tomás Ruiz|nacido"], "lugar": "Lugarna", **F})]
    lote, _ = _bio(r)
    assert not [e for e in lote.entities if e.is_event]
    assert [i.code for i in lote.issues if i.code == "hecho_sin_cita_localizada"] == ["hecho_sin_cita_localizada"]


def test_acontecimiento_por_argumentos_con_negacion_queda_pendiente():
    r = [("evento", "nacida", {"tipo": "nacimiento", "part": ["Irene Valdés|nacida"], "lugar": "Lugarna",
                               "t": "hacia 802", "f": "- hecho narrador"})]
    lote, _ = _bio(r)
    [ev] = [e for e in lote.entities if e.is_event]
    assert ev.decision.reason_code == "factualidad_sin_contraste" and not es_publicable(ev.decision)


def test_tiempo_no_literal_se_descarta_sin_bloquear_el_acontecimiento():
    # «batalla» con «t»: «exacta» en la comprobación real: el tiempo no es de la cita.
    texto = "Murió Irene Valdés en Montefrío."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC")], verbos={"Murió"})
    r = [("evento", "murió", {"tipo": "muerte", "part": ["Irene Valdés|fallecida"], "lugar": "Montefrío",
                              "t": "exacta", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Montefrío", "lugar")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [ev] = lote.events
    assert ev.time is None and es_publicable(ev.decision)
    assert lote.metrics.discarded_by_reason.get("tiempo_no_literal") == 1


def test_copula_con_objeto_entidad_sigue_descartada():
    r = [("afirmacion", "fue", {"s": "Irene Valdés", "p": "fue", "o": "Liga Austral", **F})]
    lote, _ = _bio(r)
    assert lote.claims == [] and lote.metrics.discarded_by_reason.get("predicado_copulativo") == 1


def test_negacion_del_modelo_sin_marca_sintactica_queda_pendiente():
    arbol = {"Irene": ("visitó", "nsubj"), "Lugarna": ("visitó", "obj")}
    c, ver = _hecho("Irene Valdés visitó Lugarna.", arbol, "- hecho narrador")
    # Ni se publica la negación ni se convierte en afirmativa: pendiente, sin pasar por el verificador.
    assert c.polarity == Polarity.negativa and c.decision.reason_code == "negacion_sin_marca_sintactica"
    assert c.decision.status == ClaimStatus.candidato and not es_publicable(c.decision)
    # Con la negación en la sintaxis, el «-» se respeta y se verifica.
    c2, _ = _hecho("Irene Valdés no visitó Lugarna.", {**arbol, "no": ("visitó", "advmod")}, "- hecho narrador",
                   upos={"no": "ADV"}, feats={"no": "Polarity=Neg"})
    assert c2.polarity == Polarity.negativa and es_publicable(c2.decision)


def _largo(texto, arbol, ext, r_attrs, upos=None, feats=None, verbos=()):
    ch = fragmento(texto)
    nombres = [(n, t, tt) for n, t, tt in [("Irene Valdés", "PER", "persona"), ("Lugarna", "LOC", "lugar"),
                                          ("Tomás Ruiz", "PER", "persona")] if n in texto]
    doc = documento_stanza(texto, entidades=[(n, t) for n, t, _ in nombres],
                           arbol=arbol, upos=upos or {}, feats=feats or {}, verbos=verbos)
    r = [("afirmacion", ext, r_attrs)]
    lote = ejecutar([ch], GeneradorFalso(entidades(*[(n, tt) for n, _, tt in nombres]), r), VerificadorFalso(),
                    documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [c] = lote.claims
    return c


def test_negacion_de_otra_parte_del_tramo_no_niega_el_hecho():
    # «pero no así en Aragón, donde las caballerías… constituyen nobleza»: el «no» niega «así».
    texto = "Pero no así en Lugarna, donde Irene Valdés gobernó Lugarna."
    arbol = {"no": ("así", "advmod"), "en": ("Lugarna", "case"), "Lugarna": ("así", "obl"),
             "donde": ("gobernó", "advmod"), "gobernó": (("Lugarna", 0), "acl"), "Irene": ("gobernó", "nsubj"),
             "Valdés": ("Irene", "flat"), ("Lugarna", 1): ("gobernó", "obj")}
    ext = "no así en Lugarna, donde Irene Valdés gobernó"
    c = _largo(texto, arbol, ext, {"s": "Irene Valdés", "p": "gobernó", "o": "Lugarna", **F},
               upos={"no": "ADV", "así": "ADV", "en": "ADP", "donde": "ADV", "Pero": "CCONJ"},
               feats={"no": "Polarity=Neg"}, verbos=("gobernó",))
    assert c.polarity == Polarity.afirmativa


def test_objeto_que_es_sujeto_de_otra_oracion_no_se_publica():
    # «accedió don Pedro, fiado en el amor que le manifestaba el de Monforte»
    texto = "Accedió Irene Valdés, fiada en el amor que le mostraba Tomás Ruiz."
    arbol = {"Irene": ("Accedió", "nsubj"), "Valdés": ("Irene", "flat"), "fiada": ("Accedió", "advcl"),
             "amor": ("fiada", "obl"), "mostraba": ("amor", "acl"), "que": ("mostraba", "obj"),
             "Tomás": ("mostraba", "nsubj"), "Ruiz": ("Tomás", "flat")}
    c = _largo(texto, arbol, "Accedió Irene Valdés, fiada en el amor que le mostraba Tomás Ruiz",
               {"s": "Irene Valdés", "p": "accedió", "o": "Tomás Ruiz", **F},
               upos={"que": "PRON", "le": "PRON", "en": "ADP", "el": "DET"}, verbos=("Accedió", "mostraba", "fiada"))
    assert c.decision.reason_code == "objeto_sujeto_de_otra_oracion" and not es_publicable(c.decision)


def test_verificador_que_renumera_los_ids_no_asigna_ningun_veredicto():
    class Renumera(VerificadorFalso):
        def generate(self, req):
            res = super().generate(req)
            filas = json.loads(res.text)
            # Como Qwen en la comprobación real: «c1», «c2»… en lugar de los ids pedidos.
            return res.model_copy(update={"text": json.dumps({f"c{i + 1}": v for i, v in enumerate(filas.values())})})

    r = [("afirmacion", "ejerció como", {"s": "Irene Valdés", "p": "jefa", "o": "Compañía Blanca", **F})]
    lote, ver = _bio(r, Renumera())
    assert [i for i in lote.issues if i.code == "verificacion_ids_ajenos"]
    assert not [x for x in [*lote.entities, *lote.claims] if x.decision.status == ClaimStatus.sustentado]
    assert lote.chunk_ids_pending                               # sin veredicto: pendiente, no aceptado


def test_acontecimiento_por_argumentos_en_dos_frases_es_ambiguo():
    texto = "Irene Valdés vivió en Lugarna. Irene Valdés volvió a Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"),
                                             ("Irene Valdés", "PER", 1), ("Lugarna", "LOC", 1)])
    r = [("evento", "nacida", {"tipo": "nacimiento", "part": ["Irene Valdés|nacida"], "lugar": "Lugarna", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert not lote.events and lote.metrics.discarded_by_reason.get("anclaje_ausente") == 1


def test_tramo_ocr_con_otros_espacios_se_ancla_al_texto_del_documento():
    texto = "Tomás Ruiz   engañó siempre , negándole todo , a Irene Valdés."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Irene Valdés", "PER")], verbos={"engañó"})
    r = [("afirmacion", "Tomás Ruiz engañó siempre, negándole todo, a Irene Valdés",
          {"s": "Tomás Ruiz", "p": "engañó", "o": "Irene Valdés", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Tomás Ruiz", "persona"), ("Irene Valdés", "persona")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [c] = lote.claims
    evs = {x.evidence_id: x.quote for x in lote.evidences}
    assert evs[c.evidence_ids[0]] == texto and es_publicable(c.decision)
    # Una palabra distinta no se ancla: no es una diferencia de espacios.
    r2 = [("afirmacion", "Tomás Ruiz engañó siempre, negándole nada, a Irene Valdés",
           {"s": "Tomás Ruiz", "p": "engañó", "o": "Irene Valdés", **F})]
    lote2 = ejecutar([ch], GeneradorFalso(entidades(("Tomás Ruiz", "persona"), ("Irene Valdés", "persona")), r2),
                     VerificadorFalso(), documentos={ch.chunk_id: doc})
    assert not lote2.claims and lote2.metrics.discarded_by_reason.get("anclaje_ausente") == 1


def test_espacios_distintos_no_toleran_otros_signos_y_la_cita_cubre_el_tramo_real():
    texto = "Tomás Ruiz, engañó siempre a Irene Valdés."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Irene Valdés", "PER")], verbos={"engañó"})
    e = entidades(("Tomás Ruiz", "persona"), ("Irene Valdés", "persona"))
    r = [("afirmacion", "Tomás Ruiz engañó siempre", {"s": "Tomás Ruiz", "p": "engañó", "o": "Irene Valdés", **F})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    # Falta la coma: no es solo un espacio (no es tolerante). Desde la orden del propietario del 23-12
    # se ancla al tramo LITERAL, que es la evidencia, y nunca se autoacepta (test_tramo_literal.py).
    [c] = lote.claims
    assert {x.quote for x in lote.evidences if x.evidence_id in c.evidence_ids} == {texto}
    assert c.decision.auto_accepted is False
    # El tramo real (con más espacios) llega a la frase siguiente: la cita incluye las dos frases.
    texto2 = "Tomás Ruiz engañó                a Irene Valdés. Ella huyó."
    ch2 = fragmento(texto2)
    doc2 = documento_stanza(texto2, entidades=[("Tomás Ruiz", "PER"), ("Irene Valdés", "PER")],
                            verbos={"engañó", "huyó"}, pronombres={"Ella"})
    r2 = [("afirmacion", "engañó a Irene Valdés. Ella", {"s": "Tomás Ruiz", "p": "engañó", "o": "Irene Valdés", **F})]
    lote2 = ejecutar([ch2], GeneradorFalso(e, r2), VerificadorFalso(), documentos={ch2.chunk_id: doc2})
    [c] = lote2.claims
    evs = {x.evidence_id: x.quote for x in lote2.evidences}
    assert evs[c.evidence_ids[0]] == texto2


def test_acontecimiento_negado_en_la_sintaxis_corrige_el_mas_del_modelo():
    texto = "Irene Valdés no murió en Montefrío."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC")], verbos={"murió"},
                           arbol={"Irene": ("murió", "nsubj"), "no": ("murió", "advmod"), "Montefrío": ("murió", "obl")},
                           upos={"no": "ADV", "en": "ADP"}, feats={"no": "Polarity=Neg"})
    r = [("evento", "murió", {"tipo": "muerte", "part": ["Irene Valdés|fallecida"], "lugar": "Montefrío", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Irene Valdés", "persona"), ("Montefrío", "lugar")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert [c.polarity for c in lote.claims] == [Polarity.negativa]


def test_llamada_unica_con_ids_de_mencion():
    # Ronda 6d: ER es la única modalidad. Los hechos pueden nombrar las entidades del contexto por id
    # («@m2»); un id desconocido no se resuelve y el hecho se descarta. Mismo resultado que con nombres.
    ch = fragmento(BIO)
    doc = documento_stanza(BIO, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Montefrío", "LOC"),
                                           ("Liga Austral", "ORG"), ("Compañía Blanca", "ORG"),
                                           ("Irene von Tal", "PER"), ("Irina Tal", "PER")],
                           cadenas=[["Irene Valdés", "Ejerció"]], verbos={"Ejerció", "fue"},
                           upos={"von": "ADP", "al": "ADP", "de": "ADP", "la": "DET", "una": "DET"}, arbol=ARBOL_BIO)
    e = entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar"), ("Montefrío", "lugar"),
                  ("Liga Austral", "organización"), ("Compañía Blanca", "organización"))
    r = [("afirmacion", "fue", {"s": "Irene Valdés", "p": "era",
                                "v": "capitana mercenaria al servicio de la Liga Austral", **F}),
         ("afirmacion", "ejerció como", {"s": "Irene Valdés", "p": "jefa", "o": "Compañía Blanca", **F})]
    # Ids por orden alfabético de las entidades NER: m1 = Compañía Blanca, m2 = Irene Valdés.
    r_ids = [r[0], ("afirmacion", "ejerció como", {"s": "@m2", "p": "jefa", "o": "@m1", **F}),
             ("afirmacion", "fue", {"s": "@m9", "p": "cargo", "v": "capitana", **F})]      # id desconocido
    nombres = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    gen = GeneradorFalso(e, r_ids)
    ids = ejecutar([ch], gen, VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(ids, ch)
    assert len(gen.peticiones) == 1 and "m2=Irene Valdés" in gen.peticiones[0].prompt
    resumen = lambda lote: sorted((c.predicate.code, c.subject_id, c.object_entity_id) for c in lote.claims)
    assert resumen(ids) == resumen(nombres) and len(ids.claims) == 2
    assert sorted(x.preferred_label for x in ids.entities) == sorted(x.preferred_label for x in nombres.entities)
