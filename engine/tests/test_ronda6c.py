"""B02.4, ronda 6c: defectos de la comparación corta E+R / ER con Qwen real.

- Un elemento malformado en la respuesta («alias» como lista de objetos dentro de una
  entidad) tiraba el fragmento entero (`json_invalido`): se quita solo ese elemento.
- Dos acontecimientos con el mismo disparador en la misma frase producían el mismo
  identificador y el lote era inválido (`ID_DUPLICADO`): se fusionan.
- Un adjetivo que describe al pariente que nombra el predicado («madre Italiana») no se publica
  como atributo del sujeto.
- Un gentilicio («alemán», «Italiana») nunca es entidad persona u organización, ni un nombre
  suelto que el NER no da como persona y es parte del nombre de una persona («Blume»).
"""
from __future__ import annotations

import json

from s9k_contrato.conocimiento import ClaimStatus

from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento, resultado
from test_ronda5 import entidades, sin_violaciones

F = {"f": "+ hecho narrador"}


def test_elemento_malformado_se_quita_sin_perder_el_fragmento():
    from s9k_engine.langextract_adapter import sanear_salida
    malo = ('```json\n{"extractions": [\n{"entidad":"Irene Valdés","entidad_":{"tipo":"persona"},'
            '"alias":[{"nombre":"Irina Tal","ta":"apodo"}]},\n'
            '{"entidad":"Lugarna","entidad_":{"tipo":"lugar"}}]}\n```')
    limpio, n = sanear_salida(malo)
    assert n == 1
    cuerpo = json.loads(limpio.strip().removeprefix("```json").removesuffix("```"))
    assert cuerpo["extractions"] == [{"entidad": "Irene Valdés", "entidad_": {"tipo": "persona"}},
                                     {"entidad": "Lugarna", "entidad_": {"tipo": "lugar"}}]
    # Atributos que no son un objeto: también se quita el elemento.
    assert sanear_salida('{"extractions": [{"entidad":"Lugarna","entidad_":["lugar"]}]}')[1] == 1
    bueno = '```json\n{"extractions": [{"entidad":"Lugarna","entidad_":{"tipo":"lugar"}}]}\n```'
    assert sanear_salida(bueno) == (bueno, 0)          # sin cambios: el texto es el mismo
    texto = "Irene Valdés nació en Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC")])
    gen = GeneradorFalso(lambda req: resultado(malo), [])
    lote = ejecutar([ch], gen, VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert lote.chunk_ids_processed == [ch.chunk_id]
    assert lote.metrics.discarded_by_reason.get("extraccion_malformada") == 1


def test_dos_acontecimientos_con_el_mismo_disparador_se_fusionan():
    texto = "En Lugarna murieron Irene Valdés y Tomás Ruiz."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Lugarna", "LOC"), ("Irene Valdés", "PER"), ("Tomás Ruiz", "PER")])
    r = [("evento", "murieron", {"tipo": "muerte", "part": ["Irene Valdés"], "lugar": "Lugarna", **F}),
         ("evento", "murieron", {"tipo": "muerte", "part": ["Tomás Ruiz", "Tomás Ruiz|vencedor"], "lugar": "Lugarna",
                                 **F})]           # rol que el texto no dice = «participante»: repetido
    lote = ejecutar([ch], GeneradorFalso(entidades(("Lugarna", "lugar"), ("Irene Valdés", "persona"),
                                                   ("Tomás Ruiz", "persona")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [ev] = lote.events
    nombre = {e.entity_id: e.preferred_label for e in lote.entities}
    assert sorted(nombre[p.entity_id] for p in ev.participants) == ["Irene Valdés", "Tomás Ruiz"]
    assert len(ev.participants) == 2 and len(set(ev.claim_ids)) == len(ev.claim_ids) == 2
    assert lote.metrics.discarded_by_reason.get("acontecimiento_fusionado") == 1
    assert lote.metrics.discarded_by_reason.get("participante_repetido") == 1


GENT = ("Tomás Ruiz nació en Lugarna; su padre fue Alemán, llamado Oto Brand, y su madre Italiana. "
        "Brand significa marca.")
# «fue Alemán»: cópula (Stanza da el nombre propio como predicado); «Italiana» adjetivo de «madre».
ARBOL_GENT = {"fue": ("Alemán", "cop"), "padre": ("Alemán", "nsubj"), ("su", 0): ("padre", "det"),
              "Italiana": ("madre", "amod"), ("su", 1): ("madre", "det")}


def test_gentilicio_y_nombre_suelto_nunca_son_entidades():
    ch = fragmento(GENT)
    doc = documento_stanza(GENT, entidades=[("Tomás Ruiz", "PER"), ("Lugarna", "LOC"), ("Alemán", "PER"),
                                            ("Oto Brand", "PER"), ("Italiana", "LOC"), ("Brand", "MISC", 1)],
                           arbol=ARBOL_GENT, upos={"Italiana": "ADJ", "su": "DET", "y": "CCONJ", "en": "ADP"},
                           verbos={"nació", "llamado", "significa"})
    e = entidades(("Tomás Ruiz", "persona"), ("Lugarna", "lugar"), ("Alemán", "persona"), ("Oto Brand", "persona"),
                  ("madre Italiana", "persona")) + [
        ("alias", "llamado Oto Brand", {"nombre": "Alemán", "alias": "Oto Brand", "ta": "apodo"}),
        ("alias", "su padre fue Alemán, llamado Oto Brand", {"nombre": "Oto Brand", "alias": "Alemán", "ta": "apodo"})]
    r = [("afirmacion", "su padre fue Alemán", {"s": "Tomás Ruiz", "p": "padre", "o": "Alemán", **F}),
         ("afirmacion", "su madre Italiana", {"s": "Tomás Ruiz", "p": "madre", "o": "madre Italiana", **F}),
         ("afirmacion", "significa", {"s": "Brand", "p": "significa", "v": "marca", **F})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    nombres = sorted(x.preferred_label for x in lote.entities if not x.is_event)
    assert nombres == ["Lugarna", "Oto Brand", "Tomás Ruiz"], nombres
    assert lote.claims == []
    assert not [a.text for x in lote.entities for a in x.aliases]          # «Alemán» no es otro nombre de Oto
    d = lote.metrics.discarded_by_reason
    assert d.get("predicado_nominal") and d.get("nombre_comun") and d.get("nombre_parcial_suelto")
    assert d.get("alias_predicado_nominal") == 1


def test_valor_que_describe_al_pariente_del_predicado_queda_candidato():
    texto = "Tomás Ruiz nació en Lugarna, de padres nobles; su madre Italiana era de Lugarna. Tomás Ruiz ejerció de capitán."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Lugarna", "LOC")],
                           arbol={"nobles": ("padres", "amod"), "Italiana": ("madre", "amod"),
                                  "su": ("madre", "det"), "capitán": ("ejerció", "obl")},
                           upos={"nobles": "ADJ", "Italiana": "ADJ", "su": "DET", "de": "ADP", "en": "ADP"},
                           verbos={"nació", "era", "ejerció"})
    r = [("afirmacion", "padres nobles", {"s": "Tomás Ruiz", "p": "padres", "v": "nobles", **F}),
         ("afirmacion", "madre Italiana", {"s": "Tomás Ruiz", "p": "madre", "v": "Italiana", **F}),
         ("afirmacion", "nació en", {"s": "Tomás Ruiz", "p": "nacimiento", "o": "Lugarna", **F}),
         ("afirmacion", "ejerció de", {"s": "Tomás Ruiz", "p": "ejerció de", "v": "capitán", **F}),
         # Ronda 6d: el mismo hecho invertido (predicado = el adjetivo, valor = el pariente).
         ("afirmacion", "padres nobles", {"s": "Tomás Ruiz", "p": "nobleza", "v": "padres", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Tomás Ruiz", "persona"), ("Lugarna", "lugar")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    por = {c.predicate.label_es: c for c in lote.claims}
    for p in ("padres", "madre", "nobleza"):
        assert por[p].decision.status == ClaimStatus.candidato
        assert por[p].decision.reason_code == "valor_modifica_al_predicado"
    assert por["nacimiento"].decision.status == ClaimStatus.sustentado        # el control no bloquea lo demás
    # El valor depende del predicado pero no lo describe (complemento, no adjetivo): se publica.
    assert por["ejerció de"].decision.status == ClaimStatus.sustentado


def test_sustantivo_en_aposicion_al_sujeto_con_adjetivo_si_se_publica():
    texto = "Tomás Ruiz, capitán mercenario, vivía en Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Lugarna", "LOC")],
                           arbol={"capitán": ("Tomás", "appos"), "mercenario": ("capitán", "amod"),
                                  "Ruiz": ("Tomás", "flat")},
                           upos={"mercenario": "ADJ", "en": "ADP"}, verbos={"vivía"})
    r = [("afirmacion", "capitán mercenario", {"s": "Tomás Ruiz", "p": "cargo", "v": "capitán", **F})]
    lote = ejecutar([ch], GeneradorFalso(entidades(("Tomás Ruiz", "persona"), ("Lugarna", "lugar")), r),
                    VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [c] = lote.claims
    assert c.decision.status == ClaimStatus.sustentado


def test_verbo_de_denominacion_no_es_parte_del_alias():
    texto = "Tomás Ruiz, llamado Oto Brand, vivía en Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Lugarna", "LOC")], verbos={"llamado", "vivía"})
    e = entidades(("Tomás Ruiz", "persona"), ("Lugarna", "lugar")) + [
        ("alias", "Tomás Ruiz, llamado Oto Brand", {"nombre": "Tomás Ruiz", "alias": "Lugarna, llamado Oto Brand",
                                                     "ta": "apodo"})]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    tomas = next(x for x in lote.entities if x.preferred_label == "Tomás Ruiz")
    assert [a.text for a in tomas.aliases] == ["Oto Brand"]
    assert not [x for x in lote.entities if x.preferred_label.startswith("llamado")]


def test_cargo_coordinado_con_nombre_comun_no_es_entidad():
    texto = "Tomás Ruiz, a quien eligieron por Regente y suprema cabeza, vivía en Lugarna con Pedro y los caballeros."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Regente", "PER"), ("Lugarna", "LOC"),
                                             ("Pedro", "PER")],
                           arbol={"Regente": ("eligieron", "obl"), "cabeza": ("Regente", "conj"),
                                  "suprema": ("cabeza", "amod"), ("y", 0): ("cabeza", "cc"),
                                  "caballeros": ("Pedro", "conj"), "los": ("caballeros", "det"),
                                  ("y", 1): ("caballeros", "cc")},
                           upos={"suprema": "ADJ", "los": "DET", "y": "CCONJ", "por": "ADP", "en": "ADP", "con": "ADP",
                                 "a": "ADP", "quien": "PRON"},
                           verbos={"eligieron", "vivía"})
    e = entidades(("Tomás Ruiz", "persona"), ("Regente", "cargo"), ("Lugarna", "lugar"), ("Pedro", "persona"))
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    nombres = sorted(x.preferred_label for x in lote.entities if not x.is_event)
    assert nombres == ["Lugarna", "Pedro", "Tomás Ruiz"], nombres                # «Pedro y los caballeros»: sí
    assert lote.metrics.discarded_by_reason.get("cargo_coordinado_con_nombre_comun") == 1


