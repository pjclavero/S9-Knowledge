"""B02.4, ronda 6g: pérdidas del fragmento 0 de la comparación ER (biografía real, Qwen real).

- Una cadena de Stanza con el nombre completo y su nombre corto («X Y … X … X») se descartaba
  entera por unir dos nombres distintos sin alias, y con ella todos los hechos con el sujeto
  omitido. Ahora el nombre corto se aparta (sigue sin publicarse, `posible_duplicado`) y la
  cadena sirve para el nombre completo; salvo si la cadena contiene un título con nombre propio
  en aposición («la reina X Z»): otra identidad posible, se descarta entera como antes.
- «También fue conocida como …» con el sujeto omitido: la cadena daba dos menciones del mismo
  nombre y el alias se perdía; se ata al antecedente más cercano.
- Dos valores distintos del mismo atributo («capitana», «cartógrafa») se fundían en uno.
"""
from __future__ import annotations

from s9k_contrato.conocimiento import es_publicable

from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento
from test_ronda5 import entidades, sin_violaciones

F = {"f": "+ hecho narrador"}
UPOS = {"en": "ADP", "la": "DET", "a": "ADP", "de": "ADP", "y": "CCONJ", "como": "ADP", "Luego": "ADV",
        "capitana": "NOUN", "cartógrafa": "NOUN"}
E = entidades(("Irene Valdés", "persona"), ("Lugarna", "lugar"), ("Compañía Blanca", "organización"))
MANDO = [("afirmacion", "mandó", {"s": "Irene Valdés", "p": "mandó", "o": "Compañía Blanca", **F})]


def _lote(texto, cadenas, ents, r, arbol=None):
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=ents, cadenas=cadenas, verbos={"nació", "fue", "mandó", "sirvió",
                                                                           "Ejerció", "murió"},
                           upos=UPOS, arbol=arbol)
    lote = ejecutar([ch], GeneradorFalso(E, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    return lote


def test_nombre_corto_se_aparta_y_la_cadena_llega_al_nombre_completo():
    texto = "Irene Valdés nació en Lugarna. Irene fue capitana. Luego mandó la Compañía Blanca."
    lote = _lote(texto, [["Irene Valdés", ("Irene", 1), "mandó"]],
                 [("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Irene", "PER", 1), ("Compañía Blanca", "ORG")], MANDO)
    por = {x.preferred_label: x for x in lote.entities if not x.is_event}
    [c] = [c for c in lote.claims if c.predicate.label_es == "mandó"]
    assert c.subject_id == por["Irene Valdés"].entity_id and c.object_entity_id == por["Compañía Blanca"].entity_id
    assert es_publicable(c.decision)
    # El nombre corto no se fusiona por regla con el completo: entidad propia, no publicable.
    assert por["Irene"].decision.reason_code == "posible_duplicado" and not es_publicable(por["Irene"].decision)
    assert "cadena_incompatible" not in lote.metrics.discarded_by_reason


def test_titulo_con_nombre_en_aposicion_descarta_la_cadena_entera():
    # Dos personas homónimas («Irene Valdés» y «la reina Irene Tal») en una cadena de Stanza: no se aparta
    # nada; la cadena se descarta y el sujeto omitido no se atribuye a ninguna.
    texto = "Irene Valdés sirvió a la reina Irene Tal. Irene fue capitana. Luego mandó la Compañía Blanca."
    arbol = {("la", 0): ("reina", "det"), "reina": ("sirvió", "obj"), ("Irene", 1): ("reina", "appos"),
             "Tal": (("Irene", 1), "flat")}
    lote = _lote(texto, [["Irene Valdés", "la reina Irene Tal", ("Irene", 2), "mandó"]],
                 [("Irene Valdés", "PER"), ("Irene", "PER", 2), ("Compañía Blanca", "ORG")], MANDO, arbol)
    assert not [c for c in lote.claims if c.predicate.label_es == "mandó"]
    d = lote.metrics.discarded_by_reason
    assert d.get("cadena_incompatible") == 1 and d.get("extremo_por_cadena_descartada") == 1


def test_alias_con_sujeto_omitido_y_dos_menciones_del_nombre_en_la_cadena():
    texto = "Irene Valdés nació en Lugarna. Ejerció de capitana y fue conocida como Irina Tal. Irene Valdés murió."
    r = [("afirmacion", "fue conocida como", {"s": "Irene Valdés", "p": "conocida como", "v": "Irina Tal", **F})]
    lote = _lote(texto, [["Irene Valdés", "Ejerció", ("Irene Valdés", 1)]],
                 [("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Irene Valdés", "PER", 1)], r)
    [irene] = [x for x in lote.entities if x.preferred_label == "Irene Valdés"]
    assert [a.text for a in irene.aliases] == ["Irina Tal"]
    assert "alias_sin_sujeto_localizado" not in lote.metrics.discarded_by_reason


def test_dos_valores_distintos_del_mismo_atributo_no_se_funden():
    texto = "Irene Valdés fue capitana y cartógrafa en Lugarna."
    r = [("afirmacion", "capitana", {"s": "Irene Valdés", "p": "profesión", "v": "capitana", **F}),
         ("afirmacion", "cartógrafa", {"s": "Irene Valdés", "p": "profesión", "v": "cartógrafa", **F}),
         ("afirmacion", "capitana", {"s": "Irene Valdés", "p": "profesión", "v": "capitana", **F})]
    lote = _lote(texto, [], [("Irene Valdés", "PER"), ("Lugarna", "LOC")], r)
    valores = sorted(c.object_value.original_text for c in lote.claims if c.predicate.label_es == "profesión")
    assert valores == ["capitana", "cartógrafa"]                    # el repetido sí es el mismo hecho
    assert lote.metrics.discarded_by_reason.get("duplicado_semantico") == 1


def test_apartar_el_nombre_corto_no_basta_si_quedan_dos_personas():
    texto = "Irene Valdés nació en Lugarna con Tomás Ruiz. Irene fue capitana. Luego mandó la Compañía Blanca."
    lote = _lote(texto, [["Irene Valdés", "Tomás Ruiz", ("Irene", 1), "mandó"]],
                 [("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Tomás Ruiz", "PER"), ("Irene", "PER", 1),
                  ("Compañía Blanca", "ORG")], MANDO)
    assert not [c for c in lote.claims if c.predicate.label_es == "mandó"]
    assert lote.metrics.discarded_by_reason.get("cadena_incompatible") == 1


def test_etiqueta_del_acontecimiento_es_el_disparador_literal_si_es_corto():
    texto = "En 1150 Irene Valdés dirigió la defensa de Lugarna."
    r = [("evento", "dirigió la defensa de Lugarna", {"tipo": "militar", "part": ["Irene Valdés"], "lugar": "Lugarna",
                                                      "t": "En 1150", "tp": "exacta", "ti": "1150", **F})]
    lote = _lote(texto, [], [("Irene Valdés", "PER"), ("Lugarna", "LOC")], r)
    [ev] = [x for x in lote.entities if x.is_event]
    assert ev.preferred_label == "dirigió la defensa de Lugarna"         # no «militar (Irene Valdés)»
    largo = "dirigió con gran valor y astucia la defensa de Lugarna"
    r = [("evento", largo, {"tipo": "militar", "part": ["Irene Valdés"], "lugar": "Lugarna", **F})]
    lote = _lote(f"Irene Valdés {largo}.", [], [("Irene Valdés", "PER"), ("Lugarna", "LOC")], r)
    [ev] = [x for x in lote.entities if x.is_event]
    assert ev.preferred_label == "militar (Irene Valdés)"              # largo: respaldo «tipo (participante)»
