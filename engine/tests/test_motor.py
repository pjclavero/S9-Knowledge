"""T02 y T03 del motor (especificación §12, filas del Equipo A en CI).

Invariantes con Stanza sin modelo (Document construido con su API pública),
LangExtract real con un proveedor simulado y búsqueda en memoria. Un mock no
es una puntuación: estas pruebas no miden calidad semántica.
"""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import Etiqueta, PrivacyClass
from s9k_contrato.conocimiento import (AttributionKind, BatchOutcome, ClaimStatus, Evidence, Modality,
                                       Polarity, ResolutionState, es_publicable)
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityCandidate
from s9k_contrato.proveedores import FinishReason
from s9k_contrato.validacion import validar_lote

from fabricas import (VAULT, BusquedaFalsa, GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar,
                      fragmento, respuesta_le, resultado)
from s9k_engine.anchoring import AsignadorApariciones, EstadoAnclaje

NAR = {"polaridad": "afirmativa", "modalidad": "hecho", "atribucion": "narrador"}


def afirm(cita, sujeto, pred, objeto=None, **kw):
    a = {"sujeto": sujeto, "predicado_es": pred, "predicado_original": pred, **NAR, **kw}
    if objeto:
        a["objeto"] = objeto
    return ("afirmacion", cita, a)


def sin_violaciones(lote, *chunks):
    v = validar_lote(lote, {c.chunk_id: c for c in chunks})
    assert v == [], [f"{x.code}@{x.path}: {x.message_es}" for x in v]


def entidad_de(lote, texto):
    ids = {m.entity_id for m in lote.mentions if m.text == texto}
    assert len(ids) == 1, (texto, ids)
    return ids.pop()


# ------------------------------------------------------------------ T02
TEXTO = ("La capitana Irene Valdés llegó a Montefrío en el año 802 de la Era del Cobre. "
         "Allí vivía otra Irene, hermana del herrero Tomás Ruiz. Ella no conocía a la capitana.")


def caso_base():
    ch = fragmento(TEXTO, inicio=100)
    doc = documento_stanza(TEXTO, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC"), ("Irene", "PER", 1),
                                             ("Tomás Ruiz", "PER"), ("802", "DATE")],
                           cadenas=[[("Irene", 1), "Ella"], ["Tomás Ruiz", "del herrero"],
                                    ["Irene Valdés", ("capitana", 1)]],    # «la capitana» del final: sin cadena no se publicaría
                           pronombres={"Ella"}, mwt={"del": ("de", "el")},
                           feats={"no": "Polarity=Neg"})   # como Stanza real: la negación del «-» del modelo
    e = [("entidad", "Irene Valdés", {"tipo_es": "persona"}), ("entidad", "Montefrío", {"tipo_es": "ciudad"}),
         ("entidad", "Era del Cobre", {"tipo_es": "era"})]
    r = [afirm("La capitana Irene Valdés llegó a Montefrío", "Irene Valdés", "llegó a", "Montefrío"),
         afirm("La capitana Irene Valdés llegó a Montefrío", "Irene Valdés", "llegó a", "Montefrío"),
         ("afirmacion", "La capitana Irene Valdés", {"sujeto": "Irene Valdés", "predicado_es": "tiene el rango de",
                                                    "predicado_original": "capitana", "valor": "capitana",
                                                    "tipo_valor": "texto", **NAR}),
         afirm("Ella no conocía a la capitana", "Ella", "conocía", "Irene Valdés", polaridad="negativa")]
    return ch, doc, GeneradorFalso(e, r)


