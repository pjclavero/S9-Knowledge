"""T03-c y gestión de recursos (B02.4, ronda 2): correferencia de Stanza aplicada
sin darla por buena, sujeto omitido sin citas inventadas, ventana lingüística,
reutilización de análisis, un Pipeline residente y no fusión por similitud.

Sin modelos (Document construido con la API pública de Stanza), salvo la última
prueba, que usa los recursos reales y solo se ejecuta con `S9K_STANZA_DIR`.
"""
from __future__ import annotations

import os

import pytest

from s9k_contrato.comun import Etiqueta
from s9k_contrato.conocimiento import Evidence, IdentityOp, ResolutionState, es_publicable
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityCandidate
from s9k_contrato.validacion import validar_lote

from fabricas import (VAULT, AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, contexto,
                      documento_stanza, ejecutar, fragmento, respuesta_le, resultado)
from s9k_engine import MotorIntegrado
from s9k_engine.stanza_adapter import AnalizadorStanza

NAR = {"polaridad": "afirmativa", "modalidad": "hecho", "atribucion": "narrador"}


def sin_violaciones(lote, *chunks):
    v = validar_lote(lote, {c.chunk_id: c for c in chunks})
    assert v == [], [f"{x.code}@{x.path}: {x.message_es}" for x in v]


def valor(cita, sujeto, pred, val):
    return ("afirmacion", cita, {"sujeto": sujeto, "predicado_es": pred, "predicado_original": pred,
                                 "valor": val, "tipo_valor": "texto", **NAR})


TEXTO = ("La capitana Irene Valdés llegó a Montefrío. Compró un mapa. Pagó con monedas. "
         "La hermana de Tomás Ruiz la saludó. Ella vivía en Montefrío.")


