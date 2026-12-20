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

import json

from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, documento_stanza, ejecutar, fragmento
from s9k_engine import MotorIntegrado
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


# ---- verificación con el antecedente como contexto (Qwen real: 4 «parcial» con el sujeto por correferencia)
def _peticion_de(ver, predicado):
    for req in ver.peticiones:
        carga = json.loads(req.prompt)
        for e in carga["elementos"]:
            if f"— {predicado} —" in e["proposicion"]:
                return carga, e
    return None, None


def test_antecedente_va_como_contexto_con_su_frase_tambien_en_la_fase_2():
    texto = "Irene Valdés nació en Lugarna. Luego mandó la Compañía Blanca."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Compañía Blanca", "ORG")],
                           cadenas=[["Irene Valdés", "mandó"]], verbos={"nació", "mandó"}, upos=UPOS)
    for fase2 in (False, True):
        ver = VerificadorFalso()
        if fase2:          # análisis precalculado (sin Stanza): el fragmento no está en la caché del motor
            datos = MotorIntegrado(analizador=AnalizadorFalso({ch.chunk_id: doc})).analizar([ch])
            lote = MotorIntegrado(analizador=None).process([ch], contexto(GeneradorFalso(E, MANDO), ver),
                                                           analisis_precalculado=json.dumps(datos))
        else:
            lote = ejecutar([ch], GeneradorFalso(E, MANDO), ver, documentos={ch.chunk_id: doc})
        sin_violaciones(lote, ch)
        carga, e = _peticion_de(ver, "mandó")
        citas = carga["citas"]
        assert [citas[c] for c in e["citas"]] == ["Luego mandó la Compañía Blanca."]
        assert [citas[c] for c in e["contexto"]] == ["Irene Valdés nació en Lugarna."]     # la frase, no el nombre
        assert any("«contexto»" in (r.system or "") for r in ver.peticiones)


def test_la_misma_proposicion_se_verifica_una_vez():
    texto = "Irene Valdés nació en Lugarna. Luego mandó la Compañía Blanca."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Compañía Blanca", "ORG")],
                           cadenas=[["Irene Valdés", "mandó"]], verbos={"nació", "mandó"}, upos=UPOS)
    ver = VerificadorFalso()
    lote = ejecutar([ch], GeneradorFalso(E, MANDO + MANDO), ver, documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    pedidas = [e["proposicion"] for r in ver.peticiones for e in json.loads(r.prompt)["elementos"]
               if "— mandó —" in e["proposicion"]]
    assert len(pedidas) == 1                                       # una vez, no dos
    assert all(es_publicable(c.decision) for c in lote.claims if c.predicate.label_es == "mandó")


def test_valor_con_nombre_de_entidad_en_aposicion_es_el_objeto():
    texto = "Irene Valdés sirvió al rey Tomás Ruiz de Lugarna."
    arbol = {"rey": ("sirvió", "obl"), "al": ("rey", "case"), "Tomás": ("rey", "appos"), "Ruiz": ("Tomás", "flat"),
             ("de", 0): ("Lugarna", "case"), "Lugarna": ("Tomás", "nmod"), ("Irene", 0): ("sirvió", "nsubj"),
             "Valdés": ("Irene", "flat")}
    r = [("afirmacion", "sirvió al", {"s": "Irene Valdés", "p": "al servicio de", "v": "rey Tomás Ruiz de Lugarna", **F})]
    lote = _lote(texto, [], [("Irene Valdés", "PER"), ("Tomás Ruiz", "PER"), ("Lugarna", "LOC")], r, arbol)
    por = {x.preferred_label: x.entity_id for x in lote.entities if not x.is_event}
    [c] = [c for c in lote.claims if c.predicate.label_es == "al servicio de"]
    assert c.object_entity_id == por["Tomás Ruiz"] and c.object_value is None
    # Sin aposición («el hijo de Tomás Ruiz»): el valor no es la entidad; sigue siendo un valor.
    texto = "Irene Valdés sirvió al hijo de Tomás Ruiz."
    arbol = {"hijo": ("sirvió", "obl"), "al": ("hijo", "case"), "Tomás": ("hijo", "nmod"), "Ruiz": ("Tomás", "flat"),
             ("de", 0): ("Tomás", "case")}
    r = [("afirmacion", "sirvió al", {"s": "Irene Valdés", "p": "al servicio de", "v": "hijo de Tomás Ruiz", **F})]
    lote = _lote(texto, [], [("Irene Valdés", "PER"), ("Tomás Ruiz", "PER")], r, arbol)
    [c] = [c for c in lote.claims if c.predicate.label_es == "al servicio de"]
    assert c.object_entity_id is None and c.object_value.original_text == "hijo de Tomás Ruiz"


def test_predicado_que_es_el_atributo_de_una_copula_queda_candidato():
    from s9k_contrato.conocimiento import ClaimStatus
    texto = "Irene Valdés fue Gran Maestre al mando de la Compañía Blanca."
    arbol = {"fue": ("Gran", "cop"), "Maestre": ("Gran", "flat"), "al": ("mando", "case"), "mando": ("Gran", "nmod"),
             ("de", 0): ("Compañía", "case"), ("la", 0): ("Compañía", "det"), "Compañía": ("mando", "nmod"),
             "Blanca": ("Compañía", "flat"), "Irene": ("Gran", "nsubj"), "Valdés": ("Irene", "flat")}
    r = [("afirmacion", "Gran Maestre", {"s": "Irene Valdés", "p": "Gran Maestre", "o": "Compañía Blanca", **F}),
         ("afirmacion", "al mando de", {"s": "Irene Valdés", "p": "al mando de", "o": "Compañía Blanca", **F})]
    lote = _lote(texto, [], [("Irene Valdés", "PER"), ("Compañía Blanca", "ORG")], r, arbol)
    por = {c.predicate.label_es: c for c in lote.claims}
    assert por["Gran Maestre"].decision.status == ClaimStatus.candidato
    assert por["Gran Maestre"].decision.reason_code == "predicado_atributo_copulativo"
    assert es_publicable(por["al mando de"].decision)                    # el complemento sí es una relación


def test_memoria_de_verificacion_distingue_el_contexto():
    # Misma frase y misma proposición en dos fragmentos, con antecedentes distintos: se verifican las dos.
    a, b = "Irene Valdés nació en Lugarna. Luego mandó la Compañía Blanca. ", "Irene Valdés huyó de Lugarna. Luego mandó la Compañía Blanca."
    chs = [fragmento(a, seq=0), fragmento(b, seq=1, inicio=len(a))]
    doc = documento_stanza(a + b, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Compañía Blanca", "ORG"),
                                             ("Irene Valdés", "PER", 1), ("Lugarna", "LOC", 1),
                                             ("Compañía Blanca", "ORG", 1)],
                           cadenas=[["Irene Valdés", "mandó"], [("Irene Valdés", 1), ("mandó", 1)]],
                           verbos={"nació", "mandó", "huyó"}, upos=UPOS)
    ver = VerificadorFalso()
    lote = ejecutar(chs, GeneradorFalso(E, MANDO), ver, documentos={chs[0].chunk_id: doc})
    assert lote.chunk_ids_processed == [c.chunk_id for c in chs]
    contextos = [tuple(json.loads(r.prompt)["citas"][c] for c in e["contexto"])
                 for r in ver.peticiones for e in json.loads(r.prompt)["elementos"] if "— mandó —" in e["proposicion"]]
    assert sorted(contextos) == [("Irene Valdés huyó de Lugarna.",), ("Irene Valdés nació en Lugarna.",)]