def test_t02_offsets_menciones_aisladas_y_solapes_e_r():
    ch, doc, gen = caso_base()
    lote = ejecutar([ch], gen, VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert lote.outcome == BatchOutcome.completo and lote.chunk_ids_processed == [ch.chunk_id]
    # T02-a: offsets en coordenadas del documento y texto original recuperable (acentos y token multipalabra).
    for m in lote.mentions:
        assert ch.text[m.char_start - 100:m.char_end - 100] == m.text
    assert any(m.text == "del herrero" for m in lote.mentions)        # intervalo real del token «del», sin fabricar
    assert not any(m.text == "802" for m in lote.mentions)            # NER numérica no es entidad
    # T02-b: entidad sin relaciones conservada y publicable.
    era = [e for e in lote.entities if e.preferred_label == "Era del Cobre"]
    assert len(era) == 1 and es_publicable(era[0].decision)
    # T02-c: la mención de E y las afirmaciones de R sobre el mismo texto coexisten; el duplicado semántico se une.
    irene = entidad_de(lote, "Irene Valdés")
    sobre_irene = [c for c in lote.claims if c.subject_id == irene]
    assert {c.predicate.code for c in sobre_irene} == {"llego_a", "tiene_el_rango_de"}
    assert lote.metrics.discarded_by_reason.get("duplicado_semantico") == 1
    # T03-c: el pronombre de la cadena se vincula sin inventar mención; la negación se conserva.
    ella = next(m for m in lote.mentions if m.text == "Ella")
    assert ella.resolution == ResolutionState.resuelta and ella.kind.value == "pronombre"
    no_conocia = next(c for c in lote.claims if c.predicate.code == "conocia")
    assert no_conocia.subject_id == ella.entity_id != irene and no_conocia.polarity == Polarity.negativa
    assert no_conocia.object_entity_id == irene
    # Ronda 6e: «otra Irene» es parte del nombre de «Irene Valdés»: entidad propia (no se fusiona), no publicable.
    otra = next(e for e in lote.entities if e.entity_id == ella.entity_id)
    assert otra.decision.reason_code == "posible_duplicado" and not es_publicable(otra.decision)
    assert es_publicable(next(e for e in lote.entities if e.entity_id == irene).decision)


def test_t02_d_cita_repetida_e_inexistente():
    # Incidencia #664: la pista del alineador apunta a una aparición ya usada.
    asig = AsignadorApariciones("Ana vio a Ana y luego a Ana.")
    assert asig.anclar("Ana", 0).inicio == 0
    assert asig.anclar("Ana", 10).inicio == 10
    tercera = asig.anclar("Ana", 0)                                   # pista equivocada: la 1.ª ya está usada
    assert (tercera.inicio, tercera.estado) == (24, EstadoAnclaje.por_orden)
    assert AsignadorApariciones("Ana vio a Ana.").anclar("Ana").estado == EstadoAnclaje.ambiguo
    assert AsignadorApariciones("Ana vio a Ana.").anclar("Anna").estado == EstadoAnclaje.ausente
    # En el motor: una cita inventada o parafraseada no produce afirmación ni offsets.
    ch = fragmento("Irene Valdés llegó a Montefrío.")
    gen = GeneradorFalso([("entidad", "Irene Valdés", {"tipo_es": "persona"})],
                         [afirm("Irene Valdés fundó Montefrío", "Irene Valdés", "fundó", "Montefrío")])
    lote = ejecutar([ch], gen, VerificadorFalso())
    sin_violaciones(lote, ch)
    assert lote.claims == [] and lote.metrics.discarded_by_reason.get("anclaje_ausente") == 1


def _falla_en(texto_malo, respuesta):
    def gen(req):
        if texto_malo in req.prompt:
            return respuesta() if callable(respuesta) else respuesta
        return resultado(respuesta_le([]))
    return gen


def _excepcion():
    raise TimeoutError("sin respuesta")


@pytest.mark.parametrize("respuesta,codigo", [
    (resultado('```json\n{"extractions": [', FinishReason.length), "respuesta_truncada"),
    # cortada justo en un límite de elemento: JSON válido, pero incompleto
    (resultado(respuesta_le([("entidad", "Irene", {"tipo_es": "persona"})]), FinishReason.length), "respuesta_truncada"),
    (resultado('```json\n{"extractions": [ {"entidad": }\n```'), "json_invalido"),
    (resultado(""), "salida_vacia"),
    (resultado("x", FinishReason.error), "error_proveedor"),
    (_excepcion, "error_proveedor"),
])
def test_t02_e_respuesta_rota_no_es_completo(respuesta, codigo):
    malo, bueno = fragmento("Primer fragmento con Irene.", seq=0), fragmento("Segundo fragmento.", seq=1, inicio=28)
    g = _falla_en("Primer fragmento", respuesta)
    lote = ejecutar([malo, bueno], GeneradorFalso(g, g), VerificadorFalso())
    sin_violaciones(lote, malo, bueno)
    assert lote.chunk_ids_failed == [malo.chunk_id] and lote.chunk_ids_processed == [bueno.chunk_id]
    assert lote.outcome == BatchOutcome.parcial
    assert any(i.code == codigo and i.chunk_id == malo.chunk_id for i in lote.issues)
    assert not any(m.chunk_id == malo.chunk_id for m in lote.mentions)


def test_t02_f_sin_verificador_o_cita_de_solo_nombres_no_se_publica():
    texto = "Irene Valdés y Tomás Ruiz. Irene Valdés llegó a Montefrío."
    ch = fragmento(texto)
    e = [("entidad", n, {"tipo_es": "persona"}) for n in ("Irene Valdés", "Tomás Ruiz")]
    r = [afirm("Irene Valdés y Tomás Ruiz", "Irene Valdés", "es aliada de", "Tomás Ruiz"),
         afirm("Irene Valdés llegó a Montefrío", "Irene Valdés", "llegó a", "Montefrío")]
    sin = ejecutar([ch], GeneradorFalso(e, r))
    sin_violaciones(sin, ch)
    assert sin.claims and not any(es_publicable(c.decision) for c in sin.claims + sin.entities)
    assert sin.outcome == BatchOutcome.completo_sin_hechos
    assert any(i.code == "verificador_no_disponible" for i in sin.issues)
    # Con verificador que dice «sustenta» a todo, la cita de solo nombres sigue bloqueada.
    con = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso())
    sin_violaciones(con, ch)
    aliada = next(c for c in con.claims if c.predicate.code == "es_aliada_de")
    llego = next(c for c in con.claims if c.predicate.code == "llego_a")
    assert aliada.decision.reason_code == "evidencia_solo_nombres" and not es_publicable(aliada.decision)
    assert llego.decision.support.verdict.value == "sustenta"
    # Ronda 5: un elemento sin respuesta individual se vuelve a pedir una vez; si sigue sin
    # respuesta es trabajo no ejecutado: el fragmento queda pendiente, nada publicado (no un
    # «completo sin hechos» silencioso).
    omite = VerificadorFalso(lambda el: None if "llegó a" in el["proposicion"] else "sustenta")
    falta = ejecutar([ch], GeneradorFalso(e, r), omite)
    sin_violaciones(falta, ch)
    assert falta.chunk_ids_pending == [ch.chunk_id] and falta.outcome != BatchOutcome.completo_sin_hechos
    assert not any(es_publicable(x.decision) for x in falta.claims + falta.entities)
    pedidas = [json.loads(p.prompt) for p in omite.peticiones if "identidad" not in (p.system or "")]
    assert [len(c["elementos"]) for c in pedidas][-1] == 1          # reintento: solo el ausente