def test_t03_c_correferencia_aplicada_sujeto_omitido_y_sin_aceptacion_automatica():
    ch = fragmento(TEXTO)
    doc = documento_stanza(
        TEXTO, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC"), ("Tomás Ruiz", "PER"), ("Montefrío", "LOC", 1)],
        # Cadena 0: sintagma completo (como lo da Stanza), verbo con sujeto omitido y un clítico.
        # Cadena 1: «La hermana de Tomás Ruiz» ~ «Ella» (el núcleo es «hermana», no Tomás).
        cadenas=[["La capitana Irene Valdés", "Compró", "la"], [("La", 1), "Ella"]],
        pronombres={"la", "Ella"}, verbos={"llegó", "Compró", "Pagó", "saludó", "vivía"},
        arbol={"La": ("capitana", "det"), "capitana": ("llegó", "nsubj"), "Irene": ("capitana", "appos"),
               "Valdés": ("Irene", "flat"), ("La", 1): ("hermana", "det"), "hermana": ("saludó", "nsubj"),
               "de": ("Tomás", "case"), "Tomás": ("hermana", "nmod"), "Ruiz": ("Tomás", "flat"),
               "la": ("saludó", "obj"), "Ella": ("vivía", "nsubj")})
    # La cadena 1 empieza en «La hermana de Tomás Ruiz»: se fija su tramo completo.
    from stanza.models.coref.coref_chain import CorefMention
    s = doc.sentences[3]
    doc.coref[1].mentions[0] = CorefMention(3, 0, 5)
    assert " ".join(w.text for w in s.words[0:5]) == "La hermana de Tomás Ruiz"

    e = [("entidad", "Irene Valdés", {"tipo_es": "persona"}), ("entidad", "Montefrío", {"tipo_es": "ciudad"}),
         ("entidad", "Tomás Ruiz", {"tipo_es": "persona"})]
    r = [valor("Compró un mapa", "Irene Valdés", "compró", "un mapa"),
         valor("Pagó con monedas", "Irene Valdés", "pagó con", "monedas")]
    gen = GeneradorFalso(e, r)
    lote = ejecutar([ch], gen, VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    irene = {m.entity_id for m in lote.mentions if m.text == "Irene Valdés"}.pop()

    # El verbo de la cadena no es una mención: ninguna cita inventada ni mención en «Compró».
    assert not any(m.text in ("Compró", "Pagó", "_") for m in lote.mentions)
    # Sujeto omitido sostenido por la cadena: la cita es el texto real y el antecedente va como evidencia.
    compro = next(c for c in lote.claims if c.predicate.code == "compro")
    assert compro.subject_id == irene and es_publicable(compro.decision)
    citas = {x.evidence_id: x.quote for x in lote.evidences}
    assert [citas[x] for x in compro.evidence_ids] == ["Compró un mapa.", "La capitana Irene Valdés llegó a Montefrío."]
    # Sin cadena que lo sostenga, el sujeto omitido no se publica.
    pago = next(c for c in lote.claims if c.predicate.code == "pago_con")
    assert pago.decision.reason_code == "extremo_omitido_sin_estructura" and not es_publicable(pago.decision)
    # «La hermana de Tomás Ruiz» ~ «Ella» no arrastra a Tomás Ruiz (su núcleo es «hermana»).
    ella = next(m for m in lote.mentions if m.text == "Ella")
    assert ella.entity_id is None and ella.candidate_entity_ids == []
    # El clítico «la» de la cadena de Irene no se da por resuelto sin una afirmación verificada que pase por él.
    la = next(m for m in lote.mentions if m.text == "la")
    assert la.resolution == ResolutionState.no_resuelta and la.candidate_entity_ids == [irene]
    # Pistas de Stanza para LangExtract: cadenas y verbo con sujeto omitido, sin posiciones.
    prompt_e = gen.peticiones[0].prompt
    assert "Cadenas de correferencia" in prompt_e and "sujeto omitido de: «Compró»" in prompt_e


def test_ventana_contigua_correferencia_entre_fragmentos_y_reutilizacion():
    t0, t1 = "Irene Valdés llegó a Montefrío. ", "Ella compró un mapa."
    c0, c1 = fragmento(t0, seq=0, inicio=50), fragmento(t1, seq=1, inicio=50 + len(t0))
    doc = documento_stanza(t0 + t1, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC")],
                           cadenas=[["Irene Valdés", "Ella"]], pronombres={"Ella"})
    analizador = AnalizadorFalso({c0.chunk_id: doc})
    motor = MotorIntegrado(analizador=analizador)

    def gen():
        r = [valor("Ella compró un mapa", "Ella", "compró", "un mapa")]
        return GeneradorFalso([("entidad", "Irene Valdés", {"tipo_es": "persona"})],
                              lambda req: resultado(respuesta_le(r if t1 in req.prompt else [])))
    lote = ejecutar([c0, c1], gen(), VerificadorFalso(), motor=motor)
    sin_violaciones(lote, c0, c1)
    assert analizador.llamadas == 1                                   # una llamada para la ventana
    ella = next(m for m in lote.mentions if m.text == "Ella")
    assert ella.chunk_id == c1.chunk_id and (ella.char_start, ella.char_end) == (50 + len(t0), 50 + len(t0) + 4)
    irene = next(m for m in lote.mentions if m.text == "Irene Valdés")
    assert ella.resolution == ResolutionState.resuelta and ella.entity_id == irene.entity_id
    compro = next(c for c in lote.claims if c.predicate.code == "compro")
    citas = {x.evidence_id: x for x in lote.evidences}
    assert compro.subject_id == irene.entity_id and es_publicable(compro.decision)
    assert citas[compro.evidence_ids[1]].chunk_id == c0.chunk_id      # el antecedente, en su fragmento
    # Reanudación mínima: el mismo motor no repite Stanza al reprocesar los fragmentos.
    otra = ejecutar([c1, c0], gen(), VerificadorFalso(), motor=motor)
    sin_violaciones(otra, c0, c1)
    assert analizador.llamadas == 1 and motor.diagnostico["reutilizados"] == 2


def test_t03_d_similitud_semantica_no_fusiona():
    # Ronda 5: dos nombres completos sin ninguna palabra común no se llevan a verificar
    # (test_ronda5); aquí comparten «Marta», así que la candidata semántica sí se verifica.
    ch = fragmento("Marta Brandán dirige el faro de Punta Gris.")
    frase = "La farera Marta Oliva dirige el faro de Punta Gris."
    pub = EntityCandidate(
        entity_id=derive_id("ent", VAULT, "publicada", "Marta Oliva"), preferred_label="Marta Oliva",
        entity_type=Etiqueta(code="persona", label_es="persona"), retrieved_by=["semantica"], similarity=0.97, nivel_visibilidad="general",
        evidences=[Evidence(evidence_id=derive_id("evd", VAULT, frase), document_id=derive_id("doc", VAULT, "otro"),
                            source_hash="sha256:" + "2" * 64, chunk_id=derive_id("chk", VAULT, "otro"),
                            quote=frase, char_start=0, char_end=len(frase), anchor_verified=True)])

    class Semantica(BusquedaFalsa):
        def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
            return [pub]

    e = [("entidad", "Marta Brandán", {"tipo_es": "persona"})]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(identidad=lambda el: "insuficiente"), Semantica())
    sin_violaciones(lote, ch)
    marta_b = next(m for m in lote.mentions if m.text == "Marta Brandán")
    assert marta_b.entity_id != pub.entity_id and lote.identity_operations == []
    nueva = next(x for x in lote.entities if x.entity_id == marta_b.entity_id)
    assert es_publicable(nueva.decision)                              # la similitud no bloquea ni fusiona
    # La similitud solo ordena (sin umbral absoluto): de las candidatas solo semánticas
    # se verifican las mejores por orden relativo; las demás no llegan al verificador.
    otras = [pub.model_copy(update={"entity_id": derive_id("ent", VAULT, "otra", str(i)), "similarity": 0.86 + i / 100})
             for i in range(4)]

    class Muchas(BusquedaFalsa):
        def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
            return [*otras, pub]
    ver = VerificadorFalso(identidad=lambda el: "insuficiente")
    acotado = ejecutar([ch], GeneradorFalso(e, []), ver, Muchas())
    sin_violaciones(acotado, ch)
    pares = [x for p in ver.peticiones if "identidad" in (p.system or "") for x in __import__("json").loads(p.prompt)["elementos"]]
    assert len(pares) == 3 and acotado.metrics.discarded_by_reason["candidata_semantica_fuera_de_ranking"] == 2
    # Ronda 6: un «misma» sobre una candidata solo semántica sin nombre compatible («Marta Brandán»
    # / «Marta Oliva») no une (en la comprobación real Qwen confirmó «Alemán» = «Roger de Flor»).
    misma = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(identidad=lambda el: "misma"), Semantica())
    sin_violaciones(misma, ch)
    assert misma.identity_operations == []
    assert misma.metrics.discarded_by_reason["identidad_semantica_sin_nombre_comun"] == 1
    # Con nombre compatible (sus palabras contenidas en las de la candidata), el «misma» vincula.
    completa = pub.model_copy(update={"preferred_label": "Marta Brandán de Oliva"})

    class Compatible(BusquedaFalsa):
        def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
            return [completa]
    une = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(identidad=lambda el: "misma"), Compatible())
    sin_violaciones(une, ch)
    assert [o.op for o in une.identity_operations] == [IdentityOp.vincular_mencion]