def test_el_antecedente_es_la_mencion_anterior_aunque_haya_una_posterior_mas_cerca():
    texto = "Irene Valdés nació en la vieja ciudad de Lugarna. Luego mandó la Compañía Blanca. Irene Valdés murió."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Compañía Blanca", "ORG"),
                                             ("Irene Valdés", "PER", 1)],
                           cadenas=[["Irene Valdés", "mandó", ("Irene Valdés", 1)]], verbos={"nació", "mandó", "murió"},
                           upos=UPOS)
    ver = VerificadorFalso()
    lote = ejecutar([ch], GeneradorFalso(E, MANDO), ver, documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    carga, e = _peticion_de(ver, "mandó")
    assert [carga["citas"][c] for c in e["contexto"]] == ["Irene Valdés nació en la vieja ciudad de Lugarna."]


# ---- objeto por correferencia y sujeto omitido del propio verbo («fue expulsado de la orden»)
E2 = entidades(("Irene Valdés", "persona"), ("Orden Gris", "organización"), ("Lugarna", "lugar"))
DEJO = [("afirmacion", "dejó la orden", {"s": "Irene Valdés", "p": "dejó", "v": "orden", **F})]
ARBOL_DEJO = {"la": ("orden", "det"), "orden": ("dejó", "obj")}


def _dejo(texto, cadenas, ents):
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=ents, cadenas=cadenas, verbos={"entró", "dejó", "fundó"}, upos=UPOS,
                           arbol=ARBOL_DEJO)
    ver = VerificadorFalso()
    lote = ejecutar([ch], GeneradorFalso(E2, DEJO), ver, documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [c] = [c for c in lote.claims if c.predicate.label_es == "dejó"]
    return lote, c, ver


def test_objeto_dado_como_valor_se_resuelve_por_la_cadena_con_su_contexto():
    texto = "Irene Valdés entró en Orden Gris. Años después dejó la orden."
    lote, c, ver = _dejo(texto, [["Irene Valdés", "dejó"], ["Orden Gris", "la orden"]],
                         [("Irene Valdés", "PER"), ("Orden Gris", "ORG")])
    orden = next(x for x in lote.entities if x.preferred_label == "Orden Gris")
    assert c.object_entity_id == orden.entity_id and c.object_value is None and es_publicable(c.decision)
    carga, e = _peticion_de(ver, "dejó")
    assert "Irene Valdés entró en Orden Gris." in [carga["citas"][x] for x in e["contexto"]]


def test_objeto_por_cadena_con_dos_nombres_o_cadena_descartada_queda_pendiente():
    texto = "Irene Valdés entró en Orden Gris y en Orden Roja. Años después dejó la orden."
    _, c, _ = _dejo(texto, [["Irene Valdés", "dejó"], ["Orden Gris", "Orden Roja", "la orden"]],
                    [("Irene Valdés", "PER"), ("Orden Gris", "ORG"), ("Orden Roja", "ORG")])
    assert c.object_entity_id is None and c.decision.reason_code == "objeto_correferencia_ambigua"
    assert not es_publicable(c.decision)
    # Un solo nombre, pero la cadena se descarta (tipos NER distintos): vuelve al valor, pendiente.
    texto = "Irene Valdés entró en Orden Gris. Orden Gris fundó Lugarna. Años después dejó la orden."
    _, c, _ = _dejo(texto, [["Irene Valdés", "dejó"], ["Orden Gris", ("Orden Gris", 1), "la orden"]],
                    [("Irene Valdés", "PER"), ("Orden Gris", "ORG"), ("Orden Gris", "LOC", 1), ("Lugarna", "LOC")])
    assert c.object_entity_id is None and c.object_value.original_text == "orden"
    assert c.decision.reason_code == "objeto_correferencia_no_resuelta" and not es_publicable(c.decision)


def test_sujeto_omitido_del_propio_verbo_y_no_del_clitico_de_otro_verbo():
    texto = "Irene Valdés nació en Lugarna. Los jueces le acusaron de robo y fue expulsada de la Compañía Blanca."
    arbol = {"Los": ("jueces", "det"), "jueces": ("acusaron", "nsubj"), "le": ("acusaron", "obl:arg")}
    r = [("afirmacion", "fue expulsada de", {"s": "Irene Valdés", "p": "expulsada de", "o": "Compañía Blanca", **F})]
    ents = [("Irene Valdés", "PER"), ("Lugarna", "LOC"), ("Compañía Blanca", "ORG")]

    def expulsada(cadenas):
        ch = fragmento(texto)
        doc = documento_stanza(texto, entidades=ents, cadenas=cadenas, pronombres={"le"},
                               verbos={"nació", "acusaron", "fue"}, upos=UPOS, arbol=arbol)
        lote = ejecutar([ch], GeneradorFalso(E, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
        sin_violaciones(lote, ch)
        return next(c for c in lote.claims if c.predicate.label_es == "expulsada de")
    # Solo el «le» de «los jueces le acusaron»: no sostiene el sujeto de «fue expulsada». Pendiente.
    c = expulsada([["Irene Valdés", "le"]])
    assert c.decision.reason_code == "referente_por_complemento_de_otro_verbo" and not es_publicable(c.decision)
    # Con el sujeto omitido de «fue» en la cadena, se usa ese y se publica.
    c = expulsada([["Irene Valdés", "le", "fue"]])
    assert es_publicable(c.decision)


def test_atributo_de_copula_en_la_cadena_del_sujeto_no_es_objeto():
    # «fue la jefa»: la descripción es la clasificación del sujeto (misma cadena), no otra entidad.
    texto = "Irene Valdés fue la jefa."
    arbol = {"fue": ("jefa", "cop"), "la": ("jefa", "det"), "Irene": ("jefa", "nsubj"), "Valdés": ("Irene", "flat")}
    r = [("afirmacion", "fue la jefa", {"s": "Irene Valdés", "p": "fue", "v": "jefa", **F})]
    lote = _lote(texto, [["Irene Valdés", "la jefa"]], [("Irene Valdés", "PER")], r, arbol)
    [c] = [c for c in lote.claims if c.object_value is not None or c.object_entity_id is not None]
    assert c.object_entity_id is None and c.object_value.original_text == "jefa"


def test_clitico_de_un_verbo_cuyo_sujeto_es_de_la_cadena_sostiene_el_sujeto():
    # «Valdés se presentó … y fue expulsada»: el «se» es de un verbo con sujeto de la misma cadena.
    texto = "Irene Valdés nació en Lugarna. Valdés se presentó ante los jueces y fue expulsada de la Compañía Blanca."
    arbol = {("Valdés", 1): ("presentó", "nsubj"), "se": ("presentó", "obj")}
    r = [("afirmacion", "fue expulsada de", {"s": "Irene Valdés", "p": "expulsada de", "o": "Compañía Blanca", **F})]
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Valdés", "PER", 1), ("Lugarna", "LOC"),
                                             ("Compañía Blanca", "ORG")],
                           cadenas=[["Irene Valdés", ("Valdés", 1), "se"]], pronombres={"se"},
                           verbos={"nació", "presentó", "fue"}, upos=UPOS, arbol=arbol)
    lote = ejecutar([ch], GeneradorFalso(E, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    c = next(c for c in lote.claims if c.predicate.label_es == "expulsada de")
    assert c.decision.reason_code != "referente_por_complemento_de_otro_verbo"
    assert c.subject_id is not None