def test_t02_g_solo_proveedor_del_contrato_y_privacidad(monkeypatch):
    import langextract.factory as fabrica

    def prohibido(*a, **k):
        raise AssertionError("LangExtract intentó crear su modelo por defecto")
    monkeypatch.setattr(fabrica, "create_model", prohibido)
    ch = fragmento("Irene Valdés llegó a Montefrío.", privacidad=PrivacyClass.reservado)
    gen, ver = GeneradorFalso([("entidad", "Irene Valdés", {"tipo_es": "persona"})], []), VerificadorFalso()
    lote = ejecutar([ch], gen, ver)
    sin_violaciones(lote, ch)
    assert len(gen.peticiones) == 1                                   # una sola llamada de extracción (ER)
    assert {p.privacy for p in gen.peticiones + ver.peticiones} == {PrivacyClass.reservado}


def test_plazo_agotado_deja_pendientes_sin_llamar():
    chs = [fragmento("Uno.", seq=0), fragmento("Dos.", seq=1, inicio=4)]
    gen = GeneradorFalso()
    lote = ejecutar(chs, gen, plazo=0)
    sin_violaciones(lote, *chs)
    assert lote.outcome == BatchOutcome.parcial and len(lote.chunk_ids_pending) == 2 and gen.peticiones == []


# ------------------------------------------------------------------ T03
def _publicada(nombre, frase, bloqueadas=()):
    eid = derive_id("ent", VAULT, "publicada", nombre, frase)
    cid, did = derive_id("chk", VAULT, "otro", frase), derive_id("doc", VAULT, "otro")
    ev = Evidence(evidence_id=derive_id("evd", VAULT, frase), document_id=did, source_hash="sha256:" + "1" * 64,
                  chunk_id=cid, quote=frase, char_start=0, char_end=len(frase), anchor_verified=True)
    return EntityCandidate(entity_id=eid, preferred_label=nombre, entity_type=Etiqueta(code="persona", label_es="persona"),
                           evidences=[ev], blocked_merge_ids=list(bloqueadas), retrieved_by=["nombre_exacto"],
                           similarity=0.99, nivel_visibilidad="general")


def test_t03_a_homonimos_no_se_fusionan_por_nombre_ni_por_score():
    texto = "Irene llegó al puerto. Irene compró pan en el mercado."
    ch = fragmento(texto)
    pub = _publicada("Irene", "Irene gobernó la isla.")
    e = [("entidad", "Irene", {"tipo_es": "persona"}), ("entidad", "Irene", {"tipo_es": "persona"})]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(identidad=lambda el: "insuficiente"),
                    BusquedaFalsa([pub]))
    sin_violaciones(lote, ch)
    irenes = [m for m in lote.mentions if m.text == "Irene"]
    assert len(irenes) == 2 and irenes[0].entity_id != irenes[1].entity_id
    assert all(pub.entity_id in m.candidate_entity_ids for m in irenes)
    assert lote.identity_operations == []
    assert not any(es_publicable(e.decision) for e in lote.entities if e.preferred_label == "Irene")