def test_nombre_corto_de_otra_persona_no_se_publica_ni_se_fusiona():
    # Ronda 6e: «Ricardo» junto a «Ricardo Brand» puede ser la misma persona o otra. Sin identidad que
    # los una (alias documentado): mención y entidad propias, no publicables; nada se fusiona por regla.
    from s9k_contrato.conocimiento import es_publicable
    texto = "Ricardo Brand vivía en Lugarna. Murió Ricardo de viejo."
    ch = fragmento(texto)
    ents = [("Ricardo Brand", "PER"), ("Lugarna", "LOC"), ("Ricardo", "PER", 1)]
    e = entidades(("Ricardo Brand", "persona"), ("Lugarna", "lugar"))
    doc = documento_stanza(texto, entidades=ents, verbos={"vivía", "Murió"})
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    por = {x.preferred_label: x for x in lote.entities if not x.is_event}
    assert set(por) == {"Ricardo Brand", "Lugarna", "Ricardo"}                 # no se fusiona por regla
    assert por["Ricardo"].decision.reason_code == "posible_duplicado" and not es_publicable(por["Ricardo"].decision)
    assert es_publicable(por["Ricardo Brand"].decision)
    assert lote.metrics.discarded_by_reason.get("posible_duplicado") == 1


def test_nombre_corto_unido_por_alias_documentado_si_se_publica():
    from s9k_contrato.conocimiento import es_publicable
    texto = "Brand, como llaman a Ricardo Brand, vivía en Lugarna."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Brand", "PER"), ("Ricardo Brand", "PER"), ("Lugarna", "LOC")],
                           verbos={"llaman", "vivía"}, upos={"como": "SCONJ", "a": "ADP", "en": "ADP"})
    e = entidades(("Ricardo Brand", "persona"), ("Lugarna", "lugar"))
    r = [("afirmacion", "Brand, como llaman", {"s": "Ricardo Brand", "p": "llamado", "v": "Brand", **F})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    personas = [x for x in lote.entities if not x.is_event and x.preferred_label != "Lugarna"]
    assert len(personas) == 1 and es_publicable(personas[0].decision)       # la identidad los une