class _AnalizadorContado(AnalizadorStanza):
    """AnalizadorStanza real con la carga del Pipeline sustituida (sin modelos)."""

    def __init__(self, falla_coref=False):
        super().__init__("no-se-usa")
        self.falla_coref = falla_coref

    def _crear(self, base, coref):
        if coref and self.falla_coref:
            raise OSError("modelo base ausente")
        return lambda texto: documento_stanza(texto)


def test_un_pipeline_residente_y_carga_agrupada_por_idioma():
    an = _AnalizadorContado()
    for idioma in ("es", "fr", "es"):
        an.analizar(fragmento("Texto breve.", idioma=idioma))
        assert len(an.residentes()) == 1
    assert an.cargas == {"es": 2, "fr": 1} and an.liberaciones == {"es": 1, "fr": 1}
    # El motor ordena por idioma: con documentos es, fr, es, cada Pipeline se carga una vez.
    an2 = _AnalizadorContado(falla_coref=True)
    chs = [fragmento("Uno.", seq=0, idioma="es", vault=VAULT), fragmento("Deux.", seq=1, inicio=100, idioma="fr"),
           fragmento("Tres.", seq=2, inicio=200, idioma="es")]
    lote = MotorIntegrado(analizador=an2).process(chs, contexto(GeneradorFalso(), VerificadorFalso()))
    sin_violaciones(lote, *chs)
    assert an2.cargas == {"es": 1, "fr": 1}
    assert any(i.code == "degradacion_linguistica" and "correferencia_no_disponible" in i.message_es for i in lote.issues)


@pytest.mark.modelos
def test_stanza_real_correferencia_con_offsets_exactos():
    texto = ("Marta Ruiz fundó la compañía en Valdeluz. Ella la dirigió durante años. "
             "Después vendió su parte y se marchó a Puerto Ceniza.")
    ch = fragmento(texto)
    an = AnalizadorStanza(os.environ["S9K_STANZA_DIR"], hilos=4)
    r = an.analizar(ch)
    assert an.sin_coref == {}, an.sin_coref
    for m in r.menciones:
        assert ch.text[m.inicio:m.fin] == m.texto
    largas = [c for c in r.cadenas if len(c.menciones) + len(c.ceros) >= 2]
    assert largas, "la correferencia real no produjo ninguna cadena"
    for z in r.ceros:
        assert z.verbo_inicio is None or ch.text[z.verbo_inicio:z.verbo_fin].strip()
    lote = MotorIntegrado(analizador=an).process([ch], contexto(GeneradorFalso(), VerificadorFalso()))
    sin_violaciones(lote, ch)
    # Ronda 5: el análisis real (rasgos, lemas, cadenas, ceros) sobrevive a la serialización
    # y la fase 2 sin Stanza procesa el fragmento con el manifiesto de modelos de la fase 1.
    import json
    from s9k_engine.analisis import resultado_a_json, resultado_de_json
    assert resultado_de_json(json.loads(json.dumps(resultado_a_json(r)))) == r
    datos = MotorIntegrado(analizador=an).analizar([ch])
    sep = MotorIntegrado(analizador=None).process([ch], contexto(GeneradorFalso(), VerificadorFalso()),
                                                   analisis_precalculado=json.dumps(datos))
    sin_violaciones(sep, ch)
    assert sep.chunk_ids_processed == [ch.chunk_id]
    assert any(m.provider_id == "stanza-local" for m in sep.engine.models)