def test_t03_b_alias_documentado_se_vincula_con_su_cita():
    texto = "Irene Valdés, a quien llaman la Capitana Roja, llegó a Montefrío."
    ch = fragmento(texto)
    e = [("entidad", "Irene Valdés", {"tipo_es": "persona"}),
         ("alias", "Irene Valdés, a quien llaman la Capitana Roja",
          {"nombre": "Irene Valdés", "alias": "la Capitana Roja", "tipo_alias": "apodo"})]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso())
    sin_violaciones(lote, ch)
    ent = next(x for x in lote.entities if x.preferred_label == "Irene Valdés")
    assert [a.text for a in ent.aliases] == ["la Capitana Roja"] and es_publicable(ent.decision)
    ev = next(x for x in lote.evidences if x.evidence_id == ent.aliases[0].evidence_ids[0])
    assert ev.quote == "Irene Valdés, a quien llaman la Capitana Roja" and ev.anchor_verified
    assert entidad_de(lote, "la Capitana Roja") == ent.entity_id


def test_t03_e_bloqueo_humano_y_sin_transitividad():
    ch = fragmento("Irene firmó el acta.")
    y = _publicada("Irene", "Irene firmó el tratado.")
    x = _publicada("Irene", "Irene firmó la paz.", bloqueadas=[y.entity_id])
    lote = ejecutar([ch], GeneradorFalso([("entidad", "Irene", {"tipo_es": "persona"})], []),
                    VerificadorFalso(identidad=lambda el: "misma"), BusquedaFalsa([x, y]))
    sin_violaciones(lote, ch)
    m = next(m for m in lote.mentions if m.text == "Irene")
    assert m.resolution == ResolutionState.ambigua and set(m.candidate_entity_ids) == {x.entity_id, y.entity_id}
    assert lote.identity_operations == [] and not [e for e in lote.entities if e.preferred_label == "Irene"]
    # A~B y B~C confirmados, pero A y C distintas: no se une nada por transitividad.
    texto = "Lía es herrera. Lía forja espadas. Lía es panadera."
    ch2 = fragmento(texto)

    def ident(el):
        ambos = " ".join(el["citas"] + el.get("citas_candidata", []))     # par o grupo con el mismo nombre
        return "distinta" if "herrera" in ambos and "panadera" in ambos else "misma"
    e = [("entidad", "Lía", {"tipo_es": "persona"})] * 3
    lote2 = ejecutar([ch2], GeneradorFalso(e, []), VerificadorFalso(identidad=ident))
    sin_violaciones(lote2, ch2)
    lias = [m for m in lote2.mentions if m.text == "Lía"]
    assert len({m.entity_id for m in lias}) == 3
    assert not any(es_publicable(e.decision) for e in lote2.entities)


def test_t03_f_acusacion_atribuida_no_pasa_a_hecho():
    # Ronda 6c: objeto con nombre propio; «un caballo» (sustantivo común) no es entidad con Stanza real.
    texto = "Tomás Ruiz aseguró que Irene Valdés robó la Corona Blanca. Irene Valdés lo negó."
    ch = fragmento(texto)
    e = [("entidad", "Tomás Ruiz", {"tipo_es": "persona"}), ("entidad", "Irene Valdés", {"tipo_es": "persona"})]
    cita = "Tomás Ruiz aseguró que Irene Valdés robó la Corona Blanca"
    base = {"sujeto": "Irene Valdés", "predicado_es": "robó", "predicado_original": "robó", "objeto": "la Corona Blanca",
            "polaridad": "afirmativa"}
    r = [("afirmacion", cita, {**base, "modalidad": "hecho", "atribucion": "personaje", "hablante": "Tomás Ruiz",
                               "verbo_atribucion": "aseguró"}),
         ("afirmacion", cita, {**base, "predicado_es": "hurtó", "modalidad": "acusacion", "atribucion": "personaje"}),
         ("afirmacion", cita, {**base, "predicado_es": "sustrajo", "modalidad": "hecho"})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso())
    sin_violaciones(lote, ch)
    assert len(lote.claims) == 1
    c = lote.claims[0]
    assert c.attribution.kind == AttributionKind.personaje and c.attribution.verb_es == "aseguró"
    assert c.attribution.speaker_entity_id == entidad_de(lote, "Tomás Ruiz")
    d = lote.metrics.discarded_by_reason
    assert d.get("modalidad_no_contractual") == 1 and d.get("atribucion_omitida_o_invalida") == 1


def test_t03_g_fecha_ficticia_sin_inventar():
    texto = "En el tercer invierno de la Era del Cobre, Irene Valdés fundó Montefrío. Irene Valdés gobernó Montefrío."
    ch = fragmento(texto)
    e = [("entidad", "Irene Valdés", {"tipo_es": "persona"}), ("entidad", "Montefrío", {"tipo_es": "ciudad"})]
    tiempo = {"tiempo_texto": "En el tercer invierno de la Era del Cobre", "tiempo_precision": "exacta",
              "tiempo_calendario": "Era del Cobre", "tiempo_inicio": "3"}
    r = [afirm("En el tercer invierno de la Era del Cobre, Irene Valdés fundó Montefrío", "Irene Valdés", "fundó",
               "Montefrío", **tiempo),
         afirm("Irene Valdés gobernó Montefrío", "Irene Valdés", "gobernó", "Montefrío")]
    # Las dos apariciones de «Irene Valdés» sin cadena se unen solo porque el verificador confirma la identidad.
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(identidad=lambda el: "misma"))
    sin_violaciones(lote, ch)
    fundo = next(c for c in lote.claims if c.predicate.code == "fundo")
    t = fundo.valid_time
    assert t.start is None and t.precision.value == "desconocida" and t.calendar == "Era del Cobre"
    assert t.original_text == tiempo["tiempo_texto"]
    assert fundo.decision.reason_code == "fecha_no_sustentada" and not es_publicable(fundo.decision)
    gobierna = next(c for c in lote.claims if c.predicate.code == "goberno")
    assert gobierna.valid_time is None and es_publicable(gobierna.decision)


def test_t03_h_fuente_en_frances_etiquetas_en_castellano():
    texto = "Irène Valdès habite à Montfroid."
    ch = fragmento(texto, idioma="fr")
    e = [("entidad", "Irène Valdès", {"tipo_es": "persona"}), ("entidad", "Montfroid", {"tipo_es": "village"})]
    r = [afirm("Irène Valdès habite à Montfroid", "Irène Valdès", "vive en", "Montfroid"),
         afirm("Irène Valdès habite à Montfroid", "Irène Valdès", "lives in", "Montfroid")]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso())
    sin_violaciones(lote, ch)
    assert [c.predicate.label_es for c in lote.claims] == ["vive en"]
    assert lote.metrics.discarded_by_reason.get("predicado_no_castellano_o_invalido") == 1
    assert lote.evidences and all(ev.quote in texto for ev in lote.evidences)


def test_t03_i_regla_condicional_y_evento_con_participantes():
    texto = ("Si una aprendiz lleva el sello, puede entrar en la forja. "
             "Irene Valdés y Tomás Ruiz celebraron la feria en Montefrío.")
    ch = fragmento(texto)
    e = [("entidad", n, {"tipo_es": t}) for n, t in (("Irene Valdés", "persona"), ("Tomás Ruiz", "persona"),
                                                     ("Montefrío", "ciudad"))]
    r = [("regla", "Si una aprendiz lleva el sello, puede entrar en la forja",
          {"sujeto": "aprendiz", "predicado_es": "puede entrar en", "predicado_original": "puede entrar",
           "condicion": "una aprendiz lleva el sello", "objeto": "la forja", "polaridad": "afirmativa",
           "modalidad": "condicional", "atribucion": "documento"}),
         ("evento", "Irene Valdés y Tomás Ruiz celebraron la feria en Montefrío",
          {"tipo_es": "celebración", "participantes": ["Irene Valdés|organizadora", "Tomás Ruiz|organizador"],
           "lugar": "Montefrío", **NAR})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso())
    sin_violaciones(lote, ch)
    regla = next(c for c in lote.claims if c.predicate.code == "puede_entrar_en")
    assert regla.modality == Modality.condicional
    ev_regla = next(x for x in lote.evidences if x.evidence_id == regla.evidence_ids[0])
    assert "una aprendiz lleva el sello" in ev_regla.quote
    [evento] = lote.events
    assert {p.entity_id for p in evento.participants} == {entidad_de(lote, "Irene Valdés"), entidad_de(lote, "Tomás Ruiz")}
    assert evento.place_entity_id == entidad_de(lote, "Montefrío") and len(evento.claim_ids) == 2
    assert es_publicable(evento.decision) and evento.time is None
    assert all(c.decision.status == ClaimStatus.sustentado for c in lote.claims if c.claim_id in evento.claim_ids)
